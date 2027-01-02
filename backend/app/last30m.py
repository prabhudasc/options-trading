from __future__ import annotations

import json
import math
import pickle
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.models import (
    AlertEvent,
    Last30mBacktestRequest,
    Last30mBacktestResponse,
    Last30mBacktestSummary,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mKillSwitchState,
    Last30mLiveResponse,
    Last30mPeriodPnl,
    Last30mReadinessState,
    Last30mSideStats,
    Last30mSimFrame,
    Last30mSimPositionState,
    Last30mSimRequest,
    Last30mSimResponse,
    Last30mSpreadCandidate,
    Last30mSpreadStrategy,
    Last30mTradeRecord,
    Last30mTriggeredAlert,
    RawMarketSnapshot,
)
from app.market_calendar import is_us_half_day
from app.quant_engine import compute_gex_metrics
from app.strategy import is_month_end_trading_date

CENTRAL_TZ = ZoneInfo("America/Chicago")
DEFAULT_FEE_PER_LEG = 1.30
DEFAULT_MIN_CREDIT = 0.30

# Strictly enforced Live Last 30 Mins & Auto-Alert Strategy H + Pack H-Clean A production criteria (CST / America/Chicago)
LAST30M_STRICT_WING_WIDTH = 10.0
LAST30M_STRICT_DELTA_MIN = 0.25
LAST30M_STRICT_DELTA_MAX = 0.35
LAST30M_STRICT_ENTRY_TIME_CST = "14:30"
LAST30M_MAX_RUSH_15M_PTS = 10.0                  # Block freight-train 15m rush (>+10 pts toward short strike)
LAST30M_MIN_CREDIT_RATIO = 0.10                  # Bear Call Min Limit Credit >= 10% of wing width ($1.00 on 10-Wide)
LAST30M_BP_MIN_CREDIT_RATIO = 0.11               # Bull Put Min Limit Credit >= 11% of wing width ($1.10 on 10-Wide)
LAST30M_MAX_VIX_SURGE_30M = 0.30                 # Block sharp 30m VIX spike (>+0.30 from 14:00->14:30)
LAST30M_MIDDAY_ANCHOR_MINS = 11 * 60 + 30        # 11:30 CST midday anchor for Bear Call already-faded check
LAST30M_MIDDAY_ANCHOR_MIN_MINS = 11 * 60         # 11:00 CST freshness lower bound for 11:30 anchor
LAST30M_MAX_BC_MIDDAY_FADE_PCT = -0.10           # Block Bear Calls if SPX faded <= -0.10% since 11:30 CST
LAST30M_MAX_BC_VIX_RATIO = 1.05                  # Block Bear Calls if VIX1D/VIX >= 1.05 (event backwardation)
LAST30M_PRIME_START_SECS = 14 * 3600 + 30 * 60   # 14:30:00 CST inclusive
LAST30M_PRIME_END_SECS = 14 * 3600 + 33 * 60     # 14:33:00 CST exclusive (exact 14:30:00–14:32:59 CST window)
LAST30M_HARD_CUTOFF_SECS = 14 * 3600 + 33 * 60   # 14:33:00 CST absolute hard cutoff (strictly blocked at 14:33:00+)
LAST30M_SETTLE_SECS = 15 * 3600                  # 15:00:00 CST European cash settlement

# Calibrated Rolling 10-Trade Edge-Decay Kill Switch (< -$1,000 Natural OR < 50% WR, min 4 trades)
LAST30M_KS_WINDOW_SIZE = 10
LAST30M_KS_MIN_TRADES = 4
LAST30M_KS_MIN_PNL = -1000.0
LAST30M_KS_MIN_WR = 50.0


def _evaluate_last30m_kill_switch(
    records: list[dict[str, Any]],
    latched_tripped: bool = False,
    latched_reason: Optional[str] = None,
    latched_at: Optional[str] = None,
    updated_at: Optional[str] = None,
) -> Last30mKillSwitchState:
    win_recs = records[-LAST30M_KS_WINDOW_SIZE:]
    n = len(win_recs)
    roll_pnl = round(sum(float(r.get("natural_pnl", 0.0)) for r in win_recs), 2)
    wins = sum(1 for r in win_recs if bool(r.get("is_win", False)))
    roll_wr = round((wins / n) * 100.0, 1) if n > 0 else 0.0
    last_d = str(win_recs[-1].get("date")) if n > 0 and win_recs[-1].get("date") else None

    breaches: list[str] = []
    if n >= LAST30M_KS_MIN_TRADES:
        if roll_pnl < LAST30M_KS_MIN_PNL:
            breaches.append(f"Rolling {n}t Nat PnL ${roll_pnl:+,.0f} < -${abs(LAST30M_KS_MIN_PNL):,.0f}")
        if roll_wr < LAST30M_KS_MIN_WR:
            breaches.append(f"Rolling {n}t WR {roll_wr:.1f}% < {LAST30M_KS_MIN_WR:.0f}%")

    tripped = bool(breaches) or latched_tripped
    reason = " · ".join(breaches) if breaches else latched_reason
    return Last30mKillSwitchState(
        status="STAND_DOWN" if tripped else "ARMED",
        window_size=LAST30M_KS_WINDOW_SIZE,
        min_trades_to_trip=LAST30M_KS_MIN_TRADES,
        trades_in_window=n,
        rolling_natural_pnl=roll_pnl,
        rolling_win_rate_pct=roll_wr,
        min_pnl_threshold_usd=LAST30M_KS_MIN_PNL,
        min_wr_threshold_pct=LAST30M_KS_MIN_WR,
        tripped_reason=reason if tripped else None,
        tripped_at=latched_at if tripped else None,
        last_trade_date=last_d,
        updated_at=updated_at,
    )


class Last30mKillSwitchManager:
    """Thread-safe, JSON-persisted Rolling 10-Trade Edge-Decay Kill Switch for Last 30 Mins."""

    def __init__(self, state_path: Path) -> None:
        self._path = state_path
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._latched_tripped: bool = False
        self._latched_reason: Optional[str] = None
        self._latched_at: Optional[str] = None
        self._updated_at: Optional[str] = None
        self._rearm_watermark_date: Optional[str] = None
        self._load()

    def _load(self) -> None:
        from app.safety_utils import safe_read_json

        raw = safe_read_json(self._path, context="Last30mKillSwitchManager")
        if isinstance(raw, dict):
            recs = raw.get("records")
            if isinstance(recs, list):
                self._records = recs[-LAST30M_KS_WINDOW_SIZE:]
            self._latched_tripped = bool(raw.get("latched_tripped", False))
            self._latched_reason = raw.get("latched_reason")
            self._latched_at = raw.get("latched_at")
            self._updated_at = raw.get("updated_at")
            wm = raw.get("rearm_watermark_date")
            self._rearm_watermark_date = str(wm).strip()[:10] if wm else None

    def _save_locked(self) -> None:
        from app.safety_utils import atomic_write_json

        try:
            payload = {
                "records": self._records[-LAST30M_KS_WINDOW_SIZE:],
                "latched_tripped": self._latched_tripped,
                "latched_reason": self._latched_reason,
                "latched_at": self._latched_at,
                "updated_at": self._updated_at,
                "rearm_watermark_date": self._rearm_watermark_date,
            }
            atomic_write_json(self._path, payload)
        except Exception:
            pass

    def get_state(self) -> Last30mKillSwitchState:
        with self._lock:
            return _evaluate_last30m_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )

    def is_blocked(self) -> tuple[bool, Optional[str]]:
        st = self.get_state()
        return (st.status == "STAND_DOWN"), st.tripped_reason

    def record_settled_trade(
        self,
        *,
        trade_date: str,
        natural_pnl: float,
        is_win: Optional[bool] = None,
    ) -> Last30mKillSwitchState:
        with self._lock:
            self._records = [r for r in self._records if r.get("date") != trade_date]
            self._records.append(
                {
                    "date": trade_date,
                    "natural_pnl": round(float(natural_pnl), 2),
                    "is_win": bool(natural_pnl > 0.0) if is_win is None else bool(is_win),
                }
            )
            self._records = self._records[-LAST30M_KS_WINDOW_SIZE:]
            now_iso = datetime.now(timezone.utc).isoformat()
            self._updated_at = now_iso
            st = _evaluate_last30m_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )
            if st.status == "STAND_DOWN" and not self._latched_tripped:
                self._latched_tripped = True
                self._latched_reason = st.tripped_reason
                self._latched_at = now_iso
            self._save_locked()
            return _evaluate_last30m_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )

    def rehydrate_from_backtest(self, cache_dir: Path, ticker: str = "SPX") -> Last30mKillSwitchState:
        try:
            bt = run_last30m_backtest(
                Last30mBacktestRequest(ticker=ticker, enforce_kill_switch=False),
                cache_dir,
            )
        except Exception:
            return self.get_state()
        chrono = list(reversed(bt.trades))[-LAST30M_KS_WINDOW_SIZE:]
        with self._lock:
            wm = self._rearm_watermark_date or ""
            filtered = [t for t in chrono if not (wm and t.date <= wm)]
            self._records = [
                {
                    "date": t.date,
                    "natural_pnl": round(float(t.natural_pnl), 2),
                    "is_win": bool(t.natural_pnl > 0.0),
                }
                for t in filtered
            ]
            now_iso = datetime.now(timezone.utc).isoformat()
            self._updated_at = now_iso
            st = _evaluate_last30m_kill_switch(self._records, latched_tripped=False, updated_at=now_iso)
            self._latched_tripped = st.status == "STAND_DOWN"
            self._latched_reason = st.tripped_reason
            self._latched_at = now_iso if self._latched_tripped else None
            self._save_locked()
            return _evaluate_last30m_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )

    def rearm(self) -> Last30mKillSwitchState:
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()
        today_cst = now_utc.astimezone(CENTRAL_TZ).date().isoformat()
        with self._lock:
            max_rec = max((str(r.get("date") or "")[:10] for r in self._records), default="")
            self._rearm_watermark_date = max(self._rearm_watermark_date or "", max_rec, today_cst)
            self._latched_tripped = False
            self._latched_reason = None
            self._latched_at = None
            st = _evaluate_last30m_kill_switch(self._records, updated_at=now_iso)
            if st.status == "STAND_DOWN":
                self._records = []
            self._updated_at = now_iso
            self._save_locked()
            return _evaluate_last30m_kill_switch(self._records, updated_at=self._updated_at)

    def set_manual_override(self, stand_down: bool, reason: Optional[str] = None) -> Last30mKillSwitchState:
        with self._lock:
            now_iso = datetime.now(timezone.utc).isoformat()
            self._latched_tripped = bool(stand_down)
            self._latched_reason = (reason or "Manual operator STAND_DOWN") if stand_down else None
            self._latched_at = now_iso if stand_down else None
            self._updated_at = now_iso
            self._save_locked()
            return _evaluate_last30m_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )

Last30mWindowPhase = Literal["PRE_WINDOW", "PRIME", "PAST_CUTOFF"]


def get_last30m_window_phase(dt_cst: datetime) -> Last30mWindowPhase:
    """Classify a CST timestamp into PRE_WINDOW (<14:30), PRIME (14:30:00–14:32:59), or PAST_CUTOFF (14:33:00+)."""
    cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second
    if cur_secs < LAST30M_PRIME_START_SECS:
        return "PRE_WINDOW"
    if cur_secs < LAST30M_PRIME_END_SECS:
        return "PRIME"
    return "PAST_CUTOFF"


def _compute_min_limit_credit(wing_width: float, right: str = "C") -> float:
    ratio = LAST30M_BP_MIN_CREDIT_RATIO if right == "P" else LAST30M_MIN_CREDIT_RATIO
    return round(ratio * wing_width, 2)


def _extract_causal_spot_1130(
    bars_with_mins: list[tuple[int, int, float, float]],
) -> Optional[float]:
    """Return latest causal SPX close inside [11:00, 11:30] CST (660..690 mins)."""
    ref: Optional[float] = None
    for _ep, bm, spot, _vix in bars_with_mins:
        if LAST30M_MIDDAY_ANCHOR_MIN_MINS <= bm <= LAST30M_MIDDAY_ANCHOR_MINS and spot > 0.0:
            ref = spot
    return round(ref, 2) if ref is not None else None


def _compute_causal_bar_lookbacks(
    bars_with_mins: list[tuple[int, int, float, float]],
) -> tuple[dict[int, float], dict[int, float]]:
    """Compute causal (mom_15m_by_ep, vix_chg_30m_by_ep) from chronologically sorted (bar_epoch, mins, close, vix)."""
    mom_15_by_ep: dict[int, float] = {}
    vix_30_by_ep: dict[int, float] = {}
    if not bars_with_mins:
        return mom_15_by_ep, vix_30_by_ep
    p15 = 0
    p30 = 0
    n = len(bars_with_mins)
    for i in range(n):
        ep, bm, spot, vix = bars_with_mins[i]
        t15 = bm - 15
        while p15 + 1 <= i and bars_with_mins[p15 + 1][1] <= t15:
            p15 += 1
        ref_spot = bars_with_mins[p15][2] if bars_with_mins[p15][1] <= t15 else bars_with_mins[0][2]
        mom_15_by_ep[ep] = round(spot - ref_spot, 2)

        t30 = bm - 30
        while p30 + 1 <= i and bars_with_mins[p30 + 1][1] <= t30:
            p30 += 1
        ref_vix = bars_with_mins[p30][3] if bars_with_mins[p30][1] <= t30 else bars_with_mins[0][3]
        vix_30_by_ep[ep] = round(vix - ref_vix, 2)
    return mom_15_by_ep, vix_30_by_ep


def _read_live_ticks_pre_entry_context(
    ticker: str,
    session_date: str,
    live_ticks_dir: Path,
    *,
    max_epoch: int,
    current_spot: float,
    current_vix: float,
) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """Compute causal (mom_15m, vix_chg_30m, spot_1130) from recorded live ticks JSONL up to max_epoch."""
    t_file = live_ticks_dir / f"{ticker.upper()}_{session_date}_ticks.jsonl"
    if not t_file.exists():
        return None, None, None
    cut_15 = max_epoch - 15 * 60
    min_15 = cut_15 - 10 * 60
    cut_30 = max_epoch - 30 * 60
    min_30 = cut_30 - 15 * 60
    max_dt_cst = datetime.fromtimestamp(max_epoch, tz=timezone.utc).astimezone(CENTRAL_TZ)
    past_midday = (max_dt_cst.hour * 60 + max_dt_cst.minute) >= LAST30M_MIDDAY_ANCHOR_MINS
    spot_15: Optional[float] = None
    vix_30: Optional[float] = None
    spot_1130: Optional[float] = None
    try:
        with t_file.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                obj = json.loads(line)
                ep = int(obj["epoch"])
                if ep > max_epoch:
                    continue
                sp = float(obj.get("spot", 0.0))
                vx = float(obj.get("vix", 0.0))
                if min_15 <= ep <= cut_15 and sp > 0.0:
                    spot_15 = sp
                if min_30 <= ep <= cut_30 and vx > 0.0:
                    vix_30 = vx
                if past_midday and sp > 0.0:
                    dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                    bm = dt_c.hour * 60 + dt_c.minute
                    if LAST30M_MIDDAY_ANCHOR_MIN_MINS <= bm <= LAST30M_MIDDAY_ANCHOR_MINS:
                        spot_1130 = round(sp, 2)
    except (OSError, KeyError, ValueError, TypeError, json.JSONDecodeError):
        return None, None, None
    mom_15 = round(current_spot - spot_15, 2) if (spot_15 is not None and current_spot > 0.0) else None
    vix_30_chg = round(current_vix - vix_30, 2) if (vix_30 is not None and current_vix > 0.0) else None
    return mom_15, vix_30_chg, spot_1130


