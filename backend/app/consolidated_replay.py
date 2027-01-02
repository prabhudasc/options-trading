"""Consolidated Alerts Historical Backtest & Single-Day Simulation Aggregator.

Aggregates all 10 live strategy desks using each desk's locked Live production rules (1:1 parity):
  1. GAMMA_FLIP       (08:55-11:00 CST — 45Δ Core Scalp)
  2. LIVE_ALERTS      (09:00-11:00 CST — Long OTM Pack L-Balanced, cached per-day index)
  3. IRON_CONDOR      (09:45 & 12:45 CST — G3+ 7 Guards)
  4. LONG_STRANGLE_ME (10:30 & 14:45 CST — Month-End Plan 2C)
  5. MIDDAY_BUTTERFLY (12:00-12:15 CST — Pack M3)
  6. WALL_BREAK       (12:30-14:30 CST — Dynamic NEG_GEX Wall-Break)
  7. CROWDED_FLOW     (14:00-14:50 CST — Crowded-Flow Fade)
  8. LAST_30_MINS     (14:30-14:35 CST — Pack H-Clean A)
  9. POST_MOC         (14:51 CST — Last 10 Mins Option A+)
 10. LAST_5_MINS      (14:56 CST — Last 5 Mins Option A)

Strictly read-only: NEVER triggers Gmail, Discord, Telegram, or SQLite live alert persistence.
"""

from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import logging
import math
import os
import pickle
import re
import threading
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import polars as pl

logger = logging.getLogger(__name__)

from app.market_calendar import is_us_trading_day
from app.crowded_flow import run_crowded_flow_backtest
from app.gamma_flip import run_gamma_flip_backtest
from app.iron_condor import run_iron_condor_backtest
from app.last5m import run_last5m_backtest
from app.last10m import run_last10m_backtest
from app.last30m import run_last30m_backtest
from app.long_strangle import run_long_strangle_backtest
from app.midday_butterfly import run_midday_butterfly_backtest
from app.midday_diagonal import run_midday_diagonal_backtest
from app.bwb_desk import run_bwb_backtest
from app.non_me_strangle import run_non_me_strangle_backtest
from app.call_condor import run_call_condor_backtest
from app.calendar_desk import run_calendar_desk_backtest
from app.vertical_desk import run_vertical_desk_backtest
from app.opening_dip_fade import run_opening_dip_fade_backtest
from app.mid_morning_gex import run_mid_morning_gex_backtest
from app.gap_up_trap import run_gap_up_trap_backtest
from app.overnight_fear_dip import run_overnight_fear_dip_backtest
from app.opening_bell_scalp import run_opening_bell_scalp_backtest
from app.vwap_theta import load_saved_vwap_theta_config, run_vwap_theta_backtest
from app.convex_call_1dte import run_convex_call_1dte_backtest
from app.models import (
    ConsolidatedBacktestRequest,
    ConsolidatedBacktestResponse,
    ConsolidatedBacktestSummary,
    ConsolidatedHistoricalTrade,
    ConsolidatedSimBar,
    ConsolidatedSimDeskSummary,
    ConsolidatedSimRequest,
    ConsolidatedSimResponse,
    ConsolidatedStrategyAttribution,
    ConsolidatedStrategyId,
    CrowdedFlowBacktestRequest,
    GammaFlipBacktestRequest,
    IronCondorBacktestRequest,
    Last5mBacktestRequest,
    Last10mBacktestRequest,
    Last30mBacktestRequest,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mPeriodPnl,
    LongStrangleBacktestRequest,
    MiddayButterflyBacktestRequest,
    MiddayDiagonalBacktestRequest,
    BwbBacktestRequest,
    NonMeStrangleBacktestRequest,
    CallCondorBacktestRequest,
    CalendarDeskBacktestRequest,
    VerticalDeskBacktestRequest,
    OpeningDipFadeBacktestRequest,
    MidMorningBacktestRequest,
    ConvexCallBacktestRequest,
    GapUpTrapBacktestRequest,
    OpeningBellScalpBacktestRequest,
    OvernightFearDipBacktestRequest,
    VwapThetaBacktestRequest,
    WallBreakBacktestRequest,
)
from app.wall_break import run_wall_break_backtest

CENTRAL_TZ = ZoneInfo("America/Chicago")

ALL_CONSOLIDATED_STRATEGIES: list[ConsolidatedStrategyId] = [
    "OPENING_BELL_SCALP",
    "OPENING_DIP_FADE",
    "GAMMA_FLIP",
    "LIVE_ALERTS",
    "GAP_UP_TRAP",
    "VWAP_THETA",
    "IRON_CONDOR",
    "MID_MORNING_GEX",
    "CONVEX_CALL_1DTE",
    "LONG_STRANGLE_ME",
    "MIDDAY_BUTTERFLY",
    "MIDDAY_DIAGONAL",
    "BWB_DESK",
    "NON_ME_STRANGLE",
    "CALL_CONDOR_PIN",
    "CALENDAR_DESK",
    "VERTICAL_DESK",
    "WALL_BREAK",
    "CROWDED_FLOW",
    "LAST_30_MINS",
    "OVERNIGHT_FEAR_DIP",
    "POST_MOC",
    "LAST_5_MINS",
]

STRATEGY_DISPLAY_META: dict[ConsolidatedStrategyId, tuple[str, str]] = {
    "OPENING_BELL_SCALP": ("08:30 Opening Scalp", "08:32–08:50 CST (PDH/PDL Ignition · Flat 08:59)"),
    "OPENING_DIP_FADE": ("Opening Dip Fade", "08:34–08:45 CST (Pos GEX · 10w Bull Put)"),
    "GAMMA_FLIP": ("Gamma-Flip Cross", "08:55–11:00 CST"),
    "LIVE_ALERTS": ("Long OTM", "09:00–11:00 CST"),
    "GAP_UP_TRAP": ("Gap-Up Trap", "09:30 CST (Gap-Up Fail · 10w Bear Call)"),
    "VWAP_THETA": ("VWAP Theta Desk", "09:35 Post-IB VWAP & 13:00 Bull Put (15Δ/20w)"),
    "IRON_CONDOR": ("Iron Condor", "09:45 & 12:45 CST ($10k+ Cap)"),
    "MID_MORNING_GEX": ("Mid-Morning GEX (Incubation)", "10:00 BCS & 10:30 Euro-Close BPS"),
    "CONVEX_CALL_1DTE": ("1DTE Convex Calls ($25K+ SPX / XSP)", "10:30 3-Red-Days & 14:45 VIX1D>VIX"),
    "LONG_STRANGLE_ME": ("Long Strangles (ME)", "10:30 & 14:45 CST"),
    "MIDDAY_BUTTERFLY": ("Midday Butterfly", "12:00–12:15 CST"),
    "MIDDAY_DIAGONAL": ("Midday Diagonal", "12:00–12:15 CST (SF-2b · $10k+)"),
    "BWB_DESK": ("Broken-Wing Fly (BWB)", "13:00 CST (B3 Only · B1/B2 Shadow)"),
    "NON_ME_STRANGLE": ("Long Strangles (Non-ME)", "09:00 & 14:30 CST"),
    "CALL_CONDOR_PIN": ("Call Condor Pin", "14:30 CST (C1 Only · C2/C3 Shadow)"),
    "CALENDAR_DESK": ("Horizontal Calendar", "09:00 / 11:00 / 13:00 CST"),
    "VERTICAL_DESK": ("Vertical Spread Desk", "09:30 (Bull 200-DMA) / 13:30 CST"),
    "WALL_BREAK": ("Wall-Break Debit", "12:30–14:30 CST"),
    "CROWDED_FLOW": ("Crowded-Flow Fade (Paper/Incubation)", "11:30–14:15 CST (Incubation)"),
    "LAST_30_MINS": ("Last 30 Mins", "14:30–14:35 CST"),
    "OVERNIGHT_FEAR_DIP": ("Overnight Fear-Dip 1DTE", "14:50 CST (>200-DMA Dip · 1DTE 10w Bull Put)"),
    "POST_MOC": ("Last 10 Mins (Post-MOC)", "14:51 CST (Bear Call Only · Bull Put Shadow)"),
    "LAST_5_MINS": ("Last 5 Mins (d-Quote)", "14:56 CST"),
}

_LONG_OTM_CACHE_LOCK = threading.Lock()
_LONG_OTM_MEM_CACHE: dict[tuple[str, str, int, int], list[dict[str, Any]]] = {}

_CONSOLIDATED_BT_CACHE_LOCK = threading.Lock()
_CONSOLIDATED_BT_CACHE: dict[tuple[Any, ...], ConsolidatedBacktestResponse] = {}
_CONSOLIDATED_BT_DISK_CACHE_VERSION = "v3_parity"

_DESK_TRADES_CACHE_LOCK = threading.Lock()
_DESK_FULL_TRADES_CACHE: dict[tuple[Any, ...], list[ConsolidatedHistoricalTrade]] = {}
_DESK_TRADES_DISK_VERSION = "v3_parity"
_CONSOLIDATED_SINGLEFLIGHT_LOCK = asyncio.Lock()


def _evict_raw_desk_day_caches() -> None:
    """Release multi-GB unpickled 1m option-chain dicts safely under each module's cache lock."""
    for mod_name, attr_name, lock_name in (
        ("app.wall_break", "_WB_DAY_CACHE", "_WB_CACHE_LOCK"),
        ("app.midday_butterfly", "_FLY_DAY_CACHE", "_FLY_CACHE_LOCK"),
        ("app.last30m", "_DAY_CACHE", "_DAY_CACHE_LOCK"),
        ("app.gamma_flip", "_GF_DAY_CACHE", "_GF_CACHE_LOCK"),
    ):
        try:
            mod = __import__(mod_name, fromlist=[attr_name, lock_name])
            d_cache = getattr(mod, attr_name, None)
            lock = getattr(mod, lock_name, None)
            if isinstance(d_cache, dict) and d_cache:
                if lock is not None:
                    with lock:
                        d_cache.clear()
                else:
                    d_cache.clear()
        except Exception:
            pass
    gc.collect()

THREE_K_CHALLENGE_STRATEGIES: list[ConsolidatedStrategyId] = [
    "VERTICAL_DESK",
    "MIDDAY_BUTTERFLY",
    "WALL_BREAK",
    "LAST_30_MINS",
    "GAMMA_FLIP",
    "LONG_STRANGLE_ME",
]

FIVE_K_CHALLENGE_STRATEGIES: list[ConsolidatedStrategyId] = [
    "MIDDAY_BUTTERFLY",
    "LONG_STRANGLE_ME",
    "VERTICAL_DESK",
    "WALL_BREAK",
    "LAST_30_MINS",
    "MID_MORNING_GEX",
]


def _desk_trades_disk_path(cache_dir: Path, ticker: str, strategy_id: str) -> Path:
    return cache_dir.parent / f"consolidated_desk_cache_{_DESK_TRADES_DISK_VERSION}" / f"{ticker}_{strategy_id}.pkl"


def _load_or_compute_full_sync_desk_trades(
    strategy_id: ConsolidatedStrategyId,
    *,
    ticker: str,
    avail_start: str,
    avail_end: str,
    total_dates: int,
    cache_dir: Path,
    live_ticks_dir: Optional[Path],
    cf_sig: tuple[int, int, int, int],
    vt_sig: tuple[Any, ...],
) -> list[ConsolidatedHistoricalTrade]:
    """Load or compute full-history `[avail_start, avail_end]` normalized trades for a single strategy.

    Shared across `/historical-3k-challenge`, `/historical-5k-challenge`, `/historical-consolidated-alerts`,
    and all date sub-ranges (`1M`, `3M`, `6M`, `1Y`, `ALL`) while preserving 100% rolling Kill-Switch parity.
    """
    strat_sig: tuple[Any, ...] = (
        cf_sig if strategy_id == "CROWDED_FLOW" else (vt_sig if strategy_id == "VWAP_THETA" else ())
    )
    resolved = str(cache_dir.resolve())
    mem_key = (resolved, ticker, strategy_id, avail_start, avail_end, total_dates, strat_sig)
    with _DESK_TRADES_CACHE_LOCK:
        hit = _DESK_FULL_TRADES_CACHE.get(mem_key)
        if hit is not None:
            return hit

    disk_path = _desk_trades_disk_path(cache_dir, ticker, strategy_id)
    meta_expected = {
        "v": _DESK_TRADES_DISK_VERSION,
        "ticker": ticker,
        "strategy_id": strategy_id,
        "start": avail_start,
        "end": avail_end,
        "n_dates": total_dates,
        "sig": list(strat_sig),
    }
    if disk_path.exists():
        try:
            raw_obj = pickle.loads(disk_path.read_bytes())
            if isinstance(raw_obj, dict) and raw_obj.get("meta") == meta_expected:
                raw_list = raw_obj.get("trades") or []
                trades_loaded = [
                    t if isinstance(t, ConsolidatedHistoricalTrade) else ConsolidatedHistoricalTrade.model_validate(t)
                    for t in raw_list
                ]
                with _DESK_TRADES_CACHE_LOCK:
                    _DESK_FULL_TRADES_CACHE[mem_key] = trades_loaded
                return trades_loaded
        except Exception:
            pass

    computed = _run_sync_desk_backtest(
        strategy_id,
        ticker=ticker,
        start_date=avail_start,
        end_date=avail_end,
        cache_dir=cache_dir,
        live_ticks_dir=live_ticks_dir,
    )
    clean_trades = [tr for tr in computed if is_us_trading_day(tr.date)]

    try:
        disk_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_p = disk_path.with_name(f".{disk_path.name}.{threading.get_ident()}.tmp")
        tmp_p.write_bytes(
            pickle.dumps(
                {"meta": meta_expected, "trades": [t.model_dump() for t in clean_trades]},
                protocol=pickle.HIGHEST_PROTOCOL,
            )
        )
        tmp_p.replace(disk_path)
    except Exception:
        pass

    with _DESK_TRADES_CACHE_LOCK:
        _DESK_FULL_TRADES_CACHE[mem_key] = clean_trades
    return clean_trades


