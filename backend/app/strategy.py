from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Literal, Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.bs_math import bs_theta_per_min, time_to_expiry_years
from app.models import (
    BlackoutWindow,
    CircuitBreakerState,
    GexMetrics,
    RegimeType,
    TrackedPosition,
    TradeTicket,
)

logger = logging.getLogger(__name__)

EASTERN_TZ = ZoneInfo("America/New_York")
OPENING_START_ET = time(9, 30, 0)
OPENING_END_ET = time(10, 0, 0)


class BlackoutConfigLoader:
    """Non-blocking, mtime-cached loader for config/blackouts.json."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._mtime: float = -1.0
        self._windows: list[BlackoutWindow] = []

    def _load_sync(self) -> list[BlackoutWindow]:
        if not self._path.exists():
            return []
        stat = self._path.stat()
        if stat.st_mtime == self._mtime:
            return self._windows
        raw = json.loads(self._path.read_text(encoding="utf-8"))
        windows = [BlackoutWindow(**item) for item in raw.get("windows", [])]
        self._mtime = stat.st_mtime
        self._windows = windows
        return windows

    async def get_windows(self) -> list[BlackoutWindow]:
        try:
            return await asyncio.to_thread(self._load_sync)
        except Exception as exc:  # pragma: no cover - defensive file I/O guard
            logger.warning("Failed to load blackouts config %s: %s", self._path, exc)
            return self._windows


def check_time_blackout_breakers(
    timestamp_utc: datetime,
    blackout_windows: list[BlackoutWindow],
    simulated_et_override: Optional[datetime] = None,
    force_blackout_reason: Optional[str] = None,
) -> CircuitBreakerState:
    """Evaluate hard time & macro blackout locks (blocks ALL strategies, credit & debit)."""
    if force_blackout_reason:
        return CircuitBreakerState(active=True, reason=force_blackout_reason)

    if timestamp_utc.tzinfo is None:
        timestamp_utc = timestamp_utc.replace(tzinfo=timezone.utc)

    et_now = (
        simulated_et_override.astimezone(EASTERN_TZ)
        if simulated_et_override is not None
        else timestamp_utc.astimezone(EASTERN_TZ)
    )

    # 1. Opening volatility lockout: 09:30 - 10:00 AM ET (08:30 - 09:00 AM CST)
    if OPENING_START_ET <= et_now.time() < OPENING_END_ET:
        return CircuitBreakerState(
            active=True,
            reason="Opening volatility lockout (08:30–09:00 AM CST)",
        )

    # 2. Configurable macro event blackout windows
    for window in blackout_windows:
        if not window.enabled:
            continue
        try:
            start_dt = datetime.fromisoformat(window.start)
            end_dt = datetime.fromisoformat(window.end)
            if start_dt.tzinfo is None:
                start_dt = start_dt.replace(tzinfo=EASTERN_TZ)
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=EASTERN_TZ)
            if start_dt <= et_now <= end_dt:
                return CircuitBreakerState(
                    active=True,
                    reason=f"Macro blackout window: {window.name}",
                )
        except ValueError:
            logger.warning("Invalid blackout timestamp in window: %s", window.name)

    return CircuitBreakerState(active=False, reason=None)


def check_circuit_breakers(
    timestamp_utc: datetime,
    regime: RegimeType,
    vix: float,
    vix1d: float,
    net_gex: float,
    blackout_windows: list[BlackoutWindow],
    simulated_et_override: Optional[datetime] = None,
    force_blackout_reason: Optional[str] = None,
) -> CircuitBreakerState:
    """Evaluate all hard no-trade circuit breakers deterministically.

    - Time & macro blackouts block ALL strategies.
    - TREND_VOLATILE blocks Credit Spreads while permitting OTM Long Call/Put convexity plays.
    """
    time_cb = check_time_blackout_breakers(
        timestamp_utc=timestamp_utc,
        blackout_windows=blackout_windows,
        simulated_et_override=simulated_et_override,
        force_blackout_reason=force_blackout_reason,
    )
    if time_cb.active:
        return time_cb

    # 3. Volatility Regime Filter: block all credit spreads when TREND_VOLATILE
    if regime == "TREND_VOLATILE":
        reasons: list[str] = []
        if vix1d >= vix:
            reasons.append(f"VIX1D ({vix1d:.2f}) >= VIX ({vix:.2f}) backwardation")
        if net_gex <= 0.0:
            reasons.append(f"Net GEX <= 0 ({net_gex:,.0f})")
        detail = " & ".join(reasons) if reasons else "TREND_VOLATILE regime"
        return CircuitBreakerState(
            active=True,
            reason=f"TREND_VOLATILE regime: {detail} — Credit spreads blocked (OTM Long Call/Put active)",
        )

    return CircuitBreakerState(active=False, reason=None)


def filter_liquid_options(
    chain: pl.DataFrame,
    max_spread_ratio: float = 0.15,
) -> pl.DataFrame:
    """Reject any option leg where bid <= 0 or (ask - bid) / mid > max_spread_ratio."""
    if chain.is_empty():
        return chain

    return (
        chain.with_columns(
            pl.col("right").str.to_uppercase().str.slice(0, 1).alias("norm_right"),
            pl.when(pl.col("mid") > 0.0)
            .then(pl.col("mid"))
            .otherwise((pl.col("bid") + pl.col("ask")) / 2.0)
            .alias("calc_mid"),
        )
        .filter(
            (pl.col("bid") > 0.0)
            & (pl.col("ask") >= pl.col("bid"))
            & (pl.col("calc_mid") > 0.0)
            & (((pl.col("ask") - pl.col("bid")) / pl.col("calc_mid")) <= max_spread_ratio)
        )
    )


def select_credit_spread(
    chain: pl.DataFrame,
    spot: float,
    gex: GexMetrics,
    spread_width: float,
    delta_min: float = 0.10,
    delta_max: float = 0.15,
    max_spread_ratio: float = 0.15,
    take_profit_pct: float = 0.50,
    stop_loss_multiplier: float = 2.0,
) -> Optional[TradeTicket]:
    """Scan 0DTE/1DTE chains for the highest-quality 10-15 delta credit spread.

    Rules:
    - Liquidity Filter applied to BOTH short and long legs: bid > 0 and (ask - bid)/mid <= 0.15.
    - Bull Put Spread: short put delta in [-0.15, -0.10], strike strictly below
      min(put_wall, spot - expected_move), long leg at short_strike - spread_width.
    - Bear Call Spread: short call delta in [0.10, 0.15], strike strictly above
      max(call_wall, spot + expected_move), long leg at short_strike + spread_width.
    """
    liquid = filter_liquid_options(chain, max_spread_ratio=max_spread_ratio)
    if liquid.is_empty():
        return None

    expirations = sorted(liquid.get_column("expiration").unique().to_list())
    put_ceiling = min(gex.put_wall, spot - gex.expected_move)
    call_floor = max(gex.call_wall, spot + gex.expected_move)
    target_delta = (delta_min + delta_max) / 2.0

    best_candidate: Optional[tuple[tuple[int, float, float], TradeTicket]] = None

    for exp_rank, expiration in enumerate(expirations):
        exp_df = liquid.filter(pl.col("expiration") == expiration)

        # --- Bull Put Spreads ---
        puts = exp_df.filter(pl.col("norm_right") == "P")
        if not puts.is_empty():
            short_puts = puts.filter(
                (pl.col("delta") <= -delta_min)
                & (pl.col("delta") >= -delta_max)
                & (pl.col("strike") < put_ceiling)
            ).with_columns((pl.col("strike") - spread_width).round(4).alias("expected_long_strike"))

            long_puts = puts.select(
                pl.col("strike").round(4).alias("expected_long_strike"),
                pl.col("strike").alias("long_strike"),
                pl.col("calc_mid").alias("long_mid"),
            )

            put_spreads = short_puts.join(long_puts, on="expected_long_strike", how="inner")
            for row in put_spreads.iter_rows(named=True):
                credit = round(float(row["calc_mid"]) - float(row["long_mid"]), 2)
                max_risk = round(spread_width - credit, 2)
                if credit <= 0.05 or max_risk <= 0.0:
                    continue
                ticket = TradeTicket(
                    strategy="BULL_PUT_SPREAD",
                    expiration=str(expiration),
                    short_strike=round(float(row["strike"]), 2),
                    long_strike=round(float(row["long_strike"]), 2),
                    short_delta=round(float(row["delta"]), 3),
                    credit=credit,
                    max_risk=max_risk,
                    take_profit=round(credit * take_profit_pct, 2),
                    stop_loss=round(credit * stop_loss_multiplier, 2),
                    status="ACTIONABLE",
                )
                # Prefer nearest expiration (0DTE), highest credit/risk, closest to 12.5 delta
                score = (
                    exp_rank,
                    abs(abs(ticket.short_delta) - target_delta),
                    -(credit / max_risk),
                )
                if best_candidate is None or score < best_candidate[0]:
                    best_candidate = (score, ticket)

        # --- Bear Call Spreads ---
        calls = exp_df.filter(pl.col("norm_right") == "C")
        if not calls.is_empty():
            short_calls = calls.filter(
                (pl.col("delta") >= delta_min)
                & (pl.col("delta") <= delta_max)
                & (pl.col("strike") > call_floor)
            ).with_columns((pl.col("strike") + spread_width).round(4).alias("expected_long_strike"))

            long_calls = calls.select(
                pl.col("strike").round(4).alias("expected_long_strike"),
                pl.col("strike").alias("long_strike"),
                pl.col("calc_mid").alias("long_mid"),
            )

            call_spreads = short_calls.join(long_calls, on="expected_long_strike", how="inner")
            for row in call_spreads.iter_rows(named=True):
                credit = round(float(row["calc_mid"]) - float(row["long_mid"]), 2)
                max_risk = round(spread_width - credit, 2)
                if credit <= 0.05 or max_risk <= 0.0:
                    continue
                ticket = TradeTicket(
                    strategy="BEAR_CALL_SPREAD",
                    expiration=str(expiration),
                    short_strike=round(float(row["strike"]), 2),
                    long_strike=round(float(row["long_strike"]), 2),
                    short_delta=round(float(row["delta"]), 3),
                    credit=credit,
                    max_risk=max_risk,
                    take_profit=round(credit * take_profit_pct, 2),
                    stop_loss=round(credit * stop_loss_multiplier, 2),
                    status="ACTIONABLE",
                )
                score = (
                    exp_rank,
                    abs(abs(ticket.short_delta) - target_delta),
                    -(credit / max_risk),
                )
                if best_candidate is None or score < best_candidate[0]:
                    best_candidate = (score, ticket)

    return best_candidate[1] if best_candidate is not None else None


def is_long_option_strategy(strategy: str) -> bool:
    return strategy in ("LONG_CALL", "LONG_PUT")


@dataclass(frozen=True, slots=True)
class IntradaySignalSnapshot:
    """Rolling intraday microstructure, multi-EMA trend, TWAP, ATR, IV, and 25Δ skew."""

    ema9: float
    ema21: float
    ema50: float
    twap: float
    atr14: float
    momentum: float
    bar_body: float
    atm_iv: float
    atm_iv_avg: float
    skew_25d: float
    skew_change: float
    vix1d_change: float
    bar_count: int
    skew_avg: Optional[float] = None


def _parse_cutoff_time(cutoff_str: str) -> time:
    try:
        parts = cutoff_str.strip().split(":")
        return time(int(parts[0]), int(parts[1]), 0)
    except (ValueError, IndexError):
        return time(15, 15, 0)


class IntradayContextTracker:
    """Maintains per-ticker intraday trend, volatility, ATR, and 25Δ option skew state."""

    def __init__(self, momentum_lookback: int = 5, atr_period: int = 14) -> None:
        self._momentum_lookback = max(1, momentum_lookback)
        self._atr_period = max(2, atr_period)
        self._session_date: Optional[date] = None
        self._closes: deque[float] = deque(maxlen=max(60, momentum_lookback + 2))
        self._highs: deque[float] = deque(maxlen=atr_period + 2)
        self._lows: deque[float] = deque(maxlen=atr_period + 2)
        self._trs: deque[float] = deque(maxlen=atr_period)
        self._vix1ds: deque[float] = deque(maxlen=momentum_lookback + 1)
        self._atm_ivs: deque[float] = deque(maxlen=15)
        self._skews: deque[float] = deque(maxlen=momentum_lookback + 1)
        self._skew_hist: deque[float] = deque(maxlen=15)
        self._ema9: Optional[float] = None
        self._ema21: Optional[float] = None
        self._ema50: Optional[float] = None
        self._twap_sum: float = 0.0
        self._bar_count: int = 0

    def reset(self) -> None:
        self._session_date = None
        self._closes.clear()
        self._highs.clear()
        self._lows.clear()
        self._trs.clear()
        self._vix1ds.clear()
        self._atm_ivs.clear()
        self._skews.clear()
        self._skew_hist.clear()
        self._ema9 = None
        self._ema21 = None
        self._ema50 = None
        self._twap_sum = 0.0
        self._bar_count = 0

    @staticmethod
    def _extract_chain_vol_metrics(chain: pl.DataFrame, spot: float) -> tuple[float, float]:
        """Compute nearest-expiration ATM IV and 25-delta Put-Call IV skew via Polars."""
        if chain.is_empty() or spot <= 0.0:
            return 0.0, 0.0

        nearest_exp = chain.select(pl.col("expiration").min()).item()
        exp_df = chain.filter(pl.col("expiration") == nearest_exp).with_columns(
            pl.col("right").str.to_uppercase().str.slice(0, 1).alias("norm_right"),
            pl.col("iv").cast(pl.Float64).fill_nan(0.0).fill_null(0.0).alias("clean_iv"),
            pl.col("delta").cast(pl.Float64).fill_nan(0.0).fill_null(0.0).alias("clean_delta"),
        )
        valid_iv = exp_df.filter(pl.col("clean_iv") > 0.0)
        if valid_iv.is_empty():
            return 0.0, 0.0

        atm_rows = (
            valid_iv.with_columns((pl.col("strike") - spot).abs().alias("_dist"))
            .sort("_dist")
            .head(2)
        )
        atm_iv = float(atm_rows.select(pl.col("clean_iv").mean()).item() or 0.0)

        puts_25 = valid_iv.filter(
            (pl.col("norm_right") == "P")
            & (pl.col("clean_delta") >= -0.35)
            & (pl.col("clean_delta") <= -0.20)
        )
        calls_25 = valid_iv.filter(
            (pl.col("norm_right") == "C")
            & (pl.col("clean_delta") >= 0.20)
            & (pl.col("clean_delta") <= 0.35)
        )
        if not puts_25.is_empty() and not calls_25.is_empty():
            put_iv = float(puts_25.select(pl.col("clean_iv").mean()).item() or 0.0)
            call_iv = float(calls_25.select(pl.col("clean_iv").mean()).item() or 0.0)
            skew_25d = put_iv - call_iv
        else:
            skew_25d = 0.0
        return atm_iv, skew_25d

    def update(
        self,
        timestamp_utc: datetime,
        open_px: float,
        high_px: float,
        low_px: float,
        close_px: float,
        vix1d: float,
        chain: pl.DataFrame,
    ) -> IntradaySignalSnapshot:
        ts_aware = (
            timestamp_utc.replace(tzinfo=timezone.utc)
            if timestamp_utc.tzinfo is None
            else timestamp_utc
        )
        et_date = ts_aware.astimezone(EASTERN_TZ).date()
        if self._session_date is not None and et_date != self._session_date:
            self.reset()
        self._session_date = et_date

        self._bar_count += 1
        prev_close = self._closes[-1] if self._closes else open_px
        tr = max(high_px - low_px, abs(high_px - prev_close), abs(low_px - prev_close))
        if tr > 0.0 or not self._trs:
            self._trs.append(max(0.01, tr))

        self._closes.append(close_px)
        self._highs.append(high_px)
        self._lows.append(low_px)
        self._vix1ds.append(vix1d)

        self._ema9 = close_px if self._ema9 is None else (2.0 / 10.0) * close_px + (8.0 / 10.0) * self._ema9
        self._ema21 = close_px if self._ema21 is None else (2.0 / 22.0) * close_px + (20.0 / 22.0) * self._ema21
        self._ema50 = close_px if self._ema50 is None else (2.0 / 51.0) * close_px + (49.0 / 51.0) * self._ema50

        typical_px = (high_px + low_px + close_px) / 3.0
        self._twap_sum += typical_px
        twap = self._twap_sum / self._bar_count

        atr14 = sum(self._trs) / len(self._trs) if self._trs else max(1.0, high_px - low_px)
        if len(self._closes) > self._momentum_lookback:
            momentum = close_px - self._closes[-(self._momentum_lookback + 1)]
        elif len(self._closes) >= 2:
            momentum = close_px - self._closes[0]
        else:
            momentum = close_px - open_px

        atm_iv, skew_25d = self._extract_chain_vol_metrics(chain, close_px)
        if atm_iv > 0.0:
            self._atm_ivs.append(atm_iv)
        atm_iv_avg = (
            sum(self._atm_ivs) / len(self._atm_ivs)
            if len(self._atm_ivs) >= 10
            else 0.0
        )

        self._skews.append(skew_25d)
        if skew_25d != 0.0:
            self._skew_hist.append(skew_25d)
        skew_avg = (sum(self._skew_hist) / len(self._skew_hist)) if len(self._skew_hist) >= 10 else None
        skew_change = skew_25d - self._skews[0] if len(self._skews) >= 2 else 0.0
        vix1d_change = vix1d - self._vix1ds[0] if len(self._vix1ds) >= 2 else 0.0

        return IntradaySignalSnapshot(
            ema9=self._ema9,
            ema21=self._ema21,
            ema50=self._ema50,
            twap=twap,
            atr14=atr14,
            momentum=momentum,
            bar_body=close_px - open_px,
            atm_iv=atm_iv,
            atm_iv_avg=atm_iv_avg,
            skew_25d=skew_25d,
            skew_change=skew_change,
            vix1d_change=vix1d_change,
            bar_count=self._bar_count,
            skew_avg=skew_avg,
        )


def is_panic_volatility(
    vix: float,
    vix1d: float,
    panic_vix1d_threshold: float = 30.0,
) -> bool:
    """Return True during crisis-level 0DTE vol (VIX1D >= 30) or VIX backwardation (VIX1D >= VIX)."""
    return (vix > 0.0 and vix1d >= vix) or vix1d >= panic_vix1d_threshold


def is_calm_contango_regime(
    vix: float,
    vix1d: float,
    panic_vix1d_threshold: float = 30.0,
) -> bool:
    """Return True when volatility is in calm contango (VIX1D < VIX and VIX1D < 30), allowing both POS_GEX & NEG_GEX."""
    return not is_panic_volatility(vix, vix1d, panic_vix1d_threshold)


def is_sweet_spot_regime(
    net_gex: float,
    vix: float,
    vix1d: float,
    panic_vix1d_threshold: float = 30.0,
) -> bool:
    """Return True when dealer gamma is negative AND volatility is in calm contango."""
    return net_gex < 0.0 and not is_panic_volatility(vix, vix1d, panic_vix1d_threshold)


def is_pos_gex_regime(net_gex: float) -> bool:
    """Return True when dealer gamma is positive (smooth dealer-dampened glide regime for C6-SL30)."""
    return net_gex > 0.0


def is_long_otm_regime_allowed(
    regime_mode: str,
    regime: RegimeType,
    net_gex: float,
    vix: float,
    vix1d: float,
    panic_vix1d_threshold: float = 30.0,
) -> bool:
    """Single source of truth for Long OTM regime gating across Backtests, Simulation, and Live Alerts."""
    if regime_mode == "ALL_REGIMES":
        return True
    if regime_mode == "POS_GEX_ONLY":
        return is_pos_gex_regime(net_gex)
    if regime_mode == "CALM_CONTANGO_ONLY":
        return is_calm_contango_regime(vix, vix1d, panic_vix1d_threshold)
    if regime_mode == "SWEET_SPOT_ONLY":
        return is_sweet_spot_regime(net_gex, vix, vix1d, panic_vix1d_threshold)
    return regime == "TREND_VOLATILE"


def select_long_otm_option(
    chain: pl.DataFrame,
    spot: float,
    gex: GexMetrics,
    momentum: float,
    delta_min: float = 0.25,
    delta_max: float = 0.35,
    max_spread_ratio: float = 0.10,
    take_profit_multiplier: float = 0.0,
    stop_loss_multiplier: float = 0.70,
    *,
    context: Optional[IntradaySignalSnapshot] = None,
    timestamp_utc: Optional[datetime] = None,
    ticker: str = "SPX",
    min_conviction_score: int = 70,
    max_theta_15m_pct: float = 0.08,
    max_mom_atr: float = 2.2,
    max_twap_em_ratio: float = 0.25,
    entry_start_et: str = "10:05",
    entry_cutoff_et: str = "12:00",
    min_warmup_bars: int = 20,
    vix: Optional[float] = None,
    vix1d: Optional[float] = None,
    panic_vix1d_threshold: float = 30.0,
    panic_min_conviction_score: int = 85,
    panic_stop_loss_multiplier: float = 0.70,
) -> Optional[TradeTicket]:
    """Select only high-conviction OTM Long Call / Long Put alerts using Greeks & structure (C6-SL30).

    When ``context`` (IntradaySignalSnapshot) is provided (Live, /simulation, /backtest):
    - Enforces morning launch window [10:05 ET, 12:00 ET) (09:05–11:00 CST), session warmup,
      EMA-9/21 + TWAP + candle alignment, Negative-GEX LONG_CALL EMA21 > EMA50 guard,
      ATR-normalized impulse band (1.0–2.2 ATR, blocking climax spikes),
      TWAP launch proximity guard (<= 0.25 EM, blocking overextended chases),
      Dealer Gamma Wall clearance, ATM IV spike crush guard (<= 1.12x rolling mean),
      tight liquidity, 15m analytic Theta cap, delta-ATR leverage floor, 5-pillar Conviction Score >= 70/100,
      and Uncapped Convexity exits (take_profit=0.0 -> trail arm +45% / +20% floor / 20% pullback, -30% SL).

    When ``context`` is None (direct unit calls): evaluates Gamma Flip + Momentum + Wall clearance.
    """
    if timestamp_utc is not None:
        ts_aware = (
            timestamp_utc.replace(tzinfo=timezone.utc)
            if timestamp_utc.tzinfo is None
            else timestamp_utc
        )
        et_time = ts_aware.astimezone(EASTERN_TZ).time()
        if et_time < _parse_cutoff_time(entry_start_et) or et_time >= _parse_cutoff_time(
            entry_cutoff_et
        ):
            return None

    panic_active = (
        vix is not None
        and vix1d is not None
        and is_panic_volatility(vix, vix1d, panic_vix1d_threshold)
    )
    eff_min_score = (
        max(min_conviction_score, panic_min_conviction_score)
        if panic_active
        else min_conviction_score
    )
    eff_sl_mult = panic_stop_loss_multiplier if panic_active else stop_loss_multiplier

    direction: Optional[Literal["LONG_CALL", "LONG_PUT"]] = None
    mom_atr = 0.0

    if context is not None:
        if context.bar_count < min_warmup_bars or context.atr14 <= 0.0:
            return None

        if (
            context.ema9 > context.ema21
            and spot > context.ema9
            and spot > context.twap
            and context.momentum > 0.0
            and context.bar_body > 0.0
        ):
            direction = "LONG_CALL"
        elif (
            context.ema9 < context.ema21
            and spot < context.ema9
            and spot < context.twap
            and context.momentum < 0.0
            and context.bar_body < 0.0
        ):
            direction = "LONG_PUT"
        else:
            return None

        if direction == "LONG_CALL" and gex.net_gex < 0.0 and not (context.ema21 > context.ema50):
            return None

        mom_atr = context.momentum / context.atr14
        if not (1.0 <= abs(mom_atr) <= max_mom_atr):
            return None

        if gex.expected_move > 0.0 and abs(spot - context.twap) > max_twap_em_ratio * gex.expected_move:
            return None

        min_room = max(2.0 * context.atr14, 0.20 * gex.expected_move)
        if direction == "LONG_PUT" and 0.0 <= (spot - gex.put_wall) < min_room:
            return None
        if direction == "LONG_CALL" and 0.0 <= (gex.call_wall - spot) < min_room:
            return None

        if context.atm_iv_avg > 0.0 and context.atm_iv > context.atm_iv_avg * 1.12:
            return None
    else:
        if spot > gex.gamma_flip and momentum > 0.0:
            direction = "LONG_CALL"
        elif spot < gex.gamma_flip and momentum < 0.0:
            direction = "LONG_PUT"
        else:
            return None

        min_room = 0.20 * gex.expected_move
        if min_room > 0.0:
            if direction == "LONG_PUT" and 0.0 <= (spot - gex.put_wall) < min_room:
                return None
            if direction == "LONG_CALL" and 0.0 <= (gex.call_wall - spot) < min_room:
                return None

    target_right = "C" if direction == "LONG_CALL" else "P"
    if chain.is_empty():
        return None

    # Strictly prioritize nearest active expiration (0DTE) to avoid falling into 1DTE contracts
    nearest_exp = chain.select(pl.col("expiration").min()).item()
    exp_chain = chain.filter(pl.col("expiration") == nearest_exp)
    liquid = filter_liquid_options(exp_chain, max_spread_ratio=max_spread_ratio)
    if liquid.is_empty():
        return None

    right_df = liquid.filter(pl.col("norm_right") == target_right)
    if right_df.is_empty():
        return None

    if direction == "LONG_CALL":
        candidates = right_df.filter(
            (pl.col("strike") > spot)
            & (pl.col("delta") >= delta_min)
            & (pl.col("delta") <= delta_max)
        )
    else:
        candidates = right_df.filter(
            (pl.col("strike") < spot)
            & (pl.col("delta") <= -delta_min)
            & (pl.col("delta") >= -delta_max)
        )

    if candidates.is_empty():
        return None

    min_premium = 1.50 if ticker.upper() == "SPX" else 0.25
    target_delta = (delta_min + delta_max) / 2.0
    best_candidate: Optional[tuple[tuple[int, float, float], TradeTicket]] = None

    try:
        exp_dt = date.fromisoformat(str(nearest_exp))
    except ValueError:
        exp_dt = None

    if timestamp_utc is not None and exp_dt is not None:
        ts_epoch = int(
            (
                timestamp_utc.replace(tzinfo=timezone.utc)
                if timestamp_utc.tzinfo is None
                else timestamp_utc
            ).timestamp()
        )
        t_yr = time_to_expiry_years(ts_epoch, exp_dt)
    else:
        t_yr = 0.25 / 252.0

    for row in candidates.iter_rows(named=True):
        debit = round(float(row["calc_mid"]), 2)
        if debit < min_premium:
            continue

        strike = round(float(row["strike"]), 2)
        delta_val = round(float(row["delta"]), 3)
        iv_val = float(row.get("iv") or 0.15)
        spread_ratio = (float(row["ask"]) - float(row["bid"])) / float(row["calc_mid"])

        if context is not None:
            theta_min = bs_theta_per_min(spot, strike, t_yr, iv_val, target_right)
            theta_15m_pct = (theta_min * 15.0) / debit if debit > 0.0 else 1.0
            if theta_15m_pct > max_theta_15m_pct:
                continue
            if abs(delta_val) * context.atr14 < 0.08 * debit:
                continue

            # 5-Pillar Institutional Conviction Score (0 - 100)
            score = 15  # Pillar 1 base: EMA-9/21 + TWAP + candle aligned
            tags: list[str] = []

            if (direction == "LONG_CALL" and context.ema21 > context.ema50) or (
                direction == "LONG_PUT" and context.ema21 < context.ema50
            ):
                score += 10
                tags.append("EMA9/21/50")
            else:
                tags.append("EMA9/21+TWAP")

            # Pillar 2: Momentum quality (sweet spot 1.2 - 2.4 ATR)
            if 1.2 <= abs(mom_atr) <= 2.4:
                score += 20
                tags.append(f"Mom {mom_atr:+.1f}ATR")
            else:
                score += 12

            # Pillar 3: Macro volatility regime & Dealer GEX wall microstructure
            if not panic_active:
                score += 10
            wall_broken = (direction == "LONG_PUT" and spot < gex.put_wall) or (
                direction == "LONG_CALL" and spot > gex.call_wall
            )
            gex_aligned = (direction == "LONG_PUT" and spot < gex.gamma_flip) or (
                direction == "LONG_CALL" and spot > gex.gamma_flip
            )
            if wall_broken:
                score += 10
                tags.append("Wall-Break")
            elif gex_aligned:
                score += 10
                tags.append("GEX-Aligned")

            # Pillar 4: Options Greeks efficiency
            score += 8 if theta_15m_pct <= 0.04 else (5 if theta_15m_pct <= 0.06 else 2)
            score += 6 if spread_ratio <= 0.05 else (4 if spread_ratio <= 0.08 else 2)
            score += 6 if (abs(delta_val) * context.atr14 >= 0.12 * debit) else 3

            # Pillar 5: Volatility & 25Δ Skew confirmation
            if direction == "LONG_PUT":
                if context.skew_25d >= 0.015:
                    score += 8
                    tags.append(f"Skew +{context.skew_25d * 100:.1f}%")
                if context.vix1d_change > 0.0 or context.skew_change > 0.0:
                    score += 7
            else:
                skew_flattening = context.skew_change < 0.0 or (
                    context.skew_avg is not None and context.skew_25d <= context.skew_avg
                )
                if skew_flattening:
                    score += 8
                    tags.append(f"Skew {context.skew_25d * 100:+.1f}%")
                if context.vix1d_change < 0.0 or context.skew_change < 0.0:
                    score += 7

            if score < eff_min_score:
                continue

            rank_score = (-score, abs(abs(delta_val) - target_delta), spread_ratio)
            reasons = (["PANIC-VOL", *tags])[:3] if panic_active else tags[:3]
            final_score = score
        else:
            final_score = 75
            reasons = ["PANIC-VOL", "Gamma-Flip"] if panic_active else ["Gamma-Flip", f"Delta {delta_val:+.2f}"]
            rank_score = (0, abs(abs(delta_val) - target_delta), spread_ratio)

        ticket = TradeTicket(
            strategy=direction,
            expiration=str(nearest_exp),
            short_strike=strike,
            long_strike=strike,
            short_delta=delta_val,
            credit=0.0,
            max_risk=debit,
            take_profit=(
                round(debit * take_profit_multiplier, 2)
                if take_profit_multiplier > 1.0
                else 0.0
            ),
            stop_loss=round(debit * eff_sl_mult, 2),
            status="ACTIONABLE",
            conviction_score=final_score,
            signal_reasons=reasons,
            panic_mode=panic_active,
        )
        if best_candidate is None or rank_score < best_candidate[0]:
            best_candidate = (rank_score, ticket)

    return best_candidate[1] if best_candidate is not None else None


def evaluate_mechanical_exit(
    position: TrackedPosition,
    chain: pl.DataFrame,
    *,
    peak_mark: Optional[float] = None,
    held_minutes: Optional[float] = None,
    trailing_arm_multiplier: float = 1.45,
    trailing_pullback_pct: float = 0.20,
    trailing_floor_multiplier: float = 1.20,
    time_stop_minutes: int = 30,
) -> tuple[
    float,
    Optional[Literal["EXIT_TAKE_PROFIT", "EXIT_STOP_LOSS", "EXIT_TRAILING_STOP", "EXIT_TIME_STOP"]],
]:
    """Reprice an open position and detect mechanical exits.

    - Credit Spreads (BULL_PUT_SPREAD / BEAR_CALL_SPREAD):
        TP when debit-to-close <= take_profit (50% max profit)
        SL when debit-to-close >= stop_loss (2x credit)
    - Long OTM Options (LONG_CALL / LONG_PUT — C6-SL30):
        TP when take_profit > 0 and option mid >= take_profit (0.0 = Uncapped runner)
        SL when option mid <= stop_loss (-30% / 0.70x entry debit)
        Trailing Lock when peak >= 1.45x entry and mid drops to <= max(1.20x entry, 0.80x peak)
        Time Stop when held >= 30m and still underwater (< entry debit)
    """
    if chain.is_empty():
        return position.current_mark, None

    if is_long_option_strategy(position.strategy):
        target_right = "C" if position.strategy == "LONG_CALL" else "P"
        leg = (
            chain.with_columns(
                pl.col("right").str.to_uppercase().str.slice(0, 1).alias("norm_right"),
                pl.when(pl.col("mid") > 0.0)
                .then(pl.col("mid"))
                .otherwise((pl.col("bid") + pl.col("ask")) / 2.0)
                .alias("calc_mid"),
            )
            .filter(
                (pl.col("expiration") == position.expiration)
                & (pl.col("norm_right") == target_right)
                & (pl.col("strike") == position.long_strike)
            )
        )
        if leg.is_empty():
            return position.current_mark, None

        current_mark = max(0.0, round(float(leg.select(pl.col("calc_mid").last()).item()), 2))
        if position.take_profit > 0.0 and current_mark >= position.take_profit:
            return current_mark, "EXIT_TAKE_PROFIT"
        if current_mark <= position.stop_loss:
            return current_mark, "EXIT_STOP_LOSS"

        if peak_mark is not None and position.entry_credit > 0.0:
            effective_peak = max(peak_mark, current_mark)
            if effective_peak >= position.entry_credit * trailing_arm_multiplier:
                trail_stop = round(
                    max(
                        position.entry_credit * trailing_floor_multiplier,
                        effective_peak * (1.0 - trailing_pullback_pct),
                    ),
                    2,
                )
                if current_mark <= trail_stop:
                    return current_mark, "EXIT_TRAILING_STOP"

        if (
            time_stop_minutes > 0
            and held_minutes is not None
            and held_minutes >= float(time_stop_minutes)
            and current_mark < position.entry_credit
        ):
            return current_mark, "EXIT_TIME_STOP"

        return current_mark, None

    target_right = "P" if position.strategy == "BULL_PUT_SPREAD" else "C"
    legs = (
        chain.with_columns(
            pl.col("right").str.to_uppercase().str.slice(0, 1).alias("norm_right"),
            pl.when(pl.col("mid") > 0.0)
            .then(pl.col("mid"))
            .otherwise((pl.col("bid") + pl.col("ask")) / 2.0)
            .alias("calc_mid"),
        )
        .filter(
            (pl.col("expiration") == position.expiration)
            & (pl.col("norm_right") == target_right)
            & (pl.col("strike").is_in([position.short_strike, position.long_strike]))
        )
    )

    if legs.height < 2:
        return position.current_mark, None

    mid_by_strike = {
        round(float(row["strike"]), 2): float(row["calc_mid"])
        for row in legs.iter_rows(named=True)
    }
    short_mid = mid_by_strike.get(round(position.short_strike, 2))
    long_mid = mid_by_strike.get(round(position.long_strike, 2))
    if short_mid is None or long_mid is None:
        return position.current_mark, None

    current_mark = max(0.0, round(short_mid - long_mid, 2))

    # 50% max profit reached: cost to buy back <= take_profit (0.50 * entry_credit)
    if current_mark <= position.take_profit:
        return current_mark, "EXIT_TAKE_PROFIT"

    # 2x credit stop-loss hit: cost to buy back >= stop_loss (2.0 * entry_credit)
    if current_mark >= position.stop_loss:
        return current_mark, "EXIT_STOP_LOSS"

    return current_mark, None


def compute_position_pnl(position: TrackedPosition, current_mark: float) -> tuple[float, float]:
    """Compute mark-to-market unrealized P&L and % of entry cost/credit."""
    if is_long_option_strategy(position.strategy):
        pnl = round(current_mark - position.entry_credit, 2)
    else:
        pnl = round(position.entry_credit - current_mark, 2)
    pct = round((pnl / position.entry_credit) * 100.0, 1) if position.entry_credit > 0 else 0.0
    return pnl, pct


def format_ticket_alert_copy(
    ticket: TradeTicket,
    *,
    trailing_arm_multiplier: float = 1.45,
) -> tuple[str, str, dict]:
    """Build uniform title, message, and details dict for credit spreads and long OTM options."""
    if is_long_option_strategy(ticket.strategy):
        opt_type = "Call" if ticket.strategy == "LONG_CALL" else "Put"
        title = f"Actionable Buy OTM {opt_type}"
        message = (
            f"Buy {ticket.long_strike} {opt_type} "
            f"({ticket.expiration}) for ${ticket.max_risk:.2f} debit"
        )
        tp_display = (
            f"${ticket.take_profit:.2f}"
            if ticket.take_profit > 0.0
            else f"Uncapped (Trail @ ${ticket.max_risk * trailing_arm_multiplier:.2f})"
        )
        details = {
            "expiration": ticket.expiration,
            "strike": ticket.long_strike,
            "delta": ticket.short_delta,
            "debit": f"${ticket.max_risk:.2f}",
            "max_risk": f"${ticket.max_risk:.2f}",
            "take_profit": tp_display,
            "stop_loss": f"${ticket.stop_loss:.2f}",
        }
        if ticket.conviction_score is not None:
            details["conviction_score"] = ticket.conviction_score
        if ticket.signal_reasons:
            details["signal_reasons"] = ", ".join(ticket.signal_reasons)
        if ticket.panic_mode:
            details["panic_mode"] = True
        return title, message, details

    title = f"Actionable {ticket.strategy.replace('_', ' ')}"
    message = (
        f"Sell {ticket.short_strike}/{ticket.long_strike} "
        f"({ticket.expiration}) for ${ticket.credit:.2f} credit"
    )
    details = {
        "expiration": ticket.expiration,
        "short_strike": ticket.short_strike,
        "long_strike": ticket.long_strike,
        "short_delta": ticket.short_delta,
        "credit": f"${ticket.credit:.2f}",
        "max_risk": f"${ticket.max_risk:.2f}",
        "take_profit": f"${ticket.take_profit:.2f}",
        "stop_loss": f"${ticket.stop_loss:.2f}",
    }
    return title, message, details


def format_exit_alert_copy(
    pos: TrackedPosition,
    trigger: Literal["EXIT_TAKE_PROFIT", "EXIT_STOP_LOSS", "EXIT_TRAILING_STOP", "EXIT_TIME_STOP"],
    current_mark: float,
    pnl: float,
    pnl_pct: float,
) -> tuple[str, str, dict]:
    """Build uniform exit alert title, message, and details for credit spreads and long OTM options."""
    is_long = is_long_option_strategy(pos.strategy)
    leg_desc = (
        f"{pos.long_strike} {'C' if pos.strategy == 'LONG_CALL' else 'P'}"
        if is_long
        else f"{pos.short_strike}/{pos.long_strike} {pos.strategy}"
    )
    entry_label = "entry_debit" if is_long else "entry_credit"

    if trigger == "EXIT_TAKE_PROFIT":
        title = "Profit Target Reached" if is_long else "50% Max Profit Target Reached"
        verb = "Sell to Close" if is_long else "Close"
        message = (
            f"{verb} {leg_desc} @ ${current_mark:.2f} "
            f"(Entry ${pos.entry_credit:.2f}, P&L +${pnl:.2f})"
        )
        pnl_str = f"+${pnl:.2f} ({pnl_pct:.1f}%)"
    elif trigger == "EXIT_TRAILING_STOP":
        title = "Trailing Profit Lock Triggered"
        message = (
            f"TRAIL EXIT {leg_desc} @ ${current_mark:.2f} "
            f"(Entry ${pos.entry_credit:.2f}, P&L {pnl:+.2f})"
        )
        pnl_str = f"${pnl:+.2f} ({pnl_pct:.1f}%)"
    elif trigger == "EXIT_TIME_STOP":
        title = "30-Min Time-Decay Stop Triggered"
        message = (
            f"TIME EXIT {leg_desc} @ ${current_mark:.2f} "
            f"(Entry ${pos.entry_credit:.2f}, P&L ${pnl:.2f})"
        )
        pnl_str = f"${pnl:.2f} ({pnl_pct:.1f}%)"
    else:
        title = "-30% Stop-Loss Triggered" if is_long else "2x Credit Stop-Loss Triggered"
        message = (
            f"STOP OUT {leg_desc} @ ${current_mark:.2f} "
            f"(Entry ${pos.entry_credit:.2f}, P&L ${pnl:.2f})"
        )
        pnl_str = f"${pnl:.2f} ({pnl_pct:.1f}%)"

    details = {
        entry_label: f"${pos.entry_credit:.2f}",
        "exit_mark": f"${current_mark:.2f}",
        "pnl": pnl_str,
    }
    return title, message, details


# ==============================================================================
# 2-Tranche Cash-Settled 0DTE Iron Condor Strategy (10-Wide SPX Wings)
# ==============================================================================

FOMC_DECISION_DATES: frozenset[str] = frozenset(
    {
        # 2025 scheduled FOMC rate decision days (13:00 CST / 14:00 ET announcements)
        "2025-01-29",
        "2025-03-19",
        "2025-05-07",
        "2025-06-18",
        "2025-07-30",
        "2025-09-17",
        "2025-10-29",
        "2025-12-10",
        # 2026 scheduled FOMC rate decision days
        "2026-01-28",
        "2026-03-18",
        "2026-04-29",
        "2026-06-17",
        "2026-07-29",
        "2026-09-16",
        "2026-10-28",
        "2026-12-09",
    }
)

_IC_CONTRACT_RE = re.compile(
    r"([0-9]+(?:\.[0-9]+)?)/([0-9]+(?:\.[0-9]+)?)P\s*[·|]\s*([0-9]+(?:\.[0-9]+)?)/([0-9]+(?:\.[0-9]+)?)C",
    re.IGNORECASE,
)


def is_fomc_decision_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso (YYYY-MM-DD) is a scheduled FOMC announcement date."""
    return trade_date_iso.strip() in FOMC_DECISION_DATES


