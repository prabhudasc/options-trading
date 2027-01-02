"""Vertical Spread Desk — Clean All-4 0DTE Vertical Spreads (V1 + V2 + V3 + V4).

All 4 Level-3 defined-risk 10-wide 0DTE SPX Vertical Spread families (Max Risk <= $1,000/ct):
  1. V1_0930_CALL_DEBIT  (09:30–09:40 CST): Buy (ATM)C / Sell (ATM+10)C
     Gates: PrevDayRet > +0.50% & UP_VOL_CRUSH (Spot >= Open & VIX <= OpenVIX)
     Exit:  TP +100% / SL -50% of entry debit, else 15:00 CST European cash settlement.
  2. V2_1200_CALL_CREDIT (12:00–12:10 CST): Sell 25Δ C / Buy +10pt C
     Gates: P/C_OI < 0.85 & PutSlope < +1.0v
     Exit:  Hold to 15:00 CST European cash settlement ($0 exit friction).
  3. V3_1330_PUT_DEBIT   (13:30–13:40 CST): Buy (ATM)P / Sell (ATM-10)P
     Gates: UP_VOL_CRUSH & P/C_OI > 1.20
     Exit:  Hold to 15:00 CST European cash settlement ($0 exit friction).
  4. V4_1330_PUT_CREDIT  (13:30–13:40 CST): Sell 15Δ P / Buy -10pt P
     Gates: Spot > Call Wall & P/C_OI < 0.95
     Exit:  Hold to 15:00 CST European cash settlement ($0 exit friction).

1:1 parity across Live, Simulated, Historical, and Consolidated Alerts.
Plain Buy / Sell wording everywhere (no BTO/STO).
"""

from __future__ import annotations

import json
import math
import pickle
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from app.last30m import DEFAULT_FEE_PER_LEG
from app.market_calendar import is_us_half_day, market_close_cst_minutes
from app.safety_utils import atomic_write_json, is_valid_live_option_quote, safe_read_json
from app.models import (
    AlertEvent,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    RawMarketSnapshot,
    VerticalDeskBacktestRequest,
    VerticalDeskBacktestResponse,
    VerticalDeskBacktestSummary,
    VerticalDeskCandidate,
    VerticalDeskKillSwitchStatus,
    VerticalDeskKillSwitchTrancheStatus,
    VerticalDeskLiveResponse,
    VerticalDeskSimFrame,
    VerticalDeskSimPosition,
    VerticalDeskSimRequest,
    VerticalDeskSimResponse,
    VerticalDeskTradeRecord,
    VerticalDeskTrancheId,
    VerticalDeskTrancheReadiness,
    VerticalDeskTriggeredAlert,
)
from app.non_me_strangle import _norm_iv_pct

CENTRAL_TZ = ZoneInfo("America/Chicago")

INDEX_VERSION = 2
MAX_RISK_CAP_DEFAULT = 1000.0

V1_ENTRY_SECS = 9 * 3600 + 30 * 60
V1_END_SECS = 9 * 3600 + 40 * 60
V2_ENTRY_SECS = 12 * 3600
V2_END_SECS = 12 * 3600 + 10 * 60
V3_ENTRY_SECS = 13 * 3600 + 30 * 60
V3_END_SECS = 13 * 3600 + 40 * 60
V4_ENTRY_SECS = 13 * 3600 + 30 * 60
V4_END_SECS = 13 * 3600 + 40 * 60

V1_MIN_PREV_RET = 0.50
V2_MAX_PC_OI = 0.85
V2_MAX_PUT_SLOPE = 1.0
V3_MIN_PC_OI = 1.20
V4_MAX_PC_OI = 0.95

# Live Edge-Decay Kill Switch Constants
KS_DEBIT_WINDOW = 20
KS_DEBIT_MIN_TRADES = 10
KS_DEBIT_MIN_WR = 45.0
KS_DEBIT_MIN_PF = 1.05
KS_CREDIT_WINDOW = 30
KS_CREDIT_BIG_LOSS_USD = -700.0
KS_CREDIT_MAX_BIG_LOSSES = 2
KS_DESK_HARD_STOP_DD = -1200.0

_TRANCHE_KS_META: list[tuple[VerticalDeskTrancheId, str, str, int]] = [
    ("V1_0930_CALL_DEBIT", "V1 · 09:30 Bull Call Debit (200-DMA Bull)", "DEBIT", KS_DEBIT_WINDOW),
    ("V3_1330_PUT_DEBIT", "V3 · 13:30 Bear Put Debit", "DEBIT", KS_DEBIT_WINDOW),
    ("V4_1330_PUT_CREDIT", "V4 · 13:30 Bull Put Credit", "CREDIT", KS_CREDIT_WINDOW),
]


class VerticalDeskKillSwitchManager:
    """Hybrid rolling Edge-Decay Kill Switch (recent cached history + live SQLite/JSON outcomes)."""

    def __init__(self, cache_dir: Optional[Path] = None, state_path: Optional[Path] = None) -> None:
        self._lock = threading.Lock()
        self._cache_dir = cache_dir
        self._state_path = state_path
        self._live_trades: list[dict[str, Any]] = []
        self._rearm_desk_offset: int = 0
        self._rearm_tranche_offsets: dict[str, int] = {}
        self._rearm_watermark_iso: Optional[str] = None
        self._seed_loaded: bool = False
        self._seed_trades: list[dict[str, Any]] = []
        self._load_state()

    def _load_state(self) -> None:
        if self._state_path is None:
            return
        data = safe_read_json(self._state_path, context="VerticalDeskKillSwitchManager")
        if isinstance(data, dict):
            self._live_trades = list(data.get("live_trades") or [])
            self._rearm_desk_offset = int(data.get("rearm_desk_offset") or 0)
            self._rearm_tranche_offsets = {
                str(k): int(v) for k, v in (data.get("rearm_tranche_offsets") or {}).items()
            }
            self._rearm_watermark_iso = data.get("rearm_watermark_iso")

    def _save_state(self) -> None:
        if self._state_path is None:
            return
        try:
            payload = {
                "live_trades": self._live_trades,
                "rearm_desk_offset": self._rearm_desk_offset,
                "rearm_tranche_offsets": self._rearm_tranche_offsets,
                "rearm_watermark_iso": self._rearm_watermark_iso,
            }
            atomic_write_json(self._state_path, payload)
        except Exception:
            pass

    def _ensure_seed_locked(self) -> None:
        if self._seed_loaded:
            return
        self._seed_loaded = True
        if self._cache_dir is None or not self._cache_dir.exists():
            return
        p = _index_path(self._cache_dir, "SPX")
        if not p.exists():
            return
        try:
            res = run_vertical_desk_backtest(
                VerticalDeskBacktestRequest(ticker="SPX", start_date="2024-01-01", end_date=date.today().isoformat()),
                cache_dir=self._cache_dir,
            )
            self._seed_trades = [
                {"id": f"{t.date}:{t.tranche}", "date": t.date, "tranche": t.tranche, "nat_pnl": float(t.nat_pnl)}
                for t in res.trades
            ]
        except Exception:
            self._seed_trades = []

    def _combined_trades_locked(self) -> list[dict[str, Any]]:
        self._ensure_seed_locked()
        by_id: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for t in self._seed_trades:
            tid = str(t["id"])
            if tid not in by_id:
                order.append(tid)
            by_id[tid] = t
        for t in self._live_trades:
            tid = str(t["id"])
            if tid not in by_id:
                order.append(tid)
            by_id[tid] = t
        return [by_id[k] for k in order]

    def record_live_trade(self, session_date: str, tranche: VerticalDeskTrancheId, nat_pnl: float) -> None:
        with self._lock:
            tid = f"{session_date}:{tranche}"
            rec = {
                "id": tid,
                "date": session_date,
                "tranche": tranche,
                "nat_pnl": round(float(nat_pnl), 2),
                "recorded_at": datetime.now(timezone.utc).isoformat(),
            }
            self._live_trades = [t for t in self._live_trades if t.get("id") != tid]
            self._live_trades.append(rec)
            self._save_state()

    def rearm(self, target: str = "ALL") -> VerticalDeskKillSwitchStatus:
        with self._lock:
            comb = self._combined_trades_locked()
            now_iso = datetime.now(timezone.utc).isoformat()
            self._rearm_watermark_iso = now_iso
            if target in ("ALL", "DESK"):
                self._rearm_desk_offset = len(comb)
            for t_id, _lbl, _knd, _win in _TRANCHE_KS_META:
                if target in ("ALL", t_id):
                    cnt_t = sum(1 for x in comb if x["tranche"] == t_id)
                    self._rearm_tranche_offsets[t_id] = cnt_t
            self._save_state()
        return self.evaluate()

    def evaluate(self) -> VerticalDeskKillSwitchStatus:
        with self._lock:
            comb = self._combined_trades_locked()
            # Desk-level peak-to-trough DD (from rearm offset, or across live/recent window)
            desk_seq = comb[self._rearm_desk_offset :]
            eq = 0.0
            pk = 0.0
            worst_dd = 0.0
            for item in desk_seq:
                eq += float(item["nat_pnl"])
                if eq > pk:
                    pk = eq
                cur_dd = eq - pk
                if cur_dd < worst_dd:
                    worst_dd = cur_dd
            # Active drawdown from peak right now (so recovery clears, or worst_dd trips until re-armed!)
            live_dd = round(eq - pk, 2)
            desk_tripped = worst_dd <= KS_DESK_HARD_STOP_DD
            desk_reason = (
                f"HARD STOP TRIPPED (DD ${worst_dd:+,.0f} ≤ ${KS_DESK_HARD_STOP_DD:,.0f})"
                if desk_tripped
                else f"HEALTHY (Live DD ${live_dd:+,.0f} vs ${KS_DESK_HARD_STOP_DD:,.0f} stop)"
            )

            tranche_statuses: list[VerticalDeskKillSwitchTrancheStatus] = []
            any_tranche_tripped = False

            for t_id, t_lbl, kind, win_sz in _TRANCHE_KS_META:
                all_t = [x for x in comb if x["tranche"] == t_id]
                off = self._rearm_tranche_offsets.get(t_id, 0)
                active_t = all_t[off:]
                window = active_t[-win_sz:]
                n_w = len(window)
                pnls = [float(x["nat_pnl"]) for x in window]
                wins = [p for p in pnls if p > 0.0]
                losses = [p for p in pnls if p <= 0.0]
                wr = round(len(wins) / n_w * 100.0, 1) if n_w > 0 else 100.0
                gw = sum(wins)
                gl = -sum(losses)
                pf = round((gw / gl) if gl > 0.0 else (99.9 if gw > 0.0 else 0.0), 2)
                big_l = sum(1 for p in pnls if p <= KS_CREDIT_BIG_LOSS_USD)
                roll_pnl = round(sum(pnls), 2)
                manually_rearmed = off > 0 and n_w == 0

                tripped = False
                reason = "HEALTHY"
                if manually_rearmed:
                    reason = "RE-ARMED (awaiting new trades)"
                elif kind == "DEBIT":
                    if n_w >= KS_DEBIT_MIN_TRADES and (wr < KS_DEBIT_MIN_WR or pf < KS_DEBIT_MIN_PF):
                        tripped = True
                        reason = f"DEBIT DECAY ({n_w}t: WR {wr:.1f}% < {KS_DEBIT_MIN_WR:.0f}% or PF {pf:.2f} < {KS_DEBIT_MIN_PF:.2f})"
                else:
                    if big_l >= KS_CREDIT_MAX_BIG_LOSSES:
                        tripped = True
                        reason = f"CREDIT TAIL ALERT ({big_l} losses ≤ ${KS_CREDIT_BIG_LOSS_USD:,.0f} in last {n_w}t)"

                if tripped:
                    any_tranche_tripped = True
                tranche_statuses.append(
                    VerticalDeskKillSwitchTrancheStatus(
                        tranche=t_id,
                        tranche_label=t_lbl,
                        kind=kind,  # type: ignore[arg-type]
                        window_size=win_sz,
                        trades_in_window=n_w,
                        win_rate_pct=wr,
                        profit_factor=pf,
                        big_losses_in_window=big_l,
                        rolling_pnl_usd=roll_pnl,
                        tripped=tripped,
                        manually_rearmed=manually_rearmed,
                        reason=reason,
                    )
                )

            return VerticalDeskKillSwitchStatus(
                desk_tripped=desk_tripped,
                desk_drawdown_usd=round(worst_dd if desk_tripped else live_dd, 2),
                desk_hard_stop_usd=KS_DESK_HARD_STOP_DD,
                desk_peak_equity_usd=round(pk, 2),
                desk_current_equity_usd=round(eq, 2),
                desk_reason=desk_reason,
                any_tripped=desk_tripped or any_tranche_tripped,
                live_trades_recorded=len(self._live_trades),
                rearm_watermark_iso=self._rearm_watermark_iso,
                tranches=tranche_statuses,
            )