def _disk_bt_cache_path(
    cache_dir: Path,
    *,
    ticker: str,
    start_date: str,
    end_date: str,
    total_dates: int,
    strategies: tuple[str, ...],
    cf_sig: tuple[int, int, int, int],
    vt_sig: tuple[Any, ...] = (),
) -> Path:
    """Path-independent disk cache path (shared cleanly between Windows host and Docker)."""
    key_payload = json.dumps(
        {
            "v": _CONSOLIDATED_BT_DISK_CACHE_VERSION,
            "ticker": ticker,
            "start": start_date,
            "end": end_date,
            "n_dates": total_dates,
            "strategies": list(strategies),
            "cf_sig": list(cf_sig),
            "vt_sig": list(vt_sig),
        },
        sort_keys=True,
    )
    digest = hashlib.sha256(key_payload.encode("utf-8")).hexdigest()[:24]
    return cache_dir.parent / f"consolidated_bt_cache_{_CONSOLIDATED_BT_DISK_CACHE_VERSION}" / f"{ticker}_{digest}.json"


def _load_disk_bt_cache(path: Path) -> Optional[ConsolidatedBacktestResponse]:
    try:
        if not path.exists():
            return None
        raw = path.read_text(encoding="utf-8")
        return ConsolidatedBacktestResponse.model_validate_json(raw)
    except Exception:
        return None


