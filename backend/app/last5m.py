"""Last 5 Mins — Dedicated 14:56 CST d-Quote Follow Credit Spread Live, Simulated & Historical Engine.

Empirical 5-year (2022–2026, 1,203 SPX sessions) discovery:
- When the 14:55 CST NYSE d-Quote imbalance bar moves >= ±2.0 pts, SPX refuses to snap back 75%–95.5% of the time
  across the final 4 minutes (14:56:00 → 15:00:00 CST European cash settlement).
- Default structure (Option A · Triple-Conflict Guard): 10-Wide +5pt OTM Credit Spread, automatically stepping
  out to +10pt OTM on Triple-Conflict Short-Gamma Reversals (REVERSAL + Opposes 08:30→14:54 Day Trend + Net GEX < 0,
  min limit credit >= $0.20, CBOE $0.05 minimum protective-wing ask).
  5-Year Parity: 200 trades (95.5% WR, 9L), +$9,272 Limit / +$8,447 Natural, PF 6.92, t = +7.43, Max DD $600, 5/5 Green Years.
- Alternate reference structure shown on Live ticket: 10-Wide OTM0 (floor5/ceil5) — 274 trades (79.9% WR),
  +$11,561 Limit / +$9,998 Natural, PF 1.86, t = +3.90, 5/5 Green Years.

Strictly Polars + Python stdlib (zero pandas).
"""

from __future__ import annotations

import json
import math
import pickle
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.last30m import DEFAULT_FEE_PER_LEG, _extract_0dte_chain_dict
from app.models import (
    AlertEvent,
    Last5mAltSpread,
    Last5mBacktestRequest,
    Last5mBacktestResponse,
    Last5mBacktestSummary,
    Last5mDquoteType,
    Last5mKillSwitchState,
    Last5mLiveResponse,
    Last5mSignal,
    Last5mSimFrame,
    Last5mSimPositionState,
    Last5mSimRequest,
    Last5mSimResponse,
    Last5mTradeRecord,
    Last5mTriggeredAlert,
    Last5mTripleConflictMode,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    Last30mSideStats,
    RawMarketSnapshot,
)
from app.predicted_close import (
    _ceil5,
    _fk,
    _floor5,
    is_month_end_trading_day,
    list_predicted_close_dates,
)
from app.quant_engine import compute_gex_metrics

CENTRAL_TZ = ZoneInfo("America/Chicago")

LAST5M_MOC_BASE_MINS = 14 * 60 + 49       # 14:49 CST (MOC anchor for ACCEL / REVERSAL / FRESH classification)
LAST5M_PRE_DQUOTE_MINS = 14 * 60 + 54     # 14:54 CST (close of 14:54 / pre-d-Quote spot)
LAST5M_BAR55_MINS = 14 * 60 + 55          # 14:55 CST (NYSE d-Quote impulse minute)
LAST5M_TRIGGER_MINS = 14 * 60 + 56        # 14:56 CST (strictly causal post-14:55 entry)
LAST5M_TRIGGER_SECS = 14 * 3600 + 56 * 60 # 14:56:00 CST
LAST5M_CUTOFF_SECS = 14 * 3600 + 58 * 60  # 14:58:00 CST (2-minute live entry window: 14:56–14:57)
LAST5M_SIM_START_MINS = 14 * 60 + 45      # 14:45 CST (15-minute closing replay window)

LAST5M_BAR55_THRESHOLD = 2.0
LAST5M_DEFAULT_WING_WIDTH = 10.0
LAST5M_DEFAULT_OTM_CUSHION = 5.0
LAST5M_TRIPLE_CONFLICT_OTM_CUSHION = 10.0
LAST5M_DEFAULT_TRIPLE_CONFLICT_MODE: Last5mTripleConflictMode = "STEP_OUT_10PT"
LAST5M_DEFAULT_MIN_CREDIT = 0.20
LAST5M_SL_MULT = 3.0
LAST5M_MOC_CLASSIFY_PTS = 2.5

LAST5M_INDEX_DIRNAME = ".last5m_index_v2"
_L5_CACHE_LOCK = threading.Lock()
_L5_DAY_INDEX_MEM: dict[str, dict[str, tuple[int, dict[str, Any]]]] = {}

# Tight Rolling 10-Trade Edge-Decay Kill Switch (< -$500 Natural OR < 70% WR, min 4 trades)
LAST5M_KS_WINDOW_SIZE = 10
LAST5M_KS_MIN_TRADES = 4
LAST5M_KS_MIN_PNL = -500.0
LAST5M_KS_MIN_WR = 70.0


def _evaluate_last5m_kill_switch(
    records: list[dict[str, Any]],
    latched_tripped: bool = False,
    latched_reason: Optional[str] = None,
    latched_at: Optional[str] = None,
    updated_at: Optional[str] = None,
) -> Last5mKillSwitchState:
    win_recs = records[-LAST5M_KS_WINDOW_SIZE:]
    n = len(win_recs)
    roll_pnl = round(sum(float(r.get("natural_pnl", 0.0)) for r in win_recs), 2)
    wins = sum(1 for r in win_recs if bool(r.get("is_win", False)))
    roll_wr = round((wins / n) * 100.0, 1) if n > 0 else 0.0
    last_d = str(win_recs[-1].get("date")) if n > 0 and win_recs[-1].get("date") else None

    breaches: list[str] = []
    if n >= LAST5M_KS_MIN_TRADES:
        if roll_pnl < LAST5M_KS_MIN_PNL:
            breaches.append(f"Rolling {n}t Nat PnL ${roll_pnl:+,.0f} < -${abs(LAST5M_KS_MIN_PNL):,.0f}")
        if roll_wr < LAST5M_KS_MIN_WR:
            breaches.append(f"Rolling {n}t WR {roll_wr:.1f}% < {LAST5M_KS_MIN_WR:.0f}%")

    tripped = bool(breaches) or latched_tripped
    reason = " · ".join(breaches) if breaches else latched_reason
    return Last5mKillSwitchState(
        status="STAND_DOWN" if tripped else "ARMED",
        window_size=LAST5M_KS_WINDOW_SIZE,
        min_trades_to_trip=LAST5M_KS_MIN_TRADES,
        trades_in_window=n,
        rolling_natural_pnl=roll_pnl,
        rolling_win_rate_pct=roll_wr,
        min_pnl_threshold_usd=LAST5M_KS_MIN_PNL,
        min_wr_threshold_pct=LAST5M_KS_MIN_WR,
        tripped_reason=reason if tripped else None,
        tripped_at=latched_at if tripped else None,
        last_trade_date=last_d,
        updated_at=updated_at,
    )


class Last5mKillSwitchManager:
    """Thread-safe, JSON-persisted Rolling 10-Trade Edge-Decay Kill Switch for Last 5 Mins d-Quote."""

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

        raw = safe_read_json(self._path, context="Last5mKillSwitchManager")
        if isinstance(raw, dict):
            recs = raw.get("records")
            if isinstance(recs, list):
                self._records = recs[-LAST5M_KS_WINDOW_SIZE:]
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
                "records": self._records[-LAST5M_KS_WINDOW_SIZE:],
                "latched_tripped": self._latched_tripped,
                "latched_reason": self._latched_reason,
                "latched_at": self._latched_at,
                "updated_at": self._updated_at,
                "rearm_watermark_date": self._rearm_watermark_date,
            }
            atomic_write_json(self._path, payload)
        except Exception:
            pass

    def get_state(self) -> Last5mKillSwitchState:
        with self._lock:
            return _evaluate_last5m_kill_switch(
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
    ) -> Last5mKillSwitchState:
        with self._lock:
            self._records = [r for r in self._records if r.get("date") != trade_date]
            self._records.append(
                {
                    "date": trade_date,
                    "natural_pnl": round(float(natural_pnl), 2),
                    "is_win": bool(natural_pnl > 0.0) if is_win is None else bool(is_win),
                }
            )
            self._records = self._records[-LAST5M_KS_WINDOW_SIZE:]
            now_iso = datetime.now(timezone.utc).isoformat()
            self._updated_at = now_iso
            st = _evaluate_last5m_kill_switch(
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
            return _evaluate_last5m_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )

    def rehydrate_from_backtest(self, cache_dir: Path, ticker: str = "SPX") -> Last5mKillSwitchState:
        try:
            bt = run_last5m_backtest(
                Last5mBacktestRequest(ticker=ticker, enforce_kill_switch=False),
                cache_dir=cache_dir,
            )
        except Exception:
            return self.get_state()
        chrono = list(reversed(bt.trades))[-LAST5M_KS_WINDOW_SIZE:]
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
            st = _evaluate_last5m_kill_switch(self._records, latched_tripped=False, updated_at=now_iso)
            self._latched_tripped = st.status == "STAND_DOWN"
            self._latched_reason = st.tripped_reason
            self._latched_at = now_iso if self._latched_tripped else None
            self._save_locked()
            return _evaluate_last5m_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )

    def rearm(self) -> Last5mKillSwitchState:
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()
        today_cst = now_utc.astimezone(CENTRAL_TZ).date().isoformat()
        with self._lock:
            max_rec = max((str(r.get("date") or "")[:10] for r in self._records), default="")
            self._rearm_watermark_date = max(self._rearm_watermark_date or "", max_rec, today_cst)
            self._latched_tripped = False
            self._latched_reason = None
            self._latched_at = None
            st = _evaluate_last5m_kill_switch(self._records, updated_at=now_iso)
            if st.status == "STAND_DOWN":
                self._records = []
            self._updated_at = now_iso
            self._save_locked()
            return _evaluate_last5m_kill_switch(self._records, updated_at=self._updated_at)

    def set_manual_override(self, stand_down: bool, reason: Optional[str] = None) -> Last5mKillSwitchState:
        with self._lock:
            now_iso = datetime.now(timezone.utc).isoformat()
            self._latched_tripped = bool(stand_down)
            self._latched_reason = (reason or "Manual operator STAND_DOWN") if stand_down else None
            self._latched_at = now_iso if stand_down else None
            self._updated_at = now_iso
            self._save_locked()
            return _evaluate_last5m_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )


def classify_dquote_type(moc_pre_pts: Optional[float], bar55_pts: float) -> Last5mDquoteType:
    """Classify the 14:55 d-Quote relative to the 14:49→14:54 MOC wave."""
    if moc_pre_pts is None or abs(moc_pre_pts) < LAST5M_MOC_CLASSIFY_PTS:
        return "FRESH"
    if moc_pre_pts * bar55_pts > 0.0:
        return "ACCEL"
    return "REVERSAL"


def is_triple_conflict_reversal(
    *,
    dquote_type: Optional[Last5mDquoteType],
    bar55_pts: Optional[float],
    spot_1454: Optional[float],
    day_open: Optional[float],
    net_gex: Optional[float],
) -> bool:
    """Detect the Triple-Conflict Short-Gamma Reversal trap (strictly causal at 14:56:00).

    True when ALL 3 scale-invariant conditions hold:
      1. dquote_type == "REVERSAL" (14:55 d-Quote opposes the 14:49→14:54 MOC wave)
      2. (spot_1454 - day_open) * bar55_pts < 0 (14:55 d-Quote also opposes the 08:30→14:54 full-day trend)
      3. net_gex < 0 (dealers are Short Gamma and amplify snapbacks back into the dominant trend)
    """
    if (
        dquote_type != "REVERSAL"
        or bar55_pts is None
        or spot_1454 is None
        or day_open is None
        or day_open <= 0.0
        or net_gex is None
    ):
        return False
    day_ret = spot_1454 - day_open
    return (day_ret * bar55_pts < 0.0) and (net_gex < 0.0)