_INDEX_LOCK = threading.RLock()
_INDEX_MEM_CACHE: dict[str, dict[str, dict[str, Any]]] = {}
_PREV_RET_CACHE: dict[str, dict[str, float]] = {}
_SMA200_CACHE: dict[str, dict[str, tuple[float, bool]]] = {}


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _compute_daily_regime_maps(cache_dir: Path, ticker: str = "SPX") -> tuple[dict[str, float], dict[str, tuple[float, bool]]]:
    """Strictly causal prior-day return (%) and 200-DMA bull-regime map for every cached session."""
    key = f"{ticker.upper()}::{cache_dir}"
    with _INDEX_LOCK:
        if key in _PREV_RET_CACHE and key in _SMA200_CACHE:
            return _PREV_RET_CACHE[key], _SMA200_CACHE[key]
    daily_close: dict[str, float] = {}
    for folder in sorted(cache_dir.glob(f"{ticker.upper()}_*_1m")):
        parts = folder.name.split("_")
        if len(parts) != 3:
            continue
        ds = parts[1]
        bp = folder / "bars.parquet"
        if not bp.exists():
            continue
        try:
            bdf = pl.read_parquet(bp, columns=["bar_epoch", "close"]).sort("bar_epoch")
            if len(bdf) > 0:
                daily_close[ds] = float(bdf["close"][-1])
        except Exception:
            continue
    s_dates = sorted(daily_close.keys())
    ret_out: dict[str, float] = {}
    sma_out: dict[str, tuple[float, bool]] = {}
    closes_arr = [daily_close[d] for d in s_dates]
    for i, ds in enumerate(s_dates):
        if i >= 2 and closes_arr[i - 2] > 0.0:
            ret_out[ds] = round((closes_arr[i - 1] - closes_arr[i - 2]) / closes_arr[i - 2] * 100.0, 3)
        else:
            ret_out[ds] = 0.0
        if i >= 200:
            sma = float(np.mean(closes_arr[i - 200 : i]))
            prev_c = closes_arr[i - 1]
            sma_out[ds] = (round(sma, 2), prev_c > sma)
        elif i >= 50:
            # Warmup fallback for early 2022 sessions with <200 prior cached days
            sma = float(np.mean(closes_arr[:i]))
            prev_c = closes_arr[i - 1]
            sma_out[ds] = (round(sma, 2), prev_c > sma)
        else:
            sma_out[ds] = (0.0, False)
    with _INDEX_LOCK:
        _PREV_RET_CACHE[key] = ret_out
        _SMA200_CACHE[key] = sma_out
    return ret_out, sma_out


def _compute_prev_day_ret_map(cache_dir: Path, ticker: str = "SPX") -> dict[str, float]:
    rmap, _ = _compute_daily_regime_maps(cache_dir, ticker)
    return rmap


def get_live_sma200_regime(ticker: str, session_date: str, cache_dir: Optional[Path], spot: float = 0.0) -> tuple[float, bool]:
    """Strictly causal (sma200, is_bull_above_200dma) for live/sim session_date."""
    if cache_dir is None or not cache_dir.exists():
        return (0.0, True)
    _, smap = _compute_daily_regime_maps(cache_dir, ticker)
    if session_date in smap:
        sma, above = smap[session_date]
        if sma > 0.0 and spot > 0.0:
            return (sma, spot > sma)
        return (sma, above)
    prior_dates = sorted(d for d in smap.keys() if d < session_date)
    if prior_dates:
        last_sma, last_above = smap[prior_dates[-1]]
        if last_sma > 0.0 and spot > 0.0:
            return (last_sma, spot > last_sma)
        return (last_sma, last_above)
    return (0.0, True)


def get_live_prev_day_return(ticker: str, session_date: str, cache_dir: Path) -> float:
    """Strictly causal prior-day return (%) for live session_date from cached prior sessions."""
    rmap = _compute_prev_day_ret_map(cache_dir, ticker)
    if session_date in rmap:
        return rmap[session_date]
    prior_dates = sorted(d for d in rmap.keys() if d < session_date)
    if len(prior_dates) >= 2:
        # Need the return of prior_dates[-1] vs prior_dates[-2]
        daily_close: dict[str, float] = {}
        for ds in prior_dates[-2:]:
            bp = cache_dir / f"{ticker.upper()}_{ds}_1m" / "bars.parquet"
            if bp.exists():
                try:
                    bdf = pl.read_parquet(bp, columns=["bar_epoch", "close"]).sort("bar_epoch")
                    if len(bdf) > 0:
                        daily_close[ds] = float(bdf["close"][-1])
                except Exception:
                    pass
        if len(daily_close) == 2:
            c1 = daily_close[prior_dates[-2]]
            c2 = daily_close[prior_dates[-1]]
            if c1 > 0.0:
                return round((c2 - c1) / c1 * 100.0, 3)
    return 0.0


def _compute_vertical_micro(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    spot: float,
) -> dict[str, float]:
    """Compute near-spot P/C OI ratio, 0DTE Call Wall, ATM IV, and 25D Put Skew Slope."""
    atm = round(spot / 5.0) * 5.0 if spot > 0.0 else 0.0
    near_c_oi = 0.0
    near_p_oi = 0.0
    cg: dict[float, float] = {}
    for (k, r), (_b, _a, _m, _d, gm, _iv, oi) in c0.items():
        if abs(k - spot) <= 100.0 and oi > 0.0:
            if r == "C":
                near_c_oi += oi
            else:
                near_p_oi += oi
        if r == "C" and oi > 0.0 and gm > 0.0:
            g = gm * oi * 100.0 * spot * spot * 0.01 / 1e6
            cg[k] = cg.get(k, 0.0) + g

    call_wall = max(cg.items(), key=lambda x: x[1])[0] if cg else (atm + 50.0)
    pc_oi = (near_p_oi / near_c_oi) if near_c_oi > 0.0 else 1.0

    qc = c0.get((atm, "C"))
    qp = c0.get((atm, "P"))
    iv_c = _norm_iv_pct(qc[5]) if qc else 0.0
    iv_p = _norm_iv_pct(qp[5]) if qp else 0.0
    iv_atm = 0.5 * (iv_c + iv_p) if (iv_c > 0.0 and iv_p > 0.0) else max(iv_c, iv_p)

    p25 = min(
        [
            (abs(abs(v[3]) - 0.25), _norm_iv_pct(v[5]))
            for k, v in c0.items()
            if k[1] == "P" and k[0] <= spot and v[0] > 0.0 and v[5] > 0.0
        ],
        key=lambda x: x[0],
        default=None,
    )
    iv_25p = p25[1] if p25 else iv_atm
    put_slope = iv_25p - iv_atm

    return {
        "pc_oi": round(pc_oi, 3),
        "call_wall": float(call_wall),
        "iv_atm": round(iv_atm, 2),
        "put_slope": round(put_slope, 2),
    }


def _find_delta_strike(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    right: str,
    target_abs_delta: float,
    spot: float,
) -> Optional[float]:
    best: Optional[float] = None
    best_err = 999.0
    for (k, r), v in c0.items():
        if r != right:
            continue
        if right == "C" and k < spot:
            continue
        if right == "P" and k > spot:
            continue
        b, a, dl = v[0], v[1], abs(v[3])
        if b <= 0.15 or a <= b or dl <= 0.02 or dl >= 0.48:
            continue
        err = abs(dl - target_abs_delta)
        if err < best_err:
            best_err = err
            best = k
    if best is None or best_err > 0.08:
        return None
    return best


def _extract_0dte_chain_from_df(
    chain_df: Optional[pl.DataFrame],
    session_date: str,
) -> dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]:
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]] = {}
    if chain_df is None or chain_df.is_empty():
        return c0
    cols = set(chain_df.columns)
    sub = chain_df
    if "expiration" in cols:
        exps = sorted(str(e) for e in chain_df["expiration"].unique().to_list() if e is not None)
        if session_date not in exps:
            return c0
        sub = chain_df.filter(pl.col("expiration").cast(pl.Utf8) == session_date)
    for row in sub.iter_rows(named=True):
        try:
            k = float(row.get("strike") or 0.0)
            r = str(row.get("right") or "").upper()[:1]
            if not (math.isfinite(k) and k > 0.0 and r in ("C", "P")):
                continue
            b = float(row.get("bid") or 0.0)
            a = float(row.get("ask") or 0.0)
            if not is_valid_live_option_quote(b, a):
                continue
            raw_m = row.get("mid")
            m = float(raw_m) if (raw_m is not None and math.isfinite(float(raw_m)) and float(raw_m) > 0.0) else 0.5 * (b + a)
            dl = float(row.get("delta") or 0.0)
            gm = float(row.get("gamma") or 0.0)
            iv = float(row.get("iv") or 0.0)
            oi = float(row.get("open_interest") or 0.0)
            if not math.isfinite(dl):
                continue
        except (TypeError, ValueError):
            continue
        c0[(k, r)] = (
            b,
            a,
            m,
            dl,
            gm if math.isfinite(gm) else 0.0,
            iv if math.isfinite(iv) else 0.0,
            oi if math.isfinite(oi) else 0.0,
        )
    return c0