def _save_disk_bt_cache(path: Path, resp: ConsolidatedBacktestResponse) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(resp.model_dump_json(), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _find_prev_full_disk_bt_cache(
    cache_dir: Path,
    *,
    ticker: str,
    avail_start: str,
    avail_end: str,
    strategies: tuple[str, ...],
) -> Optional[ConsolidatedBacktestResponse]:
    """Find the most recent cached full-history response for (ticker, strategies) that ends before avail_end."""
    bt_dir = cache_dir.parent / f"consolidated_bt_cache_{_CONSOLIDATED_BT_DISK_CACHE_VERSION}"
    if not bt_dir.exists():
        return None
    target_strats = list(strategies)
    best: Optional[ConsolidatedBacktestResponse] = None
    for p in bt_dir.glob(f"{ticker}_*.json"):
        resp = _load_disk_bt_cache(p)
        if resp is None:
            continue
        if (
            resp.ticker == ticker
            and resp.start_date == avail_start
            and resp.end_date < avail_end
            and list(resp.active_strategies) == target_strats
        ):
            if best is None or resp.end_date > best.end_date:
                best = resp
    return best


def _crowded_flow_cache_signature(
    ticker: str,
    cache_dir: Path,
    live_ticks_dir: Optional[Path],
) -> tuple[int, int, int, int]:
    """Fast fingerprint of Crowded-Flow micro + live jsonl files so RAM cache auto-invalidates on new/updated data."""
    t_upper = ticker.strip().upper() or "SPX"
    m_cnt = m_max = 0
    idx_dir = cache_dir / ".crowded_flow_index_v1"
    if idx_dir.exists():
        for p in idx_dir.glob(f"{t_upper}_*_micro.parquet"):
            m_cnt += 1
            mt = p.stat().st_mtime_ns
            if mt > m_max:
                m_max = mt
    l_cnt = l_max = 0
    if live_ticks_dir is not None and live_ticks_dir.exists():
        for p in live_ticks_dir.glob(f"{t_upper}_*_crowded_flow.jsonl"):
            if p.stat().st_size > 0:
                l_cnt += 1
                mt = p.stat().st_mtime_ns
                if mt > l_max:
                    l_max = mt
    return (m_cnt, m_max, l_cnt, l_max)


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _parse_cst_time_to_mins(raw: str, default_mins: int = 900) -> int:
    s = (raw or "").strip().replace(" CST", "").replace(" CDT", "").strip()
    parts = s.split(":")
    if len(parts) < 2:
        return default_mins
    try:
        h = int(parts[0])
        m = int(parts[1])
        return h * 60 + m
    except ValueError:
        return default_mins


def _fmt_mins_cst(mins: int) -> str:
    h = max(0, min(23, mins // 60))
    m = max(0, min(59, mins % 60))
    return f"{h:02d}:{m:02d} CST"


def _epoch_to_cst_hm(epoch: int) -> tuple[str, int]:
    dt = datetime.fromtimestamp(int(epoch), tz=timezone.utc).astimezone(CENTRAL_TZ)
    mins = dt.hour * 60 + dt.minute
    return dt.strftime("%H:%M CST"), mins


def list_consolidated_simulation_dates(
    ticker: str,
    live_ticks_dir: Path,
    cache_dir: Path,
) -> list[str]:
    """Return sorted descending list of cached/recorded trading dates for Consolidated Simulation."""
    t_upper = ticker.strip().upper() or "SPX"
    dates: set[str] = set()
    if cache_dir.exists():
        for p in cache_dir.glob(f"{t_upper}_*_1m"):
            parts = p.name.split("_")
            if (
                len(parts) == 3
                and len(parts[1]) == 10
                and (p / "bars.parquet").exists()
                and (p / "chains.parquet").exists()
            ):
                dates.add(parts[1])
    if live_ticks_dir.exists():
        prefix = f"{t_upper}_"
        suffix = "_ticks.jsonl"
        for p in live_ticks_dir.glob(f"{t_upper}_*_ticks.jsonl"):
            if p.name.startswith(prefix) and p.name.endswith(suffix):
                d_str = p.name[len(prefix) : -len(suffix)]
                if (
                    len(d_str) == 10
                    and is_us_trading_day(d_str)
                    and (live_ticks_dir / f"{t_upper}_{d_str}_chains.jsonl").exists()
                ):
                    dates.add(d_str)
    return sorted([d for d in dates if is_us_trading_day(d)], reverse=True)


def _list_cached_parquet_dates(ticker: str, cache_dir: Path) -> list[str]:
    from app.cache_manifest import list_cached_1m_dates_fast

    return list_cached_1m_dates_fast(cache_dir, ticker)


async def _load_or_build_long_otm_trades(
    *,
    ticker: str,
    target_dates: list[str],
    cache_dir: Path,
    sim_manager: Any,
) -> list[ConsolidatedHistoricalTrade]:
    """Load cached Long OTM Pack L-Balanced trades for target_dates, computing & persisting missing days."""
    if not target_dates:
        return []
    t_upper = ticker.strip().upper() or "SPX"
    index_dir = cache_dir / ".consolidated_long_otm_index_v2"
    bundle_path = index_dir / f"_long_otm_{t_upper}_v2.pkl"

    mtimes: dict[str, tuple[int, int]] = {}
    missing_dates: list[str] = []
    for ds in target_dates:
        day_dir = cache_dir / f"{t_upper}_{ds}_1m"
        bp = day_dir / "bars.parquet"
        cp = day_dir / "chains.parquet"
        if bp.exists() and cp.exists():
            bp_ns = bp.stat().st_mtime_ns
            cp_ns = cp.stat().st_mtime_ns
            mtimes[ds] = (bp_ns, cp_ns)
            with _LONG_OTM_CACHE_LOCK:
                if (t_upper, ds, bp_ns, cp_ns) not in _LONG_OTM_MEM_CACHE:
                    missing_dates.append(ds)

    bundle_dirty = False
    existing_disk: dict[str, tuple[int, int, list[dict[str, Any]]]] = {}
    if missing_dates and bundle_path.exists():
        try:
            raw_b = pickle.loads(bundle_path.read_bytes())
            if isinstance(raw_b, dict) and raw_b.get("v") == 2 and isinstance(raw_b.get("days"), dict):
                existing_disk = raw_b["days"]
                still_missing: list[str] = []
                hydrated: dict[tuple[str, str, int, int], list[dict[str, Any]]] = {}
                for ds in missing_dates:
                    entry = existing_disk.get(ds)
                    bp_ns, cp_ns = mtimes[ds]
                    if entry is not None and entry[0] == bp_ns and entry[1] == cp_ns:
                        hydrated[(t_upper, ds, bp_ns, cp_ns)] = entry[2]
                    else:
                        still_missing.append(ds)
                if hydrated:
                    with _LONG_OTM_CACHE_LOCK:
                        _LONG_OTM_MEM_CACHE.update(hydrated)
                missing_dates = still_missing
        except Exception:
            pass

    if missing_dates and sim_manager is not None:
        sem = asyncio.Semaphore(6)

        async def _compute_one(ds: str) -> tuple[str, list[dict[str, Any]]]:
            async with sem:
                try:
                    res = await sim_manager.run_long_otm_backtest(
                        ticker=t_upper,
                        date_str=ds,
                        interval="1m",
                        strategy_mode="LONG_OTM",
                        include_series=False,
                    )
                    rows: list[dict[str, Any]] = []
                    for tr in res.trades:
                        ent_lbl, ent_m = _epoch_to_cst_hm(tr.entry_epoch)
                        ext_lbl, ext_m = _epoch_to_cst_hm(tr.exit_epoch)
                        rows.append(
                            {
                                "date": ds,
                                "strategy": tr.strategy,
                                "contract": tr.contract,
                                "entry_time_cst": ent_lbl,
                                "exit_time_cst": ext_lbl,
                                "entry_mins_cst": ent_m,
                                "exit_mins_cst": ext_m,
                                "spot_entry": round(float(tr.ticker_price_at_alert), 2),
                                "spot_exit": round(float(tr.exit_spot), 2),
                                "entry_price": round(float(tr.entry_price), 2),
                                "exit_value": round(float(tr.exit_price), 2),
                                "max_risk_contract": round(float(tr.max_risk_contract), 2),
                                "limit_pnl": round(float(tr.profit_loss_contract), 2),
                                "natural_pnl": round(float(tr.estimated_net_pnl_contract), 2),
                                "exit_reason": str(tr.exit_reason),
                                "conviction_score": int(tr.conviction_score or 0),
                                "signal_reasons": list(tr.signal_reasons or []),
                            }
                        )
                    return ds, rows
                except Exception:
                    return ds, []

        computed = await asyncio.gather(*(_compute_one(ds) for ds in missing_dates))
        with _LONG_OTM_CACHE_LOCK:
            for ds, rows in computed:
                bp_ns, cp_ns = mtimes[ds]
                _LONG_OTM_MEM_CACHE[(t_upper, ds, bp_ns, cp_ns)] = rows
                existing_disk[ds] = (bp_ns, cp_ns, rows)
        bundle_dirty = True

    if bundle_dirty and existing_disk:
        try:
            index_dir.mkdir(parents=True, exist_ok=True)
            tmp_b = index_dir / f"._long_otm_{t_upper}_{threading.get_ident()}.tmp"
            tmp_b.write_bytes(pickle.dumps({"v": 2, "days": existing_disk}, protocol=pickle.HIGHEST_PROTOCOL))
            tmp_b.replace(bundle_path)
        except Exception:
            pass

    out: list[ConsolidatedHistoricalTrade] = []
    for ds in target_dates:
        if ds not in mtimes:
            continue
        bp_ns, cp_ns = mtimes[ds]
        with _LONG_OTM_CACHE_LOCK:
            day_rows = _LONG_OTM_MEM_CACHE.get((t_upper, ds, bp_ns, cp_ns)) or []
        for idx, r in enumerate(day_rows):
            is_call = "CALL" in str(r.get("strategy", "")).upper()
            lim = float(r["limit_pnl"])
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{ds}:LIVE_ALERTS:{r['entry_time_cst']}:{r['contract']}:{idx}",
                    date=ds,
                    strategy_id="LIVE_ALERTS",
                    strategy_label="Long OTM",
                    direction="BULLISH" if is_call else "BEARISH",
                    order_side="DEBIT",
                    contract=str(r["contract"]),
                    entry_time_cst=str(r["entry_time_cst"]),
                    exit_time_cst=str(r["exit_time_cst"]),
                    entry_mins_cst=int(r["entry_mins_cst"]),
                    exit_mins_cst=int(r["exit_mins_cst"]),
                    spot_entry=float(r["spot_entry"]),
                    spot_exit=float(r["spot_exit"]),
                    entry_price=float(r["entry_price"]),
                    exit_value=float(r["exit_value"]),
                    max_risk_contract=max(1.0, float(r["max_risk_contract"])),
                    limit_pnl=lim,
                    natural_pnl=float(r["natural_pnl"]),
                    exit_reason=str(r["exit_reason"]),
                    is_win=lim > 0.0,
                    detail_note=(
                        f"{r['signal_reasons'][0]} · Conv {r.get('conviction_score', 0)}"
                        if r.get("signal_reasons")
                        else f"Pack L-Balanced · Conv {r.get('conviction_score', 0)}"
                    ),
                )
            )
    return out


def _run_sync_desk_backtest(
    strategy_id: ConsolidatedStrategyId,
    *,
    ticker: str,
    start_date: str,
    end_date: str,
    cache_dir: Path,
    live_ticks_dir: Optional[Path] = None,
) -> list[ConsolidatedHistoricalTrade]:
    """Run a single synchronous desk backtest with locked Live production defaults and normalize trades."""
    out: list[ConsolidatedHistoricalTrade] = []

    if strategy_id == "GAMMA_FLIP":
        res = run_gamma_flip_backtest(
            GammaFlipBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.fill_time_cst, 540)
            ext_m = _parse_cst_time_to_mins(tr.exit_time_cst, 900)
            contract = f"Buy {_fk(tr.strike)}{tr.right} (45Δ)"
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:GAMMA_FLIP:{tr.fill_time_cst}:{contract}:{idx}",
                    date=tr.date,
                    strategy_id="GAMMA_FLIP",
                    strategy_label="Gamma-Flip Cross",
                    direction="BULLISH" if tr.right == "C" else "BEARISH",
                    order_side="DEBIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst=_fmt_mins_cst(ext_m),
                    entry_mins_cst=ent_m,
                    exit_mins_cst=max(ent_m, ext_m),
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.exit_spot, 2),
                    entry_price=round(tr.entry_limit, 2),
                    exit_value=round(tr.exit_bid, 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_contract), 2),
                    limit_pnl=round(tr.limit_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason=str(tr.exit_reason),
                    is_win=tr.limit_pnl > 0.0,
                    detail_note=f"GF {tr.gamma_flip_level:.0f} · {tr.hold_minutes}m",
                )
            )
        return out

    if strategy_id == "IRON_CONDOR":
        res = run_iron_condor_backtest(
            cache_dir,
            IronCondorBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date),
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 585)
            ext_m = _parse_cst_time_to_mins(tr.exit_time_cst, 900)
            contract = (
                f"{_fk(tr.put_long_strike)}/{_fk(tr.put_short_strike)}P + "
                f"{_fk(tr.call_short_strike)}/{_fk(tr.call_long_strike)}C ({int(tr.wing_width)}w)"
            )
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:IRON_CONDOR:{tr.tranche}:{idx}",
                    date=tr.date,
                    strategy_id="IRON_CONDOR",
                    strategy_label="Iron Condor",
                    direction="NEUTRAL",
                    order_side="CREDIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst=_fmt_mins_cst(ext_m),
                    entry_mins_cst=ent_m,
                    exit_mins_cst=max(ent_m, ext_m),
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.settle_spot, 2),
                    entry_price=round(tr.credit_limit, 2),
                    exit_value=round(tr.exit_cost_limit, 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_contract), 2),
                    limit_pnl=round(tr.limit_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason=str(tr.exit_reason),
                    is_win=tr.is_win,
                    detail_note=f"{tr.tranche.title()} Tranche",
                )
            )
        return out

    if strategy_id == "LONG_STRANGLE_ME":
        res = run_long_strangle_backtest(
            LongStrangleBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 630)
            ext_m = _parse_cst_time_to_mins(tr.exit_time_cst, 900)
            contract = f"Buy {_fk(tr.put_strike)}P / Buy {_fk(tr.call_strike)}C"
            # debit_natural in LongStrangleTradeRecord is already in USD per contract (x100)
            max_risk = round(max(1.0, tr.debit_natural + 2.60), 2)
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:LONG_STRANGLE_ME:{tr.tranche}:{idx}",
                    date=tr.date,
                    strategy_id="LONG_STRANGLE_ME",
                    strategy_label="Long Strangles (ME)",
                    direction="NEUTRAL",
                    order_side="DEBIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst=_fmt_mins_cst(ext_m),
                    entry_mins_cst=ent_m,
                    exit_mins_cst=max(ent_m, ext_m),
                    spot_entry=round(tr.spot_at_entry, 2),
                    spot_exit=round(tr.settle_spot, 2),
                    entry_price=round(tr.debit_mid, 2),
                    exit_value=round(tr.exit_value_mid, 2),
                    max_risk_contract=max_risk,
                    limit_pnl=round(tr.mid_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason=str(tr.exit_reason),
                    is_win=tr.mid_pnl > 0.0,
                    detail_note=tr.tranche_label,
                )
            )
        return out

    if strategy_id == "MIDDAY_BUTTERFLY":
        res = run_midday_butterfly_backtest(
            MiddayButterflyBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 720)
            contract = (
                f"Buy {_fk(tr.long_put_strike)}P / Sell {_fk(tr.center_strike)}P+C / "
                f"Buy {_fk(tr.long_call_strike)}C ({int(tr.wing_width)}w)"
            )
            smile_txt = f"Smile {tr.wing_smile_iv_pts:+.2f}v" if tr.wing_smile_iv_pts is not None else "Pack M3"
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:MIDDAY_BUTTERFLY:{idx}",
                    date=tr.date,
                    strategy_id="MIDDAY_BUTTERFLY",
                    strategy_label="Midday Butterfly",
                    direction="NEUTRAL",
                    order_side="CREDIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst="15:00 CST",
                    entry_mins_cst=ent_m,
                    exit_mins_cst=900,
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.settle_spot, 2),
                    entry_price=round(tr.credit_limit, 2),
                    exit_value=round(tr.payout, 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_contract), 2),
                    limit_pnl=round(tr.limit_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason="CASH_SETTLED",
                    is_win=tr.is_win,
                    detail_note=smile_txt,
                )
            )
        return out

    if strategy_id == "MIDDAY_DIAGONAL":
        res = run_midday_diagonal_backtest(
            MiddayDiagonalBacktestRequest(
                ticker=ticker,
                start_date=start_date,
                end_date=end_date,
                mode="SF_2B_ONLY",
            ),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 720)
            ex_m = _parse_cst_time_to_mins(tr.exit_time_cst, 890)
            opt_c = tr.option_type[0]
            contract = (
                f"Sell {_fk(tr.short_strike)}{opt_c} (0DTE) / "
                f"Buy {_fk(tr.long_strike)}{opt_c} (1DTE)"
            )
            dir_lbl: Literal["BULLISH", "BEARISH", "NEUTRAL"] = (
                "NEUTRAL"
                if tr.regime == "SF_2B_POS_GEX"
                else ("BULLISH" if tr.option_type == "CALL" else "BEARISH")
            )
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:MIDDAY_DIAGONAL:{idx}",
                    date=tr.date,
                    strategy_id="MIDDAY_DIAGONAL",
                    strategy_label="Midday Diagonal",
                    direction=dir_lbl,
                    order_side="DEBIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst=_fmt_mins_cst(ex_m),
                    entry_mins_cst=ent_m,
                    exit_mins_cst=ex_m,
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.spot_exit, 2),
                    entry_price=round(tr.debit_mid_contract / 100.0, 2),
                    exit_value=round((tr.debit_mid_contract + tr.mid_pnl) / 100.0, 2),
                    max_risk_contract=round(max(1.0, tr.risk_basis_contract), 2),
                    limit_pnl=round(tr.cob_pnl, 2),
                    natural_pnl=round(tr.harsh_pnl, 2),
                    exit_reason=tr.exit_reason,
                    is_win=tr.win,
                    detail_note=f"{tr.regime_label} · VIX {tr.vix:.1f}",
                )
            )
        return out

    if strategy_id == "BWB_DESK":
        res = run_bwb_backtest(
            BwbBacktestRequest(
                ticker=ticker,
                start_date=start_date,
                end_date=end_date,
                tranche_mode="B3_ONLY",
            ),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 540)
            opt_c = tr.option_type[0]
            contract = (
                f"Buy {_fk(tr.long_inner_strike)}{opt_c} / Sell 2x {_fk(tr.short_center_strike)}{opt_c} / "
                f"Buy {_fk(tr.long_outer_strike)}{opt_c}"
            )
            dir_lbl: Literal["BULLISH", "BEARISH", "NEUTRAL"] = "BULLISH" if tr.option_type == "PUT" else "BEARISH"
            side_lbl: Literal["CREDIT", "DEBIT"] = "CREDIT" if tr.net_debit_usd <= 0.0 else "DEBIT"
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:BWB_DESK:{tr.tranche}:{idx}",
                    date=tr.date,
                    strategy_id="BWB_DESK",
                    strategy_label="Broken-Wing Fly (BWB)",
                    direction=dir_lbl,
                    order_side=side_lbl,
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst="15:00 CST",
                    entry_mins_cst=ent_m,
                    exit_mins_cst=900,
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.settle_spot, 2),
                    entry_price=round(abs(tr.net_debit_usd) / 100.0, 2),
                    exit_value=round((tr.net_debit_usd + tr.mid_pnl) / 100.0, 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_contract), 2),
                    limit_pnl=round(tr.cob_pnl, 2),
                    natural_pnl=round(tr.harsh_pnl, 2),
                    exit_reason="CASH_SETTLED",
                    is_win=tr.win,
                    detail_note=f"{tr.tranche_label} · Slope {tr.put_skew_slope:+.1f}v",
                )
            )
        return out

    if strategy_id == "NON_ME_STRANGLE":
        res = run_non_me_strangle_backtest(
            NonMeStrangleBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date, preset="RETAIL_CAP"),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 540)
            ext_m = _parse_cst_time_to_mins(tr.exit_time_cst, 900)
            contract = f"Buy {_fk(tr.put_strike)}P / Buy {_fk(tr.call_strike)}C ({tr.structure_label})"
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:NON_ME_STRANGLE:{tr.tranche}:{idx}",
                    date=tr.date,
                    strategy_id="NON_ME_STRANGLE",
                    strategy_label="Long Strangles (Non-ME)",
                    direction="NEUTRAL",
                    order_side="DEBIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst=_fmt_mins_cst(ext_m),
                    entry_mins_cst=ent_m,
                    exit_mins_cst=max(ent_m, ext_m),
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.settle_spot, 2),
                    entry_price=round(tr.debit_nat_usd / 100.0, 2),
                    exit_value=round((tr.debit_nat_usd + tr.nat_pnl) / 100.0, 2),
                    max_risk_contract=round(max(1.0, tr.debit_nat_usd), 2),
                    limit_pnl=round(tr.cob_pnl, 2),
                    natural_pnl=round(tr.nat_pnl, 2),
                    exit_reason=tr.exit_reason,
                    is_win=tr.win,
                    detail_note=f"{tr.tranche_label} · HV {tr.hv5_hv20_ratio:.2f}x",
                )
            )
        return out

    if strategy_id == "CALL_CONDOR_PIN":
        res = run_call_condor_backtest(
            CallCondorBacktestRequest(
                ticker=ticker,
                start_date=start_date,
                end_date=end_date,
                tranche_mode="C1_1430_TERM_SPIKE",
            ),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 660)
            contract = (
                f"Buy {_fk(tr.k1_long_low)} / Sell {_fk(tr.k2_short_low)} / "
                f"Sell {_fk(tr.k3_short_high)} / Buy {_fk(tr.k4_long_high)}C"
            )
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:CALL_CONDOR_PIN:{tr.tranche}:{idx}",
                    date=tr.date,
                    strategy_id="CALL_CONDOR_PIN",
                    strategy_label="Call Condor Pin",
                    direction="NEUTRAL",
                    order_side="DEBIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst="15:00 CST",
                    entry_mins_cst=ent_m,
                    exit_mins_cst=900,
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.settle_spot, 2),
                    entry_price=round(tr.debit_mid_usd / 100.0, 2),
                    exit_value=round((tr.debit_mid_usd + tr.cob_pnl) / 100.0, 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_contract), 2),
                    limit_pnl=round(tr.cob_pnl, 2),
                    natural_pnl=round(tr.harsh_pnl, 2),
                    exit_reason="CASH_SETTLED",
                    is_win=tr.win,
                    detail_note=f"{tr.tranche_label} · Skew {tr.skew_25d:+.1f}v",
                )
            )
        return out

    if strategy_id == "CALENDAR_DESK":
        res = run_calendar_desk_backtest(
            CalendarDeskBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 540)
            ext_m = _parse_cst_time_to_mins(tr.exit_time_cst, 890)
            r_ch = tr.option_type[0]
            contract = f"Sell {tr.short_expiration} {_fk(tr.strike)}{r_ch} / Buy {tr.long_expiration} {_fk(tr.strike)}{r_ch}"
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:CALENDAR_DESK:{tr.tranche}:{idx}",
                    date=tr.date,
                    strategy_id="CALENDAR_DESK",
                    strategy_label="Horizontal Calendar",
                    direction="NEUTRAL",
                    order_side="DEBIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst=_fmt_mins_cst(ext_m),
                    entry_mins_cst=ent_m,
                    exit_mins_cst=max(ent_m, ext_m),
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.spot_entry, 2),
                    entry_price=round(tr.debit_mid_usd / 100.0, 2),
                    exit_value=round((tr.debit_mid_usd + tr.cob_pnl) / 100.0, 2),
                    max_risk_contract=round(max(1.0, tr.debit_mid_usd), 2),
                    limit_pnl=round(tr.cob_pnl, 2),
                    natural_pnl=round(tr.harsh_pnl, 2),
                    exit_reason=tr.exit_reason,
                    is_win=tr.win,
                    detail_note=f"{tr.tranche_label} · RV {tr.rv_intra:.1f}%",
                )
            )
        return out

    if strategy_id == "OPENING_DIP_FADE":
        res = run_opening_dip_fade_backtest(
            OpeningDipFadeBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 514)
            ext_m = _parse_cst_time_to_mins(tr.exit_time_cst, 900)
            contract = f"Sell {_fk(tr.short_strike)}P / Buy {_fk(tr.long_strike)}P ({int(tr.width_pts)}w)"
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:OPENING_DIP_FADE:{idx}",
                    date=tr.date,
                    strategy_id="OPENING_DIP_FADE",
                    strategy_label="Opening Dip Fade",
                    direction="BULLISH",
                    order_side="CREDIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst=_fmt_mins_cst(ext_m),
                    entry_mins_cst=ent_m,
                    exit_mins_cst=max(ent_m, ext_m),
                    spot_entry=round(tr.entry_spot, 2),
                    spot_exit=round(tr.eod_spot, 2),
                    entry_price=round(tr.credit_cob_usd / 100.0, 2),
                    exit_value=round((tr.credit_cob_usd - tr.cob_pnl) / 100.0, 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_nat_usd), 2),
                    limit_pnl=round(tr.cob_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason=tr.exit_reason,
                    is_win=tr.natural_pnl > 0.0,
                    detail_note=f"Dip {tr.ret_open_pct:+.2f}% · VIX {tr.vix:.1f} · 15:00 Cash Settle",
                )
            )
        return out

    if strategy_id == "VWAP_THETA":
        vt_cfg = load_saved_vwap_theta_config(cache_dir.parent)
        res = run_vwap_theta_backtest(
            VwapThetaBacktestRequest(
                instrument="SPX",
                width_pts=vt_cfg.width_pts,
                delta_tier=vt_cfg.delta_tier,
                guardrail_mode=vt_cfg.guardrail_mode,
                exit_mode=vt_cfg.exit_mode,
                tranche_filter="ALL",
                side_filter="ALL",
                start_date=start_date,
                end_date=end_date,
            ),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            if tr.tranche == "T1_0935" and not vt_cfg.enable_0935:
                continue
            if tr.tranche == "T2_1300" and not vt_cfg.enable_1300:
                continue
            ent_m = 575 if tr.tranche == "T1_0935" else 780
            ext_m = _parse_cst_time_to_mins(tr.exit_time_cst, 900)
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:VWAP_THETA:{tr.tranche}:{idx}",
                    date=tr.date,
                    strategy_id="VWAP_THETA",
                    strategy_label="VWAP Theta Desk",
                    direction="BULLISH" if tr.side == "BULL_PUT" else "BEARISH",
                    order_side="CREDIT",
                    contract=tr.contract,
                    entry_time_cst=tr.entry_time_cst,
                    exit_time_cst=tr.exit_time_cst,
                    entry_mins_cst=ent_m,
                    exit_mins_cst=max(ent_m + 1, ext_m),
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.spot_settle, 2),
                    entry_price=round(tr.credit_cob, 2),
                    exit_value=round(max(0.0, tr.credit_cob - tr.limit_pnl / 100.0), 2),
                    max_risk_contract=round(max(50.0, tr.max_risk_usd), 2),
                    limit_pnl=round(tr.limit_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason=(
                        "STOP_LOSS_THESIS_DEATH"
                        if tr.exit_reason == "Thesis-Death Stop"
                        else ("STOP_LOSS_8PT" if tr.exit_reason == "-8pt Breach Stop" else "CASH_SETTLE")
                    ),
                    is_win=tr.won,
                    detail_note=(
                        f"{tr.tranche_label} ({vt_cfg.guardrail_mode}) · "
                        f"Spot {tr.spot_entry:,.1f} vs VWAP {tr.vwap_entry:,.1f} · "
                        f"Slope {tr.vwap_slope_15m:+.2f} · ΔVIX {tr.dvix_open:+.2f} · "
                        f"{int(vt_cfg.delta_tier)}Δ/{int(vt_cfg.width_pts)}w"
                    ),
                )
            )
        return out

    if strategy_id == "OPENING_BELL_SCALP":
        res = run_opening_bell_scalp_backtest(
            OpeningBellScalpBacktestRequest(
                instrument="SPX",
                bracket_view="OPTION_B",
                delta_tier=50,
                start_date=start_date,
                end_date=end_date,
            ),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 515)
            ext_m = _parse_cst_time_to_mins(tr.exit_time_cst, 539)
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:OPENING_BELL_SCALP:{idx}",
                    date=tr.date,
                    strategy_id="OPENING_BELL_SCALP",
                    strategy_label="08:30 Opening Scalp",
                    direction="BULLISH" if tr.side == "CALL" else "BEARISH",
                    order_side="DEBIT",
                    contract=tr.contract,
                    entry_time_cst=tr.entry_time_cst,
                    exit_time_cst=tr.exit_time_cst,
                    entry_mins_cst=ent_m,
                    exit_mins_cst=max(ent_m + 1, ext_m),
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.spot_entry, 2),
                    entry_price=round(tr.entry_ask, 2),
                    exit_value=round(tr.exit_bid, 2),
                    max_risk_contract=round(max(50.0, tr.entry_outlay_usd * 0.28), 2),
                    limit_pnl=round(tr.net_pnl, 2),
                    natural_pnl=round(tr.net_pnl, 2),
                    exit_reason=tr.exit_reason,
                    is_win=tr.won,
                    detail_note=(
                        f"{tr.side} · OptB ${tr.option_b_pnl:+,.0f} (OptA ${tr.option_a_pnl:+,.0f}) · "
                        f"KER {tr.ker:.2f} · VIX {tr.vix:.1f}"
                    ),
                )
            )
        return out

    if strategy_id == "GAP_UP_TRAP":
        res = run_gap_up_trap_backtest(
            GapUpTrapBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date, width_pts=10.0),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:GAP_UP_TRAP:{idx}",
                    date=tr.date,
                    strategy_id="GAP_UP_TRAP",
                    strategy_label="Gap-Up Trap",
                    direction="BEARISH",
                    order_side="CREDIT",
                    contract=tr.contract,
                    entry_time_cst="09:30 CST",
                    exit_time_cst="15:00 CST",
                    entry_mins_cst=570,
                    exit_mins_cst=900,
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.spot_settle, 2),
                    entry_price=round(tr.credit_cob, 2),
                    exit_value=round(max(0.0, tr.credit_cob - tr.limit_pnl / 100.0), 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_nat_usd), 2),
                    limit_pnl=round(tr.limit_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason="CASH_SETTLE",
                    is_win=tr.won,
                    detail_note=f"Gap {tr.gap_pct:+.2f}% · Spot < IB VWAP {tr.ib_vwap:,.1f} · CW {tr.call_wall:,.0f}",
                )
            )
        return out

    if strategy_id == "OVERNIGHT_FEAR_DIP":
        res = run_overnight_fear_dip_backtest(
            OvernightFearDipBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date, width_pts=10.0),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:OVERNIGHT_FEAR_DIP:{idx}",
                    date=tr.date,
                    strategy_id="OVERNIGHT_FEAR_DIP",
                    strategy_label="Overnight Fear-Dip 1DTE",
                    direction="BULLISH",
                    order_side="CREDIT",
                    contract=tr.contract,
                    entry_time_cst="14:50 CST",
                    exit_time_cst="15:00 CST (T+1)",
                    entry_mins_cst=890,
                    exit_mins_cst=900,
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.spot_settle, 2),
                    entry_price=round(tr.credit_cob, 2),
                    exit_value=round(max(0.0, tr.credit_cob - tr.limit_pnl / 100.0), 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_nat_usd), 2),
                    limit_pnl=round(tr.limit_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason=f"T+1_CASH_SETTLE ({tr.expiration})",
                    is_win=tr.won,
                    detail_note=f"Ret {tr.day_ret_pct:+.2f}% · >= SMA200 {tr.sma200:,.1f} · VIX {tr.vix:.1f} · Exp {tr.expiration}",
                )
            )
        return out

    if strategy_id == "MID_MORNING_GEX":
        res = run_mid_morning_gex_backtest(
            MidMorningBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 600 if tr.tranche == "M1_1000_BCS" else 630)
            ext_m = _parse_cst_time_to_mins(tr.exit_time_cst, 900)
            r_ch = "C" if tr.option_type == "CALL" else "P"
            contract = f"Sell {_fk(tr.short_strike)}{r_ch} / Buy {_fk(tr.long_strike)}{r_ch} ({int(tr.width_pts)}w)"
            note = (
                f"M1 10:00 BCS · RetOpen {tr.ret_open_pct:+.2f}% · VIX {tr.vix:.1f}"
                if tr.tranche == "M1_1000_BCS"
                else f"M2 10:30 Euro-Close BPS · 3d VIX Δ {(tr.dvix_3d or 0.0):+.2f} · VIX {tr.vix:.1f}"
            )
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:MID_MORNING_GEX:{tr.tranche}:{idx}",
                    date=tr.date,
                    strategy_id="MID_MORNING_GEX",
                    strategy_label="Mid-Morning GEX",
                    direction=tr.direction,
                    order_side="CREDIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst=_fmt_mins_cst(ext_m),
                    entry_mins_cst=ent_m,
                    exit_mins_cst=max(ent_m, ext_m),
                    spot_entry=round(tr.entry_spot, 2),
                    spot_exit=round(tr.eod_spot, 2),
                    entry_price=round(tr.credit_cob_usd / 100.0, 2),
                    exit_value=round((tr.credit_cob_usd - tr.cob_pnl) / 100.0, 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_nat_usd), 2),
                    limit_pnl=round(tr.cob_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason=tr.exit_reason,
                    is_win=tr.natural_pnl > 0.0,
                    detail_note=note,
                )
            )
        return out

    if strategy_id == "CONVEX_CALL_1DTE":
        res = run_convex_call_1dte_backtest(
            ConvexCallBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = 630 if tr.tranche == "C2_DOWN3D_1030" else 885
            ext_m = 900
            contract = f"Buy {tr.expiration} {_fk(tr.strike)}C (1DTE)"
            note = (
                f"{tr.tranche_label} · Exit {tr.exit_time_cst} ({tr.exit_reason}) · Peak {tr.peak_mult:.1f}x · XSP ~${tr.xsp_est_cost_usd:,.0f}"
            )
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:CONVEX_CALL_1DTE:{tr.tranche}:{idx}",
                    date=tr.date,
                    strategy_id="CONVEX_CALL_1DTE",
                    strategy_label="1DTE Convex Calls",
                    direction="BULLISH",
                    order_side="DEBIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst=tr.exit_time_cst,
                    entry_mins_cst=ent_m,
                    exit_mins_cst=ext_m,
                    spot_entry=round(tr.entry_spot, 2),
                    spot_exit=round(tr.exit_spot, 2),
                    entry_price=round(tr.entry_ask_usd / 100.0, 2),
                    exit_value=round(tr.exit_val_usd / 100.0, 2),
                    max_risk_contract=round(max(1.0, tr.entry_ask_usd), 2),
                    limit_pnl=round(tr.mid_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason=tr.exit_reason,
                    is_win=tr.natural_pnl > 0.0,
                    detail_note=note,
                )
            )
        return out

    if strategy_id == "VERTICAL_DESK":
        res = run_vertical_desk_backtest(
            VerticalDeskBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 570)
            ext_m = _parse_cst_time_to_mins(tr.exit_time_cst, 900)
            r_ch = tr.option_type[0]
            if tr.order_side == "CREDIT":
                prefix = "BC" if r_ch == "C" else "BP"
                contract = f"{prefix} {_fk(tr.short_strike)}/{_fk(tr.long_strike)}{r_ch} (10w)"
            else:
                contract = f"Buy {_fk(tr.long_strike)}{r_ch} / Sell {_fk(tr.short_strike)}{r_ch} (10w)"
            direction = "BULLISH" if tr.family in ("CALL_DEBIT", "PUT_CREDIT") else "BEARISH"
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:VERTICAL_DESK:{tr.tranche}:{idx}",
                    date=tr.date,
                    strategy_id="VERTICAL_DESK",
                    strategy_label="Vertical Spread Desk",
                    direction=direction,
                    order_side=tr.order_side,
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst=_fmt_mins_cst(ext_m),
                    entry_mins_cst=ent_m,
                    exit_mins_cst=max(ent_m, ext_m),
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.settle_spot, 2),
                    entry_price=round(tr.max_risk_nat_usd / 100.0, 2),
                    exit_value=round((tr.max_risk_nat_usd + tr.cob_pnl) / 100.0, 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_nat_usd), 2),
                    limit_pnl=round(tr.cob_pnl, 2),
                    natural_pnl=round(tr.nat_pnl, 2),
                    exit_reason=tr.exit_reason,
                    is_win=tr.win,
                    detail_note=f"{tr.tranche_label} · P/C OI {tr.pc_oi_ratio:.2f}",
                )
            )
        return out

    if strategy_id == "WALL_BREAK":
        res = run_wall_break_backtest(
            WallBreakBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.fill_time_cst, 750)
            contract = f"Buy {_fk(tr.long_strike)}{tr.right} / Sell {_fk(tr.short_strike)}{tr.right} ({int(tr.wing_width)}w)"
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:WALL_BREAK:{idx}",
                    date=tr.date,
                    strategy_id="WALL_BREAK",
                    strategy_label="Wall-Break Debit",
                    direction="BULLISH" if tr.right == "C" else "BEARISH",
                    order_side="DEBIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst="15:00 CST",
                    entry_mins_cst=ent_m,
                    exit_mins_cst=900,
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.settle_spot, 2),
                    entry_price=round(tr.debit_limit, 2),
                    exit_value=round(tr.payout, 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_contract), 2),
                    limit_pnl=round(tr.limit_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason="CASH_SETTLED",
                    is_win=tr.is_win,
                    detail_note=f"Wall {tr.wall_level:.0f} • Pack S",
                )
            )
        return out

    if strategy_id == "CROWDED_FLOW":
        res = run_crowded_flow_backtest(
            CrowdedFlowBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date),
            cache_dir=cache_dir,
            live_ticks_dir=live_ticks_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 840)
            contract = f"{_fk(tr.short_strike)}/{_fk(tr.long_strike)}{tr.right} ({int(tr.wing_width)}w)"
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:CROWDED_FLOW:{idx}",
                    date=tr.date,
                    strategy_id="CROWDED_FLOW",
                    strategy_label="Crowded-Flow Fade",
                    direction="BULLISH" if "BULL" in str(tr.direction).upper() else "BEARISH",
                    order_side="CREDIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst="15:00 CST",
                    entry_mins_cst=ent_m,
                    exit_mins_cst=900,
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.settle_spot, 2),
                    entry_price=round(tr.credit_limit, 2),
                    exit_value=round(tr.payout, 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_contract), 2),
                    limit_pnl=round(tr.limit_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason="CASH_SETTLED",
                    is_win=tr.is_win,
                    detail_note=f"OFI {tr.aggr_ofi_15m:+,.0f} Δ",
                )
            )
        return out

    if strategy_id == "LAST_30_MINS":
        res = run_last30m_backtest(
            Last30mBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            ent_m = _parse_cst_time_to_mins(tr.entry_time_cst, 870)
            prefix = "BC" if tr.right == "C" else "BP"
            contract = f"{prefix} {_fk(tr.short_strike)}/{_fk(tr.long_strike)}{tr.right} ({int(tr.wing_width)}w)"
            max_risk = round(max(1.0, (tr.wing_width - tr.credit_limit) * 100.0 + 2.60), 2)
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:LAST_30_MINS:{idx}",
                    date=tr.date,
                    strategy_id="LAST_30_MINS",
                    strategy_label="Last 30 Mins",
                    direction="BULLISH" if tr.right == "P" else "BEARISH",
                    order_side="CREDIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst="15:00 CST",
                    entry_mins_cst=ent_m,
                    exit_mins_cst=900,
                    spot_entry=round(tr.spot_entry, 2),
                    spot_exit=round(tr.settle_spot, 2),
                    entry_price=round(tr.credit_limit, 2),
                    exit_value=round(tr.payout, 2),
                    max_risk_contract=max_risk,
                    limit_pnl=round(tr.limit_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason="CASH_SETTLED",
                    is_win=tr.is_win,
                    detail_note="Pack H-Clean A",
                )
            )
        return out

    if strategy_id == "POST_MOC":
        res = run_last10m_backtest(
            Last10mBacktestRequest(
                ticker=ticker,
                start_date=start_date,
                end_date=end_date,
                side_mode="BEAR_CALL_ONLY",
            ),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            contract = f"{_fk(tr.short_strike)}/{_fk(tr.long_strike)}{tr.right} ({int(tr.wing_width)}w)"
            dq = " · d-Quote Rev" if tr.dquote_reversal else ""
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:POST_MOC:{idx}",
                    date=tr.date,
                    strategy_id="POST_MOC",
                    strategy_label="Last 10 Mins (Post-MOC)",
                    direction="BULLISH" if tr.direction == "BULL_PUT" else "BEARISH",
                    order_side="CREDIT",
                    contract=contract,
                    entry_time_cst="14:51 CST",
                    exit_time_cst="15:00 CST",
                    entry_mins_cst=891,
                    exit_mins_cst=900,
                    spot_entry=round(tr.spot_1451, 2),
                    spot_exit=round(tr.settle_spot, 2),
                    entry_price=round(tr.credit_limit, 2),
                    exit_value=round(tr.payout, 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_contract), 2),
                    limit_pnl=round(tr.limit_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason="CASH_SETTLED",
                    is_win=tr.is_win,
                    detail_note=f"MOC {tr.moc_shock_pts:+.1f}p{dq}",
                )
            )
        return out

    if strategy_id == "LAST_5_MINS":
        res = run_last5m_backtest(
            Last5mBacktestRequest(ticker=ticker, start_date=start_date, end_date=end_date),
            cache_dir=cache_dir,
        )
        for idx, tr in enumerate(res.trades):
            contract = f"{_fk(tr.short_strike)}/{_fk(tr.long_strike)}{tr.right} ({int(tr.wing_width)}w)"
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{tr.date}:LAST_5_MINS:{idx}",
                    date=tr.date,
                    strategy_id="LAST_5_MINS",
                    strategy_label="Last 5 Mins (d-Quote)",
                    direction="BULLISH" if tr.direction == "BULL_PUT" else "BEARISH",
                    order_side="CREDIT",
                    contract=contract,
                    entry_time_cst="14:56 CST",
                    exit_time_cst="15:00 CST",
                    entry_mins_cst=896,
                    exit_mins_cst=900,
                    spot_entry=round(tr.spot_1456, 2),
                    spot_exit=round(tr.settle_spot, 2),
                    entry_price=round(tr.credit_limit, 2),
                    exit_value=round(tr.payout, 2),
                    max_risk_contract=round(max(1.0, tr.max_risk_contract), 2),
                    limit_pnl=round(tr.limit_pnl, 2),
                    natural_pnl=round(tr.natural_pnl, 2),
                    exit_reason="CASH_SETTLED",
                    is_win=tr.is_win,
                    detail_note=f"{tr.dquote_type} ({tr.bar55_pts:+.1f}p)",
                )
            )
        return out

    return out