def evaluate_strategy_h_gates(
    *,
    net_gex: float,
    day_chg: float,
    spot: float,
    call_wall: float,
    put_wall: float,
    vix: float,
    vix1d: float,
    session_date: Optional[str] = None,
    mom_15m_pts: Optional[float] = None,
    vix_chg_30m: Optional[float] = None,
    spot_1130: Optional[float] = None,
    require_gex_alignment: bool = True,
    require_day_direction: bool = True,
    require_wall_intact: bool = True,
    require_contango: bool = False,
    skip_month_end: bool = True,
    require_rush_guard: bool = True,
    require_vix_surge_guard: bool = True,
    require_bc_midday_trend: bool = True,
    require_bc_vol_guard: bool = True,
    strict_missing_data: bool = False,
) -> dict[str, Any]:
    """Single-source-of-truth Strategy H + Pack H-Clean A structural gate evaluator shared by Live, Historical, and Simulated."""
    pos_gex = net_gex > 0.0
    flat_gex = net_gex == 0.0
    is_contango = vix > 0.0 and vix1d > 0.0 and vix1d < vix
    is_half_day = is_us_half_day(session_date) if session_date else False
    vix_ratio = round(vix1d / vix, 3) if (vix > 0.0 and vix1d > 0.0) else None

    if require_gex_alignment:
        bias_right = "C" if pos_gex else "P"
    else:
        if day_chg > 0.0:
            bias_right = "C"
        elif day_chg < 0.0:
            bias_right = "P"
        else:
            bias_right = "C" if pos_gex else "P"

    bias_strategy: Last30mSpreadStrategy = "BEAR_CALL_SPREAD" if bias_right == "C" else "BULL_PUT_SPREAD"
    active_wall_name: Literal["CALL_WALL", "PUT_WALL"] = "CALL_WALL" if bias_right == "C" else "PUT_WALL"
    active_wall_level = call_wall if bias_right == "C" else put_wall
    active_wall_dist = round(call_wall - spot, 2) if bias_right == "C" else round(spot - put_wall, 2)
    active_wall_intact = (not flat_gex if require_gex_alignment else True) and (active_wall_dist >= 0.0)

    is_month_end = is_month_end_trading_date(session_date) if session_date else False
    rush_15m_pts = (
        round(mom_15m_pts if bias_right == "C" else -mom_15m_pts, 2)
        if mom_15m_pts is not None
        else None
    )
    raw_midday_ret_pct = (
        ((spot - spot_1130) / spot_1130) * 100.0
        if (spot_1130 is not None and spot_1130 > 0.0 and spot > 0.0)
        else None
    )
    bc_midday_ret_pct = round(raw_midday_ret_pct, 3) if raw_midday_ret_pct is not None else None

    gex_ok = (not flat_gex) or (not require_gex_alignment)
    if require_day_direction:
        if require_gex_alignment:
            day_dir_ok = (not flat_gex) and ((day_chg > 0.0) if bias_right == "C" else (day_chg < 0.0))
        else:
            day_dir_ok = (day_chg > 0.0) if bias_right == "C" else (day_chg < 0.0)
    else:
        day_dir_ok = True

    wall_ok = active_wall_intact or (not require_wall_intact)
    contango_ok = is_contango or (not require_contango)
    month_end_ok = ((not is_month_end) or (not skip_month_end)) and (not is_half_day)
    rush_ok = (
        (rush_15m_pts is not None and rush_15m_pts <= LAST30M_MAX_RUSH_15M_PTS)
        if strict_missing_data
        else (rush_15m_pts is None or rush_15m_pts <= LAST30M_MAX_RUSH_15M_PTS)
    ) or (not require_rush_guard)
    vix_surge_ok = (
        (vix_chg_30m is not None and vix_chg_30m <= LAST30M_MAX_VIX_SURGE_30M)
        if strict_missing_data
        else (vix_chg_30m is None or vix_chg_30m <= LAST30M_MAX_VIX_SURGE_30M)
    ) or (not require_vix_surge_guard)
    bc_midday_ok = (
        (bias_right != "C")
        or (not require_bc_midday_trend)
        or (raw_midday_ret_pct is None)
        or (raw_midday_ret_pct > LAST30M_MAX_BC_MIDDAY_FADE_PCT)
    )
    bc_vol_ok = (
        (bias_right != "C")
        or (not require_bc_vol_guard)
        or (vix > 0.0 and vix1d > 0.0 and (vix1d / vix) < LAST30M_MAX_BC_VIX_RATIO)
    )
    structural_ok = (
        gex_ok
        and day_dir_ok
        and wall_ok
        and contango_ok
        and month_end_ok
        and rush_ok
        and vix_surge_ok
        and bc_midday_ok
        and bc_vol_ok
    )

    return {
        "pos_gex": pos_gex,
        "flat_gex": flat_gex,
        "is_contango": is_contango,
        "is_month_end": is_month_end,
        "rush_15m_pts": rush_15m_pts,
        "vix_chg_30m": vix_chg_30m,
        "bc_midday_ret_pct": bc_midday_ret_pct,
        "vix_ratio": vix_ratio,
        "bias_right": bias_right,
        "bias_strategy": bias_strategy,
        "active_wall_name": active_wall_name,
        "active_wall_level": active_wall_level,
        "active_wall_dist": active_wall_dist,
        "active_wall_intact": active_wall_intact,
        "gex_ok": gex_ok,
        "day_dir_ok": day_dir_ok,
        "wall_ok": wall_ok,
        "contango_ok": contango_ok,
        "month_end_ok": month_end_ok,
        "rush_ok": rush_ok,
        "vix_surge_ok": vix_surge_ok,
        "bc_midday_ok": bc_midday_ok,
        "bc_vol_ok": bc_vol_ok,
        "structural_ok": structural_ok,
    }


def _build_pack_g_plus_gate_items(
    *,
    sg: dict[str, Any],
    skip_month_end: bool,
    require_rush_guard: bool,
    require_vix_surge_guard: bool,
    require_bc_midday_trend: bool = True,
    require_bc_vol_guard: bool = True,
    strict_missing_data: bool = False,
) -> tuple[Last30mGateItem, Last30mGateItem, Last30mGateItem, Last30mGateItem, Last30mGateItem]:
    """Build Pack G+ & Pack H-Clean A gate items shared by Live & Simulated."""
    is_me = bool(sg["is_month_end"])
    me_ok = bool(sg["month_end_ok"])
    g_me = Last30mGateItem(
        key="month_end",
        label="Month-End Blackout",
        status="PASS" if me_ok else "FAIL",
        value="CLEAR" if not is_me else ("SKIP MONTH-END" if skip_month_end else "MONTH-END (OFF)"),
        detail=(
            "Not a Month-End rebalancing session — avoids pension/JPM-collar closing-bell shocks."
            if not is_me
            else (
                "MONTH-END BLACKOUT: Closing-bell rebalancing expands 14:45–15:00 range — Last 30 Mins stands down."
                if skip_month_end
                else "Month-End session — guard disabled in research mode."
            )
        ),
    )

    rush_pts: Optional[float] = sg["rush_15m_pts"]
    rush_ok = bool(sg["rush_ok"])
    g_rush = Last30mGateItem(
        key="rush_15m",
        label="15m Pre-Entry Rush (≤ +10p)",
        status="PASS" if rush_ok else "FAIL",
        value=f"{rush_pts:+.1f} pts" if rush_pts is not None else ("MISSING (Fail-Closed)" if strict_missing_data else "Pending 14:15 bar"),
        detail=(
            "15m rush guard disabled in research mode."
            if not require_rush_guard
            else (
                f"FREIGHT-TRAIN RUSH: SPX moved {rush_pts:+.1f} pts toward short strike in last 15m (> +{LAST30M_MAX_RUSH_15M_PTS:.0f}p) — stands down."
                if (rush_pts is not None and not rush_ok)
                else (
                    "Missing 14:15 CST bar — fail-closed in strict live mode."
                    if (rush_pts is None and not rush_ok)
                    else "Trailing 15m move toward short strike is contained (≤ +10.0 pts) — no active blowoff into 14:30."
                )
            )
        ),
    )

    vix_chg: Optional[float] = sg["vix_chg_30m"]
    vix_ok = bool(sg["vix_surge_ok"])
    g_vix_surge = Last30mGateItem(
        key="vix_surge_30m",
        label="30m VIX Surge Guard (≤ +0.30)",
        status="PASS" if vix_ok else "FAIL",
        value=f"{vix_chg:+.2f} VIX" if vix_chg is not None else ("MISSING (Fail-Closed)" if strict_missing_data else "Pending 14:00 VIX"),
        detail=(
            "30m VIX surge guard disabled in research mode."
            if not require_vix_surge_guard
            else (
                f"VIX SURGE: VIX jumped {vix_chg:+.2f} over trailing 30m (> +{LAST30M_MAX_VIX_SURGE_30M:.2f}) — elevated closing panic risk."
                if (vix_chg is not None and not vix_ok)
                else (
                    "Missing 14:00 CST VIX bar — fail-closed in strict live mode."
                    if (vix_chg is None and not vix_ok)
                    else "Trailing 30m VIX change is calm (≤ +0.30) — safe late-day volatility regime."
                )
            )
        ),
    )

    is_bc = sg["bias_right"] == "C"
    midday_ret: Optional[float] = sg["bc_midday_ret_pct"]
    bc_midday_ok = bool(sg["bc_midday_ok"])
    g_bc_midday = Last30mGateItem(
        key="bc_midday_trend",
        label="BC Midday Trend (> -0.10% vs 11:30)",
        status="PASS" if bc_midday_ok else "FAIL",
        value=(
            "Bull Put (Exempt)"
            if not is_bc
            else (f"{midday_ret:+.2f}% vs 11:30" if midday_ret is not None else "Pending 11:30 bar")
        ),
        detail=(
            "Applies to Bear Calls only — Bull Puts benefit from afternoon bottoming and bounces."
            if not is_bc
            else (
                "Bear Call midday fade guard disabled in research mode."
                if not require_bc_midday_trend
                else (
                    f"ALREADY FADED PEAK: SPX dropped {midday_ret:+.2f}% since 11:30 CST (≤ {LAST30M_MAX_BC_MIDDAY_FADE_PCT:.2f}%) — avoids selling Bear Calls into an afternoon dip-buy snapback."
                    if (midday_ret is not None and not bc_midday_ok)
                    else "Bear Call afternoon trend intact (> -0.10% vs 11:30 CST) — fresh late-day fade edge."
                )
            )
        ),
    )

    vix_ratio: Optional[float] = sg["vix_ratio"]
    bc_vol_ok = bool(sg["bc_vol_ok"])
    g_bc_vol = Last30mGateItem(
        key="bc_vol_guard",
        label="BC Vol Term Guard (VIX1D/VIX < 1.05)",
        status="PASS" if bc_vol_ok else "FAIL",
        value=(
            "Bull Put (Exempt)"
            if not is_bc
            else (f"{vix_ratio:.2f}x ratio" if vix_ratio is not None else "VIX1D N/A")
        ),
        detail=(
            "Applies to Bear Calls only — Bull Puts monetize elevated put-skew backwardation."
            if not is_bc
            else (
                "Bear Call event backwardation guard disabled in research mode."
                if not require_bc_vol_guard
                else (
                    f"EVENT BACKWARDATION: VIX1D/VIX is {vix_ratio:.2f}x (≥ {LAST30M_MAX_BC_VIX_RATIO:.2f}x) on a green day — elevated macro/squeeze risk, Bear Call stands down."
                    if (vix_ratio is not None and not bc_vol_ok)
                    else "Calm 0DTE term structure (VIX1D/VIX < 1.05x) — safe Bear Call vol regime."
                )
            )
        ),
    )
    return g_me, g_rush, g_vix_surge, g_bc_midday, g_bc_vol

# Compact in-memory cache of per-day last-35m slices: (ticker, date_str) -> compact day dict
_DAY_CACHE: dict[tuple[str, str, float], dict[str, Any]] = {}
_DAY_CACHE_LOCK = threading.Lock()


def _parse_cst_mins(hhmm: str) -> int:
    parts = hhmm.strip().split(":")
    if len(parts) != 2:
        return 870
    try:
        h, m = int(parts[0]), int(parts[1])
        return max(510, min(899, h * 60 + m))
    except ValueError:
        return 870


def _fmt_gex(val: float) -> str:
    sign = "+" if val >= 0 else "-"
    av = abs(val)
    if av >= 1_000_000_000:
        return f"{sign}${av / 1_000_000_000:.2f}B"
    if av >= 1_000_000:
        return f"{sign}${av / 1_000_000:.1f}M"
    return f"{sign}${av / 1_000:.0f}K"


def read_recorded_day_open(ticker: str, session_date: str, live_ticks_dir: Path) -> Optional[float]:
    """Read the earliest recorded live tick spot for a session date as a mid-day restart fallback."""
    t_file = live_ticks_dir / f"{ticker.upper()}_{session_date}_ticks.jsonl"
    if not t_file.exists():
        return None
    try:
        with t_file.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                obj = json.loads(line)
                sp = float(obj.get("spot", 0.0))
                if math.isfinite(sp) and sp > 0.0:
                    return round(sp, 2)
    except Exception:
        return None
    return None


