"""Last 10 Mins — Dedicated 14:51 CST Post-MOC Imbalance Follow Live, Simulated & Historical Engine.

Mirrors the live Option A Post-MOC logic from predicted_close.py (Skip Month-End + VIX1D < VIX Contango +
|14:51 − 14:49| >= ±3.5 pt shock -> 10-Wide Credit Spread held 9m to 15:00 CST European cash settlement)
with dedicated Simulated minute-by-minute replay (14:40–15:00 CST) and fast 5-year Historical backtesting.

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
    Last10mBacktestRequest,
    Last10mBacktestResponse,
    Last10mBacktestSummary,
    Last10mKillSwitchState,
    Last10mLiveResponse,
    Last10mSimFrame,
    Last10mSimPositionState,
    Last10mSimRequest,
    Last10mSimResponse,
    Last10mTradeRecord,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    Last30mSideStats,
    PostMocSignal,
    PostMocTriggeredAlert,
    RawMarketSnapshot,
)
from app.predicted_close import (
    POST_MOC_BAR50_MINS,
    POST_MOC_BASE_MINS,
    POST_MOC_CUTOFF_SECS,
    POST_MOC_MIN_1450_BAR_PTS,
    POST_MOC_SHOCK_THRESHOLD,
    POST_MOC_SL_MULT,
    POST_MOC_TRIGGER_MINS,
    POST_MOC_WING_WIDTH,
    _ceil5,
    _fk,
    _floor5,
    build_post_moc_signal,
    evaluate_post_moc_live_status,
    is_month_end_trading_day,
    list_predicted_close_dates,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")
LAST10M_SIM_START_MINS = 14 * 60 + 40   # 14:40 CST (20-minute window into 15:00 close)
LAST10M_INDEX_DIRNAME = ".last10m_index_v1"

# Tight Sniper Rolling 10-Trade Edge-Decay Kill Switch (< -$600 Natural OR < 50% WR, min 4 trades)
LAST10M_KS_WINDOW_SIZE = 10
LAST10M_KS_MIN_TRADES = 4
LAST10M_KS_MIN_PNL = -600.0
LAST10M_KS_MIN_WR = 50.0


def _evaluate_last10m_kill_switch(
    records: list[dict[str, Any]],
    latched_tripped: bool = False,
    latched_reason: Optional[str] = None,
    latched_at: Optional[str] = None,
    updated_at: Optional[str] = None,
) -> Last10mKillSwitchState:
    win_recs = records[-LAST10M_KS_WINDOW_SIZE:]
    n = len(win_recs)
    roll_pnl = round(sum(float(r.get("natural_pnl", 0.0)) for r in win_recs), 2)
    wins = sum(1 for r in win_recs if bool(r.get("is_win", False)))
    roll_wr = round((wins / n) * 100.0, 1) if n > 0 else 0.0
    last_d = str(win_recs[-1].get("date")) if n > 0 and win_recs[-1].get("date") else None

    breaches: list[str] = []
    if n >= LAST10M_KS_MIN_TRADES:
        if roll_pnl < LAST10M_KS_MIN_PNL:
            breaches.append(f"Rolling {n}t Nat PnL ${roll_pnl:+,.0f} < -${abs(LAST10M_KS_MIN_PNL):,.0f}")
        if roll_wr < LAST10M_KS_MIN_WR:
            breaches.append(f"Rolling {n}t WR {roll_wr:.1f}% < {LAST10M_KS_MIN_WR:.0f}%")

    tripped = bool(breaches) or latched_tripped
    reason = " · ".join(breaches) if breaches else latched_reason
    return Last10mKillSwitchState(
        status="STAND_DOWN" if tripped else "ARMED",
        window_size=LAST10M_KS_WINDOW_SIZE,
        min_trades_to_trip=LAST10M_KS_MIN_TRADES,
        trades_in_window=n,
        rolling_natural_pnl=roll_pnl,
        rolling_win_rate_pct=roll_wr,
        min_pnl_threshold_usd=LAST10M_KS_MIN_PNL,
        min_wr_threshold_pct=LAST10M_KS_MIN_WR,
        tripped_reason=reason if tripped else None,
        tripped_at=latched_at if tripped else None,
        last_trade_date=last_d,
        updated_at=updated_at,
    )


class Last10mKillSwitchManager:
    """Thread-safe, JSON-persisted Rolling 10-Trade Edge-Decay Kill Switch for Post-MOC 14:51."""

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

        raw = safe_read_json(self._path, context="Last10mKillSwitchManager")
        if isinstance(raw, dict):
            recs = raw.get("records")
            if isinstance(recs, list):
                self._records = recs[-LAST10M_KS_WINDOW_SIZE:]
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
                "records": self._records[-LAST10M_KS_WINDOW_SIZE:],
                "latched_tripped": self._latched_tripped,
                "latched_reason": self._latched_reason,
                "latched_at": self._latched_at,
                "updated_at": self._updated_at,
                "rearm_watermark_date": self._rearm_watermark_date,
            }
            atomic_write_json(self._path, payload)
        except Exception:
            pass

    def get_state(self) -> Last10mKillSwitchState:
        with self._lock:
            return _evaluate_last10m_kill_switch(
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
    ) -> Last10mKillSwitchState:
        with self._lock:
            self._records = [r for r in self._records if r.get("date") != trade_date]
            self._records.append(
                {
                    "date": trade_date,
                    "natural_pnl": round(float(natural_pnl), 2),
                    "is_win": bool(natural_pnl > 0.0) if is_win is None else bool(is_win),
                }
            )
            self._records = self._records[-LAST10M_KS_WINDOW_SIZE:]
            now_iso = datetime.now(timezone.utc).isoformat()
            self._updated_at = now_iso
            st = _evaluate_last10m_kill_switch(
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
            return _evaluate_last10m_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )

    def rehydrate_from_backtest(self, cache_dir: Path, ticker: str = "SPX") -> Last10mKillSwitchState:
        try:
            bt = run_last10m_backtest(
                Last10mBacktestRequest(ticker=ticker, side_mode="BEAR_CALL_ONLY", enforce_kill_switch=False),
                cache_dir=cache_dir,
            )
        except Exception:
            return self.get_state()
        chrono = list(reversed(bt.trades))[-LAST10M_KS_WINDOW_SIZE:]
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
            st = _evaluate_last10m_kill_switch(self._records, latched_tripped=False, updated_at=now_iso)
            self._latched_tripped = st.status == "STAND_DOWN"
            self._latched_reason = st.tripped_reason
            self._latched_at = now_iso if self._latched_tripped else None
            self._save_locked()
            return _evaluate_last10m_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )

    def rearm(self) -> Last10mKillSwitchState:
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()
        today_cst = now_utc.astimezone(CENTRAL_TZ).date().isoformat()
        with self._lock:
            max_rec = max((str(r.get("date") or "")[:10] for r in self._records), default="")
            self._rearm_watermark_date = max(self._rearm_watermark_date or "", max_rec, today_cst)
            self._latched_tripped = False
            self._latched_reason = None
            self._latched_at = None
            st = _evaluate_last10m_kill_switch(self._records, updated_at=now_iso)
            if st.status == "STAND_DOWN":
                self._records = []
            self._updated_at = now_iso
            self._save_locked()
            return _evaluate_last10m_kill_switch(self._records, updated_at=self._updated_at)

    def set_manual_override(self, stand_down: bool, reason: Optional[str] = None) -> Last10mKillSwitchState:
        with self._lock:
            now_iso = datetime.now(timezone.utc).isoformat()
            self._latched_tripped = bool(stand_down)
            self._latched_reason = (reason or "Manual operator STAND_DOWN") if stand_down else None
            self._latched_at = now_iso if stand_down else None
            self._updated_at = now_iso
            self._save_locked()
            return _evaluate_last10m_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )

_L10_CACHE_LOCK = threading.Lock()
_L10_DAY_INDEX_MEM: dict[str, dict[str, tuple[int, dict[str, Any]]]] = {}


def _pick_custom_post_moc_spread(
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    *,
    is_bull: bool,
    spot_1451: float,
    expiration: str,
    ticker: str,
    wing_width: float,
    otm_cushion_pts: float,
    fee_per_leg: float,
) -> Optional[dict[str, Any]]:
    """Price a Post-MOC credit spread with arbitrary wing_width and optional OTM cushion (0pt ATM or +5pt OTM)."""
    right = "P" if is_bull else "C"
    direction = "BULL_PUT_SPREAD" if is_bull else "BEAR_CALL_SPREAD"
    base_sk = _floor5(spot_1451) if is_bull else _ceil5(spot_1451)
    sk = round(base_sk - otm_cushion_pts, 2) if is_bull else round(base_sk + otm_cushion_pts, 2)
    lk = round(sk - wing_width, 2) if is_bull else round(sk + wing_width, 2)

    side = z_chain.get(right) or {}
    if sk not in side or lk not in side:
        return None
    sb, sa, sm, _ = side[sk]
    lb, la, lm, _ = side[lk]
    if sb < 0.05 or sa < sb or la < lb:
        return None
    cr_mid = round(sm - lm, 2)
    if cr_mid <= 0.10 or cr_mid >= wing_width * 0.95:
        return None
    sp_cost = max(0.05, sa - sb) + max(0.05, la - lb)
    cr_lim = round(max(0.05, cr_mid - 0.25 * sp_cost), 2)
    cr_nat = round(max(0.0, sb - la), 2)
    fees = round(2.0 * fee_per_leg, 2)
    net_cr = round(cr_lim * 100.0 - fees, 2)
    max_risk = round(max(1.0, (wing_width - cr_lim) * 100.0 + fees), 2)
    be = round(sk - cr_lim, 2) if is_bull else round(sk + cr_lim, 2)
    sl_debit = round(min(wing_width - 0.10, cr_lim * POST_MOC_SL_MULT), 2)
    strat_lbl = "BULL PUT" if is_bull else "BEAR CALL"
    cush_lbl = f"+{int(otm_cushion_pts)}pt OTM" if otm_cushion_pts > 0 else "ATM"
    ticket = (
        f"POST-MOC ({cush_lbl}) {strat_lbl} 1x {ticker} {expiration} • "
        f"SELL {_fk(sk)}{right} / BUY {_fk(lk)}{right} ({int(wing_width)}-Wide) "
        f"@ ${cr_lim:.2f} Limit Credit (Nat ${cr_nat:.2f}, Risk ${max_risk:.0f}, 3.0× SL ${sl_debit:.2f}) • "
        f"Hold 9m to 15:00 CST Cash Settle"
    )
    return {
        "direction": direction,
        "right": right,
        "short_strike": sk,
        "long_strike": lk,
        "wing_width": wing_width,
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


def evaluate_last10m_live(
    *,
    ticker: str = "SPX",
    latest_snapshot: Optional[RawMarketSnapshot] = None,
    spot_1449: Optional[float] = None,
    spot_1450: Optional[float] = None,
    day_open: Optional[float] = None,
    triggered_post_moc: Optional[PostMocTriggeredAlert] = None,
    webhooks_configured: bool = False,
    now_utc: Optional[datetime] = None,
    kill_switch_state: Optional[Last10mKillSwitchState] = None,
) -> Last10mLiveResponse:
    """Dedicated Live Last 10 Mins (14:51 CST Post-MOC) evaluation mirroring SPX Close & Post-MOC Option A+ 1:1."""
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
    is_contango = vix > 0.0 and vix1d > 0.0 and vix1d < vix
    is_me = is_month_end_trading_day(s_date)

    if triggered_post_moc is not None and triggered_post_moc.session_date == s_date:
        sig = triggered_post_moc.signal
    elif latest_snapshot is not None:
        sig = evaluate_post_moc_live_status(
            ticker=t_upper,
            latest_snapshot=latest_snapshot,
            spot_1449=spot_1449,
            spot_1450=spot_1450,
            day_open=day_open,
            triggered_post_moc=triggered_post_moc,
        )
    else:
        sig = PostMocSignal(
            status="NO_DATA",
            session_date=s_date,
            headline="Awaiting live SPX feed",
            detail="Connect live ThetaData feed during US RTH to monitor the 14:49→14:51 CST NYSE MOC shock.",
        )

    mins_to_trig = max(0, POST_MOC_TRIGGER_MINS - cur_mins) if cur_mins < POST_MOC_TRIGGER_MINS else 0
    in_window = (POST_MOC_TRIGGER_MINS * 60) <= cur_secs < POST_MOC_CUTOFF_SECS
    shock_val = sig.moc_shock_pts
    ref_49 = sig.spot_1449 if sig.spot_1449 is not None else spot_1449
    ref_51 = sig.spot_1451 if sig.spot_1451 is not None else (spot if spot > 0 else None)
    day_chg = round((ref_49 if ref_49 is not None else spot) - day_open, 2) if (day_open is not None and day_open > 0 and spot > 0) else None
    moc_bar_pts = round(ref_51 - spot_1450, 2) if (spot_1450 is not None and ref_51 is not None) else None

    g_me = Last30mGateItem(
        key="month_end",
        label="Not Month-End Rebalance",
        status="FAIL" if is_me else "PASS",
        value="MONTH-END" if is_me else "Normal Day",
        detail=(
            "Final trading day of the month — skipped by Option A+ guard (5-yr 66.7% WR, -$1,317 net)."
            if is_me
            else "Clear of month-end NYSE closing auction rebalance fades."
        ),
    )
    g_contango = Last30mGateItem(
        key="contango",
        label="VIX Term Structure (VIX1D < VIX)",
        status="PASS" if is_contango else "FAIL",
        value=f"VIX1D {vix1d:.1f} vs VIX {vix:.1f}" if (vix > 0 and vix1d > 0) else "Awaiting VIX",
        detail=(
            "Contango confirmed — Option A+ regime (85.7% 5-yr WR, PF 2.70, Max DD $950)."
            if is_contango
            else "VIX Backwardation (VIX1D ≥ VIX) — Option A+ stands down (69.0% WR in backwardation)."
        ),
    )
    g_clock = Last30mGateItem(
        key="clock",
        label="14:49 Base → 14:51 Trigger",
        status="PASS" if (in_window or sig.status in ("SIGNAL_FIRED", "SETTLED")) else ("WAIT" if cur_mins < POST_MOC_TRIGGER_MINS else "FAIL"),
        value=dt_cst.strftime("%H:%M:%S CST"),
        detail=(
            "Active 14:51–14:53 CST Post-MOC trigger window."
            if in_window
            else (f"Locks 14:49:00 & 14:50:00 CST anchors; fires at 14:51 CST (T-{mins_to_trig}m)." if cur_mins < POST_MOC_TRIGGER_MINS else "14:54 CST cutoff passed.")
        ),
    )
    shock_pass = shock_val is not None and abs(shock_val) >= POST_MOC_SHOCK_THRESHOLD
    g_shock = Last30mGateItem(
        key="shock",
        label=f"|14:51 − 14:49 Shock| ≥ ±{POST_MOC_SHOCK_THRESHOLD:.1f} pts",
        status="PASS" if shock_pass else ("WAIT" if cur_secs < POST_MOC_CUTOFF_SECS else "FAIL"),
        value=f"{shock_val:+.2f} pts" if shock_val is not None else "Pending 14:49",
        detail=(
            f"NYSE MOC imbalance wave detected ({'BUY WAVE → BULL PUT' if (shock_val or 0) > 0 else 'SELL WAVE → BEAR CALL'})."
            if shock_pass
            else f"Requires ≥ ±{POST_MOC_SHOCK_THRESHOLD:.1f} pt impulse across 14:49→14:51 CST."
        ),
    )

    if shock_val is not None and abs(shock_val) >= POST_MOC_SHOCK_THRESHOLD and moc_bar_pts is not None:
        bar_al = round((1.0 if shock_val > 0 else -1.0) * moc_bar_pts, 2)
        bar_pass = bar_al >= POST_MOC_MIN_1450_BAR_PTS
        g_bar50 = Last30mGateItem(
            key="moc_bar50",
            label=f"True 14:50 MOC Bar ≥ {POST_MOC_MIN_1450_BAR_PTS:.1f} pts",
            status="PASS" if bar_pass else "FAIL",
            value=f"{bar_al:+.2f} pts",
            detail=(
                "Confirmed real 14:50 NYSE MOC bar impulse (not pre-14:50 drift)."
                if bar_pass
                else f"Blocked: actual 14:50→14:51 bar ({bar_al:+.2f} pts) below {POST_MOC_MIN_1450_BAR_PTS:.1f} pt gate."
            ),
        )
    else:
        g_bar50 = Last30mGateItem(
            key="moc_bar50",
            label=f"True 14:50 MOC Bar ≥ {POST_MOC_MIN_1450_BAR_PTS:.1f} pts",
            status="WAIT",
            value=f"{moc_bar_pts:+.2f} pts" if moc_bar_pts is not None else "Pending 14:50",
            detail="Verifies the 14:50 NYSE release bar contributes ≥ 1.5 pts (blocks 14:49 pre-drift fakes).",
        )

    if shock_val is not None and abs(shock_val) >= POST_MOC_SHOCK_THRESHOLD and day_chg is not None:
        cday_pass = ((1.0 if shock_val > 0 else -1.0) * day_chg) < 0.0
        g_cday = Last30mGateItem(
            key="counter_day",
            label="Counter-Day Surprise Shock",
            status="PASS" if cday_pass else "FAIL",
            value=f"Day {day_chg:+.1f}p vs MOC {shock_val:+.1f}p",
            detail=(
                "Surprise shock opposes day trend — catches dealers offside (85.7% 5-Yr WR, PF 2.70)."
                if cday_pass
                else "Blocked: telegraphed same-day trend shock (high 14:55 d-Quote fade risk)."
            ),
        )
    else:
        bias_hint = (
            ("Seeking BUY MOC (+)" if day_chg < 0 else "Seeking SELL MOC (-)")
            if day_chg is not None
            else "Pending 08:30 Open"
        )
        g_cday = Last30mGateItem(
            key="counter_day",
            label="Counter-Day Surprise Shock",
            status="WAIT",
            value=f"Day {day_chg:+.1f}p · {bias_hint}" if day_chg is not None else "Pending Open",
            detail="Option A+ requires 14:50 MOC shock to oppose the 08:30→14:49 session move.",
        )

    gates = [g_me, g_contango, g_cday, g_bar50, g_clock, g_shock]

    # Bull Put Side Demoted to Paper/Shadow Only — only Bear Call (89.7% WR, PF 4.37, t=+4.83) is Live-Active
    is_bull_put_shadow = (sig.direction == "BULL_PUT_SPREAD") or (
        shock_val is not None and shock_val >= POST_MOC_SHOCK_THRESHOLD
    )
    gates.insert(
        0,
        Last30mGateItem(
            key="side_mode",
            label="Active Side (Bear Call Only)",
            status="FAIL" if is_bull_put_shadow else "PASS",
            value="BULL PUT SHADOW" if is_bull_put_shadow else "BEAR CALL ONLY",
            detail=(
                "Bull Put demoted to Paper/Shadow Only (t=+1.52, negative 2023 OOS). Live alerts blocked on BUY MOC waves."
                if is_bull_put_shadow
                else "Live mode locked to Bear Call Credit Spreads (89.7% WR, PF 4.37, t=+4.83, DD -$803). Bull Put is Paper/Shadow Only."
            ),
        ),
    )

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
            else "Rolling 10-trade Natural PnL < -$600 or WR < 50%."
        )
    elif is_bull_put_shadow:
        readiness = "STAND_DOWN"
        headline = "STAND DOWN — Bull Put Demoted to Paper / Shadow Only"
        subheadline = "BUY MOC wave detected, but live Post-MOC is locked to Bear Call Only (89.7% WR, PF 4.37, t=+4.83)."
    elif sig.status in ("SIGNAL_FIRED", "SETTLED"):
        readiness = "ACTIONABLE"
    elif sig.status in ("WAITING_1449", "WATCHING_SHOCK"):
        readiness = "READY_BEFORE_WINDOW"
    elif sig.status == "NO_DATA":
        readiness = "NO_DATA"
    elif "window closed" in sig.headline.lower():
        readiness = "POST_WINDOW"
    else:
        readiness = "STAND_DOWN"

    return Last10mLiveResponse(
        ticker=t_upper,
        timestamp=ref_utc.isoformat(),
        time_cst=dt_cst.strftime("%H:%M:%S CST"),
        session_date=s_date,
        source=source,
        readiness=readiness,
        headline=headline,
        subheadline=subheadline,
        minutes_to_trigger=mins_to_trig if cur_mins < POST_MOC_TRIGGER_MINS else 0,
        spot=spot,
        vix=vix,
        vix1d=vix1d,
        is_contango=is_contango,
        is_month_end=is_me,
        spot_1449=ref_49,
        spot_1450=spot_1450,
        spot_1451=sig.spot_1451,
        day_open=day_open,
        day_change_pts=day_chg,
        moc_shock_pts=sig.moc_shock_pts,
        moc_bar_pts=moc_bar_pts,
        shock_threshold_pts=sig.shock_threshold_pts,
        min_moc_bar_pts=POST_MOC_MIN_1450_BAR_PTS,
        kill_switch=kill_switch_state,
        gates=gates,
        signal=sig,
        triggered_alert=triggered_post_moc if (triggered_post_moc and triggered_post_moc.session_date == s_date) else None,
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


def simulate_last10m_day(
    req: Last10mSimRequest,
    *,
    cache_dir: Path,
    live_ticks_dir: Path,
) -> Last10mSimResponse:
    """Minute-by-minute 14:40–15:00 CST replay of the 14:51 CST Post-MOC Imbalance Follow trade."""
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

    sim_bars: list[tuple[int, int, str, dict[str, Any]]] = []
    day_open_px: Optional[float] = None
    for r in bars_df.iter_rows(named=True):
        ep = int(r["bar_epoch"])
        dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        m = dt_c.hour * 60 + dt_c.minute
        if day_open_px is None and m >= 510:
            day_open_px = round(float(r.get("open", r["close"])), 2)
        if LAST10M_SIM_START_MINS <= m <= 15 * 60:
            sim_bars.append((m, ep, dt_c.strftime("%H:%M CST"), r))

    if not sim_bars:
        raise LookupError(f"No 14:40–15:00 CST bars available for {t_upper} {d_str}.")

    wanted_eps = sorted({ep for _, ep, _, _ in sim_bars} | {ep + 60 for _, ep, _, _ in sim_bars})
    ch_sub = pl.scan_parquet(cp).filter(pl.col("bar_epoch").is_in(wanted_eps)).collect()
    avail_eps = set(int(x) for x in ch_sub["bar_epoch"].unique().to_list()) if not ch_sub.is_empty() else set()
    z_by_ep: dict[int, tuple[str, dict[str, dict[float, tuple[float, float, float, float]]]]] = {}
    for ep in avail_eps:
        z_by_ep[ep] = _extract_0dte_chain_dict(ch_sub.filter(pl.col("bar_epoch") == ep))

    is_me = is_month_end_trading_day(d_str)
    settle_spot = round(float(sim_bars[-1][3]["close"]), 2)
    spot_1449: Optional[float] = None
    spot_1450: Optional[float] = None
    spot_1451: Optional[float] = None
    moc_shock: Optional[float] = None

    pos_info: Optional[dict[str, Any]] = None
    entry_idx: Optional[int] = None
    entry_time = ""
    entry_spot = 0.0
    last_mark_debit = 0.0
    peak_pnl = -1e9
    trough_pnl = 1e9
    fees = round(2.0 * req.fee_per_leg, 2)

    frames: list[Last10mSimFrame] = []
    for idx, (m, ep, t_cst, r) in enumerate(sim_bars):
        sp_open = round(float(r.get("open", r["close"])), 2)
        sp_close = round(float(r["close"]), 2)
        vix_v = round(float(r.get("vix", 0.0)), 2)
        vix1d_v = round(float(r.get("vix1d", 0.0)), 2)
        contango = vix_v > 0.0 and vix1d_v > 0.0 and vix1d_v < vix_v

        if m == POST_MOC_BASE_MINS and spot_1449 is None:
            spot_1449 = sp_open
        if m == POST_MOC_BAR50_MINS and spot_1450 is None:
            spot_1450 = sp_open

        live_shock = round(sp_close - spot_1449, 2) if spot_1449 is not None else None
        c_ep = (ep + 60) if (ep + 60) in z_by_ep else (ep if ep in z_by_ep else None)
        exp_s, z_ch = z_by_ep[c_ep] if c_ep is not None else (d_str, {"C": {}, "P": {}})

        frame_sig: Optional[PostMocSignal] = None
        # Trigger evaluation right at 14:51:00 CST (end of 14:50 bar / open of 14:51 bar)
        if m == POST_MOC_TRIGGER_MINS and spot_1449 is not None and spot_1451 is None:
            spot_1451 = sp_open
            moc_shock = round(spot_1451 - spot_1449, 2)
            # Check side filter & Option A+ guards
            is_bull = moc_shock > 0.0
            side_ok = (
                req.side_mode == "BOTH"
                or (req.side_mode == "BULL_PUT_ONLY" and is_bull)
                or (req.side_mode == "BEAR_CALL_ONLY" and not is_bull)
            )
            c_ep_entry = ep if ep in z_by_ep else c_ep
            exp_e, z_ch_e = z_by_ep[c_ep_entry] if c_ep_entry is not None else (d_str, {"C": {}, "P": {}})
            frame_sig = build_post_moc_signal(
                session_date=d_str,
                ticker=t_upper,
                spot_1449=spot_1449,
                spot_1451=spot_1451,
                z_chain_1451=z_ch_e,
                expiration=exp_e or d_str,
                triggered_time_cst="14:51:00 CST",
                actual_close=None,
                wing_width=req.wing_width,
                shock_threshold=req.shock_threshold_pts,
                fee_per_leg=req.fee_per_leg,
                vix=vix_v,
                vix1d=vix1d_v,
                day_open=day_open_px,
                spot_1450=spot_1450,
                skip_month_end=req.skip_month_end,
                require_contango=req.require_contango,
                require_counter_day_trend=req.require_counter_day_trend,
                min_moc_bar_pts=req.min_moc_bar_pts,
            )
            if (
                pos_info is None
                and side_ok
                and frame_sig.status == "SIGNAL_FIRED"
            ):
                picked = _pick_custom_post_moc_spread(
                    z_ch_e,
                    is_bull=is_bull,
                    spot_1451=spot_1451,
                    expiration=exp_e or d_str,
                    ticker=t_upper,
                    wing_width=req.wing_width,
                    otm_cushion_pts=req.otm_cushion_pts,
                    fee_per_leg=req.fee_per_leg,
                )
                if picked is not None:
                    pos_info = picked
                    entry_idx = idx
                    entry_time = "14:51:00 CST"
                    entry_spot = spot_1451
                    last_mark_debit = picked["credit_limit"]
                    peak_pnl = 0.0
                    trough_pnl = 0.0

        pos_state: Optional[Last10mSimPositionState] = None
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
                pos_state = Last10mSimPositionState(
                    status="SETTLED",
                    entry_time_cst=entry_time,
                    entry_spot=entry_spot,
                    moc_shock_pts=moc_shock or 0.0,
                    direction=pos_info["direction"],
                    right=pos_info["right"],
                    short_strike=pos_info["short_strike"],
                    long_strike=pos_info["long_strike"],
                    wing_width=pos_info["wing_width"],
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
                pos_state = Last10mSimPositionState(
                    status="OPEN",
                    entry_time_cst=entry_time,
                    entry_spot=entry_spot,
                    moc_shock_pts=moc_shock or 0.0,
                    direction=pos_info["direction"],
                    right=pos_info["right"],
                    short_strike=pos_info["short_strike"],
                    long_strike=pos_info["long_strike"],
                    wing_width=pos_info["wing_width"],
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
            hl = f"ACTIVE {pos_info['direction'].replace('_', ' ')} {_fk(pos_info['short_strike'])}/{_fk(pos_info['long_strike'])}{pos_info['right']}"
        elif m < POST_MOC_BASE_MINS:
            rd = "READY_BEFORE_WINDOW"
            hl = f"PRE-MOC · Locks 14:49 base in {POST_MOC_BASE_MINS - m}m"
        elif m < POST_MOC_TRIGGER_MINS:
            rd = "READY_BEFORE_WINDOW"
            hl = f"WATCHING 14:50 MOC DROP ({live_shock:+.2f} pts)" if live_shock is not None else "WATCHING 14:50 MOC DROP"
        elif frame_sig is not None and "STAND DOWN" in frame_sig.headline:
            rd = "STAND_DOWN"
            hl = frame_sig.headline
        else:
            rd = "POST_WINDOW"
            hl = f"No Qualifying Shock ({moc_shock:+.2f} pts)" if moc_shock is not None else "Post-MOC Window Closed"

        gates = [
            Last30mGateItem(key="month_end", label="Not Month-End", status="FAIL" if (req.skip_month_end and is_me) else "PASS", value="Month-End" if is_me else "OK", detail="Option A calendar guard"),
            Last30mGateItem(key="contango", label="VIX Contango", status="FAIL" if (req.require_contango and not contango) else "PASS", value=f"{vix1d_v:.1f}/{vix_v:.1f}", detail="VIX1D < VIX"),
            Last30mGateItem(
                key="shock",
                label=f"|Shock| ≥ ±{req.shock_threshold_pts:.1f}",
                status="PASS" if (moc_shock is not None and abs(moc_shock) >= req.shock_threshold_pts) else "WAIT",
                value=f"{(moc_shock if moc_shock is not None else live_shock):+.2f}p" if (moc_shock is not None or live_shock is not None) else "—",
                detail="14:49→14:51 impulse",
            ),
        ]

        frames.append(
            Last10mSimFrame(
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
                live_shock_pts=live_shock,
                gates=gates,
                signal=frame_sig,
                position=pos_state,
            )
        )

    final_pos = frames[-1].position if frames else None
    return Last10mSimResponse(
        ticker=t_upper,
        date=d_str,
        source="THETADATA_CACHE",
        available_dates=avail,
        wing_width=req.wing_width,
        shock_threshold_pts=req.shock_threshold_pts,
        otm_cushion_pts=req.otm_cushion_pts,
        skip_month_end=req.skip_month_end,
        require_contango=req.require_contango,
        require_counter_day_trend=req.require_counter_day_trend,
        min_moc_bar_pts=req.min_moc_bar_pts,
        side_mode=req.side_mode,
        is_month_end=is_me,
        day_open=day_open_px,
        total_frames=len(frames),
        entry_frame_index=entry_idx,
        triggered=pos_info is not None,
        direction=pos_info["direction"] if pos_info is not None else None,
        spot_1449=spot_1449,
        spot_1451=spot_1451,
        moc_shock_pts=moc_shock,
        final_settle_spot=settle_spot,
        final_limit_pnl=final_pos.settled_limit_pnl if final_pos is not None else None,
        final_natural_pnl=final_pos.settled_natural_pnl if final_pos is not None else None,
        frames=frames,
    )


def _extract_last10m_day_record(ticker: str, ds: str, cache_dir: Path) -> Optional[dict[str, Any]]:
    """Extract compact 14:49/14:51/15:00 snapshot + 0DTE chain dict for fast multi-year backtesting."""
    day_dir = cache_dir / f"{ticker}_{ds}_1m"
    bp, cp = day_dir / "bars.parquet", day_dir / "chains.parquet"
    if not (bp.exists() and cp.exists()):
        return None
    bars = pl.read_parquet(bp).sort("bar_epoch")
    if bars.is_empty():
        return None
    by_m: dict[int, tuple[int, dict[str, Any]]] = {}
    day_open_px = 0.0
    last_close = 0.0
    last_m = 0
    for r in bars.iter_rows(named=True):
        ep = int(r["bar_epoch"])
        dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        m = dt_c.hour * 60 + dt_c.minute
        if day_open_px <= 0.0 and m >= 510:
            day_open_px = round(float(r.get("open", r["close"])), 2)
        last_close = float(r["close"])
        last_m = m
        if 889 <= m <= 900:
            by_m[m] = (ep, r)
    if last_m < 897 or 889 not in by_m or 890 not in by_m:
        return None

    _, r_49 = by_m[889]
    ep_50, r_50 = by_m[890]
    spot_1449 = round(float(r_49.get("open", r_49["close"])), 2)
    spot_1450 = round(float(r_50.get("open", r_50["close"])), 2)
    if 891 in by_m:
        ep_51, r_51 = by_m[891]
        spot_1451 = round(float(r_51.get("open", r_50["close"])), 2)
    else:
        ep_51 = ep_50 + 60
        spot_1451 = round(float(r_50["close"]), 2)

    ch = pl.scan_parquet(cp).filter(pl.col("bar_epoch").is_in([ep_51, ep_50])).collect()
    if ch.is_empty():
        return None
    use_ep = ep_51 if not ch.filter(pl.col("bar_epoch") == ep_51).is_empty() else ep_50
    exp_s, z_ch = _extract_0dte_chain_dict(ch.filter(pl.col("bar_epoch") == use_ep))
    spot_1454 = round(float(by_m[894][1]["close"]), 2) if 894 in by_m else spot_1451
    bars_55_59: list[tuple[str, float, float, float]] = []
    for mm in range(895, 900):
        if mm in by_m:
            r_m = by_m[mm][1]
            bars_55_59.append(
                (
                    f"14:{mm - 14 * 60:02d} CST",
                    round(float(r_m.get("high", r_m["close"])), 2),
                    round(float(r_m.get("low", r_m["close"])), 2),
                    round(float(r_m["close"]), 2),
                )
            )
    return {
        "date": ds,
        "expiration": exp_s or ds,
        "day_open": day_open_px,
        "spot_1449": spot_1449,
        "spot_1450": spot_1450,
        "spot_1451": spot_1451,
        "spot_1454": spot_1454,
        "bars_55_59": bars_55_59,
        "settle_spot": round(last_close, 2),
        "vix": round(float(r_50.get("vix", 0.0)), 2),
        "vix1d": round(float(r_50.get("vix1d", 0.0)), 2),
        "is_month_end": is_month_end_trading_day(ds),
        "z_chain": z_ch,
    }


def _load_last10m_index(ticker: str, cache_dir: Path) -> list[dict[str, Any]]:
    """Build or load versioned pickle index of 14:51 Post-MOC snapshots across all cached SPX dates."""
    t_upper = ticker.strip().upper() or "SPX"
    idx_dir = cache_dir / LAST10M_INDEX_DIRNAME
    bundle = idx_dir / f"{t_upper}_last10m_v3.pkl"
    cache_key = f"{cache_dir.resolve()}::{t_upper}"

    with _L10_CACHE_LOCK:
        cached = dict(_L10_DAY_INDEX_MEM.get(cache_key) or {})

    if not cached and bundle.exists():
        try:
            raw = pickle.loads(bundle.read_bytes())
            if isinstance(raw, dict) and raw.get("v") == 3 and isinstance(raw.get("days"), dict):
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
            res = list(pool.map(lambda it: (it[0], it[1], _extract_last10m_day_record(t_upper, it[0], cache_dir)), to_build))
        for ds, mt, rec in res:
            if rec is not None:
                cached[ds] = (mt, rec)
                dirty = True

    with _L10_CACHE_LOCK:
        _L10_DAY_INDEX_MEM[cache_key] = cached

    if dirty and cache_dir.exists():
        try:
            idx_dir.mkdir(parents=True, exist_ok=True)
            tmp_p = idx_dir / f".{t_upper}_last10m_{threading.get_ident()}.tmp"
            tmp_p.write_bytes(pickle.dumps({"v": 3, "days": cached}, protocol=pickle.HIGHEST_PROTOCOL))
            tmp_p.replace(bundle)
        except Exception:
            pass

    out = [cached[ds][1] for ds in sorted(valid_dates) if ds in cached]
    return out


def _side_stats(trades: list[Last10mTradeRecord]) -> Last30mSideStats:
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


def run_last10m_backtest(
    req: Last10mBacktestRequest,
    *,
    cache_dir: Path,
) -> Last10mBacktestResponse:
    """Fast 5-year (2022–2026) Historical Post-MOC backtest with Option A defaults and Research Mode overrides."""
    t_upper = req.ticker.strip().upper() or "SPX"
    days = _load_last10m_index(t_upper, cache_dir)
    if not days:
        today_s = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        return Last10mBacktestResponse(
            ticker=t_upper,
            start_date=req.start_date or today_s,
            end_date=req.end_date or today_s,
            wing_width=req.wing_width,
            shock_threshold_pts=req.shock_threshold_pts,
            otm_cushion_pts=req.otm_cushion_pts,
            skip_month_end=req.skip_month_end,
            require_contango=req.require_contango,
            require_counter_day_trend=req.require_counter_day_trend,
            min_moc_bar_pts=req.min_moc_bar_pts,
            side_mode=req.side_mode,
            summary=Last10mBacktestSummary(),
        )

    avail_start, avail_end = days[0]["date"], days[-1]["date"]
    target = [
        d
        for d in days
        if (req.start_date is None or d["date"] >= req.start_date)
        and (req.end_date is None or d["date"] <= req.end_date)
    ]

    trades: list[Last10mTradeRecord] = []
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
        s50 = float(d.get("spot_1450", s49))
        s51 = float(d["spot_1451"])
        d_open = float(d.get("day_open", 0.0))
        shock = round(s51 - s49, 2)
        if abs(shock) < req.shock_threshold_pts:
            continue

        is_bull = shock > 0.0
        sgn = 1.0 if is_bull else -1.0
        moc_bar_al = round(sgn * (s51 - s50), 2)
        is_cday = (sgn * (s49 - d_open) < 0.0) if d_open > 0.0 else True

        if req.min_moc_bar_pts > 0.0 and moc_bar_al < req.min_moc_bar_pts:
            continue
        if req.require_counter_day_trend and d_open > 0.0 and not is_cday:
            continue

        if req.side_mode == "BULL_PUT_ONLY" and not is_bull:
            continue
        if req.side_mode == "BEAR_CALL_ONLY" and is_bull:
            continue

        picked = _pick_custom_post_moc_spread(
            d["z_chain"],
            is_bull=is_bull,
            spot_1451=s51,
            expiration=d["expiration"],
            ticker=t_upper,
            wing_width=req.wing_width,
            otm_cushion_pts=req.otm_cushion_pts,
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
            ks_records = ks_records[-LAST10M_KS_WINDOW_SIZE:]
            if _evaluate_last10m_kill_switch(ks_records).status != "STAND_DOWN":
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

        # Detect NYSE d-Quote Reversal: still OTM/winning at 14:54 CST, then breaches short strike during 14:55–14:59 CST
        spot_54 = float(d.get("spot_1454", s51))
        sk_v = float(picked["short_strike"])
        rt_v = str(picked["right"])
        otm_at_54 = (rt_v == "P" and spot_54 > sk_v) or (rt_v == "C" and spot_54 < sk_v)
        dq_rev = False
        dq_time: Optional[str] = None
        if otm_at_54:
            for t_lbl, b_hi, b_lo, b_cl in d.get("bars_55_59") or []:
                breached = (rt_v == "P" and (b_lo <= sk_v or b_cl <= sk_v)) or (
                    rt_v == "C" and (b_hi >= sk_v or b_cl >= sk_v)
                )
                if breached:
                    dq_rev = True
                    dq_time = t_lbl
                    break

        trades.append(
            Last10mTradeRecord(
                date=ds,
                direction=picked["direction"],
                right=picked["right"],
                day_open=d_open,
                spot_1449=s49,
                spot_1450=s50,
                spot_1451=s51,
                moc_shock_pts=shock,
                moc_bar_pts=moc_bar_al,
                is_counter_day=is_cday,
                settle_spot=settle,
                vix=vix_v,
                vix1d=vix1d_v,
                is_contango=contango,
                is_month_end=is_me,
                short_strike=picked["short_strike"],
                long_strike=picked["long_strike"],
                wing_width=picked["wing_width"],
                credit_limit=picked["credit_limit"],
                credit_natural=picked["credit_natural"],
                max_risk_contract=picked["max_risk_contract"],
                payout=payout,
                limit_pnl=lim_p,
                natural_pnl=nat_p,
                cumulative_limit_pnl=cum_lim,
                is_win=is_win,
                dquote_reversal=dq_rev,
                dquote_reversal_time_cst=dq_time,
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
        ks_records = ks_records[-LAST10M_KS_WINDOW_SIZE:]
        if req.enforce_kill_switch and not ks_latched:
            ks_eval = _evaluate_last10m_kill_switch(ks_records)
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

    summary = Last10mBacktestSummary(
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
    )

    final_ks = _evaluate_last10m_kill_switch(
        ks_records,
        latched_tripped=ks_latched if req.enforce_kill_switch else False,
        latched_reason=ks_reason if req.enforce_kill_switch else None,
        latched_at=ks_at if req.enforce_kill_switch else None,
    )

    return Last10mBacktestResponse(
        ticker=t_upper,
        start_date=target[0]["date"] if target else avail_start,
        end_date=target[-1]["date"] if target else avail_end,
        available_start_date=avail_start,
        available_end_date=avail_end,
        wing_width=req.wing_width,
        shock_threshold_pts=req.shock_threshold_pts,
        otm_cushion_pts=req.otm_cushion_pts,
        skip_month_end=req.skip_month_end,
        require_contango=req.require_contango,
        require_counter_day_trend=req.require_counter_day_trend,
        min_moc_bar_pts=req.min_moc_bar_pts,
        side_mode=req.side_mode,
        enforce_kill_switch=req.enforce_kill_switch,
        kill_switch=final_ks,
        summary=summary,
        yearly=yearly,
        monthly=monthly,
        equity_curve=equity,
        trades=list(reversed(trades)),
    )
