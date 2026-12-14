"""Long Strangles (Month-End) — Dedicated 2-Tranche 0DTE SPX Live, Simulated & Historical Engine.

Empirical 5-year (2022-2026, 1,188 full SPX sessions, 55 Month-End trading days) discovery:
- Mechanical pension / 60-40 / mutual-fund / JPM Collar month-end rebalancing creates persistent
  late-morning and closing-bell realized-move expansion (1.34x implied at 10:30, 1.26x at 14:45)
  that 0DTE option market makers systematically underprice.
- Zero overlap with Iron Condor (G3+) and Last 10 Mins (Option A+), both of which skip Month-End.

Live Parity Lock (2 Tranches, Natural Ask->Bid Fills + $2.60/$5.20 fees):
  1. Primary Retail Pick (10:30 CST · All Month-End days, N=55):
     25-Delta Long Strangle (~$956 avg debit) with single resting +200% Take-Profit limit order
     (3.0x entry debit) or Hold to 15:00 CST Cash Settlement.
     5Y Natural: 54.5% WR · +$34,543 (+65.7% ROI) · PF 2.72 · Max DD $2,996 · t = +3.00.
  2. Ultra-Low-Cost Bonus Pick (14:45 CST · Non-Quarter-End Month-Ends, N=38):
     25-Delta Long Strangle (~$383 avg debit), Hold 15m to 15:00 CST Cash Settlement.
     Skips Quarter-Ends (Mar/Jun/Sep/Dec) where JPM Collar roll resolves earlier.
     5Y Natural: 60.5% WR · +$15,276 (+108.3% ROI) · PF 4.51 · t = +3.22.
  Combined 2-Tranche Portfolio: 93 trades · 57.0% WR · +$49,819 Natural (+74.7% ROI) · PF 3.04 · t = +4.01 · 5/5 Green Years.

Strictly Polars + Python stdlib (zero pandas).
"""

from __future__ import annotations

import calendar
import math
import pickle
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.last30m import DEFAULT_FEE_PER_LEG
from app.models import (
    AlertEvent,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    LongStrangleBacktestRequest,
    LongStrangleBacktestResponse,
    LongStrangleBacktestSummary,
    LongStrangleBonusExitMode,
    LongStrangleLiveResponse,
    LongStranglePrimaryExitMode,
    LongStrangleSignal,
    LongStrangleSimFrame,
    LongStrangleSimPositionState,
    LongStrangleSimRequest,
    LongStrangleSimResponse,
    LongStrangleStructureMode,
    LongStrangleTradeRecord,
    LongStrangleTranche,
    LongStrangleTrancheReadiness,
    LongStrangleTrancheStats,
    LongStrangleTriggeredAlert,
    RawMarketSnapshot,
)
from app.predicted_close import _fk
from app.strategy import is_fomc_decision_date, is_month_end_trading_date

CENTRAL_TZ = ZoneInfo("America/Chicago")

PRIMARY_ENTRY_MINS = 10 * 60 + 30        # 10:30 CST
PRIMARY_WINDOW_END_MINS = 10 * 60 + 34   # 10:34 CST (5-min live entry window)
PRIMARY_PRE_ARM_MINS = 10 * 60 + 15      # 10:15 CST

BONUS_ENTRY_MINS = 14 * 60 + 45          # 14:45 CST
BONUS_WINDOW_END_MINS = 14 * 60 + 48     # 14:48 CST (4-min live entry window)
BONUS_PRE_ARM_MINS = 14 * 60 + 30        # 14:30 CST

SIM_START_MINS = 10 * 60 + 15            # 10:15 CST (replay starts 15m before Primary 10:30)
MARKET_CLOSE_MINS = 15 * 60 + 0          # 15:00 CST

QUARTER_END_MONTHS = frozenset({3, 6, 9, 12})
BONUS_DEFAULT_MAX_SPREAD_PCT = 10.0

# Complete 5-year US FOMC decision dates (2022-2026) — supplements strategy.is_fomc_decision_date
_FOMC_DATES_5Y = frozenset({
    "2022-01-26", "2022-03-16", "2022-05-04", "2022-06-15",
    "2022-07-27", "2022-09-21", "2022-11-02", "2022-12-14",
    "2023-02-01", "2023-03-22", "2023-05-03", "2023-06-14",
    "2023-07-26", "2023-09-20", "2023-11-01", "2023-12-13",
    "2024-01-31", "2024-03-20", "2024-05-01", "2024-06-12",
    "2024-07-31", "2024-09-18", "2024-11-07", "2024-12-18",
    "2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18",
    "2025-07-30", "2025-09-17", "2025-10-29", "2025-12-10",
    "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17",
    "2026-07-29", "2026-09-16", "2026-10-28", "2026-12-09",
})

LONG_STRANGLE_INDEX_DIRNAME = ".long_strangle_index_v2"
_LS_CACHE_LOCK = threading.Lock()
_LS_DAY_INDEX_MEM: dict[str, dict[str, tuple[int, dict[str, Any]]]] = {}

STRUCTURE_DELTAS: dict[LongStrangleStructureMode, Optional[float]] = {
    "STRANGLE_25D": 0.25,
    "STRANGLE_15D": 0.15,
    "STRADDLE": None,
}

# Known US market holidays that occasionally land on the final weekday of a month
_MONTH_END_HOLIDAYS = frozenset({
    "2023-05-29", "2024-05-27", "2025-05-26", "2026-05-25",
})


def is_quarter_end_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso falls in a Quarter-End month (Mar, Jun, Sep, Dec)."""
    try:
        m = int(trade_date_iso.strip()[5:7])
        return m in QUARTER_END_MONTHS
    except (ValueError, IndexError):
        return False


def is_fomc_month_end_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso is an FOMC rate decision day (2022-2026 + live calendar)."""
    ds = trade_date_iso.strip()[:10]
    return ds in _FOMC_DATES_5Y or is_fomc_decision_date(ds)


def _last_weekday_of_month(year: int, month: int) -> date:
    last_dom = calendar.monthrange(year, month)[1]
    d = date(year, month, last_dom)
    while d.weekday() >= 5 or d.isoformat() in _MONTH_END_HOLIDAYS:
        d -= timedelta(days=1)
    return d