def is_thursday_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso (YYYY-MM-DD) falls on a Thursday."""
    try:
        return datetime.strptime(trade_date_iso.strip()[:10], "%Y-%m-%d").weekday() == 3
    except ValueError:
        return False


def is_month_end_trading_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso is the last weekday (Mon-Fri) of its calendar month."""
    try:
        dt = datetime.strptime(trade_date_iso.strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return False
    nxt = dt + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt.month != dt.month


def is_nfp_friday_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso (YYYY-MM-DD) is the 1st Friday of the month (US NFP)."""
    try:
        dt = datetime.strptime(trade_date_iso.strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return False
    return dt.weekday() == 4 and 1 <= dt.day <= 7


def compute_kaufman_efficiency_ratio(
    closes: list[float],
    open_px: Optional[float] = None,
) -> float:
    """Compute Kaufman Efficiency Ratio |close[-1]-start| / sum(|diff(close)|) in [0, 1]."""
    if len(closes) < 2:
        return 0.0
    start_px = float(open_px) if open_px is not None else float(closes[0])
    net_move = abs(float(closes[-1]) - start_px)
    path_len = sum(abs(float(closes[i]) - float(closes[i - 1])) for i in range(1, len(closes)))
    if path_len <= 1e-9:
        return 0.0
    return round(min(1.0, net_move / path_len), 4)


def compute_ic_min_short_dist_pct(spot: float, put_short: float, call_short: float) -> float:
    """Return distance to nearest IC short strike as % of spot."""
    if spot <= 0.0:
        return 0.0
    min_pts = min(spot - put_short, call_short - spot)
    return round((min_pts / spot) * 100.0, 4)


def parse_hhmm_minutes(hhmm: str, fallback: int) -> int:
    """Parse 'HH:MM' into minutes since midnight."""
    try:
        parts = hhmm.strip().split(":")
        return int(parts[0]) * 60 + int(parts[1])
    except (ValueError, IndexError):
        return fallback


@dataclass(frozen=True, slots=True)
class IronCondorSetup:
    """Validated 4-leg 0DTE Cash-Settled Iron Condor structure."""

    tranche: Literal["MORNING", "AFTERNOON"]
    expiration: str
    put_short_strike: float
    put_long_strike: float
    put_short_delta: float
    put_credit_mid: float
    put_spread_cost: float
    call_short_strike: float
    call_long_strike: float
    call_short_delta: float
    call_credit_mid: float
    call_spread_cost: float
    wing_width: float
    total_credit_mid: float
    total_credit_limit: float
    max_risk: float
    contract: str
    signal_reasons: list[str]


def select_iron_condor(
    chain: pl.DataFrame,
    spot: float,
    *,
    ticker: str = "SPX",
    tranche: Literal["MORNING", "AFTERNOON"] = "MORNING",
    wing_width: float = 10.0,
    delta_min: float = 0.10,
    delta_max: float = 0.15,
    min_side_credit: float = 0.25,
    max_credit_ratio: float = 0.75,
    min_short_dist_pct: float = 0.0,
    entry_label: str = "",
) -> Optional[IronCondorSetup]:
    """Select the highest-quality nearest-0DTE Iron Condor with fixed defined-risk wings.

    Picks one OTM Put Credit Spread (short_put < spot, long_put = short_put - wing_width)
    and one OTM Call Credit Spread (short_call > spot, long_call = short_call + wing_width)
    closest to the midpoint of [delta_min, delta_max].
    """
    if chain.is_empty() or spot <= 0.0 or wing_width <= 0.0:
        return None

    nearest_exp = chain.select(pl.col("expiration").min()).item()
    exp_df = (
        chain.filter(pl.col("expiration") == nearest_exp)
        .with_columns(
            pl.col("right").str.to_uppercase().str.slice(0, 1).alias("norm_right"),
            pl.col("strike").cast(pl.Float64),
            pl.col("bid").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
            pl.col("ask").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
            pl.col("delta").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
            pl.when(pl.col("mid").cast(pl.Float64).fill_nan(0.0).fill_null(0.0) > 0.0)
            .then(pl.col("mid").cast(pl.Float64))
            .otherwise(
                0.5
                * (
                    pl.col("bid").cast(pl.Float64).fill_nan(0.0).fill_null(0.0)
                    + pl.col("ask").cast(pl.Float64).fill_nan(0.0).fill_null(0.0)
                )
            )
            .alias("calc_mid"),
        )
    )
    if exp_df.is_empty():
        return None

    target_delta = 0.5 * (delta_min + delta_max)

    def _pick_side(right: Literal["P", "C"]) -> Optional[tuple[float, float, float, float, float]]:
        sub = exp_df.filter(pl.col("norm_right") == right)
        if sub.is_empty():
            return None
        by_k: dict[float, tuple[float, float, float, float]] = {}
        for row in sub.select(["strike", "bid", "ask", "calc_mid", "delta"]).iter_rows(named=True):
            k = round(float(row["strike"]), 2)
            by_k[k] = (
                float(row["bid"]),
                float(row["ask"]),
                float(row["calc_mid"]),
                float(row["delta"]),
            )
        best: Optional[tuple[float, float, float, float, float, float]] = None
        for sk, (sb, sa, sm, sd) in by_k.items():
            if sb <= 0.05 or sa < sb or sm <= 0.0:
                continue
            ad = abs(sd)
            if not (delta_min <= ad <= delta_max):
                continue
            if (right == "P" and sk >= spot) or (right == "C" and sk <= spot):
                continue
            lk = round(sk - wing_width, 2) if right == "P" else round(sk + wing_width, 2)
            long_leg = by_k.get(lk)
            if long_leg is None:
                continue
            lb, la, lm, _ = long_leg
            if la < lb or lm < 0.0:
                continue
            credit_mid = round(sm - lm, 2)
            if credit_mid < min_side_credit or credit_mid >= wing_width * max_credit_ratio:
                continue
            spread_cost = max(0.05, sa - sb) + max(0.05, la - lb)
            dist = abs(ad - target_delta)
            if best is None or dist < best[0]:
                best = (dist, sk, lk, round(sd, 3), credit_mid, round(spread_cost, 3))
        return best[1:] if best is not None else None

    put_side = _pick_side("P")
    call_side = _pick_side("C")
    if put_side is None or call_side is None:
        return None

    psk, plk, psd, pcr, psp = put_side
    csk, clk, csd, ccr, csp = call_side
    if min_short_dist_pct > 0.0:
        if compute_ic_min_short_dist_pct(spot, psk, csk) < min_short_dist_pct:
            return None
    total_credit_mid = round(pcr + ccr, 2)
    if total_credit_mid >= wing_width * max_credit_ratio:
        return None
    total_credit_limit = round(max(0.05, total_credit_mid - 0.25 * (psp + csp)), 2)
    max_risk = round(max(0.01, wing_width - total_credit_mid), 2)
    contract = f"{ticker.upper()} {psk:g}/{plk:g}P · {csk:g}/{clk:g}C"
    tranche_lbl = (
        f"IC Morning {entry_label}".strip()
        if tranche == "MORNING"
        else f"IC Afternoon {entry_label}".strip()
    )
    reasons = [
        tranche_lbl,
        f"{wing_width:g}w · MaxRisk ${max_risk * 100:.0f}",
        f"Put {abs(psd) * 100:.0f}Δ / Call {abs(csd) * 100:.0f}Δ",
    ]
    return IronCondorSetup(
        tranche=tranche,
        expiration=str(nearest_exp),
        put_short_strike=psk,
        put_long_strike=plk,
        put_short_delta=psd,
        put_credit_mid=pcr,
        put_spread_cost=psp,
        call_short_strike=csk,
        call_long_strike=clk,
        call_short_delta=csd,
        call_credit_mid=ccr,
        call_spread_cost=csp,
        wing_width=wing_width,
        total_credit_mid=total_credit_mid,
        total_credit_limit=total_credit_limit,
        max_risk=max_risk,
        contract=contract,
        signal_reasons=reasons,
    )


def compute_iron_condor_settlement(
    put_short_strike: float,
    put_long_strike: float,
    call_short_strike: float,
    call_long_strike: float,
    settlement_spot: float,
) -> float:
    """Compute exact European 0DTE cash-settlement debit value at 15:00 CST expiration."""
    put_intrinsic = max(0.0, put_short_strike - settlement_spot) - max(
        0.0, put_long_strike - settlement_spot
    )
    call_intrinsic = max(0.0, settlement_spot - call_short_strike) - max(
        0.0, settlement_spot - call_long_strike
    )
    return round(max(0.0, put_intrinsic + call_intrinsic), 2)


def parse_iron_condor_strikes(contract: str) -> Optional[tuple[float, float, float, float]]:
    """Parse (put_short, put_long, call_short, call_long) from 'SPX 7360/7350P · 7450/7460C'."""
    match = _IC_CONTRACT_RE.search(contract or "")
    if match is None:
        return None
    return (
        float(match.group(1)),
        float(match.group(2)),
        float(match.group(3)),
        float(match.group(4)),
    )


def format_iron_condor_alert_copy(setup: IronCondorSetup) -> tuple[str, str, dict]:
    """Build uniform webhook/alert copy for a newly opened 0DTE Iron Condor tranche."""
    label = "Morning" if setup.tranche == "MORNING" else "Afternoon"
    title = f"0DTE Iron Condor ({label} Tranche)"
    message = (
        f"Sell {setup.contract} ({setup.expiration}) "
        f"for ${setup.total_credit_mid:.2f} credit (Max Risk ${setup.max_risk * 100:.0f})"
    )
    details = {
        "tranche": setup.tranche,
        "expiration": setup.expiration,
        "contract": setup.contract,
        "credit_mid": f"${setup.total_credit_mid:.2f}",
        "credit_limit_est": f"${setup.total_credit_limit:.2f}",
        "max_risk": f"${setup.max_risk * 100:.0f}",
        "hold_rule": "Hold to 15:00 CST Cash Settlement",
        "signal_reasons": ", ".join(setup.signal_reasons),
    }
    return title, message, details
