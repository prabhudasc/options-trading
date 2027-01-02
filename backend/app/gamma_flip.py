"""
Dealer Gamma-Flip Cross Core Scalp Desk (Live + Simulated + Historical + Auto Entry/Exit Gmail Alerts).

5-Year Zero-Lookahead Institutional Scalp Edge verified across 1,197 1-minute SPX 0DTE sessions (2022-2026):
  - Triggers 1x/day on the FIRST qualifying Dealer Gamma-Flip cross inside the configured window
    (default Morning-Only 08:55-11:00 CST / 09:55-12:00 ET; configurable to Full-Session 08:55-14:00 CST):
      1. Active Entry Window & Warmup (>= 15 1-minute bars from 08:30 CST)
      2. Active Volatility Regime (VIX >= 16.0)
      3. Causal Dealer Gamma-Flip Cross + Impulse Confirmation:
           * LONG_CALL: prev_close <= prev_gamma_flip & close > gamma_flip & body > +0.35*ATR14 & close > EMA9 & mom5 > +0.70*ATR14
           * LONG_PUT:  prev_close >= prev_gamma_flip & close < gamma_flip & body < -0.35*ATR14 & close < EMA9 & mom5 < -0.70*ATR14
      4. Near-ATM OTM Contract Selection (45D_OTM: 0.38-0.50 delta strictly OTM/ATM; alt 60D_ITM / 30D_OTM)
      5. Liquidity & Optional Risk Cap Guard (spread <= 10% of mid; optional Ask <= $15/$20/$25 max outlay cap)
      6. Locked Core Scalp Bracket (1x/day):
           * Strict Stop Loss: -35% (0.65x entry Ask)
           * Stepped Runner Trail: arms at +40% peak Bid (1.40x), trails 20% from peak with +15% locked floor (max(1.15x, 0.80*peak))
           * Hard Take Profit: +150% (2.50x entry Ask)
           * Time Stop: 45 minutes max hold (or 14:45 CST EOD flatten if earlier)
           * Round-trip commissions: $2.60/contract ($1.30 entry + $1.30 exit)
  - Strictly Polars + Python (zero pandas).
  - Exact zero-lookahead timestamp alignment: bars[i].close completes at T_{i+1}+00s == chains[i+1].
"""
from __future__ import annotations

import json
import math
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from app.last30m import _fmt_gex
from app.long_strangle import is_fomc_month_end_date
from app.midday_butterfly import list_butterfly_simulation_dates
from app.models import (
    AlertEvent,
    GammaFlipBacktestRequest,
    GammaFlipBacktestResponse,
    GammaFlipBacktestSummary,
    GammaFlipCandidate,
    GammaFlipConfig,
    GammaFlipDeltaTier,
    GammaFlipDirection,
    GammaFlipExitReason,
    GammaFlipKillSwitchState,
    GammaFlipLiveResponse,
    GammaFlipSideMode,
    GammaFlipSideStats,
    GammaFlipSimFrame,
    GammaFlipSimPositionState,
    GammaFlipSimRequest,
    GammaFlipSimResponse,
    GammaFlipTradeRecord,
    GammaFlipTriggeredAlert,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    RawMarketSnapshot,
)
from app.quant_engine import compute_gex_metrics

CENTRAL_TZ = ZoneInfo("America/Chicago")

_GF_CACHE_LOCK = threading.Lock()
_GF_DAY_CACHE: dict[tuple[str, str, str], Optional[dict[str, Any]]] = {}
_SMA50_LOCK = threading.Lock()
_SMA50_CACHE: dict[tuple[str, str, int, str], dict[str, tuple[float, float, bool, bool]]] = {}
_SMA50_RAW_SERIES_CACHE: dict[tuple[str, str, int, str], tuple[list[str], list[float]]] = {}

GAMMA_FLIP_SMA_WINDOW = 50
GAMMA_FLIP_SMA_MIN_WARMUP = 10


def _load_daily_close_series(cache_dir: Path, ticker: str = "SPX") -> tuple[list[str], list[float]]:
    """Load sorted (dates, daily_closes) for ticker from cached 1m bars.parquet sessions."""
    from app.cache_manifest import load_daily_closes_fast

    return load_daily_closes_fast(cache_dir, ticker)


def _compute_sma50_map(cache_dir: Path, ticker: str = "SPX") -> dict[str, tuple[float, float, bool, bool]]:
    """Strictly causal map: date -> (prev_day_close, sma50, prev_close <= sma50, has_history)."""
    from app.cache_manifest import list_cached_1m_dates_fast

    if not cache_dir or not cache_dir.exists():
        return {}
    t_up = ticker.strip().upper() or "SPX"
    all_d = list_cached_1m_dates_fast(cache_dir, t_up)
    if not all_d:
        return {}
    sig = (t_up, str(cache_dir.resolve()), len(all_d), all_d[-1])
    with _SMA50_LOCK:
        cached = _SMA50_CACHE.get(sig)
        if cached is not None:
            return cached

    s_dates, closes = _load_daily_close_series(cache_dir, t_up)
    out: dict[str, tuple[float, float, bool, bool]] = {}
    for i, ds in enumerate(s_dates):
        if i >= GAMMA_FLIP_SMA_WINDOW:
            prev_c = closes[i - 1]
            sma50 = float(np.mean(closes[i - GAMMA_FLIP_SMA_WINDOW : i]))
            out[ds] = (round(prev_c, 2), round(sma50, 2), prev_c <= sma50, True)
        elif i >= GAMMA_FLIP_SMA_MIN_WARMUP:
            prev_c = closes[i - 1]
            sma50 = float(np.mean(closes[:i]))
            out[ds] = (round(prev_c, 2), round(sma50, 2), prev_c <= sma50, True)
        else:
            prev_c = closes[i - 1] if i >= 1 else 0.0
            out[ds] = (round(prev_c, 2), 0.0, True, False)

    with _SMA50_LOCK:
        _SMA50_CACHE[sig] = out
    return out


def get_live_sma50_regime(
    ticker: str,
    session_date: str,
    cache_dir: Optional[Path],
) -> tuple[float, float, bool, bool]:
    """Strictly causal (prev_day_close, sma50, is_below_50dma, has_history) for live/sim session_date."""
    if cache_dir is None or not cache_dir.exists():
        return (0.0, 0.0, True, False)
    t_up = ticker.strip().upper() or "SPX"
    smap = _compute_sma50_map(cache_dir, t_up)
    if session_date in smap:
        return smap[session_date]
    s_dates, closes = _load_daily_close_series(cache_dir, t_up)
    prior_closes = [c for d, c in zip(s_dates, closes) if d < session_date]
    n_prior = len(prior_closes)
    if n_prior >= GAMMA_FLIP_SMA_WINDOW:
        prev_c = prior_closes[-1]
        sma50 = float(np.mean(prior_closes[-GAMMA_FLIP_SMA_WINDOW:]))
        return (round(prev_c, 2), round(sma50, 2), prev_c <= sma50, True)
    if n_prior >= GAMMA_FLIP_SMA_MIN_WARMUP:
        prev_c = prior_closes[-1]
        sma50 = float(np.mean(prior_closes))
        return (round(prev_c, 2), round(sma50, 2), prev_c <= sma50, True)
    return (0.0, 0.0, True, False)

DELTA_TIER_SPECS: dict[GammaFlipDeltaTier, dict[str, Any]] = {
    "45D_OTM": {"dmin": 0.38, "dmax": 0.50, "dtgt": 0.45, "otm_only": True, "label": "45Δ Near-ATM OTM"},
    "60D_ITM": {"dmin": 0.52, "dmax": 0.68, "dtgt": 0.60, "otm_only": False, "label": "60Δ Slightly ITM"},
    "30D_OTM": {"dmin": 0.24, "dmax": 0.38, "dtgt": 0.30, "otm_only": True, "label": "30Δ Core OTM"},
}

# Locked Core Scalp Exit Parameters (identical across Live, Simulated, Historical & Auto-Alerts)
SCALP_STOP_LOSS_PCT = 0.35          # Strict -35% stop loss (0.65x entry Ask)
SCALP_TRAIL_ARM_PCT = 0.40          # +40% peak Bid arms trailing stop (1.40x entry Ask)
SCALP_TRAIL_PULLBACK_PCT = 0.20     # 20% trailing pullback from peak Bid (0.80x peak)
SCALP_TRAIL_FLOOR_PCT = 0.15        # +15% minimum locked profit floor once armed (1.15x entry Ask)
SCALP_TAKE_PROFIT_PCT = 1.50        # +150% hard take profit (2.50x entry Ask)
SCALP_TIME_STOP_MINUTES = 45        # 45-minute max hold time stop
SCALP_EOD_FLATTEN_MINS = 885        # 14:45 CST hard EOD flatten (15m before close)

# Sniper Pack v2 Entry Guards (5-Year IS + Blind OOS Verified -> 5/5 Years Positive, PF 2.58, t +4.08, DD $2,037)
SNIPER_MIN_CLOSE_STRENGTH = 0.70     # Trigger bar must close in top/bottom 30% of candle range (reject wick fadeouts)
SNIPER_MIN_WALL_ROOM_EM = 0.35       # Opposing dealer gamma wall must be >= 0.35 * Expected Move away
SNIPER_MIN_OPENING_RANGE_EM = 0.50   # 08:30-08:54 CST Opening Range width must be >= 0.50 * Expected Move (reject sleepy pins)
SNIPER_POS_GEX_MAX_IV_VIX = 1.35     # When Net GEX > 0, reject overpriced 0DTE ATM IV / VIX > 1.35x (IV-crush dealer pin trap)
SNIPER_MIN_RANGE_EXTREME_POS = 0.90  # Sniper Pack v3: trigger bar must close in top/bottom 10% of session range (reject mid-range chop)
SNIPER_DEFAULT_MAX_SPREAD_PCT = 0.05 # Tight 5% spread liquidity guard
SNIPER_PRE_ARM_PTS = 5.0             # Live Pre-Armed UI staging when SPX approaches within 5 pts of Gamma Flip

# Locked $1,500 Cash-Outlay Cap ($15.00 Ask) for $3,000 Account Survival (12x lower lockout: 13.4% -> 1.09%)
GAMMA_FLIP_DEFAULT_MAX_ASK = 15.0

# Exact Calibrated Rolling 10-Trade Edge-Decay Kill Switch (< -$500 OR < 40% WR, min 4 trades)
GF_KS_WINDOW_SIZE = 10
GF_KS_MIN_TRADES = 4
GF_KS_MIN_PNL = -500.0
GF_KS_MIN_WR = 40.0


def _evaluate_gf_kill_switch(
    records: list[dict[str, Any]],
    latched_tripped: bool = False,
    latched_reason: Optional[str] = None,
    latched_at: Optional[str] = None,
    updated_at: Optional[str] = None,
) -> GammaFlipKillSwitchState:
    win_recs = records[-GF_KS_WINDOW_SIZE:]
    n = len(win_recs)
    roll_pnl = round(sum(float(r.get("natural_pnl", 0.0)) for r in win_recs), 2)
    wins = sum(1 for r in win_recs if bool(r.get("is_win", False)))
    roll_wr = round((wins / n) * 100.0, 1) if n > 0 else 0.0
    last_d = str(win_recs[-1].get("date")) if n > 0 and win_recs[-1].get("date") else None

    breaches: list[str] = []
    if n >= GF_KS_MIN_TRADES:
        if roll_pnl < GF_KS_MIN_PNL:
            breaches.append(f"Rolling {n}t PnL ${roll_pnl:+,.0f} < -${abs(GF_KS_MIN_PNL):,.0f}")
        if roll_wr < GF_KS_MIN_WR:
            breaches.append(f"Rolling {n}t WR {roll_wr:.1f}% < {GF_KS_MIN_WR:.0f}%")

    tripped = bool(breaches) or latched_tripped
    reason = " · ".join(breaches) if breaches else latched_reason
    return GammaFlipKillSwitchState(
        status="STAND_DOWN" if tripped else "ARMED",
        window_size=GF_KS_WINDOW_SIZE,
        min_trades_to_trip=GF_KS_MIN_TRADES,
        trades_in_window=n,
        rolling_natural_pnl=roll_pnl,
        rolling_win_rate_pct=roll_wr,
        min_pnl_threshold_usd=GF_KS_MIN_PNL,
        min_wr_threshold_pct=GF_KS_MIN_WR,
        tripped_reason=reason if tripped else None,
        tripped_at=latched_at if tripped else None,
        last_trade_date=last_d,
        updated_at=updated_at,
    )


class GammaFlipKillSwitchManager:
    """Thread-safe persisted Rolling 10-Trade Edge-Decay Kill Switch for Gamma-Flip Cross."""

    def __init__(self, state_path: Path) -> None:
        self._path = state_path
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._latched: bool = False
        self._reason: Optional[str] = None
        self._tripped_at: Optional[str] = None
        self._updated_at: Optional[str] = None
        self._rearm_watermark_date: Optional[str] = None
        self._load()

    def _load(self) -> None:
        from app.safety_utils import safe_read_json

        raw = safe_read_json(self._path, context="GammaFlipKillSwitchManager")
        if isinstance(raw, dict):
            recs = raw.get("records")
            if isinstance(recs, list):
                self._records = recs
            self._latched = bool(raw.get("latched", False))
            self._reason = raw.get("reason")
            self._tripped_at = raw.get("tripped_at")
            self._updated_at = raw.get("updated_at")
            wm = raw.get("rearm_watermark_date")
            self._rearm_watermark_date = str(wm).strip()[:10] if wm else None

    def _save(self) -> None:
        from app.safety_utils import atomic_write_json

        try:
            payload = {
                "records": self._records,
                "latched": self._latched,
                "reason": self._reason,
                "tripped_at": self._tripped_at,
                "updated_at": self._updated_at,
                "rearm_watermark_date": self._rearm_watermark_date,
            }
            atomic_write_json(self._path, payload)
        except Exception:
            pass

    def seed_from_backtest(self, cache_dir: Path, ticker: str = "SPX") -> None:
        try:
            res = run_gamma_flip_backtest(
                GammaFlipBacktestRequest(
                    ticker=ticker,
                    max_entry_ask=GAMMA_FLIP_DEFAULT_MAX_ASK,
                    enforce_kill_switch=False,
                ),
                cache_dir,
            )
        except Exception:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            existing_dates = {str(r.get("date")) for r in self._records}
            wm = self._rearm_watermark_date or ""
            added = False
            for t in reversed(res.trades):
                if wm and t.date <= wm:
                    continue
                if t.date not in existing_dates:
                    self._records.append({"date": t.date, "natural_pnl": round(t.natural_pnl, 2), "is_win": bool(t.is_win)})
                    existing_dates.add(t.date)
                    added = True
            if added:
                self._records.sort(key=lambda r: str(r.get("date", "")))
                self._records = self._records[-25:]
                st = _evaluate_gf_kill_switch(self._records)
                if st.status == "STAND_DOWN" and not self._latched:
                    self._latched = True
                    self._reason = st.tripped_reason
                    self._tripped_at = now_iso
                self._updated_at = now_iso
                self._save()

    def get_state(self) -> GammaFlipKillSwitchState:
        with self._lock:
            return _evaluate_gf_kill_switch(
                self._records,
                latched_tripped=self._latched,
                latched_reason=self._reason,
                latched_at=self._tripped_at,
                updated_at=self._updated_at,
            )

    def is_blocked(self) -> tuple[bool, Optional[str]]:
        st = self.get_state()
        return (st.status == "STAND_DOWN", st.tripped_reason)

    def record_settled_trade(
        self,
        session_date: str,
        natural_pnl: float,
        is_win: Optional[bool] = None,
    ) -> GammaFlipKillSwitchState:
        w = (natural_pnl > 0.0) if is_win is None else bool(is_win)
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            recs = [r for r in self._records if str(r.get("date")) != session_date]
            recs.append({"date": session_date, "natural_pnl": round(float(natural_pnl), 2), "is_win": w})
            recs.sort(key=lambda r: str(r.get("date", "")))
            self._records = recs[-25:]
            st = _evaluate_gf_kill_switch(self._records)
            if st.status == "STAND_DOWN":
                self._latched = True
                self._reason = st.tripped_reason
                self._tripped_at = self._tripped_at or now_iso
            self._updated_at = now_iso
            self._save()
        return self.get_state()

    def rearm(self) -> GammaFlipKillSwitchState:
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()
        today_cst = now_utc.astimezone(CENTRAL_TZ).date().isoformat()
        with self._lock:
            max_rec_date = max((str(r.get("date") or "")[:10] for r in self._records), default="")
            self._rearm_watermark_date = max(self._rearm_watermark_date or "", max_rec_date, today_cst)
            self._latched = False
            self._reason = None
            self._tripped_at = None
            st = _evaluate_gf_kill_switch(self._records)
            if st.status == "STAND_DOWN":
                self._records = []
            self._updated_at = now_iso
            self._save()
        return self.get_state()


def _fmt_strike(k: float) -> str:
    return f"{int(k)}" if float(k).is_integer() else f"{k:.1f}"


def _parse_cst_mins(val: str, default: int = 535) -> int:
    try:
        hh, mm = val.strip().split(":", 1)
        return int(hh) * 60 + int(mm)
    except Exception:
        return default


def load_gamma_flip_config(config_path: Path) -> GammaFlipConfig:
    """Load persisted Gamma-Flip runtime config (defaults to Morning-Only 08:55-11:00 CST, 45D_OTM, VIX >= 16)."""
    if config_path.exists():
        try:
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return GammaFlipConfig.model_validate(raw)
        except Exception:
            pass
    return GammaFlipConfig()


def save_gamma_flip_config(config_path: Path, cfg: GammaFlipConfig) -> GammaFlipConfig:
    """Atomically persist Gamma-Flip runtime config."""
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = config_path.with_suffix(".tmp")
    tmp.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(config_path)
    return cfg


def _extract_0dte_chain_full(
    chain: pl.DataFrame,
    target_exp: Optional[str] = None,
) -> tuple[str, dict[str, dict[float, tuple[float, float, float, float, float, float]]]]:
    """Return (expiration, {'C': {strike: (bid, ask, mid, delta, gamma, iv)}, 'P': ...}) for 0DTE expiration."""
    if chain.is_empty():
        return "", {"C": {}, "P": {}}

    exps = sorted(str(e) for e in chain.get_column("expiration").unique().to_list())
    if not exps:
        return "", {"C": {}, "P": {}}
    exp = target_exp if (target_exp and target_exp in exps) else exps[0]

    sub = chain.filter(pl.col("expiration") == exp)
    if sub.is_empty():
        return exp, {"C": {}, "P": {}}

    out: dict[str, dict[float, tuple[float, float, float, float, float, float]]] = {"C": {}, "P": {}}
    has_iv = "iv" in sub.columns
    cols = ["strike", "right", "bid", "ask", "mid", "delta", "gamma"] + (["iv"] if has_iv else [])
    for row in sub.select(cols).iter_rows():
        strike_v = round(float(row[0]), 2)
        r_str = str(row[1]).upper()[:1]
        if r_str not in ("C", "P"):
            continue
        bid_v = float(row[2] or 0.0)
        ask_v = float(row[3] or 0.0)
        mid_raw = float(row[4] or 0.0)
        mid_v = mid_raw if mid_raw > 0.0 else 0.5 * (bid_v + ask_v)
        del_v = float(row[5] or 0.0)
        gam_v = float(row[6] or 0.0)
        iv_v = float(row[7] or 0.0) if has_iv else 0.0
        if not (math.isfinite(bid_v) and math.isfinite(ask_v)):
            continue
        out[r_str][strike_v] = (bid_v, ask_v, mid_v, del_v, gam_v, iv_v)
    return exp, out