def _build_vertical_candidate(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    spot: float,
    tranche: VerticalDeskTrancheId,
    session_date: str,
    max_risk_cap: float = MAX_RISK_CAP_DEFAULT,
) -> Optional[VerticalDeskCandidate]:
    atm = round(spot / 5.0) * 5.0
    if tranche == "V1_0930_CALL_DEBIT":
        family = "CALL_DEBIT"
        opt_type = "CALL"
        right = "C"
        is_credit = False
        k_long, k_short = atm, atm + 10.0
        t_lbl = "V1 · 09:30 Bull Call Debit (ATM/+10)"
        exit_lbl = "TP +100% / SL -50% or 15:00 CST Cash Settle"
    elif tranche == "V2_1200_CALL_CREDIT":
        family = "CALL_CREDIT"
        opt_type = "CALL"
        right = "C"
        is_credit = True
        ks = _find_delta_strike(c0, "C", 0.25, spot)
        if ks is None:
            return None
        k_short, k_long = ks, ks + 10.0
        t_lbl = "V2 · 12:00 Bear Call Credit (25Δ 10w)"
        exit_lbl = "Hold to 15:00 CST Cash Settle ($0 exit fee)"
    elif tranche == "V3_1330_PUT_DEBIT":
        family = "PUT_DEBIT"
        opt_type = "PUT"
        right = "P"
        is_credit = False
        k_long, k_short = atm, atm - 10.0
        t_lbl = "V3 · 13:30 Bear Put Debit (ATM/-10)"
        exit_lbl = "Hold to 15:00 CST Cash Settle ($0 exit fee)"
    else:  # V4_1330_PUT_CREDIT
        family = "PUT_CREDIT"
        opt_type = "PUT"
        right = "P"
        is_credit = True
        ks = _find_delta_strike(c0, "P", 0.15, spot)
        if ks is None:
            return None
        k_short, k_long = ks, ks - 10.0
        t_lbl = "V4 · 13:30 Bull Put Credit (15Δ 10w)"
        exit_lbl = "Hold to 15:00 CST Cash Settle ($0 exit fee)"

    ql = c0.get((k_long, right))
    qs = c0.get((k_short, right))
    if not ql or not qs:
        return None
    bl, al, ml = ql[0], ql[1], ql[2]
    bs, as_, ms = qs[0], qs[1], qs[2]
    if al <= 0.0 or bl < 0.0 or al < bl or as_ <= 0.0 or bs < 0.0 or as_ < bs:
        return None

    width = abs(k_long - k_short)
    comb_sp = (al - bl) + (as_ - bs)
    mid_deb = ml - ms
    cob_deb = mid_deb + min(0.10 * comb_sp, 0.15)
    nat_deb = al - bs

    if is_credit:
        mid_crd = -mid_deb
        cob_crd = -cob_deb
        nat_crd = -nat_deb
        if mid_crd < 0.45 or nat_crd < 0.25 or mid_crd >= width - 0.20:
            return None
        if comb_sp > max(2.2, 0.60 * max(mid_crd, 0.5)):
            return None
        entry_mid_usd = round(mid_crd * 100.0, 2)
        entry_cob_usd = round(cob_crd * 100.0, 2)
        entry_nat_usd = round(nat_crd * 100.0, 2)
        max_risk_cob = round((width - cob_crd) * 100.0, 2)
        max_risk_nat = round((width - nat_crd) * 100.0, 2)
        max_rew_cob = entry_cob_usd
        max_rew_nat = entry_nat_usd
        ticket = f"Sell 1 {_fk(k_short)}{right} / Buy 1 {_fk(k_long)}{right} @ ${cob_crd:.2f} CR COB (${nat_crd:.2f} Nat)"
    else:
        if mid_deb < 0.45 or nat_deb >= width - 0.35:
            return None
        if comb_sp > max(2.2, 0.55 * max(mid_deb, 0.5)):
            return None
        entry_mid_usd = round(mid_deb * 100.0, 2)
        entry_cob_usd = round(cob_deb * 100.0, 2)
        entry_nat_usd = round(nat_deb * 100.0, 2)
        max_risk_cob = entry_cob_usd
        max_risk_nat = entry_nat_usd
        max_rew_cob = round((width - cob_deb) * 100.0, 2)
        max_rew_nat = round((width - nat_deb) * 100.0, 2)
        ticket = f"Buy 1 {_fk(k_long)}{right} / Sell 1 {_fk(k_short)}{right} @ ${cob_deb:.2f} DB COB (${nat_deb:.2f} Nat)"

    if max_risk_cob < 40.0 or max_risk_nat > max_risk_cap or max_rew_nat < 25.0:
        return None

    return VerticalDeskCandidate(
        tranche=tranche,
        tranche_label=t_lbl,
        family=family,
        option_type=opt_type,
        order_side="CREDIT" if is_credit else "DEBIT",
        long_strike=k_long,
        short_strike=k_short,
        width=width,
        expiration=session_date,
        entry_mid_usd=entry_mid_usd,
        entry_cob_usd=entry_cob_usd,
        entry_nat_usd=entry_nat_usd,
        max_risk_cob_usd=max_risk_cob,
        max_risk_nat_usd=max_risk_nat,
        max_reward_cob_usd=max_rew_cob,
        max_reward_nat_usd=max_rew_nat,
        exit_rule_label=exit_lbl,
        order_ticket_text=ticket,
    )


def _eval_vertical_trade_on_session(
    cand: VerticalDeskCandidate,
    entry_epoch: int,
    settle_spot: float,
    chain_0: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]],
    sorted_epochs: list[int],
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> tuple[float, float, str, str]:
    """Return (cob_pnl, nat_pnl, exit_time_cst, exit_reason)."""
    right = "C" if cand.option_type == "CALL" else "P"
    is_credit = cand.order_side == "CREDIT"
    ent_fee = 2.0 * fee_per_leg
    rt_fee = 4.0 * fee_per_leg

    # Debit-basis prices in points (negative for credit spreads)
    mid_deb = (-cand.entry_mid_usd if is_credit else cand.entry_mid_usd) / 100.0
    cob_deb = (-cand.entry_cob_usd if is_credit else cand.entry_cob_usd) / 100.0
    nat_deb = (-cand.entry_nat_usd if is_credit else cand.entry_nat_usd) / 100.0

    intr_l = max(0.0, settle_spot - cand.long_strike) if right == "C" else max(0.0, cand.long_strike - settle_spot)
    intr_s = max(0.0, settle_spot - cand.short_strike) if right == "C" else max(0.0, cand.short_strike - settle_spot)
    exp_val = intr_l - intr_s

    hold_cob = round((exp_val - cob_deb) * 100.0 - ent_fee, 2)
    hold_nat = round((exp_val - nat_deb) * 100.0 - ent_fee, 2)

    # V2, V3, V4 hold to 15:00 CST European Cash Settlement
    if cand.tranche != "V1_0930_CALL_DEBIT":
        return hold_cob, hold_nat, "15:00 CST", "EXPIRY_SETTLE"

    # V1: Active TP +100% / SL -50% of entry debit (checked every 2 mins until 5 mins before close)
    ref_basis = cand.entry_mid_usd
    last_check_ep = sorted_epochs[-6] if len(sorted_epochs) > 6 else sorted_epochs[-1]
    for idx_ep, ep in enumerate(sorted_epochs):
        if ep <= entry_epoch or ep > last_check_ep:
            continue
        if idx_ep % 2 == 1:
            continue
        c_n = chain_0.get(ep)
        if not c_n:
            continue
        qln = c_n.get((cand.long_strike, right))
        qsn = c_n.get((cand.short_strike, right))
        if not qln or not qsn:
            continue
        bln, aln, mln = qln[0], qln[1], qln[2]
        bsn, asn, msn = qsn[0], qsn[1], qsn[2]
        if aln < bln or asn < bsn or aln <= 0.0 or asn <= 0.0:
            continue
        val_mid = mln - msn
        pnl_mid = (val_mid - mid_deb) * 100.0
        if pnl_mid > cand.width * 100.0 + 50.0 or pnl_mid < -(cand.width * 100.0 + 50.0):
            continue
        pct = pnl_mid / ref_basis
        if pct >= 1.00 or pct <= -0.50:
            sp_n = (aln - bln) + (asn - bsn)
            val_cob = val_mid - min(0.10 * sp_n, 0.15)
            val_nat = bln - asn
            pnl_cob = round((val_cob - cob_deb) * 100.0 - rt_fee, 2)
            pnl_nat = round((val_nat - nat_deb) * 100.0 - rt_fee, 2)
            ex_dt = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
            reason = "TP_100" if pct >= 1.00 else "SL_50"
            return pnl_cob, pnl_nat, ex_dt.strftime("%H:%M CST"), reason

    return hold_cob, hold_nat, "15:00 CST", "EXPIRY_SETTLE"


def _index_path(cache_dir: Path, ticker: str) -> Path:
    idx_dir = cache_dir / f".vertical_desk_index_v{INDEX_VERSION}"
    idx_dir.mkdir(parents=True, exist_ok=True)
    return idx_dir / f"_index_{ticker.upper()}.pkl"