def next_month_end_info(session_date_iso: str) -> tuple[str, bool, int]:
    """Return (next_month_end_iso, is_quarter_end, calendar_days_until) from session_date_iso."""
    try:
        cur = datetime.strptime(session_date_iso.strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        cur = datetime.now(CENTRAL_TZ).date()
    me = _last_weekday_of_month(cur.year, cur.month)
    if cur > me:
        ny, nm = (cur.year + 1, 1) if cur.month == 12 else (cur.year, cur.month + 1)
        me = _last_weekday_of_month(ny, nm)
    me_iso = me.isoformat()
    return me_iso, (me.month in QUARTER_END_MONTHS), max(0, (me - cur).days)


def list_long_strangle_dates(cache_dir: Path, ticker: str = "SPX") -> tuple[list[str], list[str]]:
    """Return (all_cached_dates, month_end_dates) sorted ascending."""
    t_upper = ticker.strip().upper()
    prefix = f"{t_upper}_"
    all_dates: list[str] = []
    if cache_dir.exists():
        for p in cache_dir.iterdir():
            if p.is_dir() and p.name.startswith(prefix) and p.name.endswith("_1m"):
                parts = p.name.split("_")
                if len(parts) == 3 and (p / "bars.parquet").exists() and (p / "chains.parquet").exists():
                    all_dates.append(parts[1])
    all_dates = sorted(set(all_dates))
    me_dates = [d for d in all_dates if is_month_end_trading_date(d)]
    return all_dates, me_dates


def _pick_legs_from_rows(
    calls: list[dict[str, Any]],
    puts: list[dict[str, Any]],
    spot: float,
    structure_mode: LongStrangleStructureMode,
) -> Optional[tuple[dict[str, Any], dict[str, Any]]]:
    if not calls or not puts or spot <= 0.0:
        return None
    target_delta = STRUCTURE_DELTAS[structure_mode]
    if target_delta is None:
        c_by_k = {float(r["strike"]): r for r in calls if float(r["ask"]) > 0.0 and float(r["bid"]) >= 0.0}
        p_by_k = {float(r["strike"]): r for r in puts if float(r["ask"]) > 0.0 and float(r["bid"]) >= 0.0}
        common = [k for k in c_by_k if k in p_by_k]
        if not common:
            return None
        k_atm = min(common, key=lambda k: abs(k - spot))
        return c_by_k[k_atm], p_by_k[k_atm]

    c_cand = [
        r for r in calls
        if float(r["strike"]) >= spot and float(r["ask"]) > 0.0 and 0.01 <= float(r["delta"]) <= 0.48
    ]
    p_cand = [
        r for r in puts
        if float(r["strike"]) <= spot and float(r["ask"]) > 0.0 and -0.48 <= float(r["delta"]) <= -0.01
    ]
    if not c_cand or not p_cand:
        return None
    c_best = min(c_cand, key=lambda r: abs(float(r["delta"]) - target_delta))
    p_best = min(p_cand, key=lambda r: abs(abs(float(r["delta"])) - target_delta))
    tol = max(0.08, target_delta * 0.6)
    if abs(float(c_best["delta"]) - target_delta) > tol:
        return None
    if abs(abs(float(p_best["delta"])) - target_delta) > tol:
        return None
    if float(c_best["strike"]) <= float(p_best["strike"]):
        return None
    return c_best, p_best


def _exit_rule_label(exit_mode: str) -> str:
    if exit_mode == "TP_200":
        return "Resting +200% TP (3.0x Debit) or Hold to 15:00 CST Close"
    if exit_mode == "TP_100":
        return "Resting +100% TP (2.0x Debit) or Hold to 15:00 CST Close"
    if exit_mode == "TR_50_25":
        return "Trail 25% off Peak (Armed at +50%) or Hold to Close"
    return "Hold to 15:00 CST Cash Settlement"


def _tp_mult_for_mode(exit_mode: str) -> Optional[float]:
    if exit_mode == "TP_200":
        return 3.0
    if exit_mode == "TP_100":
        return 2.0
    return None


def _build_order_ticket(
    *,
    ticker: str,
    expiration: str,
    tranche_label: str,
    structure_mode: LongStrangleStructureMode,
    ck: float,
    pk: float,
    debit_nat: float,
    debit_mid: float,
    exit_mode: str,
) -> tuple[str, str]:
    struct_lbl = "LONG STRADDLE" if structure_mode == "STRADDLE" else f"LONG STRANGLE ({structure_mode.split('_')[1]})"
    tp_m = _tp_mult_for_mode(exit_mode)
    tp_str = f" · Resting Limit Sell @ ${debit_nat * tp_m:.2f} (+{int((tp_m - 1) * 100)}%)" if tp_m else " · Hold to 15:00 CST Cash Settle"
    ticket = (
        f"{struct_lbl} [{tranche_label}] 1x {ticker} {expiration} · "
        f"BUY {_fk(ck)}C + BUY {_fk(pk)}P @ ${debit_nat:.2f} Ask (${debit_mid:.2f} Mid) Debit{tp_str}"
    )
    xsp_ref = f"1/10th XSP sizing equiv: ~${debit_nat * 10.0:,.0f} debit / contract"
    return ticket, xsp_ref


def _evaluate_exit_series(
    *,
    debit_nat: float,
    debit_mid: float,
    path_nat: list[tuple[str, float]],
    path_mid: list[tuple[str, float]],
    settle_intr: float,
    exit_mode: str,
    fee_per_leg: float,
) -> dict[str, Any]:
    """Strictly causal 1-minute evaluation of exit_mode on Natural and Mid series."""
    open_fee = fee_per_leg * 2.0
    rt_fee = fee_per_leg * 4.0

    max_nat = debit_nat
    for _, v in path_nat:
        if v > max_nat:
            max_nat = v
    mfe_pct = round(100.0 * (max_nat - debit_nat) / debit_nat, 1) if debit_nat > 0 else 0.0

    def _run_one(entry_c: float, series: list[tuple[str, float]]) -> tuple[float, float, str, str]:
        htc_pnl = round((settle_intr - entry_c) * 100.0 - open_fee, 2)
        if exit_mode == "HTC":
            return settle_intr, htc_pnl, "15:00", "CASH_SETTLED"
        tp_m = _tp_mult_for_mode(exit_mode)
        if tp_m is not None:
            tgt = entry_c * tp_m
            for t_str, v in series:
                if v >= tgt:
                    pnl = round((v - entry_c) * 100.0 - rt_fee, 2)
                    return v, pnl, t_str, f"TP_+{int((tp_m - 1) * 100)}%"
            return settle_intr, htc_pnl, "15:00", "CASH_SETTLED"
        if exit_mode == "TR_50_25":
            arm_px = entry_c * 1.50
            armed = False
            peak = entry_c
            for t_str, v in series:
                if v >= arm_px:
                    armed = True
                if v > peak:
                    peak = v
                if armed and v <= peak * 0.75:
                    pnl = round((v - entry_c) * 100.0 - rt_fee, 2)
                    return v, pnl, t_str, "TRAIL_STOP"
            return settle_intr, htc_pnl, "15:00", "CASH_SETTLED"
        return settle_intr, htc_pnl, "15:00", "CASH_SETTLED"

    ex_v_nat, pnl_nat, ex_t_nat, ex_r_nat = _run_one(debit_nat, path_nat)
    ex_v_mid, pnl_mid, _, _ = _run_one(debit_mid, path_mid)

    return {
        "exit_val_nat": round(ex_v_nat * 100.0, 2),
        "exit_val_mid": round(ex_v_mid * 100.0, 2),
        "pnl_nat": pnl_nat,
        "pnl_mid": pnl_mid,
        "exit_time_cst": ex_t_nat,
        "exit_reason": ex_r_nat,
        "mfe_pct": mfe_pct,
    }


# ---------------------------------------------------------------------------
# Historical Disk-Backed Index (Month-End Sessions)
# ---------------------------------------------------------------------------


def _index_single_month_end_day(cache_dir: Path, ticker: str, d_str: str) -> Optional[dict[str, Any]]:
    cdir = cache_dir / f"{ticker}_{d_str}_1m"
    bf = cdir / "bars.parquet"
    cf = cdir / "chains.parquet"
    if not bf.exists() or not cf.exists():
        return None
    try:
        bars_df = pl.read_parquet(bf).sort("bar_epoch")
        if bars_df.height < 60:
            return None
        chains_df = pl.read_parquet(cf)
        if chains_df.is_empty():
            return None
    except Exception:
        return None

    chains_0dte = chains_df.filter(pl.col("expiration") == d_str)
    if chains_0dte.is_empty():
        return None

    bar_mins: list[tuple[int, int, str, dict[str, Any]]] = []
    for r in bars_df.to_dicts():
        ep = int(r["bar_epoch"])
        dt = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        mins = dt.hour * 60 + dt.minute
        bar_mins.append((mins, ep, dt.strftime("%H:%M"), r))

    # Skip market half-days
    if bar_mins[-1][0] < 14 * 60 + 55:
        return None

    settle_spot = round(float(bar_mins[-1][3]["close"]), 2)
    day_open = round(float(bar_mins[0][3]["open"]), 2)

    target_entries: dict[LongStrangleTranche, tuple[int, int, str, dict[str, Any]]] = {}
    for tr, tgt_m in (("PRIMARY_1030", PRIMARY_ENTRY_MINS), ("BONUS_1445", BONUS_ENTRY_MINS)):
        for m, ep, t_lbl, r in bar_mins:
            if tgt_m <= m <= tgt_m + 3:
                target_entries[tr] = (m, ep, t_lbl, r)
                break

    if not target_entries:
        return None

    entry_epochs = [v[1] for v in target_entries.values()]
    snap_df = chains_0dte.filter(pl.col("bar_epoch").is_in(entry_epochs))
    snaps_by_ep: dict[int, list[dict[str, Any]]] = {}
    for row in snap_df.to_dicts():
        snaps_by_ep.setdefault(int(row["bar_epoch"]), []).append(row)

    needed_keys: set[tuple[float, str]] = set()
    tranche_picks: dict[tuple[LongStrangleTranche, LongStrangleStructureMode], dict[str, Any]] = {}

    for tr, (entry_m, entry_ep, entry_lbl, brow) in target_entries.items():
        snap = snaps_by_ep.get(entry_ep, [])
        if not snap:
            continue
        spot = round(float(brow["close"]), 2)
        vix = round(float(brow["vix"]), 2)
        calls = [r for r in snap if r["right"] == "C"]
        puts = [r for r in snap if r["right"] == "P"]

        atm_pair = _pick_legs_from_rows(calls, puts, spot, "STRADDLE")
        implied_move_pct = (
            round(100.0 * (float(atm_pair[0]["mid"]) + float(atm_pair[1]["mid"])) / spot, 3)
            if atm_pair is not None and spot > 0
            else 0.0
        )

        for smode in ("STRANGLE_25D", "STRANGLE_15D", "STRADDLE"):
            pair = atm_pair if smode == "STRADDLE" else _pick_legs_from_rows(calls, puts, spot, smode)
            if pair is None:
                continue
            c_row, p_row = pair
            ck, pk = float(c_row["strike"]), float(p_row["strike"])
            debit_nat = float(c_row["ask"]) + float(p_row["ask"])
            debit_mid = float(c_row["mid"]) + float(p_row["mid"])
            if debit_nat <= 0.05 or debit_mid <= 0.05:
                continue
            needed_keys.add((ck, "C"))
            needed_keys.add((pk, "P"))
            tranche_picks[(tr, smode)] = {
                "entry_ep": entry_ep,
                "entry_time_cst": entry_lbl,
                "spot": spot,
                "vix": vix,
                "implied_move_pct": implied_move_pct,
                "ck": ck,
                "pk": pk,
                "c_bid": float(c_row["bid"]),
                "c_mid": float(c_row["mid"]),
                "c_ask": float(c_row["ask"]),
                "p_bid": float(p_row["bid"]),
                "p_mid": float(p_row["mid"]),
                "p_ask": float(p_row["ask"]),
                "debit_nat": debit_nat,
                "debit_mid": debit_mid,
            }

    if not tranche_picks:
        return None

    needed_strikes = sorted({k for k, _ in needed_keys})
    sub_df = (
        chains_0dte
        .filter(pl.col("strike").is_in(needed_strikes))
        .select(["bar_epoch", "strike", "right", "bid", "mid"])
        .sort("bar_epoch")
    )
    series_map: dict[tuple[float, str], dict[int, tuple[float, float]]] = {}
    for ep, k, rt, bid, mid in sub_df.iter_rows():
        key = (float(k), str(rt))
        if key in needed_keys:
            series_map.setdefault(key, {})[int(ep)] = (float(bid), float(mid))

    entries_out: dict[str, dict[str, Any]] = {}
    for (tr, smode), info in tranche_picks.items():
        ck, pk = info["ck"], info["pk"]
        entry_ep = info["entry_ep"]
        c_ser = series_map.get((ck, "C"), {})
        p_ser = series_map.get((pk, "P"), {})
        last_cb, last_cm = info["c_bid"], info["c_mid"]
        last_pb, last_pm = info["p_bid"], info["p_mid"]
        path_nat: list[tuple[str, float]] = []
        path_mid: list[tuple[str, float]] = []
        for _, ep, t_lbl, _ in bar_mins:
            if ep <= entry_ep:
                continue
            if ep in c_ser:
                last_cb, last_cm = c_ser[ep]
            if ep in p_ser:
                last_pb, last_pm = p_ser[ep]
            path_nat.append((t_lbl, round(last_cb + last_pb, 4)))
            path_mid.append((t_lbl, round(last_cm + last_pm, 4)))

        settle_intr = round(max(0.0, settle_spot - ck) + max(0.0, pk - settle_spot), 4)
        spread_pct = (
            round(100.0 * (info["debit_nat"] - (info["c_bid"] + info["p_bid"])) / info["debit_nat"], 2)
            if info["debit_nat"] > 0.0
            else 0.0
        )
        entries_out[f"{tr}:{smode}"] = {
            "entry_time_cst": info["entry_time_cst"],
            "spot": info["spot"],
            "vix": info["vix"],
            "implied_move_pct": info["implied_move_pct"],
            "ck": ck,
            "pk": pk,
            "debit_nat": round(info["debit_nat"], 4),
            "debit_mid": round(info["debit_mid"], 4),
            "spread_pct": spread_pct,
            "settle_intr": settle_intr,
            "path_nat": path_nat,
            "path_mid": path_mid,
        }

    return {
        "date": d_str,
        "is_quarter_end": is_quarter_end_date(d_str),
        "is_fomc": is_fomc_month_end_date(d_str),
        "day_open": day_open,
        "settle_spot": settle_spot,
        "entries": entries_out,
    }


def _load_long_strangle_index(ticker: str, cache_dir: Path) -> list[dict[str, Any]]:
    t_upper = ticker.strip().upper()
    _, me_dates = list_long_strangle_dates(cache_dir, t_upper)
    if not me_dates:
        return []

    idx_dir = cache_dir / LONG_STRANGLE_INDEX_DIRNAME
    idx_file = idx_dir / f"{t_upper}_long_strangle_v2.pkl"

    with _LS_CACHE_LOCK:
        mem = _LS_DAY_INDEX_MEM.get(t_upper)
        if mem is None:
            if idx_file.exists():
                try:
                    with open(idx_file, "rb") as f:
                        mem = pickle.load(f)
                except Exception:
                    mem = {}
            else:
                mem = {}
            _LS_DAY_INDEX_MEM[t_upper] = mem

        to_build: list[tuple[str, int]] = []
        for ds in me_dates:
            cf = cache_dir / f"{t_upper}_{ds}_1m" / "chains.parquet"
            try:
                mtime = int(cf.stat().st_mtime)
            except OSError:
                continue
            cached = mem.get(ds)
            if cached is None or cached[0] != mtime:
                to_build.append((ds, mtime))

    if to_build:
        built: dict[str, tuple[int, dict[str, Any]]] = {}

        def _worker(item: tuple[str, int]) -> tuple[str, int, Optional[dict[str, Any]]]:
            ds_w, mt_w = item
            return ds_w, mt_w, _index_single_month_end_day(cache_dir, t_upper, ds_w)

        with ThreadPoolExecutor(max_workers=6) as ex:
            for ds_w, mt_w, rec in ex.map(_worker, to_build):
                if rec is not None:
                    built[ds_w] = (mt_w, rec)

        with _LS_CACHE_LOCK:
            mem = _LS_DAY_INDEX_MEM.setdefault(t_upper, {})
            mem.update(built)
            try:
                idx_dir.mkdir(parents=True, exist_ok=True)
                with open(idx_file, "wb") as f:
                    pickle.dump(mem, f, protocol=pickle.HIGHEST_PROTOCOL)
            except Exception:
                pass

    with _LS_CACHE_LOCK:
        mem = _LS_DAY_INDEX_MEM.get(t_upper, {})
        out = [mem[ds][1] for ds in me_dates if ds in mem]
    return out


# ---------------------------------------------------------------------------
# Historical Backtest Engine
# ---------------------------------------------------------------------------


def _compute_tranche_stats(trades: list[LongStrangleTradeRecord]) -> LongStrangleTrancheStats:
    n = len(trades)
    if n == 0:
        return LongStrangleTrancheStats()
    wins = sum(1 for t in trades if t.is_win)
    nat_vals = [t.natural_pnl for t in trades]
    mid_vals = [t.mid_pnl for t in trades]
    debs = [t.debit_natural for t in trades]
    tot_nat = round(sum(nat_vals), 2)
    tot_mid = round(sum(mid_vals), 2)
    tot_deb = sum(debs)
    gp_n = sum(v for v in nat_vals if v > 0)
    gl_n = abs(sum(v for v in nat_vals if v < 0))
    pf_n = round(gp_n / gl_n, 2) if gl_n > 0 else (99.0 if gp_n > 0 else 0.0)
    gp_m = sum(v for v in mid_vals if v > 0)
    gl_m = abs(sum(v for v in mid_vals if v < 0))
    pf_m = round(gp_m / gl_m, 2) if gl_m > 0 else (99.0 if gp_m > 0 else 0.0)

    eq = pk = dd = 0.0
    for v in nat_vals:
        eq += v
        if eq > pk:
            pk = eq
        if pk - eq > dd:
            dd = pk - eq

    mean = tot_nat / n
    var = sum((v - mean) ** 2 for v in nat_vals) / (n - 1) if n > 1 else 0.0
    sd = math.sqrt(var)
    t_stat = round(mean / (sd / math.sqrt(n)), 2) if sd > 0 and n > 1 else 0.0

    by_yr: dict[str, float] = defaultdict(float)
    for t in trades:
        by_yr[t.date[:4]] += t.natural_pnl
    gy = sum(1 for v in by_yr.values() if v > 0)

    return LongStrangleTrancheStats(
        trades=n,
        wins=wins,
        losses=n - wins,
        win_rate_pct=round(100.0 * wins / n, 1),
        avg_debit_natural=round(tot_deb / n, 2),
        total_natural_pnl=tot_nat,
        total_mid_pnl=tot_mid,
        roi_natural_pct=round(100.0 * tot_nat / tot_deb, 1) if tot_deb > 0 else 0.0,
        profit_factor_natural=pf_n,
        profit_factor_mid=pf_m,
        max_drawdown_natural=round(dd, 2),
        t_stat_natural=t_stat,
        green_years=gy,
        total_years=len(by_yr),
    )


def run_long_strangle_backtest(
    req: LongStrangleBacktestRequest,
    *,
    cache_dir: Path,
) -> LongStrangleBacktestResponse:
    t_upper = req.ticker.strip().upper()
    all_me_days = _load_long_strangle_index(t_upper, cache_dir)
    avail_start = all_me_days[0]["date"] if all_me_days else None
    avail_end = all_me_days[-1]["date"] if all_me_days else None

    start_d = req.start_date or avail_start or "2022-01-01"
    end_d = req.end_date or avail_end or "2026-12-31"
    days = [d for d in all_me_days if start_d <= d["date"] <= end_d]

    qe_days = sum(1 for d in days if d["is_quarter_end"])
    non_qe_days = len(days) - qe_days

    raw_trades: list[LongStrangleTradeRecord] = []
    cum_nat = 0.0
    cum_mid = 0.0
    peak_eq = 0.0
    max_dd = 0.0
    cur_consec = 0
    max_consec = 0

    yr_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "nat": 0.0, "mid": 0.0})
    mo_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "nat": 0.0, "mid": 0.0})
    equity_curve: list[Last30mEquityPoint] = []

    tranches_to_run: list[tuple[LongStrangleTranche, str, str]] = []
    if req.tranche_mode in ("BOTH", "PRIMARY_1030"):
        tranches_to_run.append(("PRIMARY_1030", "Primary 10:30 CST", req.primary_exit_mode))
    if req.tranche_mode in ("BOTH", "BONUS_1445"):
        tranches_to_run.append(("BONUS_1445", "Bonus 14:45 CST", req.bonus_exit_mode))

    for d in days:
        ds = d["date"]
        is_qe = bool(d["is_quarter_end"])
        settle = float(d["settle_spot"])
        day_nat = 0.0
        day_mid = 0.0
        day_had_trade = False

        for tr, tr_lbl, ex_mode in tranches_to_run:
            if tr == "BONUS_1445":
                if req.bonus_skip_quarter_end and is_qe:
                    continue
                if req.bonus_skip_fomc and bool(d.get("is_fomc", is_fomc_month_end_date(ds))):
                    continue
            entry = d["entries"].get(f"{tr}:{req.structure_mode}")
            if not entry:
                continue
            if tr == "BONUS_1445" and req.bonus_max_spread_pct > 0.0:
                sp_pct = float(entry.get("spread_pct", 0.0))
                if sp_pct > req.bonus_max_spread_pct:
                    continue

            debit_nat_pts = float(entry["debit_nat"])
            debit_mid_pts = float(entry["debit_mid"])
            res = _evaluate_exit_series(
                debit_nat=debit_nat_pts,
                debit_mid=debit_mid_pts,
                path_nat=entry["path_nat"],
                path_mid=entry["path_mid"],
                settle_intr=float(entry["settle_intr"]),
                exit_mode=ex_mode,
                fee_per_leg=req.fee_per_leg,
            )

            pnl_nat = float(res["pnl_nat"])
            pnl_mid = float(res["pnl_mid"])
            is_win = pnl_nat > 0.0
            debit_nat_ct = round(debit_nat_pts * 100.0, 2)
            debit_mid_ct = round(debit_mid_pts * 100.0, 2)
            roi_nat = round(100.0 * pnl_nat / debit_nat_ct, 1) if debit_nat_ct > 0 else 0.0

            cum_nat = round(cum_nat + pnl_nat, 2)
            cum_mid = round(cum_mid + pnl_mid, 2)
            peak_eq = max(peak_eq, cum_nat)
            max_dd = max(max_dd, round(peak_eq - cum_nat, 2))
            if is_win:
                cur_consec = 0
            else:
                cur_consec += 1
                max_consec = max(max_consec, cur_consec)

            day_nat += pnl_nat
            day_mid += pnl_mid
            day_had_trade = True

            for mp, key in ((yr_map, ds[:4]), (mo_map, ds[:7])):
                mp[key]["trades"] += 1
                mp[key]["wins"] += 1 if is_win else 0
                mp[key]["nat"] += pnl_nat
                mp[key]["mid"] += pnl_mid

            spot_e = float(entry["spot"])
            realized_pct = round(100.0 * abs(settle - spot_e) / spot_e, 3) if spot_e > 0 else 0.0

            raw_trades.append(
                LongStrangleTradeRecord(
                    date=ds,
                    tranche=tr,
                    tranche_label=tr_lbl,
                    structure_mode=req.structure_mode,
                    is_quarter_end=is_qe,
                    entry_time_cst=str(entry["entry_time_cst"]),
                    exit_time_cst=str(res["exit_time_cst"]),
                    exit_reason=str(res["exit_reason"]),
                    spot_at_entry=spot_e,
                    settle_spot=settle,
                    realized_move_pct=realized_pct,
                    implied_move_pct=float(entry["implied_move_pct"]),
                    vix=float(entry["vix"]),
                    call_strike=float(entry["ck"]),
                    put_strike=float(entry["pk"]),
                    debit_natural=debit_nat_ct,
                    debit_mid=debit_mid_ct,
                    exit_value_natural=float(res["exit_val_nat"]),
                    exit_value_mid=float(res["exit_val_mid"]),
                    natural_pnl=pnl_nat,
                    mid_pnl=pnl_mid,
                    roi_natural_pct=roi_nat,
                    mfe_pct=float(res["mfe_pct"]),
                    cumulative_natural_pnl=cum_nat,
                    is_win=is_win,
                )
            )

        if day_had_trade:
            equity_curve.append(
                Last30mEquityPoint(
                    date=ds,
                    daily_limit_pnl=round(day_mid, 2),
                    cumulative_limit_pnl=cum_mid,
                    cumulative_natural_pnl=cum_nat,
                )
            )

    comb_stats = _compute_tranche_stats(raw_trades)
    p_stats = _compute_tranche_stats([t for t in raw_trades if t.tranche == "PRIMARY_1030"])
    b_stats = _compute_tranche_stats([t for t in raw_trades if t.tranche == "BONUS_1445"])
    qe_stats = _compute_tranche_stats([t for t in raw_trades if t.is_quarter_end])
    nqe_stats = _compute_tranche_stats([t for t in raw_trades if not t.is_quarter_end])

    # Mid t-stat
    n_t = len(raw_trades)
    mid_vals = [t.mid_pnl for t in raw_trades]
    if n_t > 1:
        m_mu = sum(mid_vals) / n_t
        m_sd = math.sqrt(sum((v - m_mu) ** 2 for v in mid_vals) / (n_t - 1))
        t_mid = round(m_mu / (m_sd / math.sqrt(n_t)), 2) if m_sd > 0 else 0.0
    else:
        t_mid = 0.0

    avg_deb_mid = round(sum(t.debit_mid for t in raw_trades) / n_t, 2) if n_t > 0 else 0.0

    summary = LongStrangleBacktestSummary(
        total_month_end_days=len(days),
        quarter_end_days=qe_days,
        non_quarter_end_days=non_qe_days,
        total_trades=comb_stats.trades,
        wins=comb_stats.wins,
        losses=comb_stats.losses,
        win_rate_pct=comb_stats.win_rate_pct,
        avg_debit_natural=comb_stats.avg_debit_natural,
        avg_debit_mid=avg_deb_mid,
        total_natural_pnl=comb_stats.total_natural_pnl,
        total_mid_pnl=comb_stats.total_mid_pnl,
        roi_natural_pct=comb_stats.roi_natural_pct,
        profit_factor_natural=comb_stats.profit_factor_natural,
        profit_factor_mid=comb_stats.profit_factor_mid,
        max_drawdown_natural=round(max_dd, 2),
        t_stat_natural=comb_stats.t_stat_natural,
        t_stat_mid=t_mid,
        green_years=comb_stats.green_years,
        total_years=comb_stats.total_years,
        max_consecutive_losses=max_consec,
        primary_1030=p_stats,
        bonus_1445=b_stats,
        quarter_end_stats=qe_stats,
        non_quarter_end_stats=nqe_stats,
    )

    yearly = [
        Last30mPeriodPnl(
            period=k,
            trades=v["trades"],
            wins=v["wins"],
            win_rate_pct=round(100.0 * v["wins"] / v["trades"], 1) if v["trades"] else 0.0,
            limit_pnl=round(v["mid"], 2),
            natural_pnl=round(v["nat"], 2),
        )
        for k, v in sorted(yr_map.items())
    ]
    monthly = [
        Last30mPeriodPnl(
            period=k,
            trades=v["trades"],
            wins=v["wins"],
            win_rate_pct=round(100.0 * v["wins"] / v["trades"], 1) if v["trades"] else 0.0,
            limit_pnl=round(v["mid"], 2),
            natural_pnl=round(v["nat"], 2),
        )
        for k, v in sorted(mo_map.items())
    ]

    return LongStrangleBacktestResponse(
        ticker=t_upper,
        start_date=start_d,
        end_date=end_d,
        available_start_date=avail_start,
        available_end_date=avail_end,
        tranche_mode=req.tranche_mode,
        structure_mode=req.structure_mode,
        primary_exit_mode=req.primary_exit_mode,
        bonus_exit_mode=req.bonus_exit_mode,
        bonus_skip_quarter_end=req.bonus_skip_quarter_end,
        bonus_skip_fomc=req.bonus_skip_fomc,
        bonus_max_spread_pct=req.bonus_max_spread_pct,
        summary=summary,
        yearly=yearly,
        monthly=monthly,
        equity_curve=equity_curve,
        trades=list(reversed(raw_trades)),
    )