def pick_gamma_flip_option(
    z_chain: dict[str, dict[float, tuple[float, float, float, float, float, float]]],
    *,
    right: Literal["C", "P"],
    spot: float,
    gamma_flip_level: float,
    expiration: str,
    ticker: str = "SPX",
    delta_tier: GammaFlipDeltaTier = "45D_OTM",
    max_spread_pct: float = 0.10,
    max_entry_ask: Optional[float] = None,
    fee_per_leg: float = 1.30,
) -> Optional[GammaFlipCandidate]:
    """Select the single-leg 0DTE option matching target delta tier (45D_OTM default)."""
    side = z_chain.get(right)
    if not side or spot <= 0.0:
        return None

    spec = DELTA_TIER_SPECS[delta_tier]
    dmin: float = spec["dmin"]
    dmax: float = spec["dmax"]
    dtgt: float = spec["dtgt"]
    otm_only: bool = spec["otm_only"]

    best_score: Optional[float] = None
    best_row: Optional[tuple[float, float, float, float, float, float, float, float]] = None

    for strike, (bid, ask, mid, delta, gamma, iv) in side.items():
        if bid <= 0.0 or ask <= bid or ask < 0.50 or ask > 200.0:
            continue
        if otm_only:
            if right == "C" and strike < spot:
                continue
            if right == "P" and strike > spot:
                continue
        abs_d = abs(delta)
        if not (dmin <= abs_d <= dmax):
            continue
        sp_pct = (ask - bid) / max(mid, 0.01)
        # Prefer tightest delta match with mild spread penalty; allow inspecting slightly wide quotes so UI shows guard FAIL
        if sp_pct > 0.35:
            continue
        score = abs(abs_d - dtgt) + 0.25 * sp_pct
        if best_score is None or score < best_score:
            best_score = score
            best_row = (strike, bid, ask, mid, delta, gamma, iv, sp_pct)

    if best_row is None:
        return None

    strike, bid, ask, mid, delta, gamma, iv, sp_pct = best_row
    sp_cost = max(0.05, ask - bid)
    limit_px = round(min(ask, mid + 0.25 * sp_cost), 2)
    ask_r = round(ask, 2)
    bid_r = round(bid, 2)
    mid_r = round(mid, 2)
    rt_fees = round(2.0 * fee_per_leg, 2)  # Round-trip commissions ($1.30 entry + $1.30 exit)
    max_risk = round(ask_r * 100.0 + rt_fees, 2)
    lim_risk = round(limit_px * 100.0 + rt_fees, 2)
    sl_px = round(ask_r * (1.0 - SCALP_STOP_LOSS_PCT), 2)
    sl_risk = round((ask_r - sl_px) * 100.0 + rt_fees, 2)
    trail_arm_px = round(ask_r * (1.0 + SCALP_TRAIL_ARM_PCT), 2)
    trail_flr_px = round(ask_r * (1.0 + SCALP_TRAIL_FLOOR_PCT), 2)
    tp_px = round(ask_r * (1.0 + SCALP_TAKE_PROFIT_PCT), 2)
    breakeven = round(strike + ask_r, 2) if right == "C" else round(strike - ask_r, 2)
    dist_gf = round(spot - gamma_flip_level, 2) if right == "C" else round(gamma_flip_level - spot, 2)

    passes_liq = sp_pct <= max_spread_pct
    passes_cap = (max_entry_ask is None) or (ask_r <= max_entry_ask)
    strategy: GammaFlipDirection = "LONG_CALL" if right == "C" else "LONG_PUT"
    label = "LONG CALL" if right == "C" else "LONG PUT"
    cap_tag = f" • Cap ≤${max_entry_ask:.0f}" if max_entry_ask is not None else ""
    ticket_text = (
        f"{label} SCALP 1x {ticker.upper()} {expiration} • BUY {_fmt_strike(strike)}{right} ({spec['label']}, {abs(delta):.2f}Δ) "
        f"@ ${ask_r:.2f} Ask (Lim ${limit_px:.2f}){cap_tag} "
        f"| SL ${sl_px:.2f} (-35%, Risk ${sl_risk:.0f}) • Trail Arm ${trail_arm_px:.2f} (+40%→20% dd, Flr ${trail_flr_px:.2f}) "
        f"• TP ${tp_px:.2f} (+150%) • {SCALP_TIME_STOP_MINUTES}m Time Stop"
    )

    return GammaFlipCandidate(
        strategy=strategy,
        right=right,
        expiration=expiration,
        strike=strike,
        delta_tier=delta_tier,
        bid=bid_r,
        ask=ask_r,
        mid=mid_r,
        limit_entry=limit_px,
        spread_cost=round(sp_cost, 2),
        spread_pct=round(sp_pct, 4),
        delta=round(delta, 3),
        gamma=round(gamma, 6),
        iv=round(iv, 4),
        max_risk_contract=max_risk,
        limit_risk_contract=lim_risk,
        stop_loss_price=sl_px,
        stop_loss_risk_contract=sl_risk,
        trail_arm_price=trail_arm_px,
        trail_floor_price=trail_flr_px,
        take_profit_price=tp_px,
        time_stop_minutes=SCALP_TIME_STOP_MINUTES,
        breakeven=breakeven,
        gamma_flip_level=round(gamma_flip_level, 2),
        dist_from_gflip_pts=dist_gf,
        passes_liquidity_guard=passes_liq,
        passes_risk_cap=passes_cap,
        order_ticket_text=ticket_text,
    )


def settle_gamma_flip_payout(cand: GammaFlipCandidate, settle_spot: float) -> float:
    """Intrinsic fallback value when live NBBO bid is momentarily zero."""
    if cand.right == "C":
        return round(max(0.0, settle_spot - cand.strike), 2)
    return round(max(0.0, cand.strike - settle_spot), 2)


def _mark_option_bid(
    cand: GammaFlipCandidate,
    z_chain: dict[str, dict[float, tuple[float, float, float, float, float, float]]],
    spot: float,
) -> float:
    """Mark open single-leg option to live NBBO bid (falling back to intrinsic if bid <= 0)."""
    side = z_chain.get(cand.right)
    if side:
        q = side.get(cand.strike)
        if q is not None and q[0] > 0.0:
            return round(q[0], 2)
    return settle_gamma_flip_payout(cand, spot)


def mark_live_option_bid_guarded(
    cand: GammaFlipCandidate,
    z_chain: dict[str, dict[float, tuple[float, float, float, float, float, float]]],
    zero_bid_streak: int,
) -> tuple[Optional[float], int]:
    """Glitch-immune live NBBO bid lookup for Gamma-Flip exits (holds last valid mark on $0.00 glitches;
    accepts $0.00 only when 0 < ask <= $0.15 for 2 consecutive polls)."""
    from app.safety_utils import resolve_live_exit_bid

    side = z_chain.get(cand.right)
    q = side.get(cand.strike) if side else None
    if q is None:
        return None, 0
    eff, nxt = resolve_live_exit_bid(q[0], q[1], zero_bid_streak)
    return (round(eff, 2) if eff is not None else None), nxt


def evaluate_scalp_exit_step(
    *,
    entry_ask: float,
    current_bid: float,
    prev_peak_bid: float,
    prev_trail_armed: bool,
    minutes_held: int,
    cur_mins_cst: int,
    eod_flatten_mins: int = SCALP_EOD_FLATTEN_MINS,
    quote_valid_for_price_exit: bool = True,
) -> tuple[float, bool, float, Optional[GammaFlipExitReason]]:
    """
    Shared deterministic Core Scalp exit evaluator (100% parity across Live, Simulated & Historical).
    Returns: (new_peak_bid, new_trail_armed, active_stop_price, exit_reason_or_None).
    """
    peak_bid = max(prev_peak_bid, current_bid) if quote_valid_for_price_exit else prev_peak_bid
    trail_armed = prev_trail_armed or (peak_bid >= entry_ask * (1.0 + SCALP_TRAIL_ARM_PCT))

    stop_floor = entry_ask * (1.0 - SCALP_STOP_LOSS_PCT)
    if trail_armed:
        stop_floor = max(
            stop_floor,
            entry_ask * (1.0 + SCALP_TRAIL_FLOOR_PCT),
            peak_bid * (1.0 - SCALP_TRAIL_PULLBACK_PCT),
        )
    active_stop = round(stop_floor, 2)

    exit_reason: Optional[GammaFlipExitReason] = None
    if quote_valid_for_price_exit and current_bid <= stop_floor:
        exit_reason = "TRAILING_STOP" if trail_armed else "STOP_LOSS"
    elif quote_valid_for_price_exit and current_bid >= entry_ask * (1.0 + SCALP_TAKE_PROFIT_PCT):
        exit_reason = "TAKE_PROFIT"
    elif minutes_held >= SCALP_TIME_STOP_MINUTES:
        exit_reason = "TIME_STOP"
    elif cur_mins_cst >= eod_flatten_mins:
        exit_reason = "EOD_FLATTEN"

    return round(peak_bid, 2), trail_armed, active_stop, exit_reason


def detect_gamma_flip_cross(
    *,
    prev_close: float,
    close: float,
    prev_gamma_flip: float,
    gamma_flip: float,
    bar_body: float,
    ema9: float,
    atr14: float,
    mom5: float,
    warmup_bars: int,
    side_mode: GammaFlipSideMode = "BOTH",
) -> Optional[GammaFlipDirection]:
    """Exact causal Dealer Gamma-Flip Cross + Impulse trigger (matching 5-year U4A research)."""
    if warmup_bars < 15 or atr14 <= 0.0 or gamma_flip <= 0.0 or prev_gamma_flip <= 0.0:
        return None
    atr = max(atr14, 0.5)

    # Downward cross into Negative Dealer Gamma -> LONG PUT
    if side_mode in ("BOTH", "PUT_ONLY"):
        if (
            prev_close >= prev_gamma_flip
            and close < gamma_flip
            and bar_body < -0.35 * atr
            and close < ema9
            and mom5 < -0.70 * atr
        ):
            return "LONG_PUT"

    # Upward reclaim above Dealer Gamma Flip -> LONG CALL
    if side_mode in ("BOTH", "CALL_ONLY"):
        if (
            prev_close <= prev_gamma_flip
            and close > gamma_flip
            and bar_body > 0.35 * atr
            and close > ema9
            and mom5 > 0.70 * atr
        ):
            return "LONG_CALL"

    return None


def compute_close_strength(high: float, low: float, close: float, right: Literal["C", "P"]) -> float:
    """Return candle close location in direction of trade [0.0..1.0]; >=0.70 rejects >30% rejection wicks."""
    rng = max(0.01, high - low)
    if right == "C":
        return round(max(0.0, min(1.0, (close - low) / rng)), 3)
    return round(max(0.0, min(1.0, (high - close) / rng)), 3)


def compute_aligned_range_position(
    session_high: float,
    session_low: float,
    close: float,
    right: Literal["C", "P"],
) -> float:
    """Strictly causal intraday range position in direction of trade [0.0..1.0].

    1.0 = close at exact session high (Call) or exact session low (Put).
    0.5 = middle of the morning range (already-hedged dealer chop zone).
    """
    rng = session_high - session_low
    if rng <= 0.01:
        return 1.0
    if right == "C":
        return max(0.0, min(1.0, (close - session_low) / rng))
    return max(0.0, min(1.0, (session_high - close) / rng))


def compute_wall_room(
    spot: float,
    call_wall: float,
    put_wall: float,
    expected_move: float,
    right: Literal["C", "P"],
) -> tuple[float, float]:
    """Return (room_pts, room_em_ratio) from spot to opposing dealer gamma wall."""
    room_pts = (call_wall - spot) if right == "C" else (spot - put_wall)
    em = max(expected_move, 1.0)
    return round(room_pts, 2), round(room_pts / em, 3)


def count_prior_crosses_before_window(enriched_bars: list[dict[str, Any]], start_mins: int) -> int:
    """Count completed causal Gamma-Flip impulse crosses strictly before window_start_cst (opening chop)."""
    cnt = 0
    for i in range(15, len(enriched_bars)):
        b = enriched_bars[i]
        m = int(b.get("mins", 0))
        if m >= start_mins:
            break
        prev_gf = float(b.get("prev_gf", enriched_bars[i - 1]["gf"]))
        if (
            detect_gamma_flip_cross(
                prev_close=float(b["prev_close"]),
                close=float(b["close"]),
                prev_gamma_flip=prev_gf,
                gamma_flip=float(b["gf"]),
                bar_body=float(b["bar_body"]),
                ema9=float(b["ema9"]),
                atr14=float(b["atr14"]),
                mom5=float(b["mom5"]),
                warmup_bars=int(b["warmup_bars"]),
                side_mode="BOTH",
            )
            is not None
        ):
            cnt += 1
    return cnt


def compute_opening_range_width(bars: list[dict[str, Any]], start_mins: int) -> float:
    """Return exact high-low Opening Range width (pts) strictly before window_start_cst (08:30-08:54 CST)."""
    hi = -1e18
    lo = 1e18
    found = False
    for b in bars:
        m = int(b.get("mins", 0))
        if m >= start_mins:
            break
        h = float(b.get("high", b.get("close", 0.0)))
        l = float(b.get("low", b.get("close", 0.0)))
        if h > 0.0 and l > 0.0:
            hi = max(hi, h)
            lo = min(lo, l)
            found = True
    return round(max(0.0, hi - lo), 2) if found and hi >= lo else 0.0


def _compute_opening_range_from_pre_hl(pre_bars_hl: list[list[float]], start_mins: int) -> float:
    """Fast Opening Range width computation from cached [[mins, high, low], ...] entries."""
    hi = -1e18
    lo = 1e18
    found = False
    for row in pre_bars_hl:
        if len(row) < 3:
            continue
        if int(row[0]) >= start_mins:
            break
        h = float(row[1])
        l = float(row[2])
        if h > 0.0 and l > 0.0:
            hi = max(hi, h)
            lo = min(lo, l)
            found = True
    return round(max(0.0, hi - lo), 2) if found and hi >= lo else 0.0


def _hydrate_candidate_session_hl(
    candidates: list[dict[str, Any]],
    pre_bars_hl: list[list[float]],
    bars_path: Path,
) -> None:
    """Backfill strictly causal [08:30..candidate_bar] day_high/day_low onto legacy v4 index candidates without rebuilding chains."""
    missing = [c for c in candidates if "day_high" not in c or "day_low" not in c]
    if not missing:
        return
    needs_bars = any(int(c["mins"]) >= 600 for c in missing) or not pre_bars_hl
    hl_by_min: list[tuple[int, float, float]] = []
    if needs_bars and bars_path.exists():
        try:
            bdf = pl.read_parquet(bars_path, columns=["bar_epoch", "high", "low"]).sort("bar_epoch")
            for ep_v, h_v, l_v in bdf.iter_rows():
                dt_c = datetime.fromtimestamp(int(ep_v), tz=timezone.utc).astimezone(CENTRAL_TZ)
                hl_by_min.append((dt_c.hour * 60 + dt_c.minute, float(h_v), float(l_v)))
        except Exception:
            hl_by_min = []
    elif pre_bars_hl:
        hl_by_min = [(int(r[0]), float(r[1]), float(r[2])) for r in pre_bars_hl if len(r) >= 3]

    if not hl_by_min:
        return
    for c in missing:
        cm = int(c["mins"])
        hi = -1e18
        lo = 1e18
        for m_i, h_i, l_i in hl_by_min:
            if m_i > cm:
                break
            if h_i > hi:
                hi = h_i
            if l_i < lo:
                lo = l_i
        if hi >= lo:
            c["day_high"] = round(hi, 2)
            c["day_low"] = round(lo, 2)


def compute_0dte_atm_iv(
    z_chain: dict[str, dict[float, tuple[float, float, float, float, float, float]]],
    spot: float,
) -> float:
    """Compute average 0DTE ATM implied volatility (within ±5 pts of spot, fallback nearest strike)."""
    if spot <= 0.0:
        return 0.0
    ivs: list[float] = []
    nearest_dist = 1e18
    nearest_iv = 0.0
    for side_key in ("C", "P"):
        for strike, vals in z_chain.get(side_key, {}).items():
            iv_v = float(vals[5]) if len(vals) > 5 else 0.0
            if not math.isfinite(iv_v) or iv_v <= 0.0:
                continue
            dist = abs(float(strike) - spot)
            if dist <= 5.0:
                ivs.append(iv_v)
            if dist < nearest_dist:
                nearest_dist = dist
                nearest_iv = iv_v
    if ivs:
        return sum(ivs) / len(ivs)
    return nearest_iv


def compute_atm_iv_to_vix(
    z_chain: dict[str, dict[float, tuple[float, float, float, float, float, float]]],
    spot: float,
    vix: float,
) -> float:
    """Return 0DTE ATM IV (in vol points) divided by spot VIX (e.g., 1.35 means 0DTE IV is 135% of VIX)."""
    if vix <= 0.0 or spot <= 0.0:
        return 0.0
    atm_iv = compute_0dte_atm_iv(z_chain, spot)
    if atm_iv <= 0.0:
        return 0.0
    return round((atm_iv * 100.0) / vix, 3)


def is_pos_gex_iv_crush_blocked(
    net_gex: float,
    atm_iv_to_vix: float,
    max_ratio: float = SNIPER_POS_GEX_MAX_IV_VIX,
) -> bool:
    """Return True when entering into Positive Dealer GEX with overpriced 0DTE ATM IV (> 1.35x VIX)."""
    return (net_gex > 0.0) and (atm_iv_to_vix > max_ratio)