def _build_session_record(
    folder: Path,
    prev_day_ret: float,
    sma200: float = 0.0,
    above_sma200: bool = True,
) -> Optional[dict[str, Any]]:
    ds = folder.name.split("_")[1]
    bp = folder / "bars.parquet"
    cp = folder / "chains.parquet"
    if not bp.exists() or not cp.exists():
        return None
    try:
        b_df = pl.read_parquet(bp).sort("bar_epoch")
        if len(b_df) < 120:
            return None
        c_df = pl.read_parquet(cp)
    except Exception:
        return None

    exps = sorted(str(e) for e in c_df["expiration"].unique().to_list() if e is not None)
    if not exps or exps[0] != ds:
        return None
    exp0 = exps[0]

    sorted_epochs: list[int] = []
    closes: list[float] = []
    vix_map: dict[int, float] = {}
    cst_map: dict[tuple[int, int], tuple[int, int]] = {}
    open_px = float(b_df["open"][0])
    open_vix = float(b_df["vix"][0] or 0.0)

    for i_b, row in enumerate(b_df.iter_rows(named=True)):
        ep = int(row["bar_epoch"])
        sorted_epochs.append(ep)
        closes.append(float(row["close"]))
        vix_map[ep] = float(row.get("vix") or 0.0)
        dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        cst_map[(dt_c.hour, dt_c.minute)] = (ep, i_b)

    settle_spot = closes[-1]
    cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv", "open_interest"]
    chain_0: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]] = {}
    for ep, k, r, b, a, m, dl, gm, iv, oi in c_df.filter(pl.col("expiration") == exp0).select(cols).iter_rows():
        dl_f = float(dl) if (dl is not None and math.isfinite(float(dl))) else 0.0
        chain_0.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
            float(b or 0.0),
            float(a or 0.0),
            float(m or 0.0),
            dl_f,
            float(gm or 0.0),
            float(iv or 0.0),
            float(oi or 0.0),
        )

    tranches_out: dict[str, dict[str, Any]] = {}
    specs: list[tuple[VerticalDeskTrancheId, int, int, str]] = [
        ("V1_0930_CALL_DEBIT", 9, 30, "09:30 CST"),
        ("V3_1330_PUT_DEBIT", 13, 30, "13:30 CST"),
        ("V4_1330_PUT_CREDIT", 13, 30, "13:30 CST"),
    ]

    for t_id, hh, mm, t_lbl in specs:
        if (hh, mm) not in cst_map:
            continue
        ent_ep, ent_i = cst_map[(hh, mm)]
        # Causal fill: closes[ent_i] is known at ent_ep + 60 -> pair with chain[ent_ep + 60] (fallback ent_ep if absent)
        fill_ep = (ent_ep + 60) if (ent_ep + 60) in chain_0 else ent_ep
        c0_e = chain_0.get(fill_ep)
        if not c0_e or len(c0_e) < 20:
            continue
        spot = closes[ent_i]
        vix = vix_map.get(ent_ep, 0.0)
        if vix <= 0.0:
            continue
        mv = _compute_vertical_micro(c0_e, spot)
        if mv["iv_atm"] <= 0.0:
            continue
        ret_open = (spot - open_px) / open_px * 100.0 if open_px > 0.0 else 0.0
        dvix_am = vix - open_vix if open_vix > 0.0 else 0.0
        is_up_vol_crush = (ret_open >= 0.0) and (dvix_am <= 0.0)

        cand = _build_vertical_candidate(c0_e, spot, t_id, ds, max_risk_cap=MAX_RISK_CAP_DEFAULT)
        if cand is None:
            continue
        cob_pnl, nat_pnl, ex_tm, ex_rsn = _eval_vertical_trade_on_session(
            cand, fill_ep, settle_spot, chain_0, sorted_epochs, fee_per_leg=DEFAULT_FEE_PER_LEG
        )
        tranches_out[t_id] = {
            "entry_time_cst": t_lbl,
            "exit_time_cst": ex_tm,
            "exit_reason": ex_rsn,
            "spot_entry": round(spot, 2),
            "settle_spot": round(settle_spot, 2),
            "vix": round(vix, 2),
            "dvix_am": round(dvix_am, 2),
            "is_up_vol_crush": is_up_vol_crush,
            "prev_day_ret": round(prev_day_ret, 3),
            "sma200": round(sma200, 2),
            "above_sma200": (spot > sma200) if sma200 > 0.0 else above_sma200,
            "pc_oi": mv["pc_oi"],
            "put_slope": mv["put_slope"],
            "call_wall": mv["call_wall"],
            "above_cw": spot > mv["call_wall"],
            "candidate": cand.model_dump(),
            "cob_pnl_base": cob_pnl,
            "nat_pnl_base": nat_pnl,
            "is_active_exit": ex_rsn != "EXPIRY_SETTLE",
        }

    return {"date": ds, "tranches": tranches_out}


def _load_or_build_index(cache_dir: Path, ticker: str = "SPX") -> dict[str, dict[str, Any]]:
    t_up = ticker.upper()
    with _INDEX_LOCK:
        if t_up in _INDEX_MEM_CACHE:
            return _INDEX_MEM_CACHE[t_up]
        p = _index_path(cache_dir, t_up)
        from app.cache_manifest import fast_pickle_dump_atomic, fast_pickle_load, list_cached_1m_dates_fast

        idx_data: dict[str, dict[str, Any]] = {}
        if p.exists():
            try:
                loaded = fast_pickle_load(p)
                if isinstance(loaded, dict):
                    idx_data = loaded
            except Exception:
                idx_data = {}

        all_d = [d for d in list_cached_1m_dates_fast(cache_dir, t_up) if d >= "2022-01-01"]
        missing = [cache_dir / f"{t_up}_{d}_1m" for d in all_d if d not in idx_data]
        if missing:
            prev_map, sma_map = _compute_daily_regime_maps(cache_dir, t_up)
            with ThreadPoolExecutor(max_workers=4) as ex:
                futs = [
                    ex.submit(
                        _build_session_record,
                        f,
                        prev_map.get(f.name.split("_")[1], 0.0),
                        sma_map.get(f.name.split("_")[1], (0.0, True))[0],
                        sma_map.get(f.name.split("_")[1], (0.0, True))[1],
                    )
                    for f in missing
                ]
                for fut in futs:
                    rec = fut.result()
                    if rec:
                        idx_data[rec["date"]] = rec
            try:
                fast_pickle_dump_atomic(idx_data, p)
            except Exception:
                pass
        _INDEX_MEM_CACHE[t_up] = idx_data
        return idx_data


def _compute_stats(pnls: list[float], risks: list[float]) -> tuple[float, float, float, float, int]:
    if not pnls:
        return 0.0, 0.0, 0.0, 0.0, 0
    arr = np.array(pnls, dtype=float)
    wins = arr[arr > 0]
    losses = arr[arr <= 0]
    gw = float(wins.sum())
    gl = float(-losses.sum())
    pf = (gw / gl) if gl > 0.0 else (99.9 if gw > 0.0 else 0.0)
    sd = float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0
    t_stat = (float(arr.mean()) / (sd / math.sqrt(len(arr)))) if sd > 0.0 else 0.0
    eq = np.cumsum(arr)
    peak = np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:]
    dd = float(np.min(eq - peak))
    tot_r = sum(risks)
    roi = (float(arr.sum()) / tot_r * 100.0) if tot_r > 0.0 else 0.0
    ls = cur = 0
    for v in pnls:
        if v <= 0.0:
            cur += 1
            ls = max(ls, cur)
        else:
            cur = 0
    return round(pf, 2), round(t_stat, 2), round(dd, 2), round(roi, 2), ls