def compute_last30m_settled_pnl(
    cand: Last30mSpreadCandidate,
    settle_spot: float,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> float:
    """Compute exact 15:00 CST European cash-settled P&L (Limit Credit basis, 1 contract)."""
    if cand.right == "P":
        payout = max(0.0, cand.short_strike - settle_spot) - max(0.0, cand.long_strike - settle_spot)
    else:
        payout = max(0.0, settle_spot - cand.short_strike) - max(0.0, settle_spot - cand.long_strike)
    payout = round(max(0.0, payout), 2)
    return round((cand.credit_limit - payout) * 100.0 - 2.0 * fee_per_leg, 2)


def format_last30m_alert_event(live_res: Last30mLiveResponse) -> AlertEvent:
    """Build a strict 10-Wide Strategy H AlertEvent (Gmail/Discord/Telegram/SQLite) enforcing the 14:33:00 CST hard cutoff."""
    rec = live_res.recommendation
    if rec is None:
        raise ValueError("format_last30m_alert_event requires an actionable recommendation")
    if abs(rec.wing_width - LAST30M_STRICT_WING_WIDTH) > 1e-6:
        raise ValueError(f"Last 30 Mins alerts require strictly 10-Wide spreads (got {rec.wing_width}).")
    if not (LAST30M_STRICT_DELTA_MIN <= abs(rec.short_delta) <= LAST30M_STRICT_DELTA_MAX):
        raise ValueError(
            f"Last 30 Mins alerts require strictly 25–35Δ short strike (got {abs(rec.short_delta):.3f})."
        )
    if live_res.net_gex == 0.0 or not live_res.active_wall_intact:
        raise ValueError("Last 30 Mins alerts require non-zero GEX alignment and an intact active wall.")
    if live_res.is_month_end:
        raise ValueError("Last 30 Mins alerts strictly skip Month-End trading days.")
    if live_res.rush_15m_pts is not None and live_res.rush_15m_pts > LAST30M_MAX_RUSH_15M_PTS:
        raise ValueError(
            f"Last 30 Mins alerts stand down when 15m rush toward short strike ({live_res.rush_15m_pts:+.1f} pts) exceeds +{LAST30M_MAX_RUSH_15M_PTS:.0f} pts."
        )
    if live_res.vix_chg_30m is not None and live_res.vix_chg_30m > LAST30M_MAX_VIX_SURGE_30M:
        raise ValueError(
            f"Last 30 Mins alerts stand down during 30m VIX surge ({live_res.vix_chg_30m:+.2f} > +{LAST30M_MAX_VIX_SURGE_30M:.2f})."
        )
    if rec.right == "C":
        if live_res.bc_midday_ret_pct is not None and live_res.bc_midday_ret_pct <= LAST30M_MAX_BC_MIDDAY_FADE_PCT:
            raise ValueError(
                f"Last 30 Mins Bear Call alerts stand down when SPX faded {live_res.bc_midday_ret_pct:+.2f}% since 11:30 CST (<= {LAST30M_MAX_BC_MIDDAY_FADE_PCT:.2f}%)."
            )
        if live_res.vix > 0.0 and live_res.vix1d > 0.0 and (live_res.vix1d / live_res.vix) >= LAST30M_MAX_BC_VIX_RATIO:
            raise ValueError(
                f"Last 30 Mins Bear Call alerts stand down under event backwardation (VIX1D/VIX {live_res.vix1d / live_res.vix:.2f}x >= {LAST30M_MAX_BC_VIX_RATIO:.2f}x)."
            )
    min_cr_req = _compute_min_limit_credit(rec.wing_width, rec.right)
    if rec.credit_limit < min_cr_req:
        raise ValueError(
            f"Last 30 Mins alerts require Limit Credit >= ${min_cr_req:.2f} (got ${rec.credit_limit:.2f})."
        )

    ts_utc = datetime.fromisoformat(live_res.timestamp.replace("Z", "+00:00"))
    if ts_utc.tzinfo is None:
        ts_utc = ts_utc.replace(tzinfo=timezone.utc)
    dt_cst = ts_utc.astimezone(CENTRAL_TZ)
    phase = get_last30m_window_phase(dt_cst)
    if phase != "PRIME":
        raise ValueError(
            f"Blocked Last 30 Mins alert at {dt_cst.strftime('%H:%M:%S CST')} (phase={phase}; prime 14:30–14:32 CST, hard cutoff 14:33:00 CST)."
        )

    strat_lbl = "BEAR CALL SPREAD" if rec.strategy == "BEAR_CALL_SPREAD" else "BULL PUT SPREAD"
    sk_lbl = f"{int(rec.short_strike)}" if float(rec.short_strike).is_integer() else f"{rec.short_strike:.1f}"
    lk_lbl = f"{int(rec.long_strike)}" if float(rec.long_strike).is_integer() else f"{rec.long_strike:.1f}"
    primary_label = f"{sk_lbl}/{lk_lbl}{rec.right} (10-Wide)"
    window_tag = "14:30–14:32 CST"
    window_detail = "PRIME (14:30–14:32 CST • Hard Cutoff 14:33)"
    title = f"LAST 30 MINS ({window_tag}) • {strat_lbl} {sk_lbl}/{lk_lbl}{rec.right} (10-Wide)"

    details: dict[str, str | float | int] = {
        "source_tag": "LAST_30_MINS",
        "session_date": live_res.session_date,
        "triggered_cst": live_res.time_cst,
        "entry_window": window_detail,
        "primary_10w": primary_label,
        "short_delta": f"{abs(rec.short_delta):.2f}Δ (25–35Δ)",
        "credit_10w": f"${rec.credit_limit:.2f} Lim / ${rec.credit_natural:.2f} Nat",
        "max_risk_10w": f"${rec.max_risk_contract:.0f}",
        "exit_rule": "Hold to 15:00 CST Cash Settlement",
        "spot_price": round(live_res.spot, 2),
        "day_move": f"{live_res.day_change_pts:+.1f} pts",
        "net_gex": _fmt_gex(live_res.net_gex),
        "wall_buffer": f"{rec.wall_level:.1f} (+{rec.wall_distance_pts:.1f} pts)",
    }

    message = (
        f"10-Wide Strategy H ({window_tag}): {rec.order_ticket_text}. "
        f"|Δ|={abs(rec.short_delta):.2f}, SPX {live_res.spot:.2f} ({live_res.day_change_pts:+.1f}p), "
        f"GEX {_fmt_gex(live_res.net_gex)}, Wall {rec.wall_level:.1f} intact (+{rec.wall_distance_pts:.1f}p)."
    )

    return AlertEvent(
        timestamp=live_res.timestamp,
        ticker=live_res.ticker,
        event_type="NEW_TICKET",
        strategy=rec.strategy,
        title=title,
        message=message,
        details=details,
    )


def _compute_gex_fast(
    raw_rows: list[tuple[float, str, float, float, float, float, float, float]],
    spot: float,
) -> tuple[float, float, float, float, float]:
    """Fast pure-Python exact equivalent of compute_gex_metrics -> (net_gex, call_wall, put_wall, gamma_flip, em)."""
    if not raw_rows or spot <= 0.0:
        return 0.0, spot, spot, spot, 0.0
    scale = 100.0 * (spot * spot) * 0.01
    call_mid: dict[float, list[float]] = {}
    put_mid: dict[float, list[float]] = {}
    strike_net: dict[float, float] = {}
    strike_call: dict[float, float] = {}
    strike_put: dict[float, float] = {}
    total_gex = 0.0

    for k, r, bid, ask, mid, _delta, gamma, oi in raw_rows:
        cmid = mid if mid > 0.0 else 0.5 * (bid + ask)
        g = gamma if math.isfinite(gamma) else 0.0
        o = oi if math.isfinite(oi) else 0.0
        if r == "C":
            cg = g * o * scale
            strike_call[k] = strike_call.get(k, 0.0) + cg
            strike_net[k] = strike_net.get(k, 0.0) + cg
            total_gex += cg
            if cmid > 0.0:
                call_mid.setdefault(k, []).append(cmid)
        else:
            pg = -g * o * scale
            strike_put[k] = strike_put.get(k, 0.0) + pg
            strike_net[k] = strike_net.get(k, 0.0) + pg
            total_gex += pg
            if cmid > 0.0:
                put_mid.setdefault(k, []).append(cmid)

    best_d = 1e18
    em = 0.0
    for k, cm in call_mid.items():
        pm = put_mid.get(k)
        if pm:
            d = abs(k - spot)
            if d < best_d:
                best_d = d
                em = round((sum(cm) / len(cm)) + (sum(pm) / len(pm)), 2)

    pos_items = [(k, v) for k, v in strike_net.items() if v > 0.0]
    neg_items = [(k, v) for k, v in strike_net.items() if v < 0.0]
    call_wall = (
        max(pos_items, key=lambda x: x[1])[0]
        if pos_items
        else (max(strike_call.items(), key=lambda x: x[1])[0] if strike_call else spot)
    )
    put_wall = (
        min(neg_items, key=lambda x: x[1])[0]
        if neg_items
        else (min(strike_put.items(), key=lambda x: x[1])[0] if strike_put else spot)
    )

    ks = sorted(strike_net.keys())
    crossings: list[float] = []
    for idx in range(len(ks) - 1):
        s0, s1 = ks[idx], ks[idx + 1]
        g0, g1 = strike_net[s0], strike_net[s1]
        if g0 == 0.0:
            crossings.append(s0)
        elif (g0 < 0.0 < g1) or (g0 > 0.0 > g1):
            crossings.append(s0 + (-g0 / (g1 - g0)) * (s1 - s0))
    if crossings:
        gamma_flip = min(crossings, key=lambda lv: abs(lv - spot))
    else:
        gamma_flip = min(ks, key=lambda k: (abs(strike_net[k]), abs(k - spot))) if ks else spot

    return round(total_gex, 2), round(call_wall, 2), round(put_wall, 2), round(gamma_flip, 2), em


def pick_last30m_credit_spread(
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    *,
    right: str,
    spot: float,
    expiration: str,
    ticker: str,
    wall_level: float,
    wing_width: float = 10.0,
    delta_min: float = 0.25,
    delta_max: float = 0.35,
    min_credit: float = DEFAULT_MIN_CREDIT,
    anchor_to_wall: bool = False,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> Optional[Last30mSpreadCandidate]:
    """Select an OTM Bear Call ('C') or Bull Put ('P') credit spread in the target delta band."""
    by_k = z_chain.get(right)
    if not by_k:
        return None
    target_d = 0.5 * (delta_min + delta_max)
    best: Optional[tuple[float, Last30mSpreadCandidate]] = None

    for sk, (sb, sa, sm, sd) in by_k.items():
        if sb < 0.10 or sa < sb or sm <= 0.0:
            continue
        if (right == "P" and sk >= spot) or (right == "C" and sk <= spot):
            continue
        if anchor_to_wall:
            if right == "P" and sk > wall_level:
                continue
            if right == "C" and sk < wall_level:
                continue
        ad = abs(sd)
        if not (delta_min <= ad <= delta_max):
            continue
        lk = round(sk - wing_width, 2) if right == "P" else round(sk + wing_width, 2)
        long_leg = by_k.get(lk)
        if long_leg is None:
            continue
        lb, la, lm, _ = long_leg
        if la <= 0.0 or la < lb or lm < 0.0:
            continue
        credit_mid = round(sm - lm, 2)
        if credit_mid < min_credit or credit_mid >= wing_width * 0.80:
            continue

        sp_cost = max(0.05, sa - sb) + max(0.05, la - lb)
        credit_lim = round(max(0.05, credit_mid - 0.25 * sp_cost), 2)
        credit_nat = round(max(0.0, sb - la), 2)

        fees = round(2.0 * fee_per_leg, 2)
        net_credit_contract = round(credit_lim * 100.0 - fees, 2)
        max_risk_contract = round(max(1.0, (wing_width - credit_lim) * 100.0 + fees), 2)
        ror_pct = round((net_credit_contract / max_risk_contract) * 100.0, 1)
        breakeven = round(sk + credit_lim, 2) if right == "C" else round(sk - credit_lim, 2)
        dist_short = round(sk - spot, 2) if right == "C" else round(spot - sk, 2)
        wall_dist = round(wall_level - spot, 2) if right == "C" else round(spot - wall_level, 2)
        strategy: Last30mSpreadStrategy = "BEAR_CALL_SPREAD" if right == "C" else "BULL_PUT_SPREAD"
        sk_lbl = f"{int(sk)}" if float(sk).is_integer() else f"{sk:.1f}"
        lk_lbl = f"{int(lk)}" if float(lk).is_integer() else f"{lk:.1f}"
        order_text = (
            f"SELL TO OPEN 1x {ticker.upper()} {expiration} {sk_lbl}{right} / "
            f"BUY TO OPEN 1x {lk_lbl}{right} @ ${credit_lim:.2f} Limit Credit "
            f"(Nat ${credit_nat:.2f}) • Hold to 15:00 CST Cash Settle"
        )

        score = abs(sk - wall_level) if anchor_to_wall else abs(ad - target_d)
        cand = Last30mSpreadCandidate(
            strategy=strategy,
            right="C" if right == "C" else "P",
            expiration=expiration,
            short_strike=round(sk, 2),
            long_strike=round(lk, 2),
            wing_width=round(wing_width, 2),
            short_delta=round(sd, 3),
            short_bid=round(sb, 2),
            short_ask=round(sa, 2),
            short_mid=round(sm, 2),
            long_bid=round(lb, 2),
            long_ask=round(la, 2),
            long_mid=round(lm, 2),
            credit_mid=credit_mid,
            credit_limit=credit_lim,
            credit_natural=credit_nat,
            net_credit_contract=net_credit_contract,
            max_risk_contract=max_risk_contract,
            return_on_risk_pct=ror_pct,
            breakeven=breakeven,
            distance_to_short_pts=dist_short,
            wall_level=round(wall_level, 2),
            wall_distance_pts=wall_dist,
            order_ticket_text=order_text,
        )
        if best is None or score < best[0]:
            best = (score, cand)
    return best[1] if best is not None else None


def _extract_0dte_chain_dict(chain_df: pl.DataFrame) -> tuple[str, dict[str, dict[float, tuple[float, float, float, float]]]]:
    """Extract nearest-expiration (0DTE) option map {right: {strike: (bid, ask, mid, delta)}}."""
    if chain_df.is_empty():
        return "", {"C": {}, "P": {}}
    min_exp = str(chain_df.select(pl.col("expiration").min()).item())
    zero_df = chain_df.filter(pl.col("expiration") == min_exp)
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]] = {"C": {}, "P": {}}
    for row in zero_df.select(["strike", "right", "bid", "ask", "mid", "delta"]).iter_rows():
        k, r_raw, bid, ask, mid, delta = row
        r = str(r_raw).upper()[:1]
        if r not in ("C", "P"):
            continue
        kf = round(float(k), 2)
        bf = float(bid) if (bid is not None and math.isfinite(bid)) else 0.0
        af = float(ask) if (ask is not None and math.isfinite(ask)) else 0.0
        mf = float(mid) if (mid is not None and math.isfinite(mid) and mid > 0.0) else 0.5 * (bf + af)
        df_ = float(delta) if (delta is not None and math.isfinite(delta)) else 0.0
        z_chain[r][kf] = (bf, af, mf, df_)
    return min_exp, z_chain