def _evaluate_gamma_flip_gates(
    *,
    cur_mins: int,
    time_cst_str: str,
    window_start_cst: str,
    window_end_cst: str,
    start_mins: int,
    end_mins: int,
    spot: float,
    prev_close: float,
    bar_high: float,
    bar_low: float,
    net_gex: float,
    call_wall: float,
    put_wall: float,
    expected_move: float,
    gamma_flip: float,
    prev_gamma_flip: float,
    vix: float,
    ema9: float,
    atr14: float,
    mom5: float,
    bar_body: float,
    warmup_bars: int,
    prior_crosses_before_window: int,
    z_chain: dict[str, dict[float, tuple[float, float, float, float, float, float]]],
    expiration: str,
    ticker: str,
    min_vix: float,
    delta_tier: GammaFlipDeltaTier,
    max_entry_ask: Optional[float],
    side_mode: GammaFlipSideMode,
    max_spread_pct: float,
    require_vix_gate: bool,
    require_liquidity_guard: bool,
    require_fresh_flip: bool = True,
    require_strong_close: bool = True,
    require_wall_room: bool = True,
    session_date: str = "",
    opening_range_pts: float = 0.0,
    skip_fomc: bool = True,
    require_active_open: bool = True,
    require_pos_gex_iv_guard: bool = True,
    require_range_extreme: bool = True,
    require_below_50dma: bool = True,
    prev_day_close: float = 0.0,
    sma50: float = 0.0,
    below_50dma: bool = True,
    has_sma50_history: bool = False,
    session_high: Optional[float] = None,
    session_low: Optional[float] = None,
    active_open_stood_down: bool = False,
    pos_gex_iv_stood_down: bool = False,
    range_ext_stood_down: bool = False,
    live_spot_for_pre_arm: Optional[float] = None,
    live_gf_for_pre_arm: Optional[float] = None,
    fee_per_leg: float = 1.30,
    locked_ticket: Optional[GammaFlipCandidate] = None,
    locked_alt: Optional[GammaFlipCandidate] = None,
    locked_entry_time: str = "",
) -> tuple[
    list[Last30mGateItem],
    Optional[GammaFlipDirection],
    Optional[GammaFlipCandidate],
    Optional[GammaFlipCandidate],
    bool,
    bool,
    bool,
    Optional[GammaFlipDirection],
    float,
    float,
    float,
    float,
    float,
    bool,
    bool,
]:
    """Shared 11-gate Sniper Pack v2 evaluator used identically by Live, Simulated, Historical & Auto-Alerts."""
    in_window = start_mins <= cur_mins <= end_mins
    warmed_up = warmup_bars >= 15

    # Gate 1: Entry Window & Warmup
    if locked_ticket is not None:
        g_win = Last30mGateItem(
            key="window",
            label="Entry Window & Warmup",
            status="PASS",
            value=f"Filled @ {locked_entry_time}",
            detail=f"Core Scalp locked inside {window_start_cst}–{window_end_cst} CST (-35% SL / Trail +40% / +150% TP / 45m).",
        )
    elif cur_mins < start_mins:
        g_win = Last30mGateItem(
            key="window",
            label="Entry Window & Warmup",
            status="WAIT",
            value=f"T-{start_mins - cur_mins}m ({time_cst_str})",
            detail=f"Window opens at {window_start_cst} CST (cutoff {window_end_cst} CST). Warmup bars: {warmup_bars}/15.",
        )
    elif in_window and warmed_up:
        g_win = Last30mGateItem(
            key="window",
            label="Entry Window & Warmup",
            status="PASS",
            value=f"LIVE ({time_cst_str} • {warmup_bars} bars)",
            detail=f"Active window {window_start_cst}–{window_end_cst} CST with full EMA9/ATR14/Mom5 warmup.",
        )
    elif in_window and not warmed_up:
        g_win = Last30mGateItem(
            key="window",
            label="Entry Window & Warmup",
            status="WAIT",
            value=f"Warming up ({warmup_bars}/15 bars)",
            detail="Requires >= 15 completed 1-minute bars from 08:30 CST before arming cross trigger.",
        )
    else:
        g_win = Last30mGateItem(
            key="window",
            label="Entry Window & Warmup",
            status="FAIL",
            value=f"Cutoff passed ({time_cst_str})",
            detail=f"No new entries after {window_end_cst} CST cutoff (avoids afternoon VRP drag).",
        )

    # Gate 1b (Sniper Pack v2): FOMC Rate-Decision Blackout
    is_fomc = bool(session_date) and is_fomc_month_end_date(session_date)
    fomc_ok = (not skip_fomc) or (not is_fomc)
    if not skip_fomc:
        g_fomc = Last30mGateItem(
            key="fomc_blackout",
            label="Not FOMC Decision Day",
            status="INFO",
            value="FOMC (Gate Off)" if is_fomc else "Clear (Gate Off)",
            detail="FOMC blackout guard bypassed in settings.",
        )
    elif not is_fomc:
        g_fomc = Last30mGateItem(
            key="fomc_blackout",
            label="Not FOMC Decision Day",
            status="PASS",
            value="CLEAR",
            detail="Non-FOMC session — no pre-13:00 CST Fed decision pin.",
        )
    else:
        g_fomc = Last30mGateItem(
            key="fomc_blackout",
            label="Not FOMC Decision Day",
            status="FAIL",
            value="FOMC BLACKOUT",
            detail="Scheduled FOMC announcement day — morning Gamma-Flip crosses stall in pre-Fed vol pin.",
        )

    # Gate 1c (Causal 50-DMA Regime): Pullback / Bear Regime (Prior Close <= 50-DMA)
    below_50dma_ok = (not require_below_50dma) or (not has_sma50_history) or below_50dma
    if not require_below_50dma:
        g_sma50 = Last30mGateItem(
            key="below_50dma",
            label="Pullback / Bear Regime (Prior Close ≤ 50-DMA)",
            status="INFO",
            value=(
                f"{prev_day_close:.1f} vs {sma50:.1f} (Gate Off)"
                if has_sma50_history and sma50 > 0.0
                else "Gate Off"
            ),
            detail="Causal 50-DMA regime filter bypassed in settings.",
        )
    elif not has_sma50_history or sma50 <= 0.0:
        g_sma50 = Last30mGateItem(
            key="below_50dma",
            label="Pullback / Bear Regime (Prior Close ≤ 50-DMA)",
            status="INFO",
            value="Warmup (<10d cache)",
            detail="Insufficient cached daily history to compute 50-DMA — defaulting to pass.",
        )
    elif below_50dma:
        g_sma50 = Last30mGateItem(
            key="below_50dma",
            label="Pullback / Bear Regime (Prior Close ≤ 50-DMA)",
            status="PASS",
            value=f"{prev_day_close:.1f} ≤ {sma50:.1f} ({prev_day_close - sma50:+.1f}p)",
            detail="Prior close below 50-DMA — pullback/bear regime where Gamma-Flip cascades print 88.9% WR (PF 10.31).",
        )
    else:
        g_sma50 = Last30mGateItem(
            key="below_50dma",
            label="Pullback / Bear Regime (Prior Close ≤ 50-DMA)",
            status="FAIL",
            value=f"Bull Uptrend: {prev_day_close:.1f} > {sma50:.1f} ({prev_day_close - sma50:+.1f}p)",
            detail="Prior close above 50-DMA bull trend — dip-buying absorbs Gamma-Flip crosses (51.9% WR, -$8 +1m median). Standing down.",
        )

    # Gate 2 (Sniper Pack): Fresh Flip (0 prior opening-chop crosses before window_start_cst)
    fresh_ok = (not require_fresh_flip) or (prior_crosses_before_window == 0)
    if not require_fresh_flip:
        g_fresh = Last30mGateItem(
            key="fresh_flip",
            label="Fresh Gamma Flip (No Open Chop)",
            status="INFO",
            value=f"{prior_crosses_before_window} prior (Gate Off)",
            detail="Fresh Flip guard bypassed — allowing sessions with pre-window Gamma-Flip chop.",
        )
    elif prior_crosses_before_window == 0:
        g_fresh = Last30mGateItem(
            key="fresh_flip",
            label="Fresh Gamma Flip (No Open Chop)",
            status="PASS",
            value="0 prior crosses <08:55",
            detail="Clean opening structure — first Gamma-Flip cross inside window represents a genuine regime shift.",
        )
    else:
        g_fresh = Last30mGateItem(
            key="fresh_flip",
            label="Fresh Gamma Flip (No Open Chop)",
            status="FAIL",
            value=f"Choppy ({prior_crosses_before_window} prior <{window_start_cst})",
            detail="SPX already whipsawed across Gamma Flip during the open — standing down to avoid chop (-$11k IS bleed).",
        )

    # Gate 2b (Sniper Pack v2): Active Opening Range (08:30-08:54 CST OR Width >= 0.50 * EM)
    em_eff = max(expected_move, 1.0)
    or_em_ratio = round(opening_range_pts / em_eff, 3) if expected_move > 0.0 else 0.0
    or_passed_now = or_em_ratio >= SNIPER_MIN_OPENING_RANGE_EM
    active_open_ok = (not require_active_open) or (
        (not active_open_stood_down) and (or_passed_now or cur_mins < start_mins)
    )
    if not require_active_open:
        g_open_rng = Last30mGateItem(
            key="active_open",
            label="Active Opening Range (≥0.50 EM)",
            status="INFO",
            value=f"{opening_range_pts:.1f}p ({or_em_ratio:.2f} EM • Off)",
            detail="Active Opening Range guard bypassed — allowing dead/pinned morning opens.",
        )
    elif locked_ticket is not None:
        g_open_rng = Last30mGateItem(
            key="active_open",
            label="Active Opening Range (≥0.50 EM)",
            status="PASS",
            value=f"{opening_range_pts:.1f}p ({or_em_ratio:.2f} EM)",
            detail="Opening Range width confirmed active institutional price discovery prior to entry.",
        )
    elif active_open_stood_down:
        g_open_rng = Last30mGateItem(
            key="active_open",
            label="Active Opening Range (≥0.50 EM)",
            status="FAIL",
            value=f"Stood Down ({opening_range_pts:.1f}p • {or_em_ratio:.2f} EM < 0.50)",
            detail="First qualifying cross occurred on a dead/pinned opening range (<0.50×EM) — standing down morning.",
        )
    elif cur_mins < start_mins and not or_passed_now:
        g_open_rng = Last30mGateItem(
            key="active_open",
            label="Active Opening Range (≥0.50 EM)",
            status="WAIT",
            value=f"Forming: {opening_range_pts:.1f}p ({or_em_ratio:.2f} / 0.50 EM)",
            detail=f"Measuring 08:30–{window_start_cst} CST high-low range vs Expected Move ({expected_move:.1f}p).",
        )
    elif or_passed_now:
        g_open_rng = Last30mGateItem(
            key="active_open",
            label="Active Opening Range (≥0.50 EM)",
            status="PASS",
            value=f"{opening_range_pts:.1f}p ({or_em_ratio:.2f} EM ≥ 0.50)",
            detail="Active opening range confirmed — improves all 5/5 historical years by rejecting dealer-pinned opens.",
        )
    else:
        g_open_rng = Last30mGateItem(
            key="active_open",
            label="Active Opening Range (≥0.50 EM)",
            status="FAIL",
            value=f"Sleepy Open: {opening_range_pts:.1f}p ({or_em_ratio:.2f} EM < 0.50)",
            detail="08:30–08:54 CST range is compressed (<0.50×EM) — Gamma-Flip pops lack follow-through. Standing down.",
        )

    # Gate 3: Active Volatility Regime (VIX >= min_vix)
    vix_ok = (not require_vix_gate) or (vix >= min_vix)
    if not require_vix_gate:
        g_vix = Last30mGateItem(
            key="vix_regime",
            label=f"Active Volatility (VIX ≥ {min_vix:.0f})",
            status="INFO",
            value=f"VIX {vix:.2f} (Gate Off)",
            detail="VIX regime filter bypassed in research settings.",
        )
    elif vix_ok:
        g_vix = Last30mGateItem(
            key="vix_regime",
            label=f"Active Volatility (VIX ≥ {min_vix:.0f})",
            status="PASS",
            value=f"VIX {vix:.2f} ≥ {min_vix:.0f}",
            detail="Active volatility confirmed — Gamma-Flip crosses carry institutional hedging follow-through.",
        )
    else:
        g_vix = Last30mGateItem(
            key="vix_regime",
            label=f"Active Volatility (VIX ≥ {min_vix:.0f})",
            status="FAIL",
            value=f"VIX {vix:.2f} < {min_vix:.0f}",
            detail=f"Low-volatility pin regime (VIX < {min_vix:.0f}) — Gamma-Flip crosses tend to chop. Standing down.",
        )

    # Gate 4 (Sniper Pack): Causal Gamma-Flip Cross + Strong Close (>= 70% Candle Location)
    cross_dir = detect_gamma_flip_cross(
        prev_close=prev_close,
        close=spot,
        prev_gamma_flip=prev_gamma_flip,
        gamma_flip=gamma_flip,
        bar_body=bar_body,
        ema9=ema9,
        atr14=atr14,
        mom5=mom5,
        warmup_bars=warmup_bars,
        side_mode=side_mode,
    )
    atr_eff = max(atr14, 0.5)
    body_atr = bar_body / atr_eff
    mom_atr = mom5 / atr_eff

    # Preview right: active cross direction if fired, else anticipated cross toward Gamma Flip
    preview_right: Literal["C", "P"]
    if locked_ticket is not None:
        preview_right = locked_ticket.right
    elif cross_dir is not None:
        preview_right = "C" if cross_dir == "LONG_CALL" else "P"
    elif side_mode == "CALL_ONLY":
        preview_right = "C"
    elif side_mode == "PUT_ONLY":
        preview_right = "P"
    else:
        preview_right = "P" if spot >= gamma_flip else "C"

    close_str = compute_close_strength(bar_high, bar_low, spot, preview_right)
    close_ok = (not require_strong_close) or (close_str >= SNIPER_MIN_CLOSE_STRENGTH)

    if locked_ticket is not None:
        g_cross = Last30mGateItem(
            key="gflip_cross",
            label="Gamma-Flip Cross + Strong Close (≥70%)",
            status="PASS",
            value=f"{locked_ticket.strategy} Locked @ {locked_entry_time}",
            detail=f"Triggered across Gamma Flip {locked_ticket.gamma_flip_level:.2f} • Managed by Core Scalp bracket.",
        )
    elif cross_dir is not None and close_ok:
        side_word = "UPWARD RECLAIM (LONG CALL)" if cross_dir == "LONG_CALL" else "DOWNWARD BREAK (LONG PUT)"
        g_cross = Last30mGateItem(
            key="gflip_cross",
            label="Gamma-Flip Cross + Strong Close (≥70%)",
            status="PASS",
            value=f"{side_word} • Close {close_str * 100:.0f}%",
            detail=(
                f"SPX {prev_close:.2f} → {spot:.2f} crossed GFlip {gamma_flip:.2f} | "
                f"Close loc {close_str * 100:.0f}% (no rejection wick) • Body {body_atr:+.2f} ATR • Mom5 {mom_atr:+.2f} ATR."
            ),
        )
    elif cross_dir is not None and not close_ok:
        g_cross = Last30mGateItem(
            key="gflip_cross",
            label="Gamma-Flip Cross + Strong Close (≥70%)",
            status="FAIL",
            value=f"Rejection Wick (Close {close_str * 100:.0f}% < 70%)",
            detail=(
                f"Crossed GFlip {gamma_flip:.2f} but left a >30% rejection wick (35% WR / PF 0.62 trap). Skipping fakeout."
            ),
        )
    else:
        dist = spot - gamma_flip
        pos_lbl = "above" if dist >= 0 else "below"
        near_tag = " • PRE-ARMED (≤5p)" if (in_window and abs(dist) <= SNIPER_PRE_ARM_PTS) else ""
        g_cross = Last30mGateItem(
            key="gflip_cross",
            label="Gamma-Flip Cross + Strong Close (≥70%)",
            status="WAIT" if cur_mins <= end_mins else "FAIL",
            value=f"SPX {abs(dist):.1f}p {pos_lbl} GFlip ({gamma_flip:.1f}){near_tag}",
            detail=(
                f"Awaiting clean 1m close crossing GFlip {gamma_flip:.1f} with Close ≥70% of range, "
                f"|Body|>0.35 ATR ({body_atr:+.2f}), |Mom5|>0.70 ATR ({mom_atr:+.2f}), EMA9 ({ema9:.1f})."
            ),
        )

    # Gate 5 (Sniper Pack): Opposing Dealer Wall Room (>= 0.35 * Expected Move)
    wall_room_pts, wall_room_em = compute_wall_room(spot, call_wall, put_wall, expected_move, preview_right)
    wall_ok = (not require_wall_room) or (wall_room_em >= SNIPER_MIN_WALL_ROOM_EM)
    opp_wall_lbl = f"Call Wall {call_wall:.0f}" if preview_right == "C" else f"Put Wall {put_wall:.0f}"
    if not require_wall_room:
        g_wall = Last30mGateItem(
            key="wall_room",
            label="Opposing Dealer Wall Room (≥0.35 EM)",
            status="INFO",
            value=f"{wall_room_pts:+.1f}p ({wall_room_em:.2f} EM • Off)",
            detail=f"Wall-collision guard bypassed ({opp_wall_lbl} is {wall_room_pts:+.1f}p away).",
        )
    elif wall_ok:
        g_wall = Last30mGateItem(
            key="wall_room",
            label="Opposing Dealer Wall Room (≥0.35 EM)",
            status="PASS",
            value=f"{wall_room_pts:+.1f}p to {opp_wall_lbl} ({wall_room_em:.2f} EM)",
            detail=f"Clean runway ≥ 0.35×EM ({0.35 * max(expected_move, 1.0):.1f}p) before opposing dealer gamma pin.",
        )
    else:
        g_wall = Last30mGateItem(
            key="wall_room",
            label="Opposing Dealer Wall Room (≥0.35 EM)",
            status="FAIL",
            value=f"Wall Collision: {wall_room_pts:+.1f}p ({wall_room_em:.2f} EM < 0.35)",
            detail=f"{opp_wall_lbl} sits directly in front of entry — dealer pin absorbs move before +40% trail arms.",
        )

    alt_tier: GammaFlipDeltaTier = "60D_ITM" if delta_tier == "45D_OTM" else "45D_OTM"

    if locked_ticket is not None:
        cand = locked_ticket
        alt_cand = locked_alt
    else:
        cand = pick_gamma_flip_option(
            z_chain,
            right=preview_right,
            spot=spot,
            gamma_flip_level=gamma_flip,
            expiration=expiration,
            ticker=ticker,
            delta_tier=delta_tier,
            max_spread_pct=max_spread_pct,
            max_entry_ask=max_entry_ask,
            fee_per_leg=fee_per_leg,
        )
        alt_cand = pick_gamma_flip_option(
            z_chain,
            right=preview_right,
            spot=spot,
            gamma_flip_level=gamma_flip,
            expiration=expiration,
            ticker=ticker,
            delta_tier=alt_tier,
            max_spread_pct=max_spread_pct,
            max_entry_ask=max_entry_ask,
            fee_per_leg=fee_per_leg,
        )

    # Gate 4: Delta Tier Selection
    spec = DELTA_TIER_SPECS[delta_tier]
    if cand is not None:
        g_delta = Last30mGateItem(
            key="contract_delta",
            label=f"Contract Tier ({spec['label']})",
            status="PASS",
            value=f"{_fmt_strike(cand.strike)}{cand.right} • {abs(cand.delta):.2f}Δ @ ${cand.ask:.2f}",
            detail=f"Matched {spec['dmin']:.2f}–{spec['dmax']:.2f}Δ target ({'strictly OTM/ATM' if spec['otm_only'] else 'slightly ITM'}). BE {cand.breakeven:.2f}.",
        )
    else:
        g_delta = Last30mGateItem(
            key="contract_delta",
            label=f"Contract Tier ({spec['label']})",
            status="FAIL",
            value="No valid 0DTE contract",
            detail=f"No liquid 0DTE {preview_right} strike found in {spec['dmin']:.2f}–{spec['dmax']:.2f}Δ band.",
        )

    # Gate 5: Liquidity & Optional Risk Cap Guard
    liq_ok = cand is not None and ((not require_liquidity_guard) or cand.passes_liquidity_guard)
    cap_ok = cand is not None and cand.passes_risk_cap
    guard_ok = cand is not None and liq_ok and cap_ok

    cap_label = f" & Ask ≤ ${max_entry_ask:.0f} Cap" if max_entry_ask is not None else " (Uncapped)"
    if cand is None:
        g_liq = Last30mGateItem(
            key="liquidity_risk",
            label=f"Liquidity{cap_label}",
            status="FAIL",
            value="Unavailable",
            detail="Cannot evaluate bid/ask spread or risk cap without a valid option quote.",
        )
    elif guard_ok:
        g_liq = Last30mGateItem(
            key="liquidity_risk",
            label=f"Liquidity{cap_label}",
            status="PASS",
            value=f"Ask ${cand.ask:.2f} • Sp {cand.spread_pct * 100:.1f}% (Risk ${cand.max_risk_contract:.0f})",
            detail=(
                f"Bid/Ask spread {cand.spread_pct * 100:.1f}% ≤ {max_spread_pct * 100:.0f}%"
                + (f" and Ask ${cand.ask:.2f} ≤ ${max_entry_ask:.2f} cap." if max_entry_ask is not None else " (Uncapped risk profile).")
            ),
        )
    else:
        reasons = []
        if not liq_ok:
            reasons.append(f"spread {cand.spread_pct * 100:.1f}% > {max_spread_pct * 100:.0f}%")
        if not cap_ok and max_entry_ask is not None:
            reasons.append(f"Ask ${cand.ask:.2f} > ${max_entry_ask:.0f} cap")
        g_liq = Last30mGateItem(
            key="liquidity_risk",
            label=f"Liquidity{cap_label}",
            status="FAIL",
            value=f"Blocked ({'; '.join(reasons)})",
            detail="Protective execution guard blocks wide markets or outlays exceeding your configured max risk cap.",
        )

    # Gate 6: Locked Core Scalp Bracket (-35% SL • Trail +40%/20% • +150% TP • 45m Time Stop)
    if cand is not None:
        g_exit = Last30mGateItem(
            key="scalp_bracket",
            label="1x/Day Core Scalp Bracket (SL / Trail / TP / 45m)",
            status="PASS" if locked_ticket is not None else "INFO",
            value=f"SL ${cand.stop_loss_price:.2f} (-35%) • Trail ${cand.trail_arm_price:.2f} • TP ${cand.take_profit_price:.2f}",
            detail=(
                f"Strict -35% SL (Risk ~${cand.stop_loss_risk_contract:.0f}), Trail arms +40% (${cand.trail_arm_price:.2f}) → 20% pullback "
                f"w/ +15% floor (${cand.trail_floor_price:.2f}), Hard TP +150%, {SCALP_TIME_STOP_MINUTES}m time stop (14:45 CST EOD flatten)."
            ),
        )
    else:
        g_exit = Last30mGateItem(
            key="scalp_bracket",
            label="1x/Day Core Scalp Bracket (SL / Trail / TP / 45m)",
            status="INFO",
            value="-35% SL • Trail +40%/20% • +150% TP • 45m",
            detail="Strict intraday scalp exits: -35% SL, +40% Trail arm (20% pullback, +15% floor), +150% TP, 45m time stop (14:45 CST EOD).",
        )

    # Gate 6b (Sniper Pack v2): Positive-GEX IV-Crush Guard (Net GEX > 0 & 0DTE ATM IV / VIX <= 1.35x)
    atm_iv_vix = compute_atm_iv_to_vix(z_chain, spot, vix)
    iv_blocked_now = is_pos_gex_iv_crush_blocked(net_gex, atm_iv_vix, SNIPER_POS_GEX_MAX_IV_VIX)
    pos_gex_iv_ok = (not require_pos_gex_iv_guard) or (
        (not pos_gex_iv_stood_down) and (not iv_blocked_now)
    )
    if not require_pos_gex_iv_guard:
        g_pos_gex_iv = Last30mGateItem(
            key="pos_gex_iv_guard",
            label=f"Pos-GEX IV-Crush Guard (≤{SNIPER_POS_GEX_MAX_IV_VIX:.2f}× VIX)",
            status="INFO",
            value=f"IV/VIX {atm_iv_vix:.2f}× (Gate Off)",
            detail="Positive-GEX IV-Crush guard bypassed in settings.",
        )
    elif locked_ticket is not None:
        g_pos_gex_iv = Last30mGateItem(
            key="pos_gex_iv_guard",
            label=f"Pos-GEX IV-Crush Guard (≤{SNIPER_POS_GEX_MAX_IV_VIX:.2f}× VIX)",
            status="PASS",
            value=f"Cleared @ Entry ({atm_iv_vix:.2f}×)",
            detail="Entry cleared Positive-GEX IV-Crush guard (avoided overpriced 0DTE vol inside dealer long-gamma pin).",
        )
    elif pos_gex_iv_stood_down:
        g_pos_gex_iv = Last30mGateItem(
            key="pos_gex_iv_guard",
            label=f"Pos-GEX IV-Crush Guard (≤{SNIPER_POS_GEX_MAX_IV_VIX:.2f}× VIX)",
            status="FAIL",
            value="Stood Down (1st Cross IV-Crush Trap)",
            detail="First qualifying cross fired into Positive GEX with 0DTE ATM IV > 1.35× VIX — standing down for morning.",
        )
    elif iv_blocked_now:
        g_pos_gex_iv = Last30mGateItem(
            key="pos_gex_iv_guard",
            label=f"Pos-GEX IV-Crush Guard (≤{SNIPER_POS_GEX_MAX_IV_VIX:.2f}× VIX)",
            status="FAIL",
            value=f"IV-Crush Trap: +GEX & IV/VIX {atm_iv_vix:.2f}× > {SNIPER_POS_GEX_MAX_IV_VIX:.2f}×",
            detail="Dealers are Net Long Gamma while 0DTE ATM IV is overpriced (>1.35× VIX) — 5Y PF 0.65 / 2026 12.5% WR trap.",
        )
    elif net_gex <= 0.0:
        g_pos_gex_iv = Last30mGateItem(
            key="pos_gex_iv_guard",
            label=f"Pos-GEX IV-Crush Guard (≤{SNIPER_POS_GEX_MAX_IV_VIX:.2f}× VIX)",
            status="PASS",
            value=f"Short Gamma (-GEX • IV/VIX {atm_iv_vix:.2f}×)",
            detail="Net GEX ≤ 0 (dealers short gamma) — high 0DTE vol is rewarded by gamma-squeeze follow-through.",
        )
    else:
        g_pos_gex_iv = Last30mGateItem(
            key="pos_gex_iv_guard",
            label=f"Pos-GEX IV-Crush Guard (≤{SNIPER_POS_GEX_MAX_IV_VIX:.2f}× VIX)",
            status="PASS",
            value=f"+GEX • Fair IV ({atm_iv_vix:.2f}× ≤ {SNIPER_POS_GEX_MAX_IV_VIX:.2f}×)",
            detail="Net GEX > 0 with reasonably priced 0DTE ATM IV (≤1.35× VIX) — clear of IV-crush pin quadrant.",
        )

    # Gate 6c (Sniper Pack v3): Intraday Range-Extreme Breakout (aligned_rp >= 0.90 -> reject mid-range chop)
    eff_day_hi = session_high if (session_high is not None and session_high > 0.0) else bar_high
    eff_day_lo = session_low if (session_low is not None and session_low > 0.0) else bar_low
    eval_right_rp: Literal["C", "P"] = ("C" if cross_dir == "LONG_CALL" else "P") if cross_dir is not None else preview_right
    aligned_rp = compute_aligned_range_position(eff_day_hi, eff_day_lo, spot, eval_right_rp)
    range_ext_ok = (not require_range_extreme) or (
        (not range_ext_stood_down) and ((cross_dir is None) or (aligned_rp >= SNIPER_MIN_RANGE_EXTREME_POS))
    )
    if not require_range_extreme:
        g_range_ext = Last30mGateItem(
            key="range_extreme",
            label=f"Range Extreme (≥{int(SNIPER_MIN_RANGE_EXTREME_POS * 100)}% Day Range)",
            status="INFO",
            value=f"{int(round(aligned_rp * 100))}% (Gate Off)",
            detail="Intraday Range-Extreme Breakout guard bypassed in settings.",
        )
    elif locked_ticket is not None:
        g_range_ext = Last30mGateItem(
            key="range_extreme",
            label=f"Range Extreme (≥{int(SNIPER_MIN_RANGE_EXTREME_POS * 100)}% Day Range)",
            status="PASS",
            value="Cleared @ Entry",
            detail="Entry cleared Sniper Pack v3 Range-Extreme guard (fresh session-extreme dealer gamma breakout).",
        )
    elif range_ext_stood_down:
        g_range_ext = Last30mGateItem(
            key="range_extreme",
            label=f"Range Extreme (≥{int(SNIPER_MIN_RANGE_EXTREME_POS * 100)}% Day Range)",
            status="FAIL",
            value="Stood Down (1st Cross Mid-Range Chop)",
            detail="First qualifying cross fired inside the existing morning range (<90%) — standing down for morning.",
        )
    elif cross_dir is None:
        g_range_ext = Last30mGateItem(
            key="range_extreme",
            label=f"Range Extreme (≥{int(SNIPER_MIN_RANGE_EXTREME_POS * 100)}% Day Range)",
            status="PASS" if aligned_rp >= SNIPER_MIN_RANGE_EXTREME_POS else "WAIT",
            value=f"{int(round(aligned_rp * 100))}% of [{eff_day_lo:.0f}–{eff_day_hi:.0f}]",
            detail="Cross must close in the top/bottom 10% of the intraday range to avoid already-hedged mid-range chop.",
        )
    elif aligned_rp >= SNIPER_MIN_RANGE_EXTREME_POS:
        g_range_ext = Last30mGateItem(
            key="range_extreme",
            label=f"Range Extreme (≥{int(SNIPER_MIN_RANGE_EXTREME_POS * 100)}% Day Range)",
            status="PASS",
            value=f"{int(round(aligned_rp * 100))}% Extreme [{eff_day_lo:.0f}–{eff_day_hi:.0f}]",
            detail="Clean session-extreme Gamma-Flip breakout — forces trapped dealers to chase delta.",
        )
    else:
        g_range_ext = Last30mGateItem(
            key="range_extreme",
            label=f"Range Extreme (≥{int(SNIPER_MIN_RANGE_EXTREME_POS * 100)}% Day Range)",
            status="FAIL",
            value=f"Mid-Range Chop ({int(round(aligned_rp * 100))}% < {int(SNIPER_MIN_RANGE_EXTREME_POS * 100)}%)",
            detail="Cross occurred inside the existing morning range where dealers are already hedged on both sides.",
        )

    gates = [
        g_win,
        g_fomc,
        g_sma50,
        g_fresh,
        g_open_rng,
        g_vix,
        g_cross,
        g_range_ext,
        g_wall,
        g_pos_gex_iv,
        g_delta,
        g_liq,
        g_exit,
    ]
    regime_ready = (
        fomc_ok
        and below_50dma_ok
        and vix_ok
        and fresh_ok
        and active_open_ok
        and wall_ok
        and pos_gex_iv_ok
        and guard_ok
        and warmed_up
    )
    trigger_ready = regime_ready and (cross_dir is not None) and close_ok and range_ext_ok
    pre_arm_spot = live_spot_for_pre_arm if live_spot_for_pre_arm is not None else spot
    pre_arm_gf = live_gf_for_pre_arm if live_gf_for_pre_arm is not None else gamma_flip
    pre_armed = (
        in_window
        and regime_ready
        and (cross_dir is None)
        and (locked_ticket is None)
        and (pre_arm_gf > 0.0)
        and (abs(pre_arm_spot - pre_arm_gf) <= SNIPER_PRE_ARM_PTS)
    )
    pre_armed_dir: Optional[GammaFlipDirection] = (
        ("LONG_CALL" if preview_right == "C" else "LONG_PUT") if pre_armed else None
    )
    return (
        gates,
        cross_dir,
        cand,
        alt_cand,
        regime_ready,
        trigger_ready,
        pre_armed,
        pre_armed_dir,
        close_str,
        wall_room_pts,
        wall_room_em,
        or_em_ratio,
        atm_iv_vix,
        is_fomc,
        iv_blocked_now,
    )