def compute_peak_concurrent_risk(
    trades: list[ConsolidatedHistoricalTrade],
) -> tuple[float, int, Optional[str], Optional[str], float]:
    """Exact sweep-line calculation of Peak Concurrent Capital / Risk across overlapping intraday positions."""
    by_day: dict[str, list[ConsolidatedHistoricalTrade]] = defaultdict(list)
    for t in trades:
        by_day[t.date].append(t)

    peak_risk = 0.0
    peak_pos = 0
    peak_date: Optional[str] = None
    peak_time: Optional[str] = None
    day_peaks: list[float] = []

    for d_str, d_trades in sorted(by_day.items()):
        events: list[tuple[float, int, float, int]] = []
        for t in d_trades:
            # Put entries (type 0) slightly before exits (type 1) at the same minute to reflect true overlap
            events.append((float(t.entry_mins_cst), 0, t.max_risk_contract, 1))
            events.append((float(max(t.entry_mins_cst, t.exit_mins_cst)) + 0.1, 1, -t.max_risk_contract, -1))
        events.sort(key=lambda x: (x[0], x[1]))
        cur_risk = 0.0
        cur_pos = 0
        d_peak_risk = 0.0
        for t_m, _etype, d_risk, d_pos in events:
            cur_risk = max(0.0, cur_risk + d_risk)
            cur_pos = max(0, cur_pos + d_pos)
            if cur_risk > d_peak_risk:
                d_peak_risk = cur_risk
            if cur_risk > peak_risk or (abs(cur_risk - peak_risk) < 1e-6 and cur_pos > peak_pos):
                peak_risk = cur_risk
                peak_pos = cur_pos
                peak_date = d_str
                peak_time = _fmt_mins_cst(int(t_m))
        if d_peak_risk > 0.0:
            day_peaks.append(d_peak_risk)

    avg_day_peak = round(sum(day_peaks) / len(day_peaks), 2) if day_peaks else 0.0
    return round(peak_risk, 2), peak_pos, peak_date, peak_time, avg_day_peak