def price_last5m_credit_spread(
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    *,
    is_bull: bool,
    spot_1456: float,
    expiration: str,
    ticker: str,
    wing_width: float = LAST5M_DEFAULT_WING_WIDTH,
    otm_cushion_pts: float = LAST5M_DEFAULT_OTM_CUSHION,
    min_credit_limit: float = LAST5M_DEFAULT_MIN_CREDIT,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> Optional[dict[str, Any]]:
    """Price a 14:56 CST d-Quote Follow credit spread with strict CBOE $0.05 minimum wing ask."""
    right = "P" if is_bull else "C"
    direction = "BULL_PUT_SPREAD" if is_bull else "BEAR_CALL_SPREAD"
    base_sk = _floor5(spot_1456) if is_bull else _ceil5(spot_1456)
    sk = round(base_sk - otm_cushion_pts, 2) if is_bull else round(base_sk + otm_cushion_pts, 2)
    lk = round(sk - wing_width, 2) if is_bull else round(sk + wing_width, 2)

    side = z_chain.get(right) or {}
    if sk not in side or lk not in side:
        return None
    sb, sa, sm, _ = side[sk]
    lb, la, _lm, _ = side[lk]
    if sb < 0.05 or sa < sb or la < lb:
        return None

    # Enforce realistic CBOE SPX $0.05 minimum ask on protective wing (never assume free $0.00 wing)
    la_eff = max(0.05, la)
    lm_eff = max(0.05, (lb + la_eff) / 2.0)
    cr_mid = round(sm - lm_eff, 2)
    if cr_mid <= 0.10 or cr_mid >= wing_width * 0.95:
        return None

    sp_cost = max(0.05, sa - sb) + max(0.05, la_eff - lb)
    cr_lim = round(max(0.05, cr_mid - 0.25 * sp_cost), 2)
    cr_nat = round(max(0.0, sb - la_eff), 2)
    if cr_lim < min_credit_limit:
        return None

    fees = round(2.0 * fee_per_leg, 2)
    net_cr = round(cr_lim * 100.0 - fees, 2)
    max_risk = round(max(1.0, (wing_width - cr_lim) * 100.0 + fees), 2)
    be = round(sk - cr_lim, 2) if is_bull else round(sk + cr_lim, 2)
    sl_debit = round(min(wing_width - 0.10, cr_lim * LAST5M_SL_MULT), 2)
    strat_lbl = "BULL PUT" if is_bull else "BEAR CALL"
    cush_lbl = f"+{int(otm_cushion_pts)}pt OTM" if otm_cushion_pts > 0 else "OTM0"
    ticket = (
        f"LAST 5M d-QUOTE ({cush_lbl}) {strat_lbl} 1x {ticker} {expiration} • "
        f"SELL {_fk(sk)}{right} / BUY {_fk(lk)}{right} ({int(wing_width)}-Wide) "
        f"@ ${cr_lim:.2f} Limit Credit (Nat ${cr_nat:.2f}, Risk ${max_risk:.0f}, 3.0× SL ${sl_debit:.2f}) • "
        f"Hold 4m to 15:00 CST Cash Settle"
    )
    return {
        "direction": direction,
        "right": right,
        "short_strike": sk,
        "long_strike": lk,
        "wing_width": wing_width,
        "otm_cushion_pts": otm_cushion_pts,
        "credit_mid": cr_mid,
        "credit_limit": cr_lim,
        "credit_natural": cr_nat,
        "net_credit_contract": net_cr,
        "max_risk_contract": max_risk,
        "breakeven": be,
        "catastrophe_sl_debit": sl_debit,
        "order_ticket_text": ticket,
    }


def _settle_spread_pnl(
    *,
    right: str,
    short_strike: float,
    long_strike: float,
    credit_limit: float,
    credit_natural: float,
    settle_spot: float,
    fee_per_leg: float,
) -> tuple[float, float, float]:
    if right == "P":
        payout = max(0.0, short_strike - settle_spot) - max(0.0, long_strike - settle_spot)
    else:
        payout = max(0.0, settle_spot - short_strike) - max(0.0, settle_spot - long_strike)
    fees = round(2.0 * fee_per_leg, 2)
    lim_pnl = round((credit_limit - payout) * 100.0 - fees, 2)
    nat_pnl = round((credit_natural - payout) * 100.0 - fees, 2)
    return round(payout, 2), lim_pnl, nat_pnl


def settle_last5m_signal(
    sig: Last5mSignal,
    settle_spot: float,
    *,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> Last5mSignal:
    """Compute exact 15:00 CST European cash-settlement P&L on a fired Last 5 Mins signal."""
    if (
        sig.status not in ("SIGNAL_FIRED", "SETTLED")
        or sig.right is None
        or sig.short_strike is None
        or sig.long_strike is None
        or sig.credit_limit is None
        or sig.credit_natural is None
    ):
        return sig
    payout, lim_p, nat_p = _settle_spread_pnl(
        right=sig.right,
        short_strike=sig.short_strike,
        long_strike=sig.long_strike,
        credit_limit=sig.credit_limit,
        credit_natural=sig.credit_natural,
        settle_spot=settle_spot,
        fee_per_leg=fee_per_leg,
    )
    return sig.model_copy(
        update={
            "status": "SETTLED",
            "settled_spot": round(settle_spot, 2),
            "settled_payout": payout,
            "settled_limit_pnl": lim_p,
            "settled_natural_pnl": nat_p,
        }
    )


def build_last5m_signal(
    *,
    session_date: str,
    ticker: str,
    spot_1454: float,
    spot_1456: float,
    z_chain_1456: dict[str, dict[float, tuple[float, float, float, float]]],
    expiration: str,
    triggered_time_cst: str,
    spot_1449: Optional[float] = None,
    day_open: Optional[float] = None,
    net_gex: Optional[float] = None,
    actual_close: Optional[float] = None,
    wing_width: float = LAST5M_DEFAULT_WING_WIDTH,
    otm_cushion_pts: float = LAST5M_DEFAULT_OTM_CUSHION,
    bar55_threshold: float = LAST5M_BAR55_THRESHOLD,
    min_credit_limit: float = LAST5M_DEFAULT_MIN_CREDIT,
    dquote_filter: str = "ALL",
    side_mode: str = "BOTH",
    triple_conflict_mode: Last5mTripleConflictMode = LAST5M_DEFAULT_TRIPLE_CONFLICT_MODE,
    vix: float = 0.0,
    vix1d: float = 0.0,
    skip_month_end: bool = False,
    require_contango: bool = False,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> Last5mSignal:
    """Evaluate 14:56 CST d-Quote Follow trigger (Option A: +5pt OTM, auto +10pt OTM on Triple-Conflict)."""
    t_upper = ticker.strip().upper() or "SPX"
    bar55 = round(spot_1456 - spot_1454, 2)
    moc_pre = round(spot_1454 - spot_1449, 2) if spot_1449 is not None else None
    dq_type = classify_dquote_type(moc_pre, bar55)
    day_open_r = round(float(day_open), 2) if (day_open is not None and day_open > 0.0) else None
    net_gex_r = round(float(net_gex), 2) if net_gex is not None else None
    triple_conflict = is_triple_conflict_reversal(
        dquote_type=dq_type,
        bar55_pts=bar55,
        spot_1454=spot_1454,
        day_open=day_open_r,
        net_gex=net_gex_r,
    )

    if skip_month_end and is_month_end_trading_day(session_date):
        return Last5mSignal(
            status="NO_SIGNAL",
            session_date=session_date,
            spot_1449=round(spot_1449, 2) if spot_1449 is not None else None,
            spot_1454=round(spot_1454, 2),
            spot_1456=round(spot_1456, 2),
            moc_pre_pts=moc_pre,
            bar55_pts=bar55,
            bar55_threshold_pts=bar55_threshold,
            dquote_type=dq_type,
            wing_width=wing_width,
            otm_cushion_pts=otm_cushion_pts,
            headline="STAND DOWN · Month-End Filter Active",
            detail="Month-end session skipped by optional Research Mode calendar guard.",
        )

    if require_contango and (vix <= 0.0 or vix1d <= 0.0 or vix1d >= vix):
        return Last5mSignal(
            status="NO_SIGNAL",
            session_date=session_date,
            spot_1449=round(spot_1449, 2) if spot_1449 is not None else None,
            spot_1454=round(spot_1454, 2),
            spot_1456=round(spot_1456, 2),
            moc_pre_pts=moc_pre,
            bar55_pts=bar55,
            bar55_threshold_pts=bar55_threshold,
            dquote_type=dq_type,
            wing_width=wing_width,
            otm_cushion_pts=otm_cushion_pts,
            headline=f"STAND DOWN · VIX Backwardation ({vix1d:.1f} ≥ {vix:.1f})",
            detail="Optional VIX Contango guard blocked entry because VIX1D ≥ VIX.",
        )

    if abs(bar55) < bar55_threshold:
        return Last5mSignal(
            status="NO_SIGNAL",
            session_date=session_date,
            spot_1449=round(spot_1449, 2) if spot_1449 is not None else None,
            spot_1454=round(spot_1454, 2),
            spot_1456=round(spot_1456, 2),
            moc_pre_pts=moc_pre,
            bar55_pts=bar55,
            bar55_threshold_pts=bar55_threshold,
            dquote_type=dq_type,
            wing_width=wing_width,
            otm_cushion_pts=otm_cushion_pts,
            headline=f"NO SIGNAL · 14:55 d-Quote {bar55:+.2f} pts (< ±{bar55_threshold:.1f} pt gate)",
            detail=(
                f"14:55 bar moved {bar55:+.2f} pts ({spot_1454:.2f} → {spot_1456:.2f}), below the ±{bar55_threshold:.1f} pt "
                f"d-Quote Follow threshold. Stand down."
            ),
        )

    is_bull = bar55 > 0.0
    if side_mode == "BULL_PUT_ONLY" and not is_bull:
        return Last5mSignal(
            status="NO_SIGNAL",
            session_date=session_date,
            spot_1449=round(spot_1449, 2) if spot_1449 is not None else None,
            spot_1454=round(spot_1454, 2),
            spot_1456=round(spot_1456, 2),
            moc_pre_pts=moc_pre,
            bar55_pts=bar55,
            bar55_threshold_pts=bar55_threshold,
            dquote_type=dq_type,
            wing_width=wing_width,
            otm_cushion_pts=otm_cushion_pts,
            headline="STAND DOWN · Side Filter (Bull Put Only)",
            detail=f"DOWN d-Quote ({bar55:+.2f} pts) skipped by Bull Put Only side filter.",
        )
    if side_mode == "BEAR_CALL_ONLY" and is_bull:
        return Last5mSignal(
            status="NO_SIGNAL",
            session_date=session_date,
            spot_1449=round(spot_1449, 2) if spot_1449 is not None else None,
            spot_1454=round(spot_1454, 2),
            spot_1456=round(spot_1456, 2),
            moc_pre_pts=moc_pre,
            bar55_pts=bar55,
            bar55_threshold_pts=bar55_threshold,
            dquote_type=dq_type,
            wing_width=wing_width,
            otm_cushion_pts=otm_cushion_pts,
            headline="STAND DOWN · Side Filter (Bear Call Only)",
            detail=f"UP d-Quote ({bar55:+.2f} pts) skipped by Bear Call Only side filter.",
        )

    if dquote_filter != "ALL" and dq_type != dquote_filter:
        return Last5mSignal(
            status="NO_SIGNAL",
            session_date=session_date,
            spot_1449=round(spot_1449, 2) if spot_1449 is not None else None,
            spot_1454=round(spot_1454, 2),
            spot_1456=round(spot_1456, 2),
            moc_pre_pts=moc_pre,
            bar55_pts=bar55,
            bar55_threshold_pts=bar55_threshold,
            dquote_type=dq_type,
            day_open=day_open_r,
            net_gex=net_gex_r,
            triple_conflict=triple_conflict,
            wing_width=wing_width,
            otm_cushion_pts=otm_cushion_pts,
            headline=f"STAND DOWN · d-Quote Type {dq_type} (Filter: {dquote_filter})",
            detail=f"14:55 bar ({bar55:+.2f} pts) classified as {dq_type}; current filter requires {dquote_filter}.",
        )

    if triple_conflict and triple_conflict_mode == "SKIP":
        gex_b = (net_gex_r or 0.0) / 1e9
        return Last5mSignal(
            status="NO_SIGNAL",
            session_date=session_date,
            spot_1449=round(spot_1449, 2) if spot_1449 is not None else None,
            spot_1454=round(spot_1454, 2),
            spot_1456=round(spot_1456, 2),
            moc_pre_pts=moc_pre,
            bar55_pts=bar55,
            bar55_threshold_pts=bar55_threshold,
            dquote_type=dq_type,
            day_open=day_open_r,
            net_gex=net_gex_r,
            triple_conflict=True,
            wing_width=wing_width,
            otm_cushion_pts=otm_cushion_pts,
            headline="STAND DOWN · Triple-Conflict Short-Gamma Reversal",
            detail=(
                f"14:55 REVERSAL ({bar55:+.2f} pts) opposed both the 14:49→14:54 MOC wave and the 08:30→14:54 day trend "
                f"under Negative GEX ({gex_b:+.1f}B) — skipped by Triple-Conflict Guard."
            ),
        )

    effective_otm = (
        max(otm_cushion_pts, LAST5M_TRIPLE_CONFLICT_OTM_CUSHION)
        if (triple_conflict and triple_conflict_mode == "STEP_OUT_10PT")
        else otm_cushion_pts
    )
    stepped_out_10pt = bool(triple_conflict and triple_conflict_mode == "STEP_OUT_10PT" and effective_otm > otm_cushion_pts)

    # Alternate reference ticket (10-Wide OTM0 floor5/ceil5) whenever Primary is OTM
    alt_otm0: Optional[Last5mAltSpread] = None
    if effective_otm > 0.0:
        alt_pick = price_last5m_credit_spread(
            z_chain_1456,
            is_bull=is_bull,
            spot_1456=spot_1456,
            expiration=expiration,
            ticker=t_upper,
            wing_width=wing_width,
            otm_cushion_pts=0.0,
            min_credit_limit=0.25,
            fee_per_leg=fee_per_leg,
        )
        if alt_pick is not None:
            alt_otm0 = Last5mAltSpread(
                label=f"Alternate · {int(wing_width)}-Wide OTM0 (79.9% WR · PF 1.86 · Higher Credit)",
                wing_width=alt_pick["wing_width"],
                otm_cushion_pts=0.0,
                short_strike=alt_pick["short_strike"],
                long_strike=alt_pick["long_strike"],
                right=alt_pick["right"],
                credit_mid=alt_pick["credit_mid"],
                credit_limit=alt_pick["credit_limit"],
                credit_natural=alt_pick["credit_natural"],
                net_credit_contract=alt_pick["net_credit_contract"],
                max_risk_contract=alt_pick["max_risk_contract"],
                breakeven=alt_pick["breakeven"],
                order_ticket_text=alt_pick["order_ticket_text"],
            )

    picked = price_last5m_credit_spread(
        z_chain_1456,
        is_bull=is_bull,
        spot_1456=spot_1456,
        expiration=expiration,
        ticker=t_upper,
        wing_width=wing_width,
        otm_cushion_pts=effective_otm,
        min_credit_limit=min_credit_limit,
        fee_per_leg=fee_per_leg,
    )
    if picked is None:
        cush_lbl = f"+{int(effective_otm)}pt OTM" if effective_otm > 0 else "OTM0"
        tc_prefix = "Triple-Conflict " if stepped_out_10pt else ""
        return Last5mSignal(
            status="NO_SIGNAL",
            session_date=session_date,
            spot_1449=round(spot_1449, 2) if spot_1449 is not None else None,
            spot_1454=round(spot_1454, 2),
            spot_1456=round(spot_1456, 2),
            moc_pre_pts=moc_pre,
            bar55_pts=bar55,
            bar55_threshold_pts=bar55_threshold,
            dquote_type=dq_type,
            day_open=day_open_r,
            net_gex=net_gex_r,
            triple_conflict=triple_conflict,
            stepped_out_10pt=stepped_out_10pt,
            wing_width=wing_width,
            otm_cushion_pts=effective_otm,
            alt_otm0_spread=alt_otm0,
            headline=f"NO SIGNAL · {tc_prefix}{cush_lbl} Credit Below ${min_credit_limit:.2f} Min",
            detail=(
                f"14:55 d-Quote fired ({bar55:+.2f} pts, {dq_type}"
                + (
                    f" · Triple-Conflict Neg GEX {(net_gex_r or 0.0)/1e9:+.1f}B → stepped out to {cush_lbl}"
                    if stepped_out_10pt
                    else ""
                )
                + f"), but {int(wing_width)}-Wide {cush_lbl} net limit credit was below the ${min_credit_limit:.2f} "
                f"minimum (low-IV closing auction — stand down)."
            ),
        )

    strat_lbl = "BULL PUT SPREAD" if is_bull else "BEAR CALL SPREAD"
    wave_lbl = "BUY d-QUOTE WAVE" if is_bull else "SELL d-QUOTE WAVE"
    cush_lbl = f"+{int(effective_otm)}pt OTM" if effective_otm > 0 else "OTM0"
    tc_tag = " · +10pt TC GUARD" if stepped_out_10pt else ""
    sig = Last5mSignal(
        status="SIGNAL_FIRED",
        session_date=session_date,
        triggered_time_cst=triggered_time_cst,
        headline=(
            f"FIRE {strat_lbl} · {_fk(picked['short_strike'])}/{_fk(picked['long_strike'])}{picked['right']} "
            f"@ ${picked['credit_limit']:.2f} ({dq_type}{tc_tag})"
        ),
        detail=(
            f"{wave_lbl} ({bar55:+.2f} pts in 14:55 bar · {dq_type}"
            + (
                f" · Triple-Conflict Neg GEX {(net_gex_r or 0.0)/1e9:+.1f}B → Auto +10pt OTM Guard"
                if stepped_out_10pt
                else ""
            )
            + f") — Sell {int(wing_width)}-Wide {cush_lbl} {strat_lbl} and hold 4m to 15:00 CST European cash settlement."
        ),
        spot_1449=round(spot_1449, 2) if spot_1449 is not None else None,
        spot_1454=round(spot_1454, 2),
        spot_1456=round(spot_1456, 2),
        moc_pre_pts=moc_pre,
        bar55_pts=bar55,
        bar55_threshold_pts=bar55_threshold,
        dquote_type=dq_type,
        day_open=day_open_r,
        net_gex=net_gex_r,
        triple_conflict=triple_conflict,
        stepped_out_10pt=stepped_out_10pt,
        direction=picked["direction"],
        right=picked["right"],
        expiration=expiration,
        short_strike=picked["short_strike"],
        long_strike=picked["long_strike"],
        wing_width=picked["wing_width"],
        otm_cushion_pts=picked["otm_cushion_pts"],
        credit_mid=picked["credit_mid"],
        credit_limit=picked["credit_limit"],
        credit_natural=picked["credit_natural"],
        net_credit_contract=picked["net_credit_contract"],
        max_risk_contract=picked["max_risk_contract"],
        breakeven=picked["breakeven"],
        catastrophe_sl_debit=picked["catastrophe_sl_debit"],
        order_ticket_text=picked["order_ticket_text"],
        alt_otm0_spread=alt_otm0,
    )
    if actual_close is not None:
        sig = settle_last5m_signal(sig, actual_close, fee_per_leg=fee_per_leg)
    return sig


def format_last5m_alert_event(
    sig: Last5mSignal,
    *,
    ticker: str = "SPX",
    timestamp_iso: str,
) -> AlertEvent:
    """Build 1x/day 14:56 CST Last 5 Mins d-Quote Follow AlertEvent (Gmail/Discord/Telegram/SQLite)."""
    if (
        sig.status not in ("SIGNAL_FIRED", "SETTLED")
        or sig.direction is None
        or sig.right is None
        or sig.short_strike is None
        or sig.long_strike is None
        or sig.credit_limit is None
        or sig.credit_natural is None
        or sig.bar55_pts is None
    ):
        raise ValueError("format_last5m_alert_event requires a fired Last5mSignal with valid strikes and credit.")
    if abs(sig.bar55_pts) < sig.bar55_threshold_pts:
        raise ValueError(f"14:55 d-Quote {sig.bar55_pts:+.2f} pts is below ±{sig.bar55_threshold_pts} pt gate.")

    t_upper = ticker.strip().upper() or "SPX"
    strat_lbl = "BULL PUT SPREAD" if sig.direction == "BULL_PUT_SPREAD" else "BEAR CALL SPREAD"
    cush_lbl = f"+{int(sig.otm_cushion_pts)}pt OTM" if sig.otm_cushion_pts > 0 else "OTM0"
    sk_s, lk_s = _fk(sig.short_strike), _fk(sig.long_strike)
    dq_lbl = sig.dquote_type or "d-QUOTE"
    tc_title_tag = " · +10pt TC GUARD" if sig.stepped_out_10pt else ""
    title = (
        f"LAST 5M d-QUOTE 14:56 CST ({sig.bar55_pts:+.1f} pts · {dq_lbl}{tc_title_tag}) • "
        f"{strat_lbl} {sk_s}/{lk_s}{sig.right} ({int(sig.wing_width)}-Wide {cush_lbl})"
    )
    details: dict[str, Any] = {
        "source_tag": "LAST_5_MINS",
        "session_date": sig.session_date,
        "triggered_cst": sig.triggered_time_cst or "14:56:00 CST",
        "direction": sig.direction,
        "dquote_type": dq_lbl,
        "triple_conflict": sig.triple_conflict,
        "stepped_out_10pt": sig.stepped_out_10pt,
        "primary_10w": f"{sk_s}/{lk_s}{sig.right} ({int(sig.wing_width)}-Wide {cush_lbl})",
        "bar55_pts": sig.bar55_pts,
        "moc_pre_pts": sig.moc_pre_pts,
        "spot_1454": sig.spot_1454 or 0.0,
        "spot_1456": sig.spot_1456 or 0.0,
        "spot_price": sig.spot_1456 or 0.0,
        "credit_10w": f"${sig.credit_limit:.2f} Lim / ${sig.credit_natural:.2f} Nat",
        "max_risk_10w": f"${sig.max_risk_contract or 0.0:.0f} (Max +${sig.net_credit_contract or 0.0:.0f})",
        "breakeven": f"{sig.breakeven:.2f}" if sig.breakeven is not None else "--",
        "catastrophe_sl": (
            f"${sig.catastrophe_sl_debit:.2f} mark (3.0× credit)"
            if sig.catastrophe_sl_debit is not None
            else "--"
        ),
        "exit_rule": (
            f"3.0× Catastrophe SL @ ${sig.catastrophe_sl_debit:.2f} · Hold 4m to 15:00 CST Cash Settle"
            if sig.catastrophe_sl_debit is not None
            else "Hold 4m to 15:00 CST European Cash Settlement"
        ),
    }
    msg_lines = [
        f"PRIMARY ({cush_lbl} · 95.5% WR · PF 6.92): {sig.order_ticket_text}",
        f"14:55 NYSE d-Quote Impulse: {sig.bar55_pts:+.2f} pts ({dq_lbl}"
        + (" · Triple-Conflict Guard → +10pt OTM" if sig.stepped_out_10pt else "")
        + f") ({sig.spot_1454 or 0.0:.2f} → {sig.spot_1456 or 0.0:.2f}) • Breakeven {sig.breakeven or 0.0:.2f}"
        + (f" • 3.0× Catastrophe SL @ ${sig.catastrophe_sl_debit:.2f} mark" if sig.catastrophe_sl_debit is not None else ""),
    ]
    if sig.alt_otm0_spread is not None:
        alt = sig.alt_otm0_spread
        ask_s, alk_s = _fk(alt.short_strike), _fk(alt.long_strike)
        details["alt_otm0_10w"] = (
            f"{ask_s}/{alk_s}{alt.right} @ ${alt.credit_limit:.2f} Lim / ${alt.credit_natural:.2f} Nat "
            f"(Risk ${alt.max_risk_contract:.0f}, BE {alt.breakeven:.2f})"
        )
        msg_lines.append(f"ALTERNATE (OTM0 · 79.9% WR · Higher Credit): {alt.order_ticket_text}")
    return AlertEvent(
        timestamp=timestamp_iso,
        ticker=t_upper,
        event_type="NEW_TICKET",
        strategy=sig.direction,
        title=title,
        message="\n".join(msg_lines),
        details=details,
    )


def evaluate_last5m_live(
    *,
    ticker: str = "SPX",
    latest_snapshot: Optional[RawMarketSnapshot] = None,
    spot_1449: Optional[float] = None,
    spot_1454: Optional[float] = None,
    spot_1455_close: Optional[float] = None,
    day_open: Optional[float] = None,
    net_gex: Optional[float] = None,
    triple_conflict_mode: Last5mTripleConflictMode = LAST5M_DEFAULT_TRIPLE_CONFLICT_MODE,
    triggered_last5m: Optional[Last5mTriggeredAlert] = None,
    webhooks_configured: bool = False,
    now_utc: Optional[datetime] = None,
    kill_switch_state: Optional[Last5mKillSwitchState] = None,
) -> Last5mLiveResponse:
    """Dedicated Live Last 5 Mins (14:56 CST d-Quote Follow · Option A +10pt TC Guard) evaluation."""
    t_upper = ticker.strip().upper() or "SPX"
    ref_utc = now_utc or (
        latest_snapshot.timestamp if latest_snapshot is not None else datetime.now(timezone.utc)
    )
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=timezone.utc)
    else:
        ref_utc = ref_utc.astimezone(timezone.utc)
    dt_cst = ref_utc.astimezone(CENTRAL_TZ)
    s_date = dt_cst.date().isoformat()
    cur_mins = dt_cst.hour * 60 + dt_cst.minute
    cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

    source: Last30mDataSource = (
        "LIVE_FEED" if (latest_snapshot is not None and not latest_snapshot.chain.is_empty()) else "EMPTY"
    )
    spot = round(float(latest_snapshot.spot), 2) if latest_snapshot is not None else 0.0
    vix = round(float(latest_snapshot.vix), 2) if latest_snapshot is not None else 0.0
    vix1d = round(float(latest_snapshot.vix1d), 2) if latest_snapshot is not None else 0.0
    is_contango = (vix > 0.0 and vix1d > 0.0 and vix1d < vix)
    is_me = is_month_end_trading_day(s_date)
    day_open_val = round(float(day_open), 2) if (day_open is not None and day_open > 0.0) else None
    net_gex_val: Optional[float] = round(float(net_gex), 2) if net_gex is not None else None
    if net_gex_val is None and latest_snapshot is not None and not latest_snapshot.chain.is_empty() and spot > 0.0:
        net_gex_val = round(float(compute_gex_metrics(latest_snapshot.chain, spot).net_gex), 2)

    mins_to_trig = max(0, LAST5M_TRIGGER_MINS - cur_mins) if cur_mins < LAST5M_TRIGGER_MINS else 0
    in_window = LAST5M_TRIGGER_SECS <= cur_secs < LAST5M_CUTOFF_SECS

    if triggered_last5m is not None and triggered_last5m.session_date == s_date:
        sig = triggered_last5m.signal
    elif latest_snapshot is None or latest_snapshot.chain.is_empty() or spot <= 0.0:
        sig = Last5mSignal(
            status="NO_DATA",
            session_date=s_date,
            day_open=day_open_val,
            net_gex=net_gex_val,
            headline="Awaiting live SPX feed",
            detail="Connect live ThetaData feed during US RTH to monitor the 14:55 CST NYSE d-Quote bar.",
        )
    elif cur_mins < LAST5M_BAR55_MINS:
        moc_pre = round(spot - spot_1449, 2) if spot_1449 is not None else None
        sig = Last5mSignal(
            status="WAITING_1455",
            session_date=s_date,
            spot_1449=spot_1449,
            spot_1454=spot_1454,
            moc_pre_pts=moc_pre,
            day_open=day_open_val,
            net_gex=net_gex_val,
            headline=f"PRE-d-QUOTE · Monitoring 14:55 CST NYSE d-Quote Bar (T-{mins_to_trig}m)",
            detail=(
                "Locks 14:49 MOC anchor and 14:54 close / 14:55 open anchor; triggers at 14:56:00 CST "
                "if the 14:55 d-Quote candle moves >= ±2.0 pts (auto +10pt OTM on Triple-Conflict Short-Gamma Reversal)."
            ),
        )
    elif cur_secs < LAST5M_TRIGGER_SECS:
        live_bar55 = round(spot - spot_1454, 2) if spot_1454 is not None else None
        moc_pre = round(spot_1454 - spot_1449, 2) if (spot_1449 is not None and spot_1454 is not None) else None
        dq_t = classify_dquote_type(moc_pre, live_bar55) if live_bar55 is not None else None
        tc_live = is_triple_conflict_reversal(
            dquote_type=dq_t,
            bar55_pts=live_bar55,
            spot_1454=spot_1454,
            day_open=day_open_val,
            net_gex=net_gex_val,
        )
        sig = Last5mSignal(
            status="WATCHING_DQUOTE",
            session_date=s_date,
            spot_1449=spot_1449,
            spot_1454=spot_1454,
            moc_pre_pts=moc_pre,
            bar55_pts=live_bar55,
            dquote_type=dq_t,
            day_open=day_open_val,
            net_gex=net_gex_val,
            triple_conflict=tc_live,
            headline=(
                f"14:55 d-QUOTE LIVE ({live_bar55:+.2f} pts · {dq_t}"
                + (" · +10pt TC GUARD" if (tc_live and triple_conflict_mode == "STEP_OUT_10PT") else "")
                + ") — Triggers at 14:56:00 CST"
                if live_bar55 is not None
                else "WATCHING 14:55 d-QUOTE BAR — Triggers at 14:56:00 CST"
            ),
            detail=(
                "Waiting for 14:55:59 CST candle close to lock strictly causal 14:56:00 CST entry "
                "(10-Wide +5pt OTM, or +10pt OTM on Triple-Conflict Short-Gamma Reversal, min $0.20 credit)."
            ),
        )
    elif cur_secs >= LAST5M_CUTOFF_SECS:
        locked_1456 = (
            round(float(spot_1455_close), 2)
            if (spot_1455_close is not None and spot_1455_close > 0.0)
            else spot
        )
        bar55_v = round(locked_1456 - spot_1454, 2) if spot_1454 is not None else None
        moc_pre = round(spot_1454 - spot_1449, 2) if (spot_1449 is not None and spot_1454 is not None) else None
        sig = Last5mSignal(
            status="NO_SIGNAL",
            session_date=s_date,
            spot_1449=spot_1449,
            spot_1454=spot_1454,
            spot_1456=locked_1456 if locked_1456 > 0.0 else None,
            moc_pre_pts=moc_pre,
            bar55_pts=bar55_v,
            day_open=day_open_val,
            net_gex=net_gex_val,
            headline="14:56–14:58 CST Window Closed — No Alert Fired Today",
            detail="Hard 14:58:00 CST execution cutoff passed without a qualifying >= ±2.0 pt / >= $0.20 credit spread.",
        )
    else:
        if spot_1454 is None:
            sig = Last5mSignal(
                status="NO_SIGNAL",
                session_date=s_date,
                spot_1449=spot_1449,
                day_open=day_open_val,
                net_gex=net_gex_val,
                headline="STAND DOWN · Missing 14:54/14:55 Anchor Spot",
                detail="Live feed connected after 14:55 CST without recorded 14:54 close / 14:55 open anchor.",
            )
        else:
            locked_1456 = (
                round(float(spot_1455_close), 2)
                if (spot_1455_close is not None and spot_1455_close > 0.0)
                else spot
            )
            exp_s, z_ch = _extract_0dte_chain_dict(latest_snapshot.chain)
            sig = build_last5m_signal(
                session_date=s_date,
                ticker=t_upper,
                spot_1454=spot_1454,
                spot_1456=locked_1456,
                z_chain_1456=z_ch,
                expiration=exp_s or s_date,
                triggered_time_cst=dt_cst.strftime("%H:%M:%S CST"),
                spot_1449=spot_1449,
                day_open=day_open_val,
                net_gex=net_gex_val,
                triple_conflict_mode=triple_conflict_mode,
                vix=vix,
                vix1d=vix1d,
            )

    ref_49 = sig.spot_1449 if sig.spot_1449 is not None else spot_1449
    ref_54 = sig.spot_1454 if sig.spot_1454 is not None else spot_1454
    ref_56 = sig.spot_1456
    bar55_val = sig.bar55_pts
    moc_pre_val = sig.moc_pre_pts
    eff_day_open = sig.day_open if sig.day_open is not None else day_open_val
    eff_net_gex = sig.net_gex if sig.net_gex is not None else net_gex_val
    eff_tc = bool(sig.triple_conflict)

    g_clock = Last30mGateItem(
        key="clock",
        label="14:55 d-Quote → 14:56 Trigger",
        status="PASS" if (in_window or sig.status in ("SIGNAL_FIRED", "SETTLED")) else ("WAIT" if cur_secs < LAST5M_TRIGGER_SECS else "FAIL"),
        value=dt_cst.strftime("%H:%M:%S CST"),
        detail=(
            "Active 14:56:00–14:57:59 CST post-d-Quote execution window."
            if in_window
            else (f"Waits for 14:55 candle close; triggers at 14:56:00 CST (T-{mins_to_trig}m)." if cur_secs < LAST5M_TRIGGER_SECS else "14:58:00 CST cutoff passed.")
        ),
    )
    g_anchor = Last30mGateItem(
        key="anchor_1454",
        label="14:54 Close / 14:55 Open Anchor",
        status="PASS" if ref_54 is not None else ("WAIT" if cur_mins < LAST5M_TRIGGER_MINS else "FAIL"),
        value=f"{ref_54:.2f}" if ref_54 is not None else "Pending 14:54",
        detail="Baseline spot captured right before the 14:55 CST NYSE d-Quote imbalance release.",
    )
    bar55_pass = bar55_val is not None and abs(bar55_val) >= LAST5M_BAR55_THRESHOLD
    g_bar55 = Last30mGateItem(
        key="bar55",
        label=f"|14:55 d-Quote Bar| ≥ ±{LAST5M_BAR55_THRESHOLD:.1f} pts",
        status="PASS" if bar55_pass else ("WAIT" if cur_secs < LAST5M_TRIGGER_SECS else "FAIL"),
        value=f"{bar55_val:+.2f} pts" if bar55_val is not None else "Pending 14:55",
        detail=(
            f"d-Quote impulse confirmed ({'BUY WAVE → BULL PUT' if (bar55_val or 0) > 0 else 'SELL WAVE → BEAR CALL'})."
            if bar55_pass
            else f"Requires >= ±{LAST5M_BAR55_THRESHOLD:.1f} pt move during the 14:55 CST bar."
        ),
    )
    cr_ok = sig.credit_limit is not None and sig.credit_limit >= LAST5M_DEFAULT_MIN_CREDIT
    g_credit = Last30mGateItem(
        key="min_credit",
        label=f"10w +5pt OTM Credit ≥ ${LAST5M_DEFAULT_MIN_CREDIT:.2f}",
        status="PASS" if cr_ok else ("WAIT" if cur_secs < LAST5M_TRIGGER_SECS else "FAIL"),
        value=f"${sig.credit_limit:.2f} Lim" if sig.credit_limit is not None else "Pending 14:56",
        detail=(
            f"Qualified 10-Wide +5pt OTM spread (${sig.credit_limit:.2f} Lim / ${sig.credit_natural or 0:.2f} Nat)."
            if cr_ok
            else f"Skips low-IV penny-picking sessions where +5pt OTM credit < ${LAST5M_DEFAULT_MIN_CREDIT:.2f}."
        ),
    )
    dq_label = sig.dquote_type or "PENDING"
    g_type = Last30mGateItem(
        key="dquote_type",
        label="d-Quote Regime Tag (Info)",
        status="PASS" if sig.dquote_type is not None else "WAIT",
        value=dq_label if moc_pre_val is None else f"{dq_label} (MOC {moc_pre_val:+.1f}p)",
        detail=(
            "ACCEL (96.6% WR, PF 15.2) = confirms 14:49→14:54 MOC · REVERSAL = opposes MOC · FRESH = quiet MOC."
        ),
    )
    gex_b_str = f"{(eff_net_gex or 0.0)/1e9:+.1f}B" if eff_net_gex is not None else "—"
    if cur_mins < LAST5M_BAR55_MINS and sig.status not in ("SIGNAL_FIRED", "SETTLED"):
        tc_status = "WAIT"
        tc_val = f"ARMED (GEX {gex_b_str})"
        tc_detail = "Steps out to +10pt OTM if 14:55 prints a REVERSAL opposing 08:30→14:54 trend under Net GEX < 0."
    elif eff_tc:
        if triple_conflict_mode == "SKIP":
            tc_status = "FAIL"
            tc_val = f"BLOCKED ({gex_b_str})"
            tc_detail = "Triple-Conflict Short-Gamma Reversal (opposes MOC + day trend under Neg GEX) — standing down."
        elif triple_conflict_mode == "STEP_OUT_10PT":
            tc_status = "PASS"
            tc_val = f"STEP +10pt ({gex_b_str})"
            tc_detail = "Triple-Conflict detected (REV + opposes day trend + Neg GEX) → auto stepped out to +10pt OTM."
        else:
            tc_status = "PASS"
            tc_val = f"TC (OFF · {gex_b_str})"
            tc_detail = "Triple-Conflict detected, but guard is OFF."
    else:
        tc_status = "PASS"
        tc_val = f"CLEAR (+5pt · {gex_b_str})"
        tc_detail = "No Triple-Conflict Short-Gamma Reversal — standard +5pt OTM cushion applies."
    g_tc = Last30mGateItem(
        key="triple_conflict",
        label="Triple-Conflict Guard (Opt A)",
        status=tc_status,
        value=tc_val,
        detail=tc_detail,
    )
    gates = [g_clock, g_anchor, g_bar55, g_credit, g_type, g_tc]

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

    headline = sig.headline
    subheadline = sig.detail
    if ks_tripped:
        readiness: Last30mReadinessState = "STAND_DOWN"
        headline = "STAND DOWN — Edge-Decay Kill Switch Tripped"
        subheadline = (
            kill_switch_state.tripped_reason
            if (kill_switch_state and kill_switch_state.tripped_reason)
            else "Rolling 10-trade Natural PnL < -$500 or WR < 70%."
        )
    elif sig.status in ("SIGNAL_FIRED", "SETTLED"):
        readiness = "ACTIONABLE"
    elif sig.status in ("WAITING_1455", "WATCHING_DQUOTE"):
        readiness = "READY_BEFORE_WINDOW"
    elif sig.status == "NO_DATA":
        readiness = "NO_DATA"
    elif "window closed" in sig.headline.lower():
        readiness = "POST_WINDOW"
    else:
        readiness = "STAND_DOWN"

    return Last5mLiveResponse(
        ticker=t_upper,
        timestamp=ref_utc.isoformat(),
        time_cst=dt_cst.strftime("%H:%M:%S CST"),
        session_date=s_date,
        source=source,
        readiness=readiness,
        headline=headline,
        subheadline=subheadline,
        minutes_to_trigger=mins_to_trig if cur_mins < LAST5M_TRIGGER_MINS else 0,
        spot=spot,
        vix=vix,
        vix1d=vix1d,
        is_contango=is_contango,
        is_month_end=is_me,
        spot_1449=ref_49,
        spot_1454=ref_54,
        spot_1456=ref_56,
        moc_pre_pts=moc_pre_val,
        bar55_pts=bar55_val,
        bar55_threshold_pts=LAST5M_BAR55_THRESHOLD,
        min_credit_limit=LAST5M_DEFAULT_MIN_CREDIT,
        dquote_type=sig.dquote_type,
        day_open=eff_day_open,
        net_gex=eff_net_gex,
        triple_conflict=eff_tc,
        triple_conflict_mode=triple_conflict_mode,
        kill_switch=kill_switch_state,
        gates=gates,
        signal=sig,
        triggered_alert=triggered_last5m if (triggered_last5m and triggered_last5m.session_date == s_date) else None,
        webhooks_configured=webhooks_configured,
    )


def _mark_close_debit(
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    right: str,
    short_strike: float,
    long_strike: float,
) -> Optional[float]:
    side = z_chain.get(right) or {}
    if short_strike not in side or long_strike not in side:
        return None
    sb, sa, sm, _ = side[short_strike]
    lb, la, lm, _ = side[long_strike]
    if sa < sb or la < lb:
        return None
    deb_mid = max(0.0, sm - lm)
    sp_cost = max(0.05, sa - sb) + max(0.05, la - lb)
    return round(deb_mid + 0.25 * sp_cost, 2)


def simulate_last5m_day(
    req: Last5mSimRequest,
    *,
    cache_dir: Path,
    live_ticks_dir: Path,
) -> Last5mSimResponse:
    """Minute-by-minute 14:45–15:00 CST replay of the 14:56 CST d-Quote Follow trade."""
    t_upper = req.ticker.strip().upper() or "SPX"
    d_str = req.date.strip()
    avail = list_predicted_close_dates(t_upper, cache_dir=cache_dir, live_ticks_dir=live_ticks_dir)
    day_dir = cache_dir / f"{t_upper}_{d_str}_1m"
    bp, cp = day_dir / "bars.parquet", day_dir / "chains.parquet"
    if not (bp.exists() and cp.exists()):
        raise LookupError(f"No cached 1-minute data found for {t_upper} on {d_str}.")

    bars_df = pl.read_parquet(bp).sort("bar_epoch")
    if bars_df.is_empty():
        raise LookupError(f"Empty bars file for {t_upper} {d_str}.")

    day_open_0830 = round(float(bars_df.select(pl.col("open").first()).item()), 2)
    sim_bars: list[tuple[int, int, str, dict[str, Any]]] = []
    for r in bars_df.iter_rows(named=True):
        ep = int(r["bar_epoch"])
        dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        m = dt_c.hour * 60 + dt_c.minute
        if LAST5M_SIM_START_MINS <= m <= 15 * 60:
            sim_bars.append((m, ep, dt_c.strftime("%H:%M CST"), r))

    if not sim_bars:
        raise LookupError(f"No 14:45–15:00 CST bars available for {t_upper} {d_str}.")

    wanted_eps = sorted({ep for _, ep, _, _ in sim_bars} | {ep + 60 for _, ep, _, _ in sim_bars})
    ch_sub = pl.scan_parquet(cp).filter(pl.col("bar_epoch").is_in(wanted_eps)).collect()
    avail_eps = set(int(x) for x in ch_sub["bar_epoch"].unique().to_list()) if not ch_sub.is_empty() else set()
    z_by_ep: dict[int, tuple[str, dict[str, dict[float, tuple[float, float, float, float]]]]] = {}
    for ep in avail_eps:
        z_by_ep[ep] = _extract_0dte_chain_dict(ch_sub.filter(pl.col("bar_epoch") == ep))

    is_me = is_month_end_trading_day(d_str)
    settle_spot = round(float(sim_bars[-1][3]["close"]), 2)
    spot_1449: Optional[float] = None
    spot_1454: Optional[float] = None
    spot_1456: Optional[float] = None
    moc_pre_locked: Optional[float] = None
    bar55_locked: Optional[float] = None
    dq_type_locked: Optional[Last5mDquoteType] = None
    net_gex_1456: Optional[float] = None
    triple_conflict_locked: bool = False

    pos_info: Optional[dict[str, Any]] = None
    entry_idx: Optional[int] = None
    entry_time = ""
    entry_spot = 0.0
    last_mark_debit = 0.0
    peak_pnl = -1e9
    trough_pnl = 1e9
    fees = round(2.0 * req.fee_per_leg, 2)

    frames: list[Last5mSimFrame] = []
    for idx, (m, ep, t_cst, r) in enumerate(sim_bars):
        sp_open = round(float(r.get("open", r["close"])), 2)
        sp_close = round(float(r["close"]), 2)
        vix_v = round(float(r.get("vix", 0.0)), 2)
        vix1d_v = round(float(r.get("vix1d", 0.0)), 2)
        contango = (vix1d_v < vix_v) if (vix_v > 0.0 and vix1d_v > 0.0) else True

        if m == LAST5M_MOC_BASE_MINS and spot_1449 is None:
            spot_1449 = sp_open
        if m == LAST5M_PRE_DQUOTE_MINS:
            spot_1454 = sp_close
        elif m == LAST5M_BAR55_MINS and spot_1454 is None:
            spot_1454 = sp_open

        live_bar55 = (
            bar55_locked
            if bar55_locked is not None
            else (round(sp_close - spot_1454, 2) if (spot_1454 is not None and m >= LAST5M_BAR55_MINS) else None)
        )
        moc_pre_cur = (
            moc_pre_locked
            if moc_pre_locked is not None
            else (round(spot_1454 - spot_1449, 2) if (spot_1449 is not None and spot_1454 is not None) else None)
        )
        cur_dq_type: Optional[Last5mDquoteType] = (
            dq_type_locked
            if dq_type_locked is not None
            else (classify_dquote_type(moc_pre_cur, live_bar55) if live_bar55 is not None else None)
        )

        c_ep = (ep + 60) if (ep + 60) in z_by_ep else (ep if ep in z_by_ep else None)
        exp_s, z_ch = z_by_ep[c_ep] if c_ep is not None else (d_str, {"C": {}, "P": {}})

        frame_sig: Optional[Last5mSignal] = None
        if m == LAST5M_TRIGGER_MINS and spot_1454 is not None and spot_1456 is None:
            # Exact causal 14:56:00 CST trigger after 14:55 bar closes (bar55 = s55_cl - s54_cl == s56_op - s54_cl)
            prev_bar55_close = round(float(sim_bars[idx - 1][3]["close"]), 2) if idx > 0 and sim_bars[idx - 1][0] == LAST5M_BAR55_MINS else sp_open
            spot_1456 = sp_open
            bar55_locked = round(prev_bar55_close - spot_1454, 2)
            moc_pre_locked = round(spot_1454 - spot_1449, 2) if spot_1449 is not None else None
            dq_type_locked = classify_dquote_type(moc_pre_locked, bar55_locked)
            cur_dq_type = dq_type_locked
            live_bar55 = bar55_locked

            c_ep_entry = ep if ep in z_by_ep else c_ep
            exp_e, z_ch_e = z_by_ep[c_ep_entry] if c_ep_entry is not None else (d_str, {"C": {}, "P": {}})
            if c_ep_entry is not None and not ch_sub.is_empty():
                ch_entry_df = ch_sub.filter(pl.col("bar_epoch") == c_ep_entry)
                if not ch_entry_df.is_empty():
                    net_gex_1456 = round(float(compute_gex_metrics(ch_entry_df, spot_1456).net_gex), 2)
            triple_conflict_locked = is_triple_conflict_reversal(
                dquote_type=dq_type_locked,
                bar55_pts=bar55_locked,
                spot_1454=spot_1454,
                day_open=day_open_0830,
                net_gex=net_gex_1456,
            )
            frame_sig = build_last5m_signal(
                session_date=d_str,
                ticker=t_upper,
                spot_1454=spot_1454,
                spot_1456=spot_1456,
                z_chain_1456=z_ch_e,
                expiration=exp_e or d_str,
                triggered_time_cst="14:56:00 CST",
                spot_1449=spot_1449,
                day_open=day_open_0830,
                net_gex=net_gex_1456,
                wing_width=req.wing_width,
                otm_cushion_pts=req.otm_cushion_pts,
                bar55_threshold=req.bar55_threshold_pts,
                min_credit_limit=req.min_credit_limit,
                dquote_filter=req.dquote_filter,
                side_mode=req.side_mode,
                triple_conflict_mode=req.triple_conflict_mode,
                vix=vix_v,
                vix1d=vix1d_v,
                skip_month_end=req.skip_month_end,
                require_contango=req.require_contango,
                fee_per_leg=req.fee_per_leg,
            )
            # Re-evaluate using exact bar55_locked (s55_close - s54_close) to match 5-yr backtest 1:1
            if abs(prev_bar55_close - spot_1456) > 0.001:
                eff_s54 = round(spot_1456 - bar55_locked, 2)
                eff_day_open = round(eff_s54 - (spot_1454 - day_open_0830), 2)
                frame_sig = build_last5m_signal(
                    session_date=d_str,
                    ticker=t_upper,
                    spot_1454=eff_s54,
                    spot_1456=spot_1456,
                    z_chain_1456=z_ch_e,
                    expiration=exp_e or d_str,
                    triggered_time_cst="14:56:00 CST",
                    spot_1449=round(spot_1456 - bar55_locked - moc_pre_locked, 2) if moc_pre_locked is not None else None,
                    day_open=eff_day_open,
                    net_gex=net_gex_1456,
                    wing_width=req.wing_width,
                    otm_cushion_pts=req.otm_cushion_pts,
                    bar55_threshold=req.bar55_threshold_pts,
                    min_credit_limit=req.min_credit_limit,
                    dquote_filter=req.dquote_filter,
                    side_mode=req.side_mode,
                    triple_conflict_mode=req.triple_conflict_mode,
                    vix=vix_v,
                    vix1d=vix1d_v,
                    skip_month_end=req.skip_month_end,
                    require_contango=req.require_contango,
                    fee_per_leg=req.fee_per_leg,
                )
                frame_sig = frame_sig.model_copy(
                    update={"spot_1449": spot_1449, "spot_1454": spot_1454, "spot_1456": spot_1456, "day_open": day_open_0830}
                )

            if pos_info is None and frame_sig.status == "SIGNAL_FIRED":
                pos_info = {
                    "direction": frame_sig.direction,
                    "right": frame_sig.right,
                    "short_strike": frame_sig.short_strike,
                    "long_strike": frame_sig.long_strike,
                    "wing_width": frame_sig.wing_width,
                    "otm_cushion_pts": frame_sig.otm_cushion_pts,
                    "credit_limit": frame_sig.credit_limit,
                    "credit_natural": frame_sig.credit_natural,
                    "max_risk_contract": frame_sig.max_risk_contract,
                    "net_credit_contract": frame_sig.net_credit_contract,
                    "breakeven": frame_sig.breakeven,
                    "catastrophe_sl_debit": frame_sig.catastrophe_sl_debit,
                    "order_ticket_text": frame_sig.order_ticket_text,
                    "dquote_type": dq_type_locked or "FRESH",
                    "triple_conflict": bool(frame_sig.triple_conflict),
                    "stepped_out_10pt": bool(frame_sig.stepped_out_10pt),
                }
                entry_idx = idx
                entry_time = "14:56:00 CST"
                entry_spot = spot_1456
                last_mark_debit = float(frame_sig.credit_limit or 0.0)
                peak_pnl = 0.0
                trough_pnl = 0.0

        pos_state: Optional[Last5mSimPositionState] = None
        if pos_info is not None:
            is_final = idx == len(sim_bars) - 1
            if is_final:
                pay, lim_p, nat_p = _settle_spread_pnl(
                    right=pos_info["right"],
                    short_strike=pos_info["short_strike"],
                    long_strike=pos_info["long_strike"],
                    credit_limit=pos_info["credit_limit"],
                    credit_natural=pos_info["credit_natural"],
                    settle_spot=settle_spot,
                    fee_per_leg=req.fee_per_leg,
                )
                peak_pnl = max(peak_pnl, lim_p)
                trough_pnl = min(trough_pnl, lim_p)
                pos_state = Last5mSimPositionState(
                    status="SETTLED",
                    entry_time_cst=entry_time,
                    entry_spot=entry_spot,
                    bar55_pts=bar55_locked or 0.0,
                    dquote_type=pos_info["dquote_type"],
                    triple_conflict=bool(pos_info.get("triple_conflict", False)),
                    stepped_out_10pt=bool(pos_info.get("stepped_out_10pt", False)),
                    direction=pos_info["direction"],
                    right=pos_info["right"],
                    short_strike=pos_info["short_strike"],
                    long_strike=pos_info["long_strike"],
                    wing_width=pos_info["wing_width"],
                    otm_cushion_pts=pos_info["otm_cushion_pts"],
                    credit_limit=pos_info["credit_limit"],
                    credit_natural=pos_info["credit_natural"],
                    max_risk_contract=pos_info["max_risk_contract"],
                    net_credit_contract=pos_info["net_credit_contract"],
                    breakeven=pos_info["breakeven"],
                    catastrophe_sl_debit=pos_info["catastrophe_sl_debit"],
                    order_ticket_text=pos_info["order_ticket_text"],
                    current_mark_debit=pay,
                    sl_breached=pay >= pos_info["catastrophe_sl_debit"],
                    unrealized_pnl=lim_p,
                    unrealized_pnl_pct_of_max=round((lim_p / max(1.0, pos_info["net_credit_contract"])) * 100.0, 1),
                    peak_unrealized_pnl=round(peak_pnl, 2),
                    trough_unrealized_pnl=round(trough_pnl, 2),
                    in_profit_zone=lim_p > 0.0,
                    dist_to_short_pts=round(
                        (settle_spot - pos_info["short_strike"]) if pos_info["right"] == "P" else (pos_info["short_strike"] - settle_spot),
                        2,
                    ),
                    settled_spot=settle_spot,
                    settled_payout=pay,
                    settled_limit_pnl=lim_p,
                    settled_natural_pnl=nat_p,
                )
            else:
                mk = _mark_close_debit(z_ch, pos_info["right"], pos_info["short_strike"], pos_info["long_strike"])
                if mk is not None:
                    last_mark_debit = mk
                unr = round((pos_info["credit_limit"] - last_mark_debit) * 100.0 - fees, 2)
                peak_pnl = max(peak_pnl, unr)
                trough_pnl = min(trough_pnl, unr)
                pos_state = Last5mSimPositionState(
                    status="OPEN",
                    entry_time_cst=entry_time,
                    entry_spot=entry_spot,
                    bar55_pts=bar55_locked or 0.0,
                    dquote_type=pos_info["dquote_type"],
                    triple_conflict=bool(pos_info.get("triple_conflict", False)),
                    stepped_out_10pt=bool(pos_info.get("stepped_out_10pt", False)),
                    direction=pos_info["direction"],
                    right=pos_info["right"],
                    short_strike=pos_info["short_strike"],
                    long_strike=pos_info["long_strike"],
                    wing_width=pos_info["wing_width"],
                    otm_cushion_pts=pos_info["otm_cushion_pts"],
                    credit_limit=pos_info["credit_limit"],
                    credit_natural=pos_info["credit_natural"],
                    max_risk_contract=pos_info["max_risk_contract"],
                    net_credit_contract=pos_info["net_credit_contract"],
                    breakeven=pos_info["breakeven"],
                    catastrophe_sl_debit=pos_info["catastrophe_sl_debit"],
                    order_ticket_text=pos_info["order_ticket_text"],
                    current_mark_debit=last_mark_debit,
                    sl_breached=last_mark_debit >= pos_info["catastrophe_sl_debit"],
                    unrealized_pnl=unr,
                    unrealized_pnl_pct_of_max=round((unr / max(1.0, pos_info["net_credit_contract"])) * 100.0, 1),
                    peak_unrealized_pnl=round(peak_pnl, 2),
                    trough_unrealized_pnl=round(trough_pnl, 2),
                    in_profit_zone=unr > 0.0,
                    dist_to_short_pts=round(
                        (sp_close - pos_info["short_strike"]) if pos_info["right"] == "P" else (pos_info["short_strike"] - sp_close),
                        2,
                    ),
                )

        if pos_info is not None:
            rd: Last30mReadinessState = "ACTIONABLE"
            hl = f"ACTIVE {pos_info['direction'].replace('_', ' ')} {_fk(pos_info['short_strike'])}/{_fk(pos_info['long_strike'])}{pos_info['right']} ({pos_info['dquote_type']})"
        elif m < LAST5M_BAR55_MINS:
            rd = "READY_BEFORE_WINDOW"
            hl = f"PRE-d-QUOTE · 14:55 Bar Opens in {LAST5M_BAR55_MINS - m}m"
        elif m == LAST5M_BAR55_MINS:
            rd = "READY_BEFORE_WINDOW"
            hl = f"14:55 d-QUOTE BAR LIVE ({live_bar55:+.2f} pts)" if live_bar55 is not None else "WATCHING 14:55 d-QUOTE BAR"
        elif frame_sig is not None and ("STAND DOWN" in frame_sig.headline or "NO SIGNAL" in frame_sig.headline):
            rd = "STAND_DOWN"
            hl = frame_sig.headline
        else:
            rd = "POST_WINDOW"
            hl = f"No Qualifying d-Quote ({bar55_locked:+.2f} pts)" if bar55_locked is not None else "Post-d-Quote Window Closed"

        gates = [
            Last30mGateItem(
                key="bar55",
                label=f"|14:55 Bar| ≥ ±{req.bar55_threshold_pts:.1f}",
                status="PASS" if (live_bar55 is not None and abs(live_bar55) >= req.bar55_threshold_pts) else ("WAIT" if m < LAST5M_TRIGGER_MINS else "FAIL"),
                value=f"{live_bar55:+.2f}p" if live_bar55 is not None else "—",
                detail="14:55 CST NYSE d-Quote impulse",
            ),
            Last30mGateItem(
                key="dquote_type",
                label="d-Quote Regime",
                status="PASS" if (cur_dq_type is not None and (req.dquote_filter == "ALL" or cur_dq_type == req.dquote_filter)) else ("WAIT" if cur_dq_type is None else "FAIL"),
                value=cur_dq_type or "—",
                detail=f"Filter: {req.dquote_filter}",
            ),
            Last30mGateItem(
                key="min_credit",
                label=f"Credit ≥ ${req.min_credit_limit:.2f}",
                status="PASS" if pos_info is not None else ("WAIT" if m < LAST5M_TRIGGER_MINS else "FAIL"),
                value=f"${pos_info['credit_limit']:.2f}" if pos_info is not None else "—",
                detail=(
                    f"{int(req.wing_width)}w +{int(pos_info['otm_cushion_pts'])}pt OTM"
                    if (pos_info is not None and pos_info["otm_cushion_pts"] > 0)
                    else (f"{int(req.wing_width)}w +{int(req.otm_cushion_pts)}pt OTM" if req.otm_cushion_pts > 0 else f"{int(req.wing_width)}w OTM0")
                ),
            ),
            Last30mGateItem(
                key="triple_conflict",
                label="Triple-Conflict Guard",
                status=(
                    "WAIT"
                    if m < LAST5M_TRIGGER_MINS
                    else ("FAIL" if (triple_conflict_locked and req.triple_conflict_mode == "SKIP") else "PASS")
                ),
                value=(
                    "—"
                    if m < LAST5M_TRIGGER_MINS
                    else (
                        "STEP +10pt"
                        if (triple_conflict_locked and req.triple_conflict_mode == "STEP_OUT_10PT")
                        else ("SKIPPED" if (triple_conflict_locked and req.triple_conflict_mode == "SKIP") else "CLEAR")
                    )
                ),
                detail=f"Mode: {req.triple_conflict_mode}" + (f" · NetGEX {net_gex_1456/1e9:+.1f}B" if net_gex_1456 is not None else ""),
            ),
        ]

        frames.append(
            Last5mSimFrame(
                bar_index=idx,
                time_epoch=ep,
                time_cst=t_cst,
                readiness=rd,
                headline=hl,
                spot=sp_close,
                vix=vix_v,
                vix1d=vix1d_v,
                is_contango=contango,
                spot_1449=spot_1449,
                spot_1454=spot_1454,
                live_bar55_pts=live_bar55,
                dquote_type=cur_dq_type,
                gates=gates,
                signal=frame_sig,
                position=pos_state,
            )
        )

    final_pos = frames[-1].position if frames else None
    return Last5mSimResponse(
        ticker=t_upper,
        date=d_str,
        source="THETADATA_CACHE",
        available_dates=avail,
        wing_width=req.wing_width,
        otm_cushion_pts=req.otm_cushion_pts,
        bar55_threshold_pts=req.bar55_threshold_pts,
        min_credit_limit=req.min_credit_limit,
        dquote_filter=req.dquote_filter,
        side_mode=req.side_mode,
        triple_conflict_mode=req.triple_conflict_mode,
        skip_month_end=req.skip_month_end,
        require_contango=req.require_contango,
        is_month_end=is_me,
        day_open=day_open_0830,
        net_gex=net_gex_1456,
        triple_conflict=triple_conflict_locked,
        total_frames=len(frames),
        entry_frame_index=entry_idx,
        triggered=pos_info is not None,
        direction=pos_info["direction"] if pos_info is not None else None,
        dquote_type=dq_type_locked,
        spot_1449=spot_1449,
        spot_1454=spot_1454,
        spot_1456=spot_1456,
        moc_pre_pts=moc_pre_locked,
        bar55_pts=bar55_locked,
        final_settle_spot=settle_spot,
        final_limit_pnl=final_pos.settled_limit_pnl if final_pos is not None else None,
        final_natural_pnl=final_pos.settled_natural_pnl if final_pos is not None else None,
        frames=frames,
    )


def _extract_last5m_day_record(ticker: str, ds: str, cache_dir: Path) -> Optional[dict[str, Any]]:
    """Extract compact 14:49/14:54/14:55/14:56/15:00 snapshot + 14:56 0DTE chain dict for fast 5-yr backtesting."""
    day_dir = cache_dir / f"{ticker}_{ds}_1m"
    bp, cp = day_dir / "bars.parquet", day_dir / "chains.parquet"
    if not (bp.exists() and cp.exists()):
        return None
    bars = pl.read_parquet(bp).sort("bar_epoch")
    if bars.is_empty():
        return None
    by_m: dict[int, tuple[int, dict[str, Any]]] = {}
    last_close = 0.0
    last_m = 0
    for r in bars.iter_rows(named=True):
        ep = int(r["bar_epoch"])
        dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        m = dt_c.hour * 60 + dt_c.minute
        last_close = float(r["close"])
        last_m = m
        if 889 <= m <= 900:
            by_m[m] = (ep, r)

    if last_m < 897 or 889 not in by_m or 894 not in by_m or 895 not in by_m or 896 not in by_m:
        return None

    day_open_0830 = round(float(bars.select(pl.col("open").first()).item()), 2)
    spot_1449 = round(float(by_m[889][1].get("open", by_m[889][1]["close"])), 2)
    spot_1454 = round(float(by_m[894][1]["close"]), 2)
    _, r55 = by_m[895]
    spot_1455_close = round(float(r55["close"]), 2)
    ep56, r56 = by_m[896]
    spot_1456 = round(float(r56.get("open", spot_1455_close)), 2)

    ch = pl.scan_parquet(cp).filter(pl.col("bar_epoch") == ep56).collect()
    if ch.is_empty():
        return None
    exp_s, z_ch = _extract_0dte_chain_dict(ch)
    gex_1456 = compute_gex_metrics(ch, spot_1456)
    return {
        "date": ds,
        "expiration": exp_s or ds,
        "day_open": day_open_0830,
        "net_gex": round(float(gex_1456.net_gex), 2),
        "spot_1449": spot_1449,
        "spot_1454": spot_1454,
        "spot_1455_close": spot_1455_close,
        "spot_1456": spot_1456,
        "settle_spot": round(last_close, 2),
        "vix": round(float(r55.get("vix", 0.0)), 2),
        "vix1d": round(float(r55.get("vix1d", 0.0)), 2),
        "is_month_end": is_month_end_trading_day(ds),
        "z_chain": z_ch,
    }


def _load_last5m_index(ticker: str, cache_dir: Path) -> list[dict[str, Any]]:
    """Build or load versioned pickle index of 14:56 d-Quote snapshots across all cached SPX dates."""
    t_upper = ticker.strip().upper() or "SPX"
    idx_dir = cache_dir / LAST5M_INDEX_DIRNAME
    bundle = idx_dir / f"{t_upper}_last5m_v2.pkl"
    cache_key = f"{cache_dir.resolve()}::{t_upper}"

    with _L5_CACHE_LOCK:
        cached = dict(_L5_DAY_INDEX_MEM.get(cache_key) or {})

    if not cached and bundle.exists():
        try:
            raw = pickle.loads(bundle.read_bytes())
            if isinstance(raw, dict) and raw.get("v") == 2 and isinstance(raw.get("days"), dict):
                cached = raw["days"]
        except Exception:
            cached = {}

    day_dirs = sorted(cache_dir.glob(f"{t_upper}_*_1m"))
    to_build: list[tuple[str, int]] = []
    valid_dates: list[str] = []
    for p in day_dirs:
        parts = p.name.split("_")
        if len(parts) != 3:
            continue
        ds = parts[1]
        cp = p / "chains.parquet"
        bp = p / "bars.parquet"
        if not (bp.exists() and cp.exists()):
            continue
        mt = cp.stat().st_mtime_ns
        valid_dates.append(ds)
        ent = cached.get(ds)
        if ent is None or ent[0] != mt:
            to_build.append((ds, mt))

    dirty = False
    if to_build:
        with ThreadPoolExecutor(max_workers=6) as pool:
            res = list(pool.map(lambda it: (it[0], it[1], _extract_last5m_day_record(t_upper, it[0], cache_dir)), to_build))
        for ds, mt, rec in res:
            if rec is not None:
                cached[ds] = (mt, rec)
                dirty = True

    with _L5_CACHE_LOCK:
        _L5_DAY_INDEX_MEM[cache_key] = cached

    if dirty and cache_dir.exists():
        try:
            idx_dir.mkdir(parents=True, exist_ok=True)
            tmp_p = idx_dir / f".{t_upper}_last5m_{threading.get_ident()}.tmp"
            tmp_p.write_bytes(pickle.dumps({"v": 2, "days": cached}, protocol=pickle.HIGHEST_PROTOCOL))
            tmp_p.replace(bundle)
        except Exception:
            pass

    return [cached[ds][1] for ds in sorted(valid_dates) if ds in cached]


def _side_stats(trades: list[Last5mTradeRecord]) -> Last30mSideStats:
    n = len(trades)
    if n == 0:
        return Last30mSideStats(
            trades=0, wins=0, win_rate_pct=0.0, avg_credit_limit=0.0,
            limit_pnl=0.0, natural_pnl=0.0, profit_factor=0.0, t_stat=0.0,
        )
    wins = sum(1 for t in trades if t.is_win)
    vals = [t.limit_pnl for t in trades]
    lim_s = sum(vals)
    nat_s = sum(t.natural_pnl for t in trades)
    gp = sum(x for x in vals if x > 0)
    gl = abs(sum(x for x in vals if x <= 0))
    pf = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)
    mean = lim_s / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in vals) / max(1, n - 1)) if n > 1 else 0.0
    tstat = round(mean / (sd / math.sqrt(n)), 2) if sd > 0 else 0.0
    return Last30mSideStats(
        trades=n,
        wins=wins,
        win_rate_pct=round(100.0 * wins / n, 1),
        avg_credit_limit=round(sum(t.credit_limit for t in trades) / n, 2),
        limit_pnl=round(lim_s, 2),
        natural_pnl=round(nat_s, 2),
        profit_factor=pf,
        t_stat=tstat,
    )