def compute_gamma_flip_bar_series(raw_bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compute strictly causal 1m EMA9, ATR14, mom5, and bar_body over session bars."""
    out: list[dict[str, Any]] = []
    ema9 = 0.0
    tr_buf: list[float] = []
    closes: list[float] = []

    for i, b in enumerate(raw_bars):
        o = float(b["open"])
        h = float(b["high"])
        l = float(b["low"])
        c = float(b["close"])
        prev_c = closes[-1] if closes else o

        if i == 0:
            ema9 = c
        else:
            ema9 = (2.0 / 10.0) * c + (8.0 / 10.0) * ema9

        tr = max(0.01, h - l, abs(h - prev_c), abs(l - prev_c))
        tr_buf.append(tr)
        if len(tr_buf) > 14:
            tr_buf.pop(0)
        atr14 = sum(tr_buf) / len(tr_buf)
        mom5 = (c - closes[-5]) if len(closes) >= 5 else 0.0
        closes.append(c)

        rec = dict(b)
        rec["prev_close"] = round(prev_c, 2)
        rec["prev_gf"] = float(raw_bars[i - 1]["gf"]) if i > 0 else float(b["gf"])
        rec["ema9"] = round(ema9, 2)
        rec["atr14"] = round(atr14, 3)
        rec["mom5"] = round(mom5, 3)
        rec["bar_body"] = round(c - o, 3)
        rec["warmup_bars"] = i + 1
        out.append(rec)
    return out


class GammaFlipLiveBarTracker:
    """Maintains causal intraday 1m OHLC + Dealer Gamma Flip bars for Live Readiness & Auto-Alerts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session_date: Optional[str] = None
        self._bars_by_min: dict[int, dict[str, Any]] = {}
        self._seeded_dates: set[str] = set()
        self._pos_gex_iv_stood_down_dates: set[str] = set()
        self._active_open_stood_down_dates: set[str] = set()
        self._range_ext_stood_down_dates: set[str] = set()

    def is_pos_gex_iv_stood_down(self, session_date: str) -> bool:
        with self._lock:
            return session_date in self._pos_gex_iv_stood_down_dates

    def mark_pos_gex_iv_stood_down(self, session_date: str) -> None:
        with self._lock:
            self._pos_gex_iv_stood_down_dates.add(session_date)

    def is_active_open_stood_down(self, session_date: str) -> bool:
        with self._lock:
            return session_date in self._active_open_stood_down_dates

    def mark_active_open_stood_down(self, session_date: str) -> None:
        with self._lock:
            self._active_open_stood_down_dates.add(session_date)

    def is_range_ext_stood_down(self, session_date: str) -> bool:
        with self._lock:
            return session_date in self._range_ext_stood_down_dates

    def mark_range_ext_stood_down(self, session_date: str) -> None:
        with self._lock:
            self._range_ext_stood_down_dates.add(session_date)

    def seed_from_recorded_ticks(self, ticker: str, session_date: str, live_ticks_dir: Path) -> None:
        """Seed today's 1m bars & Gamma Flip from JSONL recordings so mid-session restarts keep full warmup."""
        with self._lock:
            if session_date in self._seeded_dates:
                return
            self._seeded_dates.add(session_date)

        t_upper = ticker.strip().upper() or "SPX"
        t_file = live_ticks_dir / f"{t_upper}_{session_date}_ticks.jsonl"
        c_file = live_ticks_dir / f"{t_upper}_{session_date}_chains.jsonl"
        if not t_file.exists():
            return

        bars_tmp: dict[int, dict[str, Any]] = {}
        try:
            with t_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        ep = int(obj["epoch"])
                        m_ep = (ep // 60) * 60
                        spot = float(obj["spot"])
                        vix = float(obj["vix"])
                        vix1d = float(obj["vix1d"])
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue
                    cur = bars_tmp.get(m_ep)
                    if cur is None:
                        dt_m = datetime.fromtimestamp(m_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                        bars_tmp[m_ep] = {
                            "ep": m_ep,
                            "mins": dt_m.hour * 60 + dt_m.minute,
                            "open": spot,
                            "high": spot,
                            "low": spot,
                            "close": spot,
                            "vix": vix,
                            "vix1d": vix1d,
                            "net_gex": 0.0,
                            "cw": spot,
                            "pw": spot,
                            "gf": spot,
                            "em": 0.0,
                        }
                    else:
                        cur["high"] = max(cur["high"], spot)
                        cur["low"] = min(cur["low"], spot)
                        cur["close"] = spot
                        cur["vix"] = vix
                        cur["vix1d"] = vix1d
        except Exception:
            return

        if c_file.exists():
            try:
                with c_file.open("r", encoding="utf-8") as fh:
                    for line in fh:
                        if not line.strip():
                            continue
                        try:
                            obj = json.loads(line)
                            m_ep = int(obj["min_epoch"])
                            rows = obj.get("rows")
                            if m_ep not in bars_tmp or not isinstance(rows, list) or not rows:
                                continue
                            b = bars_tmp[m_ep]
                            gex = compute_gex_metrics(pl.DataFrame(rows), float(b["open"]), profile_window=1)
                            b["net_gex"] = gex.net_gex
                            b["cw"] = gex.call_wall
                            b["pw"] = gex.put_wall
                            b["gf"] = gex.gamma_flip
                            b["em"] = gex.expected_move
                        except Exception:
                            continue
            except Exception:
                pass

        with self._lock:
            if self._session_date != session_date:
                self._session_date = session_date
                self._bars_by_min = {}
            for m_ep, rec in bars_tmp.items():
                self._bars_by_min.setdefault(m_ep, rec)

    def update_snapshot(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
        *,
        net_gex: float,
        call_wall: float,
        put_wall: float,
        gamma_flip: float,
        expected_move: float,
    ) -> list[dict[str, Any]]:
        """Update live 1-minute bar series with incoming snapshot and return causal enriched bars."""
        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.date().isoformat()
        m_ep = (int(snap_utc.timestamp()) // 60) * 60
        spot = float(snapshot.spot)

        with self._lock:
            if self._session_date != session_date:
                self._session_date = session_date
                self._bars_by_min = {}
            cur = self._bars_by_min.get(m_ep)
            if cur is None:
                self._bars_by_min[m_ep] = {
                    "ep": m_ep,
                    "mins": dt_cst.hour * 60 + dt_cst.minute,
                    "open": spot,
                    "high": spot,
                    "low": spot,
                    "close": spot,
                    "vix": float(snapshot.vix),
                    "vix1d": float(snapshot.vix1d),
                    "net_gex": float(net_gex),
                    "cw": float(call_wall),
                    "pw": float(put_wall),
                    "gf": float(gamma_flip),
                    "em": float(expected_move),
                }
            else:
                cur["high"] = max(cur["high"], spot)
                cur["low"] = min(cur["low"], spot)
                cur["close"] = spot
                cur["vix"] = float(snapshot.vix)
                cur["vix1d"] = float(snapshot.vix1d)
                cur["net_gex"] = float(net_gex)
                cur["cw"] = float(call_wall)
                cur["pw"] = float(put_wall)
                cur["gf"] = float(gamma_flip)
                cur["em"] = float(expected_move)
            ordered = [self._bars_by_min[k] for k in sorted(self._bars_by_min)]

        return compute_gamma_flip_bar_series(ordered)

    def get_enriched_bars(self, session_date: str) -> list[dict[str, Any]]:
        with self._lock:
            if self._session_date != session_date or not self._bars_by_min:
                return []
            ordered = [self._bars_by_min[k] for k in sorted(self._bars_by_min)]
        return compute_gamma_flip_bar_series(ordered)


def _compute_day_gex_vectorized(
    bars_df: pl.DataFrame,
    chains_df: pl.DataFrame,
    date_str: str,
) -> tuple[str, dict[int, tuple[float, float, float, float, float]]]:
    """Vectorized exact per-minute (net_gex, call_wall, put_wall, gamma_flip, expected_move) via Polars."""
    exps = sorted(str(e) for e in chains_df.get_column("expiration").unique().to_list())
    if not exps:
        return "", {}
    min_exp = date_str if date_str in exps else exps[0]

    # Verified alignment: chains[t] matches bar[t].open!
    spot_tbl = bars_df.select(["bar_epoch", pl.col("open").cast(pl.Float64).alias("spot")])
    ch = (
        chains_df.with_columns(
            pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("r"),
            pl.col("bid").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
            pl.col("ask").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
            pl.col("mid").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
            pl.col("gamma").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
            pl.col("open_interest").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
        )
        .with_columns(
            pl.when(pl.col("mid") > 0.0)
            .then(pl.col("mid"))
            .otherwise(0.5 * (pl.col("bid") + pl.col("ask")))
            .alias("calc_mid")
        )
        .join(spot_tbl, on="bar_epoch", how="inner")
    )
    if ch.is_empty():
        return min_exp, {}

    ch_gex = ch.with_columns(
        pl.when(pl.col("r") == "C")
        .then(pl.col("gamma") * pl.col("open_interest") * (pl.col("spot") ** 2))
        .otherwise(-pl.col("gamma") * pl.col("open_interest") * (pl.col("spot") ** 2))
        .alias("cgex")
    )

    strike_df = (
        ch_gex.group_by(["bar_epoch", "strike"])
        .agg(
            pl.col("cgex").sum().alias("s_ng"),
            pl.col("cgex").filter(pl.col("r") == "C").sum().fill_null(0.0).alias("s_cg"),
            pl.col("cgex").filter(pl.col("r") == "P").sum().fill_null(0.0).alias("s_pg"),
            pl.col("spot").first().alias("spot"),
        )
        .sort(["bar_epoch", "strike"])
    )

    # Expected move (0DTE ATM straddle mid)
    ch0 = ch.filter(pl.col("expiration") == min_exp)
    c0 = (
        ch0.filter((pl.col("r") == "C") & (pl.col("calc_mid") > 0.0))
        .group_by(["bar_epoch", "strike"])
        .agg(pl.col("calc_mid").mean().alias("cm"), pl.col("spot").first().alias("spot"))
    )
    p0 = (
        ch0.filter((pl.col("r") == "P") & (pl.col("calc_mid") > 0.0))
        .group_by(["bar_epoch", "strike"])
        .agg(pl.col("calc_mid").mean().alias("pm"))
    )
    em_map: dict[int, float] = {}
    em_df = (
        c0.join(p0, on=["bar_epoch", "strike"], how="inner")
        .with_columns(
            (pl.col("strike") - pl.col("spot")).abs().alias("dist"),
            (pl.col("cm") + pl.col("pm")).alias("em"),
        )
        .sort(["bar_epoch", "dist"])
        .group_by("bar_epoch")
        .agg(pl.col("em").first())
    )
    for row in em_df.iter_rows():
        em_map[int(row[0])] = round(float(row[1] or 0.0), 2)

    gex_map: dict[int, tuple[float, float, float, float, float]] = {}
    for (ep,), grp in strike_df.group_by(["bar_epoch"], maintain_order=True):
        ep_i = int(ep)
        strikes = grp.get_column("strike").to_numpy()
        ng = grp.get_column("s_ng").to_numpy()
        cg = grp.get_column("s_cg").to_numpy()
        pg = grp.get_column("s_pg").to_numpy()
        spot_v = float(grp.get_column("spot")[0])

        total_ng = round(float(np.sum(ng)), 2)
        pos_mask = ng > 0.0
        if np.any(pos_mask):
            p_idx = np.where(pos_mask)[0]
            cw = float(strikes[p_idx[int(np.argmax(ng[p_idx]))]])
        else:
            cw = float(strikes[int(np.argmax(cg))])

        neg_mask = ng < 0.0
        if np.any(neg_mask):
            n_idx = np.where(neg_mask)[0]
            pw = float(strikes[n_idx[int(np.argmin(ng[n_idx]))]])
        else:
            pw = float(strikes[int(np.argmin(pg))])

        crossings: list[float] = []
        for k in range(len(strikes) - 1):
            g0, g1 = float(ng[k]), float(ng[k + 1])
            s0, s1 = float(strikes[k]), float(strikes[k + 1])
            if g0 == 0.0:
                crossings.append(s0)
            elif (g0 < 0.0 < g1) or (g0 > 0.0 > g1):
                crossings.append(s0 + (-g0 / (g1 - g0)) * (s1 - s0))
        if len(strikes) > 0 and float(ng[-1]) == 0.0:
            crossings.append(float(strikes[-1]))
        if crossings:
            gf = min(crossings, key=lambda lv: abs(lv - spot_v))
        else:
            gf = float(strikes[int(np.argmin(np.abs(ng)))])

        gex_map[ep_i] = (total_ng, round(cw, 2), round(pw, 2), round(gf, 2), em_map.get(ep_i, 0.0))

    return min_exp, gex_map


def _load_cached_day_gamma_flip(
    ticker: str,
    date_str: str,
    cache_dir: Path,
) -> Optional[dict[str, Any]]:
    """Fast compact loader for 5-year Gamma-Flip Core Scalp backtest with tiny on-disk index cache (v2)."""
    cache_key = (str(cache_dir.resolve()), ticker, date_str)
    with _GF_CACHE_LOCK:
        if cache_key in _GF_DAY_CACHE:
            return _GF_DAY_CACHE[cache_key]

    day_dir = cache_dir / f"{ticker}_{date_str}_1m"
    bp = day_dir / "bars.parquet"
    cp = day_dir / "chains.parquet"
    if not (bp.exists() and cp.exists()):
        return None

    # Check tiny on-disk versioned Core Scalp index cache (v4 uses close-aligned ep+60 GEX matching bar close & live)
    index_dir = cache_dir / ".gamma_flip_scalp_index_v4"
    index_path = index_dir / f"{ticker}_{date_str}.json"
    try:
        src_mtime = max(bp.stat().st_mtime, cp.stat().st_mtime)
        if index_path.exists() and index_path.stat().st_mtime >= src_mtime:
            raw = json.loads(index_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if not raw.get("valid_0dte", False):
                    with _GF_CACHE_LOCK:
                        _GF_DAY_CACHE[cache_key] = None
                    return None
                z_re: dict[int, dict[str, dict[float, tuple[float, float, float, float, float, float]]]] = {}
                for ep_s, side_map in raw.get("z_chains_by_ep", {}).items():
                    ep_i = int(ep_s)
                    z_re[ep_i] = {
                        "C": {float(k): tuple(v) for k, v in side_map.get("C", {}).items()},  # type: ignore[misc]
                        "P": {float(k): tuple(v) for k, v in side_map.get("P", {}).items()},  # type: ignore[misc]
                    }
                bid_re: dict[tuple[float, str], dict[int, float]] = {}
                for sk_key, ep_map in raw.get("quote_bids", {}).items():
                    st_s, r_s = sk_key.split("|", 1)
                    bid_re[(float(st_s), r_s)] = {int(ep_s): float(bv) for ep_s, bv in ep_map.items()}
                cands_raw = raw.get("candidates", [])
                pre_hl_raw = raw.get("pre_bars_hl", [])
                _hydrate_candidate_session_hl(cands_raw, pre_hl_raw, bp)
                payload = {
                    "date": str(raw["date"]),
                    "min_exp": str(raw["min_exp"]),
                    "settle_spot": float(raw["settle_spot"]),
                    "fallback_bar": raw.get("fallback_bar"),
                    "bars_meta": raw.get("bars_meta", []),
                    "pre_bars_hl": pre_hl_raw,
                    "candidates": cands_raw,
                    "z_chains_by_ep": z_re,
                    "quote_bids": bid_re,
                }
                with _GF_CACHE_LOCK:
                    _GF_DAY_CACHE[cache_key] = payload
                return payload
    except Exception:
        pass

    bars_df = pl.read_parquet(bp).sort("bar_epoch")
    chains_df = pl.read_parquet(cp)
    if bars_df.is_empty() or chains_df.is_empty():
        return None

    exps = sorted(str(e) for e in chains_df.get_column("expiration").unique().to_list())
    if date_str not in exps:
        try:
            index_dir.mkdir(parents=True, exist_ok=True)
            index_path.write_text(json.dumps({"valid_0dte": False}), encoding="utf-8")
        except Exception:
            pass
        with _GF_CACHE_LOCK:
            _GF_DAY_CACHE[cache_key] = None
        return None  # Require true 0DTE expiration on this date

    min_exp, gex_map = _compute_day_gex_vectorized(bars_df, chains_df, date_str)
    if not gex_map:
        return None

    raw_bars: list[dict[str, Any]] = []
    for r in bars_df.iter_rows(named=True):
        ep = int(r["bar_epoch"])
        dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        cur_mins = dt_c.hour * 60 + dt_c.minute
        # Bar [ep, ep+59s] closes at ep+60; pair bar close with close-time GEX snapshot (ep+60, fallback ep on final bar)
        ng, cw, pw, gf, em = gex_map.get(
            ep + 60,
            gex_map.get(ep, (0.0, float(r["close"]), float(r["close"]), float(r["close"]), 0.0)),
        )
        raw_bars.append(
            {
                "ep": ep,
                "mins": cur_mins,
                "time_cst": dt_c.strftime("%H:%M CST"),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "vix": float(r["vix"]),
                "vix1d": float(r["vix1d"]),
                "net_gex": ng,
                "cw": cw,
                "pw": pw,
                "gf": gf,
                "em": em,
            }
        )

    enriched = compute_gamma_flip_bar_series(raw_bars)
    n = len(enriched)
    for i in range(n):
        enriched[i]["prev_gf"] = enriched[i - 1]["gf"] if i > 0 else enriched[i]["gf"]
    settle_spot = round(float(enriched[-1]["close"]), 2)
    fb_idx = min(range(n), key=lambda idx: abs(enriched[idx]["mins"] - 600))
    fallback_bar = dict(enriched[fb_idx])

    # Compact per-minute metadata [ep, mins, time_cst, open_spot] for fast 45-min scalp walks
    bars_meta: list[list[Any]] = [
        [int(b["ep"]), int(b["mins"]), str(b["time_cst"]), round(float(b["open"]), 2)]
        for b in enriched
    ]
    # Compact morning high/low [mins, high, low] (< 10:00 CST) for exact Active Opening Range computation
    pre_bars_hl: list[list[float]] = [
        [int(b["mins"]), round(float(b["high"]), 2), round(float(b["low"]), 2)]
        for b in enriched
        if int(b["mins"]) < 600
    ]

    # Identify all causal cross-candidate bars & their delay-0..3 fill indices/epochs
    needed_entry_eps: set[int] = set()
    candidates: list[dict[str, Any]] = []
    path_ep_set: set[int] = set()
    run_hi = -1e18
    run_lo = 1e18
    for i in range(n):
        b_i = enriched[i]
        bh_i = float(b_i["high"])
        bl_i = float(b_i["low"])
        if bh_i > run_hi:
            run_hi = bh_i
        if bl_i < run_lo:
            run_lo = bl_i
        if i < 15 or i >= n - 1:
            continue
        b = b_i
        prev_gf = enriched[i - 1]["gf"]
        c_dir = detect_gamma_flip_cross(
            prev_close=b["prev_close"],
            close=b["close"],
            prev_gamma_flip=prev_gf,
            gamma_flip=b["gf"],
            bar_body=b["bar_body"],
            ema9=b["ema9"],
            atr14=b["atr14"],
            mom5=b["mom5"],
            warmup_bars=b["warmup_bars"],
            side_mode="BOTH",
        )
        if c_dir is not None:
            fill_bars: dict[str, dict[str, Any]] = {}
            for delay in range(0, 4):
                fi = i + 1 + delay
                if fi < n - 1:
                    fb = enriched[fi]
                    fill_bars[str(delay)] = {
                        "idx": fi,
                        "ep": int(fb["ep"]),
                        "time_cst": fb["time_cst"],
                    }
                    needed_entry_eps.add(int(fb["ep"]))
                    # Collect forward scalp path epochs up to SCALP_TIME_STOP_MINUTES + 2 bars
                    end_k = min(n, fi + SCALP_TIME_STOP_MINUTES + 2)
                    for pk in range(fi + 1, end_k):
                        path_ep_set.add(int(enriched[pk]["ep"]))
            if fill_bars:
                cand_bar = dict(b)
                cand_bar["prev_gf"] = prev_gf
                cand_bar["day_high"] = round(run_hi, 2)
                cand_bar["day_low"] = round(run_lo, 2)
                cand_bar["cross_dir"] = c_dir
                cand_bar["fill_bars"] = fill_bars
                candidates.append(cand_bar)

    z_chains_by_ep: dict[int, dict[str, dict[float, tuple[float, float, float, float, float, float]]]] = {}
    if needed_entry_eps:
        ch0 = chains_df.filter(
            (pl.col("expiration") == min_exp) & pl.col("bar_epoch").is_in(list(needed_entry_eps))
        )
        if not ch0.is_empty():
            has_iv = "iv" in ch0.columns
            cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma"] + (["iv"] if has_iv else [])
            for row in ch0.select(cols).iter_rows():
                ep_i = int(row[0])
                st_v = round(float(row[1]), 2)
                r_s = str(row[2]).upper()[:1]
                if r_s not in ("C", "P"):
                    continue
                bid_v = float(row[3] or 0.0)
                ask_v = float(row[4] or 0.0)
                mid_raw = float(row[5] or 0.0)
                mid_v = mid_raw if mid_raw > 0.0 else 0.5 * (bid_v + ask_v)
                del_v = float(row[6] or 0.0)
                gam_v = float(row[7] or 0.0)
                iv_v = float(row[8] or 0.0) if has_iv else 0.0
                if not (math.isfinite(bid_v) and math.isfinite(ask_v)):
                    continue
                bucket = z_chains_by_ep.setdefault(ep_i, {"C": {}, "P": {}})
                bucket[r_s][st_v] = (bid_v, ask_v, mid_v, del_v, gam_v, iv_v)

    # Identify the small set of selectable (strike, right) across all 3 delta tiers & fill delays 0..3
    tracked_contracts: set[tuple[float, str]] = set()
    for cb in candidates:
        c_right: Literal["C", "P"] = "C" if cb["cross_dir"] == "LONG_CALL" else "P"
        for fmeta in cb.get("fill_bars", {}).values():
            zc = z_chains_by_ep.get(int(fmeta["ep"]))
            if not zc:
                continue
            for tier_name in ("45D_OTM", "60D_ITM", "30D_OTM"):
                picked = pick_gamma_flip_option(
                    zc,
                    right=c_right,
                    spot=float(cb["close"]),
                    gamma_flip_level=float(cb["gf"]),
                    expiration=min_exp,
                    ticker=ticker,
                    delta_tier=tier_name,  # type: ignore[arg-type]
                    max_spread_pct=0.35,
                    max_entry_ask=None,
                )
                if picked is not None:
                    tracked_contracts.add((round(float(picked.strike), 2), c_right))

    # Extract forward 1-minute Bid trajectories ONLY for those few selectable strikes (~5 KB/day)
    quote_bids: dict[tuple[float, str], dict[int, float]] = {}
    if tracked_contracts and path_ep_set:
        strikes_only = sorted({st for st, _ in tracked_contracts})
        ch_path = chains_df.filter(
            (pl.col("expiration") == min_exp)
            & pl.col("bar_epoch").is_in(list(path_ep_set))
            & pl.col("strike").is_in(strikes_only)
        ).select(["bar_epoch", "strike", "right", "bid"])
        for ep_i, st_v, r_raw, bid_v in ch_path.iter_rows():
            r_s = str(r_raw).upper()[:1]
            st_r = round(float(st_v), 2)
            if (st_r, r_s) not in tracked_contracts:
                continue
            bv = float(bid_v or 0.0)
            if math.isfinite(bv) and bv > 0.0:
                quote_bids.setdefault((st_r, r_s), {})[int(ep_i)] = round(bv, 2)

    payload = {
        "date": date_str,
        "min_exp": min_exp,
        "settle_spot": settle_spot,
        "fallback_bar": fallback_bar,
        "bars_meta": bars_meta,
        "pre_bars_hl": pre_bars_hl,
        "candidates": candidates,
        "z_chains_by_ep": z_chains_by_ep,
        "quote_bids": quote_bids,
    }
    try:
        index_dir.mkdir(parents=True, exist_ok=True)
        disk_obj = {
            "valid_0dte": True,
            "date": date_str,
            "min_exp": min_exp,
            "settle_spot": settle_spot,
            "fallback_bar": fallback_bar,
            "bars_meta": bars_meta,
            "pre_bars_hl": pre_bars_hl,
            "candidates": candidates,
            "z_chains_by_ep": {
                str(ep_i): {
                    "C": {str(k): list(v) for k, v in side_map["C"].items()},
                    "P": {str(k): list(v) for k, v in side_map["P"].items()},
                }
                for ep_i, side_map in z_chains_by_ep.items()
            },
            "quote_bids": {
                f"{st}|{r_s}": {str(ep_i): bv for ep_i, bv in ep_map.items()}
                for (st, r_s), ep_map in quote_bids.items()
            },
        }
        tmp_idx = index_path.with_suffix(".tmp")
        tmp_idx.write_text(json.dumps(disk_obj, separators=(",", ":")), encoding="utf-8")
        tmp_idx.replace(index_path)
    except Exception:
        pass

    with _GF_CACHE_LOCK:
        _GF_DAY_CACHE[cache_key] = payload
    return payload


def _load_latest_gamma_flip_fallback(
    ticker: str,
    live_ticks_dir: Path,
    cache_dir: Path,
    *,
    window_start_mins: int = 535,
    window_end_mins: int = 660,
) -> Optional[dict[str, Any]]:
    """Off-hours fallback: load latest cached 1m session (at a cross bar if present, else 10:00 CST)."""
    t_upper = ticker.strip().upper() or "SPX"
    dates = list_butterfly_simulation_dates(t_upper, live_ticks_dir, cache_dir)
    for d_str in dates[:5]:
        day_dir = cache_dir / f"{t_upper}_{d_str}_1m"
        bp = day_dir / "bars.parquet"
        cp = day_dir / "chains.parquet"
        if not (bp.exists() and cp.exists()):
            continue
        parsed = _load_cached_day_gamma_flip(t_upper, d_str, cache_dir)
        if parsed is None:
            continue
        chosen_bar: Optional[dict[str, Any]] = None
        z_chain: dict[str, dict[float, tuple[float, float, float, float, float, float]]] = {"C": {}, "P": {}}
        for cb in parsed.get("candidates", []):
            if window_start_mins <= int(cb["mins"]) <= window_end_mins:
                fmeta = cb.get("fill_bars", {}).get("0")
                if fmeta and int(fmeta["ep"]) in parsed.get("z_chains_by_ep", {}):
                    chosen_bar = cb
                    z_chain = parsed["z_chains_by_ep"][int(fmeta["ep"])]
                    break
        if chosen_bar is None:
            fb = parsed.get("fallback_bar")
            if not fb:
                continue
            chosen_bar = fb
            chains_df = pl.read_parquet(cp).filter(pl.col("bar_epoch") == int(fb["ep"]))
            _, z_chain = _extract_0dte_chain_full(chains_df, target_exp=parsed["min_exp"])
        prior_before_win = sum(1 for c in parsed.get("candidates", []) if int(c["mins"]) < window_start_mins)
        or_pts = _compute_opening_range_from_pre_hl(parsed.get("pre_bars_hl", []), window_start_mins)
        return {
            "source": "THETADATA_CACHE",
            "session_date": d_str,
            "ts_utc": datetime.fromtimestamp(int(chosen_bar["ep"]), tz=timezone.utc),
            "bar": chosen_bar,
            "prior_crosses_before_window": prior_before_win,
            "opening_range_pts": or_pts,
            "expiration": parsed["min_exp"],
            "z_chain": z_chain,
        }
    return None


def evaluate_gamma_flip_live(
    *,
    ticker: str,
    latest_snapshot: Optional[RawMarketSnapshot],
    live_ticks_dir: Path,
    cache_dir: Path,
    bar_tracker: Optional[GammaFlipLiveBarTracker] = None,
    window_start_cst: str = "08:55",
    window_end_cst: str = "11:00",
    min_vix: float = 18.0,
    delta_tier: GammaFlipDeltaTier = "45D_OTM",
    max_entry_ask: Optional[float] = GAMMA_FLIP_DEFAULT_MAX_ASK,
    side_mode: GammaFlipSideMode = "BOTH",
    max_spread_pct: float = SNIPER_DEFAULT_MAX_SPREAD_PCT,
    require_vix_gate: bool = True,
    require_liquidity_guard: bool = True,
    require_fresh_flip: bool = True,
    require_strong_close: bool = True,
    require_wall_room: bool = True,
    skip_fomc: bool = True,
    require_active_open: bool = True,
    require_pos_gex_iv_guard: bool = True,
    require_range_extreme: bool = True,
    require_below_50dma: bool = True,
    fee_per_leg: float = 1.30,
    auto_alert_enabled: bool = True,
    kill_switch_state: Optional[GammaFlipKillSwitchState] = None,
) -> GammaFlipLiveResponse:
    """Evaluate live Dealer Gamma-Flip Cross Core Scalp readiness, Sniper Pack v2 guards & completed-bar entry parity."""
    t_upper = ticker.strip().upper() or "SPX"
    start_mins = _parse_cst_mins(window_start_cst, 535)
    end_mins = _parse_cst_mins(window_end_cst, 660)

    source: Last30mDataSource = "EMPTY"
    ts_utc = datetime.now(timezone.utc)
    session_date = ts_utc.astimezone(CENTRAL_TZ).date().isoformat()
    spot = prev_close = bar_high = bar_low = net_gex = call_wall = put_wall = gamma_flip = prev_gamma_flip = expected_move = 0.0
    vix_val = vix1d_val = ema9 = atr14 = mom5 = bar_body = 0.0
    live_spot_tick: Optional[float] = None
    live_gf_tick: Optional[float] = None
    eval_mins_override: Optional[int] = None
    warmup_bars = 0
    prior_crosses_before_window = 0
    opening_range_pts = 0.0
    session_high: Optional[float] = None
    session_low: Optional[float] = None
    active_open_stood_down = False
    pos_gex_iv_stood_down = False
    range_ext_stood_down = False
    expiration = session_date
    z_chain: dict[str, dict[float, tuple[float, float, float, float, float, float]]] = {"C": {}, "P": {}}

    if latest_snapshot is not None and not latest_snapshot.chain.is_empty() and latest_snapshot.spot > 0.0:
        source = "LIVE_FEED"
        ts_utc = latest_snapshot.timestamp
        if ts_utc.tzinfo is None:
            ts_utc = ts_utc.replace(tzinfo=timezone.utc)
        session_date = ts_utc.astimezone(CENTRAL_TZ).date().isoformat()
        live_spot_val = float(latest_snapshot.spot)
        spot = live_spot_val
        bar_high = live_spot_val
        bar_low = live_spot_val
        vix_val = float(latest_snapshot.vix)
        vix1d_val = float(latest_snapshot.vix1d)
        gex = compute_gex_metrics(latest_snapshot.chain, live_spot_val, profile_window=1)
        net_gex = gex.net_gex
        call_wall = gex.call_wall
        put_wall = gex.put_wall
        gamma_flip = gex.gamma_flip
        expected_move = gex.expected_move
        live_spot_tick = live_spot_val
        live_gf_tick = gamma_flip
        expiration, z_chain = _extract_0dte_chain_full(latest_snapshot.chain)

        if bar_tracker is not None:
            bar_tracker.seed_from_recorded_ticks(t_upper, session_date, live_ticks_dir)
            enriched = bar_tracker.update_snapshot(
                latest_snapshot,
                ts_utc,
                net_gex=net_gex,
                call_wall=call_wall,
                put_wall=put_wall,
                gamma_flip=gamma_flip,
                expected_move=expected_move,
            )
            opening_range_pts = compute_opening_range_width(enriched, start_mins)
            prior_crosses_before_window = count_prior_crosses_before_window(enriched[:-1], start_mins) if len(enriched) >= 2 else 0
            active_open_stood_down = bar_tracker.is_active_open_stood_down(session_date)
            pos_gex_iv_stood_down = bar_tracker.is_pos_gex_iv_stood_down(session_date)
            range_ext_stood_down = bar_tracker.is_range_ext_stood_down(session_date)

            # Completed-Bar Parity Fix: evaluate signal strictly on the last COMPLETED 1m bar (enriched[-2]),
            # never on the unclosed mid-minute bar (enriched[-1]), matching Historical & Simulated 1:1.
            # Live tick spot/gf still drive PRE-ARMED (<=5p) proximity alerts in real time!
            if len(enriched) >= 2:
                eval_b = enriched[-2]
                prev_b = enriched[-3] if len(enriched) >= 3 else eval_b
                session_high = max(float(x["high"]) for x in enriched[:-1])
                session_low = min(float(x["low"]) for x in enriched[:-1])
                spot = float(eval_b["close"])
                prev_close = float(eval_b["prev_close"])
                bar_high = float(eval_b["high"])
                bar_low = float(eval_b["low"])
                net_gex = float(eval_b["net_gex"])
                call_wall = float(eval_b["cw"])
                put_wall = float(eval_b["pw"])
                gamma_flip = float(eval_b["gf"])
                prev_gamma_flip = float(prev_b["gf"])
                expected_move = float(eval_b["em"]) if float(eval_b["em"]) > 0.0 else expected_move
                vix_val = float(eval_b["vix"]) if float(eval_b["vix"]) > 0.0 else vix_val
                vix1d_val = float(eval_b["vix1d"]) if float(eval_b["vix1d"]) > 0.0 else vix1d_val
                ema9 = float(eval_b["ema9"])
                atr14 = float(eval_b["atr14"])
                mom5 = float(eval_b["mom5"])
                bar_body = float(eval_b["bar_body"])
                warmup_bars = int(eval_b["warmup_bars"])
                eval_mins_override = int(eval_b["mins"])
            else:
                prev_close = spot
                prev_gamma_flip = gamma_flip
                ema9 = spot
                warmup_bars = 1
        else:
            prev_close = spot
            prev_gamma_flip = gamma_flip
            ema9 = spot
            warmup_bars = 1
    else:
        fb = _load_latest_gamma_flip_fallback(
            t_upper,
            live_ticks_dir,
            cache_dir,
            window_start_mins=start_mins,
            window_end_mins=end_mins,
        )
        if fb is not None:
            source = fb["source"]
            session_date = fb["session_date"]
            ts_utc = fb["ts_utc"]
            b = fb["bar"]
            spot = float(b["close"])
            prev_close = float(b["prev_close"])
            bar_high = float(b["high"])
            bar_low = float(b["low"])
            net_gex = float(b["net_gex"])
            call_wall = float(b["cw"])
            put_wall = float(b["pw"])
            gamma_flip = float(b["gf"])
            prev_gamma_flip = float(b["prev_gf"])
            expected_move = float(b["em"])
            vix_val = float(b["vix"])
            vix1d_val = float(b["vix1d"])
            ema9 = float(b["ema9"])
            atr14 = float(b["atr14"])
            mom5 = float(b["mom5"])
            bar_body = float(b["bar_body"])
            warmup_bars = int(b["warmup_bars"])
            prior_crosses_before_window = int(fb.get("prior_crosses_before_window", 0))
            opening_range_pts = float(fb.get("opening_range_pts", 0.0))
            session_high = float(b["day_high"]) if b.get("day_high") is not None else bar_high
            session_low = float(b["day_low"]) if b.get("day_low") is not None else bar_low
            expiration = fb["expiration"]
            z_chain = fb["z_chain"]

    dt_cst = ts_utc.astimezone(CENTRAL_TZ)
    time_cst_str = dt_cst.strftime("%H:%M:%S CST")
    cur_mins = eval_mins_override if eval_mins_override is not None else (dt_cst.hour * 60 + dt_cst.minute)
    mins_to_win = start_mins - (dt_cst.hour * 60 + dt_cst.minute)

    if source == "EMPTY":
        return GammaFlipLiveResponse(
            ticker=t_upper,
            timestamp=ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            time_cst=time_cst_str,
            session_date=session_date,
            source="EMPTY",
            readiness="STAND_DOWN",
            headline="DATA UNAVAILABLE — Connect ThetaData or Cached 1m Session",
            subheadline="No live SPX option chain or cached 1m session available.",
            window_start_cst=window_start_cst,
            window_end_cst=window_end_cst,
            minutes_to_window=mins_to_win,
            min_vix=min_vix,
            delta_tier=delta_tier,
            max_entry_ask=max_entry_ask,
            side_mode=side_mode,
            spot=0.0,
            prev_close=0.0,
            net_gex=0.0,
            call_wall=0.0,
            put_wall=0.0,
            gamma_flip=0.0,
            prev_gamma_flip=0.0,
            expected_move=0.0,
            vix=0.0,
            vix1d=0.0,
            ema9=0.0,
            atr14=0.0,
            mom5=0.0,
            bar_body=0.0,
            warmup_bars=0,
            auto_alert_enabled=auto_alert_enabled,
        )

    prev_day_c, sma50_val, below_50_val, has_50_hist = get_live_sma50_regime(
        t_upper, session_date, cache_dir
    )

    (
        gates,
        cross_dir,
        cand,
        alt_cand,
        regime_ready,
        trigger_ready,
        pre_armed,
        pre_armed_dir,
        close_str,
        wall_room_pts,
        wall_room_em,
        or_em_ratio,
        atm_iv_vix,
        is_fomc_day,
        iv_blocked_now,
    ) = _evaluate_gamma_flip_gates(
        cur_mins=cur_mins,
        time_cst_str=time_cst_str,
        window_start_cst=window_start_cst,
        window_end_cst=window_end_cst,
        start_mins=start_mins,
        end_mins=end_mins,
        spot=spot,
        prev_close=prev_close,
        bar_high=bar_high,
        bar_low=bar_low,
        net_gex=net_gex,
        call_wall=call_wall,
        put_wall=put_wall,
        expected_move=expected_move,
        gamma_flip=gamma_flip,
        prev_gamma_flip=prev_gamma_flip,
        vix=vix_val,
        ema9=ema9,
        atr14=atr14,
        mom5=mom5,
        bar_body=bar_body,
        warmup_bars=warmup_bars,
        prior_crosses_before_window=prior_crosses_before_window,
        z_chain=z_chain,
        expiration=expiration,
        ticker=t_upper,
        min_vix=min_vix,
        delta_tier=delta_tier,
        max_entry_ask=max_entry_ask,
        side_mode=side_mode,
        max_spread_pct=max_spread_pct,
        require_vix_gate=require_vix_gate,
        require_liquidity_guard=require_liquidity_guard,
        require_fresh_flip=require_fresh_flip,
        require_strong_close=require_strong_close,
        require_wall_room=require_wall_room,
        session_date=session_date,
        opening_range_pts=opening_range_pts,
        skip_fomc=skip_fomc,
        require_active_open=require_active_open,
        require_pos_gex_iv_guard=require_pos_gex_iv_guard,
        require_range_extreme=require_range_extreme,
        require_below_50dma=require_below_50dma,
        prev_day_close=prev_day_c,
        sma50=sma50_val,
        below_50dma=below_50_val,
        has_sma50_history=has_50_hist,
        session_high=session_high,
        session_low=session_low,
        active_open_stood_down=active_open_stood_down,
        pos_gex_iv_stood_down=pos_gex_iv_stood_down,
        range_ext_stood_down=range_ext_stood_down,
        live_spot_for_pre_arm=live_spot_tick,
        live_gf_for_pre_arm=live_gf_tick,
        fee_per_leg=fee_per_leg,
    )

    # Stand-Down Day Latch Parity (LIVE_FEED): if the first qualifying completed cross inside window
    # fails Active Open or Pos-GEX IV-Crush Guard, latch stand-down for the remainder of the morning.
    in_window = start_mins <= cur_mins <= end_mins
    if source == "LIVE_FEED" and bar_tracker is not None and in_window and cross_dir is not None:
        live_rp_right: Literal["C", "P"] = "C" if cross_dir == "LONG_CALL" else "P"
        live_aligned_rp = compute_aligned_range_position(
            session_high if session_high is not None else bar_high,
            session_low if session_low is not None else bar_low,
            spot,
            live_rp_right,
        )
        base_ok = (
            (not skip_fomc or not is_fomc_day)
            and (not require_below_50dma or not has_50_hist or below_50_val)
            and (not require_fresh_flip or prior_crosses_before_window == 0)
            and (not require_vix_gate or vix_val >= min_vix)
            and (not require_strong_close or close_str >= SNIPER_MIN_CLOSE_STRENGTH)
            and (not require_wall_room or wall_room_em >= SNIPER_MIN_WALL_ROOM_EM)
        )
        if base_ok:
            if require_range_extreme and live_aligned_rp < SNIPER_MIN_RANGE_EXTREME_POS:
                bar_tracker.mark_range_ext_stood_down(session_date)
                range_ext_stood_down = True
            elif require_active_open and or_em_ratio < SNIPER_MIN_OPENING_RANGE_EM:
                bar_tracker.mark_active_open_stood_down(session_date)
                active_open_stood_down = True
            elif (
                require_pos_gex_iv_guard
                and (not require_active_open or (not active_open_stood_down and or_em_ratio >= SNIPER_MIN_OPENING_RANGE_EM))
                and cand is not None
                and ((not require_liquidity_guard) or cand.passes_liquidity_guard)
                and cand.passes_risk_cap
                and iv_blocked_now
            ):
                bar_tracker.mark_pos_gex_iv_stood_down(session_date)
                pos_gex_iv_stood_down = True

    ks_tripped = bool(kill_switch_state and kill_switch_state.status == "STAND_DOWN")
    g_ks = Last30mGateItem(
        key="kill_switch",
        label="Rolling 10t Kill Switch",
        status="FAIL" if ks_tripped else "PASS",
        value=(
            f"STAND-DOWN ({kill_switch_state.tripped_reason})"
            if (ks_tripped and kill_switch_state)
            else (
                f"ARMED ({kill_switch_state.trades_in_window}/10t · ${kill_switch_state.rolling_natural_pnl:+,.0f} · {kill_switch_state.rolling_win_rate_pct:.0f}% WR)"
                if kill_switch_state
                else "ARMED"
            )
        ),
        detail="Halts Gamma-Flip Cross if rolling 10t PnL < -$500 OR WR < 40% (min 4 trades).",
    )
    gates = [g_ks, *gates]

    display_spot = spot if trigger_ready else (live_spot_tick if live_spot_tick is not None else spot)
    display_gf = gamma_flip if trigger_ready else (live_gf_tick if live_gf_tick is not None else gamma_flip)
    dist_gf = round(display_spot - display_gf, 2)
    readiness: Last30mReadinessState
    if ks_tripped:
        readiness = "STAND_DOWN"
        headline = "KILL SWITCH STAND-DOWN — Gamma-Flip Cross Halted"
        subheadline = f"Blocked by Rolling 10t Kill Switch: {kill_switch_state.tripped_reason if kill_switch_state else 'Edge-decay breach'}. Click Re-Arm after review."
        cand = None
        alt_cand = None
    elif cur_mins > end_mins:
        readiness = "POST_WINDOW"
        headline = f"POST-WINDOW — Cutoff ({window_end_cst} CST) Passed"
        subheadline = "No new Gamma-Flip scalp entries after cutoff; active scalps manage exits via -35% SL / Trail / +150% TP / 45m."
    elif in_window and trigger_ready and cand is not None:
        side_lbl = "LONG CALL SCALP" if cand.right == "C" else "LONG PUT SCALP"
        readiness = "ACTIONABLE"
        headline = f"ACTIONABLE — Gamma-Flip {side_lbl} ({DELTA_TIER_SPECS[delta_tier]['label']})"
        subheadline = (
            f"Completed 1m bar SPX {prev_close:.2f} → {spot:.2f} crossed GFlip {gamma_flip:.1f} "
            f"(VIX {vix_val:.2f} • Close {close_str*100:.0f}% • OR {or_em_ratio:.2f} EM • IV/VIX {atm_iv_vix:.2f}×). "
            f"BUY {_fmt_strike(cand.strike)}{cand.right} @ ${cand.ask:.2f} • SL ${cand.stop_loss_price:.2f} (-35%) • "
            f"Trail ${cand.trail_arm_price:.2f} (+40%) • TP ${cand.take_profit_price:.2f} (+150%) • {SCALP_TIME_STOP_MINUTES}m."
        )
    elif skip_fomc and is_fomc_day:
        readiness = "STAND_DOWN"
        headline = "STAND DOWN — FOMC Rate Decision Blackout"
        subheadline = "Scheduled FOMC announcement day — Sniper Pack v2 stands down to avoid pre-Fed vol pin chop."
    elif require_below_50dma and has_50_hist and not below_50_val:
        readiness = "STAND_DOWN"
        headline = f"STAND DOWN — Bull Uptrend (Prior Close {prev_day_c:.1f} > 50-DMA {sma50_val:.1f})"
        subheadline = "Gamma-Flip Cross arms only in pullback/bear regimes (prior close ≤ 50-DMA: 88.9% WR, PF 10.31)."
    elif require_vix_gate and vix_val < min_vix:
        readiness = "STAND_DOWN"
        headline = f"STAND DOWN — VIX {vix_val:.2f} Below Active-Vol Floor ({min_vix:.0f})"
        subheadline = "Dealer Gamma-Flip Cross requires VIX ≥ 16 to avoid low-vol pin chop."
    elif not regime_ready:
        blocked = [g.label for g in gates if g.status == "FAIL"]
        if blocked:
            readiness = "STAND_DOWN"
            headline = "STAND DOWN — Sniper Pack v2 Gate Blocked"
            subheadline = f"Blocked by: {', '.join(blocked)}."
        else:
            readiness = "READY_BEFORE_WINDOW"
            headline = f"WARMING UP ({warmup_bars}/15 bars) — Monitoring Gamma Flip {display_gf:.1f}"
            subheadline = f"VIX {vix_val:.2f} active. Waiting for full 15-bar EMA9/ATR14 warmup."
    elif cur_mins < start_mins:
        readiness = "READY_BEFORE_WINDOW"
        headline = f"ARMED FOR {window_start_cst} CST — Watching Gamma Flip {display_gf:.1f}"
        subheadline = f"VIX {vix_val:.2f} ≥ {min_vix:.0f} PASS (T-{max(0, mins_to_win)}m). Monitoring clean completed-bar cross across {display_gf:.1f}."
    elif pre_armed and cand is not None:
        side_lbl = "LONG CALL" if pre_armed_dir == "LONG_CALL" else "LONG PUT"
        readiness = "READY_BEFORE_WINDOW"
        headline = f"PRE-ARMED (≤5p) — Stage {side_lbl} {_fmt_strike(cand.strike)}{cand.right} Ahead of Bar Close!"
        subheadline = (
            f"SPX {display_spot:.2f} is {abs(dist_gf):.1f}p from GFlip {display_gf:.1f} • All Sniper Pack v2 guards PASS. "
            f"Stage {_fmt_strike(cand.strike)}{cand.right} (~${cand.ask:.2f}) in broker now to execute cleanly on 1m bar close."
        )
    else:
        readiness = "READY_BEFORE_WINDOW"
        headline = f"WATCHING GAMMA FLIP {display_gf:.1f} ({window_start_cst}–{window_end_cst} CST)"
        subheadline = (
            f"VIX {vix_val:.2f} • OR {or_em_ratio:.2f} EM • IV/VIX {atm_iv_vix:.2f}× • "
            f"Wall Room {wall_room_pts:+.1f}p • SPX {display_spot:.2f} ({dist_gf:+.1f}p vs GFlip)."
        )

    return GammaFlipLiveResponse(
        ticker=t_upper,
        timestamp=ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        time_cst=time_cst_str,
        session_date=session_date,
        source=source,
        readiness=readiness,
        headline=headline,
        subheadline=subheadline,
        window_start_cst=window_start_cst,
        window_end_cst=window_end_cst,
        minutes_to_window=mins_to_win,
        min_vix=min_vix,
        delta_tier=delta_tier,
        max_entry_ask=max_entry_ask,
        side_mode=side_mode,
        spot=round(display_spot, 2),
        prev_close=round(prev_close, 2),
        net_gex=round(net_gex, 2),
        call_wall=round(call_wall, 2),
        put_wall=round(put_wall, 2),
        gamma_flip=round(display_gf, 2),
        prev_gamma_flip=round(prev_gamma_flip, 2),
        expected_move=round(expected_move, 2),
        vix=round(vix_val, 2),
        vix1d=round(vix1d_val, 2),
        ema9=round(ema9, 2),
        atr14=round(atr14, 3),
        mom5=round(mom5, 3),
        bar_body=round(bar_body, 3),
        close_strength=close_str,
        wall_room_pts=wall_room_pts,
        wall_room_em_ratio=wall_room_em,
        opening_range_pts=round(opening_range_pts, 2),
        opening_range_em_ratio=or_em_ratio,
        atm_iv_to_vix=atm_iv_vix,
        is_fomc_day=is_fomc_day,
        pos_gex_iv_stood_down=pos_gex_iv_stood_down,
        sma50=round(sma50_val, 2),
        below_50dma=below_50_val,
        prior_crosses_before_window=prior_crosses_before_window,
        dist_to_gflip_pts=dist_gf,
        pre_armed=pre_armed,
        pre_armed_direction=pre_armed_dir,
        warmup_bars=warmup_bars,
        cross_direction=cross_dir,
        gates=gates,
        recommendation=cand,
        alt_tier_recommendation=alt_cand,
        auto_alert_enabled=auto_alert_enabled,
        kill_switch=kill_switch_state,
    )


def format_gamma_flip_alert_event(live: GammaFlipLiveResponse) -> AlertEvent:
    """Build SQLite + Gmail/Discord/Telegram ENTRY AlertEvent for 1x/day Dealer Gamma-Flip Core Scalp."""
    primary = live.recommendation
    assert primary is not None
    alt = live.alt_tier_recommendation
    side_lbl = "Long Call Scalp (Upward Reclaim)" if primary.right == "C" else "Long Put Scalp (Downward Break)"
    tier_lbl = DELTA_TIER_SPECS[primary.delta_tier]["label"]

    lines = [
        f"DEALER GAMMA-FLIP CORE SCALP ENTRY ({live.time_cst}) — {side_lbl.upper()}",
        f"SPX {live.prev_close:.2f} → {live.spot:.2f} crossed Gamma Flip {live.gamma_flip:.2f} | VIX {live.vix:.2f} | Net GEX {_fmt_gex(live.net_gex)}",
        f"PRIMARY ({tier_lbl}): {primary.order_ticket_text}",
        (
            f"BROKER BRACKET: Strict SL ${primary.stop_loss_price:.2f} (-35%, Risk ~${primary.stop_loss_risk_contract:.0f}) | "
            f"Trail Arm ${primary.trail_arm_price:.2f} (+40% → 20% pullback, Min Floor ${primary.trail_floor_price:.2f} +15%) | "
            f"Hard TP ${primary.take_profit_price:.2f} (+150%) | Time Stop: {SCALP_TIME_STOP_MINUTES}m (or 14:45 CST EOD)."
        ),
    ]
    if alt is not None:
        lines.append(f"ALT ({DELTA_TIER_SPECS[alt.delta_tier]['label']}): {alt.order_ticket_text}")
    lines.append(
        f"Impulse: Body {live.bar_body:+.2f} • Mom5 {live.mom5:+.2f} • ATR14 {live.atr14:.2f} • EMA9 {live.ema9:.2f}"
    )

    details: dict[str, Any] = {
        "source_tag": "GAMMA_FLIP",
        "session_date": live.session_date,
        "time_cst": live.time_cst,
        "direction": primary.strategy,
        "delta_tier": tier_lbl,
        "spot": live.spot,
        "gamma_flip": live.gamma_flip,
        "vix": live.vix,
        "net_gex": live.net_gex,
        "primary_ticket": primary.order_ticket_text,
        "entry_ask": primary.ask,
        "entry_limit": primary.limit_entry,
        "stop_loss_price": primary.stop_loss_price,
        "stop_loss_risk": primary.stop_loss_risk_contract,
        "trail_arm_price": primary.trail_arm_price,
        "trail_floor_price": primary.trail_floor_price,
        "take_profit_price": primary.take_profit_price,
        "time_stop_minutes": SCALP_TIME_STOP_MINUTES,
        "window_cutoff_cst": live.window_end_cst,
        "risk_cap": f"${live.max_entry_ask:.0f}" if live.max_entry_ask is not None else "Uncapped",
    }
    if alt is not None:
        details["alt_tier_ticket"] = alt.order_ticket_text

    return AlertEvent(
        timestamp=live.timestamp,
        ticker=live.ticker,
        event_type="NEW_TICKET",
        strategy=primary.strategy,
        title=(
            f"Gamma-Flip SCALP ENTRY {'CALL' if primary.right == 'C' else 'PUT'} "
            f"({_fmt_strike(primary.strike)}{primary.right} @ ${primary.ask:.2f} | SL ${primary.stop_loss_price:.2f})"
        ),
        message="\n".join(lines),
        details=details,
    )


def format_gamma_flip_exit_alert_event(
    triggered: GammaFlipTriggeredAlert,
    *,
    exit_timestamp: str,
) -> AlertEvent:
    """Build SQLite + Gmail/Discord/Telegram EXIT AlertEvent when live Core Scalp closes."""
    primary = triggered.primary
    reason = triggered.exit_reason or "TIME_STOP"
    exit_bid = float(triggered.exit_bid if triggered.exit_bid is not None else (triggered.current_bid or 0.0))
    nat_pnl = float(triggered.exit_natural_pnl or 0.0)
    lim_pnl = float(triggered.exit_limit_pnl or 0.0)
    roi_pct = float(triggered.exit_roi_pct or 0.0)
    peak_b = float(triggered.peak_bid or primary.ask)

    if reason in ("TAKE_PROFIT", "TRAILING_STOP"):
        event_type: Literal["EXIT_TAKE_PROFIT", "EXIT_STOP_LOSS", "EXIT_TIME_STOP"] = "EXIT_TAKE_PROFIT"
    elif reason == "STOP_LOSS":
        event_type = "EXIT_STOP_LOSS"
    else:
        event_type = "EXIT_TIME_STOP"

    reason_label = {
        "TRAILING_STOP": "TRAILING STOP",
        "TAKE_PROFIT": "HARD TAKE PROFIT (+150%)",
        "STOP_LOSS": "STRICT STOP LOSS (-35%)",
        "TIME_STOP": f"{SCALP_TIME_STOP_MINUTES}m TIME STOP",
        "EOD_FLATTEN": "14:45 CST EOD FLATTEN",
    }[reason]

    sign_pnl = "+" if nat_pnl >= 0 else "-"
    lines = [
        f"DEALER GAMMA-FLIP SCALP EXIT — {reason_label} ({triggered.exit_time_cst or ''})",
        f"CLOSED 1x {triggered.ticker} {primary.expiration} {_fmt_strike(primary.strike)}{primary.right} ({primary.strategy})",
        f"Entry Ask: ${primary.ask:.2f} → Exit Bid: ${exit_bid:.2f} (Peak Bid: ${peak_b:.2f} • Trail Armed: {'YES' if triggered.trail_armed else 'NO'})",
        f"Realized P&L (Natural): {sign_pnl}${abs(nat_pnl):,.2f} ({roi_pct:+.1f}% ROI) | Limit P&L: {'+' if lim_pnl >= 0 else '-'}${abs(lim_pnl):,.2f}",
        f"Held: {triggered.minutes_held}m | SPX {triggered.spot_at_trigger:.2f} → {triggered.exit_spot or 0.0:.2f}",
    ]

    return AlertEvent(
        timestamp=exit_timestamp,
        ticker=triggered.ticker,
        event_type=event_type,
        strategy=primary.strategy,
        title=(
            f"Gamma-Flip SCALP EXIT [{reason_label}] "
            f"{_fmt_strike(primary.strike)}{primary.right} {sign_pnl}${abs(nat_pnl):,.0f} ({roi_pct:+.0f}%)"
        ),
        message="\n".join(lines),
        details={
            "source_tag": "GAMMA_FLIP",
            "session_date": triggered.session_date,
            "exit_reason": reason,
            "entry_time_cst": triggered.triggered_time_cst,
            "exit_time_cst": triggered.exit_time_cst,
            "hold_minutes": triggered.minutes_held,
            "strike": primary.strike,
            "right": primary.right,
            "entry_ask": primary.ask,
            "exit_bid": exit_bid,
            "peak_bid": peak_b,
            "trail_armed": triggered.trail_armed,
            "exit_natural_pnl": nat_pnl,
            "exit_limit_pnl": lim_pnl,
            "exit_roi_pct": roi_pct,
        },
    )


def _side_stats(trades: list[GammaFlipTradeRecord]) -> GammaFlipSideStats:
    n = len(trades)
    if n == 0:
        return GammaFlipSideStats(
            trades=0,
            wins=0,
            win_rate_pct=0.0,
            avg_entry_ask=0.0,
            natural_pnl=0.0,
            limit_pnl=0.0,
            avg_roi_pct=0.0,
            profit_factor=0.0,
            t_stat=0.0,
        )
    pnls = [t.natural_pnl for t in trades]
    wins = sum(1 for p in pnls if p > 0.0)
    gw = sum(p for p in pnls if p > 0.0)
    gl = abs(sum(p for p in pnls if p <= 0.0))
    pf = (gw / gl) if gl > 0.0 else (99.0 if gw > 0.0 else 0.0)
    mean_p = sum(pnls) / n
    if n > 1:
        var = sum((p - mean_p) ** 2 for p in pnls) / (n - 1)
        std = math.sqrt(var)
        t_stat = (mean_p / (std / math.sqrt(n))) if std > 1e-9 else 0.0
    else:
        t_stat = 0.0
    return GammaFlipSideStats(
        trades=n,
        wins=wins,
        win_rate_pct=round(100.0 * wins / n, 1),
        avg_entry_ask=round(sum(t.entry_ask for t in trades) / n, 2),
        natural_pnl=round(sum(pnls), 2),
        limit_pnl=round(sum(t.limit_pnl for t in trades), 2),
        avg_roi_pct=round(sum(t.roi_pct for t in trades) / n, 1),
        profit_factor=round(pf, 2),
        t_stat=round(t_stat, 2),
    )


def run_gamma_flip_backtest(
    req: GammaFlipBacktestRequest,
    cache_dir: Path,
) -> GammaFlipBacktestResponse:
    """Run exact zero-lookahead 5-year historical backtest for Dealer Gamma-Flip Cross."""
    t_upper = req.ticker.strip().upper() or "SPX"
    start_mins = _parse_cst_mins(req.window_start_cst, 535)
    end_mins = _parse_cst_mins(req.window_end_cst, 660)

    from app.cache_manifest import list_cached_1m_dates_fast
    import pickle

    all_dates = list_cached_1m_dates_fast(cache_dir, t_upper)
    if not all_dates:
        raise ValueError(f"No cached 1m sessions found for {t_upper} in {cache_dir}.")

    avail_start, avail_end = all_dates[0], all_dates[-1]
    sel_start = req.start_date or avail_start
    sel_end = req.end_date or avail_end
    target_dates = [d for d in all_dates if sel_start <= d <= sel_end]
    if not target_dates:
        raise ValueError(f"No cached 1m sessions in range {sel_start}..{sel_end}.")

    # Fast 1-file binary bundle hydration for Gamma-Flip v4 index (eliminates 1,250+ JSON file reads across bind mounts)
    resolved_cache = str(cache_dir.resolve())
    index_dir = cache_dir / ".gamma_flip_scalp_index_v4"
    bundle_path = index_dir / f"_bundle_{t_upper}_v1.pkl"
    recent_tail = set(all_dates[-3:])
    with _GF_CACHE_LOCK:
        missing_in_ram = [d for d in target_dates if (resolved_cache, t_upper, d) not in _GF_DAY_CACHE]

    bundle_dirty = False
    b_days_gf: dict[str, Optional[dict[str, Any]]] = {}
    if missing_in_ram and bundle_path.exists():
        try:
            with bundle_path.open("rb") as _bfh:
                b_data = pickle.load(_bfh)
            if isinstance(b_data, dict) and b_data.get("v") == 1 and isinstance(b_data.get("days"), dict):
                b_days_gf = b_data["days"]
                hydrated_gf: dict[tuple[str, str, str], Optional[dict[str, Any]]] = {}
                for ds in missing_in_ram:
                    if ds in b_days_gf and ds not in recent_tail:
                        hydrated_gf[(resolved_cache, t_upper, ds)] = b_days_gf[ds]
                if hydrated_gf:
                    with _GF_CACHE_LOCK:
                        _GF_DAY_CACHE.update(hydrated_gf)
            else:
                bundle_dirty = True
        except Exception:
            bundle_dirty = True
    elif missing_in_ram and not bundle_path.exists():
        bundle_dirty = True

    with _GF_CACHE_LOCK:
        still_missing_gf = [d for d in target_dates if (resolved_cache, t_upper, d) not in _GF_DAY_CACHE]
    if still_missing_gf:
        with ThreadPoolExecutor(max_workers=6) as ex:
            built_gf = list(ex.map(lambda d: (d, _load_cached_day_gamma_flip(t_upper, d, cache_dir)), still_missing_gf))
        for ds, d_val in built_gf:
            if b_days_gf.get(ds) is not d_val:
                b_days_gf[ds] = d_val
                bundle_dirty = True
        if bundle_dirty and b_days_gf:
            try:
                index_dir.mkdir(parents=True, exist_ok=True)
                tmp_b = index_dir / f"._bundle_{t_upper}_{threading.get_ident()}.tmp"
                tmp_b.write_bytes(pickle.dumps({"v": 1, "days": b_days_gf}, protocol=pickle.HIGHEST_PROTOCOL))
                tmp_b.replace(bundle_path)
            except Exception:
                pass

    with _GF_CACHE_LOCK:
        parsed_days = [_GF_DAY_CACHE.get((resolved_cache, t_upper, d)) for d in target_dates]

    valid_days = [d for d in parsed_days if d is not None]
    sma50_map = _compute_sma50_map(cache_dir, t_upper) if req.require_below_50dma else {}
    trades: list[GammaFlipTradeRecord] = []
    cum_nat = 0.0
    cum_lim = 0.0
    daily_pnls: list[float] = []
    shadow_hist: list[dict[str, Any]] = []
    ks_blocked_trades = 0
    ks_trips = 0
    ks_was_tripped = False

    for day in valid_days:
        candidates = day["candidates"]
        z_map = day["z_chains_by_ep"]
        bars_meta = day["bars_meta"]
        quote_bids = day["quote_bids"]
        min_exp = day["min_exp"]
        n_bars = len(bars_meta)
        day_pnl = 0.0
        rt_fee = round(2.0 * req.fee_per_leg, 2)

        # Sniper Pack v2 Gate: Skip FOMC Rate-Decision Days
        if req.skip_fomc and is_fomc_month_end_date(day["date"]):
            daily_pnls.append(0.0)
            continue

        # Causal 50-DMA Gate: Prior Close <= 50-DMA (Pullback / Bear Regime Only)
        if req.require_below_50dma:
            s50 = sma50_map.get(day["date"])
            if s50 is not None and s50[3] and not s50[2]:
                daily_pnls.append(0.0)
                continue

        # Sniper Pack Gate: Fresh Flip (0 prior opening-chop crosses strictly before start_mins)
        prior_before_win = sum(1 for c in candidates if int(c["mins"]) < start_mins)
        if req.require_fresh_flip and prior_before_win > 0:
            daily_pnls.append(0.0)
            continue

        or_width_pts = _compute_opening_range_from_pre_hl(day.get("pre_bars_hl", []), start_mins)

        for b in candidates:
            m = int(b["mins"])
            if m < start_mins:
                continue
            if m > end_mins:
                break
            if req.require_vix_gate and float(b["vix"]) < req.min_vix:
                continue

            c_dir: GammaFlipDirection = b["cross_dir"]
            if req.side_mode == "CALL_ONLY" and c_dir != "LONG_CALL":
                continue
            if req.side_mode == "PUT_ONLY" and c_dir != "LONG_PUT":
                continue

            right: Literal["C", "P"] = "C" if c_dir == "LONG_CALL" else "P"

            # Sniper Pack Gate: Strong Close (>= 70% candle location, reject >30% rejection wicks)
            if req.require_strong_close:
                cs = compute_close_strength(float(b["high"]), float(b["low"]), float(b["close"]), right)
                if cs < SNIPER_MIN_CLOSE_STRENGTH:
                    continue

            # Sniper Pack Gate: Opposing Dealer Wall Room (>= 0.35 * Expected Move)
            if req.require_wall_room:
                _, w_em = compute_wall_room(
                    float(b["close"]), float(b["cw"]), float(b["pw"]), float(b["em"]), right
                )
                if w_em < SNIPER_MIN_WALL_ROOM_EM:
                    continue

            # Sniper Pack v3 Gate: Intraday Range-Extreme Breakout (>= 90% session range; stand down morning if 1st cross is mid-range chop)
            if req.require_range_extreme:
                d_hi = float(b.get("day_high") or b["high"])
                d_lo = float(b.get("day_low") or b["low"])
                if compute_aligned_range_position(d_hi, d_lo, float(b["close"]), right) < SNIPER_MIN_RANGE_EXTREME_POS:
                    break

            # Sniper Pack v2 Gate: Active Opening Range (>= 0.50 * EM, stand down morning if sleepy pin)
            if req.require_active_open:
                em_bar = max(float(b["em"]), 1.0)
                if (or_width_pts / em_bar) < SNIPER_MIN_OPENING_RANGE_EM:
                    break

            # Exact zero-lookahead causal fill: bar i close == chains[i + 1 + fill_delay_minutes]
            fill_meta = b.get("fill_bars", {}).get(str(req.fill_delay_minutes))
            if not fill_meta:
                continue
            z_chain = z_map.get(int(fill_meta["ep"]))
            if not z_chain:
                continue
            fill_idx = int(fill_meta["idx"])
            fill_time_str = str(fill_meta["time_cst"])
            if fill_idx >= n_bars - 1:
                continue

            cand = pick_gamma_flip_option(
                z_chain,
                right=right,
                spot=float(b["close"]),
                gamma_flip_level=float(b["gf"]),
                expiration=min_exp,
                ticker=t_upper,
                delta_tier=req.delta_tier,
                max_spread_pct=req.max_spread_pct,
                max_entry_ask=req.max_entry_ask,
                fee_per_leg=req.fee_per_leg,
            )
            if cand is None:
                continue
            if req.require_liquidity_guard and not cand.passes_liquidity_guard:
                continue
            if not cand.passes_risk_cap:
                continue

            # Sniper Pack v2 Gate: Pos-GEX IV-Crush Guard (Net GEX > 0 & 0DTE ATM IV / VIX > 1.35x -> stand down day)
            if req.require_pos_gex_iv_guard:
                atm_iv_vix = compute_atm_iv_to_vix(z_chain, float(b["close"]), float(b["vix"]))
                if is_pos_gex_iv_crush_blocked(float(b["net_gex"]), atm_iv_vix, SNIPER_POS_GEX_MAX_IV_VIX):
                    break

            # Walk forward minute-by-minute applying locked Core Scalp exits (-35% SL / +40% Trail / +150% TP / 45m / 14:45 EOD)
            bid_map = quote_bids.get((round(float(cand.strike), 2), right), {})
            peak_bid = cand.ask
            trail_armed = False
            exit_bid: Optional[float] = None
            exit_reason: GammaFlipExitReason = "EOD_FLATTEN"
            exit_time_str = str(bars_meta[-1][2])
            exit_spot = float(bars_meta[-1][3])
            hold_mins = max(1, (n_bars - 1) - fill_idx)

            for k in range(fill_idx + 1, n_bars):
                ep_k, mins_k, t_str_k, spot_open_k = bars_meta[k]
                held_k = k - fill_idx
                raw_bid = bid_map.get(int(ep_k), 0.0)
                cur_bid = raw_bid if raw_bid > 0.0 else settle_gamma_flip_payout(cand, float(spot_open_k))
                peak_bid, trail_armed, _, reason_k = evaluate_scalp_exit_step(
                    entry_ask=cand.ask,
                    current_bid=cur_bid,
                    prev_peak_bid=peak_bid,
                    prev_trail_armed=trail_armed,
                    minutes_held=held_k,
                    cur_mins_cst=int(mins_k),
                )
                if reason_k is not None:
                    exit_bid = cur_bid
                    exit_reason = reason_k
                    exit_time_str = str(t_str_k)
                    exit_spot = round(float(spot_open_k), 2)
                    hold_mins = held_k
                    break

            if exit_bid is None:
                last_ep, _, last_t, last_open = bars_meta[-1]
                raw_last = bid_map.get(int(last_ep), 0.0)
                exit_bid = raw_last if raw_last > 0.0 else settle_gamma_flip_payout(cand, float(last_open))
                exit_reason = "EOD_FLATTEN"
                exit_time_str = str(last_t)
                exit_spot = round(float(last_open), 2)
                hold_mins = max(1, (n_bars - 1) - fill_idx)

            nat_pnl = round((exit_bid - cand.ask) * 100.0 - rt_fee, 2)
            lim_pnl = round((exit_bid - cand.limit_entry) * 100.0 - rt_fee, 2)
            roi_pct = round((nat_pnl / (cand.ask * 100.0)) * 100.0, 2) if cand.ask > 0 else 0.0
            eq_1k = round((nat_pnl / (cand.ask * 100.0)) * 1000.0, 2) if cand.ask > 0 else 0.0

            ks_st = _evaluate_gf_kill_switch(shadow_hist)
            tripped_now = ks_st.status == "STAND_DOWN"
            if tripped_now and not ks_was_tripped:
                ks_trips += 1
            ks_was_tripped = tripped_now

            # Always shadow-track settled outcome so rolling 10t window auto-rearms on recovery
            shadow_hist.append({"date": day["date"], "natural_pnl": nat_pnl, "is_win": nat_pnl > 0.0})

            if req.enforce_kill_switch and tripped_now:
                ks_blocked_trades += 1
                break  # Skip live entry for this session; day_pnl remains 0.0

            cum_nat = round(cum_nat + nat_pnl, 2)
            cum_lim = round(cum_lim + lim_pnl, 2)
            day_pnl = nat_pnl
            move_fav = (
                round(exit_spot - float(b["close"]), 2)
                if right == "C"
                else round(float(b["close"]) - exit_spot, 2)
            )

            trades.append(
                GammaFlipTradeRecord(
                    date=day["date"],
                    trigger_time_cst=b["time_cst"],
                    fill_time_cst=fill_time_str,
                    exit_time_cst=exit_time_str,
                    hold_minutes=hold_mins,
                    strategy=c_dir,
                    right=right,
                    spot_entry=round(float(b["close"]), 2),
                    exit_spot=exit_spot,
                    gamma_flip_level=round(float(b["gf"]), 2),
                    move_in_favor_pts=move_fav,
                    net_gex=round(float(b["net_gex"]), 2),
                    vix=round(float(b["vix"]), 2),
                    ema9=round(float(b["ema9"]), 2),
                    atr14=round(float(b["atr14"]), 3),
                    mom5=round(float(b["mom5"]), 3),
                    strike=cand.strike,
                    delta=cand.delta,
                    entry_mid=cand.mid,
                    entry_limit=cand.limit_entry,
                    entry_ask=cand.ask,
                    peak_bid=round(peak_bid, 2),
                    exit_bid=round(exit_bid, 2),
                    exit_reason=exit_reason,
                    trail_armed=trail_armed,
                    spread_pct=cand.spread_pct,
                    max_risk_contract=cand.max_risk_contract,
                    stop_loss_risk_contract=cand.stop_loss_risk_contract,
                    natural_pnl=nat_pnl,
                    limit_pnl=lim_pnl,
                    roi_pct=roi_pct,
                    equal_1k_pnl=eq_1k,
                    cumulative_natural_pnl=cum_nat,
                    cumulative_limit_pnl=cum_lim,
                    is_win=nat_pnl > 0.0,
                )
            )
            break  # Strict 1x/day Sniper cap!

        daily_pnls.append(day_pnl)

    # Aggregate statistics & equity curve
    n_trades = len(trades)
    n_days = len(valid_days)
    wins = sum(1 for t in trades if t.is_win)
    losses = n_trades - wins

    nat_pnls = [t.natural_pnl for t in trades]
    lim_pnls = [t.limit_pnl for t in trades]
    eq_pnls = [t.equal_1k_pnl for t in trades]
    asks = [t.entry_ask for t in trades]

    gw = sum(p for p in nat_pnls if p > 0.0)
    gl = abs(sum(p for p in nat_pnls if p <= 0.0))
    pf = (gw / gl) if gl > 0.0 else (99.0 if gw > 0.0 else 0.0)

    peak = 0.0
    max_dd = 0.0
    run_c = 0.0
    max_consec_l = 0
    cur_l = 0
    equity_curve: list[Last30mEquityPoint] = []
    for t in trades:
        run_c = round(run_c + t.natural_pnl, 2)
        if run_c > peak:
            peak = run_c
        dd = round(peak - run_c, 2)
        if dd > max_dd:
            max_dd = dd
        if t.is_win:
            cur_l = 0
        else:
            cur_l += 1
            if cur_l > max_consec_l:
                max_consec_l = cur_l
        equity_curve.append(
            Last30mEquityPoint(
                date=t.date,
                daily_limit_pnl=t.natural_pnl,
                cumulative_limit_pnl=t.cumulative_limit_pnl,
                cumulative_natural_pnl=t.cumulative_natural_pnl,
                strategy=None,
                is_win=t.is_win,
            )
        )

    if n_trades > 1:
        mean_p = sum(nat_pnls) / n_trades
        std_p = math.sqrt(sum((p - mean_p) ** 2 for p in nat_pnls) / (n_trades - 1))
        t_stat = (mean_p / (std_p / math.sqrt(n_trades))) if std_p > 1e-9 else 0.0
    else:
        t_stat = 0.0

    if n_days > 1:
        d_mean = sum(daily_pnls) / n_days
        d_std = math.sqrt(sum((p - d_mean) ** 2 for p in daily_pnls) / (n_days - 1))
        sharpe = (d_mean / d_std) * math.sqrt(252.0) if d_std > 1e-9 else 0.0
    else:
        sharpe = 0.0

    def _build_periods(key_fn) -> list[Last30mPeriodPnl]:
        buckets: dict[str, list[GammaFlipTradeRecord]] = defaultdict(list)
        for tr in trades:
            buckets[key_fn(tr.date)].append(tr)
        res_p: list[Last30mPeriodPnl] = []
        for per in sorted(buckets.keys()):
            rows = buckets[per]
            w_cnt = sum(1 for r in rows if r.is_win)
            res_p.append(
                Last30mPeriodPnl(
                    period=per,
                    trades=len(rows),
                    wins=w_cnt,
                    limit_pnl=round(sum(r.limit_pnl for r in rows), 2),
                    natural_pnl=round(sum(r.natural_pnl for r in rows), 2),
                )
            )
        return res_p

    yearly = _build_periods(lambda d: d[:4])
    quarterly = _build_periods(lambda d: f"{d[:4]}-Q{(int(d[5:7]) - 1) // 3 + 1}")
    monthly = _build_periods(lambda d: d[:7])

    summary = GammaFlipBacktestSummary(
        total_days_scanned=n_days,
        total_trades=n_trades,
        skipped_days=max(0, n_days - n_trades),
        wins=wins,
        losses=losses,
        win_rate_pct=round(100.0 * wins / n_trades, 1) if n_trades else 0.0,
        avg_entry_ask=round(sum(asks) / n_trades, 2) if n_trades else 0.0,
        median_entry_ask=round(float(np.median(asks)), 2) if n_trades else 0.0,
        avg_entry_limit=round(sum(t.entry_limit for t in trades) / n_trades, 2) if n_trades else 0.0,
        avg_max_risk_contract=round(sum(t.max_risk_contract for t in trades) / n_trades, 2) if n_trades else 0.0,
        avg_sl_risk_contract=round(sum(t.stop_loss_risk_contract for t in trades) / n_trades, 2) if n_trades else 0.0,
        avg_hold_minutes=round(sum(t.hold_minutes for t in trades) / n_trades, 1) if n_trades else 0.0,
        trailing_stops=sum(1 for t in trades if t.exit_reason == "TRAILING_STOP"),
        take_profits=sum(1 for t in trades if t.exit_reason == "TAKE_PROFIT"),
        stop_losses=sum(1 for t in trades if t.exit_reason == "STOP_LOSS"),
        time_stops=sum(1 for t in trades if t.exit_reason == "TIME_STOP"),
        eod_flattens=sum(1 for t in trades if t.exit_reason == "EOD_FLATTEN"),
        total_natural_pnl=round(sum(nat_pnls), 2),
        total_limit_pnl=round(sum(lim_pnls), 2),
        total_equal_1k_pnl=round(sum(eq_pnls), 2),
        avg_trade_natural_pnl=round(sum(nat_pnls) / n_trades, 2) if n_trades else 0.0,
        avg_roi_pct=round(sum(t.roi_pct for t in trades) / n_trades, 1) if n_trades else 0.0,
        profit_factor=round(pf, 2),
        max_drawdown=round(max_dd, 2),
        t_stat=round(t_stat, 2),
        sharpe_ratio=round(sharpe, 2),
        green_months=sum(1 for m in monthly if m.natural_pnl > 0.0),
        total_months=len(monthly),
        profitable_years=sum(1 for y in yearly if y.natural_pnl > 0.0),
        total_years=len(yearly),
        max_consecutive_losses=max_consec_l,
        long_call=_side_stats([t for t in trades if t.right == "C"]),
        long_put=_side_stats([t for t in trades if t.right == "P"]),
        kill_switch_blocked_trades=ks_blocked_trades,
        kill_switch_trips=ks_trips,
    )

    final_ks = _evaluate_gf_kill_switch(shadow_hist)

    return GammaFlipBacktestResponse(
        ticker=t_upper,
        start_date=valid_days[0]["date"] if valid_days else sel_start,
        end_date=valid_days[-1]["date"] if valid_days else sel_end,
        available_start_date=avail_start,
        available_end_date=avail_end,
        window_start_cst=req.window_start_cst,
        window_end_cst=req.window_end_cst,
        min_vix=req.min_vix,
        delta_tier=req.delta_tier,
        max_entry_ask=req.max_entry_ask,
        side_mode=req.side_mode,
        require_vix_gate=req.require_vix_gate,
        require_liquidity_guard=req.require_liquidity_guard,
        require_fresh_flip=req.require_fresh_flip,
        require_strong_close=req.require_strong_close,
        require_wall_room=req.require_wall_room,
        skip_fomc=req.skip_fomc,
        require_active_open=req.require_active_open,
        require_pos_gex_iv_guard=req.require_pos_gex_iv_guard,
        require_range_extreme=req.require_range_extreme,
        require_below_50dma=req.require_below_50dma,
        fill_delay_minutes=req.fill_delay_minutes,
        enforce_kill_switch=req.enforce_kill_switch,
        kill_switch=final_ks,
        summary=summary,
        yearly=yearly,
        quarterly=quarterly,
        monthly=monthly,
        equity_curve=equity_curve,
        trades=list(reversed(trades)),
    )


def list_gamma_flip_simulation_dates(
    ticker: str,
    live_ticks_dir: Path,
    cache_dir: Path,
) -> list[str]:
    return list_butterfly_simulation_dates(ticker, live_ticks_dir, cache_dir)


def simulate_gamma_flip_day(
    req: GammaFlipSimRequest,
    *,
    live_ticks_dir: Path,
    cache_dir: Path,
) -> GammaFlipSimResponse:
    """Minute-by-minute replay of Dealer Gamma-Flip Cross readiness, single-leg fill & 15:00 CST settlement."""
    t_upper = req.ticker.strip().upper() or "SPX"
    target_date = req.date.strip()
    available = list_gamma_flip_simulation_dates(t_upper, live_ticks_dir, cache_dir)

    day_dir = cache_dir / f"{t_upper}_{target_date}_1m"
    bp = day_dir / "bars.parquet"
    cp = day_dir / "chains.parquet"
    if not (bp.exists() and cp.exists()):
        raise LookupError(f"No cached 1m data found for {t_upper} on {target_date}.")

    bars_df = pl.read_parquet(bp).sort("bar_epoch")
    chains_df = pl.read_parquet(cp)
    if bars_df.is_empty() or chains_df.is_empty():
        raise LookupError(f"Empty 1m data for {t_upper} on {target_date}.")

    min_exp, gex_map = _compute_day_gex_vectorized(bars_df, chains_df, target_date)
    if not gex_map:
        raise ValueError(f"Could not compute GEX profile for {t_upper} on {target_date}.")

    # Index all 0DTE quotes for every minute of this single day
    ch0 = chains_df.filter(pl.col("expiration") == min_exp)
    has_iv = "iv" in ch0.columns
    cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma"] + (["iv"] if has_iv else [])
    z_by_ep: dict[int, dict[str, dict[float, tuple[float, float, float, float, float, float]]]] = {}
    for row in ch0.select(cols).iter_rows():
        ep_i = int(row[0])
        st_v = round(float(row[1]), 2)
        r_s = str(row[2]).upper()[:1]
        if r_s not in ("C", "P"):
            continue
        bid_v = float(row[3] or 0.0)
        ask_v = float(row[4] or 0.0)
        mid_raw = float(row[5] or 0.0)
        mid_v = mid_raw if mid_raw > 0.0 else 0.5 * (bid_v + ask_v)
        del_v = float(row[6] or 0.0)
        gam_v = float(row[7] or 0.0)
        iv_v = float(row[8] or 0.0) if has_iv else 0.0
        if not (math.isfinite(bid_v) and math.isfinite(ask_v)):
            continue
        z_by_ep.setdefault(ep_i, {"C": {}, "P": {}})[r_s][st_v] = (bid_v, ask_v, mid_v, del_v, gam_v, iv_v)

    raw_bars: list[dict[str, Any]] = []
    for r in bars_df.iter_rows(named=True):
        ep = int(r["bar_epoch"])
        dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        # Bar [ep, ep+59s] closes at ep+60; pair bar close with close-time GEX snapshot (ep+60, fallback ep on final bar)
        ng, cw, pw, gf, em = gex_map.get(
            ep + 60,
            gex_map.get(ep, (0.0, float(r["close"]), float(r["close"]), float(r["close"]), 0.0)),
        )
        raw_bars.append(
            {
                "ep": ep,
                "mins": dt_c.hour * 60 + dt_c.minute,
                "time_cst": dt_c.strftime("%H:%M CST"),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "vix": float(r["vix"]),
                "vix1d": float(r["vix1d"]),
                "net_gex": ng,
                "cw": cw,
                "pw": pw,
                "gf": gf,
                "em": em,
            }
        )

    enriched = compute_gamma_flip_bar_series(raw_bars)
    for i in range(len(enriched)):
        enriched[i]["prev_gf"] = enriched[i - 1]["gf"] if i > 0 else enriched[i]["gf"]

    win_start_mins = _parse_cst_mins(req.window_start_cst, 535)
    win_end_mins = _parse_cst_mins(req.window_end_cst, 660)
    replay_start_mins = _parse_cst_mins(req.start_time_cst, 525)
    rt_fee = round(2.0 * req.fee_per_leg, 2)
    prior_crosses_before_window = count_prior_crosses_before_window(enriched, win_start_mins)
    full_opening_range_pts = compute_opening_range_width(enriched, win_start_mins)
    is_fomc_day = is_fomc_month_end_date(target_date)
    prev_day_c_sim, sma50_sim, below_50_sim, has_50_hist_sim = get_live_sma50_regime(
        t_upper, target_date, cache_dir
    )

    # Strictly causal pre-session rolling 10-trade kill switch state (dates strictly < target_date)
    prior_dates = sorted(d for d in available if d < target_date)
    if prior_dates:
        try:
            prior_bt = run_gamma_flip_backtest(
                GammaFlipBacktestRequest(
                    ticker=t_upper,
                    start_date=prior_dates[0],
                    end_date=prior_dates[-1],
                    window_start_cst=req.window_start_cst,
                    window_end_cst=req.window_end_cst,
                    min_vix=req.min_vix,
                    delta_tier=req.delta_tier,
                    max_entry_ask=req.max_entry_ask,
                    side_mode=req.side_mode,
                    max_spread_pct=req.max_spread_pct,
                    require_vix_gate=req.require_vix_gate,
                    require_liquidity_guard=req.require_liquidity_guard,
                    require_fresh_flip=req.require_fresh_flip,
                    require_strong_close=req.require_strong_close,
                    require_wall_room=req.require_wall_room,
                    skip_fomc=req.skip_fomc,
                    require_active_open=req.require_active_open,
                    require_pos_gex_iv_guard=req.require_pos_gex_iv_guard,
                    require_range_extreme=req.require_range_extreme,
                    require_below_50dma=req.require_below_50dma,
                    fill_delay_minutes=req.fill_delay_minutes,
                    fee_per_leg=req.fee_per_leg,
                    enforce_kill_switch=False,
                ),
                cache_dir,
            )
            sim_ks = prior_bt.kill_switch or _evaluate_gf_kill_switch([])
        except Exception:
            sim_ks = _evaluate_gf_kill_switch([])
    else:
        sim_ks = _evaluate_gf_kill_switch([])
    sim_ks_blocked = bool(req.enforce_kill_switch and sim_ks.status == "STAND_DOWN")

    alt_tier: GammaFlipDeltaTier = "60D_ITM" if req.delta_tier == "45D_OTM" else "45D_OTM"

    active_ticket: Optional[GammaFlipCandidate] = None
    active_alt: Optional[GammaFlipCandidate] = None
    entry_frame_idx: Optional[int] = None
    entry_raw_idx: Optional[int] = None
    exit_frame_idx: Optional[int] = None
    trigger_time_actual = ""
    entry_time_actual = ""
    entry_spot_actual = 0.0
    active_open_stood_down = False
    pos_gex_iv_stood_down = False
    range_ext_stood_down = False
    # Pending exact causal fill: (fill_bar_idx, trig_time_cst, right, trig_spot, trig_gf, trig_net_gex, trig_vix)
    pending_fill: Optional[tuple[int, str, Literal["C", "P"], float, float, float, float]] = None

    # Live scalp tracking state
    pos_closed = False
    peak_bid = 0.0
    trail_armed = False
    active_stop_px = 0.0
    peak_pnl = 0.0
    trough_pnl = 0.0
    exit_reason_actual: Optional[GammaFlipExitReason] = None
    exit_time_actual: Optional[str] = None
    exit_spot_actual: Optional[float] = None
    exit_bid_actual: Optional[float] = None
    hold_mins_actual: Optional[int] = None
    final_nat_pnl: Optional[float] = None
    final_lim_pnl: Optional[float] = None
    frames: list[GammaFlipSimFrame] = []
    n_total = len(enriched)

    for raw_idx, b in enumerate(enriched):
        cur_mins = int(b["mins"])
        spot = round(float(b["close"]), 2)
        spot_open = round(float(b["open"]), 2)
        ep = int(b["ep"])
        # For live preview at bar close, chain[raw_idx + 1] is the exact causal quote at bar close
        quote_ep = int(enriched[min(n_total - 1, raw_idx + 1)]["ep"])
        z_chain_bar = z_by_ep.get(ep, {"C": {}, "P": {}})
        z_chain_close = z_by_ep.get(quote_ep, z_chain_bar)

        # Complete pending causal fill at exact bar index
        filled_this_bar = False
        if pending_fill is not None and raw_idx >= pending_fill[0] and active_ticket is None:
            _, trig_t, f_right, trig_spot, trig_gf, trig_net_gex, trig_vix = pending_fill
            filled = pick_gamma_flip_option(
                z_chain_bar,
                right=f_right,
                spot=trig_spot,
                gamma_flip_level=trig_gf,
                expiration=min_exp,
                ticker=t_upper,
                delta_tier=req.delta_tier,
                max_spread_pct=req.max_spread_pct,
                max_entry_ask=req.max_entry_ask,
                fee_per_leg=req.fee_per_leg,
            )
            filled_alt = pick_gamma_flip_option(
                z_chain_bar,
                right=f_right,
                spot=trig_spot,
                gamma_flip_level=trig_gf,
                expiration=min_exp,
                ticker=t_upper,
                delta_tier=alt_tier,
                max_spread_pct=req.max_spread_pct,
                max_entry_ask=req.max_entry_ask,
                fee_per_leg=req.fee_per_leg,
            )
            pending_fill = None
            if (
                filled is not None
                and ((not req.require_liquidity_guard) or filled.passes_liquidity_guard)
                and filled.passes_risk_cap
            ):
                trig_iv_vix = compute_atm_iv_to_vix(z_chain_bar, trig_spot, trig_vix)
                if req.require_pos_gex_iv_guard and is_pos_gex_iv_crush_blocked(
                    trig_net_gex, trig_iv_vix, SNIPER_POS_GEX_MAX_IV_VIX
                ):
                    pos_gex_iv_stood_down = True
                else:
                    active_ticket = filled
                    active_alt = filled_alt
                    entry_frame_idx = len(frames)
                    entry_raw_idx = raw_idx
                    trigger_time_actual = trig_t
                    entry_time_actual = b["time_cst"]
                    entry_spot_actual = trig_spot
                    peak_bid = filled.ask
                    trail_armed = False
                    active_stop_px = filled.stop_loss_price
                    filled_this_bar = True

        or_pts_now = (
            full_opening_range_pts
            if cur_mins >= win_start_mins
            else compute_opening_range_width(enriched[: raw_idx + 1], win_start_mins)
        )
        sim_day_hi = max(float(x["high"]) for x in enriched[: raw_idx + 1])
        sim_day_lo = min(float(x["low"]) for x in enriched[: raw_idx + 1])
        (
            gates,
            cross_dir,
            shown_cand,
            shown_alt,
            regime_ready,
            trigger_ready,
            _,
            _,
            close_str_now,
            _,
            wall_em_now,
            or_em_now,
            atm_iv_vix_now,
            _,
            _,
        ) = _evaluate_gamma_flip_gates(
            cur_mins=cur_mins,
            time_cst_str=b["time_cst"],
            window_start_cst=req.window_start_cst,
            window_end_cst=req.window_end_cst,
            start_mins=win_start_mins,
            end_mins=win_end_mins,
            spot=spot,
            prev_close=float(b["prev_close"]),
            bar_high=float(b["high"]),
            bar_low=float(b["low"]),
            net_gex=float(b["net_gex"]),
            call_wall=float(b["cw"]),
            put_wall=float(b["pw"]),
            expected_move=float(b["em"]),
            gamma_flip=float(b["gf"]),
            prev_gamma_flip=float(b["prev_gf"]),
            vix=float(b["vix"]),
            ema9=float(b["ema9"]),
            atr14=float(b["atr14"]),
            mom5=float(b["mom5"]),
            bar_body=float(b["bar_body"]),
            warmup_bars=int(b["warmup_bars"]),
            prior_crosses_before_window=prior_crosses_before_window if cur_mins >= win_start_mins else count_prior_crosses_before_window(enriched[: raw_idx + 1], win_start_mins),
            z_chain=z_chain_close,
            expiration=min_exp,
            ticker=t_upper,
            min_vix=req.min_vix,
            delta_tier=req.delta_tier,
            max_entry_ask=req.max_entry_ask,
            side_mode=req.side_mode,
            max_spread_pct=req.max_spread_pct,
            require_vix_gate=req.require_vix_gate,
            require_liquidity_guard=req.require_liquidity_guard,
            require_fresh_flip=req.require_fresh_flip,
            require_strong_close=req.require_strong_close,
            require_wall_room=req.require_wall_room,
            session_date=target_date,
            opening_range_pts=or_pts_now,
            skip_fomc=req.skip_fomc,
            require_active_open=req.require_active_open,
            require_pos_gex_iv_guard=req.require_pos_gex_iv_guard,
            require_range_extreme=req.require_range_extreme,
            require_below_50dma=req.require_below_50dma,
            prev_day_close=prev_day_c_sim,
            sma50=sma50_sim,
            below_50dma=below_50_sim,
            has_sma50_history=has_50_hist_sim,
            session_high=sim_day_hi,
            session_low=sim_day_lo,
            active_open_stood_down=active_open_stood_down,
            pos_gex_iv_stood_down=pos_gex_iv_stood_down,
            range_ext_stood_down=range_ext_stood_down,
            fee_per_leg=req.fee_per_leg,
            locked_ticket=active_ticket,
            locked_alt=active_alt,
            locked_entry_time=entry_time_actual,
        )

        # Schedule causal fill when cross triggers inside window & all Sniper Pack v2 guards pass
        in_window = win_start_mins <= cur_mins <= win_end_mins
        fomc_ok = (not req.skip_fomc) or (not is_fomc_day)
        sma50_ok = (not req.require_below_50dma) or (not has_50_hist_sim) or below_50_sim
        vix_ok = (not req.require_vix_gate) or (float(b["vix"]) >= req.min_vix)
        fresh_ok = (not req.require_fresh_flip) or (prior_crosses_before_window == 0)
        close_ok = (not req.require_strong_close) or (close_str_now >= SNIPER_MIN_CLOSE_STRENGTH)
        range_ext_ok = (
            (not req.require_range_extreme)
            or (cross_dir is None)
            or (
                compute_aligned_range_position(
                    sim_day_hi, sim_day_lo, spot, "C" if cross_dir == "LONG_CALL" else "P"
                )
                >= SNIPER_MIN_RANGE_EXTREME_POS
            )
        )
        wall_ok = (not req.require_wall_room) or (wall_em_now >= SNIPER_MIN_WALL_ROOM_EM)
        if (
            not sim_ks_blocked
            and active_ticket is None
            and pending_fill is None
            and not active_open_stood_down
            and not pos_gex_iv_stood_down
            and not range_ext_stood_down
            and in_window
            and fomc_ok
            and sma50_ok
            and vix_ok
            and fresh_ok
            and close_ok
            and wall_ok
            and cross_dir is not None
        ):
            em_bar_sim = max(float(b["em"]), 1.0)
            if req.require_range_extreme and not range_ext_ok:
                range_ext_stood_down = True
            elif req.require_active_open and (or_pts_now / em_bar_sim) < SNIPER_MIN_OPENING_RANGE_EM:
                active_open_stood_down = True
            else:
                f_right: Literal["C", "P"] = "C" if cross_dir == "LONG_CALL" else "P"
                target_fill_idx = raw_idx + 1 + req.fill_delay_minutes
                if target_fill_idx < n_total - 1:
                    pending_fill = (
                        target_fill_idx,
                        b["time_cst"],
                        f_right,
                        spot,
                        float(b["gf"]),
                        float(b["net_gex"]),
                        float(b["vix"]),
                    )

        # Evaluate Core Scalp exit step on bars AFTER the entry bar (exact parity with run_gamma_flip_backtest!)
        just_closed = False
        cur_bid = 0.0
        mins_held_now = 0
        if active_ticket is not None and entry_raw_idx is not None:
            if not pos_closed:
                mins_held_now = raw_idx - entry_raw_idx
                if filled_this_bar:
                    cur_bid = active_ticket.bid
                else:
                    cur_bid = _mark_option_bid(active_ticket, z_chain_bar, spot_open)
                    peak_bid, trail_armed, active_stop_px, reason_now = evaluate_scalp_exit_step(
                        entry_ask=active_ticket.ask,
                        current_bid=cur_bid,
                        prev_peak_bid=peak_bid,
                        prev_trail_armed=trail_armed,
                        minutes_held=mins_held_now,
                        cur_mins_cst=cur_mins,
                    )
                    if reason_now is None and raw_idx == n_total - 1:
                        reason_now = "EOD_FLATTEN"
                    if reason_now is not None:
                        pos_closed = True
                        just_closed = True
                        exit_reason_actual = reason_now
                        exit_time_actual = b["time_cst"]
                        exit_spot_actual = spot_open
                        exit_bid_actual = cur_bid
                        hold_mins_actual = max(1, mins_held_now)
                        final_nat_pnl = round((cur_bid - active_ticket.ask) * 100.0 - rt_fee, 2)
                        final_lim_pnl = round((cur_bid - active_ticket.limit_entry) * 100.0 - rt_fee, 2)
            else:
                mins_held_now = hold_mins_actual or 0
                cur_bid = exit_bid_actual if exit_bid_actual is not None else active_ticket.bid

        # Only emit frames from replay_start_mins onward (while warmup ran from 08:30 CST!)
        if cur_mins < replay_start_mins:
            continue

        frame_idx = len(frames)
        if just_closed and exit_frame_idx is None:
            exit_frame_idx = frame_idx

        # Position mark-to-market & locked Core Scalp state
        pos_state: Optional[GammaFlipSimPositionState] = None
        if active_ticket is not None:
            if pos_closed and final_nat_pnl is not None:
                unrl = final_nat_pnl
            else:
                unrl = round((cur_bid - active_ticket.ask) * 100.0 - rt_fee, 2)

            peak_pnl = max(peak_pnl, unrl)
            trough_pnl = min(trough_pnl, unrl)
            in_zone = (spot >= active_ticket.breakeven) if active_ticket.right == "C" else (spot <= active_ticket.breakeven)
            dist_be = round(spot - active_ticket.breakeven, 2) if active_ticket.right == "C" else round(active_ticket.breakeven - spot, 2)
            roi_now = round((unrl / max(active_ticket.ask * 100.0, 1.0)) * 100.0, 1)
            mins_rem = 0 if pos_closed else max(0, SCALP_TIME_STOP_MINUTES - mins_held_now)

            pos_state = GammaFlipSimPositionState(
                status="CLOSED" if pos_closed else "OPEN",
                trigger_time_cst=trigger_time_actual,
                entry_time_cst=entry_time_actual,
                entry_spot=round(entry_spot_actual, 2),
                ticket=active_ticket,
                current_mark_bid=round(cur_bid, 2),
                peak_bid=round(peak_bid, 2),
                trail_armed=trail_armed,
                active_stop_price=round(active_stop_px, 2),
                minutes_held=mins_held_now,
                minutes_remaining=mins_rem,
                unrealized_pnl=unrl,
                unrealized_roi_pct=roi_now,
                peak_unrealized_pnl=round(peak_pnl, 2),
                trough_unrealized_pnl=round(trough_pnl, 2),
                in_profit_zone=in_zone,
                dist_to_be_pts=dist_be,
                exit_time_cst=exit_time_actual if pos_closed else None,
                exit_spot=exit_spot_actual if pos_closed else None,
                exit_bid=exit_bid_actual if pos_closed else None,
                exit_reason=exit_reason_actual if pos_closed else None,
                exit_natural_pnl=final_nat_pnl if pos_closed else None,
                exit_limit_pnl=final_lim_pnl if pos_closed else None,
            )

        readiness: Last30mReadinessState
        if active_ticket is not None:
            side_lbl = "LONG CALL SCALP" if active_ticket.right == "C" else "LONG PUT SCALP"
            if frame_idx == entry_frame_idx:
                readiness = "ACTIONABLE"
                headline = f"ACTIONABLE — Filled {side_lbl} {_fmt_strike(active_ticket.strike)}{active_ticket.right}"
                subheadline = (
                    f"Triggered {trigger_time_actual} → Filled {entry_time_actual} @ ${active_ticket.ask:.2f} Ask • "
                    f"SL ${active_ticket.stop_loss_price:.2f} (-35%) • Trail ${active_ticket.trail_arm_price:.2f} • "
                    f"TP ${active_ticket.take_profit_price:.2f} • {SCALP_TIME_STOP_MINUTES}m."
                )
            elif pos_closed:
                readiness = "POST_WINDOW"
                r_txt = (exit_reason_actual or "CLOSED").replace("_", " ")
                pnl_s = f"{'+' if (final_nat_pnl or 0) >= 0 else '-'}${abs(final_nat_pnl or 0):,.0f}"
                headline = f"SCALP CLOSED [{r_txt}] — {pnl_s} ({hold_mins_actual}m)"
                subheadline = (
                    f"Entered {entry_time_actual} @ ${active_ticket.ask:.2f} → Exited {exit_time_actual} @ "
                    f"${exit_bid_actual or 0.0:.2f} Bid (Peak ${peak_bid:.2f}, Trail {'Armed' if trail_armed else 'Off'})."
                )
            else:
                readiness = "ACTIONABLE"
                t_state = f"TRAIL ARMED (Stop ${active_stop_px:.2f})" if trail_armed else f"SL ${active_stop_px:.2f} (-35%)"
                headline = f"SCALP OPEN — {side_lbl} {_fmt_strike(active_ticket.strike)}{active_ticket.right} • {t_state}"
                subheadline = (
                    f"Bid ${cur_bid:.2f} (Peak ${peak_bid:.2f}) • {max(0, SCALP_TIME_STOP_MINUTES - mins_held_now)}m left • "
                    f"Hard TP ${active_ticket.take_profit_price:.2f} (+150%)."
                )
        elif pending_fill is not None:
            readiness = "ACTIONABLE"
            headline = f"GAMMA-FLIP CROSS TRIGGERED — Filling Next Bar ({'CALL' if pending_fill[2] == 'C' else 'PUT'})"
            subheadline = f"Crossed GFlip {pending_fill[4]:.1f} at {pending_fill[1]}; executing zero-lookahead causal fill."
        elif cur_mins > win_end_mins:
            readiness = "POST_WINDOW"
            headline = f"POST-WINDOW — No Cross Triggered ({req.window_start_cst}–{req.window_end_cst} CST)"
            subheadline = "Window cutoff passed without all protective gates aligning."
        elif req.require_below_50dma and has_50_hist_sim and not below_50_sim:
            readiness = "STAND_DOWN"
            headline = f"STAND DOWN — Bull Uptrend (Prior Close {prev_day_c_sim:.1f} > 50-DMA {sma50_sim:.1f})"
            subheadline = "Gamma-Flip Cross requires pullback/bear regime (prior close ≤ 50-DMA); standing down."
        elif req.require_vix_gate and float(b["vix"]) < req.min_vix:
            readiness = "STAND_DOWN"
            headline = f"STAND DOWN — VIX {b['vix']:.2f} < {req.min_vix:.0f}"
            subheadline = "Volatility below active floor; standing down."
        elif not regime_ready:
            readiness = "STAND_DOWN"
            reasons = [g.label for g in gates if g.status == "FAIL"]
            headline = "STAND DOWN — Protective Gate Blocked"
            subheadline = f"Blocked by: {', '.join(reasons) if reasons else 'Warmup pending'}."
        elif cur_mins < win_start_mins:
            readiness = "READY_BEFORE_WINDOW"
            headline = f"ARMED FOR {req.window_start_cst} CST — Watching GFlip {b['gf']:.1f}"
            subheadline = f"VIX {b['vix']:.2f} active (T-{win_start_mins - cur_mins}m)."
        else:
            readiness = "READY_BEFORE_WINDOW"
            headline = f"WATCHING GAMMA FLIP {b['gf']:.1f} ({req.window_start_cst}–{req.window_end_cst} CST)"
            subheadline = f"VIX {b['vix']:.2f} PASS • SPX {spot:.2f} ({spot - b['gf']:+.1f}p vs GFlip)."

        frames.append(
            GammaFlipSimFrame(
                bar_index=frame_idx,
                time_epoch=ep,
                time_cst=b["time_cst"],
                readiness=readiness,
                headline=headline,
                subheadline=subheadline,
                minutes_to_window=win_start_mins - cur_mins,
                spot=spot,
                net_gex=round(float(b["net_gex"]), 2),
                call_wall=round(float(b["cw"]), 2),
                put_wall=round(float(b["pw"]), 2),
                gamma_flip=round(float(b["gf"]), 2),
                expected_move=round(float(b["em"]), 2),
                vix=round(float(b["vix"]), 2),
                vix1d=round(float(b["vix1d"]), 2),
                ema9=round(float(b["ema9"]), 2),
                atr14=round(float(b["atr14"]), 3),
                mom5=round(float(b["mom5"]), 3),
                bar_body=round(float(b["bar_body"]), 3),
                opening_range_pts=round(or_pts_now, 2),
                opening_range_em_ratio=or_em_now,
                atm_iv_to_vix=atm_iv_vix_now,
                is_fomc_day=is_fomc_day,
                pos_gex_iv_stood_down=pos_gex_iv_stood_down,
                cross_direction=cross_dir,
                gates=gates,
                recommendation=active_ticket if active_ticket is not None else shown_cand,
                alt_tier_recommendation=active_alt if active_ticket is not None else shown_alt,
                position=pos_state,
            )
        )

    return GammaFlipSimResponse(
        ticker=t_upper,
        date=target_date,
        source="THETADATA_CACHE",
        available_dates=available,
        window_start_cst=req.window_start_cst,
        window_end_cst=req.window_end_cst,
        start_time_cst=req.start_time_cst,
        min_vix=req.min_vix,
        delta_tier=req.delta_tier,
        max_entry_ask=req.max_entry_ask,
        side_mode=req.side_mode,
        require_vix_gate=req.require_vix_gate,
        require_liquidity_guard=req.require_liquidity_guard,
        require_fresh_flip=req.require_fresh_flip,
        require_strong_close=req.require_strong_close,
        require_wall_room=req.require_wall_room,
        skip_fomc=req.skip_fomc,
        require_active_open=req.require_active_open,
        require_pos_gex_iv_guard=req.require_pos_gex_iv_guard,
        require_range_extreme=req.require_range_extreme,
        require_below_50dma=req.require_below_50dma,
        fill_delay_minutes=req.fill_delay_minutes,
        total_frames=len(frames),
        entry_frame_index=entry_frame_idx,
        exit_frame_index=exit_frame_idx,
        triggered=active_ticket is not None,
        exit_reason=exit_reason_actual,
        exit_time_cst=exit_time_actual,
        exit_spot=exit_spot_actual,
        hold_minutes=hold_mins_actual,
        final_natural_pnl=final_nat_pnl,
        final_limit_pnl=final_lim_pnl,
        enforce_kill_switch=req.enforce_kill_switch,
        kill_switch=sim_ks,
        frames=frames,
    )