def _load_fallback_snapshot(
    ticker: str,
    live_ticks_dir: Path,
    cache_dir: Path,
    entry_mins: int = 870,
) -> Optional[dict[str, Any]]:
    """Load the latest available session's 14:30 CST (or latest) snapshot when live feed is idle."""
    t_upper = ticker.upper()

    # 1. Check recorded live ticks first (most recent date)
    if live_ticks_dir.exists():
        rec_dates = sorted(
            (
                p.name[len(t_upper) + 1 : -len("_chains.jsonl")]
                for p in live_ticks_dir.glob(f"{t_upper}_*_chains.jsonl")
                if len(p.name) > len(t_upper) + len("__chains.jsonl")
            ),
            reverse=True,
        )
        for d_str in rec_dates[:3]:
            t_file = live_ticks_dir / f"{t_upper}_{d_str}_ticks.jsonl"
            c_file = live_ticks_dir / f"{t_upper}_{d_str}_chains.jsonl"
            if not (t_file.exists() and c_file.exists()):
                continue
            tick_by_min: dict[int, tuple[float, float, float]] = {}
            day_open: Optional[float] = None
            with t_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        sp = float(obj["spot"])
                        if day_open is None and sp > 0:
                            day_open = sp
                        m_ep = (int(obj["epoch"]) // 60) * 60
                        tick_by_min[m_ep] = (sp, float(obj["vix"]), float(obj["vix1d"]))
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue
            if not tick_by_min or day_open is None:
                continue

            best_row: Optional[tuple[int, int, list[dict]]] = None
            with c_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        m_ep = int(obj["min_epoch"])
                        rows = obj.get("rows")
                        if m_ep not in tick_by_min or not isinstance(rows, list) or not rows:
                            continue
                        dt_cst = datetime.fromtimestamp(m_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                        mins = dt_cst.hour * 60 + dt_cst.minute
                        # Prefer closest minute to entry_mins (14:30 CST), else latest minute of day
                        dist = abs(mins - entry_mins)
                        if best_row is None or dist < best_row[0] or (dist == best_row[0] and m_ep > best_row[1]):
                            best_row = (dist, m_ep, rows)
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue

            if best_row is not None:
                _, m_ep, rows = best_row
                spot, vix, vix1d = tick_by_min[m_ep]
                mom_15, vix_30, spot_1130 = _read_live_ticks_pre_entry_context(
                    t_upper,
                    d_str,
                    live_ticks_dir,
                    max_epoch=m_ep + 59,
                    current_spot=spot,
                    current_vix=vix,
                )
                chain_df = pl.DataFrame(rows)
                gex = compute_gex_metrics(chain_df, spot, profile_window=1)
                exp, z_chain = _extract_0dte_chain_dict(chain_df)
                return {
                    "source": "RECORDED_LIVE",
                    "session_date": d_str,
                    "ts_utc": datetime.fromtimestamp(m_ep, tz=timezone.utc),
                    "spot": spot,
                    "day_open": day_open,
                    "vix": vix,
                    "vix1d": vix1d,
                    "net_gex": gex.net_gex,
                    "call_wall": gex.call_wall,
                    "put_wall": gex.put_wall,
                    "gamma_flip": gex.gamma_flip,
                    "expected_move": gex.expected_move,
                    "expiration": exp,
                    "z_chain": z_chain,
                    "mom_15m": mom_15,
                    "vix_chg_30m": vix_30,
                    "spot_1130": spot_1130,
                }

    # 2. Fallback to latest ThetaData 1m cache day
    if cache_dir.exists():
        cache_dates = sorted(
            (
                p.name.split("_")[1]
                for p in cache_dir.glob(f"{t_upper}_*_1m")
                if (p / "bars.parquet").exists() and (p / "chains.parquet").exists()
            ),
            reverse=True,
        )
        for d_str in cache_dates[:3]:
            day_data = _load_cached_day_last35m(t_upper, d_str, cache_dir)
            if day_data is None or not day_data["snaps"]:
                continue
            snap = min(day_data["snaps"], key=lambda s: abs(s["mins"] - entry_mins))
            return {
                "source": "THETADATA_CACHE",
                "session_date": d_str,
                "ts_utc": datetime.fromtimestamp(snap["ep"], tz=timezone.utc),
                "spot": snap["spot"],
                "day_open": day_data["day_open"],
                "vix": snap["vix"],
                "vix1d": snap["vix1d"],
                "net_gex": snap["net_gex"],
                "call_wall": snap["cw"],
                "put_wall": snap["pw"],
                "gamma_flip": snap["gf"],
                "expected_move": snap["em"],
                "expiration": day_data["min_exp"],
                "z_chain": snap["z_chain"],
                "mom_15m": snap.get("mom_15m"),
                "vix_chg_30m": snap.get("vix_chg_30m"),
                "spot_1130": day_data.get("spot_1130"),
            }

    return None


def evaluate_last30m_live(
    *,
    ticker: str,
    latest_snapshot: Optional[RawMarketSnapshot],
    day_open_override: Optional[float],
    live_ticks_dir: Path,
    cache_dir: Path,
    wing_width: float = LAST30M_STRICT_WING_WIDTH,
    delta_min: float = LAST30M_STRICT_DELTA_MIN,
    delta_max: float = LAST30M_STRICT_DELTA_MAX,
    entry_time_cst: str = LAST30M_STRICT_ENTRY_TIME_CST,
    require_gex_alignment: bool = True,
    require_day_direction: bool = True,
    require_wall_intact: bool = True,
    require_contango: bool = False,
    anchor_to_wall: bool = False,
    skip_month_end: bool = True,
    require_rush_guard: bool = True,
    require_min_credit: bool = True,
    require_vix_surge_guard: bool = True,
    require_bc_midday_trend: bool = True,
    require_bc_vol_guard: bool = True,
    mom_15m_override: Optional[float] = None,
    vix_chg_30m_override: Optional[float] = None,
    spot_1130_override: Optional[float] = None,
    include_alt_width: bool = False,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
    kill_switch_state: Optional[Last30mKillSwitchState] = None,
    strict_missing_data: bool = False,
) -> Last30mLiveResponse:
    """Evaluate live 14:30 CST GEX Wall-Intact + Pack H-Clean A readiness gates and build exact credit spread ticket."""
    t_upper = ticker.strip().upper() or "SPX"
    entry_mins = _parse_cst_mins(entry_time_cst)

    source: Last30mDataSource = "EMPTY"
    session_date = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
    ts_utc = datetime.now(timezone.utc)
    spot = day_open = vix = vix1d = 0.0
    net_gex = call_wall = put_wall = gamma_flip = expected_move = 0.0
    expiration = ""
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]] = {"C": {}, "P": {}}
    eff_mom_15m: Optional[float] = mom_15m_override
    eff_vix_chg_30m: Optional[float] = vix_chg_30m_override
    eff_spot_1130: Optional[float] = spot_1130_override

    if latest_snapshot is not None and not latest_snapshot.chain.is_empty() and latest_snapshot.spot > 0:
        source = "LIVE_FEED"
        ts_utc = (
            latest_snapshot.timestamp.replace(tzinfo=timezone.utc)
            if latest_snapshot.timestamp.tzinfo is None
            else latest_snapshot.timestamp.astimezone(timezone.utc)
        )
        session_date = ts_utc.astimezone(CENTRAL_TZ).date().isoformat()
        spot = float(latest_snapshot.spot)
        day_open = float(day_open_override) if (day_open_override and day_open_override > 0) else spot
        vix = float(latest_snapshot.vix)
        vix1d = float(latest_snapshot.vix1d)
        gex = compute_gex_metrics(latest_snapshot.chain, spot, profile_window=1)
        net_gex = gex.net_gex
        call_wall = gex.call_wall
        put_wall = gex.put_wall
        gamma_flip = gex.gamma_flip
        expected_move = gex.expected_move
        expiration, z_chain = _extract_0dte_chain_dict(latest_snapshot.chain)
        if eff_mom_15m is None or eff_vix_chg_30m is None or eff_spot_1130 is None:
            r_mom, r_vix, r_1130 = _read_live_ticks_pre_entry_context(
                t_upper,
                session_date,
                live_ticks_dir,
                max_epoch=int(ts_utc.timestamp()),
                current_spot=spot,
                current_vix=vix,
            )
            if eff_mom_15m is None:
                eff_mom_15m = r_mom
            if eff_vix_chg_30m is None:
                eff_vix_chg_30m = r_vix
            if eff_spot_1130 is None:
                eff_spot_1130 = r_1130
    else:
        fb = _load_fallback_snapshot(t_upper, live_ticks_dir, cache_dir, entry_mins=entry_mins)
        if fb is not None:
            source = fb["source"]
            session_date = fb["session_date"]
            ts_utc = fb["ts_utc"]
            spot = fb["spot"]
            day_open = fb["day_open"]
            vix = fb["vix"]
            vix1d = fb["vix1d"]
            net_gex = fb["net_gex"]
            call_wall = fb["call_wall"]
            put_wall = fb["put_wall"]
            gamma_flip = fb["gamma_flip"]
            expected_move = fb["expected_move"]
            expiration = fb["expiration"]
            z_chain = fb["z_chain"]
            if eff_mom_15m is None:
                eff_mom_15m = fb.get("mom_15m")
            if eff_vix_chg_30m is None:
                eff_vix_chg_30m = fb.get("vix_chg_30m")
            if eff_spot_1130 is None:
                eff_spot_1130 = fb.get("spot_1130")

    if source == "EMPTY":
        return Last30mLiveResponse(
            ticker=t_upper,
            timestamp=ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            time_cst=ts_utc.astimezone(CENTRAL_TZ).strftime("%H:%M:%S CST"),
            session_date=session_date,
            source="EMPTY",
            readiness="NO_DATA",
            headline="Awaiting Market Chain Data",
            subheadline="Connect live feed or cache SPX 1m ThetaData sessions to evaluate Last 30 Mins setups.",
            entry_time_cst=entry_time_cst,
            spot=0.0,
            day_open=0.0,
            day_change_pts=0.0,
            day_change_pct=0.0,
            net_gex=0.0,
            call_wall=0.0,
            put_wall=0.0,
            gamma_flip=0.0,
            expected_move=0.0,
            vix=0.0,
            vix1d=0.0,
            is_contango=False,
        )

    dt_cst = ts_utc.astimezone(CENTRAL_TZ)
    cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second
    entry_start_secs = entry_mins * 60
    # Strictly align Live entry window with Historical 14:30:00–14:32:59 CST (hard cutoff 14:33:00 CST)
    window_end_secs = min(entry_start_secs + 180, LAST30M_HARD_CUTOFF_SECS)
    if cur_secs < entry_start_secs:
        minutes_to_entry = max(1, math.ceil((entry_start_secs - cur_secs) / 60))
    else:
        minutes_to_entry = -((cur_secs - entry_start_secs) // 60)

    day_chg = round(spot - day_open, 2)
    day_chg_pct = round((day_chg / day_open) * 100.0, 2) if day_open > 0 else 0.0

    sg = evaluate_strategy_h_gates(
        net_gex=net_gex,
        day_chg=day_chg,
        spot=spot,
        call_wall=call_wall,
        put_wall=put_wall,
        vix=vix,
        vix1d=vix1d,
        session_date=session_date,
        mom_15m_pts=eff_mom_15m,
        vix_chg_30m=eff_vix_chg_30m,
        spot_1130=eff_spot_1130 if (dt_cst.hour * 60 + dt_cst.minute) >= LAST30M_MIDDAY_ANCHOR_MINS else None,
        require_gex_alignment=require_gex_alignment,
        require_day_direction=require_day_direction,
        require_wall_intact=require_wall_intact,
        require_contango=require_contango,
        skip_month_end=skip_month_end,
        require_rush_guard=require_rush_guard,
        require_vix_surge_guard=require_vix_surge_guard,
        require_bc_midday_trend=require_bc_midday_trend,
        require_bc_vol_guard=require_bc_vol_guard,
        strict_missing_data=strict_missing_data,
    )
    pos_gex = sg["pos_gex"]
    flat_gex = sg["flat_gex"]
    is_contango = sg["is_contango"]
    bias_right = sg["bias_right"]
    bias_strategy = sg["bias_strategy"]
    active_wall_name = sg["active_wall_name"]
    active_wall_level = sg["active_wall_level"]
    active_wall_dist = sg["active_wall_dist"]
    active_wall_intact = sg["active_wall_intact"]

    # Gate 1: Clock Window (Strict Prime 14:30:00–14:32:59 CST; hard-locked at 14:33:00+)
    in_entry_window = entry_start_secs <= cur_secs < window_end_secs
    if in_entry_window:
        g_clock = Last30mGateItem(
            key="clock",
            label="Entry Window",
            status="PASS",
            value=f"{dt_cst.strftime('%H:%M:%S CST')} • PRIME",
            detail="Inside strict 14:30–14:32 CST execution window (hard cutoff 14:33:00 CST).",
        )
    elif cur_secs < entry_start_secs:
        g_clock = Last30mGateItem(
            key="clock",
            label="Entry Window",
            status="WAIT",
            value=f"T-{minutes_to_entry}m ({dt_cst.strftime('%H:%M CST')})",
            detail="Entry window 14:30–14:32 CST • Hard cutoff 14:33:00 CST • Hold to 15:00 CST cash settlement.",
        )
    else:
        g_clock = Last30mGateItem(
            key="clock",
            label="Entry Window",
            status="FAIL",
            value=f"{dt_cst.strftime('%H:%M:%S CST')} • LOCKED",
            detail="Hard cutoff 14:33:00 CST reached — zero alerts allowed at or after 14:33 CST.",
        )

    # Gate 2: Dealer GEX Regime (fail-closed if flat $0 GEX under Strategy H)
    gex_ok = sg["gex_ok"]
    g_gex = Last30mGateItem(
        key="gex",
        label="Dealer GEX Regime",
        status="PASS" if gex_ok else "FAIL",
        value="FLAT ($0)" if flat_gex else f"{'POS GEX' if pos_gex else 'NEG GEX'} ({_fmt_gex(net_gex)})",
        detail=(
            "Net GEX is flat ($0) — Strategy H requires non-zero POS or NEG GEX alignment."
            if flat_gex
            else (
                "Positive Gamma favors Bear Call Spread fade into close."
                if pos_gex
                else "Negative Gamma favors Bull Put Spread short-cover bounce into close."
            )
        ),
    )

    # Gate 3: Day Direction Confirmation
    day_dir_ok = sg["day_dir_ok"]
    g_day = Last30mGateItem(
        key="day_direction",
        label="EOD Mean-Reversion Confirm",
        status="PASS" if day_dir_ok else "FAIL",
        value=f"{day_chg:+.1f} pts ({day_chg_pct:+.2f}%)",
        detail=(
            "Net GEX is flat ($0) — cannot confirm directional alignment."
            if flat_gex and require_gex_alignment
            else "Up Day confirms POS_GEX Bear Call fade (historically 58.6% red close)."
            if (bias_right == "C" and day_dir_ok)
            else "Down Day confirms NEG_GEX Bull Put bounce (historically 59.1% green close)."
            if (bias_right == "P" and day_dir_ok)
            else f"GEX ({'POS' if pos_gex else 'NEG'}) disagrees with day move ({day_chg:+.1f} pts) — Strategy H stands down."
        ),
    )

    # Gate 4: Wall Intact Gate
    wall_ok = sg["wall_ok"]
    wall_lbl = "Call Wall" if bias_right == "C" else "Put Wall"
    g_wall = Last30mGateItem(
        key="wall_intact",
        label=f"{wall_lbl} Intact",
        status="PASS" if wall_ok else "FAIL",
        value=f"{active_wall_level:.1f} ({active_wall_dist:+.1f} pts)",
        detail=(
            f"Spot ({spot:.2f}) has NOT breached {wall_lbl} ({active_wall_level:.1f}) — {active_wall_dist:.1f} pts buffer."
            if active_wall_intact
            else f"BROKEN WALL: Spot ({spot:.2f}) already breached {wall_lbl} ({active_wall_level:.1f}) — high tail-acceleration risk."
        ),
    )

    # Gate 5: Optional Contango Filter
    contango_ok = sg["contango_ok"]
    g_vol = Last30mGateItem(
        key="volatility",
        label="Volatility Term Structure",
        status="PASS" if contango_ok else "FAIL",
        value=f"VIX1D {vix1d:.2f} vs VIX {vix:.2f}",
        detail=(
            "Contango (VIX1D < VIX) — optimal late-day credit regime (9/9 green quarters)."
            if is_contango
            else (
                "Backwardation (VIX1D ≥ VIX) — blocked by Contango filter."
                if require_contango
                else "Backwardation (VIX1D ≥ VIX) — advisory only (Contango filter off)."
            )
        ),
    )

    # Build primary spread candidate (strictly 10-Wide by default; optional alt width only if explicitly requested)
    primary_cand = pick_last30m_credit_spread(
        z_chain,
        right=bias_right,
        spot=spot,
        expiration=expiration,
        ticker=t_upper,
        wall_level=active_wall_level,
        wing_width=wing_width,
        delta_min=delta_min,
        delta_max=delta_max,
        anchor_to_wall=anchor_to_wall,
        fee_per_leg=fee_per_leg,
    )
    alt_cand: Optional[Last30mSpreadCandidate] = None
    if include_alt_width:
        alt_width = 5.0 if wing_width >= 10.0 else 10.0
        alt_cand = pick_last30m_credit_spread(
            z_chain,
            right=bias_right,
            spot=spot,
            expiration=expiration,
            ticker=t_upper,
            wall_level=active_wall_level,
            wing_width=alt_width,
            delta_min=delta_min,
            delta_max=delta_max,
            anchor_to_wall=anchor_to_wall,
            fee_per_leg=fee_per_leg,
        )

    min_cr_req = _compute_min_limit_credit(wing_width, bias_right)
    min_credit_ok = (primary_cand is not None) and ((not require_min_credit) or (primary_cand.credit_limit >= min_cr_req))
    spread_ok = (primary_cand is not None) and min_credit_ok
    g_spread = Last30mGateItem(
        key="spread",
        label=f"{int(wing_width)}-Wide {int(delta_min*100)}–{int(delta_max*100)}Δ Credit (≥ ${min_cr_req:.2f})",
        status="PASS" if spread_ok else "FAIL",
        value=(
            f"${primary_cand.credit_limit:.2f} Lim / ${primary_cand.credit_natural:.2f} Nat"
            if primary_cand is not None
            else "No liquid spread"
        ),
        detail=(
            f"{primary_cand.short_strike:.0f}/{primary_cand.long_strike:.0f}{primary_cand.right} "
            f"(Δ {abs(primary_cand.short_delta):.2f}, RoR {primary_cand.return_on_risk_pct:.1f}%)"
            if (primary_cand is not None and min_credit_ok)
            else (
                f"THIN CREDIT: ${primary_cand.credit_limit:.2f} Lim < ${min_cr_req:.2f} floor on {primary_cand.short_strike:.0f}/{primary_cand.long_strike:.0f}{primary_cand.right} — stands down to avoid poor skew."
                if primary_cand is not None
                else f"No liquid {int(wing_width)}-wide {bias_right} spread found in {int(delta_min*100)}–{int(delta_max*100)}Δ band."
            )
        ),
    )

    g_me, g_rush, g_vix_surge, g_bc_midday, g_bc_vol = _build_pack_g_plus_gate_items(
        sg=sg,
        skip_month_end=skip_month_end,
        require_rush_guard=require_rush_guard,
        require_vix_surge_guard=require_vix_surge_guard,
        require_bc_midday_trend=require_bc_midday_trend,
        require_bc_vol_guard=require_bc_vol_guard,
        strict_missing_data=strict_missing_data,
    )

    gates = [g_clock, g_gex, g_day, g_wall, g_me, g_rush, g_vix_surge, g_bc_midday, g_bc_vol, g_spread]
    if require_contango:
        gates.insert(4, g_vol)
    ks_tripped = kill_switch_state is not None and kill_switch_state.status == "STAND_DOWN"
    if kill_switch_state is not None:
        ks_ok = not ks_tripped
        gates.insert(
            0,
            Last30mGateItem(
                key="kill_switch",
                label="Edge-Decay Kill Switch (10t)",
                status="PASS" if ks_ok else "FAIL",
                value=kill_switch_state.status,
                detail=(
                    f"Rolling {kill_switch_state.trades_in_window}/{kill_switch_state.window_size}t Nat "
                    f"${kill_switch_state.rolling_natural_pnl:+,.0f} · {kill_switch_state.rolling_win_rate_pct:.0f}% WR"
                    if ks_ok
                    else (kill_switch_state.tripped_reason or "Edge-Decay Kill Switch STAND_DOWN")
                ),
            ),
        )
    setup_valid = sg["structural_ok"] and spread_ok and (not ks_tripped)

    readiness: Last30mReadinessState
    if ks_tripped:
        readiness = "STAND_DOWN"
        headline = "STAND DOWN — Edge-Decay Kill Switch Tripped"
        subheadline = (
            kill_switch_state.tripped_reason
            if (kill_switch_state and kill_switch_state.tripped_reason)
            else "Rolling 10-trade Natural PnL < -$1,000 or WR < 50%."
        )
    elif not setup_valid:
        readiness = "STAND_DOWN"
        reasons = [
            g.label
            for g in (g_gex, g_day, g_wall, g_vol, g_me, g_rush, g_vix_surge, g_bc_midday, g_bc_vol, g_spread)
            if g.status == "FAIL"
        ]
        headline = "STAND DOWN — No Qualified Setup"
        subheadline = f"Blocked by: {', '.join(reasons)}."
    elif in_entry_window:
        readiness = "ACTIONABLE"
        strat_label = "BEAR CALL SPREAD" if bias_right == "C" else "BULL PUT SPREAD"
        headline = f"ACTIONABLE — Sell {strat_label}"
        subheadline = (
            "All Strategy H + Pack H-Clean A gates aligned in 14:30–14:32 CST entry window (hard cutoff 14:33:00 CST). Hold to 15:00 CST cash settlement."
        )
    elif cur_secs < entry_start_secs:
        readiness = "READY_BEFORE_WINDOW"
        strat_label = "Bear Call Spread" if bias_right == "C" else "Bull Put Spread"
        headline = f"ARMED FOR 14:30–14:32 CST — {strat_label}"
        subheadline = (
            f"All structural + Pack H-Clean A gates currently PASS (T-{minutes_to_entry}m). Monitor {wall_lbl} ({active_wall_level:.1f}) for 14:30–14:32 CST entry (hard cutoff 14:33:00 CST)."
        )
    else:
        readiness = "POST_WINDOW"
        headline = "POST-CUTOFF (14:33 CST) — Alerts Locked"
        subheadline = (
            f"Snapshot at {dt_cst.strftime('%H:%M:%S CST')} is at or past the 14:33:00 CST hard cutoff — no alerts will trigger."
        )

    return Last30mLiveResponse(
        ticker=t_upper,
        timestamp=ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        time_cst=dt_cst.strftime("%H:%M:%S CST"),
        session_date=session_date,
        source=source,
        readiness=readiness,
        headline=headline,
        subheadline=subheadline,
        entry_time_cst=entry_time_cst,
        minutes_to_entry=minutes_to_entry,
        spot=round(spot, 2),
        day_open=round(day_open, 2),
        day_change_pts=day_chg,
        day_change_pct=day_chg_pct,
        net_gex=round(net_gex, 2),
        call_wall=round(call_wall, 2),
        put_wall=round(put_wall, 2),
        gamma_flip=round(gamma_flip, 2),
        expected_move=round(expected_move, 2),
        vix=round(vix, 2),
        vix1d=round(vix1d, 2),
        is_contango=is_contango,
        active_wall_name=active_wall_name,
        active_wall_level=round(active_wall_level, 2),
        active_wall_distance_pts=active_wall_dist,
        active_wall_intact=active_wall_intact,
        bias_strategy=bias_strategy,
        is_month_end=bool(sg["is_month_end"]),
        rush_15m_pts=sg["rush_15m_pts"],
        vix_chg_30m=sg["vix_chg_30m"],
        bc_midday_ret_pct=sg["bc_midday_ret_pct"],
        vix_ratio=sg["vix_ratio"],
        kill_switch=kill_switch_state,
        gates=gates,
        recommendation=primary_cand,
        alt_width_recommendation=alt_cand,
    )


def _load_cached_day_last35m(
    ticker: str,
    date_str: str,
    cache_dir: Path,
) -> Optional[dict[str, Any]]:
    """Load & compactly cache a single cached 1m session's 14:25..15:00 CST bars, GEX, and 0DTE chains."""
    day_dir = cache_dir / f"{ticker}_{date_str}_1m"
    bars_path = day_dir / "bars.parquet"
    chains_path = day_dir / "chains.parquet"
    if not (bars_path.exists() and chains_path.exists()):
        return None

    mtime = chains_path.stat().st_mtime
    cache_key = (ticker, date_str, mtime)
    with _DAY_CACHE_LOCK:
        cached = _DAY_CACHE.get(cache_key)
        if cached is not None:
            return cached

    bars_df = pl.read_parquet(bars_path).sort("bar_epoch")
    if bars_df.is_empty() or bars_df.height < 60:
        return None

    raw_bars = list(bars_df.iter_rows(named=True))
    day_open = float(raw_bars[0]["open"])
    max_bar_ep = int(raw_bars[-1]["bar_epoch"])
    cutoff_ep = max_bar_ep - 55 * 60

    # Lazy scan with predicate pushdown reads ONLY the last 55m of chains (~10x faster)
    late_chains = (
        pl.scan_parquet(chains_path)
        .filter(pl.col("bar_epoch") >= cutoff_ep)
        .select(["bar_epoch", "expiration", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "open_interest"])
        .collect()
    )
    if late_chains.is_empty():
        return None

    min_exp = str(late_chains.select(pl.col("expiration").min()).item())
    all_chain_by_ep: dict[int, list[tuple[float, str, float, float, float, float, float, float]]] = defaultdict(list)
    zero_dte_by_ep: dict[int, dict[str, dict[float, tuple[float, float, float, float]]]] = {}

    for row in late_chains.iter_rows():
        cts_raw, exp, k, r_raw, bid, ask, mid, delta, gamma, oi = row
        ep = int(cts_raw)
        r = str(r_raw).upper()[:1]
        if r not in ("C", "P"):
            continue
        kf = round(float(k), 2)
        bf = float(bid) if (bid is not None and math.isfinite(bid)) else 0.0
        af = float(ask) if (ask is not None and math.isfinite(ask)) else 0.0
        mf = float(mid) if (mid is not None and math.isfinite(mid) and mid > 0.0) else 0.5 * (bf + af)
        df_ = float(delta) if (delta is not None and math.isfinite(delta)) else 0.0
        gf = float(gamma) if (gamma is not None and math.isfinite(gamma)) else 0.0
        oif = float(oi) if (oi is not None and math.isfinite(oi)) else 0.0
        if str(exp) == min_exp:
            all_chain_by_ep[ep].append((kf, r, bf, af, mf, df_, gf, oif))
            bucket = zero_dte_by_ep.get(ep)
            if bucket is None:
                bucket = {"P": {}, "C": {}}
                zero_dte_by_ep[ep] = bucket
            bucket[r][kf] = (bf, af, mf, df_)

    if not all_chain_by_ep:
        return None

    vix_by_ep = {
        int(r["bar_epoch"]): (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2))
        for r in raw_bars
    }
    max_chain_ep = max(all_chain_by_ep.keys())
    has_close_aligned = any((int(r["bar_epoch"]) + 60) in all_chain_by_ep for r in raw_bars[-40:])

    # Pre-compute causal 15m spot momentum and 30m VIX change across all session bars
    bars_for_lookback: list[tuple[int, int, float, float]] = []
    for r in raw_bars:
        ep = int(r["bar_epoch"])
        slice_ep = (ep + 60) if has_close_aligned else ep
        vix_v = (
            vix_by_ep.get(slice_ep, (round(float(r["vix"]), 2), 0.0))[0]
            if has_close_aligned
            else round(float(r["vix"]), 2)
        )
        dt_c = datetime.fromtimestamp(slice_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        bars_for_lookback.append((slice_ep, dt_c.hour * 60 + dt_c.minute, float(r["close"]), vix_v))
    mom_15_by_ep, vix_30_by_ep = _compute_causal_bar_lookbacks(bars_for_lookback)
    spot_1130 = _extract_causal_spot_1130(bars_for_lookback)

    last_chain_ep = -1
    snaps: list[dict[str, Any]] = []
    for r in raw_bars:
        ep = int(r["bar_epoch"])
        if has_close_aligned:
            close_ep = ep + 60
            if close_ep > max_chain_ep:
                continue
            c_ep = close_ep if close_ep in all_chain_by_ep else last_chain_ep
            if close_ep in all_chain_by_ep:
                last_chain_ep = close_ep
            vix_v, vix1d_v = vix_by_ep.get(close_ep, (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)))
            slice_ep = close_ep
        else:
            c_ep = ep if ep in all_chain_by_ep else last_chain_ep
            if ep in all_chain_by_ep:
                last_chain_ep = ep
            vix_v, vix1d_v = round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)
            slice_ep = ep

        dt_cst = datetime.fromtimestamp(slice_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        mins = dt_cst.hour * 60 + dt_cst.minute
        if mins < 852 or c_ep not in all_chain_by_ep or c_ep not in zero_dte_by_ep:
            continue

        spot = float(r["close"])
        net_gex, cw, pw, gf, em = _compute_gex_fast(all_chain_by_ep[c_ep], spot)
        snaps.append(
            {
                "ep": slice_ep,
                "mins": mins,
                "time_cst": dt_cst.strftime("%H:%M CST"),
                "spot": spot,
                "day_chg": round(spot - day_open, 2),
                "vix": vix_v,
                "vix1d": vix1d_v,
                "net_gex": net_gex,
                "cw": cw,
                "pw": pw,
                "gf": gf,
                "em": em,
                "mom_15m": mom_15_by_ep.get(slice_ep),
                "vix_chg_30m": vix_30_by_ep.get(slice_ep),
                "z_chain": zero_dte_by_ep[c_ep],
            }
        )

    if len(snaps) < 5:
        return None

    # Require full-session close (>= 14:58 CST) so half-days are cleanly excluded
    if snaps[-1]["mins"] < 898:
        return None

    result = {
        "date": date_str,
        "day_open": round(day_open, 2),
        "spot_1130": spot_1130,
        "min_exp": min_exp,
        "settle_spot": round(float(raw_bars[-1]["close"]), 2),
        "snaps": snaps,
    }
    with _DAY_CACHE_LOCK:
        _DAY_CACHE[cache_key] = result
    return result


def _side_stats(trades: list[Last30mTradeRecord]) -> Last30mSideStats:
    n = len(trades)
    if n == 0:
        return Last30mSideStats()
    wins = sum(1 for t in trades if t.is_win)
    vals = [t.limit_pnl for t in trades]
    lim_sum = sum(vals)
    nat_sum = sum(t.natural_pnl for t in trades)
    avg_cr = sum(t.credit_limit for t in trades) / n
    gp = sum(x for x in vals if x > 0)
    gl = abs(sum(x for x in vals if x < 0))
    pf = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)
    mean = lim_sum / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in vals) / max(1, n - 1)) if n > 1 else 0.0
    tstat = round(mean / (sd / math.sqrt(n)), 2) if sd > 0 else 0.0
    return Last30mSideStats(
        trades=n,
        wins=wins,
        win_rate_pct=round(100.0 * wins / n, 1),
        avg_credit_limit=round(avg_cr, 2),
        limit_pnl=round(lim_sum, 2),
        natural_pnl=round(nat_sum, 2),
        profit_factor=pf,
        t_stat=tstat,
    )