async def run_consolidated_alerts_backtest(
    req: ConsolidatedBacktestRequest,
    *,
    cache_dir: Path,
    sim_manager: Any = None,
    live_ticks_dir: Optional[Path] = None,
) -> ConsolidatedBacktestResponse:
    """Run all selected desks (default all 10) over [start_date, end_date] and build unified portfolio analytics."""
    t_upper = req.ticker.strip().upper() or "SPX"
    all_dates = _list_cached_parquet_dates(t_upper, cache_dir)
    selected: list[ConsolidatedStrategyId] = (
        [s for s in ALL_CONSOLIDATED_STRATEGIES if s in set(req.strategies)]
        if req.strategies
        else list(ALL_CONSOLIDATED_STRATEGIES)
    )

    if not all_dates:
        today_s = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        return ConsolidatedBacktestResponse(
            ticker=t_upper,
            start_date=req.start_date or today_s,
            end_date=req.end_date or today_s,
            active_strategies=selected,
            summary=ConsolidatedBacktestSummary(),
        )

    avail_start, avail_end = all_dates[0], all_dates[-1]
    start_d = (req.start_date or "").strip() or avail_start
    end_d = (req.end_date or "").strip() or avail_end
    date.fromisoformat(start_d)
    date.fromisoformat(end_d)
    if start_d > end_d:
        raise ValueError("start_date must be on or before end_date.")

    target_dates = [d for d in all_dates if start_d <= d <= end_d]
    if not target_dates:
        return ConsolidatedBacktestResponse(
            ticker=t_upper,
            start_date=start_d,
            end_date=end_d,
            available_start_date=avail_start,
            available_end_date=avail_end,
            active_strategies=selected,
            summary=ConsolidatedBacktestSummary(),
        )

    # Fast RAM response cache (auto-invalidates when cache_dir, Crowded-Flow files, or VWAP Theta config update)
    cf_sig = (
        _crowded_flow_cache_signature(t_upper, cache_dir, live_ticks_dir)
        if "CROWDED_FLOW" in selected
        else (0, 0, 0, 0)
    )
    if "VWAP_THETA" in selected:
        _vt_c = load_saved_vwap_theta_config(cache_dir.parent)
        vt_sig: tuple[Any, ...] = (
            "bc_bp_v2",
            int(_vt_c.width_pts),
            int(_vt_c.delta_tier),
            _vt_c.guardrail_mode,
            _vt_c.exit_mode,
            bool(_vt_c.enable_0935),
            bool(_vt_c.enable_1300),
        )
    else:
        vt_sig = ()
    bt_cache_key = (
        str(cache_dir.resolve()),
        str(live_ticks_dir.resolve()) if live_ticks_dir is not None else "",
        t_upper,
        target_dates[0],
        tuple(selected),
        target_dates[-1],
        len(all_dates),
        cf_sig,
        vt_sig,
    )
    with _CONSOLIDATED_BT_CACHE_LOCK:
        cached_resp = _CONSOLIDATED_BT_CACHE.get(bt_cache_key)
        if cached_resp is not None:
            return cached_resp

    disk_cache_path = _disk_bt_cache_path(
        cache_dir,
        ticker=t_upper,
        start_date=target_dates[0],
        end_date=target_dates[-1],
        total_dates=len(all_dates),
        strategies=tuple(selected),
        cf_sig=cf_sig,
        vt_sig=vt_sig,
    )
    disk_resp = await asyncio.to_thread(_load_disk_bt_cache, disk_cache_path)
    if disk_resp is not None:
        with _CONSOLIDATED_BT_CACHE_LOCK:
            if len(_CONSOLIDATED_BT_CACHE) >= 24:
                _CONSOLIDATED_BT_CACHE.clear()
            _CONSOLIDATED_BT_CACHE[bt_cache_key] = disk_resp
        return disk_resp

    # Fast sub-range slice: if the full-history backtest for these exact strategies is already cached
    # (in RAM or on disk), slice its trades to [start_d, end_d] in milliseconds instead of re-scanning Parquet!
    merged: Optional[list[ConsolidatedHistoricalTrade]] = None
    is_sub_range = target_dates[0] > avail_start or target_dates[-1] < avail_end
    if is_sub_range:
        full_bt_key = (
            str(cache_dir.resolve()),
            str(live_ticks_dir.resolve()) if live_ticks_dir is not None else "",
            t_upper,
            avail_start,
            tuple(selected),
            avail_end,
            len(all_dates),
            cf_sig,
            vt_sig,
        )
        full_resp: Optional[ConsolidatedBacktestResponse] = None
        with _CONSOLIDATED_BT_CACHE_LOCK:
            full_resp = _CONSOLIDATED_BT_CACHE.get(full_bt_key)
        if full_resp is None:
            full_disk_path = _disk_bt_cache_path(
                cache_dir,
                ticker=t_upper,
                start_date=avail_start,
                end_date=avail_end,
                total_dates=len(all_dates),
                strategies=tuple(selected),
                cf_sig=cf_sig,
                vt_sig=vt_sig,
            )
            full_resp = await asyncio.to_thread(_load_disk_bt_cache, full_disk_path)
            if full_resp is not None:
                with _CONSOLIDATED_BT_CACHE_LOCK:
                    if len(_CONSOLIDATED_BT_CACHE) >= 24:
                        _CONSOLIDATED_BT_CACHE.clear()
                    _CONSOLIDATED_BT_CACHE[full_bt_key] = full_resp
        if full_resp is not None:
            merged = [
                tr
                for tr in full_resp.trades
                if target_dates[0] <= tr.date <= target_dates[-1]
            ]

    had_desk_errors = False
    if merged is None:
        async with _CONSOLIDATED_SINGLEFLIGHT_LOCK:
            with _CONSOLIDATED_BT_CACHE_LOCK:
                already_built = _CONSOLIDATED_BT_CACHE.get(bt_cache_key)
            if already_built is not None:
                return already_built

            # Shared Per-Strategy Persistent Disk + RAM Trade Cache:
            # Each desk computes (or loads from its per-strategy .pkl cache) once and is reused across
            # 3K Challenge, 5K Challenge, Consolidated All-23, and any date sub-range slice!
            sync_desks = [s for s in selected if s != "LIVE_ALERTS"]
            sequential_mode = os.environ.get("SEQUENTIAL_BT_DESKS", "").strip().lower() in {"1", "true", "yes"}
            desk_results: list[Any] = []
            n_all_dates = len(all_dates)
            s_lo, s_hi = target_dates[0], target_dates[-1]

            def _fetch_one_sync(sid: ConsolidatedStrategyId) -> list[ConsolidatedHistoricalTrade]:
                full_trs = _load_or_compute_full_sync_desk_trades(
                    sid,
                    ticker=t_upper,
                    avail_start=avail_start,
                    avail_end=avail_end,
                    total_dates=n_all_dates,
                    cache_dir=cache_dir,
                    live_ticks_dir=live_ticks_dir,
                    cf_sig=cf_sig,
                    vt_sig=vt_sig,
                )
                if is_sub_range:
                    return [tr for tr in full_trs if s_lo <= tr.date <= s_hi]
                return list(full_trs)

            if sequential_mode:
                for sid in sync_desks:
                    try:
                        res = await asyncio.to_thread(_fetch_one_sync, sid)
                        desk_results.append(res)
                    except Exception as exc:
                        desk_results.append(exc)
                if "LIVE_ALERTS" in selected:
                    try:
                        desk_results.append(
                            await _load_or_build_long_otm_trades(
                                ticker=t_upper,
                                target_dates=target_dates,
                                cache_dir=cache_dir,
                                sim_manager=sim_manager,
                            )
                        )
                    except Exception as exc:
                        desk_results.append(exc)
            else:
                tasks: list[Any] = [asyncio.to_thread(_fetch_one_sync, sid) for sid in sync_desks]
                if "LIVE_ALERTS" in selected:
                    tasks.append(
                        _load_or_build_long_otm_trades(
                            ticker=t_upper,
                            target_dates=target_dates,
                            cache_dir=cache_dir,
                            sim_manager=sim_manager,
                        )
                    )
                desk_results = list(await asyncio.gather(*tasks, return_exceptions=True))
            # Safe post-gather eviction once all parallel desk threads have finished reading day caches
            _evict_raw_desk_day_caches()
            merged = []
            for res in desk_results:
                if isinstance(res, list):
                    merged.extend(tr for tr in res if is_us_trading_day(tr.date))
                elif isinstance(res, BaseException):
                    had_desk_errors = True
                    logger.error("Consolidated desk backtest failed during gather: %s", res)

    # Sort chronologically by (date, entry_mins_cst, exit_mins_cst, strategy_id)
    merged.sort(key=lambda t: (t.date, t.entry_mins_cst, t.exit_mins_cst, t.strategy_id))

    # Build cumulative equity, quarterly, monthly, and per-day equity curve
    cum_lim = cum_nat = peak_eq = max_dd = 0.0
    cur_cl = max_cl = 0
    by_day_trades: dict[str, list[ConsolidatedHistoricalTrade]] = defaultdict(list)
    monthly_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})
    quarterly_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})
    by_strat: dict[ConsolidatedStrategyId, list[ConsolidatedHistoricalTrade]] = defaultdict(list)

    for tr in merged:
        cum_lim = round(cum_lim + tr.limit_pnl, 2)
        cum_nat = round(cum_nat + tr.natural_pnl, 2)
        tr.cumulative_limit_pnl = cum_lim
        peak_eq = max(peak_eq, cum_lim)
        max_dd = min(max_dd, cum_lim - peak_eq)
        if tr.is_win:
            cur_cl = 0
        else:
            cur_cl += 1
            max_cl = max(max_cl, cur_cl)

        by_day_trades[tr.date].append(tr)
        by_strat[tr.strategy_id].append(tr)

        mo = tr.date[:7]
        qk = f"{tr.date[:4]}Q{(int(tr.date[5:7]) - 1) // 3 + 1}"
        monthly_map[mo]["trades"] += 1
        monthly_map[mo]["wins"] += 1 if tr.is_win else 0
        monthly_map[mo]["lim"] += tr.limit_pnl
        monthly_map[mo]["nat"] += tr.natural_pnl

        quarterly_map[qk]["trades"] += 1
        quarterly_map[qk]["wins"] += 1 if tr.is_win else 0
        quarterly_map[qk]["lim"] += tr.limit_pnl
        quarterly_map[qk]["nat"] += tr.natural_pnl

    # Daily equity curve across all target_dates
    equity_curve: list[Last30mEquityPoint] = []
    daily_lim_vals: list[float] = []
    run_lim = run_nat = 0.0
    for ds in target_dates:
        _ = monthly_map[ds[:7]]
        d_trs = by_day_trades.get(ds) or []
        d_lim = round(sum(t.limit_pnl for t in d_trs), 2)
        d_nat = round(sum(t.natural_pnl for t in d_trs), 2)
        run_lim = round(run_lim + d_lim, 2)
        run_nat = round(run_nat + d_nat, 2)
        daily_lim_vals.append(d_lim)
        equity_curve.append(
            Last30mEquityPoint(
                date=ds,
                daily_limit_pnl=d_lim,
                cumulative_limit_pnl=run_lim,
                cumulative_natural_pnl=run_nat,
                is_win=(d_lim > 0.0) if d_trs else None,
            )
        )

    n = len(merged)
    wins = sum(1 for t in merged if t.is_win)
    losses = n - wins
    lim_vals = [t.limit_pnl for t in merged]
    gp = sum(x for x in lim_vals if x > 0.0)
    gl = abs(sum(x for x in lim_vals if x < 0.0))
    pf = round(gp / gl, 2) if gl > 0.0 else (99.0 if gp > 0.0 else 0.0)
    mean_tr = (cum_lim / n) if n > 0 else 0.0
    sd_tr = math.sqrt(sum((x - mean_tr) ** 2 for x in lim_vals) / max(1, n - 1)) if n > 1 else 0.0
    t_stat = round(mean_tr / (sd_tr / math.sqrt(n)), 2) if sd_tr > 0.0 else 0.0

    nd = len(daily_lim_vals)
    md = (sum(daily_lim_vals) / nd) if nd > 0 else 0.0
    sdd = math.sqrt(sum((x - md) ** 2 for x in daily_lim_vals) / max(1, nd - 1)) if nd > 1 else 0.0
    sharpe = round((md / sdd) * math.sqrt(252.0), 2) if sdd > 0.0 else 0.0

    green_months = sum(1 for v in monthly_map.values() if v["lim"] > 0.0)
    peak_risk, peak_pos, peak_dt, peak_tm, avg_day_peak = compute_peak_concurrent_risk(merged)

    # Strategy Attribution Leaderboard
    attributions: list[ConsolidatedStrategyAttribution] = []
    for sid in selected:
        s_trs = by_strat.get(sid) or []
        sn = len(s_trs)
        sw = sum(1 for t in s_trs if t.is_win)
        sl = sn - sw
        s_lim = round(sum(t.limit_pnl for t in s_trs), 2)
        s_nat = round(sum(t.natural_pnl for t in s_trs), 2)
        s_gp = sum(t.limit_pnl for t in s_trs if t.limit_pnl > 0.0)
        s_gl = abs(sum(t.limit_pnl for t in s_trs if t.limit_pnl < 0.0))
        s_pf = round(s_gp / s_gl, 2) if s_gl > 0.0 else (99.0 if s_gp > 0.0 else 0.0)
        s_eq = s_pk = s_dd = 0.0
        for t in s_trs:
            s_eq += t.limit_pnl
            s_pk = max(s_pk, s_eq)
            s_dd = min(s_dd, s_eq - s_pk)
        share_pct = round(100.0 * s_lim / cum_lim, 1) if abs(cum_lim) > 1e-6 else 0.0
        attributions.append(
            ConsolidatedStrategyAttribution(
                strategy_id=sid,
                strategy_label=STRATEGY_DISPLAY_META[sid][0],
                trades=sn,
                wins=sw,
                losses=sl,
                win_rate_pct=round(100.0 * sw / sn, 1) if sn > 0 else 0.0,
                limit_pnl=s_lim,
                natural_pnl=s_nat,
                profit_factor=s_pf,
                max_drawdown=round(s_dd, 2),
                avg_trade_pnl=round(s_lim / sn, 2) if sn > 0 else 0.0,
                avg_max_risk=round(sum(t.max_risk_contract for t in s_trs) / sn, 2) if sn > 0 else 0.0,
                share_of_pnl_pct=share_pct,
            )
        )
    attributions.sort(key=lambda a: a.limit_pnl, reverse=True)

    summary = ConsolidatedBacktestSummary(
        total_days_scanned=len(target_dates),
        active_days=len(by_day_trades),
        total_trades=n,
        wins=wins,
        losses=losses,
        win_rate_pct=round(100.0 * wins / n, 1) if n > 0 else 0.0,
        total_limit_pnl=cum_lim,
        total_natural_pnl=cum_nat,
        avg_trade_limit_pnl=round(mean_tr, 2),
        profit_factor=pf,
        max_drawdown=round(max_dd, 2),
        t_stat=t_stat,
        sharpe_ratio=sharpe,
        green_months=green_months,
        total_months=len(monthly_map),
        max_consecutive_losses=max_cl,
        peak_concurrent_risk=peak_risk,
        peak_concurrent_positions=peak_pos,
        peak_concurrent_date=peak_dt,
        peak_concurrent_time_cst=peak_tm,
        avg_daily_peak_risk=avg_day_peak,
    )

    quarterly = [
        Last30mPeriodPnl(
            period=k,
            trades=v["trades"],
            wins=v["wins"],
            limit_pnl=round(v["lim"], 2),
            natural_pnl=round(v["nat"], 2),
        )
        for k, v in sorted(quarterly_map.items())
    ]
    monthly = [
        Last30mPeriodPnl(
            period=k,
            trades=v["trades"],
            wins=v["wins"],
            limit_pnl=round(v["lim"], 2),
            natural_pnl=round(v["nat"], 2),
        )
        for k, v in sorted(monthly_map.items())
    ]

    resp = ConsolidatedBacktestResponse(
        ticker=t_upper,
        start_date=target_dates[0],
        end_date=target_dates[-1],
        available_start_date=avail_start,
        available_end_date=avail_end,
        active_strategies=selected,
        summary=summary,
        strategy_attribution=attributions,
        quarterly=quarterly,
        monthly=monthly,
        equity_curve=equity_curve,
        trades=list(reversed(merged)),
    )
    if not had_desk_errors:
        with _CONSOLIDATED_BT_CACHE_LOCK:
            if len(_CONSOLIDATED_BT_CACHE) >= 24:
                _CONSOLIDATED_BT_CACHE.clear()
            _CONSOLIDATED_BT_CACHE[bt_cache_key] = resp
        await asyncio.to_thread(_save_disk_bt_cache, disk_cache_path, resp)
    return resp