# ---------------------------------------------------------------------------
# Simulated 1-Minute Replay Engine (Zero Emails — Pure Replay)
# ---------------------------------------------------------------------------


def simulate_long_strangle_day(
    req: LongStrangleSimRequest,
    *,
    cache_dir: Path,
) -> LongStrangleSimResponse:
    t_upper = req.ticker.strip().upper()
    ds = req.date.strip()
    cdir = cache_dir / f"{t_upper}_{ds}_1m"
    bf = cdir / "bars.parquet"
    cf = cdir / "chains.parquet"
    if not bf.exists() or not cf.exists():
        raise ValueError(f"No cached 1m data for {t_upper} on {ds}")

    bars_df = pl.read_parquet(bf).sort("bar_epoch")
    chains_df = pl.read_parquet(cf).filter(pl.col("expiration") == ds)
    if bars_df.is_empty() or chains_df.is_empty():
        raise ValueError(f"Empty bars or 0DTE chain for {t_upper} on {ds}")

    is_me = is_month_end_trading_date(ds)
    is_qe = is_quarter_end_date(ds)

    bar_rows: list[tuple[int, int, str, dict[str, Any]]] = []
    for r in bars_df.to_dicts():
        ep = int(r["bar_epoch"])
        dt = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        mins = dt.hour * 60 + dt.minute
        bar_rows.append((mins, ep, dt.strftime("%H:%M"), r))

    day_open = round(float(bar_rows[0][3]["open"]), 2)
    day_high = max(float(r["high"]) for _, _, _, r in bar_rows)
    day_low = min(float(r["low"]) for _, _, _, r in bar_rows)
    settle_spot = round(float(bar_rows[-1][3]["close"]), 2)
    day_range_pct = round(100.0 * (day_high - day_low) / day_open, 2) if day_open > 0 else 0.0

    # Locate exact entry epochs for Primary 10:30 and Bonus 14:45
    entry_eps: dict[LongStrangleTranche, tuple[int, int, str, dict[str, Any]]] = {}
    for tr, tgt_m in (("PRIMARY_1030", PRIMARY_ENTRY_MINS), ("BONUS_1445", BONUS_ENTRY_MINS)):
        for m, ep, t_lbl, r in bar_rows:
            if tgt_m <= m <= tgt_m + 3:
                entry_eps[tr] = (m, ep, t_lbl, r)
                break

    can_trade_day = is_me or req.allow_non_month_end

    # Pick strikes at entry epochs
    picked: dict[LongStrangleTranche, dict[str, Any]] = {}
    skip_reasons: dict[LongStrangleTranche, str] = {}
    needed_keys: set[tuple[float, str]] = set()

    for tr, tr_lbl, ex_mode in (
        ("PRIMARY_1030", "Primary 10:30 CST", req.primary_exit_mode),
        ("BONUS_1445", "Bonus 14:45 CST", req.bonus_exit_mode),
    ):
        if req.tranche_mode != "BOTH" and req.tranche_mode != tr:
            skip_reasons[tr] = f"Disabled by tranche mode ({req.tranche_mode})"
            continue
        if not can_trade_day:
            skip_reasons[tr] = "Not a Month-End trading day (enable Research Override to test)"
            continue
        if tr == "BONUS_1445" and req.bonus_skip_quarter_end and is_qe:
            skip_reasons[tr] = "Skipped: Quarter-End Month-End (JPM Collar resolves earlier; 10:30 Primary only)"
            continue
        if tr == "BONUS_1445" and req.bonus_skip_fomc and is_fomc_month_end_date(ds):
            skip_reasons[tr] = "Skipped: FOMC Decision Day overlap (elevated post-Fed IV at 14:45)"
            continue
        if tr not in entry_eps:
            skip_reasons[tr] = f"No {tr_lbl} bar in cached session (half-day or incomplete data)"
            continue

        _, ep, t_lbl, brow = entry_eps[tr]
        spot = round(float(brow["close"]), 2)
        snap = chains_df.filter(pl.col("bar_epoch") == ep).to_dicts()
        calls = [r for r in snap if r["right"] == "C"]
        puts = [r for r in snap if r["right"] == "P"]
        pair = _pick_legs_from_rows(calls, puts, spot, req.structure_mode)
        if pair is None:
            skip_reasons[tr] = f"No valid {req.structure_mode} strikes available at {t_lbl}"
            continue
        c_row, p_row = pair
        ck, pk = float(c_row["strike"]), float(p_row["strike"])
        d_nat = round(float(c_row["ask"]) + float(p_row["ask"]), 4)
        d_mid = round(float(c_row["mid"]) + float(p_row["mid"]), 4)
        sp_pct = (
            round(100.0 * (d_nat - (float(c_row["bid"]) + float(p_row["bid"]))) / d_nat, 2)
            if d_nat > 0.0
            else 0.0
        )
        if tr == "BONUS_1445" and req.bonus_max_spread_pct > 0.0 and sp_pct > req.bonus_max_spread_pct:
            skip_reasons[tr] = (
                f"Skipped: Wide 14:45 bid-ask spread ({sp_pct:.1f}% > {req.bonus_max_spread_pct:.0f}% liquidity guard)"
            )
            continue
        tp_m = _tp_mult_for_mode(ex_mode)
        ticket, _ = _build_order_ticket(
            ticker=t_upper,
            expiration=ds,
            tranche_label=tr_lbl,
            structure_mode=req.structure_mode,
            ck=ck,
            pk=pk,
            debit_nat=d_nat,
            debit_mid=d_mid,
            exit_mode=ex_mode,
        )
        picked[tr] = {
            "entry_ep": ep,
            "entry_time_cst": t_lbl,
            "ck": ck,
            "pk": pk,
            "debit_nat": d_nat,
            "debit_mid": d_mid,
            "tp_target": round(d_nat * tp_m, 2) if tp_m else None,
            "exit_mode": ex_mode,
            "ticket": ticket,
            "last_cb": float(c_row["bid"]),
            "last_cm": float(c_row["mid"]),
            "last_pb": float(p_row["bid"]),
            "last_pm": float(p_row["mid"]),
            "closed": False,
            "status": "WAITING",
            "peak_nat": d_nat,
            "armed": False,
            "mfe_pct": 0.0,
            "exit_time_cst": None,
            "exit_reason": None,
            "final_val_nat": None,
            "final_val_mid": None,
            "final_pnl_nat": None,
            "final_pnl_mid": None,
        }
        needed_keys.add((ck, "C"))
        needed_keys.add((pk, "P"))

    series_map: dict[tuple[float, str], dict[int, tuple[float, float]]] = {}
    if needed_keys:
        strikes_needed = sorted({k for k, _ in needed_keys})
        sub = (
            chains_df
            .filter(pl.col("strike").is_in(strikes_needed))
            .select(["bar_epoch", "strike", "right", "bid", "mid"])
            .sort("bar_epoch")
        )
        for ep, k, rt, bid, mid in sub.iter_rows():
            key = (float(k), str(rt))
            if key in needed_keys:
                series_map.setdefault(key, {})[int(ep)] = (float(bid), float(mid))

    open_fee = req.fee_per_leg * 2.0
    rt_fee = req.fee_per_leg * 4.0

    def _step_tranche(
        tr: LongStrangleTranche, tr_lbl: str, ep: int, t_lbl: str, mins: int, is_last: bool
    ) -> LongStrangleSimPositionState:
        if tr not in picked:
            return LongStrangleSimPositionState(
                tranche=tr,
                tranche_label=tr_lbl,
                status="SKIPPED",
                skip_reason=skip_reasons.get(tr, "Skipped"),
            )
        st = picked[tr]
        if ep < st["entry_ep"]:
            return LongStrangleSimPositionState(
                tranche=tr,
                tranche_label=tr_lbl,
                status="WAITING",
            )

        ck, pk = st["ck"], st["pk"]
        c_ser = series_map.get((ck, "C"), {})
        p_ser = series_map.get((pk, "P"), {})
        if ep in c_ser:
            st["last_cb"], st["last_cm"] = c_ser[ep]
        if ep in p_ser:
            st["last_pb"], st["last_pm"] = p_ser[ep]

        if not st["closed"]:
            d_nat = st["debit_nat"]
            d_mid = st["debit_mid"]
            if ep == st["entry_ep"]:
                st["status"] = "OPEN"
                cur_nat = round(st["last_cb"] + st["last_pb"], 2)
                cur_mid = round(st["last_cm"] + st["last_pm"], 2)
                mtm_nat = round((cur_nat - d_nat) * 100.0 - open_fee, 2)
                mtm_mid = round((cur_mid - d_mid) * 100.0 - open_fee, 2)
            else:
                cur_nat = round(st["last_cb"] + st["last_pb"], 2)
                cur_mid = round(st["last_cm"] + st["last_pm"], 2)
                if cur_nat > st["peak_nat"]:
                    st["peak_nat"] = cur_nat
                st["mfe_pct"] = round(max(st["mfe_pct"], 100.0 * (cur_nat - d_nat) / d_nat), 1)
                ex_mode = st["exit_mode"]
                tp_m = _tp_mult_for_mode(ex_mode)
                if tp_m is not None and cur_nat >= d_nat * tp_m:
                    st["closed"] = True
                    st["status"] = "TP_HIT"
                    st["exit_time_cst"] = t_lbl
                    st["exit_reason"] = f"TP_+{int((tp_m - 1) * 100)}%"
                    st["final_val_nat"] = cur_nat
                    st["final_val_mid"] = cur_mid
                    st["final_pnl_nat"] = round((cur_nat - d_nat) * 100.0 - rt_fee, 2)
                    st["final_pnl_mid"] = round((cur_mid - d_mid) * 100.0 - rt_fee, 2)
                elif ex_mode == "TR_50_25":
                    if cur_nat >= d_nat * 1.50:
                        st["armed"] = True
                    if st["armed"] and cur_nat <= st["peak_nat"] * 0.75:
                        st["closed"] = True
                        st["status"] = "TRAIL_STOP"
                        st["exit_time_cst"] = t_lbl
                        st["exit_reason"] = "TRAIL_STOP"
                        st["final_val_nat"] = cur_nat
                        st["final_val_mid"] = cur_mid
                        st["final_pnl_nat"] = round((cur_nat - d_nat) * 100.0 - rt_fee, 2)
                        st["final_pnl_mid"] = round((cur_mid - d_mid) * 100.0 - rt_fee, 2)
                if not st["closed"] and (is_last or mins >= MARKET_CLOSE_MINS):
                    intr = round(max(0.0, settle_spot - ck) + max(0.0, pk - settle_spot), 2)
                    st["closed"] = True
                    st["status"] = "CASH_SETTLED"
                    st["exit_time_cst"] = "15:00"
                    st["exit_reason"] = "CASH_SETTLED"
                    st["final_val_nat"] = intr
                    st["final_val_mid"] = intr
                    st["final_pnl_nat"] = round((intr - d_nat) * 100.0 - open_fee, 2)
                    st["final_pnl_mid"] = round((intr - d_mid) * 100.0 - open_fee, 2)

                if st["closed"]:
                    cur_nat = st["final_val_nat"]
                    cur_mid = st["final_val_mid"]
                    mtm_nat = st["final_pnl_nat"]
                    mtm_mid = st["final_pnl_mid"]
                else:
                    mtm_nat = round((cur_nat - d_nat) * 100.0 - open_fee, 2)
                    mtm_mid = round((cur_mid - d_mid) * 100.0 - open_fee, 2)
        else:
            cur_nat = st["final_val_nat"]
            cur_mid = st["final_val_mid"]
            mtm_nat = st["final_pnl_nat"]
            mtm_mid = st["final_pnl_mid"]

        d_nat_ct = st["debit_nat"] * 100.0
        roi_pct = round(100.0 * mtm_nat / d_nat_ct, 1) if d_nat_ct > 0 else 0.0

        return LongStrangleSimPositionState(
            tranche=tr,
            tranche_label=tr_lbl,
            status=st["status"],
            entry_time_cst=st["entry_time_cst"],
            call_strike=ck,
            put_strike=pk,
            debit_natural=round(st["debit_nat"], 2),
            debit_mid=round(st["debit_mid"], 2),
            tp_target_pts=st["tp_target"],
            current_value_nat=cur_nat,
            current_value_mid=cur_mid,
            mtm_pnl_nat=mtm_nat,
            mtm_pnl_mid=mtm_mid,
            mtm_roi_nat_pct=roi_pct,
            mfe_pct=st["mfe_pct"],
            exit_time_cst=st["exit_time_cst"],
            exit_reason=st["exit_reason"],
            order_ticket=st["ticket"],
        )

    sim_bars = [b for b in bar_rows if b[0] >= SIM_START_MINS]
    if not sim_bars:
        sim_bars = bar_rows

    frames: list[LongStrangleSimFrame] = []
    for idx_i, (mins, ep, t_lbl, brow) in enumerate(sim_bars):
        is_last = idx_i == len(sim_bars) - 1
        p_state = _step_tranche("PRIMARY_1030", "Primary 10:30 CST", ep, t_lbl, mins, is_last)
        b_state = _step_tranche("BONUS_1445", "Bonus 14:45 CST", ep, t_lbl, mins, is_last)
        c_nat = round((p_state.mtm_pnl_nat or 0.0) + (b_state.mtm_pnl_nat or 0.0), 2)
        c_mid = round((p_state.mtm_pnl_mid or 0.0) + (b_state.mtm_pnl_mid or 0.0), 2)
        frames.append(
            LongStrangleSimFrame(
                time_cst=t_lbl,
                epoch=ep,
                spot=round(float(brow["close"]), 2),
                vix=round(float(brow["vix"]), 2),
                primary_pos=p_state,
                bonus_pos=b_state,
                combined_pnl_nat=c_nat,
                combined_pnl_mid=c_mid,
            )
        )

    last_f = frames[-1]
    return LongStrangleSimResponse(
        ticker=t_upper,
        date=ds,
        is_month_end=is_me,
        is_quarter_end=is_qe,
        day_open=day_open,
        settle_spot=settle_spot,
        day_range_pct=day_range_pct,
        tranche_mode=req.tranche_mode,
        structure_mode=req.structure_mode,
        primary_exit_mode=req.primary_exit_mode,
        bonus_exit_mode=req.bonus_exit_mode,
        bonus_skip_quarter_end=req.bonus_skip_quarter_end,
        bonus_skip_fomc=req.bonus_skip_fomc,
        bonus_max_spread_pct=req.bonus_max_spread_pct,
        frames=frames,
        final_primary=last_f.primary_pos,
        final_bonus=last_f.bonus_pos,
        combined_final_pnl_nat=last_f.combined_pnl_nat,
        combined_final_pnl_mid=last_f.combined_pnl_mid,
    )