def run_vertical_desk_backtest(
    req: VerticalDeskBacktestRequest,
    cache_dir: Path,
) -> VerticalDeskBacktestResponse:
    t_up = req.ticker.strip().upper() or "SPX"
    idx_data = _load_or_build_index(cache_dir, t_up)
    all_dates = sorted(idx_data.keys())
    avail_start = all_dates[0] if all_dates else None
    avail_end = all_dates[-1] if all_dates else None

    s_date = req.start_date or avail_start or "2024-01-01"
    e_date = req.end_date or avail_end or "2026-12-31"
    scan_dates = [d for d in all_dates if s_date <= d <= e_date]

    trades: list[VerticalDeskTradeRecord] = []
    fee_delta_ent = 2.0 * (req.fee_per_leg - DEFAULT_FEE_PER_LEG)
    fee_delta_rt = 4.0 * (req.fee_per_leg - DEFAULT_FEE_PER_LEG)

    wanted: list[VerticalDeskTrancheId] = (
        ["V1_0930_CALL_DEBIT", "V3_1330_PUT_DEBIT", "V4_1330_PUT_CREDIT"]
        if req.tranche_mode == "ALL"
        else [req.tranche_mode]
    )

    for ds in scan_dates:
        srec = idx_data[ds]
        tmap = srec.get("tranches", {})
        for t_id in wanted:
            tr = tmap.get(t_id)
            if not tr:
                continue
            if t_id == "V1_0930_CALL_DEBIT":
                if req.v1_require_above_sma200 and not tr.get("above_sma200", True):
                    continue
                if not (tr["prev_day_ret"] > req.v1_min_prev_ret and tr["is_up_vol_crush"]):
                    continue
            elif t_id == "V2_1200_CALL_CREDIT":
                continue  # Retired: failed 2022-2023 blind OOS (-$4,136)
            elif t_id == "V3_1330_PUT_DEBIT":
                if not (tr["is_up_vol_crush"] and tr["pc_oi"] > req.v3_min_pc_oi):
                    continue
            elif t_id == "V4_1330_PUT_CREDIT":
                if not (tr["above_cw"] and tr["pc_oi"] < req.v4_max_pc_oi):
                    continue

            cand = VerticalDeskCandidate(**tr["candidate"])
            f_adj = fee_delta_rt if tr["is_active_exit"] else fee_delta_ent
            cob_pnl = round(float(tr["cob_pnl_base"]) - f_adj, 2)
            nat_pnl = round(float(tr["nat_pnl_base"]) - f_adj, 2)
            roi_nat = round((nat_pnl / cand.max_risk_nat_usd * 100.0) if cand.max_risk_nat_usd > 0 else 0.0, 2)
            trades.append(
                VerticalDeskTradeRecord(
                    date=ds,
                    tranche=t_id,
                    tranche_label=cand.tranche_label,
                    family=cand.family,
                    option_type=cand.option_type,
                    order_side=cand.order_side,
                    long_strike=cand.long_strike,
                    short_strike=cand.short_strike,
                    entry_time_cst=tr["entry_time_cst"],
                    exit_time_cst=tr["exit_time_cst"],
                    exit_reason=tr["exit_reason"],
                    spot_entry=float(tr["spot_entry"]),
                    settle_spot=float(tr["settle_spot"]),
                    vix=float(tr["vix"]),
                    prev_day_ret_pct=float(tr["prev_day_ret"]),
                    pc_oi_ratio=float(tr["pc_oi"]),
                    put_skew_slope=float(tr["put_slope"]),
                    call_wall=float(tr["call_wall"]),
                    max_risk_nat_usd=cand.max_risk_nat_usd,
                    cob_pnl=cob_pnl,
                    nat_pnl=nat_pnl,
                    roi_nat_pct=roi_nat,
                    win=nat_pnl > 0.0,
                )
            )

    cob_pnls = [t.cob_pnl for t in trades]
    nat_pnls = [t.nat_pnl for t in trades]
    risks_nat = [t.max_risk_nat_usd for t in trades]
    pf_c, t_c, dd_c, roi_c, _ = _compute_stats(cob_pnls, risks_nat)
    pf_n, t_n, dd_n, roi_n, ls_n = _compute_stats(nat_pnls, risks_nat)

    wins = sum(1 for p in nat_pnls if p > 0.0)
    losses = len(trades) - wins
    wr = round(wins / len(trades) * 100.0, 1) if trades else 0.0

    def _sub(tid: str) -> tuple[int, float, float]:
        xs = [t.nat_pnl for t in trades if t.tranche == tid]
        if not xs:
            return 0, 0.0, 0.0
        return len(xs), round(sum(xs), 2), round(sum(1 for x in xs if x > 0.0) / len(xs) * 100.0, 1)

    v1_n, v1_p, v1_w = _sub("V1_0930_CALL_DEBIT")
    v2_n, v2_p, v2_w = _sub("V2_1200_CALL_CREDIT")
    v3_n, v3_p, v3_w = _sub("V3_1330_PUT_DEBIT")
    v4_n, v4_p, v4_w = _sub("V4_1330_PUT_CREDIT")

    by_yr: dict[str, list[VerticalDeskTradeRecord]] = defaultdict(list)
    by_mo: dict[str, list[VerticalDeskTradeRecord]] = defaultdict(list)
    for tr_item in trades:
        by_yr[tr_item.date[:4]].append(tr_item)
        by_mo[tr_item.date[:7]].append(tr_item)

    yearly_pnl = [
        Last30mPeriodPnl(
            period=yr,
            trades=len(xs),
            wins=sum(1 for x in xs if x.nat_pnl > 0.0),
            win_rate_pct=round(sum(1 for x in xs if x.nat_pnl > 0.0) / len(xs) * 100.0, 1),
            limit_pnl=round(sum(x.cob_pnl for x in xs), 2),
            natural_pnl=round(sum(x.nat_pnl for x in xs), 2),
        )
        for yr, xs in sorted(by_yr.items())
    ]
    monthly_pnl = [
        Last30mPeriodPnl(
            period=mo,
            trades=len(xs),
            wins=sum(1 for x in xs if x.nat_pnl > 0.0),
            win_rate_pct=round(sum(1 for x in xs if x.nat_pnl > 0.0) / len(xs) * 100.0, 1),
            limit_pnl=round(sum(x.cob_pnl for x in xs), 2),
            natural_pnl=round(sum(x.nat_pnl for x in xs), 2),
        )
        for mo, xs in sorted(by_mo.items())
    ]

    eq_curve: list[Last30mEquityPoint] = []
    cum_c = 0.0
    cum_n = 0.0
    for tr_item in trades:
        cum_c += tr_item.cob_pnl
        cum_n += tr_item.nat_pnl
        eq_curve.append(
            Last30mEquityPoint(
                date=tr_item.date,
                daily_limit_pnl=round(tr_item.cob_pnl, 2),
                cumulative_limit_pnl=round(cum_c, 2),
                cumulative_natural_pnl=round(cum_n, 2),
            )
        )

    green_mo = sum(1 for m in monthly_pnl if m.natural_pnl > 0.0)
    summary = VerticalDeskBacktestSummary(
        total_sessions_scanned=len(scan_dates),
        total_trades=len(trades),
        v1_trades=v1_n,
        v2_trades=v2_n,
        v3_trades=v3_n,
        v4_trades=v4_n,
        wins=wins,
        losses=losses,
        win_rate_pct=wr,
        total_cob_pnl=round(sum(cob_pnls), 2),
        total_nat_pnl=round(sum(nat_pnls), 2),
        avg_cob_pnl=round(sum(cob_pnls) / len(trades), 2) if trades else 0.0,
        avg_nat_pnl=round(sum(nat_pnls) / len(trades), 2) if trades else 0.0,
        avg_risk_nat_usd=round(sum(risks_nat) / len(trades), 2) if trades else 0.0,
        roi_cob_pct=roi_c,
        roi_nat_pct=roi_n,
        profit_factor_cob=pf_c,
        profit_factor_nat=pf_n,
        t_stat_cob=t_c,
        t_stat_nat=t_n,
        max_drawdown_cob=dd_c,
        max_drawdown_nat=dd_n,
        max_losing_streak=ls_n,
        green_months=green_mo,
        total_months=len(monthly_pnl),
        v1_nat_pnl=v1_p,
        v1_win_rate_pct=v1_w,
        v2_nat_pnl=v2_p,
        v2_win_rate_pct=v2_w,
        v3_nat_pnl=v3_p,
        v3_win_rate_pct=v3_w,
        v4_nat_pnl=v4_p,
        v4_win_rate_pct=v4_w,
    )
    return VerticalDeskBacktestResponse(
        ticker=t_up,
        start_date=s_date,
        end_date=e_date,
        tranche_mode=req.tranche_mode,
        available_start_date=avail_start,
        available_end_date=avail_end,
        summary=summary,
        yearly_pnl=yearly_pnl,
        monthly_pnl=monthly_pnl,
        equity_curve=eq_curve,
        trades=trades,
    )