def run_last30m_backtest(
    req: Last30mBacktestRequest,
    cache_dir: Path,
) -> Last30mBacktestResponse:
    """Run vectorized/cached multi-year Last 30 Mins credit spread backtest across cached 1m sessions."""
    t_upper = req.ticker.strip().upper() or "SPX"
    if req.delta_min >= req.delta_max:
        raise ValueError("delta_min must be strictly less than delta_max.")

    from app.cache_manifest import list_cached_1m_dates_fast

    all_dates = list_cached_1m_dates_fast(cache_dir, t_upper)
    if not all_dates:
        empty_summary = Last30mBacktestSummary(
            total_days_scanned=0,
            total_trades=0,
            skipped_days=0,
            wins=0,
            losses=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            avg_credit_natural=0.0,
            total_limit_pnl=0.0,
            total_natural_pnl=0.0,
            avg_trade_limit_pnl=0.0,
            profit_factor=0.0,
            max_drawdown=0.0,
            t_stat=0.0,
            sharpe_ratio=0.0,
            green_months=0,
            total_months=0,
            max_consecutive_losses=0,
            bear_call=Last30mSideStats(),
            bull_put=Last30mSideStats(),
        )
        today_s = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        return Last30mBacktestResponse(
            ticker=t_upper,
            start_date=req.start_date or today_s,
            end_date=req.end_date or today_s,
            wing_width=req.wing_width,
            delta_min=req.delta_min,
            delta_max=req.delta_max,
            entry_time_cst=req.entry_time_cst,
            require_gex_alignment=req.require_gex_alignment,
            require_day_direction=req.require_day_direction,
            require_wall_intact=req.require_wall_intact,
            require_contango=req.require_contango,
            anchor_to_wall=req.anchor_to_wall,
            skip_month_end=req.skip_month_end,
            require_rush_guard=req.require_rush_guard,
            require_min_credit=req.require_min_credit,
            require_vix_surge_guard=req.require_vix_surge_guard,
            require_bc_midday_trend=req.require_bc_midday_trend,
            require_bc_vol_guard=req.require_bc_vol_guard,
            summary=empty_summary,
        )

    avail_start, avail_end = all_dates[0], all_dates[-1]
    start_d = (req.start_date or "").strip() or avail_start
    end_d = (req.end_date or "").strip() or avail_end
    # Validate ISO dates
    date.fromisoformat(start_d)
    date.fromisoformat(end_d)
    if start_d > end_d:
        raise ValueError("start_date must be on or before end_date.")

    target_dates = [d for d in all_dates if start_d <= d <= end_d]
    index_dir = cache_dir / ".last30m_index_v1"
    bundle_path = index_dir / f"_bundle_{t_upper}_v3.pkl"

    # Zero-stat fast bundle hydration: trust historical bundle entries directly; only stat() trailing 3 sessions
    recent_tail = set(all_dates[-3:])
    tail_mtimes: dict[str, tuple[float, int, int]] = {}
    for d_str in recent_tail:
        day_dir = cache_dir / f"{t_upper}_{d_str}_1m"
        bp = day_dir / "bars.parquet"
        cp = day_dir / "chains.parquet"
        if bp.exists() and cp.exists():
            cp_st = cp.stat()
            tail_mtimes[d_str] = (cp_st.st_mtime, bp.stat().st_mtime_ns, cp_st.st_mtime_ns)

    from app.cache_manifest import fast_pickle_dump_atomic, fast_pickle_load

    b_days: dict[str, tuple[int, int, Optional[dict[str, Any]]]] = {}
    bundle_dirty = False
    if bundle_path.exists():
        try:
            b_data = fast_pickle_load(bundle_path)
            if isinstance(b_data, dict) and b_data.get("v") == 3 and isinstance(b_data.get("days"), dict):
                b_days = b_data["days"]
            else:
                bundle_dirty = True
        except Exception:
            bundle_dirty = True
    else:
        bundle_dirty = True

    by_date_obj: dict[str, Optional[dict[str, Any]]] = {}
    dates_to_build: list[str] = []
    for ds in target_dates:
        entry = b_days.get(ds)
        if entry is not None:
            b_bp_ns, b_cp_ns, payload = entry
            if ds in tail_mtimes:
                _, bp_ns, cp_ns = tail_mtimes[ds]
                if b_bp_ns == bp_ns and b_cp_ns == cp_ns:
                    by_date_obj[ds] = payload
                    continue
            else:
                by_date_obj[ds] = payload
                continue
        dates_to_build.append(ds)

    if dates_to_build:
        bundle_dirty = True

        def _load_one(d_str: str) -> tuple[str, Optional[dict[str, Any]]]:
            return d_str, _load_cached_day_last35m(t_upper, d_str, cache_dir)

        with ThreadPoolExecutor(max_workers=6) as pool:
            built_pairs = list(pool.map(_load_one, dates_to_build))
        for ds, d_obj in built_pairs:
            by_date_obj[ds] = d_obj
            day_dir = cache_dir / f"{t_upper}_{ds}_1m"
            bp = day_dir / "bars.parquet"
            cp = day_dir / "chains.parquet"
            if bp.exists() and cp.exists():
                b_days[ds] = (bp.stat().st_mtime_ns, cp.stat().st_mtime_ns, d_obj)

    loaded_days = [by_date_obj[ds] for ds in target_dates if by_date_obj.get(ds) is not None]  # type: ignore[misc]

    # Atomically persist/refresh 1-file binary bundle only when new or modified days were built
    if bundle_dirty and b_days:
        try:
            fast_pickle_dump_atomic({"v": 3, "days": b_days}, bundle_path)
        except Exception:
            pass

    entry_mins = _parse_cst_mins(req.entry_time_cst)
    fees = round(2.0 * req.fee_per_leg, 2)

    trades: list[Last30mTradeRecord] = []
    equity_curve: list[Last30mEquityPoint] = []
    daily_lim: list[float] = []
    monthly_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})
    quarterly_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})

    cum_lim = 0.0
    cum_nat = 0.0
    peak_eq = 0.0
    max_dd = 0.0
    cur_consec_loss = 0
    max_consec_loss = 0
    ks_records: list[dict[str, Any]] = []
    ks_latched = False
    ks_reason: Optional[str] = None
    ks_at: Optional[str] = None
    ks_skipped = 0

    for d in loaded_days:
        dt_str = d["date"]
        settle = d["settle_spot"]
        mo_key = dt_str[:7]
        yr = dt_str[:4]
        q_key = f"{yr}Q{(int(dt_str[5:7]) - 1) // 3 + 1}"
        # Touch monthly/quarterly keys so zero-trade months are tracked cleanly
        _ = monthly_map[mo_key]

        matched: Optional[tuple[dict[str, Any], Last30mSpreadCandidate]] = None
        # Hard cutoff 14:33:00 CST (873m): entries strictly inside [entry_mins, min(entry_mins+2, 872)] -> 14:30–14:32 for 14:30
        hard_cutoff_mins = LAST30M_HARD_CUTOFF_SECS // 60
        max_entry_min = min(entry_mins + 2, hard_cutoff_mins - 1)
        for s in d["snaps"]:
            if entry_mins >= hard_cutoff_mins or not (entry_mins <= s["mins"] <= max_entry_min):
                continue

            sg = evaluate_strategy_h_gates(
                net_gex=s["net_gex"],
                day_chg=s["day_chg"],
                spot=s["spot"],
                call_wall=s["cw"],
                put_wall=s["pw"],
                vix=s["vix"],
                vix1d=s["vix1d"],
                session_date=dt_str,
                mom_15m_pts=s.get("mom_15m"),
                vix_chg_30m=s.get("vix_chg_30m"),
                spot_1130=d.get("spot_1130"),
                require_gex_alignment=req.require_gex_alignment,
                require_day_direction=req.require_day_direction,
                require_wall_intact=req.require_wall_intact,
                require_contango=req.require_contango,
                skip_month_end=req.skip_month_end,
                require_rush_guard=req.require_rush_guard,
                require_vix_surge_guard=req.require_vix_surge_guard,
                require_bc_midday_trend=req.require_bc_midday_trend,
                require_bc_vol_guard=req.require_bc_vol_guard,
            )
            if not sg["structural_ok"]:
                continue

            cand = pick_last30m_credit_spread(
                s["z_chain"],
                right=sg["bias_right"],
                spot=s["spot"],
                expiration=d["min_exp"],
                ticker=t_upper,
                wall_level=sg["active_wall_level"],
                wing_width=req.wing_width,
                delta_min=req.delta_min,
                delta_max=req.delta_max,
                anchor_to_wall=req.anchor_to_wall,
                fee_per_leg=req.fee_per_leg,
            )
            min_cr_req = _compute_min_limit_credit(req.wing_width, sg["bias_right"])
            if cand is not None and ((not req.require_min_credit) or (cand.credit_limit >= min_cr_req)):
                matched = (s, cand)
                break

        if matched is None:
            daily_lim.append(0.0)
            equity_curve.append(
                Last30mEquityPoint(
                    date=dt_str,
                    daily_limit_pnl=0.0,
                    cumulative_limit_pnl=round(cum_lim, 2),
                    cumulative_natural_pnl=round(cum_nat, 2),
                )
            )
            continue

        s, cand = matched
        if cand.right == "P":
            payout = max(0.0, cand.short_strike - settle) - max(0.0, cand.long_strike - settle)
        else:
            payout = max(0.0, settle - cand.short_strike) - max(0.0, settle - cand.long_strike)
        payout = round(max(0.0, payout), 2)

        lim_pnl = round((cand.credit_limit - payout) * 100.0 - fees, 2)
        nat_pnl = round((cand.credit_natural - payout) * 100.0 - fees, 2)

        if req.enforce_kill_switch and ks_latched:
            # Shadow-track hypothetical trade while halted so rolling window can auto-rearm
            ks_skipped += 1
            daily_lim.append(0.0)
            equity_curve.append(
                Last30mEquityPoint(
                    date=dt_str,
                    daily_limit_pnl=0.0,
                    cumulative_limit_pnl=round(cum_lim, 2),
                    cumulative_natural_pnl=round(cum_nat, 2),
                )
            )
            ks_records.append(
                {
                    "date": dt_str,
                    "natural_pnl": nat_pnl,
                    "is_win": nat_pnl > 0.0,
                }
            )
            ks_records = ks_records[-LAST30M_KS_WINDOW_SIZE:]
            if _evaluate_last30m_kill_switch(ks_records).status != "STAND_DOWN":
                ks_latched = False
            continue

        is_win = lim_pnl > 0.0
        is_max_loss = payout >= (cand.wing_width - 0.01)

        cum_lim = round(cum_lim + lim_pnl, 2)
        cum_nat = round(cum_nat + nat_pnl, 2)
        peak_eq = max(peak_eq, cum_lim)
        max_dd = min(max_dd, cum_lim - peak_eq)

        if is_win:
            cur_consec_loss = 0
        else:
            cur_consec_loss += 1
            max_consec_loss = max(max_consec_loss, cur_consec_loss)

        daily_lim.append(lim_pnl)
        monthly_map[mo_key]["trades"] += 1
        monthly_map[mo_key]["wins"] += 1 if is_win else 0
        monthly_map[mo_key]["lim"] += lim_pnl
        monthly_map[mo_key]["nat"] += nat_pnl

        quarterly_map[q_key]["trades"] += 1
        quarterly_map[q_key]["wins"] += 1 if is_win else 0
        quarterly_map[q_key]["lim"] += lim_pnl
        quarterly_map[q_key]["nat"] += nat_pnl

        trades.append(
            Last30mTradeRecord(
                date=dt_str,
                entry_time_cst=s["time_cst"],
                strategy=cand.strategy,
                right=cand.right,
                spot_entry=round(s["spot"], 2),
                settle_spot=settle,
                day_change_pts=s["day_chg"],
                net_gex=s["net_gex"],
                wall_level=cand.wall_level,
                wall_distance_pts=cand.wall_distance_pts,
                vix=s["vix"],
                vix1d=s["vix1d"],
                short_strike=cand.short_strike,
                long_strike=cand.long_strike,
                wing_width=cand.wing_width,
                short_delta=cand.short_delta,
                credit_mid=cand.credit_mid,
                credit_limit=cand.credit_limit,
                credit_natural=cand.credit_natural,
                payout=payout,
                limit_pnl=lim_pnl,
                natural_pnl=nat_pnl,
                cumulative_limit_pnl=cum_lim,
                is_win=is_win,
                max_loss=is_max_loss,
            )
        )
        equity_curve.append(
            Last30mEquityPoint(
                date=dt_str,
                daily_limit_pnl=lim_pnl,
                cumulative_limit_pnl=cum_lim,
                cumulative_natural_pnl=cum_nat,
                strategy=cand.strategy,
                is_win=is_win,
            )
        )
        ks_records.append(
            {
                "date": dt_str,
                "natural_pnl": nat_pnl,
                "is_win": nat_pnl > 0.0,
            }
        )
        ks_records = ks_records[-LAST30M_KS_WINDOW_SIZE:]
        if req.enforce_kill_switch and not ks_latched:
            ks_eval = _evaluate_last30m_kill_switch(ks_records)
            if ks_eval.status == "STAND_DOWN":
                ks_latched = True
                ks_reason = ks_eval.tripped_reason
                ks_at = dt_str

    n = len(trades)
    wins = sum(1 for t in trades if t.is_win)
    losses = n - wins
    lim_vals = [t.limit_pnl for t in trades]
    gp = sum(x for x in lim_vals if x > 0)
    gl = abs(sum(x for x in lim_vals if x < 0))
    pf = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)
    mean_tr = (cum_lim / n) if n > 0 else 0.0
    sd_tr = math.sqrt(sum((x - mean_tr) ** 2 for x in lim_vals) / max(1, n - 1)) if n > 1 else 0.0
    t_stat = round(mean_tr / (sd_tr / math.sqrt(n)), 2) if sd_tr > 0 else 0.0

    nd = len(daily_lim)
    md = (sum(daily_lim) / nd) if nd > 0 else 0.0
    sdd = math.sqrt(sum((x - md) ** 2 for x in daily_lim) / max(1, nd - 1)) if nd > 1 else 0.0
    sharpe = round((md / sdd) * math.sqrt(252.0), 2) if sdd > 0 else 0.0

    green_months = sum(1 for v in monthly_map.values() if v["lim"] > 0.0)
    bc_stats = _side_stats([t for t in trades if t.right == "C"])
    bp_stats = _side_stats([t for t in trades if t.right == "P"])

    summary = Last30mBacktestSummary(
        total_days_scanned=len(loaded_days),
        total_trades=n,
        skipped_days=len(loaded_days) - n,
        wins=wins,
        losses=losses,
        win_rate_pct=round(100.0 * wins / n, 1) if n > 0 else 0.0,
        avg_credit_limit=round(sum(t.credit_limit for t in trades) / n, 2) if n > 0 else 0.0,
        avg_credit_natural=round(sum(t.credit_natural for t in trades) / n, 2) if n > 0 else 0.0,
        total_limit_pnl=round(cum_lim, 2),
        total_natural_pnl=round(cum_nat, 2),
        avg_trade_limit_pnl=round(mean_tr, 2),
        profit_factor=pf,
        max_drawdown=round(max_dd, 2),
        t_stat=t_stat,
        sharpe_ratio=sharpe,
        green_months=green_months,
        total_months=len(monthly_map),
        max_consecutive_losses=max_consec_loss,
        kill_switch_skipped=ks_skipped,
        bear_call=bc_stats,
        bull_put=bp_stats,
    )

    final_ks = _evaluate_last30m_kill_switch(
        ks_records,
        latched_tripped=ks_latched if req.enforce_kill_switch else False,
        latched_reason=ks_reason if req.enforce_kill_switch else None,
        latched_at=ks_at if req.enforce_kill_switch else None,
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

    return Last30mBacktestResponse(
        ticker=t_upper,
        start_date=loaded_days[0]["date"] if loaded_days else start_d,
        end_date=loaded_days[-1]["date"] if loaded_days else end_d,
        available_start_date=avail_start,
        available_end_date=avail_end,
        wing_width=req.wing_width,
        delta_min=req.delta_min,
        delta_max=req.delta_max,
        entry_time_cst=req.entry_time_cst,
        require_gex_alignment=req.require_gex_alignment,
        require_day_direction=req.require_day_direction,
        require_wall_intact=req.require_wall_intact,
        require_contango=req.require_contango,
        anchor_to_wall=req.anchor_to_wall,
        skip_month_end=req.skip_month_end,
        require_rush_guard=req.require_rush_guard,
        require_min_credit=req.require_min_credit,
        require_vix_surge_guard=req.require_vix_surge_guard,
        require_bc_midday_trend=req.require_bc_midday_trend,
        require_bc_vol_guard=req.require_bc_vol_guard,
        enforce_kill_switch=req.enforce_kill_switch,
        kill_switch=final_ks,
        summary=summary,
        quarterly=quarterly,
        monthly=monthly,
        equity_curve=equity_curve,
        trades=list(reversed(trades)),
    )


def list_last30m_simulation_dates(
    ticker: str,
    live_ticks_dir: Path,
    cache_dir: Path,
) -> list[str]:
    """Return sorted descending list of dates available for 1-minute Last 30 Mins simulation."""
    t_upper = ticker.strip().upper() or "SPX"
    dates: set[str] = set()
    if live_ticks_dir.exists():
        prefix = f"{t_upper}_"
        suffix = "_chains.jsonl"
        for p in live_ticks_dir.glob(f"{t_upper}_*_chains.jsonl"):
            if p.name.startswith(prefix) and p.name.endswith(suffix):
                d_str = p.name[len(prefix) : -len(suffix)]
                if len(d_str) == 10 and (live_ticks_dir / f"{t_upper}_{d_str}_ticks.jsonl").exists():
                    dates.add(d_str)
    if cache_dir.exists():
        for p in cache_dir.glob(f"{t_upper}_*_1m"):
            parts = p.name.split("_")
            if len(parts) == 3 and len(parts[1]) == 10 and (p / "bars.parquet").exists() and (p / "chains.parquet").exists():
                dates.add(parts[1])
    return sorted(dates, reverse=True)


def _mark_last30m_spread_debit(
    cand: Last30mSpreadCandidate,
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    spot: float,
) -> float:
    """Estimate current 2-leg debit-to-close (limit mark) for an open credit spread."""
    side = z_chain.get(cand.right)
    if side:
        sq = side.get(cand.short_strike)
        lq = side.get(cand.long_strike)
        if sq and lq:
            sb, sa, sm, _ = sq
            lb, la, lm, _ = lq
            if sa >= sb and la >= lb:
                deb_mid = max(0.0, sm - lm)
                sp_cost = max(0.05, sa - sb) + max(0.05, la - lb)
                return round(min(cand.wing_width, max(0.0, deb_mid + 0.25 * sp_cost)), 2)

    if cand.right == "P":
        intr = max(0.0, cand.short_strike - spot) - max(0.0, cand.long_strike - spot)
    else:
        intr = max(0.0, spot - cand.short_strike) - max(0.0, spot - cand.long_strike)
    return round(min(cand.wing_width, max(0.0, intr)), 2)


def simulate_last30m_day(
    req: Last30mSimRequest,
    *,
    live_ticks_dir: Path,
    cache_dir: Path,
) -> Last30mSimResponse:
    """Build full minute-by-minute Last 30 Mins Strategy H replay frames for a single trading day."""
    if req.delta_min >= req.delta_max:
        raise ValueError("delta_min must be less than delta_max.")

    t_upper = req.ticker.strip().upper() or "SPX"
    target_date = req.date.strip()
    date.fromisoformat(target_date)

    available = list_last30m_simulation_dates(t_upper, live_ticks_dir, cache_dir)
    start_mins = _parse_cst_mins(req.start_time_cst)
    entry_mins = _parse_cst_mins(req.entry_time_cst)
    hard_cutoff_mins = LAST30M_HARD_CUTOFF_SECS // 60  # 14:33 CST hard cutoff
    end_entry_mins = min(entry_mins + 2, hard_cutoff_mins - 1)
    window_end_str = f"{end_entry_mins // 60:02d}:{end_entry_mins % 60:02d}"
    fees = round(2.0 * req.fee_per_leg, 2)
    alt_width = 5.0 if req.wing_width >= 10.0 else 10.0

    source: Last30mDataSource = "EMPTY"
    min_exp = target_date
    day_open = 0.0
    settle_spot = 0.0
    session_spot_1130: Optional[float] = None
    minute_records: list[dict[str, Any]] = []

    # 1. Prefer ThetaData 1m Parquet cache
    day_dir = cache_dir / f"{t_upper}_{target_date}_1m"
    bp = day_dir / "bars.parquet"
    cp = day_dir / "chains.parquet"
    if bp.exists() and cp.exists():
        bars_df = pl.read_parquet(bp).sort("bar_epoch")
        if not bars_df.is_empty():
            raw_bars = list(bars_df.iter_rows(named=True))
            day_open = round(float(raw_bars[0]["open"]), 2)
            settle_spot = round(float(raw_bars[-1]["close"]), 2)
            target_eps = [
                int(r["bar_epoch"])
                for r in raw_bars
                if (
                    datetime.fromtimestamp(int(r["bar_epoch"]), tz=timezone.utc).astimezone(CENTRAL_TZ).hour * 60
                    + datetime.fromtimestamp(int(r["bar_epoch"]), tz=timezone.utc).astimezone(CENTRAL_TZ).minute
                )
                >= max(505, start_mins - 2)
            ]
            ep_lo = (min(target_eps) - 60) if target_eps else int(raw_bars[0]["bar_epoch"])
            sub = (
                pl.scan_parquet(cp)
                .filter(pl.col("bar_epoch") >= ep_lo)
                .select(["bar_epoch", "expiration", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "open_interest"])
                .collect()
            )
            if not sub.is_empty():
                min_exp = str(sub.select(pl.col("expiration").min()).item())
                all_by_ep: dict[int, list[tuple[float, str, float, float, float, float, float, float]]] = defaultdict(list)
                z0_by_ep: dict[int, dict[str, dict[float, tuple[float, float, float, float]]]] = {}
                for row in sub.iter_rows():
                    cts_raw, exp, k, r_raw, bid, ask, mid, delta, gamma, oi = row
                    ep = int(cts_raw)
                    r = str(r_raw).upper()[:1]
                    if r not in ("C", "P"):
                        continue
                    kf = round(float(k), 2)
                    bf = float(bid) if (bid is not None and math.isfinite(bid)) else 0.0
                    af = float(ask) if (ask is not None and math.isfinite(ask)) else 0.0
                    mf = float(mid) if (mid is not None and math.isfinite(mid) and mid > 0.0) else 0.5 * (bf + af)
                    df_ = float(delta) if (delta is not None and math.isfinite(delta)) else 0.0
                    gf = float(gamma) if (gamma is not None and math.isfinite(gamma)) else 0.0
                    oif = float(oi) if (oi is not None and math.isfinite(oi)) else 0.0
                    all_by_ep[ep].append((kf, r, bf, af, mf, df_, gf, oif))
                    if str(exp) == min_exp:
                        bkt = z0_by_ep.setdefault(ep, {"C": {}, "P": {}})
                        bkt[r][kf] = (bf, af, mf, df_)
                if all_by_ep:
                    source = "THETADATA_CACHE"
                    vix_by_ep = {
                        int(r["bar_epoch"]): (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2))
                        for r in raw_bars
                    }
                    max_c_ep = max(all_by_ep.keys())
                    probe = raw_bars[-40:]
                    has_close_aligned = (
                        len(probe) >= 5
                        and sum(1 for r in probe if (int(r["bar_epoch"]) + 60) in all_by_ep) >= max(3, len(probe) // 2)
                    )
                    bars_for_lb: list[tuple[int, int, float, float]] = []
                    for r in raw_bars:
                        ep = int(r["bar_epoch"])
                        s_ep = (ep + 60) if has_close_aligned else ep
                        vv = (
                            vix_by_ep.get(s_ep, (round(float(r["vix"]), 2), 0.0))[0]
                            if has_close_aligned
                            else round(float(r["vix"]), 2)
                        )
                        dc = datetime.fromtimestamp(s_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                        bars_for_lb.append((s_ep, dc.hour * 60 + dc.minute, float(r["close"]), vv))
                    mom_15_by_ep, vix_30_by_ep = _compute_causal_bar_lookbacks(bars_for_lb)
                    session_spot_1130 = _extract_causal_spot_1130(bars_for_lb)

                    last_c_ep = -1
                    for r in raw_bars:
                        ep = int(r["bar_epoch"])
                        if has_close_aligned:
                            slice_ep = ep + 60
                            if slice_ep > max_c_ep:
                                continue
                            c_ep = slice_ep if slice_ep in all_by_ep else last_c_ep
                            if slice_ep in all_by_ep:
                                last_c_ep = slice_ep
                            vix_v, vix1d_v = vix_by_ep.get(slice_ep, (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)))
                        else:
                            slice_ep = ep
                            c_ep = ep if ep in all_by_ep else last_c_ep
                            if ep in all_by_ep:
                                last_c_ep = ep
                            vix_v, vix1d_v = round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)
                        dt_cst = datetime.fromtimestamp(slice_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                        mins = dt_cst.hour * 60 + dt_cst.minute
                        if mins < start_mins or c_ep not in all_by_ep or c_ep not in z0_by_ep:
                            continue
                        spot = round(float(r["close"]), 2)
                        net_gex, cw, pw, gf, em = _compute_gex_fast(all_by_ep[c_ep], spot)
                        minute_records.append(
                            {
                                "ep": slice_ep,
                                "mins": mins,
                                "time_cst": dt_cst.strftime("%H:%M CST"),
                                "spot": spot,
                                "vix": vix_v,
                                "vix1d": vix1d_v,
                                "net_gex": net_gex,
                                "cw": cw,
                                "pw": pw,
                                "gf": gf,
                                "em": em,
                                "mom_15m": mom_15_by_ep.get(slice_ep),
                                "vix_chg_30m": vix_30_by_ep.get(slice_ep),
                                "z_chain": z0_by_ep[c_ep],
                            }
                        )

    # 2. Fallback to Recorded Live Ticks
    if not minute_records:
        t_file = live_ticks_dir / f"{t_upper}_{target_date}_ticks.jsonl"
        c_file = live_ticks_dir / f"{t_upper}_{target_date}_chains.jsonl"
        if t_file.exists() and c_file.exists():
            tick_by_min: dict[int, tuple[float, float, float]] = {}
            first_spot = 0.0
            last_spot = 0.0
            with t_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        sp = float(obj["spot"])
                        if first_spot <= 0.0 and sp > 0.0:
                            first_spot = sp
                        last_spot = sp
                        m_ep = (int(obj["epoch"]) // 60) * 60
                        tick_by_min[m_ep] = (sp, float(obj["vix"]), float(obj["vix1d"]))
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue
            day_open = round(first_spot, 2)
            settle_spot = round(last_spot, 2)
            seen_ep: set[int] = set()
            raw_mins: list[tuple[int, list[dict]]] = []
            with c_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        m_ep = int(obj["min_epoch"])
                        rows = obj.get("rows")
                        if m_ep in tick_by_min and isinstance(rows, list) and rows:
                            raw_mins.append((m_ep, rows))
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue
            raw_mins.sort(key=lambda x: x[0])
            tick_lb_rows: list[tuple[int, int, float, float]] = []
            for ep_k in sorted(tick_by_min.keys()):
                sp_k, vx_k, _ = tick_by_min[ep_k]
                dc = datetime.fromtimestamp(ep_k, tz=timezone.utc).astimezone(CENTRAL_TZ)
                tick_lb_rows.append((ep_k, dc.hour * 60 + dc.minute, sp_k, vx_k))
            rec_mom_15_by_ep, rec_vix_30_by_ep = _compute_causal_bar_lookbacks(tick_lb_rows)
            session_spot_1130 = _extract_causal_spot_1130(tick_lb_rows)

            for m_ep, rows in raw_mins:
                if m_ep in seen_ep:
                    continue
                seen_ep.add(m_ep)
                dt_cst = datetime.fromtimestamp(m_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                mins = dt_cst.hour * 60 + dt_cst.minute
                if mins < start_mins:
                    continue
                spot, vix_v, vix1d_v = tick_by_min[m_ep]
                cdf = pl.DataFrame(rows)
                gex = compute_gex_metrics(cdf, spot, profile_window=1)
                exp_s, z_ch = _extract_0dte_chain_dict(cdf)
                if exp_s:
                    min_exp = exp_s
                minute_records.append(
                    {
                        "ep": m_ep,
                        "mins": mins,
                        "time_cst": dt_cst.strftime("%H:%M CST"),
                        "spot": round(spot, 2),
                        "vix": round(vix_v, 2),
                        "vix1d": round(vix1d_v, 2),
                        "net_gex": gex.net_gex,
                        "cw": gex.call_wall,
                        "pw": gex.put_wall,
                        "gf": gex.gamma_flip,
                        "em": gex.expected_move,
                        "mom_15m": rec_mom_15_by_ep.get(m_ep),
                        "vix_chg_30m": rec_vix_30_by_ep.get(m_ep),
                        "z_chain": z_ch,
                    }
                )
            if minute_records:
                source = "RECORDED_LIVE"

    if not minute_records:
        raise LookupError(
            f"No cached 1m or recorded live data found for {t_upper} on {target_date}. "
            f"Choose one of the {len(available)} available trading dates."
        )

    if day_open <= 0.0:
        day_open = minute_records[0]["spot"]
    if settle_spot <= 0.0:
        settle_spot = minute_records[-1]["spot"]

    # Walk chronologically minute-by-minute, locking Strategy H credit spread & tracking live MTM P&L
    frames: list[Last30mSimFrame] = []
    entry_frame_idx: Optional[int] = None
    active_ticket: Optional[Last30mSpreadCandidate] = None
    active_alt: Optional[Last30mSpreadCandidate] = None
    entry_time_actual = ""
    entry_spot_actual = 0.0
    peak_pnl = -1e18
    trough_pnl = 1e18
    final_lim_pnl: Optional[float] = None
    final_nat_pnl: Optional[float] = None

    total_bars = len(minute_records)
    for idx, rec in enumerate(minute_records):
        cur_mins = rec["mins"]
        minutes_to_entry = entry_mins - cur_mins
        spot = rec["spot"]
        net_gex = rec["net_gex"]
        cw = rec["cw"]
        pw = rec["pw"]
        vix_v = rec["vix"]
        vix1d_v = rec["vix1d"]
        day_chg = round(spot - day_open, 2)
        day_chg_pct = round((day_chg / day_open) * 100.0, 2) if day_open > 0 else 0.0
        sg = evaluate_strategy_h_gates(
            net_gex=net_gex,
            day_chg=day_chg,
            spot=spot,
            call_wall=cw,
            put_wall=pw,
            vix=vix_v,
            vix1d=vix1d_v,
            session_date=target_date,
            mom_15m_pts=rec.get("mom_15m"),
            vix_chg_30m=rec.get("vix_chg_30m"),
            spot_1130=(session_spot_1130 if cur_mins >= LAST30M_MIDDAY_ANCHOR_MINS else None),
            require_gex_alignment=req.require_gex_alignment,
            require_day_direction=req.require_day_direction,
            require_wall_intact=req.require_wall_intact,
            require_contango=req.require_contango,
            skip_month_end=req.skip_month_end,
            require_rush_guard=req.require_rush_guard,
            require_vix_surge_guard=req.require_vix_surge_guard,
            require_bc_midday_trend=req.require_bc_midday_trend,
            require_bc_vol_guard=req.require_bc_vol_guard,
        )
        pos_gex = sg["pos_gex"]
        flat_gex = sg["flat_gex"]
        is_cont = sg["is_contango"]
        in_window = (entry_mins < hard_cutoff_mins) and (entry_mins <= cur_mins <= end_entry_mins)
        bias_right = sg["bias_right"]
        bias_strategy = sg["bias_strategy"]
        active_wall_name = sg["active_wall_name"]
        active_wall_level = sg["active_wall_level"]
        active_wall_dist = sg["active_wall_dist"]
        active_wall_intact = sg["active_wall_intact"]

        # Gate 1: Clock
        if in_window:
            g_clock = Last30mGateItem(
                key="clock",
                label="Entry Window",
                status="PASS",
                value=rec["time_cst"],
                detail=f"Inside {req.entry_time_cst}–{window_end_str} CST execution window (hard cutoff 14:33 CST).",
            )
        elif cur_mins < entry_mins:
            g_clock = Last30mGateItem(
                key="clock",
                label="Entry Window",
                status="WAIT",
                value=f"T-{minutes_to_entry}m ({rec['time_cst']})",
                detail=f"Target entry opens at {req.entry_time_cst} CST (hard cutoff 14:33 CST; hold to 15:00 CST settlement).",
            )
        else:
            g_clock = Last30mGateItem(
                key="clock",
                label="Entry Window",
                status="INFO",
                value=rec["time_cst"],
                detail=(
                    f"Entered at {entry_time_actual} — monitoring position into 15:00 CST settlement."
                    if active_ticket is not None
                    else f"Past {window_end_str} CST prime entry window (hard cutoff 14:33 CST) — no entry taken today."
                ),
            )

        # Gate 2: Dealer GEX Regime
        gex_ok = sg["gex_ok"]
        g_gex = Last30mGateItem(
            key="gex",
            label="Dealer GEX Regime",
            status="PASS" if gex_ok else "FAIL",
            value="FLAT ($0)" if flat_gex else f"{'POS GEX' if pos_gex else 'NEG GEX'} ({_fmt_gex(net_gex)})",
            detail=(
                "Net GEX is flat ($0) — Strategy H requires non-zero POS or NEG GEX alignment."
                if flat_gex
                else (
                    "Positive Gamma favors Bear Call Spread fade into close."
                    if pos_gex
                    else "Negative Gamma favors Bull Put Spread short-cover bounce into close."
                )
            ),
        )

        # Gate 3: Day Direction Confirmation
        day_dir_ok = sg["day_dir_ok"]
        g_day = Last30mGateItem(
            key="day_direction",
            label="EOD Mean-Reversion Confirm",
            status="PASS" if day_dir_ok else "FAIL",
            value=f"{day_chg:+.1f} pts ({day_chg_pct:+.2f}%)",
            detail=(
                "Net GEX is flat ($0) — cannot confirm directional alignment."
                if flat_gex and req.require_gex_alignment
                else "Up Day confirms POS_GEX Bear Call fade (historically 58.6% red close)."
                if (bias_right == "C" and day_dir_ok)
                else "Down Day confirms NEG_GEX Bull Put bounce (historically 59.1% green close)."
                if (bias_right == "P" and day_dir_ok)
                else f"GEX ({'POS' if pos_gex else 'NEG'}) disagrees with day move ({day_chg:+.1f} pts) — Strategy H stands down."
            ),
        )

        # Gate 4: Wall Intact
        wall_ok = sg["wall_ok"]
        wall_lbl = "Call Wall" if bias_right == "C" else "Put Wall"
        g_wall = Last30mGateItem(
            key="wall_intact",
            label=f"{wall_lbl} Intact",
            status="PASS" if wall_ok else "FAIL",
            value=f"{active_wall_level:.1f} ({active_wall_dist:+.1f} pts)",
            detail=(
                f"Spot ({spot:.2f}) has NOT breached {wall_lbl} ({active_wall_level:.1f}) — {active_wall_dist:.1f} pts buffer."
                if active_wall_intact
                else f"BROKEN WALL: Spot ({spot:.2f}) already breached {wall_lbl} ({active_wall_level:.1f}) — high tail-acceleration risk."
            ),
        )

        # Gate 5: Contango
        contango_ok = sg["contango_ok"]
        g_vol = Last30mGateItem(
            key="volatility",
            label="Volatility Term Structure",
            status="PASS" if contango_ok else "FAIL",
            value=f"VIX1D {vix1d_v:.2f} vs VIX {vix_v:.2f}",
            detail=(
                "Contango (VIX1D < VIX) — optimal late-day credit regime."
                if is_cont
                else (
                    "Backwardation (VIX1D ≥ VIX) — blocked by Contango filter."
                    if req.require_contango
                    else "Backwardation (VIX1D ≥ VIX) — advisory only (Contango filter off)."
                )
            ),
        )

        live_cand = pick_last30m_credit_spread(
            rec["z_chain"],
            right=bias_right,
            spot=spot,
            expiration=min_exp,
            ticker=t_upper,
            wall_level=active_wall_level,
            wing_width=req.wing_width,
            delta_min=req.delta_min,
            delta_max=req.delta_max,
            anchor_to_wall=req.anchor_to_wall,
            fee_per_leg=req.fee_per_leg,
        )
        live_alt = pick_last30m_credit_spread(
            rec["z_chain"],
            right=bias_right,
            spot=spot,
            expiration=min_exp,
            ticker=t_upper,
            wall_level=active_wall_level,
            wing_width=alt_width,
            delta_min=req.delta_min,
            delta_max=req.delta_max,
            anchor_to_wall=req.anchor_to_wall,
            fee_per_leg=req.fee_per_leg,
        )

        shown_cand = active_ticket if active_ticket is not None else live_cand
        shown_alt = active_alt if active_ticket is not None else live_alt
        min_cr_req = _compute_min_limit_credit(req.wing_width, bias_right)
        shown_min_cr_req = _compute_min_limit_credit(
            req.wing_width, shown_cand.right if shown_cand is not None else bias_right
        )
        live_min_cr_ok = (live_cand is not None) and ((not req.require_min_credit) or (live_cand.credit_limit >= min_cr_req))
        shown_min_cr_ok = (shown_cand is not None) and ((not req.require_min_credit) or (shown_cand.credit_limit >= shown_min_cr_req))
        spread_ok = (shown_cand is not None) and shown_min_cr_ok

        g_spread = Last30mGateItem(
            key="spread",
            label=f"{int(req.wing_width)}-Wide {int(req.delta_min*100)}–{int(req.delta_max*100)}Δ Credit (≥ ${shown_min_cr_req:.2f})",
            status="PASS" if spread_ok else "FAIL",
            value=(
                f"${shown_cand.credit_limit:.2f} Lim / ${shown_cand.credit_natural:.2f} Nat"
                if shown_cand is not None
                else "No liquid spread"
            ),
            detail=(
                f"{shown_cand.short_strike:.0f}/{shown_cand.long_strike:.0f}{shown_cand.right} "
                f"(Δ {abs(shown_cand.short_delta):.2f}, RoR {shown_cand.return_on_risk_pct:.1f}%)"
                if (shown_cand is not None and shown_min_cr_ok)
                else (
                    f"THIN CREDIT: ${shown_cand.credit_limit:.2f} Lim < ${shown_min_cr_req:.2f} floor on {shown_cand.short_strike:.0f}/{shown_cand.long_strike:.0f}{shown_cand.right} — stands down."
                    if shown_cand is not None
                    else f"No liquid {int(req.wing_width)}-wide {bias_right} spread found in {int(req.delta_min*100)}–{int(req.delta_max*100)}Δ band."
                )
            ),
        )

        g_me, g_rush, g_vix_surge, g_bc_midday, g_bc_vol = _build_pack_g_plus_gate_items(
            sg=sg,
            skip_month_end=req.skip_month_end,
            require_rush_guard=req.require_rush_guard,
            require_vix_surge_guard=req.require_vix_surge_guard,
            require_bc_midday_trend=req.require_bc_midday_trend,
            require_bc_vol_guard=req.require_bc_vol_guard,
        )

        gates = [g_clock, g_gex, g_day, g_wall, g_me, g_rush, g_vix_surge, g_bc_midday, g_bc_vol, g_spread]
        if req.require_contango:
            gates.insert(4, g_vol)
        setup_valid = sg["structural_ok"] and live_min_cr_ok

        # Trigger simulated fill on the FIRST qualifying bar inside the entry window
        if active_ticket is None and in_window and setup_valid and live_cand is not None:
            active_ticket = live_cand
            active_alt = live_alt
            entry_frame_idx = idx
            entry_time_actual = rec["time_cst"]
            entry_spot_actual = spot
            shown_cand = active_ticket
            shown_alt = active_alt

        # Readiness copy
        is_last_bar = idx == (total_bars - 1) or cur_mins >= 900
        readiness: Last30mReadinessState
        if active_ticket is not None:
            strat_lbl = "BEAR CALL SPREAD" if active_ticket.right == "C" else "BULL PUT SPREAD"
            if idx == entry_frame_idx or in_window:
                readiness = "ACTIONABLE"
                headline = f"ACTIONABLE — Filled {strat_lbl}"
                subheadline = (
                    f"Filled at {entry_time_actual} (SPX {entry_spot_actual:.2f}) @ ${active_ticket.credit_limit:.2f} Lim. "
                    "Holding to 15:00 CST European cash settlement."
                )
            elif is_last_bar:
                readiness = "POST_WINDOW"
                headline = f"15:00 CST CASH SETTLED — SPX {settle_spot:.2f}"
                subheadline = f"Entered {entry_time_actual} @ ${active_ticket.credit_limit:.2f} Lim • Settled at SPX {settle_spot:.2f}."
            else:
                readiness = "ACTIONABLE"
                headline = f"POSITION OPEN — Holding {strat_lbl} to 15:00 CST"
                subheadline = f"Entered {entry_time_actual} @ ${active_ticket.credit_limit:.2f} Lim • Short Strike {active_ticket.short_strike:.0f}{active_ticket.right}."
        elif not setup_valid:
            readiness = "STAND_DOWN"
            reasons = [
                g.label
                for g in (g_gex, g_day, g_wall, g_vol, g_me, g_rush, g_vix_surge, g_bc_midday, g_bc_vol, g_spread)
                if g.status == "FAIL"
            ]
            headline = "STAND DOWN — No Qualified Setup"
            subheadline = f"Blocked by: {', '.join(reasons)}."
        elif cur_mins < entry_mins:
            readiness = "READY_BEFORE_WINDOW"
            strat_lbl = "Bear Call Spread" if bias_right == "C" else "Bull Put Spread"
            headline = f"ARMED FOR {req.entry_time_cst} CST — {strat_lbl}"
            subheadline = f"All structural gates currently PASS (T-{minutes_to_entry}m). Monitor {wall_lbl} ({active_wall_level:.1f}) until {req.entry_time_cst} CST."
        else:
            readiness = "POST_WINDOW"
            headline = f"POST-WINDOW — No Entry Triggered ({req.entry_time_cst} CST)"
            subheadline = "Entry window closed without all Strategy H gates aligning."

        # Position mark-to-market / 15:00 settlement
        pos_state: Optional[Last30mSimPositionState] = None
        if active_ticket is not None:
            if is_last_bar:
                if active_ticket.right == "C":
                    payout = max(0.0, settle_spot - active_ticket.short_strike) - max(0.0, settle_spot - active_ticket.long_strike)
                else:
                    payout = max(0.0, active_ticket.short_strike - settle_spot) - max(0.0, active_ticket.long_strike - settle_spot)
                payout = round(max(0.0, payout), 2)
                s_lim = round((active_ticket.credit_limit - payout) * 100.0 - fees, 2)
                s_nat = round((active_ticket.credit_natural - payout) * 100.0 - fees, 2)
                final_lim_pnl = s_lim
                final_nat_pnl = s_nat
                cur_deb = payout
                unrl = s_lim
            else:
                cur_deb = _mark_last30m_spread_debit(active_ticket, rec["z_chain"], spot)
                unrl = round((active_ticket.credit_limit - cur_deb) * 100.0 - fees, 2)
                payout = None
                s_lim = None
                s_nat = None

            peak_pnl = max(peak_pnl, unrl)
            trough_pnl = min(trough_pnl, unrl)
            if active_ticket.right == "C":
                cushion = round(active_ticket.short_strike - spot, 2)
                dist_be = round(active_ticket.breakeven - spot, 2)
                wall_ok_now = spot <= cw if cw > 0 else True
            else:
                cushion = round(spot - active_ticket.short_strike, 2)
                dist_be = round(spot - active_ticket.breakeven, 2)
                wall_ok_now = spot >= pw if pw > 0 else True
            in_zone = dist_be >= 0.0
            max_prof = max(1.0, active_ticket.net_credit_contract)
            pos_state = Last30mSimPositionState(
                status="SETTLED" if is_last_bar else "OPEN",
                entry_time_cst=entry_time_actual,
                entry_spot=round(entry_spot_actual, 2),
                ticket=active_ticket,
                current_mark_debit=cur_deb,
                unrealized_pnl=unrl,
                unrealized_pnl_pct_of_max=round((unrl / max_prof) * 100.0, 1),
                peak_unrealized_pnl=round(peak_pnl, 2),
                trough_unrealized_pnl=round(trough_pnl, 2),
                short_strike_cushion_pts=cushion,
                in_profit_zone=in_zone,
                dist_to_be_pts=dist_be,
                wall_intact_now=wall_ok_now,
                settled_spot=settle_spot if is_last_bar else None,
                settled_payout=payout,
                settled_limit_pnl=s_lim,
                settled_natural_pnl=s_nat,
            )

        frames.append(
            Last30mSimFrame(
                bar_index=idx,
                time_epoch=rec["ep"],
                time_cst=rec["time_cst"],
                readiness=readiness,
                headline=headline,
                subheadline=subheadline,
                minutes_to_entry=minutes_to_entry,
                spot=spot,
                day_open=day_open,
                day_change_pts=day_chg,
                day_change_pct=day_chg_pct,
                net_gex=net_gex,
                call_wall=cw,
                put_wall=pw,
                gamma_flip=rec["gf"],
                expected_move=rec["em"],
                vix=vix_v,
                vix1d=vix1d_v,
                is_contango=is_cont,
                active_wall_name=active_wall_name,
                active_wall_level=active_wall_level,
                active_wall_distance_pts=active_wall_dist,
                active_wall_intact=active_wall_intact,
                bias_strategy=bias_strategy,
                is_month_end=bool(sg["is_month_end"]),
                rush_15m_pts=sg["rush_15m_pts"],
                vix_chg_30m=sg["vix_chg_30m"],
                bc_midday_ret_pct=sg["bc_midday_ret_pct"],
                vix_ratio=sg["vix_ratio"],
                gates=gates,
                recommendation=shown_cand,
                alt_width_recommendation=shown_alt,
                position=pos_state,
            )
        )

    return Last30mSimResponse(
        ticker=t_upper,
        date=target_date,
        source=source,
        available_dates=available,
        wing_width=req.wing_width,
        delta_min=req.delta_min,
        delta_max=req.delta_max,
        entry_time_cst=req.entry_time_cst,
        start_time_cst=req.start_time_cst,
        require_gex_alignment=req.require_gex_alignment,
        require_day_direction=req.require_day_direction,
        require_wall_intact=req.require_wall_intact,
        require_contango=req.require_contango,
        anchor_to_wall=req.anchor_to_wall,
        skip_month_end=req.skip_month_end,
        require_rush_guard=req.require_rush_guard,
        require_min_credit=req.require_min_credit,
        require_vix_surge_guard=req.require_vix_surge_guard,
        require_bc_midday_trend=req.require_bc_midday_trend,
        require_bc_vol_guard=req.require_bc_vol_guard,
        day_open=day_open,
        total_frames=len(frames),
        entry_frame_index=entry_frame_idx,
        triggered=active_ticket is not None,
        settle_spot=settle_spot,
        final_limit_pnl=final_lim_pnl,
        final_natural_pnl=final_nat_pnl,
        frames=frames,
    )