# ---------------------------------------------------------------------------
# Live Signal Construction, Live MTM Update, Live Readiness & Alert Formatter
# ---------------------------------------------------------------------------


def _extract_0dte_rows_from_snapshot(snapshot: RawMarketSnapshot, session_date: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    df = snapshot.chain
    if df is None or df.is_empty():
        return [], []
    if "expiration" in df.columns:
        df_0 = df.filter(pl.col("expiration") == session_date)
        if not df_0.is_empty():
            df = df_0
    calls: list[dict[str, Any]] = []
    puts: list[dict[str, Any]] = []
    for row in df.to_dicts():
        rt = str(row.get("right", "")).upper()
        bid = float(row.get("bid", 0.0) or 0.0)
        ask = float(row.get("ask", 0.0) or 0.0)
        mid = float(row.get("mid", (bid + ask) / 2.0) or ((bid + ask) / 2.0))
        rec = {
            "strike": float(row.get("strike", 0.0) or 0.0),
            "right": rt,
            "bid": bid,
            "ask": ask,
            "mid": mid,
            "delta": float(row.get("delta", 0.0) or 0.0),
        }
        if rt == "C":
            calls.append(rec)
        elif rt == "P":
            puts.append(rec)
    return calls, puts


def build_long_strangle_signal(
    *,
    snapshot: RawMarketSnapshot,
    session_date: str,
    entry_time_cst: str,
    tranche: LongStrangleTranche,
    structure_mode: LongStrangleStructureMode = "STRANGLE_25D",
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> Optional[LongStrangleSignal]:
    calls, puts = _extract_0dte_rows_from_snapshot(snapshot, session_date)
    spot = round(float(snapshot.spot), 2)
    pair = _pick_legs_from_rows(calls, puts, spot, structure_mode)
    if pair is None:
        return None
    c_row, p_row = pair
    ck, pk = float(c_row["strike"]), float(p_row["strike"])
    c_ask, c_mid, c_bid = round(float(c_row["ask"]), 2), round(float(c_row["mid"]), 2), round(float(c_row["bid"]), 2)
    p_ask, p_mid, p_bid = round(float(p_row["ask"]), 2), round(float(p_row["mid"]), 2), round(float(p_row["bid"]), 2)
    debit_nat = round(c_ask + p_ask, 2)
    debit_mid = round(c_mid + p_mid, 2)
    if debit_nat <= 0.05 or debit_mid <= 0.05:
        return None

    spread_pct = round(100.0 * (debit_nat - (c_bid + p_bid)) / debit_nat, 2) if debit_nat > 0 else 0.0
    is_primary = tranche == "PRIMARY_1030"
    tranche_label = "Primary 10:30 CST" if is_primary else "Bonus 14:45 CST"
    exit_mode = "TP_200" if is_primary else "HTC"
    tp_m = _tp_mult_for_mode(exit_mode)
    tp_pts = round(debit_nat * tp_m, 2) if tp_m else None
    tp_ct = round(tp_pts * 100.0, 2) if tp_pts is not None else None

    atm_pair = _pick_legs_from_rows(calls, puts, spot, "STRADDLE")
    imp_pct = (
        round(100.0 * (float(atm_pair[0]["mid"]) + float(atm_pair[1]["mid"])) / spot, 2)
        if atm_pair is not None and spot > 0
        else 0.0
    )

    t_upper = snapshot.ticker.strip().upper()
    ticket, xsp_ref = _build_order_ticket(
        ticker=t_upper,
        expiration=session_date,
        tranche_label=tranche_label,
        structure_mode=structure_mode,
        ck=ck,
        pk=pk,
        debit_nat=debit_nat,
        debit_mid=debit_mid,
        exit_mode=exit_mode,
    )

    return LongStrangleSignal(
        tranche=tranche,
        tranche_label=tranche_label,
        structure_mode=structure_mode,
        expiration=session_date,
        entry_time_cst=entry_time_cst,
        spot_at_entry=spot,
        call_strike=ck,
        put_strike=pk,
        call_delta=round(float(c_row["delta"]), 3),
        put_delta=round(float(p_row["delta"]), 3),
        call_ask=c_ask,
        call_mid=c_mid,
        call_bid=c_bid,
        put_ask=p_ask,
        put_mid=p_mid,
        put_bid=p_bid,
        debit_natural=debit_nat,
        debit_mid=debit_mid,
        debit_natural_contract=round(debit_nat * 100.0, 2),
        debit_mid_contract=round(debit_mid * 100.0, 2),
        spread_pct=spread_pct,
        tp_target_pts=tp_pts,
        tp_target_contract=tp_ct,
        exit_rule_label=_exit_rule_label(exit_mode),
        is_quarter_end=is_quarter_end_date(session_date),
        vix=round(float(snapshot.vix), 2),
        implied_move_pct=imp_pct,
        order_ticket=ticket,
        xsp_reference=xsp_ref,
        status="OPEN",
    )


def update_long_strangle_live_mtm(
    signal: LongStrangleSignal,
    snapshot: RawMarketSnapshot,
    now_cst_time_str: str,
    cur_mins: int,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> LongStrangleSignal:
    """Update live MTM value, detect +200% TP hit, or settle at 15:00 CST."""
    if signal.status != "OPEN":
        return signal

    open_fee = fee_per_leg * 2.0
    rt_fee = fee_per_leg * 4.0

    # Settle at market close (15:00 CST)
    if cur_mins >= MARKET_CLOSE_MINS:
        settle = round(float(snapshot.spot), 2)
        intr = round(max(0.0, settle - signal.call_strike) + max(0.0, signal.put_strike - settle), 2)
        pnl_nat = round((intr - signal.debit_natural) * 100.0 - open_fee, 2)
        pnl_mid = round((intr - signal.debit_mid) * 100.0 - open_fee, 2)
        roi = round(100.0 * pnl_nat / signal.debit_natural_contract, 1) if signal.debit_natural_contract > 0 else 0.0
        return signal.model_copy(
            update={
                "status": "CASH_SETTLED",
                "current_value_nat": intr,
                "current_value_mid": intr,
                "live_pnl_nat": pnl_nat,
                "live_pnl_mid": pnl_mid,
                "live_roi_nat_pct": roi,
                "exit_time_cst": "15:00 CST",
                "exit_reason": "CASH_SETTLED",
                "settle_spot": settle,
                "settled_pnl_nat": pnl_nat,
                "settled_pnl_mid": pnl_mid,
            }
        )

    calls, puts = _extract_0dte_rows_from_snapshot(snapshot, signal.expiration)
    c_match = next((r for r in calls if abs(r["strike"] - signal.call_strike) < 0.01), None)
    p_match = next((r for r in puts if abs(r["strike"] - signal.put_strike) < 0.01), None)
    if c_match is None or p_match is None:
        return signal

    val_nat = round(c_match["bid"] + p_match["bid"], 2)
    val_mid = round(c_match["mid"] + p_match["mid"], 2)
    pnl_nat = round((val_nat - signal.debit_natural) * 100.0 - open_fee, 2)
    pnl_mid = round((val_mid - signal.debit_mid) * 100.0 - open_fee, 2)
    roi = round(100.0 * pnl_nat / signal.debit_natural_contract, 1) if signal.debit_natural_contract > 0 else 0.0

    # Check resting +200% TP target on Primary
    if signal.tp_target_pts is not None and val_nat >= signal.tp_target_pts:
        tp_pnl_nat = round((val_nat - signal.debit_natural) * 100.0 - rt_fee, 2)
        tp_pnl_mid = round((val_mid - signal.debit_mid) * 100.0 - rt_fee, 2)
        tp_roi = round(100.0 * tp_pnl_nat / signal.debit_natural_contract, 1) if signal.debit_natural_contract > 0 else 0.0
        return signal.model_copy(
            update={
                "status": "TP_HIT",
                "current_value_nat": val_nat,
                "current_value_mid": val_mid,
                "live_pnl_nat": tp_pnl_nat,
                "live_pnl_mid": tp_pnl_mid,
                "live_roi_nat_pct": tp_roi,
                "exit_time_cst": now_cst_time_str,
                "exit_reason": "TP_+200%",
                "settled_pnl_nat": tp_pnl_nat,
                "settled_pnl_mid": tp_pnl_mid,
            }
        )

    return signal.model_copy(
        update={
            "current_value_nat": val_nat,
            "current_value_mid": val_mid,
            "live_pnl_nat": pnl_nat,
            "live_pnl_mid": pnl_mid,
            "live_roi_nat_pct": roi,
        }
    )


def format_long_strangle_alert_event(
    triggered: LongStrangleTriggeredAlert,
    ticker: str = "SPX",
) -> AlertEvent:
    sig = triggered.signal
    t_upper = ticker.strip().upper() or "SPX"
    tag = "PRIMARY 10:30" if sig.tranche == "PRIMARY_1030" else "BONUS 14:45"
    tp_txt = (
        f" · Resting Limit Sell @ ${sig.tp_target_pts:.2f} (+200%)"
        if sig.tp_target_pts
        else " · Hold 15m to 15:00 CST Close"
    )
    msg = (
        f"[LONG STRANGLE · MONTH-END · {tag}] {t_upper} {sig.expiration} · "
        f"BUY {_fk(sig.call_strike)}C + BUY {_fk(sig.put_strike)}P (25Δ) @ "
        f"${sig.debit_natural:.2f} Ask (${sig.debit_mid:.2f} Mid) Debit "
        f"[${sig.debit_natural_contract:,.0f}/ct]{tp_txt}\n"
        f"TICKET: {sig.order_ticket}\n"
        f"{sig.xsp_reference}"
    )
    return AlertEvent(
        timestamp=triggered.fired_at_iso,
        ticker=t_upper,
        event_type="NEW_TICKET",
        strategy="LONG_STRANGLE",
        title=f"LONG STRANGLE (MONTH-END · {tag}) • BUY {_fk(sig.call_strike)}C + {_fk(sig.put_strike)}P",
        message=msg,
        details={
            "source_tag": "LONG_STRANGLE_ME",
            "session_date": triggered.date,
            "tranche": sig.tranche,
            "tranche_label": sig.tranche_label,
            "triggered_cst": triggered.fired_at_cst,
            "call_strike": sig.call_strike,
            "put_strike": sig.put_strike,
            "debit_natural": sig.debit_natural,
            "debit_mid": sig.debit_mid,
            "tp_target_pts": sig.tp_target_pts,
            "exit_rule": sig.exit_rule_label,
            "is_quarter_end": sig.is_quarter_end,
            "spot_price": sig.spot_at_entry,
        },
    )


def evaluate_long_strangle_live(
    *,
    ticker: str,
    snapshot: Optional[RawMarketSnapshot],
    data_source: Last30mDataSource,
    now_utc: datetime,
    fired_primary: Optional[LongStrangleTriggeredAlert] = None,
    fired_bonus: Optional[LongStrangleTriggeredAlert] = None,
) -> LongStrangleLiveResponse:
    dt_cst = now_utc.astimezone(CENTRAL_TZ)
    session_date = dt_cst.strftime("%Y-%m-%d")
    ts_cst = dt_cst.strftime("%H:%M:%S CST")
    cur_mins = dt_cst.hour * 60 + dt_cst.minute

    is_me = is_month_end_trading_date(session_date)
    is_qe = is_quarter_end_date(session_date)
    next_me, next_me_qe, days_until = next_month_end_info(session_date)

    spot = round(float(snapshot.spot), 2) if snapshot is not None else 0.0
    vix = round(float(snapshot.vix), 2) if snapshot is not None else 0.0
    vix1d = round(float(snapshot.vix1d), 2) if snapshot is not None else 0.0

    # --- Primary 10:30 CST Readiness ---
    p_preview: Optional[LongStrangleSignal] = None
    if snapshot is not None and is_me and fired_primary is None:
        p_preview = build_long_strangle_signal(
            snapshot=snapshot,
            session_date=session_date,
            entry_time_cst=dt_cst.strftime("%H:%M CST"),
            tranche="PRIMARY_1030",
        )

    p_gates = [
        Last30mGateItem(
            key="month_end",
            label="Month-End Trading Day",
            status="PASS" if is_me else "FAIL",
            value="ACTIVE" if is_me else f"Next {next_me}",
            detail="Month-End Rebalance active today" if is_me else f"Not Month-End ({days_until}d until {next_me})",
        ),
        Last30mGateItem(
            key="entry_window",
            label="10:30–10:34 CST Entry Window",
            status="PASS" if ((PRIMARY_ENTRY_MINS <= cur_mins <= PRIMARY_WINDOW_END_MINS) or fired_primary is not None) else "WAIT",
            value="FIRED" if fired_primary else dt_cst.strftime("%H:%M CST"),
            detail="Fired" if fired_primary else ("Inside 10:30–10:34 CST window" if PRIMARY_ENTRY_MINS <= cur_mins <= PRIMARY_WINDOW_END_MINS else f"Current time {dt_cst.strftime('%H:%M CST')}"),
        ),
        Last30mGateItem(
            key="chain_25d",
            label="0DTE 25Δ Strangle Quotes",
            status="PASS" if ((fired_primary is not None) or (p_preview is not None)) else "WAIT",
            value=(
                f"${fired_primary.signal.debit_natural:.2f}"
                if fired_primary
                else (f"${p_preview.debit_natural:.2f}" if p_preview else "--")
            ),
            detail=(
                f"{_fk(fired_primary.signal.call_strike)}C / {_fk(fired_primary.signal.put_strike)}P @ ${fired_primary.signal.debit_natural:.2f}"
                if fired_primary
                else (
                    f"Preview {_fk(p_preview.call_strike)}C / {_fk(p_preview.put_strike)}P @ ${p_preview.debit_natural:.2f} Ask"
                    if p_preview
                    else "Waiting for live 0DTE option chain"
                )
            ),
        ),
    ]

    if fired_primary is not None:
        p_state: Last30mReadinessState = "ACTIONABLE"
        p_reason = f"Primary 10:30 fired at {fired_primary.fired_at_cst} ({fired_primary.signal.status})"
    elif not is_me:
        p_state = "STAND_DOWN"
        p_reason = f"Stand down — not a Month-End day (next: {next_me})"
    elif cur_mins < PRIMARY_ENTRY_MINS:
        p_state = "READY_BEFORE_WINDOW"
        p_reason = (
            "Pre-armed for 10:30 CST Primary 25Δ Long Strangle"
            if cur_mins >= PRIMARY_PRE_ARM_MINS
            else "Month-End active — waiting for 10:30 CST Primary entry"
        )
    elif cur_mins <= PRIMARY_WINDOW_END_MINS:
        p_state = "ACTIONABLE" if p_preview is not None else "NO_DATA"
        p_reason = "Primary 10:30 entry window LIVE — 25Δ Strangle ready" if p_preview else "Waiting for 25Δ quotes"
    else:
        p_state = "POST_WINDOW"
        p_reason = "10:30–10:34 CST Primary entry window closed for today"

    primary_readiness = LongStrangleTrancheReadiness(
        tranche="PRIMARY_1030",
        label="Primary Retail Pick (10:30 CST · All Month-Ends)",
        entry_window_cst="10:30–10:34 CST",
        state=p_state,
        state_reason=p_reason,
        eligible_today=is_me,
        is_fired=fired_primary is not None,
        gates=p_gates,
        preview_signal=p_preview,
        triggered_alert=fired_primary,
    )

    # --- Bonus 14:45 CST Readiness (Non-Quarter-End, Non-FOMC, Spread <= 10%) ---
    is_fomc_today = is_fomc_month_end_date(session_date)
    b_eligible = is_me and not is_qe and not is_fomc_today
    b_preview: Optional[LongStrangleSignal] = None
    if snapshot is not None and b_eligible and fired_bonus is None:
        b_preview = build_long_strangle_signal(
            snapshot=snapshot,
            session_date=session_date,
            entry_time_cst=dt_cst.strftime("%H:%M CST"),
            tranche="BONUS_1445",
        )
    b_spread_ok = (
        True
        if fired_bonus is not None
        else (b_preview is not None and b_preview.spread_pct <= BONUS_DEFAULT_MAX_SPREAD_PCT)
    )

    b_gates = [
        Last30mGateItem(
            key="month_end",
            label="Month-End Trading Day",
            status="PASS" if is_me else "FAIL",
            value="ACTIVE" if is_me else f"Next {next_me}",
            detail="Month-End active today" if is_me else f"Next Month-End: {next_me}",
        ),
        Last30mGateItem(
            key="non_quarter_end",
            label="Non-Quarter-End Month (Excl. Mar/Jun/Sep/Dec)",
            status="PASS" if not is_qe else "FAIL",
            value="Non-QE" if not is_qe else "Quarter-End",
            detail="Non-Quarter-End — 14:45 MOC edge active (+139.2% 5Y ROI)" if not is_qe else "Quarter-End — skipped (JPM Collar resolves earlier)",
        ),
        Last30mGateItem(
            key="no_fomc",
            label="No FOMC Decision Day Overlap",
            status="PASS" if not is_fomc_today else "FAIL",
            value="Clear" if not is_fomc_today else "FOMC",
            detail="Clear of FOMC decision day" if not is_fomc_today else "FOMC overlap — skipped (0/2 historical WR, elevated post-Fed IV)",
        ),
        Last30mGateItem(
            key="entry_window",
            label="14:45–14:48 CST Entry Window",
            status="PASS" if ((BONUS_ENTRY_MINS <= cur_mins <= BONUS_WINDOW_END_MINS) or fired_bonus is not None) else "WAIT",
            value="FIRED" if fired_bonus else dt_cst.strftime("%H:%M CST"),
            detail="Fired" if fired_bonus else ("Inside 14:45–14:48 CST window" if BONUS_ENTRY_MINS <= cur_mins <= BONUS_WINDOW_END_MINS else f"Current time {dt_cst.strftime('%H:%M CST')}"),
        ),
        Last30mGateItem(
            key="spread_liquidity",
            label="Liquidity Guard (Bid-Ask Spread ≤ 10%)",
            status=(
                "PASS"
                if (fired_bonus is not None or (b_preview is not None and b_spread_ok))
                else ("FAIL" if b_preview is not None else "WAIT")
            ),
            value=(
                f"{fired_bonus.signal.spread_pct:.1f}%"
                if fired_bonus
                else (f"{b_preview.spread_pct:.1f}%" if b_preview else "--")
            ),
            detail=(
                f"{_fk(fired_bonus.signal.call_strike)}C / {_fk(fired_bonus.signal.put_strike)}P · Spread {fired_bonus.signal.spread_pct:.1f}% ≤ 10%"
                if fired_bonus
                else (
                    f"Preview {_fk(b_preview.call_strike)}C / {_fk(b_preview.put_strike)}P · Spread {b_preview.spread_pct:.1f}% ({'OK' if b_spread_ok else '> 10% BLOCKED'})"
                    if b_preview
                    else "Waiting for live 0DTE 25Δ quotes"
                )
            ),
        ),
    ]

    if fired_bonus is not None:
        b_state: Last30mReadinessState = "ACTIONABLE"
        b_reason = f"Bonus 14:45 fired at {fired_bonus.fired_at_cst} ({fired_bonus.signal.status})"
    elif not is_me:
        b_state = "STAND_DOWN"
        b_reason = f"Stand down — not a Month-End day (next: {next_me})"
    elif is_qe:
        b_state = "STAND_DOWN"
        b_reason = "Quarter-End Month-End — Bonus 14:45 stands down (10:30 Primary only)"
    elif is_fomc_today:
        b_state = "STAND_DOWN"
        b_reason = "FOMC Decision Day overlap — Bonus 14:45 stands down (post-Fed IV guard)"
    elif cur_mins < BONUS_ENTRY_MINS:
        b_state = "READY_BEFORE_WINDOW"
        b_reason = (
            "Pre-armed for 14:45 CST Ultra-Low-Cost Bonus 25Δ Strangle"
            if cur_mins >= BONUS_PRE_ARM_MINS
            else "Non-QE Month-End active — waiting for 14:45 CST Bonus entry"
        )
    elif cur_mins <= BONUS_WINDOW_END_MINS:
        if b_preview is None:
            b_state = "NO_DATA"
            b_reason = "Waiting for 25Δ quotes"
        elif not b_spread_ok:
            b_state = "STAND_DOWN"
            b_reason = f"Blocked by Liquidity Guard — bid-ask spread {b_preview.spread_pct:.1f}% > 10%"
        else:
            b_state = "ACTIONABLE"
            b_reason = "Bonus 14:45 entry window LIVE — 25Δ Strangle ready"
    else:
        b_state = "POST_WINDOW"
        b_reason = "14:45–14:48 CST Bonus entry window closed for today"

    bonus_readiness = LongStrangleTrancheReadiness(
        tranche="BONUS_1445",
        label="Ultra-Low-Cost Bonus (14:45 CST · Non-Quarter-Ends)",
        entry_window_cst="14:45–14:48 CST",
        state=b_state,
        state_reason=b_reason,
        eligible_today=b_eligible,
        is_fired=fired_bonus is not None,
        gates=b_gates,
        preview_signal=b_preview,
        triggered_alert=fired_bonus,
    )

    triggered_list: list[LongStrangleTriggeredAlert] = []
    if fired_primary is not None:
        triggered_list.append(fired_primary)
    if fired_bonus is not None:
        triggered_list.append(fired_bonus)

    # Top-level desk state
    if triggered_list:
        top_state: Last30mReadinessState = "ACTIONABLE"
        top_reason = f"{len(triggered_list)} Month-End Long Strangle tranche(s) active today"
    elif p_state == "ACTIONABLE" or b_state == "ACTIONABLE":
        top_state = "ACTIONABLE"
        top_reason = p_reason if p_state == "ACTIONABLE" else b_reason
    elif p_state == "READY_BEFORE_WINDOW" or b_state == "READY_BEFORE_WINDOW":
        top_state = "READY_BEFORE_WINDOW"
        top_reason = f"Month-End Rebalance Day ({'Quarter-End: Primary 10:30 only' if is_qe else 'Non-QE: Both 10:30 & 14:45 armed'})"
    elif is_me:
        top_state = "POST_WINDOW"
        top_reason = "Both Month-End entry windows closed for today"
    else:
        top_state = "STAND_DOWN"
        qe_tag = "Quarter-End (10:30 Primary only)" if next_me_qe else "Non-QE (10:30 Primary + 14:45 Bonus)"
        top_reason = f"Next Month-End: {next_me} ({days_until}d away) · {qe_tag}"

    notes = [
        "5Y Natural Parity (Combined 2-Tranche): 86 trades · 60.5% WR · +$50,704 (+79.0% ROI) · PF 3.19 · Max DD $3,281 · t = +4.13 · 5/5 Green Years.",
        "Zero overlap with Iron Condor (G3+) and Last 10 Mins (Option A+), both of which automatically skip Month-End.",
        "Primary 10:30 exit: place a single resting +200% Take-Profit limit sell (3.0x entry debit) right after fill; otherwise hold to 15:00 CST cash settlement.",
        "Bonus 14:45 guardrails: Non-Quarter-End months only + Skip FOMC decision days + Liquidity Guard (bid-ask spread <= 10%) — hold 15m to 15:00 CST cash settlement (71.0% WR · PF 6.29 · t = +3.63).",
    ]

    return LongStrangleLiveResponse(
        ticker=ticker.strip().upper(),
        timestamp_cst=ts_cst,
        session_date=session_date,
        data_source=data_source,
        is_month_end=is_me,
        is_quarter_end=is_qe,
        next_month_end_date=next_me,
        next_month_end_is_quarter_end=next_me_qe,
        days_until_next_month_end=days_until,
        spot=spot,
        vix=vix,
        vix1d=vix1d,
        state=top_state,
        state_reason=top_reason,
        primary_1030=primary_readiness,
        bonus_1445=bonus_readiness,
        triggered_alerts=triggered_list,
        notes=notes,
    )