async def prewarm_challenge_historical_caches(
    *,
    cache_dir: Path,
    ticker: str = "SPX",
    sim_manager: Any = None,
    live_ticks_dir: Optional[Path] = None,
) -> dict[str, float]:
    """Pre-warm both 3K Challenge and 5K Challenge full-history backtest caches in RAM & on disk."""
    import time

    timings: dict[str, float] = {}
    for label, strats in (
        ("3K", THREE_K_CHALLENGE_STRATEGIES),
        ("5K", FIVE_K_CHALLENGE_STRATEGIES),
    ):
        t0 = time.perf_counter()
        await run_consolidated_alerts_backtest(
            ConsolidatedBacktestRequest(ticker=ticker, strategies=strats),
            cache_dir=cache_dir,
            sim_manager=sim_manager,
            live_ticks_dir=live_ticks_dir,
        )
        timings[label] = round(time.perf_counter() - t0, 3)
    return timings


def _load_day_timeline_bars(
    *,
    ticker: str,
    target_date: str,
    cache_dir: Path,
    live_ticks_dir: Path,
) -> tuple[Last30mDataSource, list[ConsolidatedSimBar]]:
    """Load full-day 08:30-15:00 CST 1-minute SPX/VIX/VIX1D bars for Simulated Consolidated replay."""
    t_upper = ticker.strip().upper() or "SPX"
    day_dir = cache_dir / f"{t_upper}_{target_date}_1m"
    bars_path = day_dir / "bars.parquet"
    chains_path = day_dir / "chains.parquet"

    if bars_path.exists() and chains_path.exists():
        bars_df = pl.read_parquet(bars_path).sort("bar_epoch")
        if not bars_df.is_empty():
            bars_out: list[ConsolidatedSimBar] = []
            for idx, r in enumerate(bars_df.iter_rows(named=True)):
                ep = int(r["bar_epoch"])
                dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                mins = dt_c.hour * 60 + dt_c.minute
                bars_out.append(
                    ConsolidatedSimBar(
                        bar_index=idx,
                        time_epoch=ep,
                        time_cst=dt_c.strftime("%H:%M CST"),
                        mins_cst=mins,
                        spot=round(float(r["close"]), 2),
                        vix=round(float(r["vix"]), 2),
                        vix1d=round(float(r["vix1d"]), 2),
                    )
                )
            return "THETADATA_CACHE", bars_out

    # Fallback to recorded live ticks
    t_file = live_ticks_dir / f"{t_upper}_{target_date}_ticks.jsonl"
    if t_file.exists():
        by_min: dict[int, tuple[float, float, float]] = {}
        with t_file.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                    m_ep = (int(obj["epoch"]) // 60) * 60
                    by_min[m_ep] = (float(obj["spot"]), float(obj["vix"]), float(obj["vix1d"]))
                except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                    continue
        if by_min:
            bars_out = []
            for idx, m_ep in enumerate(sorted(by_min.keys())):
                sp, vx, v1d = by_min[m_ep]
                dt_c = datetime.fromtimestamp(m_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                bars_out.append(
                    ConsolidatedSimBar(
                        bar_index=idx,
                        time_epoch=m_ep,
                        time_cst=dt_c.strftime("%H:%M CST"),
                        mins_cst=dt_c.hour * 60 + dt_c.minute,
                        spot=round(sp, 2),
                        vix=round(vx, 2),
                        vix1d=round(v1d, 2),
                    )
                )
            return "RECORDED_LIVE", bars_out

    return "EMPTY", []


_VERT_CONTRACT_RE = re.compile(
    r"(?:(?:Buy|Sell)\s+)?(\d+(?:\.\d+)?)(?:[CP])?\s*/\s*(?:(?:Buy|Sell)\s+)?(\d+(?:\.\d+)?)([CP])",
    re.IGNORECASE,
)
_DOLLAR_NUM_RE = re.compile(r"\$([0-9,]+(?:\.\d+)?)")


def _parse_first_dollar(text: str, default: float = 0.0) -> float:
    m = _DOLLAR_NUM_RE.search(text or "")
    if not m:
        return default
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return default


def _settle_vertical_pnl(
    *,
    contract: str,
    order_side: str,
    entry_price: float,
    settle_spot: float,
    fee: float = 2.60,
) -> tuple[float, float]:
    """Compute (payout, limit_pnl) for a 2-leg vertical spread at 15:00 CST cash settle."""
    m = _VERT_CONTRACT_RE.search(contract or "")
    if not m or settle_spot <= 0.0:
        return 0.0, 0.0
    k1 = float(m.group(1))
    k2 = float(m.group(2))
    right = m.group(3).upper()
    if order_side == "CREDIT":
        # k1 = short strike, k2 = long strike
        if right == "P":
            payout = max(0.0, k1 - settle_spot) - max(0.0, k2 - settle_spot)
        else:
            payout = max(0.0, settle_spot - k1) - max(0.0, settle_spot - k2)
        pnl = round((entry_price - payout) * 100.0 - fee, 2)
    else:
        # DEBIT: k1 = long strike, k2 = short strike
        if right == "P":
            payout = max(0.0, k1 - settle_spot) - max(0.0, k2 - settle_spot)
        else:
            payout = max(0.0, settle_spot - k1) - max(0.0, settle_spot - k2)
        pnl = round((payout - entry_price) * 100.0 - fee, 2)
    return round(max(0.0, payout), 2), pnl


async def _load_recorded_live_sqlite_alerts(
    *,
    ticker: str,
    target_date: str,
    settle_spot: float,
    selected: set[ConsolidatedStrategyId],
    db: Any,
) -> list[ConsolidatedHistoricalTrade]:
    """Fallback when Parquet is unavailable for a RECORDED_LIVE day: normalize alerts logged in SQLite."""
    if db is None:
        return []
    t_upper = ticker.strip().upper() or "SPX"
    out: list[ConsolidatedHistoricalTrade] = []

    # 1. Live alert trades (LIVE_ALERTS Long OTM & IRON_CONDOR)
    try:
        live_rows = await db.get_live_alerts(trade_date=target_date, ticker=t_upper)
    except Exception:
        live_rows = []
    for row in live_rows:
        sid: ConsolidatedStrategyId = "IRON_CONDOR" if row.strategy == "IRON_CONDOR" else "LIVE_ALERTS"
        if sid not in selected:
            continue
        ent_dt = datetime.fromisoformat(row.triggered_at.replace("Z", "+00:00"))
        if ent_dt.tzinfo is None:
            ent_dt = ent_dt.replace(tzinfo=timezone.utc)
        ent_cst = ent_dt.astimezone(CENTRAL_TZ)
        ent_m = ent_cst.hour * 60 + ent_cst.minute
        if row.closed_at:
            ext_dt = datetime.fromisoformat(row.closed_at.replace("Z", "+00:00"))
            if ext_dt.tzinfo is None:
                ext_dt = ext_dt.replace(tzinfo=timezone.utc)
            ext_cst = ext_dt.astimezone(CENTRAL_TZ)
            ext_m = ext_cst.hour * 60 + ext_cst.minute
        else:
            ext_m = 900
        pnl = round(float(row.profit_loss_contract or 0.0), 2)
        is_ic = sid == "IRON_CONDOR"
        max_risk = round(max(1.0, (10.0 - float(row.entry_price)) * 100.0 + 5.20), 2) if is_ic else round(max(1.0, float(row.entry_price) * 100.0 + 2.60), 2)
        out.append(
            ConsolidatedHistoricalTrade(
                id=f"{target_date}:{sid}:db:{row.id}",
                date=target_date,
                strategy_id=sid,
                strategy_label=STRATEGY_DISPLAY_META[sid][0],
                direction="NEUTRAL" if is_ic else ("BULLISH" if "CALL" in row.strategy.upper() else "BEARISH"),
                order_side="CREDIT" if is_ic else "DEBIT",
                contract=row.contract,
                entry_time_cst=_fmt_mins_cst(ent_m),
                exit_time_cst=_fmt_mins_cst(max(ent_m, ext_m)),
                entry_mins_cst=ent_m,
                exit_mins_cst=max(ent_m, ext_m),
                spot_entry=round(float(row.ticker_price_at_alert), 2),
                spot_exit=round(float(row.exit_spot or settle_spot), 2),
                entry_price=round(float(row.entry_price), 2),
                exit_value=round(float(row.exit_price or 0.0), 2),
                max_risk_contract=max_risk,
                limit_pnl=pnl,
                natural_pnl=pnl,
                exit_reason=str(row.exit_reason or ("CASH_SETTLED" if is_ic else "OPEN")),
                is_win=pnl > 0.0,
                detail_note="Recorded Live",
            )
        )

    # 2. Desk alert_events (GAMMA_FLIP, MIDDAY_BUTTERFLY, WALL_BREAK, CROWDED_FLOW, LAST_30_MINS, POST_MOC, LAST_5_MINS, LONG_STRANGLE_ME)
    try:
        recent = await db.get_recent_alerts(limit=300)
    except Exception:
        recent = []

    day_events = [
        ev
        for ev in recent
        if ev.ticker.upper() == t_upper
        and (
            str(ev.details.get("session_date") or "") == target_date
            or str(ev.timestamp or "").startswith(target_date)
        )
    ]
    gf_exits = [
        ev for ev in day_events
        if str(ev.details.get("source_tag") or "").upper() == "GAMMA_FLIP"
        and str(ev.event_type or "").startswith("EXIT_")
    ]

    valid_tags: dict[str, ConsolidatedStrategyId] = {
        "GAMMA_FLIP": "GAMMA_FLIP",
        "MIDDAY_BUTTERFLY": "MIDDAY_BUTTERFLY",
        "MIDDAY_DIAGONAL": "MIDDAY_DIAGONAL",
        "BWB_DESK": "BWB_DESK",
        "NON_ME_STRANGLE": "NON_ME_STRANGLE",
        "CALL_CONDOR_PIN": "CALL_CONDOR_PIN",
        "CALENDAR_DESK": "CALENDAR_DESK",
        "VERTICAL_DESK": "VERTICAL_DESK",
        "OPENING_DIP_FADE": "OPENING_DIP_FADE",
        "MID_MORNING_GEX": "MID_MORNING_GEX",
        "CONVEX_CALL_1DTE": "CONVEX_CALL_1DTE",
        "GAP_UP_TRAP": "GAP_UP_TRAP",
        "OVERNIGHT_FEAR_DIP": "OVERNIGHT_FEAR_DIP",
        "OPENING_BELL_SCALP": "OPENING_BELL_SCALP",
        "VWAP_THETA": "VWAP_THETA",
        "WALL_BREAK": "WALL_BREAK",
        "CROWDED_FLOW": "CROWDED_FLOW",
        "LAST_30_MINS": "LAST_30_MINS",
        "POST_MOC": "POST_MOC",
        "LAST_5_MINS": "LAST_5_MINS",
        "LONG_STRANGLE_ME": "LONG_STRANGLE_ME",
    }

    for ev in day_events:
        if ev.event_type != "NEW_TICKET":
            continue
        tag = str(ev.details.get("source_tag") or "").upper()
        sid_opt = valid_tags.get(tag)
        if sid_opt is None or sid_opt not in selected:
            continue
        d = ev.details
        time_str = str(d.get("triggered_cst") or d.get("time_cst") or "")
        ent_m = _parse_cst_time_to_mins(time_str, 0)
        if ent_m <= 0:
            try:
                dt_e = datetime.fromisoformat(ev.timestamp.replace("Z", "+00:00"))
                if dt_e.tzinfo is None:
                    dt_e = dt_e.replace(tzinfo=timezone.utc)
                dt_c = dt_e.astimezone(CENTRAL_TZ)
                ent_m = dt_c.hour * 60 + dt_c.minute
            except ValueError:
                ent_m = 720

        spot_ent = float(d.get("spot_price") or d.get("spot") or settle_spot or 0.0)
        strat_upper = str(ev.strategy or "").upper()

        if sid_opt == "GAMMA_FLIP":
            ex = gf_exits[0] if gf_exits else None
            ex_d = ex.details if ex else {}
            ext_m = _parse_cst_time_to_mins(str(ex_d.get("exit_time_cst") or ""), 900) if ex else 900
            lim_pnl = float(ex_d.get("exit_limit_pnl") or 0.0) if ex else 0.0
            nat_pnl = float(ex_d.get("exit_natural_pnl") or lim_pnl) if ex else 0.0
            ent_px = float(d.get("entry_limit") or d.get("entry_ask") or 0.0)
            ext_val = float(ex_d.get("exit_bid") or 0.0) if ex else 0.0
            max_risk = float(d.get("stop_loss_risk") or (ent_px * 100.0 + 2.60) or 1.0)
            contract = str(d.get("primary_ticket") or ev.title).split("•")[-1].split("@")[0].strip()
            if ex_d.get("strike") and ex_d.get("right"):
                contract = f"Buy {_fk(float(ex_d['strike']))}{ex_d['right']} (45Δ)"
            out.append(
                ConsolidatedHistoricalTrade(
                    id=f"{target_date}:GAMMA_FLIP:ev:{ev.id}",
                    date=target_date,
                    strategy_id="GAMMA_FLIP",
                    strategy_label="Gamma-Flip Cross",
                    direction="BULLISH" if "CALL" in strat_upper else "BEARISH",
                    order_side="DEBIT",
                    contract=contract,
                    entry_time_cst=_fmt_mins_cst(ent_m),
                    exit_time_cst=_fmt_mins_cst(max(ent_m, ext_m)),
                    entry_mins_cst=ent_m,
                    exit_mins_cst=max(ent_m, ext_m),
                    spot_entry=round(spot_ent, 2),
                    spot_exit=round(settle_spot, 2),
                    entry_price=round(ent_px, 2),
                    exit_value=round(ext_val, 2),
                    max_risk_contract=round(max(1.0, max_risk), 2),
                    limit_pnl=round(lim_pnl, 2),
                    natural_pnl=round(nat_pnl, 2),
                    exit_reason=str(ex_d.get("exit_reason") or "RECORDED_LIVE"),
                    is_win=lim_pnl > 0.0,
                    detail_note="Recorded Live",
                )
            )
            continue

        is_debit = sid_opt in ("WALL_BREAK", "LONG_STRANGLE_ME")
        order_side = "DEBIT" if is_debit else "CREDIT"
        direction = (
            "NEUTRAL"
            if sid_opt in ("MIDDAY_BUTTERFLY", "LONG_STRANGLE_ME")
            else ("BULLISH" if ("BULL" in strat_upper or "CALL" in strat_upper and is_debit) else "BEARISH")
        )
        if sid_opt in ("CROWDED_FLOW", "LAST_30_MINS", "POST_MOC", "LAST_5_MINS"):
            direction = "BULLISH" if "BULL" in strat_upper else "BEARISH"

        contract = str(
            d.get("primary_10w") or d.get("primary_15w") or d.get("primary_20w") or ev.title
        )
        if sid_opt == "WALL_BREAK":
            m_wb = re.search(r"BUY\s+(\d+(?:\.\d+)?)([CP])\s*/\s*SELL\s+(\d+(?:\.\d+)?)([CP])", contract, re.IGNORECASE)
            if m_wb:
                r_ch = m_wb.group(2).upper()
                contract = f"Buy {m_wb.group(1)}{r_ch} / Sell {m_wb.group(3)}{r_ch} (15w)"
            ent_px = float(d.get("debit_limit") or 0.0)
            max_risk = float(d.get("max_risk") or (ent_px * 100.0 + 2.60) or 1.0)
        else:
            ent_px = _parse_first_dollar(str(d.get("credit_10w") or d.get("credit_20w") or ""), 0.0)
            max_risk = _parse_first_dollar(str(d.get("max_risk_10w") or d.get("max_risk_20w") or ""), 800.0)

        if sid_opt in (
            "MIDDAY_BUTTERFLY",
            "LONG_STRANGLE_ME",
            "BWB_DESK",
            "CALL_CONDOR_PIN",
            "NON_ME_STRANGLE",
            "CALENDAR_DESK",
            "MIDDAY_DIAGONAL",
        ):
            rec_pnl = d.get("settled_limit_pnl")
            if rec_pnl is None:
                rec_pnl = d.get("exit_limit_pnl")
            if rec_pnl is not None:
                lim_pnl = round(float(rec_pnl), 2)
                payout = 0.0
            else:
                # Non-vertical structure without recorded exit P&L: do not mis-settle via 2-leg vertical regex
                continue
        else:
            payout, lim_pnl = _settle_vertical_pnl(
                contract=contract,
                order_side=order_side,
                entry_price=ent_px,
                settle_spot=settle_spot,
            )
        out.append(
            ConsolidatedHistoricalTrade(
                id=f"{target_date}:{sid_opt}:ev:{ev.id}",
                date=target_date,
                strategy_id=sid_opt,
                strategy_label=STRATEGY_DISPLAY_META[sid_opt][0],
                direction=direction,  # type: ignore[arg-type]
                order_side=order_side,  # type: ignore[arg-type]
                contract=contract,
                entry_time_cst=_fmt_mins_cst(ent_m),
                exit_time_cst="15:00 CST",
                entry_mins_cst=ent_m,
                exit_mins_cst=900,
                spot_entry=round(spot_ent, 2),
                spot_exit=round(settle_spot, 2),
                entry_price=round(ent_px, 2),
                exit_value=payout,
                max_risk_contract=round(max(1.0, max_risk), 2),
                limit_pnl=lim_pnl,
                natural_pnl=lim_pnl,
                exit_reason="CASH_SETTLED",
                is_win=lim_pnl > 0.0,
                detail_note="Recorded Live",
            )
        )

    return out


async def simulate_consolidated_alerts_day(
    req: ConsolidatedSimRequest,
    *,
    cache_dir: Path,
    live_ticks_dir: Path,
    sim_manager: Any = None,
    db: Any = None,
) -> ConsolidatedSimResponse:
    """Build a unified 08:30-15:00 CST chronological replay of ALL alerts across all 10 desks for one trading day."""
    t_upper = req.ticker.strip().upper() or "SPX"
    target_date = req.date.strip()
    date.fromisoformat(target_date)

    source, bars = _load_day_timeline_bars(
        ticker=t_upper,
        target_date=target_date,
        cache_dir=cache_dir,
        live_ticks_dir=live_ticks_dir,
    )
    if not bars:
        raise LookupError(
            f"No cached 1m or recorded live data found for {t_upper} on {target_date}."
        )

    available = list_consolidated_simulation_dates(t_upper, live_ticks_dir, cache_dir)
    selected: list[ConsolidatedStrategyId] = (
        [s for s in ALL_CONSOLIDATED_STRATEGIES if s in set(req.strategies)]
        if req.strategies
        else list(ALL_CONSOLIDATED_STRATEGIES)
    )

    # Reuse the exact same single-day execution path as Historical when Parquet exists -> guaranteed 1:1 parity!
    # When only RECORDED_LIVE ticks exist (e.g. today before ThetaData EOD archive is published), fall back to SQLite alerts.
    if source == "THETADATA_CACHE":
        bt = await run_consolidated_alerts_backtest(
            ConsolidatedBacktestRequest(
                ticker=t_upper,
                start_date=target_date,
                end_date=target_date,
                strategies=selected,
            ),
            cache_dir=cache_dir,
            sim_manager=sim_manager,
            live_ticks_dir=live_ticks_dir,
        )
        raw_alerts = list(bt.trades)
        # If neither Crowded-Flow OPRA micro cache nor recorded live crowded_flow.jsonl exists for target_date,
        # fall back cleanly to any CROWDED_FLOW alert logged in SQLite for this day rather than silently dropping it.
        cf_micro_path = cache_dir / ".crowded_flow_index_v1" / f"{t_upper}_{target_date}_micro.parquet"
        cf_live_path = live_ticks_dir / f"{t_upper}_{target_date}_crowded_flow.jsonl"
        has_cf_source = cf_micro_path.exists() or (cf_live_path.exists() and cf_live_path.stat().st_size > 0)
        if "CROWDED_FLOW" in selected and not has_cf_source and db is not None:
            cf_fallback = await _load_recorded_live_sqlite_alerts(
                ticker=t_upper,
                target_date=target_date,
                settle_spot=bars[-1].spot,
                selected={"CROWDED_FLOW"},
                db=db,
            )
            raw_alerts.extend(cf_fallback)
    else:
        raw_alerts = await _load_recorded_live_sqlite_alerts(
            ticker=t_upper,
            target_date=target_date,
            settle_spot=bars[-1].spot,
            selected=set(selected),
            db=db,
        )

    # Chronological order (earliest trigger first) for replay timeline
    alerts = sorted(raw_alerts, key=lambda t: (t.entry_mins_cst, t.exit_mins_cst, t.strategy_id))
    by_strat: dict[ConsolidatedStrategyId, list[ConsolidatedHistoricalTrade]] = defaultdict(list)
    for a in alerts:
        by_strat[a.strategy_id].append(a)

    desk_summaries = [
        ConsolidatedSimDeskSummary(
            strategy_id=sid,
            strategy_label=STRATEGY_DISPLAY_META[sid][0],
            window_cst=STRATEGY_DISPLAY_META[sid][1],
            fired_count=len(by_strat.get(sid) or []),
            wins=sum(1 for a in (by_strat.get(sid) or []) if a.is_win),
            limit_pnl=round(sum(a.limit_pnl for a in (by_strat.get(sid) or [])), 2),
            natural_pnl=round(sum(a.natural_pnl for a in (by_strat.get(sid) or [])), 2),
        )
        for sid in selected
    ]

    wins = sum(1 for a in alerts if a.is_win)
    losses = len(alerts) - wins
    tot_lim = round(sum(a.limit_pnl for a in alerts), 2)
    tot_nat = round(sum(a.natural_pnl for a in alerts), 2)
    peak_risk, peak_pos, _, peak_time, _ = compute_peak_concurrent_risk(alerts)

    return ConsolidatedSimResponse(
        ticker=t_upper,
        date=target_date,
        source=source,
        available_dates=available,
        total_bars=len(bars),
        total_alerts=len(alerts),
        wins=wins,
        losses=losses,
        total_limit_pnl=tot_lim,
        total_natural_pnl=tot_nat,
        peak_concurrent_risk=peak_risk,
        peak_concurrent_positions=peak_pos,
        peak_concurrent_time_cst=peak_time,
        desk_summaries=desk_summaries,
        bars=bars,
        alerts=alerts,
    )