def run_last5m_backtest(
    req: Last5mBacktestRequest,
    *,
    cache_dir: Path,
) -> Last5mBacktestResponse:
    """Fast 5-year (2022–2026) Historical Last 5 Mins d-Quote Follow backtest."""
    t_upper = req.ticker.strip().upper() or "SPX"
    days = _load_last5m_index(t_upper, cache_dir)
    if not days:
        today_s = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        return Last5mBacktestResponse(
            ticker=t_upper,
            start_date=req.start_date or today_s,
            end_date=req.end_date or today_s,
            wing_width=req.wing_width,
            otm_cushion_pts=req.otm_cushion_pts,
            bar55_threshold_pts=req.bar55_threshold_pts,
            min_credit_limit=req.min_credit_limit,
            dquote_filter=req.dquote_filter,
            side_mode=req.side_mode,
            triple_conflict_mode=req.triple_conflict_mode,
            skip_month_end=req.skip_month_end,
            require_contango=req.require_contango,
            summary=Last5mBacktestSummary(),
        )

    avail_start, avail_end = days[0]["date"], days[-1]["date"]
    target = [
        d
        for d in days
        if (req.start_date is None or d["date"] >= req.start_date)
        and (req.end_date is None or d["date"] <= req.end_date)
    ]

    trades: list[Last5mTradeRecord] = []
    equity: list[Last30mEquityPoint] = []
    yr_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})
    mo_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})

    cum_lim = cum_nat = peak_eq = max_dd = 0.0
    cur_consec = max_consec = 0
    ks_records: list[dict[str, Any]] = []
    ks_latched = False
    ks_reason: Optional[str] = None
    ks_at: Optional[str] = None
    ks_skipped = 0

    for d in target:
        ds = d["date"]
        is_me = bool(d["is_month_end"])
        vix_v = float(d["vix"])
        vix1d_v = float(d["vix1d"])
        contango = vix_v > 0.0 and vix1d_v > 0.0 and vix1d_v < vix_v

        if req.skip_month_end and is_me:
            continue
        if req.require_contango and not contango:
            continue

        s49 = float(d["spot_1449"])
        s54 = float(d["spot_1454"])
        s55_cl = float(d["spot_1455_close"])
        s56 = float(d["spot_1456"])
        moc_pre = round(s54 - s49, 2)
        bar55 = round(s55_cl - s54, 2)
        if abs(bar55) < req.bar55_threshold_pts:
            continue

        dq_type = classify_dquote_type(moc_pre, bar55)
        if req.dquote_filter != "ALL" and dq_type != req.dquote_filter:
            continue

        is_bull = bar55 > 0.0
        if req.side_mode == "BULL_PUT_ONLY" and not is_bull:
            continue
        if req.side_mode == "BEAR_CALL_ONLY" and is_bull:
            continue

        day_open_v = float(d.get("day_open", 0.0))
        net_gex_v = float(d.get("net_gex", 0.0))
        triple_conflict = is_triple_conflict_reversal(
            dquote_type=dq_type,
            bar55_pts=bar55,
            spot_1454=s54,
            day_open=day_open_v if day_open_v > 0.0 else None,
            net_gex=net_gex_v if "net_gex" in d else None,
        )
        if triple_conflict and req.triple_conflict_mode == "SKIP":
            continue
        eff_otm = (
            max(req.otm_cushion_pts, LAST5M_TRIPLE_CONFLICT_OTM_CUSHION)
            if (triple_conflict and req.triple_conflict_mode == "STEP_OUT_10PT")
            else req.otm_cushion_pts
        )
        stepped_out_10pt = bool(
            triple_conflict and req.triple_conflict_mode == "STEP_OUT_10PT" and eff_otm > req.otm_cushion_pts
        )

        picked = price_last5m_credit_spread(
            d["z_chain"],
            is_bull=is_bull,
            spot_1456=s56,
            expiration=d["expiration"],
            ticker=t_upper,
            wing_width=req.wing_width,
            otm_cushion_pts=eff_otm,
            min_credit_limit=req.min_credit_limit,
            fee_per_leg=req.fee_per_leg,
        )
        if picked is None:
            continue

        settle = float(d["settle_spot"])
        payout, lim_p, nat_p = _settle_spread_pnl(
            right=picked["right"],
            short_strike=picked["short_strike"],
            long_strike=picked["long_strike"],
            credit_limit=picked["credit_limit"],
            credit_natural=picked["credit_natural"],
            settle_spot=settle,
            fee_per_leg=req.fee_per_leg,
        )
        if req.enforce_kill_switch and ks_latched:
            # Shadow-track hypothetical trade while halted so rolling window can auto-rearm
            ks_skipped += 1
            ks_records.append(
                {
                    "date": ds,
                    "natural_pnl": nat_p,
                    "is_win": nat_p > 0.0,
                }
            )
            ks_records = ks_records[-LAST5M_KS_WINDOW_SIZE:]
            if _evaluate_last5m_kill_switch(ks_records).status != "STAND_DOWN":
                ks_latched = False
            continue
        is_win = lim_p > 0.0
        cum_lim = round(cum_lim + lim_p, 2)
        cum_nat = round(cum_nat + nat_p, 2)
        peak_eq = max(peak_eq, cum_lim)
        max_dd = max(max_dd, round(peak_eq - cum_lim, 2))
        if is_win:
            cur_consec = 0
        else:
            cur_consec += 1
            max_consec = max(max_consec, cur_consec)

        yk, mk = ds[:4], ds[:7]
        for mp_d, key_s in ((yr_map, yk), (mo_map, mk)):
            mp_d[key_s]["trades"] += 1
            mp_d[key_s]["wins"] += 1 if is_win else 0
            mp_d[key_s]["lim"] += lim_p
            mp_d[key_s]["nat"] += nat_p

        trades.append(
            Last5mTradeRecord(
                date=ds,
                direction=picked["direction"],
                right=picked["right"],
                dquote_type=dq_type,
                day_open=round(day_open_v, 2),
                net_gex=round(net_gex_v, 2),
                triple_conflict=triple_conflict,
                stepped_out_10pt=stepped_out_10pt,
                spot_1449=s49,
                spot_1454=s54,
                spot_1456=s56,
                moc_pre_pts=moc_pre,
                bar55_pts=bar55,
                settle_spot=settle,
                vix=vix_v,
                vix1d=vix1d_v,
                is_contango=contango,
                is_month_end=is_me,
                short_strike=picked["short_strike"],
                long_strike=picked["long_strike"],
                wing_width=picked["wing_width"],
                otm_cushion_pts=picked["otm_cushion_pts"],
                credit_limit=picked["credit_limit"],
                credit_natural=picked["credit_natural"],
                max_risk_contract=picked["max_risk_contract"],
                payout=payout,
                limit_pnl=lim_p,
                natural_pnl=nat_p,
                cumulative_limit_pnl=cum_lim,
                is_win=is_win,
            )
        )
        equity.append(
            Last30mEquityPoint(
                date=ds,
                daily_limit_pnl=lim_p,
                cumulative_limit_pnl=cum_lim,
                cumulative_natural_pnl=cum_nat,
                strategy=picked["direction"],
                is_win=is_win,
            )
        )
        ks_records.append(
            {
                "date": ds,
                "natural_pnl": nat_p,
                "is_win": nat_p > 0.0,
            }
        )
        ks_records = ks_records[-LAST5M_KS_WINDOW_SIZE:]
        if req.enforce_kill_switch and not ks_latched:
            ks_eval = _evaluate_last5m_kill_switch(ks_records)
            if ks_eval.status == "STAND_DOWN":
                ks_latched = True
                ks_reason = ks_eval.tripped_reason
                ks_at = ds

    n = len(trades)
    wins = sum(1 for t in trades if t.is_win)
    lims = [t.limit_pnl for t in trades]
    nats = [t.natural_pnl for t in trades]
    gp, gl = sum(x for x in lims if x > 0), abs(sum(x for x in lims if x <= 0))
    pf = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)
    gpn, gln = sum(x for x in nats if x > 0), abs(sum(x for x in nats if x <= 0))
    pfn = round(gpn / gln, 2) if gln > 0 else (99.0 if gpn > 0 else 0.0)
    mean_l = sum(lims) / n if n > 0 else 0.0
    sd_l = math.sqrt(sum((x - mean_l) ** 2 for x in lims) / max(1, n - 1)) if n > 1 else 0.0
    t_stat = round(mean_l / (sd_l / math.sqrt(n)), 2) if sd_l > 0 else 0.0

    yearly = [
        Last30mPeriodPnl(
            period=k, trades=v["trades"], wins=v["wins"],
            limit_pnl=round(v["lim"], 2), natural_pnl=round(v["nat"], 2),
        )
        for k, v in sorted(yr_map.items())
    ]
    monthly = [
        Last30mPeriodPnl(
            period=k, trades=v["trades"], wins=v["wins"],
            limit_pnl=round(v["lim"], 2), natural_pnl=round(v["nat"], 2),
        )
        for k, v in sorted(mo_map.items())
    ]

    summary = Last5mBacktestSummary(
        total_days_scanned=len(target),
        total_trades=n,
        skipped_days=max(0, len(target) - n),
        wins=wins,
        losses=n - wins,
        win_rate_pct=round(100.0 * wins / n, 1) if n > 0 else 0.0,
        avg_credit_limit=round(sum(t.credit_limit for t in trades) / n, 2) if n > 0 else 0.0,
        avg_credit_natural=round(sum(t.credit_natural for t in trades) / n, 2) if n > 0 else 0.0,
        total_limit_pnl=round(sum(lims), 2),
        total_natural_pnl=round(sum(nats), 2),
        avg_trade_limit_pnl=round(mean_l, 2),
        profit_factor=pf,
        profit_factor_natural=pfn,
        max_drawdown=round(max_dd, 2),
        t_stat=t_stat,
        green_years=sum(1 for y in yearly if y.limit_pnl > 0),
        total_years=len(yearly),
        green_months=sum(1 for m in monthly if m.limit_pnl > 0),
        total_months=len(monthly),
        max_consecutive_losses=max_consec,
        kill_switch_skipped=ks_skipped,
        bull_put=_side_stats([t for t in trades if t.direction == "BULL_PUT_SPREAD"]),
        bear_call=_side_stats([t for t in trades if t.direction == "BEAR_CALL_SPREAD"]),
        accel=_side_stats([t for t in trades if t.dquote_type == "ACCEL"]),
        reversal=_side_stats([t for t in trades if t.dquote_type == "REVERSAL"]),
        fresh=_side_stats([t for t in trades if t.dquote_type == "FRESH"]),
    )

    final_ks = _evaluate_last5m_kill_switch(
        ks_records,
        latched_tripped=ks_latched if req.enforce_kill_switch else False,
        latched_reason=ks_reason if req.enforce_kill_switch else None,
        latched_at=ks_at if req.enforce_kill_switch else None,
    )

    return Last5mBacktestResponse(
        ticker=t_upper,
        start_date=target[0]["date"] if target else avail_start,
        end_date=target[-1]["date"] if target else avail_end,
        available_start_date=avail_start,
        available_end_date=avail_end,
        wing_width=req.wing_width,
        otm_cushion_pts=req.otm_cushion_pts,
        bar55_threshold_pts=req.bar55_threshold_pts,
        min_credit_limit=req.min_credit_limit,
        dquote_filter=req.dquote_filter,
        side_mode=req.side_mode,
        triple_conflict_mode=req.triple_conflict_mode,
        skip_month_end=req.skip_month_end,
        require_contango=req.require_contango,
        enforce_kill_switch=req.enforce_kill_switch,
        kill_switch=final_ks,
        summary=summary,
        yearly=yearly,
        monthly=monthly,
        equity_curve=equity,
        trades=list(reversed(trades)),
    )