def evaluate_vertical_desk_live(
    snapshot: Optional[RawMarketSnapshot],
    now_utc: Optional[datetime] = None,
    open_price: Optional[float] = None,
    open_vix: Optional[float] = None,
    prev_day_ret_pct: Optional[float] = None,
    sma200_override: Optional[float] = None,
    cache_dir: Optional[Path] = None,
    triggered_by_tranche: Optional[dict[str, VerticalDeskTriggeredAlert]] = None,
    kill_switch_status: Optional[VerticalDeskKillSwitchStatus] = None,
    webhooks_configured: bool = False,
) -> VerticalDeskLiveResponse:
    now = now_utc or (snapshot.timestamp if snapshot else datetime.now(timezone.utc))
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    dt_cst = now.astimezone(CENTRAL_TZ)
    ds = dt_cst.date().isoformat()
    sec = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second
    t_up = (snapshot.ticker.upper() if snapshot else "SPX")

    spot = float(snapshot.spot) if snapshot else 0.0
    vix = float(snapshot.vix or 0.0) if snapshot else 0.0
    has_open_ctx = bool(open_price and open_price > 0.0 and open_vix and open_vix > 0.0 and spot > 0.0 and vix > 0.0)
    op_px = float(open_price) if (open_price and open_price > 0.0) else 0.0
    op_vix = float(open_vix) if (open_vix and open_vix > 0.0) else 0.0
    ret_open = ((spot - op_px) / op_px * 100.0) if (has_open_ctx and op_px > 0.0) else 0.0
    dvix_am = (vix - op_vix) if (has_open_ctx and op_vix > 0.0) else 0.0
    if not has_open_ctx:
        quad = "MISSING_OPEN_CTX"
    else:
        quad = (
            "UP_VOL_BID"
            if (ret_open >= 0.0 and dvix_am > 0.0)
            else "UP_VOL_CRUSH"
            if (ret_open >= 0.0 and dvix_am <= 0.0)
            else "DN_VOL_EXP"
            if (ret_open < 0.0 and dvix_am > 0.0)
            else "DN_VOL_CRUSH"
        )
    is_up_vol_crush = has_open_ctx and (quad == "UP_VOL_CRUSH")

    if prev_day_ret_pct is not None:
        prev_ret = float(prev_day_ret_pct)
    elif cache_dir is not None:
        prev_ret = get_live_prev_day_return(t_up, ds, cache_dir)
    else:
        prev_ret = 0.0

    if sma200_override is not None and sma200_override > 0.0:
        sma200 = float(sma200_override)
        above_sma200 = bool(spot > sma200) if spot > 0.0 else False
    else:
        sma200, above_sma200 = get_live_sma200_regime(t_up, ds, cache_dir, spot=spot)
        if sma200 <= 0.0:
            above_sma200 = False

    half_day = is_us_half_day(dt_cst.date())
    close_mins = market_close_cst_minutes(dt_cst.date())

    c0 = _extract_0dte_chain_from_df(snapshot.chain if snapshot else None, ds)
    mv = _compute_vertical_micro(c0, spot) if (c0 and spot > 0.0) else {
        "pc_oi": 1.0,
        "call_wall": spot + 50.0,
        "iv_atm": 0.0,
        "put_slope": 0.0,
    }
    pc_oi = mv["pc_oi"]
    call_wall = mv["call_wall"]
    put_slope = mv["put_slope"]
    above_cw = spot > call_wall if spot > 0.0 else False
    trig_map = triggered_by_tranche or {}

    tranche_specs: list[tuple[VerticalDeskTrancheId, str, str, str, int, int]] = [
        ("V1_0930_CALL_DEBIT", "V1 · 09:30 Bull Call Debit (200-DMA Bull)", "CALL_DEBIT", "09:30 CST", V1_ENTRY_SECS, V1_END_SECS),
        ("V3_1330_PUT_DEBIT", "V3 · 13:30 Bear Put Debit", "PUT_DEBIT", "13:30 CST", V3_ENTRY_SECS, V3_END_SECS),
        ("V4_1330_PUT_CREDIT", "V4 · 13:30 Bull Put Credit", "PUT_CREDIT", "13:30 CST", V4_ENTRY_SECS, V4_END_SECS),
    ]

    tranches_res: list[VerticalDeskTrancheReadiness] = []
    any_actionable = False
    any_standby = False

    for t_id, t_lbl, fam, ent_lbl, s_start, s_end in tranche_specs:
        gates: list[Last30mGateItem] = []
        if t_id == "V1_0930_CALL_DEBIT":
            g0 = above_sma200
            g1 = prev_ret > V1_MIN_PREV_RET
            g2 = is_up_vol_crush
            gates = [
                Last30mGateItem(
                    key="bull_sma200",
                    label="Bull Regime (SPX > 200-DMA)",
                    status="PASS" if g0 else "FAIL",
                    value=f"{spot:.1f} vs 200-DMA {sma200:.0f}" if sma200 > 0 else "Missing 200-DMA (Fail-Closed)",
                    detail="Auto-enables V1 in bull markets (SPX > 200-DMA); disables in bear regimes (2022 guard)",
                ),
                Last30mGateItem(
                    key="prev_day_ret",
                    label="Prior Day Return > +0.50%",
                    status="PASS" if g1 else "FAIL",
                    value=f"{prev_ret:+.2f}%",
                    detail="Strong prior-session institutional accumulation (>+0.50%)",
                ),
                Last30mGateItem(
                    key="quad",
                    label="Regime = UP_VOL_CRUSH",
                    status="PASS" if g2 else "FAIL",
                    value=f"{quad} (ΔVIX {dvix_am:+.2f})",
                    detail="Spot >= Open and VIX <= Open VIX (dealer vanna/charm tailwind)",
                ),
            ]
        elif t_id == "V2_1200_CALL_CREDIT":
            g1 = pc_oi < V2_MAX_PC_OI
            g2 = put_slope < V2_MAX_PUT_SLOPE
            gates = [
                Last30mGateItem(
                    key="pc_oi",
                    label="0DTE P/C OI Ratio < 0.85",
                    status="PASS" if g1 else "FAIL",
                    value=f"{pc_oi:.2f}",
                    detail="Call-heavy near-spot OI builds overhead dealer Call Gamma ceiling",
                ),
                Last30mGateItem(
                    key="put_slope",
                    label="25Δ Put Skew Slope < +1.0v",
                    status="PASS" if g2 else "FAIL",
                    value=f"{put_slope:+.2f}v",
                    detail="Flat put wing = zero panic / zero short-squeeze fuel",
                ),
            ]
        elif t_id == "V3_1330_PUT_DEBIT":
            g1 = is_up_vol_crush
            g2 = pc_oi > V3_MIN_PC_OI
            gates = [
                Last30mGateItem(
                    key="quad",
                    label="Regime = UP_VOL_CRUSH",
                    status="PASS" if g1 else "FAIL",
                    value=f"{quad} (ΔVIX {dvix_am:+.2f})",
                    detail="Vol-crush cheapens 0DTE ATM Bear Put Debit to ~$400 risk",
                ),
                Last30mGateItem(
                    key="pc_oi",
                    label="0DTE P/C OI Ratio > 1.20",
                    status="PASS" if g2 else "FAIL",
                    value=f"{pc_oi:.2f}",
                    detail="Put-heavy OI drives late-day dealer charm/unpin pull downward",
                ),
            ]
        else:  # V4_1330_PUT_CREDIT
            g1 = above_cw
            g2 = pc_oi < V4_MAX_PC_OI
            gates = [
                Last30mGateItem(
                    key="above_cw",
                    label="Spot > 0DTE Call Wall",
                    status="PASS" if g1 else "FAIL",
                    value=f"{spot:.1f} vs CW {call_wall:.0f}",
                    detail="Conquered Call Wall flips into a positive-gamma floor beneath spot",
                ),
                Last30mGateItem(
                    key="pc_oi",
                    label="0DTE P/C OI Ratio < 0.95",
                    status="PASS" if g2 else "FAIL",
                    value=f"{pc_oi:.2f}",
                    detail="Call-dominant chain confirms structural support for 15Δ Bull Put",
                ),
            ]

        ks_tr = (
            next((x for x in kill_switch_status.tranches if x.tranche == t_id), None)
            if kill_switch_status is not None
            else None
        )
        ks_blocked = bool(
            kill_switch_status is not None
            and (kill_switch_status.desk_tripped or (ks_tr is not None and ks_tr.tripped))
        )
        if kill_switch_status is not None:
            ks_val = (
                kill_switch_status.desk_reason
                if kill_switch_status.desk_tripped
                else (ks_tr.reason if ks_tr is not None else "HEALTHY")
            )
            gates.append(
                Last30mGateItem(
                    key="kill_switch",
                    label="Edge-Decay Kill Switch",
                    status="FAIL" if ks_blocked else "PASS",
                    value="TRIPPED" if ks_blocked else "ARMED",
                    detail=ks_val,
                )
            )

        half_day_blocked = half_day and (s_start >= close_mins * 60)
        all_pass = (not half_day_blocked) and all(g.status == "PASS" for g in gates)
        in_win = (not half_day_blocked) and (s_start <= sec <= s_end)
        mins_to = max(0, int((s_start - sec + 59) // 60)) if sec < s_start else 0

        cand = _build_vertical_candidate(c0, spot, t_id, ds) if (c0 and spot > 0.0 and all_pass) else None
        trig = trig_map.get(t_id)

        if trig is not None:
            r_state: Last30mReadinessState = "ACTIONABLE"
            hl = f"FIRED @ {trig.triggered_time_cst} — {trig.candidate.order_ticket_text}"
            any_actionable = True
        elif ks_blocked:
            r_state = "STAND_DOWN"
            hl = f"KILL SWITCH TRIPPED — {kill_switch_status.desk_reason if (kill_switch_status and kill_switch_status.desk_tripped) else (ks_tr.reason if ks_tr else 'Edge decay')}"
        elif in_win and all_pass and cand is not None:
            r_state = "ACTIONABLE"
            hl = f"ACTIONABLE — {cand.order_ticket_text}"
            any_actionable = True
        elif sec < s_start:
            r_state = "READY_BEFORE_WINDOW"
            hl = f"Armed in {mins_to}m ({ent_lbl}) — {'Gates PASS' if all_pass else 'Waiting on gates'}"
            any_standby = True
        elif in_win:
            r_state = "STAND_DOWN"
            hl = "Entry window open — gates blocked or quotes unavailable"
        else:
            r_state = "POST_WINDOW"
            hl = f"Window closed ({ent_lbl})"

        tranches_res.append(
            VerticalDeskTrancheReadiness(
                tranche=t_id,
                tranche_label=t_lbl,
                family=fam,  # type: ignore[arg-type]
                entry_time_cst=ent_lbl,
                readiness=r_state,
                headline=hl,
                minutes_to_entry=mins_to if sec < s_start else None,
                gates=gates,
                recommendation=cand,
                triggered_alert=trig,
            )
        )

    overall: Last30mReadinessState = (
        "ACTIONABLE"
        if any_actionable
        else "READY_BEFORE_WINDOW"
        if any_standby
        else ("POST_WINDOW" if sec > V4_END_SECS else "STAND_DOWN")
    )
    hl_top = (
        "Vertical Spread Desk ACTIONABLE — Clean All-4 signal live"
        if overall == "ACTIONABLE"
        else f"Vertical Spread Desk READY — {quad} · P/C OI {pc_oi:.2f} · PutSlope {put_slope:+.2f}v"
        if overall == "READY_BEFORE_WINDOW"
        else "Vertical Spread Desk — All entry windows closed for today"
    )
    return VerticalDeskLiveResponse(
        ticker=t_up,
        timestamp=now.isoformat(),
        time_cst=dt_cst.strftime("%H:%M:%S CST"),
        session_date=ds,
        source="LIVE_FEED" if snapshot else "EMPTY",
        overall_readiness=overall,
        headline=hl_top,
        spot=round(spot, 2),
        open_price=round(op_px, 2),
        vix=round(vix, 2),
        dvix_am=round(dvix_am, 2),
        prev_day_ret_pct=round(prev_ret, 3),
        sma200=round(sma200, 2),
        above_sma200=above_sma200,
        pc_oi_ratio=pc_oi,
        put_skew_slope=put_slope,
        call_wall=call_wall,
        above_call_wall=above_cw,
        quad=quad,
        tranches=tranches_res,
        triggered_alerts=list(trig_map.values()),
        kill_switch=kill_switch_status,
        webhooks_configured=webhooks_configured,
    )


def build_vertical_desk_alert_event(
    trig: VerticalDeskTriggeredAlert,
    live: VerticalDeskLiveResponse,
) -> AlertEvent:
    c = trig.candidate
    r_ch = c.option_type[0]
    leg_desc = (
        f"Sell {_fk(c.short_strike)}{r_ch} / Buy {_fk(c.long_strike)}{r_ch}"
        if c.order_side == "CREDIT"
        else f"Buy {_fk(c.long_strike)}{r_ch} / Sell {_fk(c.short_strike)}{r_ch}"
    )
    strat_map = {
        "CALL_DEBIT": "BULL_CALL_DEBIT",
        "CALL_CREDIT": "BEAR_CALL_SPREAD",
        "PUT_DEBIT": "BEAR_PUT_DEBIT",
        "PUT_CREDIT": "BULL_PUT_SPREAD",
    }
    return AlertEvent(
        timestamp=trig.triggered_at,
        ticker=trig.ticker,
        event_type="NEW_TICKET",
        strategy=strat_map[c.family],  # type: ignore[arg-type]
        title=f"VERTICAL DESK · {c.tranche_label} ({leg_desc})",
        message=c.order_ticket_text,
        details={
            "source_tag": "VERTICAL_DESK",
            "session_date": trig.session_date,
            "tranche": trig.tranche,
            "family": c.family,
            "option_type": c.option_type,
            "order_side": c.order_side,
            "long_strike": c.long_strike,
            "short_strike": c.short_strike,
            "max_risk_nat_usd": c.max_risk_nat_usd,
            "prev_day_ret_pct": trig.prev_day_ret_pct,
            "pc_oi_ratio": trig.pc_oi_ratio,
            "put_skew_slope": trig.put_skew_slope,
            "call_wall": trig.call_wall,
            "spot": live.spot,
            "vix": live.vix,
        },
    )


class VerticalDeskLiveAlertTracker:
    """Stateful live monitor for Vertical Spread Desk (V1 / V2 / V3 / V4) with restart hardening & Kill Switch."""

    def __init__(
        self,
        cache_dir: Optional[Path] = None,
        kill_switch: Optional[VerticalDeskKillSwitchManager] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._cache_dir = cache_dir
        self._kill_switch = kill_switch
        self._session_date: str = ""
        self._open_price: float = 0.0
        self._open_vix: float = 0.0
        self._triggered: dict[VerticalDeskTrancheId, VerticalDeskTriggeredAlert] = {}
        self._fired_keys_from_db: set[tuple[str, str]] = set()

    def _reset_if_new_day(self, session_date: str) -> None:
        if self._session_date != session_date:
            self._session_date = session_date
            self._open_price = 0.0
            self._open_vix = 0.0
            self._triggered = {}

    def seed_intraday_context(
        self,
        session_date: str,
        open_price: float = 0.0,
        open_vix: float = 0.0,
    ) -> None:
        with self._lock:
            self._reset_if_new_day(session_date)
            if open_price > 0.0 and self._open_price <= 0.0:
                self._open_price = open_price
            if open_vix > 0.0 and self._open_vix <= 0.0:
                self._open_vix = open_vix

    def mark_fired_from_db(self, session_date: str, tranche: str) -> None:
        with self._lock:
            if session_date and tranche:
                self._fired_keys_from_db.add((session_date, tranche))

    def get_context(self) -> tuple[float, float]:
        with self._lock:
            return self._open_price, self._open_vix

    def get_triggered_map(self, session_date: str) -> dict[VerticalDeskTrancheId, VerticalDeskTriggeredAlert]:
        with self._lock:
            if self._session_date != session_date:
                return {}
            return {k: v.model_copy(deep=True) for k, v in self._triggered.items()}

    def mark_dispatched(self, tranche: VerticalDeskTrancheId, alert_id: int, ok: bool) -> None:
        with self._lock:
            t = self._triggered.get(tranche)
            if t is not None:
                t.alert_id = alert_id
                t.webhook_dispatched = ok

    def restore_triggered(self, alerts: list[VerticalDeskTriggeredAlert]) -> None:
        with self._lock:
            for al in alerts:
                if not al.session_date:
                    continue
                if self._session_date != al.session_date:
                    self._session_date = al.session_date
                    self._triggered = {}
                self._triggered[al.tranche] = al.model_copy(deep=True)
                self._fired_keys_from_db.add((al.session_date, al.tranche))

    def process_snapshot(
        self,
        snapshot: RawMarketSnapshot,
        prev_day_ret_override: Optional[float] = None,
        webhooks_configured: bool = False,
        sma200_override: Optional[float] = None,
    ) -> tuple[VerticalDeskLiveResponse, list[tuple[VerticalDeskTrancheId, AlertEvent]]]:
        now = snapshot.timestamp
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        dt_cst = now.astimezone(CENTRAL_TZ)
        ds = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute

        with self._lock:
            self._reset_if_new_day(ds)
            # Only capture live 08:30-08:35 CST open; mid-day restarts must rely on seed_intraday_context (fail-closed!)
            if 8 * 60 + 30 <= cur_mins <= 8 * 60 + 35:
                if self._open_price <= 0.0 and snapshot.spot > 0.0:
                    self._open_price = float(snapshot.spot)
                if self._open_vix <= 0.0 and (snapshot.vix or 0.0) > 0.0:
                    self._open_vix = float(snapshot.vix or 0.0)
            op_px = self._open_price
            op_vix = self._open_vix
            fired_copy = {k: v.model_copy(deep=True) for k, v in self._triggered.items()}

        ks_status = self._kill_switch.evaluate() if self._kill_switch is not None else None
        live_res = evaluate_vertical_desk_live(
            snapshot=snapshot,
            now_utc=now,
            open_price=op_px if op_px > 0.0 else None,
            open_vix=op_vix if op_vix > 0.0 else None,
            prev_day_ret_pct=prev_day_ret_override,
            sma200_override=sma200_override,
            cache_dir=self._cache_dir,
            triggered_by_tranche=fired_copy,
            kill_switch_status=ks_status,
            webhooks_configured=webhooks_configured,
        )

        newly_fired: list[tuple[VerticalDeskTrancheId, AlertEvent]] = []
        with self._lock:
            for tr in live_res.tranches:
                if (
                    tr.readiness == "ACTIONABLE"
                    and tr.recommendation is not None
                    and tr.tranche not in self._triggered
                    and (ds, tr.tranche) not in self._fired_keys_from_db
                ):
                    cand = tr.recommendation
                    trig = VerticalDeskTriggeredAlert(
                        session_date=ds,
                        tranche=tr.tranche,
                        triggered_at=now.isoformat(),
                        triggered_time_cst=dt_cst.strftime("%H:%M:%S CST"),
                        ticker=live_res.ticker,
                        spot_at_trigger=live_res.spot,
                        vix=live_res.vix,
                        dvix_am=live_res.dvix_am,
                        prev_day_ret_pct=live_res.prev_day_ret_pct,
                        pc_oi_ratio=live_res.pc_oi_ratio,
                        put_skew_slope=live_res.put_skew_slope,
                        call_wall=live_res.call_wall,
                        candidate=cand,
                        webhook_dispatched=False,
                    )
                    self._triggered[tr.tranche] = trig
                    tr.triggered_alert = trig.model_copy(deep=True)
                    newly_fired.append((tr.tranche, build_vertical_desk_alert_event(trig, live_res)))

            # Live intraday exit monitoring for V1_0930_CALL_DEBIT (TP +100% / SL -50%)
            v1_trig = self._triggered.get("V1_0930_CALL_DEBIT")
            if v1_trig is not None and v1_trig.exit_reason is None and snapshot.chain is not None:
                c0_live = _extract_0dte_chain_from_df(snapshot.chain, ds)
                c = v1_trig.candidate
                qln = c0_live.get((c.long_strike, "C"))
                qsn = c0_live.get((c.short_strike, "C"))
                if qln and qsn and qln[1] >= qln[0] and qsn[1] >= qsn[0] and qln[1] > 0.0 and qsn[1] > 0.0:
                    val_mid = qln[2] - qsn[2]
                    mid_deb = c.entry_mid_usd / 100.0
                    pnl_mid = (val_mid - mid_deb) * 100.0
                    if abs(pnl_mid) <= c.width * 100.0 + 50.0 and c.entry_mid_usd > 0.0:
                        pct = pnl_mid / c.entry_mid_usd
                        if pct >= 1.00 or pct <= -0.50:
                            sp_n = (qln[1] - qln[0]) + (qsn[1] - qsn[0])
                            val_cob = val_mid - min(0.10 * sp_n, 0.15)
                            val_nat = qln[0] - qsn[1]
                            rt_fee = 4.0 * DEFAULT_FEE_PER_LEG
                            pnl_cob = round((val_cob - c.entry_cob_usd / 100.0) * 100.0 - rt_fee, 2)
                            pnl_nat = round((val_nat - c.entry_nat_usd / 100.0) * 100.0 - rt_fee, 2)
                            ex_rsn = "TP_100" if pct >= 1.00 else "SL_50"
                            ex_t_cst = dt_cst.strftime("%H:%M:%S CST")
                            v1_trig.exit_reason = ex_rsn
                            v1_trig.exit_time_cst = ex_t_cst
                            v1_trig.settled_cob_pnl = pnl_cob
                            v1_trig.settled_nat_pnl = pnl_nat
                            if self._kill_switch is not None:
                                self._kill_switch.record_live_trade(ds, "V1_0930_CALL_DEBIT", pnl_nat)
                            for tr in live_res.tranches:
                                if tr.tranche == "V1_0930_CALL_DEBIT":
                                    tr.triggered_alert = v1_trig.model_copy(deep=True)
                            ev_type = "EXIT_TAKE_PROFIT" if ex_rsn == "TP_100" else "EXIT_STOP_LOSS"
                            ex_lbl = "TAKE PROFIT (+100%)" if ex_rsn == "TP_100" else "STOP LOSS (-50%)"
                            newly_fired.append(
                                (
                                    "V1_0930_CALL_DEBIT",
                                    AlertEvent(
                                        timestamp=now.isoformat(),
                                        ticker=v1_trig.ticker,
                                        event_type=ev_type,
                                        strategy="BULL_CALL_DEBIT",
                                        title=f"VERTICAL DESK V1 EXIT · {ex_lbl} ({_fk(c.long_strike)}/{_fk(c.short_strike)}C)",
                                        message=(
                                            f"Close Buy {_fk(c.long_strike)}C / Sell {_fk(c.short_strike)}C @ ${val_cob:.2f} COB "
                                            f"| Realized COB P&L ${pnl_cob:+,.0f} (Nat ${pnl_nat:+,.0f}) @ {ex_t_cst}"
                                        ),
                                        details={
                                            "source_tag": "VERTICAL_DESK",
                                            "session_date": ds,
                                            "tranche": "V1_0930_CALL_DEBIT",
                                            "exit_reason": ex_rsn,
                                            "exit_time_cst": ex_t_cst,
                                            "settled_cob_pnl": pnl_cob,
                                            "settled_nat_pnl": pnl_nat,
                                            "spot": live_res.spot,
                                        },
                                    ),
                                )
                            )

            # Auto-settle any still-open V1-V4 triggered trades at/after session close (12:00 CST half-days, 15:00 CST normal)
            close_m = market_close_cst_minutes(dt_cst.date())
            close_lbl = "12:00 CST" if close_m == 12 * 60 else "15:00 CST"
            if cur_mins >= close_m and live_res.spot > 0.0:
                for tid_open, tr_open in self._triggered.items():
                    if tr_open.exit_reason is not None:
                        continue
                    c_o = tr_open.candidate
                    r_ch = "C" if c_o.option_type == "CALL" else "P"
                    is_crd = c_o.order_side == "CREDIT"
                    cob_deb = (-c_o.entry_cob_usd if is_crd else c_o.entry_cob_usd) / 100.0
                    nat_deb = (-c_o.entry_nat_usd if is_crd else c_o.entry_nat_usd) / 100.0
                    intr_l = max(0.0, live_res.spot - c_o.long_strike) if r_ch == "C" else max(0.0, c_o.long_strike - live_res.spot)
                    intr_s = max(0.0, live_res.spot - c_o.short_strike) if r_ch == "C" else max(0.0, c_o.short_strike - live_res.spot)
                    exp_v = intr_l - intr_s
                    s_cob = round((exp_v - cob_deb) * 100.0 - 2.0 * DEFAULT_FEE_PER_LEG, 2)
                    s_nat = round((exp_v - nat_deb) * 100.0 - 2.0 * DEFAULT_FEE_PER_LEG, 2)
                    tr_open.exit_reason = "EXPIRY_SETTLE"
                    tr_open.exit_time_cst = close_lbl
                    tr_open.settled_cob_pnl = s_cob
                    tr_open.settled_nat_pnl = s_nat
                    if self._kill_switch is not None:
                        self._kill_switch.record_live_trade(ds, tid_open, s_nat)

            live_res.triggered_alerts = [v.model_copy(deep=True) for v in self._triggered.values()]
            if self._kill_switch is not None:
                live_res.kill_switch = self._kill_switch.evaluate()

        return live_res, newly_fired


def list_vertical_desk_dates(ticker: str, cache_dir: Path) -> list[str]:
    t_up = ticker.strip().upper() or "SPX"
    idx_data = _load_or_build_index(cache_dir, t_up)
    return sorted(idx_data.keys(), reverse=True)


def run_vertical_desk_simulation(
    req: VerticalDeskSimRequest,
    cache_dir: Path,
) -> VerticalDeskSimResponse:
    t_up = req.ticker.strip().upper() or "SPX"
    ds = req.date.strip()
    avail = list_vertical_desk_dates(t_up, cache_dir)
    folder = cache_dir / f"{t_up}_{ds}_1m"
    bp = folder / "bars.parquet"
    cp = folder / "chains.parquet"
    if not bp.exists() or not cp.exists():
        return VerticalDeskSimResponse(
            ticker=t_up,
            date=ds,
            source="EMPTY",
            available_dates=avail,
            tranche_mode=req.tranche_mode,
            total_bars=0,
            total_settled_cob_pnl=0.0,
            total_settled_nat_pnl=0.0,
            final_positions=[],
            frames=[],
        )

    b_df = pl.read_parquet(bp).sort("bar_epoch")
    c_df = pl.read_parquet(cp)
    exps = sorted(str(e) for e in c_df["expiration"].unique().to_list() if e is not None)
    if not exps or exps[0] != ds:
        return VerticalDeskSimResponse(
            ticker=t_up,
            date=ds,
            source="EMPTY",
            available_dates=avail,
            tranche_mode=req.tranche_mode,
            total_bars=0,
            total_settled_cob_pnl=0.0,
            total_settled_nat_pnl=0.0,
            final_positions=[],
            frames=[],
        )
    exp0 = exps[0]
    prev_ret = get_live_prev_day_return(t_up, ds, cache_dir)
    sma200_sim, above_sma200_sim = get_live_sma200_regime(t_up, ds, cache_dir)

    cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv", "open_interest"]
    chain_0: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]] = {}
    for ep, k, r, b, a, m, dl, gm, iv, oi in c_df.filter(pl.col("expiration") == exp0).select(cols).iter_rows():
        dl_f = float(dl) if (dl is not None and math.isfinite(float(dl))) else 0.0
        chain_0.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
            float(b or 0.0),
            float(a or 0.0),
            float(m or 0.0),
            dl_f,
            float(gm or 0.0),
            float(iv or 0.0),
            float(oi or 0.0),
        )

    open_px = float(b_df["open"][0])
    open_vix = float(b_df["vix"][0] or 0.0)
    rows = list(b_df.iter_rows(named=True))
    settle_spot = float(rows[-1]["close"])
    last_bar_i = len(rows) - 1

    wanted = (
        {"V1_0930_CALL_DEBIT", "V3_1330_PUT_DEBIT", "V4_1330_PUT_CREDIT"}
        if req.tranche_mode == "ALL"
        else {req.tranche_mode}
    )

    active: dict[str, dict[str, Any]] = {}
    frames: list[VerticalDeskSimFrame] = []

    for i_b, row in enumerate(rows):
        ep = int(row["bar_epoch"])
        spot = float(row["close"])
        vix = float(row.get("vix") or 0.0)
        dt_u = datetime.fromtimestamp(ep, tz=timezone.utc)
        dt_c = dt_u.astimezone(CENTRAL_TZ)
        hh, mm = dt_c.hour, dt_c.minute
        t_str = dt_c.strftime("%H:%M CST")
        dvix_am = vix - open_vix if open_vix > 0.0 else 0.0
        ret_open = (spot - open_px) / open_px * 100.0 if open_px > 0.0 else 0.0
        is_up_vol_crush = (ret_open >= 0.0) and (dvix_am <= 0.0)
        c0_e = chain_0.get(ep, {})
        mv = _compute_vertical_micro(c0_e, spot) if c0_e else {"pc_oi": 1.0, "call_wall": spot + 50.0, "iv_atm": 0.0, "put_slope": 0.0}
        note_parts: list[str] = []

        # Entry checks at exact 09:30 (V1 Bull 200-DMA) and 13:30 CST (V3 & V4) bars (V2 retired)
        entry_triggers: list[tuple[VerticalDeskTrancheId, bool]] = []
        if (hh, mm) == (9, 30) and "V1_0930_CALL_DEBIT" in wanted and "V1_0930_CALL_DEBIT" not in active:
            bull_ok = (spot > sma200_sim) if sma200_sim > 0.0 else above_sma200_sim
            entry_triggers.append(("V1_0930_CALL_DEBIT", bull_ok and prev_ret > V1_MIN_PREV_RET and is_up_vol_crush))
        if (hh, mm) == (13, 30):
            if "V3_1330_PUT_DEBIT" in wanted and "V3_1330_PUT_DEBIT" not in active:
                entry_triggers.append(("V3_1330_PUT_DEBIT", is_up_vol_crush and mv["pc_oi"] > V3_MIN_PC_OI))
            if "V4_1330_PUT_CREDIT" in wanted and "V4_1330_PUT_CREDIT" not in active:
                entry_triggers.append(("V4_1330_PUT_CREDIT", spot > mv["call_wall"] and mv["pc_oi"] < V4_MAX_PC_OI))

        for t_id, cond_ok in entry_triggers:
            if not cond_ok or not c0_e:
                continue
            cand = _build_vertical_candidate(c0_e, spot, t_id, ds)
            if cand is None:
                continue
            active[t_id] = {
                "cand": cand,
                "status": "OPEN",
                "entry_time_cst": t_str,
                "exit_time_cst": None,
                "exit_reason": None,
                "current_val_usd": cand.entry_mid_usd,
                "unrealized_cob": 0.0,
                "settled_cob": None,
                "settled_nat": None,
            }
            note_parts.append(f"OPEN {cand.tranche_label}: {cand.order_ticket_text}")

        # Mark-to-market & exit checks
        for t_id, pos in active.items():
            if pos["status"] != "OPEN":
                continue
            cand: VerticalDeskCandidate = pos["cand"]
            right = "C" if cand.option_type == "CALL" else "P"
            is_credit = cand.order_side == "CREDIT"
            mid_deb = (-cand.entry_mid_usd if is_credit else cand.entry_mid_usd) / 100.0
            cob_deb = (-cand.entry_cob_usd if is_credit else cand.entry_cob_usd) / 100.0
            nat_deb = (-cand.entry_nat_usd if is_credit else cand.entry_nat_usd) / 100.0

            if i_b == last_bar_i:
                intr_l = max(0.0, settle_spot - cand.long_strike) if right == "C" else max(0.0, cand.long_strike - settle_spot)
                intr_s = max(0.0, settle_spot - cand.short_strike) if right == "C" else max(0.0, cand.short_strike - settle_spot)
                exp_val = intr_l - intr_s
                s_cob = round((exp_val - cob_deb) * 100.0 - 2.0 * DEFAULT_FEE_PER_LEG, 2)
                s_nat = round((exp_val - nat_deb) * 100.0 - 2.0 * DEFAULT_FEE_PER_LEG, 2)
                pos["status"] = "CLOSED"
                pos["exit_time_cst"] = "15:00 CST"
                pos["exit_reason"] = "EXPIRY_SETTLE"
                pos["current_val_usd"] = round(abs(exp_val) * 100.0, 2)
                pos["unrealized_cob"] = s_cob
                pos["settled_cob"] = s_cob
                pos["settled_nat"] = s_nat
                note_parts.append(f"SETTLE {cand.tranche_label}: COB ${s_cob:+.0f} / Nat ${s_nat:+.0f}")
                continue

            qln = c0_e.get((cand.long_strike, right))
            qsn = c0_e.get((cand.short_strike, right))
            if qln and qsn and qln[1] >= qln[0] and qsn[1] >= qsn[0] and qln[1] > 0.0 and qsn[1] > 0.0:
                val_mid = qln[2] - qsn[2]
                pnl_mid = (val_mid - mid_deb) * 100.0
                if abs(pnl_mid) <= cand.width * 100.0 + 50.0:
                    sp_n = (qln[1] - qln[0]) + (qsn[1] - qsn[0])
                    val_cob = val_mid - min(0.10 * sp_n, 0.15)
                    pos["current_val_usd"] = round(abs(val_mid) * 100.0, 2)
                    pos["unrealized_cob"] = round((val_cob - cob_deb) * 100.0 - 2.0 * DEFAULT_FEE_PER_LEG, 2)

                    # V1 active TP100 / SL50 check (until 5 mins before close)
                    if t_id == "V1_0930_CALL_DEBIT" and i_b <= last_bar_i - 5 and i_b % 2 == 0:
                        pct = pnl_mid / cand.entry_mid_usd
                        if pct >= 1.00 or pct <= -0.50:
                            val_nat = qln[0] - qsn[1]
                            s_cob = round((val_cob - cob_deb) * 100.0 - 4.0 * DEFAULT_FEE_PER_LEG, 2)
                            s_nat = round((val_nat - nat_deb) * 100.0 - 4.0 * DEFAULT_FEE_PER_LEG, 2)
                            rsn = "TP_100" if pct >= 1.00 else "SL_50"
                            pos["status"] = "CLOSED"
                            pos["exit_time_cst"] = t_str
                            pos["exit_reason"] = rsn
                            pos["unrealized_cob"] = s_cob
                            pos["settled_cob"] = s_cob
                            pos["settled_nat"] = s_nat
                            note_parts.append(f"EXIT {cand.tranche_label} ({rsn}): COB ${s_cob:+.0f} / Nat ${s_nat:+.0f}")

        # Emit frame every 2 minutes or whenever an event happened or final bar
        if i_b % 2 == 0 or note_parts or i_b == last_bar_i:
            snap_pos = [
                VerticalDeskSimPosition(
                    tranche=p["cand"].tranche,
                    tranche_label=p["cand"].tranche_label,
                    family=p["cand"].family,
                    option_type=p["cand"].option_type,
                    order_side=p["cand"].order_side,
                    status=p["status"],
                    entry_time_cst=p["entry_time_cst"],
                    exit_time_cst=p["exit_time_cst"],
                    exit_reason=p["exit_reason"],
                    long_strike=p["cand"].long_strike,
                    short_strike=p["cand"].short_strike,
                    max_risk_nat_usd=p["cand"].max_risk_nat_usd,
                    entry_cob_usd=p["cand"].entry_cob_usd,
                    current_value_usd=p["current_val_usd"],
                    unrealized_cob_pnl=p["unrealized_cob"],
                    settled_cob_pnl=p["settled_cob"],
                    settled_nat_pnl=p["settled_nat"],
                )
                for p in active.values()
            ]
            frames.append(
                VerticalDeskSimFrame(
                    bar_index=i_b,
                    timestamp=dt_u.isoformat(),
                    time_cst=t_str,
                    spot=round(spot, 2),
                    vix=round(vix, 2),
                    dvix_am=round(dvix_am, 2),
                    prev_day_ret_pct=round(prev_ret, 3),
                    pc_oi_ratio=mv["pc_oi"],
                    put_skew_slope=mv["put_slope"],
                    call_wall=mv["call_wall"],
                    positions=snap_pos,
                    event_note=" | ".join(note_parts) if note_parts else None,
                )
            )

    final_pos = frames[-1].positions if frames else []
    tot_cob = round(sum(float(p.settled_cob_pnl or 0.0) for p in final_pos), 2)
    tot_nat = round(sum(float(p.settled_nat_pnl or 0.0) for p in final_pos), 2)
    return VerticalDeskSimResponse(
        ticker=t_up,
        date=ds,
        source="THETADATA_CACHE",
        available_dates=avail,
        tranche_mode=req.tranche_mode,
        total_bars=len(rows),
        total_settled_cob_pnl=tot_cob,
        total_settled_nat_pnl=tot_nat,
        final_positions=final_pos,
        frames=frames,
    )
