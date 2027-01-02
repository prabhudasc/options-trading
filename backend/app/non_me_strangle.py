"""Non-Month-End Long Strangles (Sniper Retail-Cap & Sniper Apex) — Dedicated 0DTE Engine.

Two uncorrelated, 100% Options Level 3 defined-risk tranches strictly on Non-Month-End days
(zero overlap with Month-End Long Strangles):

  1. E1_0900_PW_BREAK (09:00–09:10 CST): Dealer Short-Gamma Breakdown Strangle
     - Gates: Non-Month-End, HV5/HV20 > 1.25 (prior-day causal), Spot < Put Wall
     - Strikes: Delta-Step 20Δ → 15Δ → 10Δ when Natural Debit > $1,200
       * RETAIL_CAP: Hard Cap <= $1,200 (skip if even 10Δ > $1,200)
       * APEX: Uncapped after stepping to 10Δ
     - Exit: TP100 + BE50 (+100% resting TP limit; +50% MFE arms +10% floor; else 15:00 CST cash settle)

  2. E2_1430_TERM_DISC (14:30–14:35 CST): Active-Tape 0DTE Term-Discount Closing-Bell Strangle/Straddle
     - Gates: Non-Month-End, Skip FOMC, Term_Slope (IV_0DTE - IV_1DTE) < -2.0v,
       Spot < Open, Pre-30m Range (14:00–14:30) >= 8.0 pts, IV_ATM >= 13.0%
     - Strikes:
       * RETAIL_CAP: 30Δ Long Strangle (optional 35Δ override)
       * APEX: ATM Straddle
     - Exit: Hold 30m to 15:00 CST European Cash Settlement ($0 exit slippage / $0 exit fee)

1:1 parity across Live, Simulated, Historical, and Consolidated Alerts.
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
from app.long_strangle import _FOMC_DATES_5Y
from app.models import (
    AlertEvent,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    NonMeStrangleBacktestRequest,
    NonMeStrangleBacktestResponse,
    NonMeStrangleBacktestSummary,
    NonMeStrangleCandidate,
    NonMeStrangleE2Structure,
    NonMeStrangleKillSwitchState,
    NonMeStrangleKillSwitchTrancheStatus,
    NonMeStrangleLiveResponse,
    NonMeStranglePreset,
    NonMeStrangleSimFrame,
    NonMeStrangleSimPosition,
    NonMeStrangleSimRequest,
    NonMeStrangleSimResponse,
    NonMeStrangleTradeRecord,
    NonMeStrangleTrancheId,
    NonMeStrangleTrancheMode,
    NonMeStrangleTrancheReadiness,
    NonMeStrangleTriggeredAlert,
    RawMarketSnapshot,
)
from app.strategy import is_fomc_decision_date, is_month_end_trading_date

CENTRAL_TZ = ZoneInfo("America/Chicago")

INDEX_VERSION = 2
NON_ME_SHADOW_TRANCHES: frozenset[str] = frozenset(
    {"E1_0900_PW_BREAK", "E2_1430_TERM_DISC"}
)
E1_ENTRY_SECS = 9 * 3600
E1_WINDOW_END_SECS = 9 * 3600 + 10 * 60
E2_ENTRY_SECS = 14 * 3600 + 30 * 60
E2_WINDOW_END_SECS = 14 * 3600 + 35 * 60
SETTLE_SECS = 15 * 3600

E1_DEFAULT_HV_RATIO = 1.25
E1_DEFAULT_STEP_CAP = 1200.0
E1_TP_MULT = 2.00
E1_BE_ARM_MULT = 1.50
E1_BE_FLOOR_MULT = 1.10

E2_DEFAULT_MAX_TERM_SLOPE = -2.0
E2_DEFAULT_MIN_PRE30M_RANGE = 8.0
E2_DEFAULT_MIN_IV_ATM = 13.0

# Exact Calibrated Rolling 10-Trade Edge-Decay Kill Switch
KS_WINDOW_SIZE = 10
KS_MIN_TRADES = 4
KS_E1_MIN_PNL = -1000.0
KS_E1_MIN_WR = 40.0
KS_E2_MIN_PNL = 0.0
KS_E2_MIN_WR = 40.0

_TRANCHE_META: dict[NonMeStrangleTrancheId, tuple[str, float, float]] = {
    "E1_0900_PW_BREAK": ("E1 · 09:00 Put-Wall Breakdown", KS_E1_MIN_PNL, KS_E1_MIN_WR),
    "E2_1430_TERM_DISC": ("E2 · 14:30 Term-Discount Close", KS_E2_MIN_PNL, KS_E2_MIN_WR),
}


def _evaluate_ks_tranche(
    tranche: NonMeStrangleTrancheId,
    records: list[dict[str, Any]],
    latched_tripped: bool = False,
    latched_reason: Optional[str] = None,
    latched_at: Optional[str] = None,
) -> NonMeStrangleKillSwitchTrancheStatus:
    label, min_pnl, min_wr = _TRANCHE_META[tranche]
    win_recs = records[-KS_WINDOW_SIZE:]
    n = len(win_recs)
    roll_pnl = round(sum(float(r.get("nat_pnl", 0.0)) for r in win_recs), 2)
    wins = sum(1 for r in win_recs if bool(r.get("win", False)))
    roll_wr = round((wins / n) * 100.0, 1) if n > 0 else 0.0
    last_d = str(win_recs[-1].get("date")) if n > 0 and win_recs[-1].get("date") else None

    breaches: list[str] = []
    if n >= KS_MIN_TRADES:
        if roll_pnl < min_pnl:
            breaches.append(f"Rolling {n}t PnL ${roll_pnl:+,.0f} < ${min_pnl:+,.0f}")
        if roll_wr < min_wr:
            breaches.append(f"Rolling {n}t WR {roll_wr:.1f}% < {min_wr:.0f}%")

    tripped = bool(breaches) or latched_tripped
    reason = " · ".join(breaches) if breaches else latched_reason
    return NonMeStrangleKillSwitchTrancheStatus(
        tranche=tranche,
        tranche_label=label,
        status="STAND_DOWN" if tripped else "ARMED",
        window_size=KS_WINDOW_SIZE,
        min_trades_to_trip=KS_MIN_TRADES,
        trades_in_window=n,
        rolling_nat_pnl=roll_pnl,
        rolling_win_rate_pct=roll_wr,
        min_pnl_threshold_usd=min_pnl,
        min_wr_threshold_pct=min_wr,
        tripped_reason=reason if tripped else None,
        tripped_at=latched_at if tripped else None,
        last_trade_date=last_d,
    )


def _build_ks_state(
    preset: NonMeStranglePreset,
    tranche_statuses: list[NonMeStrangleKillSwitchTrancheStatus],
    updated_at: Optional[str] = None,
) -> NonMeStrangleKillSwitchState:
    tripped_cnt = sum(1 for t in tranche_statuses if t.status == "STAND_DOWN")
    if tripped_cnt == 0:
        overall: Any = "ARMED"
    elif tripped_cnt == len(tranche_statuses):
        overall = "STAND_DOWN"
    else:
        overall = "PARTIAL_STAND_DOWN"
    return NonMeStrangleKillSwitchState(
        preset=preset,
        overall_status=overall,
        window_size=KS_WINDOW_SIZE,
        min_trades_to_trip=KS_MIN_TRADES,
        tranches=tranche_statuses,
        updated_at=updated_at,
    )


class NonMeStrangleKillSwitchManager:
    """Thread-safe persisted Rolling 10-Trade Edge-Decay Kill Switch (independent per preset)."""

    def __init__(self, state_path: Path) -> None:
        self._path = state_path
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, Any]] = {}
        self._load()

    def _default_preset_bucket(self) -> dict[str, Any]:
        return {
            "E1_0900_PW_BREAK": {"records": [], "latched": False, "reason": None, "tripped_at": None},
            "E2_1430_TERM_DISC": {"records": [], "latched": False, "reason": None, "tripped_at": None},
            "updated_at": None,
        }

    def _load(self) -> None:
        from app.safety_utils import safe_read_json

        raw = safe_read_json(self._path, context="NonMeStrangleKillSwitchManager")
        if isinstance(raw, dict):
            self._data = raw
        else:
            self._data = {}
        for p in ("RETAIL_CAP", "APEX"):
            if p not in self._data or not isinstance(self._data[p], dict):
                self._data[p] = self._default_preset_bucket()
            for tid in ("E1_0900_PW_BREAK", "E2_1430_TERM_DISC"):
                if tid not in self._data[p] or not isinstance(self._data[p][tid], dict):
                    self._data[p][tid] = {"records": [], "latched": False, "reason": None, "tripped_at": None, "rearm_watermark_date": None}

    def _save(self) -> None:
        from app.safety_utils import atomic_write_json

        try:
            atomic_write_json(self._path, self._data)
        except Exception:
            pass

    def seed_from_backtest(self, cache_dir: Path, ticker: str = "SPX") -> None:
        """Seed rolling 10-trade history per preset from historical trades if empty or behind."""
        for preset in ("RETAIL_CAP", "APEX"):
            try:
                res = run_non_me_strangle_backtest(
                    NonMeStrangleBacktestRequest(
                        ticker=ticker,
                        preset=preset,
                        tranche_mode="ALL",
                        enforce_kill_switch=False,
                    ),
                    cache_dir,
                )
            except Exception:
                continue
            now_iso = datetime.now(timezone.utc).isoformat()
            with self._lock:
                bucket = self._data.setdefault(preset, self._default_preset_bucket())
                changed = False
                for tid in ("E1_0900_PW_BREAK", "E2_1430_TERM_DISC"):
                    tb = bucket.setdefault(tid, {"records": [], "latched": False, "reason": None, "tripped_at": None})
                    existing_dates = {str(r.get("date")) for r in tb["records"]}
                    wm = str(tb.get("rearm_watermark_date") or "")
                    hist_t = [t for t in res.trades if t.tranche == tid]
                    added = False
                    for t in hist_t:
                        if wm and t.date <= wm:
                            continue
                        if t.date not in existing_dates:
                            tb["records"].append({"date": t.date, "nat_pnl": round(t.nat_pnl, 2), "win": bool(t.win)})
                            existing_dates.add(t.date)
                            added = True
                    if added:
                        tb["records"].sort(key=lambda r: str(r.get("date", "")))
                        tb["records"] = tb["records"][-25:]
                        st = _evaluate_ks_tranche(tid, tb["records"])
                        if st.status == "STAND_DOWN" and not tb["latched"]:
                            tb["latched"] = True
                            tb["reason"] = st.tripped_reason
                            tb["tripped_at"] = now_iso
                        changed = True
                if changed:
                    bucket["updated_at"] = now_iso
                    self._save()

    def get_state(self, preset: NonMeStranglePreset = "RETAIL_CAP") -> NonMeStrangleKillSwitchState:
        with self._lock:
            bucket = self._data.get(preset) or self._default_preset_bucket()
            statuses = [
                _evaluate_ks_tranche(
                    tid,
                    bucket[tid]["records"],
                    latched_tripped=bool(bucket[tid].get("latched", False)),
                    latched_reason=bucket[tid].get("reason"),
                    latched_at=bucket[tid].get("tripped_at"),
                )
                for tid in ("E1_0900_PW_BREAK", "E2_1430_TERM_DISC")
            ]
            return _build_ks_state(preset, statuses, updated_at=bucket.get("updated_at"))

    def is_tranche_blocked(self, preset: NonMeStranglePreset, tranche: NonMeStrangleTrancheId) -> tuple[bool, Optional[str]]:
        st = self.get_state(preset)
        for tr in st.tranches:
            if tr.tranche == tranche:
                return (tr.status == "STAND_DOWN", tr.tripped_reason)
        return (False, None)

    def record_settled_trade(
        self,
        preset: NonMeStranglePreset,
        tranche: NonMeStrangleTrancheId,
        session_date: str,
        nat_pnl: float,
        win: Optional[bool] = None,
    ) -> NonMeStrangleKillSwitchState:
        is_w = (nat_pnl > 0.0) if win is None else bool(win)
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            bucket = self._data.setdefault(preset, self._default_preset_bucket())
            tb = bucket.setdefault(tranche, {"records": [], "latched": False, "reason": None, "tripped_at": None})
            # Replace same-date entry if already recorded, else append
            recs = [r for r in tb["records"] if str(r.get("date")) != session_date]
            recs.append({"date": session_date, "nat_pnl": round(float(nat_pnl), 2), "win": is_w})
            recs.sort(key=lambda r: str(r.get("date", "")))
            tb["records"] = recs[-25:]
            st = _evaluate_ks_tranche(tranche, tb["records"])
            if st.status == "STAND_DOWN":
                tb["latched"] = True
                tb["reason"] = st.tripped_reason
                tb["tripped_at"] = tb.get("tripped_at") or now_iso
            bucket["updated_at"] = now_iso
            self._save()
        return self.get_state(preset)

    def rearm(
        self,
        preset: NonMeStranglePreset = "RETAIL_CAP",
        tranche: str = "ALL",
    ) -> NonMeStrangleKillSwitchState:
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()
        today_cst = now_utc.astimezone(CENTRAL_TZ).date().isoformat()
        targets = ("E1_0900_PW_BREAK", "E2_1430_TERM_DISC") if tranche == "ALL" else (tranche,)
        with self._lock:
            bucket = self._data.setdefault(preset, self._default_preset_bucket())
            for tid in targets:
                if tid in bucket and isinstance(bucket[tid], dict):
                    max_rec = max((str(r.get("date") or "")[:10] for r in bucket[tid].get("records", [])), default="")
                    bucket[tid]["rearm_watermark_date"] = max(str(bucket[tid].get("rearm_watermark_date") or ""), max_rec, today_cst)
                    bucket[tid]["latched"] = False
                    bucket[tid]["reason"] = None
                    bucket[tid]["tripped_at"] = None
                    # Clear rolling breach window on manual rearm so it starts fresh instead of re-tripping immediately
                    st = _evaluate_ks_tranche(tid, bucket[tid]["records"])
                    if st.status == "STAND_DOWN":
                        bucket[tid]["records"] = []
            bucket["updated_at"] = now_iso
            self._save()
        return self.get_state(preset)

_INDEX_LOCK = threading.Lock()
_INDEX_MEM_CACHE: dict[str, dict[str, dict[str, Any]]] = {}
_HV_CACHE_LOCK = threading.Lock()
_HV_CACHE: dict[str, tuple[float, dict[str, tuple[float, float]]]] = {}


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _norm_iv_pct(v: float) -> float:
    if not math.isfinite(v) or v <= 0.0:
        return 0.0
    return v if v > 3.0 else v * 100.0


def _is_fomc_date(date_str: str) -> bool:
    if date_str in _FOMC_DATES_5Y:
        return True
    try:
        return bool(is_fomc_decision_date(date.fromisoformat(date_str)))
    except Exception:
        return False


def _is_month_end_date(date_str: str, known_month_ends: Optional[set[str]] = None) -> bool:
    if known_month_ends is not None and date_str in known_month_ends:
        return True
    try:
        return bool(is_month_end_trading_date(date.fromisoformat(date_str)))
    except Exception:
        return False


def _compute_prior_hv_map(cache_dir: Path, ticker: str = "SPX") -> tuple[dict[str, tuple[float, float]], set[str]]:
    """Compute strictly causal prior-day (HV5, HV20) and exact calendar month-end dates from cached bars."""
    prefix = f"{ticker.upper()}_"
    folders = sorted(cache_dir.glob(f"{prefix}*_1m"))
    daily_close: dict[str, float] = {}
    for folder in folders:
        parts = folder.name.split("_")
        if len(parts) < 3:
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

    sorted_dates = sorted(daily_close.keys())
    by_ym: dict[str, list[str]] = defaultdict(list)
    for ds in sorted_dates:
        by_ym[ds[:7]].append(ds)
    month_ends = {ds_list[-1] for ds_list in by_ym.values() if ds_list}

    hv_map: dict[str, tuple[float, float]] = {}
    for i, ds in enumerate(sorted_dates):
        def _hv(win: int) -> float:
            if i < win:
                return 15.0
            pxs = [daily_close[sorted_dates[j]] for j in range(i - win, i)]
            rets = [math.log(pxs[k] / pxs[k - 1]) for k in range(1, len(pxs)) if pxs[k - 1] > 0.0]
            if len(rets) < 2:
                return 15.0
            return float(np.std(rets, ddof=1) * math.sqrt(252.0) * 100.0)
        hv_map[ds] = (round(_hv(5), 2), round(_hv(20), 2))
    return hv_map, month_ends


def get_live_prior_hv(cache_dir: Path, session_date: str, ticker: str = "SPX") -> tuple[float, float, float]:
    """Return strictly causal (hv5, hv20, hv5_hv20_ratio) for session_date using cached prior-day closes."""
    key = f"{cache_dir.resolve()}:{ticker.upper()}"
    now_ts = datetime.now(timezone.utc).timestamp()
    with _HV_CACHE_LOCK:
        cached = _HV_CACHE.get(key)
        if cached and (now_ts - cached[0]) < 1800.0:
            hv_map = cached[1]
        else:
            hv_map, _ = _compute_prior_hv_map(cache_dir, ticker)
            _HV_CACHE[key] = (now_ts, hv_map)

    if session_date in hv_map:
        hv5, hv20 = hv_map[session_date]
    else:
        # Compute from the most recent prior closes strictly < session_date
        prior_dates = sorted(d for d in hv_map.keys() if d < session_date)
        if prior_dates:
            # Re-read last 21 closes directly for live session
            prefix = f"{ticker.upper()}_"
            closes: list[float] = []
            for d in prior_dates[-21:]:
                bp = cache_dir / f"{prefix}{d}_1m" / "bars.parquet"
                if bp.exists():
                    try:
                        bdf = pl.read_parquet(bp, columns=["bar_epoch", "close"]).sort("bar_epoch")
                        if len(bdf) > 0:
                            closes.append(float(bdf["close"][-1]))
                    except Exception:
                        pass
            def _calc(win: int) -> float:
                if len(closes) < win:
                    return 15.0
                pxs = closes[-win:]
                rets = [math.log(pxs[k] / pxs[k - 1]) for k in range(1, len(pxs)) if pxs[k - 1] > 0.0]
                if len(rets) < 2:
                    return 15.0
                return float(np.std(rets, ddof=1) * math.sqrt(252.0) * 100.0)
            hv5, hv20 = round(_calc(5), 2), round(_calc(20), 2)
        else:
            hv5, hv20 = 15.0, 15.0

    ratio = round(hv5 / hv20, 3) if hv20 > 0.0 else 1.0
    return hv5, hv20, ratio


def _extract_0dte_and_1dte_iv(
    chain_df: pl.DataFrame,
    spot: float,
) -> tuple[
    Optional[str],
    dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    float,
]:
    """Return (exp0, c0_map, iv_1dte_atm_pct)."""
    if chain_df.is_empty() or "expiration" not in chain_df.columns:
        return None, {}, 0.0
    exps = sorted(str(e) for e in chain_df["expiration"].unique().to_list() if e is not None)
    if not exps:
        return None, {}, 0.0
    exp0 = exps[0]
    exp1 = exps[1] if len(exps) >= 2 else None

    sub0 = chain_df.filter(pl.col("expiration") == exp0)
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]] = {}
    cols = ["strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv", "open_interest"]
    for k, r_raw, b, a, m, dl, gm, iv, oi in sub0.select(cols).iter_rows():
        r = str(r_raw).upper()[:1]
        if r not in ("C", "P"):
            continue
        c0[(float(k), r)] = (
            float(b or 0.0), float(a or 0.0), float(m or 0.0),
            float(dl or 0.0), float(gm or 0.0), float(iv or 0.0), float(oi or 0.0),
        )

    iv_1dte = 0.0
    if exp1 and spot > 0.0:
        atm = round(spot / 5.0) * 5.0
        sub1 = chain_df.filter((pl.col("expiration") == exp1) & (pl.col("strike").is_between(atm - 5.0, atm + 5.0)))
        vals = [_norm_iv_pct(float(iv or 0.0)) for (iv,) in sub1.select(["iv"]).iter_rows()]
        vals = [v for v in vals if v > 0.0]
        if vals:
            iv_1dte = float(np.mean(vals))

    return exp0, c0, round(iv_1dte, 2)


def _compute_walls_and_iv(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    spot: float,
) -> dict[str, float]:
    atm = round(spot / 5.0) * 5.0 if spot > 0.0 else 0.0
    net_gex = 0.0
    call_gex: dict[float, float] = {}
    put_gex: dict[float, float] = {}
    for (k, r), (_b, _a, _m, _d, gm, _iv, oi) in c0.items():
        if oi > 0.0 and gm > 0.0:
            g = gm * oi * 100.0 * spot * spot * 0.01
            if r == "C":
                net_gex += g
                call_gex[k] = call_gex.get(k, 0.0) + g
            else:
                net_gex -= g
                put_gex[k] = put_gex.get(k, 0.0) + g

    call_wall = max(call_gex.items(), key=lambda x: x[1])[0] if call_gex else (atm + 50.0)
    put_wall = max(put_gex.items(), key=lambda x: x[1])[0] if put_gex else (atm - 50.0)

    qc = c0.get((atm, "C"))
    qp = c0.get((atm, "P"))
    iv_c = _norm_iv_pct(qc[5]) if qc else 0.0
    iv_p = _norm_iv_pct(qp[5]) if qp else 0.0
    iv_atm = 0.5 * (iv_c + iv_p) if (iv_c > 0.0 and iv_p > 0.0) else max(iv_c, iv_p)

    return {
        "net_gex": net_gex,
        "call_wall": call_wall,
        "put_wall": put_wall,
        "iv_atm": round(iv_atm, 2),
    }


def _select_delta_pair(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    spot: float,
    target_delta: Optional[float],
) -> Optional[tuple[float, float]]:
    """Select (put_strike, call_strike) for given delta or ATM straddle (target_delta=None)."""
    atm = round(spot / 5.0) * 5.0
    if target_delta is None:
        qp = c0.get((atm, "P"))
        qc = c0.get((atm, "C"))
        if qp and qc and qp[1] > 0.05 and qc[1] > 0.05:
            return (atm, atm)
        return None

    bp = min(
        [
            (abs(abs(v[3]) - target_delta), k[0])
            for k, v in c0.items()
            if k[1] == "P" and k[0] <= spot and v[1] > 0.05 and v[0] >= 0.0 and v[3] < 0.0
        ],
        key=lambda x: x[0],
        default=None,
    )
    bc = min(
        [
            (abs(abs(v[3]) - target_delta), k[0])
            for k, v in c0.items()
            if k[1] == "C" and k[0] >= spot and v[1] > 0.05 and v[0] >= 0.0 and v[3] > 0.0
        ],
        key=lambda x: x[0],
        default=None,
    )
    if not bp or not bc or bp[0] > 0.12 or bc[0] > 0.12:
        return None
    return (bp[1], bc[1])


def _build_candidate(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    tranche: NonMeStrangleTrancheId,
    preset: NonMeStranglePreset,
    structure_label: str,
    put_k: float,
    call_k: float,
    exit_rule_label: str,
) -> Optional[NonMeStrangleCandidate]:
    qp = c0.get((put_k, "P"))
    qc = c0.get((call_k, "C"))
    if not qp or not qc or qp[1] <= 0.05 or qc[1] <= 0.05 or qp[1] < qp[0] or qc[1] < qc[0]:
        return None
    debit_nat = round((qp[1] + qc[1]) * 100.0, 2)
    debit_mid = (qp[2] + qc[2]) * 100.0
    comb_sp = (qp[1] - qp[0]) + (qc[1] - qc[0])
    debit_cob = round(debit_mid + min(0.10 * comb_sp, 0.15) * 100.0, 2)
    spread_pct = round((comb_sp / max(qp[2] + qc[2], 0.10)) * 100.0, 2)

    t_label = (
        "E1 · 09:00 Put-Wall Breakdown"
        if tranche == "E1_0900_PW_BREAK"
        else "E2 · 14:30 Term-Discount Close"
    )
    ticket = (
        f"Buy {_fk(put_k)}P / Buy {_fk(call_k)}C ({structure_label}) "
        f"@ ${debit_nat / 100.0:.2f} Nat (${debit_nat:,.0f}) · {exit_rule_label}"
    )
    return NonMeStrangleCandidate(
        tranche=tranche,
        tranche_label=t_label,
        preset=preset,
        structure_label=structure_label,
        put_strike=put_k,
        call_strike=call_k,
        put_ask=round(qp[1], 2),
        call_ask=round(qc[1], 2),
        put_mid=round(qp[2], 2),
        call_mid=round(qc[2], 2),
        debit_nat_usd=debit_nat,
        debit_cob_usd=debit_cob,
        spread_pct=spread_pct,
        exit_rule_label=exit_rule_label,
        order_ticket_text=ticket,
    )


def _select_e1_candidate(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    spot: float,
    preset: NonMeStranglePreset,
    step_cap_usd: float = E1_DEFAULT_STEP_CAP,
) -> tuple[Optional[NonMeStrangleCandidate], bool]:
    """Delta-step 20Δ → 15Δ → 10Δ when Natural Debit > step_cap_usd.

    Returns (candidate, exceeded_hard_cap).
    """
    chosen: Optional[NonMeStrangleCandidate] = None
    for idx, (lbl, dv) in enumerate([("20Δ Strangle", 0.20), ("15Δ Strangle (Stepped)", 0.15), ("10Δ Strangle (Stepped)", 0.10)]):
        legs = _select_delta_pair(c0, spot, dv)
        if not legs:
            continue
        cand = _build_candidate(
            c0,
            "E1_0900_PW_BREAK",
            preset,
            lbl if idx > 0 else "20Δ Strangle",
            legs[0],
            legs[1],
            "TP +100% · BE Ratchet (+50% → +10%)",
        )
        if cand is None:
            continue
        chosen = cand
        if cand.debit_nat_usd <= step_cap_usd:
            return chosen, False

    if chosen is None:
        return None, False
    exceeded = chosen.debit_nat_usd > step_cap_usd
    if preset == "RETAIL_CAP" and exceeded:
        return chosen, True
    return chosen, False


def _select_e2_candidate(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    spot: float,
    preset: NonMeStranglePreset,
    e2_override: Optional[NonMeStrangleE2Structure] = None,
) -> Optional[NonMeStrangleCandidate]:
    eff_struct: NonMeStrangleE2Structure = (
        e2_override
        if e2_override is not None
        else ("STRADDLE_ATM" if preset == "APEX" else "STRANGLE_30D")
    )
    mapping: dict[NonMeStrangleE2Structure, tuple[str, Optional[float]]] = {
        "STRANGLE_30D": ("30Δ Strangle", 0.30),
        "STRANGLE_35D": ("35Δ Strangle", 0.35),
        "STRADDLE_ATM": ("ATM Straddle", None),
    }
    lbl, dv = mapping[eff_struct]
    legs = _select_delta_pair(c0, spot, dv)
    if not legs:
        return None
    return _build_candidate(
        c0,
        "E2_1430_TERM_DISC",
        preset,
        lbl,
        legs[0],
        legs[1],
        "Hold 30m to 15:00 CST Cash Settle",
    )


def _sim_e1_tp100_be50(
    put_k: float,
    call_k: float,
    debit_nat: float,
    debit_cob: float,
    settle_spot: float,
    path_points: list[tuple[str, float, float]],
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> tuple[float, float, str, str, float]:
    """Simulate E1 TP100 + BE50 (+50% MFE arms +10% floor) from (time_cst, val_bid_usd, val_cob_usd) path."""
    ent_fee = 2.0 * fee_per_leg
    rt_fee = 4.0 * fee_per_leg
    exp_val = (max(0.0, put_k - settle_spot) + max(0.0, settle_spot - call_k)) * 100.0
    hold_nat = exp_val - debit_nat - ent_fee
    hold_cob = exp_val - debit_cob - ent_fee

    armed_nat = False
    armed_cob = False
    ex_nat: Optional[tuple[float, str, str]] = None
    ex_cob: Optional[float] = None
    max_mfe_nat = 0.0

    for t_cst, val_bid, val_cob in path_points:
        r_nat = val_bid / debit_nat if debit_nat > 0.0 else 0.0
        r_cob = val_cob / debit_cob if debit_cob > 0.0 else 0.0
        mfe_pct = (r_nat - 1.0) * 100.0
        if mfe_pct > max_mfe_nat:
            max_mfe_nat = mfe_pct

        if ex_nat is None:
            if r_nat >= E1_BE_ARM_MULT:
                armed_nat = True
            if r_nat >= E1_TP_MULT:
                ex_nat = (val_bid - debit_nat - rt_fee, "TAKE_PROFIT", t_cst)
            elif armed_nat and r_nat <= E1_BE_FLOOR_MULT:
                ex_nat = (val_bid - debit_nat - rt_fee, "BE_RATCHET", t_cst)

        if ex_cob is None:
            if r_cob >= E1_BE_ARM_MULT:
                armed_cob = True
            if r_cob >= E1_TP_MULT:
                ex_cob = val_cob - debit_cob - rt_fee
            elif armed_cob and r_cob <= E1_BE_FLOOR_MULT:
                ex_cob = val_cob - debit_cob - rt_fee

        if ex_nat is not None and ex_cob is not None:
            break

    final_nat, reason, ex_time = ex_nat if ex_nat is not None else (hold_nat, "CASH_SETTLED", "15:00 CST")
    final_cob = ex_cob if ex_cob is not None else hold_cob
    return round(final_nat, 2), round(final_cob, 2), reason, ex_time, round(max_mfe_nat, 1)


# ---------------------------------------------------------------------------
# Live Evaluation (1:1 parity with Backtest & Simulation)
# ---------------------------------------------------------------------------

def evaluate_non_me_strangle_live(
    snapshot: RawMarketSnapshot,
    cache_dir: Path,
    preset: NonMeStranglePreset = "RETAIL_CAP",
    open_price: Optional[float] = None,
    pre30m_range_pts: Optional[float] = None,
    triggered_by_tranche: Optional[dict[NonMeStrangleTrancheId, NonMeStrangleTriggeredAlert]] = None,
    webhooks_configured: bool = False,
    now_utc: Optional[datetime] = None,
    source: Last30mDataSource = "LIVE_FEED",
    kill_switch_state: Optional[NonMeStrangleKillSwitchState] = None,
) -> NonMeStrangleLiveResponse:
    now_dt = now_utc or datetime.now(timezone.utc)
    dt_cst = now_dt.astimezone(CENTRAL_TZ)
    session_date = dt_cst.strftime("%Y-%m-%d")
    time_cst = dt_cst.strftime("%H:%M:%S CST")
    cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

    spot = float(snapshot.spot or 0.0)
    vix = float(snapshot.vix or 0.0)
    eff_open = float(open_price if open_price and open_price > 0.0 else spot)
    eff_pre30 = float(pre30m_range_pts if pre30m_range_pts is not None else 0.0)
    is_me = _is_month_end_date(session_date)
    is_fomc = _is_fomc_date(session_date)

    hv5, hv20, hv_ratio = get_live_prior_hv(cache_dir, session_date, snapshot.ticker)
    _exp0, c0, iv_1dte = _extract_0dte_and_1dte_iv(snapshot.chain, spot)
    wm = _compute_walls_and_iv(c0, spot)
    put_wall = wm["put_wall"]
    call_wall = wm["call_wall"]
    net_gex = wm["net_gex"]
    iv_atm = wm["iv_atm"]
    term_slope = round(iv_atm - iv_1dte, 2) if (iv_atm > 0.0 and iv_1dte > 0.0) else 0.0

    trig_map = triggered_by_tranche or {}
    ks_by_tranche: dict[NonMeStrangleTrancheId, NonMeStrangleKillSwitchTrancheStatus] = {
        t.tranche: t for t in (kill_switch_state.tranches if kill_switch_state else [])
    }
    tranches: list[NonMeStrangleTrancheReadiness] = []

    # --- Tranche 1: E1_0900_PW_BREAK (09:00–09:10 CST) ---
    e1_ks = ks_by_tranche.get("E1_0900_PW_BREAK")
    e1_ks_tripped = bool(e1_ks and e1_ks.status == "STAND_DOWN")
    e1_cand, e1_exceeded_cap = _select_e1_candidate(c0, spot, preset, E1_DEFAULT_STEP_CAP)
    e1_gates: list[Last30mGateItem] = [
        Last30mGateItem(
            key="kill_switch",
            label="Rolling 10t Kill Switch",
            status="FAIL" if e1_ks_tripped else "PASS",
            value=(
                f"STAND-DOWN ({e1_ks.tripped_reason})"
                if (e1_ks_tripped and e1_ks)
                else (
                    f"ARMED ({e1_ks.trades_in_window}/10t · ${e1_ks.rolling_nat_pnl:+,.0f} · {e1_ks.rolling_win_rate_pct:.0f}% WR)"
                    if e1_ks
                    else "ARMED"
                )
            ),
            detail="Halts E1 if rolling 10t PnL < -$1,000 OR WR < 40% (min 4 trades)",
        ),
        Last30mGateItem(
            key="non_month_end",
            label="Non-Month-End",
            status="PASS" if not is_me else "FAIL",
            value="Non-ME" if not is_me else "MONTH-END (SKIP)",
            detail="Zero overlap with Month-End Long Strangle desk",
        ),
        Last30mGateItem(
            key="hv_ratio",
            label="HV5 / HV20 > 1.25",
            status="PASS" if hv_ratio > E1_DEFAULT_HV_RATIO else "FAIL",
            value=f"{hv_ratio:.2f}x (HV5 {hv5:.1f} / HV20 {hv20:.1f})",
            detail="Strictly causal prior-day realized vol acceleration",
        ),
        Last30mGateItem(
            key="below_put_wall",
            label="Spot < Put Wall",
            status="PASS" if (spot > 0.0 and spot < put_wall) else "FAIL",
            value=f"{spot:.1f} vs PW {_fk(put_wall)}",
            detail="Dealer short-gamma breakdown air pocket below Put Wall",
        ),
        Last30mGateItem(
            key="debit_cap_step",
            label="Debit Cap / Step",
            status=(
                "FAIL"
                if (e1_cand is None or (preset == "RETAIL_CAP" and e1_exceeded_cap))
                else "PASS"
            ),
            value=(
                f"${e1_cand.debit_nat_usd:,.0f} ({e1_cand.structure_label})"
                if e1_cand
                else "No quote"
            ),
            detail=(
                "Delta-step 20Δ→15Δ→10Δ · Hard Cap <= $1,200"
                if preset == "RETAIL_CAP"
                else "Delta-step 20Δ→15Δ→10Δ (Apex uncapped)"
            ),
        ),
    ]
    e1_shadow = "E1_0900_PW_BREAK" in NON_ME_SHADOW_TRANCHES
    if e1_shadow:
        e1_gates.insert(
            0,
            Last30mGateItem(
                key="shadow_only",
                label="Live Desk Status",
                status="FAIL",
                value="PAPER / SHADOW ONLY",
                detail="Demoted after failing 2022–2023 blind OOS (-$9,210 Natural on E1). Live alerts & webhooks disabled.",
            ),
        )
    e1_all_pass = all(g.status == "PASS" for g in e1_gates)
    e1_trig = trig_map.get("E1_0900_PW_BREAK")
    if e1_trig is not None:
        e1_state: Last30mReadinessState = "ACTIONABLE"
        e1_hl = f"FIRED · {e1_trig.candidate.order_ticket_text}"
        e1_mins = 0
    elif e1_ks_tripped:
        e1_state = "STAND_DOWN"
        e1_hl = f"KILL SWITCH STAND-DOWN: {e1_ks.tripped_reason if e1_ks else 'Rolling 10t breach'}"
        e1_mins = None
    elif e1_shadow:
        e1_state = "STAND_DOWN"
        e1_hl = "PAPER / SHADOW ONLY · Failed 2022–2023 OOS (live alerts disabled)"
        e1_mins = None
    elif is_me:
        e1_state = "STAND_DOWN"
        e1_hl = "Stand-down: Month-End session (use Month-End Long Strangles desk)"
        e1_mins = None
    elif cur_secs < E1_ENTRY_SECS:
        e1_state = "READY_BEFORE_WINDOW"
        e1_mins = max(1, int(math.ceil((E1_ENTRY_SECS - cur_secs) / 60.0)))
        e1_hl = f"Opens 09:00 CST (T-{e1_mins}m) · HV Ratio {hv_ratio:.2f}x"
    elif cur_secs <= E1_WINDOW_END_SECS:
        e1_mins = 0
        if e1_all_pass and e1_cand is not None:
            e1_state = "ACTIONABLE"
            e1_hl = f"ACTIONABLE · {e1_cand.order_ticket_text}"
        else:
            e1_state = "STAND_DOWN"
            failed = ", ".join(g.label for g in e1_gates if g.status == "FAIL")
            e1_hl = f"Blocked: {failed}"
    else:
        e1_state = "POST_WINDOW"
        e1_mins = None
        e1_hl = "09:00–09:10 CST window closed"

    tranches.append(
        NonMeStrangleTrancheReadiness(
            tranche="E1_0900_PW_BREAK",
            tranche_label="E1 · 09:00 Put-Wall Breakdown",
            entry_time_cst="09:00 CST",
            readiness=e1_state,
            headline=e1_hl,
            minutes_to_entry=e1_mins,
            gates=e1_gates,
            recommendation=e1_cand if e1_all_pass else None,
            triggered_alert=e1_trig,
        )
    )

    # --- Tranche 2: E2_1430_TERM_DISC (14:30–14:35 CST) ---
    e2_ks = ks_by_tranche.get("E2_1430_TERM_DISC")
    e2_ks_tripped = bool(e2_ks and e2_ks.status == "STAND_DOWN")
    e2_cand = _select_e2_candidate(c0, spot, preset)
    in_e2_eval = cur_secs >= 14 * 3600
    e2_gates: list[Last30mGateItem] = [
        Last30mGateItem(
            key="kill_switch",
            label="Rolling 10t Kill Switch",
            status="FAIL" if e2_ks_tripped else "PASS",
            value=(
                f"STAND-DOWN ({e2_ks.tripped_reason})"
                if (e2_ks_tripped and e2_ks)
                else (
                    f"ARMED ({e2_ks.trades_in_window}/10t · ${e2_ks.rolling_nat_pnl:+,.0f} · {e2_ks.rolling_win_rate_pct:.0f}% WR)"
                    if e2_ks
                    else "ARMED"
                )
            ),
            detail="Halts E2 if rolling 10t PnL < $0 OR WR < 40% (min 4 trades)",
        ),
        Last30mGateItem(
            key="non_me_non_fomc",
            label="Non-ME & Non-FOMC",
            status="PASS" if (not is_me and not is_fomc) else "FAIL",
            value="Clean Day" if (not is_me and not is_fomc) else ("MONTH-END" if is_me else "FOMC"),
            detail="Excludes Month-End and FOMC decision days",
        ),
        Last30mGateItem(
            key="term_slope",
            label="Term Slope < -2.0v",
            status="PASS" if (iv_1dte > 0.0 and term_slope < E2_DEFAULT_MAX_TERM_SLOPE) else "FAIL",
            value=f"{term_slope:+.2f}v (0D {iv_atm:.1f} vs 1D {iv_1dte:.1f})" if iv_1dte > 0.0 else "No 1DTE IV",
            detail="0DTE ATM IV steeply discounted below 1DTE ATM IV",
        ),
        Last30mGateItem(
            key="spot_below_open",
            label="Spot < Open",
            status="PASS" if (spot > 0.0 and eff_open > 0.0 and spot < eff_open) else "FAIL",
            value=f"{spot - eff_open:+.1f} pts vs Open {eff_open:.1f}",
            detail="Red session entering 14:30 CST MOC imbalance window",
        ),
        Last30mGateItem(
            key="pre30m_range",
            label="Pre-30m Range >= 8pt",
            status=(
                "WAIT"
                if not in_e2_eval
                else ("PASS" if eff_pre30 >= E2_DEFAULT_MIN_PRE30M_RANGE else "FAIL")
            ),
            value=f"{eff_pre30:.1f} pts (14:00–14:30)" if in_e2_eval else "Measured 14:00–14:30",
            detail="Active tape filter — eliminates dead/pinned afternoons",
        ),
        Last30mGateItem(
            key="iv_atm_floor",
            label="0DTE IV >= 13.0%",
            status="PASS" if iv_atm >= E2_DEFAULT_MIN_IV_ATM else "FAIL",
            value=f"{iv_atm:.1f}%",
            detail="Minimum volatility regime floor",
        ),
    ]
    e2_shadow = "E2_1430_TERM_DISC" in NON_ME_SHADOW_TRANCHES
    if e2_shadow:
        e2_gates.insert(
            0,
            Last30mGateItem(
                key="shadow_only",
                label="Live Desk Status",
                status="FAIL",
                value="PAPER / SHADOW ONLY",
                detail="Demoted after failing 2022–2023 blind OOS (-$5,400 Natural, 6.7% WR on E2). Live alerts & webhooks disabled.",
            ),
        )
    e2_all_pass = all(g.status == "PASS" for g in e2_gates)
    e2_trig = trig_map.get("E2_1430_TERM_DISC")
    if e2_trig is not None:
        e2_state: Last30mReadinessState = "ACTIONABLE"
        e2_hl = f"FIRED · {e2_trig.candidate.order_ticket_text}"
        e2_mins = 0
    elif e2_ks_tripped:
        e2_state = "STAND_DOWN"
        e2_hl = f"KILL SWITCH STAND-DOWN: {e2_ks.tripped_reason if e2_ks else 'Rolling 10t breach'}"
        e2_mins = None
    elif e2_shadow:
        e2_state = "STAND_DOWN"
        e2_hl = "PAPER / SHADOW ONLY · Failed 2022–2023 OOS (live alerts disabled)"
        e2_mins = None
    elif is_me or is_fomc:
        e2_state = "STAND_DOWN"
        e2_hl = "Stand-down: Month-End / FOMC session"
        e2_mins = None
    elif cur_secs < E2_ENTRY_SECS:
        e2_state = "READY_BEFORE_WINDOW"
        e2_mins = max(1, int(math.ceil((E2_ENTRY_SECS - cur_secs) / 60.0)))
        e2_hl = f"Opens 14:30 CST (T-{e2_mins}m) · Term {term_slope:+.1f}v"
    elif cur_secs <= E2_WINDOW_END_SECS:
        e2_mins = 0
        if e2_all_pass and e2_cand is not None:
            e2_state = "ACTIONABLE"
            e2_hl = f"ACTIONABLE · {e2_cand.order_ticket_text}"
        else:
            e2_state = "STAND_DOWN"
            failed = ", ".join(g.label for g in e2_gates if g.status == "FAIL")
            e2_hl = f"Blocked: {failed}"
    else:
        e2_state = "POST_WINDOW"
        e2_mins = None
        e2_hl = "14:30–14:35 CST window closed"

    tranches.append(
        NonMeStrangleTrancheReadiness(
            tranche="E2_1430_TERM_DISC",
            tranche_label="E2 · 14:30 Term-Discount Close",
            entry_time_cst="14:30 CST",
            readiness=e2_state,
            headline=e2_hl,
            minutes_to_entry=e2_mins,
            gates=e2_gates,
            recommendation=e2_cand if e2_all_pass else None,
            triggered_alert=e2_trig,
        )
    )

    states = [t.readiness for t in tranches]
    if "ACTIONABLE" in states:
        overall: Last30mReadinessState = "ACTIONABLE"
    elif "READY_BEFORE_WINDOW" in states:
        overall = "READY_BEFORE_WINDOW"
    elif all(s == "POST_WINDOW" for s in states):
        overall = "POST_WINDOW"
    else:
        overall = "STAND_DOWN"

    preset_lbl = "Sniper Retail-Cap (≤$1,200)" if preset == "RETAIL_CAP" else "Sniper Apex (75% WR)"
    if trig_map:
        overall_hl = f"{preset_lbl} · {len(trig_map)} tranche(s) fired today"
    elif overall == "ACTIONABLE":
        overall_hl = f"{preset_lbl} · Setup actionable in live window"
    elif overall == "READY_BEFORE_WINDOW":
        overall_hl = f"{preset_lbl} · Armed for 09:00 & 14:30 CST windows"
    elif overall == "POST_WINDOW":
        overall_hl = f"{preset_lbl} · All daily windows closed"
    else:
        overall_hl = f"{preset_lbl} · Stand-down (gates not met)"

    return NonMeStrangleLiveResponse(
        ticker=snapshot.ticker,
        preset=preset,
        timestamp=now_dt.isoformat(),
        time_cst=time_cst,
        session_date=session_date,
        source=source,
        overall_readiness=overall,
        headline=overall_hl,
        is_month_end=is_me,
        is_fomc=is_fomc,
        spot=round(spot, 2),
        open_price=round(eff_open, 2),
        vix=round(vix, 2),
        hv5=hv5,
        hv20=hv20,
        hv5_hv20_ratio=hv_ratio,
        put_wall=round(put_wall, 1),
        call_wall=round(call_wall, 1),
        net_gex=round(net_gex, 2),
        iv_atm=iv_atm,
        iv_1dte=iv_1dte,
        term_slope=term_slope,
        pre30m_range_pts=round(eff_pre30, 2),
        tranches=tranches,
        triggered_alerts=list(trig_map.values()),
        webhooks_configured=webhooks_configured,
        kill_switch=kill_switch_state,
    )


def build_non_me_strangle_alert_event(
    trig: NonMeStrangleTriggeredAlert,
    live: NonMeStrangleLiveResponse,
) -> AlertEvent:
    c = trig.candidate
    preset_tag = "Retail-Cap" if trig.preset == "RETAIL_CAP" else "Apex"
    return AlertEvent(
        timestamp=trig.triggered_at,
        ticker=trig.ticker,
        event_type="NEW_TICKET",
        strategy="LONG_STRANGLE",
        title=f"NON-ME STRANGLE ({preset_tag}) · {c.tranche_label} ({_fk(c.put_strike)}P / {_fk(c.call_strike)}C)",
        message=c.order_ticket_text,
        details={
            "source_tag": "NON_ME_STRANGLE",
            "session_date": trig.session_date,
            "tranche": trig.tranche,
            "preset": trig.preset,
            "structure": c.structure_label,
            "put_strike": c.put_strike,
            "call_strike": c.call_strike,
            "debit_nat_usd": c.debit_nat_usd,
            "debit_cob_usd": c.debit_cob_usd,
            "hv5_hv20_ratio": trig.hv5_hv20_ratio,
            "put_wall": trig.put_wall,
            "term_slope": trig.term_slope,
            "pre30m_range_pts": trig.pre30m_range_pts,
            "spot": live.spot,
            "vix": live.vix,
        },
    )


class NonMeStrangleLiveAlertTracker:
    """Tracks intraday open price, 14:00–14:30 CST range, and once-per-tranche live alerts."""

    def __init__(self, preset: NonMeStranglePreset = "RETAIL_CAP") -> None:
        self._lock = threading.Lock()
        self._preset: NonMeStranglePreset = preset
        self._session_date: str = ""
        self._open_price: float = 0.0
        self._high_1400: float = 0.0
        self._low_1400: float = 0.0
        self._triggered: dict[NonMeStrangleTrancheId, NonMeStrangleTriggeredAlert] = {}
        self._e1_be_armed: bool = False
        self._fired_keys_from_db: set[tuple[str, str]] = set()

    def mark_fired_from_db(self, session_date: str, tranche: str) -> None:
        with self._lock:
            if session_date and tranche:
                self._fired_keys_from_db.add((session_date, tranche))

    def seed_intraday_context(
        self,
        session_date: str,
        open_price: float = 0.0,
        high_1400: float = 0.0,
        low_1400: float = 0.0,
    ) -> None:
        with self._lock:
            if self._session_date != session_date:
                self._reset(session_date)
            if open_price > 0.0:
                self._open_price = open_price
            if high_1400 > 0.0 and (self._high_1400 <= 0.0 or high_1400 > self._high_1400):
                self._high_1400 = high_1400
            if low_1400 > 0.0 and (self._low_1400 <= 0.0 or low_1400 < self._low_1400):
                self._low_1400 = low_1400

    def _reset(self, session_date: str) -> None:
        self._session_date = session_date
        self._open_price = 0.0
        self._high_1400 = 0.0
        self._low_1400 = 0.0
        self._triggered = {}
        self._e1_be_armed = False

    def get_context(self) -> tuple[float, float]:
        with self._lock:
            pre30 = (
                round(self._high_1400 - self._low_1400, 2)
                if (self._high_1400 > 0.0 and self._low_1400 > 0.0)
                else 0.0
            )
            return self._open_price, pre30

    def get_triggered_map(self, session_date: str) -> dict[NonMeStrangleTrancheId, NonMeStrangleTriggeredAlert]:
        with self._lock:
            if self._session_date != session_date:
                return {}
            return {k: v.model_copy(deep=True) for k, v in self._triggered.items()}

    def mark_dispatched(self, tranche: NonMeStrangleTrancheId, alert_id: int, webhook_ok: bool) -> None:
        with self._lock:
            t = self._triggered.get(tranche)
            if t is not None:
                t.alert_id = alert_id
                t.webhook_dispatched = webhook_ok

    def process_snapshot(
        self,
        snapshot: RawMarketSnapshot,
        cache_dir: Path,
        source: Last30mDataSource = "LIVE_FEED",
        webhooks_configured: bool = False,
        kill_switch: Optional[NonMeStrangleKillSwitchManager] = None,
    ) -> tuple[NonMeStrangleLiveResponse, list[tuple[NonMeStrangleTrancheId, AlertEvent]]]:
        ts_utc = snapshot.timestamp
        if ts_utc.tzinfo is None:
            ts_utc = ts_utc.replace(tzinfo=timezone.utc)
        dt_cst = ts_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.strftime("%Y-%m-%d")
        cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

        with self._lock:
            if self._session_date != session_date:
                self._reset(session_date)
            spot = float(snapshot.spot or 0.0)
            if self._open_price <= 0.0 and spot > 0.0:
                self._open_price = spot
            if 14 * 3600 <= cur_secs <= E2_ENTRY_SECS and spot > 0.0:
                if self._high_1400 <= 0.0 or spot > self._high_1400:
                    self._high_1400 = spot
                if self._low_1400 <= 0.0 or spot < self._low_1400:
                    self._low_1400 = spot
            open_px = self._open_price
            pre30 = (
                round(self._high_1400 - self._low_1400, 2)
                if (self._high_1400 > 0.0 and self._low_1400 > 0.0)
                else 0.0
            )
            fired_copy = {k: v.model_copy(deep=True) for k, v in self._triggered.items()}

        ks_state = kill_switch.get_state(self._preset) if kill_switch is not None else None
        resp = evaluate_non_me_strangle_live(
            snapshot=snapshot,
            cache_dir=cache_dir,
            preset=self._preset,
            open_price=open_px,
            pre30m_range_pts=pre30,
            triggered_by_tranche=fired_copy,
            webhooks_configured=webhooks_configured,
            now_utc=ts_utc,
            source=source,
            kill_switch_state=ks_state,
        )

        events: list[tuple[NonMeStrangleTrancheId, AlertEvent]] = []
        with self._lock:
            for tr in resp.tranches:
                if tr.tranche in NON_ME_SHADOW_TRANCHES:
                    continue
                if (
                    tr.tranche not in self._triggered
                    and (session_date, tr.tranche) not in self._fired_keys_from_db
                    and tr.readiness == "ACTIONABLE"
                    and tr.recommendation is not None
                ):
                    trig = NonMeStrangleTriggeredAlert(
                        session_date=session_date,
                        tranche=tr.tranche,
                        preset=self._preset,
                        triggered_at=ts_utc.isoformat(),
                        triggered_time_cst=dt_cst.strftime("%H:%M:%S CST"),
                        ticker=snapshot.ticker,
                        spot_at_trigger=round(spot, 2),
                        vix=resp.vix,
                        hv5=resp.hv5,
                        hv20=resp.hv20,
                        hv5_hv20_ratio=resp.hv5_hv20_ratio,
                        put_wall=resp.put_wall,
                        iv_atm=resp.iv_atm,
                        iv_1dte=resp.iv_1dte,
                        term_slope=resp.term_slope,
                        pre30m_range_pts=resp.pre30m_range_pts,
                        candidate=tr.recommendation,
                    )
                    self._triggered[tr.tranche] = trig
                    tr.triggered_alert = trig.model_copy(deep=True)
                    ev = build_non_me_strangle_alert_event(trig, resp)
                    events.append((tr.tranche, ev))

            # Live intraday exit monitoring for E1_0900_PW_BREAK (TP +100% / BE Ratchet +50% -> +10%)
            e1_trig = self._triggered.get("E1_0900_PW_BREAK")
            if e1_trig is not None and e1_trig.exit_reason is None and snapshot.chain is not None:
                _exp0, c0_live, _iv1 = _extract_0dte_and_1dte_iv(snapshot.chain, spot)
                c = e1_trig.candidate
                qp = c0_live.get((c.put_strike, "P"))
                qc = c0_live.get((c.call_strike, "C"))
                if qp and qc and qp[0] >= 0.0 and qc[0] >= 0.0 and qp[1] >= qp[0] and qc[1] >= qc[0]:
                    val_bid_usd = (qp[0] + qc[0]) * 100.0
                    val_mid_usd = (qp[2] + qc[2]) * 100.0
                    sp_pts = (qp[1] - qp[0]) + (qc[1] - qc[0])
                    val_cob_usd = val_mid_usd - min(0.10 * sp_pts, 0.15) * 100.0
                    debit_nat = max(1.0, c.debit_nat_usd)
                    r_nat = val_bid_usd / debit_nat
                    if r_nat >= E1_BE_ARM_MULT:
                        self._e1_be_armed = True
                    exit_rsn: Optional[str] = None
                    if r_nat >= E1_TP_MULT:
                        exit_rsn = "TAKE_PROFIT"
                    elif self._e1_be_armed and r_nat <= E1_BE_FLOOR_MULT:
                        exit_rsn = "BE_RATCHET"
                    if exit_rsn is not None:
                        rt_fee = 4.0 * DEFAULT_FEE_PER_LEG
                        pnl_nat = round(val_bid_usd - c.debit_nat_usd - rt_fee, 2)
                        pnl_cob = round(val_cob_usd - c.debit_cob_usd - rt_fee, 2)
                        ex_t_cst = dt_cst.strftime("%H:%M:%S CST")
                        e1_trig.exit_reason = exit_rsn
                        e1_trig.exit_time_cst = ex_t_cst
                        e1_trig.settled_nat_pnl = pnl_nat
                        e1_trig.settled_cob_pnl = pnl_cob
                        if kill_switch is not None:
                            resp.kill_switch = kill_switch.record_settled_trade(
                                self._preset,
                                "E1_0900_PW_BREAK",
                                session_date,
                                pnl_nat,
                                pnl_nat > 0.0,
                            )
                        for tr in resp.tranches:
                            if tr.tranche == "E1_0900_PW_BREAK":
                                tr.triggered_alert = e1_trig.model_copy(deep=True)
                        ev_type = "EXIT_TAKE_PROFIT" if exit_rsn == "TAKE_PROFIT" else "EXIT_STOP_LOSS"
                        ex_lbl = "TAKE PROFIT (+100%)" if exit_rsn == "TAKE_PROFIT" else "BE RATCHET (+10% Floor)"
                        events.append(
                            (
                                "E1_0900_PW_BREAK",
                                AlertEvent(
                                    timestamp=ts_utc.isoformat(),
                                    ticker=e1_trig.ticker,
                                    event_type=ev_type,
                                    strategy="LONG_STRANGLE",
                                    title=f"NON-ME STRANGLE EXIT · {ex_lbl} ({_fk(c.put_strike)}P / {_fk(c.call_strike)}C)",
                                    message=(
                                        f"Close {_fk(c.put_strike)}P / {_fk(c.call_strike)}C @ ${val_bid_usd / 100.0:.2f} Bid "
                                        f"| Realized Nat P&L ${pnl_nat:+,.0f} (COB ${pnl_cob:+,.0f}) @ {ex_t_cst}"
                                    ),
                                    details={
                                        "source_tag": "NON_ME_STRANGLE",
                                        "session_date": session_date,
                                        "tranche": "E1_0900_PW_BREAK",
                                        "exit_reason": exit_rsn,
                                        "exit_time_cst": ex_t_cst,
                                        "settled_nat_pnl": pnl_nat,
                                        "settled_cob_pnl": pnl_cob,
                                        "spot": resp.spot,
                                    },
                                ),
                            )
                        )

            resp.triggered_alerts = [v.model_copy(deep=True) for v in self._triggered.values()]

        return resp, events


# ---------------------------------------------------------------------------
# Fast Disk Index Builder (09:00 & 14:30 snapshots + E1 1m path)
# ---------------------------------------------------------------------------

def _index_path(cache_dir: Path, ticker: str) -> Path:
    d = cache_dir / f".non_me_strangle_index_v{INDEX_VERSION}"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"_index_{ticker.upper()}.pkl"


def _index_one_session(
    folder: Path,
    hv5: float,
    hv20: float,
    is_me: bool,
) -> Optional[tuple[str, dict[str, Any]]]:
    parts = folder.name.split("_")
    if len(parts) < 3:
        return None
    ds = parts[1]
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
    if "expiration" not in c_df.columns:
        return None
    exps = sorted(str(e) for e in c_df["expiration"].unique().to_list() if e is not None)
    if not exps or exps[0] != ds:
        return None
    exp0 = exps[0]
    exp1 = exps[1] if len(exps) >= 2 else None

    sorted_epochs: list[int] = []
    closes: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    vix_map: dict[int, float] = {}
    cst_map: dict[tuple[int, int], tuple[int, int]] = {}
    cst_str_map: dict[int, str] = {}
    open_px = float(b_df["open"][0])
    settle_spot = float(b_df["close"][-1])

    for i_b, row in enumerate(b_df.iter_rows(named=True)):
        ep = int(row["bar_epoch"])
        sorted_epochs.append(ep)
        closes.append(float(row["close"]))
        highs.append(float(row["high"]))
        lows.append(float(row["low"]))
        vix_map[ep] = float(row.get("vix") or 0.0)
        dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        cst_map[(dt_c.hour, dt_c.minute)] = (ep, i_b)
        cst_str_map[ep] = dt_c.strftime("%H:%M CST")

    c0_df = c_df.filter(pl.col("expiration") == exp0)
    cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv", "open_interest"]
    chain_0: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]] = {}
    for ep, k, r, b, a, m, dl, gm, iv, oi in c0_df.select(cols).iter_rows():
        chain_0.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
            float(b or 0.0), float(a or 0.0), float(m or 0.0),
            float(dl or 0.0), float(gm or 0.0), float(iv or 0.0), float(oi or 0.0),
        )

    rec: dict[str, Any] = {
        "date": ds,
        "is_me": is_me,
        "is_fomc": _is_fomc_date(ds),
        "hv5": hv5,
        "hv20": hv20,
        "hv_ratio": round(hv5 / hv20, 3) if hv20 > 0.0 else 1.0,
        "open_px": open_px,
        "settle_spot": settle_spot,
        "e1": None,
        "e2": None,
    }

    # --- Pre-index 09:00 CST (E1) ---
    if (9, 0) in cst_map:
        ep1, i1 = cst_map[(9, 0)]
        c_ent = chain_0.get(ep1)
        if c_ent and len(c_ent) >= 20:
            sp1 = closes[i1]
            wm1 = _compute_walls_and_iv(c_ent, sp1)
            tiers: dict[str, dict[str, Any]] = {}
            for t_key, dv in [("20D", 0.20), ("15D", 0.15), ("10D", 0.10)]:
                legs = _select_delta_pair(c_ent, sp1, dv)
                if not legs:
                    continue
                pk, ck = legs
                qp, qc = c_ent.get((pk, "P")), c_ent.get((ck, "C"))
                if not qp or not qc or qp[1] <= 0.05 or qc[1] <= 0.05 or qp[1] < qp[0] or qc[1] < qc[0]:
                    continue
                deb_nat = round((qp[1] + qc[1]) * 100.0, 2)
                deb_mid = (qp[2] + qc[2]) * 100.0
                sp_pts = (qp[1] - qp[0]) + (qc[1] - qc[0])
                deb_cob = round(deb_mid + min(0.10 * sp_pts, 0.15) * 100.0, 2)
                # Build compact 1m bid/cob path for TP100+BE50 evaluation
                path_pts: list[tuple[str, float, float]] = []
                for ep_n in sorted_epochs:
                    if ep_n <= ep1:
                        continue
                    cn = chain_0.get(ep_n)
                    if not cn:
                        continue
                    qpn = cn.get((pk, "P"))
                    qcn = cn.get((ck, "C"))
                    if not qpn or not qcn or qpn[1] < qpn[0] or qcn[1] < qcn[0]:
                        continue
                    vb = (qpn[0] + qcn[0]) * 100.0
                    vm = (qpn[2] + qcn[2]) * 100.0
                    spn = (qpn[1] - qpn[0]) + (qcn[1] - qcn[0])
                    vc = vm - min(0.10 * spn, 0.15) * 100.0
                    path_pts.append((cst_str_map[ep_n], vb, vc))
                nat_pnl, cob_pnl, ex_reason, ex_time, mfe_pct = _sim_e1_tp100_be50(
                    pk, ck, deb_nat, deb_cob, settle_spot, path_pts, DEFAULT_FEE_PER_LEG
                )
                tiers[t_key] = {
                    "put_k": pk,
                    "call_k": ck,
                    "debit_nat": deb_nat,
                    "debit_cob": deb_cob,
                    "nat_pnl": nat_pnl,
                    "cob_pnl": cob_pnl,
                    "exit_reason": ex_reason,
                    "exit_time_cst": ex_time,
                    "mfe_nat_pct": mfe_pct,
                }
            if tiers:
                rec["e1"] = {
                    "spot": sp1,
                    "vix": vix_map.get(ep1, 0.0),
                    "put_wall": wm1["put_wall"],
                    "call_wall": wm1["call_wall"],
                    "iv_atm": wm1["iv_atm"],
                    "tiers": tiers,
                }

    # --- Pre-index 14:30 CST (E2) ---
    if (14, 30) in cst_map:
        ep2, i2 = cst_map[(14, 30)]
        c_ent = chain_0.get(ep2)
        if c_ent and len(c_ent) >= 20:
            sp2 = closes[i2]
            wm2 = _compute_walls_and_iv(c_ent, sp2)
            iv_1dte = 0.0
            if exp1:
                atm2 = round(sp2 / 5.0) * 5.0
                c1_sub = c_df.filter(
                    (pl.col("expiration") == exp1)
                    & (pl.col("bar_epoch") == ep2)
                    & (pl.col("strike").is_between(atm2 - 5.0, atm2 + 5.0))
                )
                vals = [_norm_iv_pct(float(iv or 0.0)) for (iv,) in c1_sub.select(["iv"]).iter_rows()]
                vals = [v for v in vals if v > 0.0]
                if vals:
                    iv_1dte = round(float(np.mean(vals)), 2)
            term_slope = round(wm2["iv_atm"] - iv_1dte, 2) if (wm2["iv_atm"] > 0.0 and iv_1dte > 0.0) else 0.0
            i_1400 = cst_map[(14, 0)][1] if (14, 0) in cst_map else max(0, i2 - 30)
            pre30_rng = round(max(highs[i_1400 : i2 + 1]) - min(lows[i_1400 : i2 + 1]), 2)

            structs: dict[str, dict[str, Any]] = {}
            for s_key, dv in [("STRANGLE_30D", 0.30), ("STRANGLE_35D", 0.35), ("STRADDLE_ATM", None)]:
                legs = _select_delta_pair(c_ent, sp2, dv)
                if not legs:
                    continue
                pk, ck = legs
                qp, qc = c_ent.get((pk, "P")), c_ent.get((ck, "C"))
                if not qp or not qc or qp[1] <= 0.05 or qc[1] <= 0.05 or qp[1] < qp[0] or qc[1] < qc[0]:
                    continue
                deb_nat = round((qp[1] + qc[1]) * 100.0, 2)
                deb_mid = (qp[2] + qc[2]) * 100.0
                sp_pts = (qp[1] - qp[0]) + (qc[1] - qc[0])
                deb_cob = round(deb_mid + min(0.10 * sp_pts, 0.15) * 100.0, 2)
                exp_val = (max(0.0, pk - settle_spot) + max(0.0, settle_spot - ck)) * 100.0
                ent_fee = 2.0 * DEFAULT_FEE_PER_LEG
                # Track max MFE over final 30m
                max_mfe = 0.0
                for ep_n in sorted_epochs:
                    if ep_n <= ep2:
                        continue
                    cn = chain_0.get(ep_n)
                    if not cn:
                        continue
                    qpn, qcn = cn.get((pk, "P")), cn.get((ck, "C"))
                    if qpn and qcn and qpn[1] >= qpn[0] and qcn[1] >= qcn[0]:
                        r_nat = ((qpn[0] + qcn[0]) * 100.0) / deb_nat if deb_nat > 0.0 else 0.0
                        if (r_nat - 1.0) * 100.0 > max_mfe:
                            max_mfe = (r_nat - 1.0) * 100.0
                structs[s_key] = {
                    "put_k": pk,
                    "call_k": ck,
                    "debit_nat": deb_nat,
                    "debit_cob": deb_cob,
                    "nat_pnl": round(exp_val - deb_nat - ent_fee, 2),
                    "cob_pnl": round(exp_val - deb_cob - ent_fee, 2),
                    "mfe_nat_pct": round(max_mfe, 1),
                }
            if structs:
                rec["e2"] = {
                    "spot": sp2,
                    "vix": vix_map.get(ep2, 0.0),
                    "put_wall": wm2["put_wall"],
                    "iv_atm": wm2["iv_atm"],
                    "iv_1dte": iv_1dte,
                    "term_slope": term_slope,
                    "pre30m_range_pts": pre30_rng,
                    "structs": structs,
                }

    return ds, rec


def load_or_build_non_me_strangle_index(
    cache_dir: Path,
    ticker: str = "SPX",
) -> dict[str, dict[str, Any]]:
    t_up = ticker.upper()
    mem_key = f"{cache_dir.resolve()}:{t_up}"
    with _INDEX_LOCK:
        if mem_key in _INDEX_MEM_CACHE:
            return _INDEX_MEM_CACHE[mem_key]

    idx_p = _index_path(cache_dir, t_up)
    data: dict[str, dict[str, Any]] = {}
    if idx_p.exists():
        try:
            with idx_p.open("rb") as fh:
                payload = pickle.load(fh)
            if isinstance(payload, dict) and payload.get("version") == INDEX_VERSION:
                data = payload.get("sessions", {})
        except Exception:
            data = {}

    folders = sorted(cache_dir.glob(f"{t_up}_202*-*_1m"))
    missing = [f for f in folders if len(f.name.split("_")) >= 3 and f.name.split("_")[1] not in data]
    if missing:
        hv_map, month_ends = _compute_prior_hv_map(cache_dir, t_up)
        args = [
            (f, hv_map.get(f.name.split("_")[1], (15.0, 15.0))[0], hv_map.get(f.name.split("_")[1], (15.0, 15.0))[1], f.name.split("_")[1] in month_ends)
            for f in missing
        ]
        with ThreadPoolExecutor(max_workers=4) as ex:
            for res in ex.map(lambda a: _index_one_session(*a), args):
                if res is not None:
                    data[res[0]] = res[1]
        try:
            with idx_p.open("wb") as fh:
                pickle.dump({"version": INDEX_VERSION, "sessions": data}, fh, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception:
            pass

    with _INDEX_LOCK:
        _INDEX_MEM_CACHE[mem_key] = data
    return data


def list_non_me_strangle_dates(cache_dir: Path, ticker: str = "SPX") -> list[str]:
    idx = load_or_build_non_me_strangle_index(cache_dir, ticker)
    return sorted(idx.keys())


# ---------------------------------------------------------------------------
# Historical Backtest Engine (Both RETAIL_CAP & APEX Presets)
# ---------------------------------------------------------------------------

def _calc_pf(pnls: list[float]) -> float:
    gw = sum(p for p in pnls if p > 0.0)
    gl = -sum(p for p in pnls if p <= 0.0)
    if gl <= 0.0:
        return 99.9 if gw > 0.0 else 0.0
    return round(gw / gl, 2)


def _calc_t(pnls: list[float]) -> float:
    n = len(pnls)
    if n < 2:
        return 0.0
    arr = np.array(pnls, dtype=float)
    sd = float(np.std(arr, ddof=1))
    if sd <= 1e-9:
        return 0.0
    return round(float(np.mean(arr)) / (sd / math.sqrt(n)), 2)


def _calc_dd(pnls: list[float]) -> float:
    eq = 0.0
    peak = 0.0
    dd = 0.0
    for p in pnls:
        eq += p
        if eq > peak:
            peak = eq
        if eq - peak < dd:
            dd = eq - peak
    return round(dd, 2)


def run_non_me_strangle_backtest(
    req: NonMeStrangleBacktestRequest,
    cache_dir: Path,
) -> NonMeStrangleBacktestResponse:
    idx = load_or_build_non_me_strangle_index(cache_dir, req.ticker)
    all_dates = sorted(idx.keys())
    avail_start = all_dates[0] if all_dates else None
    avail_end = all_dates[-1] if all_dates else None

    start_d = req.start_date or avail_start or "2024-01-01"
    end_d = req.end_date or avail_end or "2026-12-31"
    dates = [d for d in all_dates if start_d <= d <= end_d]

    fee_delta_ent = 2.0 * (req.fee_per_leg - DEFAULT_FEE_PER_LEG)
    fee_delta_rt = 4.0 * (req.fee_per_leg - DEFAULT_FEE_PER_LEG)
    e2_struct: NonMeStrangleE2Structure = (
        req.e2_structure_override
        if req.e2_structure_override is not None
        else ("STRADDLE_ATM" if req.preset == "APEX" else "STRANGLE_30D")
    )
    e2_struct_lbl = {
        "STRANGLE_30D": "30Δ Strangle",
        "STRANGLE_35D": "35Δ Strangle",
        "STRADDLE_ATM": "ATM Straddle",
    }[e2_struct]

    trades: list[NonMeStrangleTradeRecord] = []
    # Strictly causal shadow rolling 10-trade history per tranche (seeded from all dates < start_d too!)
    shadow_hist: dict[NonMeStrangleTrancheId, list[dict[str, Any]]] = {
        "E1_0900_PW_BREAK": [],
        "E2_1430_TERM_DISC": [],
    }
    ks_blocked_trades = 0
    ks_trips = 0
    ks_was_tripped: dict[NonMeStrangleTrancheId, bool] = {
        "E1_0900_PW_BREAK": False,
        "E2_1430_TERM_DISC": False,
    }

    for ds in all_dates:
        if ds > end_d:
            break
        in_window = ds >= start_d
        s = idx[ds]
        if s["is_me"]:
            continue

        # --- E1: 09:00 Put-Wall Breakdown ---
        if req.tranche_mode in ("ALL", "E1_0900_PW_BREAK") and s["e1"] is not None:
            e1 = s["e1"]
            if s["hv_ratio"] > req.e1_min_hv_ratio and e1["spot"] < e1["put_wall"]:
                tiers = e1["tiers"]
                picked_key: Optional[str] = None
                for t_k in ("20D", "15D", "10D"):
                    if t_k not in tiers:
                        continue
                    picked_key = t_k
                    if tiers[t_k]["debit_nat"] <= req.e1_step_cap_usd:
                        break
                if picked_key is not None:
                    td = tiers[picked_key]
                    if not (req.preset == "RETAIL_CAP" and td["debit_nat"] > req.e1_step_cap_usd):
                        f_adj = fee_delta_ent if td["exit_reason"] == "CASH_SETTLED" else fee_delta_rt
                        nat_p = round(td["nat_pnl"] - f_adj, 2)
                        cob_p = round(td["cob_pnl"] - f_adj, 2)
                        ks_st_e1 = _evaluate_ks_tranche("E1_0900_PW_BREAK", shadow_hist["E1_0900_PW_BREAK"])
                        e1_tripped = ks_st_e1.status == "STAND_DOWN"
                        if in_window:
                            if e1_tripped and not ks_was_tripped["E1_0900_PW_BREAK"]:
                                ks_trips += 1
                            ks_was_tripped["E1_0900_PW_BREAK"] = e1_tripped
                            if req.enforce_kill_switch and e1_tripped:
                                ks_blocked_trades += 1
                            else:
                                s_lbl = "20Δ Strangle" if picked_key == "20D" else f"{picked_key[:-1]}Δ Strangle (Stepped)"
                                trades.append(
                                    NonMeStrangleTradeRecord(
                                        date=ds,
                                        tranche="E1_0900_PW_BREAK",
                                        tranche_label="E1 · 09:00 Put-Wall Breakdown",
                                        preset=req.preset,
                                        structure_label=s_lbl,
                                        entry_time_cst="09:00 CST",
                                        exit_time_cst=td["exit_time_cst"],
                                        exit_reason=td["exit_reason"],
                                        spot_entry=round(e1["spot"], 2),
                                        settle_spot=round(s["settle_spot"], 2),
                                        move_pts=round(s["settle_spot"] - e1["spot"], 2),
                                        vix=round(e1["vix"], 2),
                                        hv5_hv20_ratio=s["hv_ratio"],
                                        put_wall=round(e1["put_wall"], 1),
                                        iv_atm=round(e1["iv_atm"], 2),
                                        term_slope=0.0,
                                        pre30m_range_pts=0.0,
                                        put_strike=td["put_k"],
                                        call_strike=td["call_k"],
                                        debit_nat_usd=td["debit_nat"],
                                        debit_cob_usd=td["debit_cob"],
                                        nat_pnl=nat_p,
                                        cob_pnl=cob_p,
                                        roi_nat_pct=round((nat_p / td["debit_nat"]) * 100.0, 1) if td["debit_nat"] > 0 else 0.0,
                                        mfe_nat_pct=td["mfe_nat_pct"],
                                        win=nat_p > 0.0,
                                    )
                                )
                        # Always shadow-track outcome for causal auto-rearm
                        shadow_hist["E1_0900_PW_BREAK"].append({"date": ds, "nat_pnl": nat_p, "win": nat_p > 0.0})

        # --- E2: 14:30 Term-Discount Close ---
        if req.tranche_mode in ("ALL", "E2_1430_TERM_DISC") and s["e2"] is not None and not s["is_fomc"]:
            e2 = s["e2"]
            if (
                e2["iv_1dte"] > 0.0
                and e2["term_slope"] < req.e2_max_term_slope
                and e2["spot"] < s["open_px"]
                and e2["pre30m_range_pts"] >= req.e2_min_pre30m_range
                and e2["iv_atm"] >= req.e2_min_iv_atm
                and e2_struct in e2["structs"]
            ):
                td = e2["structs"][e2_struct]
                nat_p = round(td["nat_pnl"] - fee_delta_ent, 2)
                cob_p = round(td["cob_pnl"] - fee_delta_ent, 2)
                ks_st_e2 = _evaluate_ks_tranche("E2_1430_TERM_DISC", shadow_hist["E2_1430_TERM_DISC"])
                e2_tripped = ks_st_e2.status == "STAND_DOWN"
                if in_window:
                    if e2_tripped and not ks_was_tripped["E2_1430_TERM_DISC"]:
                        ks_trips += 1
                    ks_was_tripped["E2_1430_TERM_DISC"] = e2_tripped
                    if req.enforce_kill_switch and e2_tripped:
                        ks_blocked_trades += 1
                    else:
                        trades.append(
                            NonMeStrangleTradeRecord(
                                date=ds,
                                tranche="E2_1430_TERM_DISC",
                                tranche_label="E2 · 14:30 Term-Discount Close",
                                preset=req.preset,
                                structure_label=e2_struct_lbl,
                                entry_time_cst="14:30 CST",
                                exit_time_cst="15:00 CST",
                                exit_reason="CASH_SETTLED",
                                spot_entry=round(e2["spot"], 2),
                                settle_spot=round(s["settle_spot"], 2),
                                move_pts=round(s["settle_spot"] - e2["spot"], 2),
                                vix=round(e2["vix"], 2),
                                hv5_hv20_ratio=s["hv_ratio"],
                                put_wall=round(e2["put_wall"], 1),
                                iv_atm=round(e2["iv_atm"], 2),
                                term_slope=round(e2["term_slope"], 2),
                                pre30m_range_pts=round(e2["pre30m_range_pts"], 2),
                                put_strike=td["put_k"],
                                call_strike=td["call_k"],
                                debit_nat_usd=td["debit_nat"],
                                debit_cob_usd=td["debit_cob"],
                                nat_pnl=nat_p,
                                cob_pnl=cob_p,
                                roi_nat_pct=round((nat_p / td["debit_nat"]) * 100.0, 1) if td["debit_nat"] > 0 else 0.0,
                                mfe_nat_pct=td["mfe_nat_pct"],
                                win=nat_p > 0.0,
                            )
                        )
                # Always shadow-track outcome for causal auto-rearm
                shadow_hist["E2_1430_TERM_DISC"].append({"date": ds, "nat_pnl": nat_p, "win": nat_p > 0.0})

    nat_pnls = [t.nat_pnl for t in trades]
    cob_pnls = [t.cob_pnl for t in trades]
    debs = [t.debit_nat_usd for t in trades]
    wins = sum(1 for t in trades if t.win)
    losses = len(trades) - wins
    e1_list = [t for t in trades if t.tranche == "E1_0900_PW_BREAK"]
    e2_list = [t for t in trades if t.tranche == "E2_1430_TERM_DISC"]

    max_ls = cur_ls = 0
    for p in nat_pnls:
        if p <= 0.0:
            cur_ls += 1
            if cur_ls > max_ls:
                max_ls = cur_ls
        else:
            cur_ls = 0

    by_yr: dict[str, list[NonMeStrangleTradeRecord]] = defaultdict(list)
    by_mo: dict[str, list[NonMeStrangleTradeRecord]] = defaultdict(list)
    by_day: dict[str, tuple[float, float]] = {}
    for t in trades:
        by_yr[t.date[:4]].append(t)
        by_mo[t.date[:7]].append(t)
        prev_n, prev_c = by_day.get(t.date, (0.0, 0.0))
        by_day[t.date] = (prev_n + t.nat_pnl, prev_c + t.cob_pnl)

    yearly_pnl = [
        Last30mPeriodPnl(
            period=yr,
            trades=len(arr),
            wins=sum(1 for x in arr if x.win),
            limit_pnl=round(sum(x.cob_pnl for x in arr), 2),
            natural_pnl=round(sum(x.nat_pnl for x in arr), 2),
        )
        for yr, arr in sorted(by_yr.items())
    ]
    monthly_pnl = [
        Last30mPeriodPnl(
            period=mo,
            trades=len(arr),
            wins=sum(1 for x in arr if x.win),
            limit_pnl=round(sum(x.cob_pnl for x in arr), 2),
            natural_pnl=round(sum(x.nat_pnl for x in arr), 2),
        )
        for mo, arr in sorted(by_mo.items())
    ]
    green_months = sum(1 for m in monthly_pnl if m.natural_pnl > 0.0)

    eq_curve: list[Last30mEquityPoint] = []
    cum_nat = 0.0
    cum_cob = 0.0
    for d in sorted(by_day.keys()):
        dn, dc = by_day[d]
        cum_nat = round(cum_nat + dn, 2)
        cum_cob = round(cum_cob + dc, 2)
        eq_curve.append(
            Last30mEquityPoint(
                date=d,
                cumulative_limit_pnl=cum_cob,
                cumulative_natural_pnl=cum_nat,
                daily_limit_pnl=round(dc, 2),
            )
        )

    tot_nat = round(sum(nat_pnls), 2)
    tot_cob = round(sum(cob_pnls), 2)
    tot_deb = sum(debs)
    summary = NonMeStrangleBacktestSummary(
        total_sessions_scanned=len(dates),
        total_trades=len(trades),
        e1_trades=len(e1_list),
        e2_trades=len(e2_list),
        wins=wins,
        losses=losses,
        win_rate_pct=round((wins / len(trades)) * 100.0, 1) if trades else 0.0,
        total_nat_pnl=tot_nat,
        total_cob_pnl=tot_cob,
        avg_nat_pnl=round(tot_nat / len(trades), 2) if trades else 0.0,
        avg_debit_nat=round(tot_deb / len(trades), 2) if trades else 0.0,
        max_debit_nat=round(max(debs), 2) if debs else 0.0,
        roi_nat_pct=round((tot_nat / tot_deb) * 100.0, 1) if tot_deb > 0.0 else 0.0,
        profit_factor_nat=_calc_pf(nat_pnls),
        profit_factor_cob=_calc_pf(cob_pnls),
        t_stat_nat=_calc_t(nat_pnls),
        t_stat_cob=_calc_t(cob_pnls),
        max_drawdown_nat=_calc_dd(nat_pnls),
        max_drawdown_cob=_calc_dd(cob_pnls),
        max_losing_streak=max_ls,
        green_months=green_months,
        total_months=len(monthly_pnl),
        e1_nat_pnl=round(sum(x.nat_pnl for x in e1_list), 2),
        e1_win_rate_pct=round((sum(1 for x in e1_list if x.win) / len(e1_list)) * 100.0, 1) if e1_list else 0.0,
        e2_nat_pnl=round(sum(x.nat_pnl for x in e2_list), 2),
        e2_win_rate_pct=round((sum(1 for x in e2_list if x.win) / len(e2_list)) * 100.0, 1) if e2_list else 0.0,
        kill_switch_blocked_trades=ks_blocked_trades,
        kill_switch_trips=ks_trips,
    )

    final_ks = _build_ks_state(
        req.preset,
        [
            _evaluate_ks_tranche("E1_0900_PW_BREAK", shadow_hist["E1_0900_PW_BREAK"]),
            _evaluate_ks_tranche("E2_1430_TERM_DISC", shadow_hist["E2_1430_TERM_DISC"]),
        ],
    )

    return NonMeStrangleBacktestResponse(
        ticker=req.ticker.upper(),
        preset=req.preset,
        start_date=start_d,
        end_date=end_d,
        tranche_mode=req.tranche_mode,
        available_start_date=avail_start,
        available_end_date=avail_end,
        enforce_kill_switch=req.enforce_kill_switch,
        kill_switch=final_ks,
        summary=summary,
        yearly_pnl=yearly_pnl,
        monthly_pnl=monthly_pnl,
        equity_curve=eq_curve,
        trades=trades,
    )


# ---------------------------------------------------------------------------
# Intraday 1-Minute Simulation Replay (Read-Only, 1:1 Parity)
# ---------------------------------------------------------------------------

def run_non_me_strangle_simulation(
    req: NonMeStrangleSimRequest,
    cache_dir: Path,
) -> NonMeStrangleSimResponse:
    t_up = req.ticker.upper()
    avail_dates = list_non_me_strangle_dates(cache_dir, t_up)
    folder = cache_dir / f"{t_up}_{req.date}_1m"
    bp = folder / "bars.parquet"
    cp = folder / "chains.parquet"
    if not bp.exists() or not cp.exists():
        raise FileNotFoundError(f"No cached 1-minute data found for {t_up} on {req.date}.")

    b_df = pl.read_parquet(bp).sort("bar_epoch")
    c_df = pl.read_parquet(cp)
    exps = sorted(str(e) for e in c_df["expiration"].unique().to_list() if e is not None)
    if not exps or exps[0] != req.date:
        raise ValueError(f"No 0DTE expiration chain found for {t_up} on {req.date}.")
    exp0 = exps[0]
    exp1 = exps[1] if len(exps) >= 2 else None

    hv5, hv20, hv_ratio = get_live_prior_hv(cache_dir, req.date, t_up)
    idx_map = load_or_build_non_me_strangle_index(cache_dir, t_up)
    is_me = bool(idx_map[req.date]["is_me"]) if req.date in idx_map else _is_month_end_date(req.date)
    is_fomc = _is_fomc_date(req.date)

    # Strictly causal pre-session rolling 10-trade kill switch state (strictly < req.date)
    prior_dates = [d for d in avail_dates if d < req.date]
    if prior_dates:
        prior_bt = run_non_me_strangle_backtest(
            NonMeStrangleBacktestRequest(
                ticker=t_up,
                start_date=prior_dates[0],
                end_date=prior_dates[-1],
                preset=req.preset,
                tranche_mode="ALL",
                e2_structure_override=req.e2_structure_override,
                enforce_kill_switch=False,
            ),
            cache_dir,
        )
        sim_ks = prior_bt.kill_switch
    else:
        sim_ks = _build_ks_state(
            req.preset,
            [
                _evaluate_ks_tranche("E1_0900_PW_BREAK", []),
                _evaluate_ks_tranche("E2_1430_TERM_DISC", []),
            ],
        )
    ks_map = {t.tranche: t for t in (sim_ks.tranches if sim_ks else [])}
    e1_ks_blocked = bool(req.enforce_kill_switch and ks_map.get("E1_0900_PW_BREAK") and ks_map["E1_0900_PW_BREAK"].status == "STAND_DOWN")
    e2_ks_blocked = bool(req.enforce_kill_switch and ks_map.get("E2_1430_TERM_DISC") and ks_map["E2_1430_TERM_DISC"].status == "STAND_DOWN")

    c0_df = c_df.filter(pl.col("expiration") == exp0)
    cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv", "open_interest"]
    chain_0: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]] = {}
    for ep, k, r, b, a, m, dl, gm, iv, oi in c0_df.select(cols).iter_rows():
        chain_0.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
            float(b or 0.0), float(a or 0.0), float(m or 0.0),
            float(dl or 0.0), float(gm or 0.0), float(iv or 0.0), float(oi or 0.0),
        )

    c1_iv_by_ep: dict[int, list[tuple[float, float]]] = {}
    if exp1:
        c1_df = c_df.filter(pl.col("expiration") == exp1)
        for ep, k, iv in c1_df.select(["bar_epoch", "strike", "iv"]).iter_rows():
            iv_p = _norm_iv_pct(float(iv or 0.0))
            if iv_p > 0.0:
                c1_iv_by_ep.setdefault(int(ep), []).append((float(k), iv_p))

    open_px = float(b_df["open"][0])
    settle_spot = float(b_df["close"][-1])
    ent_fee = 2.0 * DEFAULT_FEE_PER_LEG
    rt_fee = 4.0 * DEFAULT_FEE_PER_LEG

    # Active positions tracked during replay
    open_pos: dict[NonMeStrangleTrancheId, dict[str, Any]] = {}
    frames: list[NonMeStrangleSimFrame] = []
    highs_1400: list[float] = []
    lows_1400: list[float] = []

    for i_b, row in enumerate(b_df.iter_rows(named=True)):
        ep = int(row["bar_epoch"])
        dt_utc = datetime.fromtimestamp(ep, tz=timezone.utc)
        dt_cst = dt_utc.astimezone(CENTRAL_TZ)
        t_cst = dt_cst.strftime("%H:%M CST")
        secs = dt_cst.hour * 3600 + dt_cst.minute * 60
        spot = float(row["close"])
        vix = float(row.get("vix") or 0.0)
        if 14 * 3600 <= secs <= E2_ENTRY_SECS:
            highs_1400.append(float(row["high"]))
            lows_1400.append(float(row["low"]))
        pre30_rng = round(max(highs_1400) - min(lows_1400), 2) if highs_1400 else 0.0

        c_now = chain_0.get(ep, {})
        wm = _compute_walls_and_iv(c_now, spot) if c_now else {"put_wall": spot - 50.0, "iv_atm": 0.0}
        iv_1dte = 0.0
        if ep in c1_iv_by_ep:
            atm = round(spot / 5.0) * 5.0
            near = [v for k, v in c1_iv_by_ep[ep] if abs(k - atm) <= 5.0]
            if near:
                iv_1dte = round(float(np.mean(near)), 2)
        term_slope = round(wm["iv_atm"] - iv_1dte, 2) if (wm["iv_atm"] > 0.0 and iv_1dte > 0.0) else 0.0

        note: Optional[str] = None

        # Check E1 entry at 09:00 CST
        if (
            not is_me
            and secs == E1_ENTRY_SECS
            and req.tranche_mode in ("ALL", "E1_0900_PW_BREAK")
            and "E1_0900_PW_BREAK" not in open_pos
            and hv_ratio > E1_DEFAULT_HV_RATIO
            and spot < wm["put_wall"]
        ):
            if e1_ks_blocked:
                rsn = ks_map["E1_0900_PW_BREAK"].tripped_reason or "Rolling 10t breach"
                note = f"KILL SWITCH STAND-DOWN · E1 blocked ({rsn})"
            else:
                cand, exceeded = _select_e1_candidate(c_now, spot, req.preset, E1_DEFAULT_STEP_CAP)
                if cand is not None and not (req.preset == "RETAIL_CAP" and exceeded):
                    open_pos["E1_0900_PW_BREAK"] = {
                        "cand": cand,
                        "status": "OPEN",
                        "be_armed": False,
                        "exit_time": None,
                        "exit_reason": None,
                        "settled_nat": None,
                        "settled_cob": None,
                    }
                    note = f"OPEN {cand.tranche_label}: {cand.order_ticket_text}"

        # Check E2 entry at 14:30 CST
        if (
            not is_me
            and not is_fomc
            and secs == E2_ENTRY_SECS
            and req.tranche_mode in ("ALL", "E2_1430_TERM_DISC")
            and "E2_1430_TERM_DISC" not in open_pos
            and iv_1dte > 0.0
            and term_slope < E2_DEFAULT_MAX_TERM_SLOPE
            and spot < open_px
            and pre30_rng >= E2_DEFAULT_MIN_PRE30M_RANGE
            and wm["iv_atm"] >= E2_DEFAULT_MIN_IV_ATM
        ):
            if e2_ks_blocked:
                rsn = ks_map["E2_1430_TERM_DISC"].tripped_reason or "Rolling 10t breach"
                note = f"KILL SWITCH STAND-DOWN · E2 blocked ({rsn})"
            else:
                cand = _select_e2_candidate(c_now, spot, req.preset, req.e2_structure_override)
                if cand is not None:
                    open_pos["E2_1430_TERM_DISC"] = {
                        "cand": cand,
                        "status": "OPEN",
                        "be_armed": False,
                        "exit_time": None,
                        "exit_reason": None,
                        "settled_nat": None,
                        "settled_cob": None,
                    }
                    note = f"OPEN {cand.tranche_label}: {cand.order_ticket_text}"

        # Mark-to-market & exit checks
        is_last = i_b == len(b_df) - 1
        frame_positions: list[NonMeStrangleSimPosition] = []
        for tid, st in open_pos.items():
            c: NonMeStrangleCandidate = st["cand"]
            qp = c_now.get((c.put_strike, "P"))
            qc = c_now.get((c.call_strike, "C"))
            val_bid = (qp[0] + qc[0]) * 100.0 if (qp and qc) else c.debit_nat_usd
            val_mid = (qp[2] + qc[2]) * 100.0 if (qp and qc) else c.debit_cob_usd
            sp_n = ((qp[1] - qp[0]) + (qc[1] - qc[0])) if (qp and qc) else 0.0
            val_cob = val_mid - min(0.10 * sp_n, 0.15) * 100.0

            if st["status"] == "OPEN":
                if tid == "E1_0900_PW_BREAK" and secs > E1_ENTRY_SECS and not is_last:
                    r_nat = val_bid / c.debit_nat_usd if c.debit_nat_usd > 0 else 0.0
                    if r_nat >= E1_BE_ARM_MULT:
                        st["be_armed"] = True
                    if r_nat >= E1_TP_MULT:
                        st["status"] = "CLOSED"
                        st["exit_time"] = t_cst
                        st["exit_reason"] = "TAKE_PROFIT"
                        st["settled_nat"] = round(val_bid - c.debit_nat_usd - rt_fee, 2)
                        st["settled_cob"] = round(val_cob - c.debit_cob_usd - rt_fee, 2)
                        note = f"TP +100% HIT on E1 @ {t_cst} (${st['settled_nat']:+,.0f})"
                    elif st["be_armed"] and r_nat <= E1_BE_FLOOR_MULT:
                        st["status"] = "CLOSED"
                        st["exit_time"] = t_cst
                        st["exit_reason"] = "BE_RATCHET"
                        st["settled_nat"] = round(val_bid - c.debit_nat_usd - rt_fee, 2)
                        st["settled_cob"] = round(val_cob - c.debit_cob_usd - rt_fee, 2)
                        note = f"BE RATCHET (+10% floor) on E1 @ {t_cst} (${st['settled_nat']:+,.0f})"

                if is_last and st["status"] == "OPEN":
                    exp_val = (max(0.0, c.put_strike - settle_spot) + max(0.0, settle_spot - c.call_strike)) * 100.0
                    st["status"] = "SETTLED"
                    st["exit_time"] = "15:00 CST"
                    st["exit_reason"] = "CASH_SETTLED"
                    st["settled_nat"] = round(exp_val - c.debit_nat_usd - ent_fee, 2)
                    st["settled_cob"] = round(exp_val - c.debit_cob_usd - ent_fee, 2)
                    val_bid = exp_val

            cur_pnl = (
                st["settled_nat"]
                if st["settled_nat"] is not None
                else round(val_bid - c.debit_nat_usd - rt_fee, 2)
            )
            frame_positions.append(
                NonMeStrangleSimPosition(
                    tranche=tid,
                    tranche_label=c.tranche_label,
                    structure_label=c.structure_label,
                    status=st["status"],
                    entry_time_cst="09:00 CST" if tid == "E1_0900_PW_BREAK" else "14:30 CST",
                    exit_time_cst=st["exit_time"],
                    exit_reason=st["exit_reason"],
                    put_strike=c.put_strike,
                    call_strike=c.call_strike,
                    debit_nat_usd=c.debit_nat_usd,
                    current_value_usd=round(val_bid, 2),
                    unrealized_nat_pnl=cur_pnl,
                    be_ratchet_armed=st["be_armed"],
                    settled_nat_pnl=st["settled_nat"],
                    settled_cob_pnl=st["settled_cob"],
                )
            )

        # Keep every bar around entry windows or events, otherwise every 2nd bar for smooth playback
        if note is not None or is_last or i_b % 2 == 0 or secs in (E1_ENTRY_SECS, E2_ENTRY_SECS):
            frames.append(
                NonMeStrangleSimFrame(
                    bar_index=i_b,
                    timestamp=dt_utc.isoformat(),
                    time_cst=t_cst,
                    spot=round(spot, 2),
                    vix=round(vix, 2),
                    put_wall=round(wm["put_wall"], 1),
                    iv_atm=wm["iv_atm"],
                    term_slope=term_slope,
                    pre30m_range_pts=pre30_rng,
                    positions=frame_positions,
                    event_note=note,
                )
            )

    final_pos = frames[-1].positions if frames else []
    tot_nat = round(sum(float(p.settled_nat_pnl or 0.0) for p in final_pos), 2)
    tot_cob = round(sum(float(p.settled_cob_pnl or 0.0) for p in final_pos), 2)

    return NonMeStrangleSimResponse(
        ticker=t_up,
        date=req.date,
        preset=req.preset,
        source="THETADATA_CACHE",
        available_dates=avail_dates,
        tranche_mode=req.tranche_mode,
        is_month_end=is_me,
        is_fomc=is_fomc,
        hv5=hv5,
        hv20=hv20,
        hv5_hv20_ratio=hv_ratio,
        total_bars=len(b_df),
        settle_spot=round(settle_spot, 2),
        total_settled_nat_pnl=tot_nat,
        total_settled_cob_pnl=tot_cob,
        enforce_kill_switch=req.enforce_kill_switch,
        kill_switch=sim_ks,
        final_positions=final_pos,
        frames=frames,
    )
