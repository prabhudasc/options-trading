from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import threading
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Literal, Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.bs_math import bs_theta_per_min, time_to_expiry_years
from app.market_calendar import (
    FOMC_DECISION_DATES as _CALENDAR_FOMC_DATES,
    get_macro_blackout_reason,
    is_fomc_date,
    is_month_end_trading_day,
    is_nfp_date,
)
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
CLOSING_LOCKOUT_START_ET = time(15, 15, 0)
CLOSING_LOCKOUT_END_ET = time(16, 0, 0)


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

    # 1b. Closing MOC/gamma lockout: 15:15 - 16:00 ET (14:15 - 15:00 CST)
    if CLOSING_LOCKOUT_START_ET <= et_now.time() <= CLOSING_LOCKOUT_END_ET:
        return CircuitBreakerState(
            active=True,
            reason="Closing MOC/gamma lockout (14:15–15:00 CST / 15:15–16:00 ET)",
        )

    # 2. Configurable custom/ad-hoc macro event blackout windows (config/blackouts.json)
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

    # 3. Unified 2022–2027+ deterministic macro calendar (FOMC 13:30-16:00 ET, CPI/NFP morning, 10Y/30Y auctions, half-days)
    et_mins = et_now.hour * 60 + et_now.minute
    cal_reason = get_macro_blackout_reason(
        et_now.date(),
        et_mins=et_mins,
        block_fomc_full_day=False,
        block_cpi_nfp_morning=True,
        block_auction_midday=True,
        block_half_day_afternoon=True,
    )
    if cal_reason is not None:
        return CircuitBreakerState(active=True, reason=f"Macro blackout: {cal_reason}")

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


_PRIOR_DAY_HL_CACHE: dict[tuple[str, str, str], tuple[Optional[float], Optional[float]]] = {}


_PRIOR_DAY_HL_LOCK = threading.Lock()


def load_prior_day_high_low(
    cache_dir: Optional[Path],
    ticker: str,
    session_date: str,
) -> tuple[Optional[float], Optional[float]]:
    """Return strictly causal (prev_day_high, prev_day_low) from the latest cached 1m bars strictly < session_date."""
    if cache_dir is None or not session_date:
        return None, None
    t_upper = ticker.strip().upper() or "SPX"
    cache_key = (str(cache_dir), t_upper, session_date)
    with _PRIOR_DAY_HL_LOCK:
        hit = _PRIOR_DAY_HL_CACHE.get(cache_key)
    if hit is not None:
        return hit

    if not cache_dir.exists():
        with _PRIOR_DAY_HL_LOCK:
            if len(_PRIOR_DAY_HL_CACHE) > 256:
                _PRIOR_DAY_HL_CACHE.clear()
            _PRIOR_DAY_HL_CACHE[cache_key] = (None, None)
        return None, None

    prefix = f"{t_upper}_"
    suffix = "_1m"
    prev_date: Optional[str] = None
    for entry in cache_dir.iterdir():
        name = entry.name
        if not (name.startswith(prefix) and name.endswith(suffix)):
            continue
        ds = name[len(prefix) : -len(suffix)]
        if len(ds) != 10 or ds >= session_date:
            continue
        if prev_date is None or ds > prev_date:
            if (entry / "bars.parquet").exists():
                prev_date = ds

    if prev_date is None:
        with _PRIOR_DAY_HL_LOCK:
            if len(_PRIOR_DAY_HL_CACHE) > 256:
                _PRIOR_DAY_HL_CACHE.clear()
            _PRIOR_DAY_HL_CACHE[cache_key] = (None, None)
        return None, None

    try:
        bdf = pl.read_parquet(cache_dir / f"{t_upper}_{prev_date}_1m" / "bars.parquet", columns=["high", "low"])
        if bdf.is_empty():
            res: tuple[Optional[float], Optional[float]] = (None, None)
        else:
            res = (
                round(float(bdf["high"].max()), 2),
                round(float(bdf["low"].min()), 2),
            )
    except Exception:
        res = (None, None)

    with _PRIOR_DAY_HL_LOCK:
        if len(_PRIOR_DAY_HL_CACHE) > 256:
            _PRIOR_DAY_HL_CACHE.clear()
        _PRIOR_DAY_HL_CACHE[cache_key] = res
    return res


@dataclass(frozen=True, slots=True)
class IntradaySignalSnapshot:
    """Rolling intraday microstructure, multi-EMA trend, TWAP, ATR, IV, 25Δ skew, and structural levels."""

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
    bar_high: Optional[float] = None
    bar_low: Optional[float] = None
    prev_session_high: Optional[float] = None
    prev_session_low: Optional[float] = None
    or15_high: Optional[float] = None
    or15_low: Optional[float] = None
    or30_high: Optional[float] = None
    or30_low: Optional[float] = None
    ker15: Optional[float] = None
    first_or15_up_ext: bool = False
    first_or15_dn_ext: bool = False
    first_or30_up_ext: bool = False
    first_or30_dn_ext: bool = False
    first_pdh_ext: bool = False
    first_pdl_ext: bool = False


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
        self._session_high: Optional[float] = None
        self._session_low: Optional[float] = None
        self._or15_high: Optional[float] = None
        self._or15_low: Optional[float] = None
        self._or30_high: Optional[float] = None
        self._or30_low: Optional[float] = None
        self._or15_up_ext_seen: bool = False
        self._or15_dn_ext_seen: bool = False
        self._or30_up_ext_seen: bool = False
        self._or30_dn_ext_seen: bool = False
        self._pdh_ext_seen: bool = False
        self._pdl_ext_seen: bool = False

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
        self._session_high = None
        self._session_low = None
        self._or15_high = None
        self._or15_low = None
        self._or30_high = None
        self._or30_low = None
        self._or15_up_ext_seen = False
        self._or15_dn_ext_seen = False
        self._or30_up_ext_seen = False
        self._or30_dn_ext_seen = False
        self._pdh_ext_seen = False
        self._pdl_ext_seen = False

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
        *,
        prev_day_high: Optional[float] = None,
        prev_day_low: Optional[float] = None,
    ) -> IntradaySignalSnapshot:
        ts_aware = (
            timestamp_utc.replace(tzinfo=timezone.utc)
            if timestamp_utc.tzinfo is None
            else timestamp_utc
        )
        et_dt = ts_aware.astimezone(EASTERN_TZ)
        et_date = et_dt.date()
        if self._session_date is not None and et_date != self._session_date:
            self.reset()
        self._session_date = et_date

        # Capture strictly causal pre-bar session extremes BEFORE updating with current bar
        prev_session_high = self._session_high
        prev_session_low = self._session_low

        self._bar_count += 1
        prev_close = self._closes[-1] if self._closes else open_px
        tr = max(high_px - low_px, abs(high_px - prev_close), abs(low_px - prev_close))
        if tr > 0.0 or not self._trs:
            self._trs.append(max(0.01, tr))

        self._closes.append(close_px)
        self._highs.append(high_px)
        self._lows.append(low_px)
        self._vix1ds.append(vix1d)

        self._session_high = high_px if self._session_high is None else max(self._session_high, high_px)
        self._session_low = low_px if self._session_low is None else min(self._session_low, low_px)

        # Accumulate ORB15 (09:30-09:44 ET) and ORB30 (09:30-09:59 ET) strictly from close timestamps
        if et_dt.time() <= time(9, 45, 0):
            self._or15_high = high_px if self._or15_high is None else max(self._or15_high, high_px)
            self._or15_low = low_px if self._or15_low is None else min(self._or15_low, low_px)
        if et_dt.time() <= OPENING_END_ET:
            self._or30_high = high_px if self._or30_high is None else max(self._or30_high, high_px)
            self._or30_low = low_px if self._or30_low is None else min(self._or30_low, low_px)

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

        # 15-bar Kaufman Efficiency Ratio (net directional move / total bar-to-bar path)
        closes_list = list(self._closes)
        if len(closes_list) >= 2:
            win = closes_list[-16:]
            path15 = sum(abs(win[k] - win[k - 1]) for k in range(1, len(win)))
            ker15 = abs(win[-1] - win[0]) / path15 if path15 > 0.0 else 0.0
        else:
            ker15 = 0.0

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

        or15_ready = et_dt.time() > time(9, 45, 0)
        or30_ready = et_dt.time() > OPENING_END_ET

        # Track first EMA/TWAP-aligned session-extreme conquest per boundary (prevents late 4th-push chasing)
        up_aligned = (
            self._ema9 > self._ema21
            and close_px > self._ema9
            and close_px > twap
            and (close_px - open_px) > 0.0
            and prev_session_high is not None
            and close_px > prev_session_high
        )
        dn_aligned = (
            self._ema9 < self._ema21
            and close_px < self._ema9
            and close_px < twap
            and (close_px - open_px) < 0.0
            and prev_session_low is not None
            and close_px < prev_session_low
        )

        first_or15_up = False
        first_or15_dn = False
        first_or30_up = False
        first_or30_dn = False
        first_pdh = False
        first_pdl = False

        if or15_ready and self._or15_high is not None and up_aligned and close_px > self._or15_high:
            if not self._or15_up_ext_seen:
                first_or15_up = True
                self._or15_up_ext_seen = True
        if or15_ready and self._or15_low is not None and dn_aligned and close_px < self._or15_low:
            if not self._or15_dn_ext_seen:
                first_or15_dn = True
                self._or15_dn_ext_seen = True
        if or30_ready and self._or30_high is not None and up_aligned and close_px > self._or30_high:
            if not self._or30_up_ext_seen:
                first_or30_up = True
                self._or30_up_ext_seen = True
        if or30_ready and self._or30_low is not None and dn_aligned and close_px < self._or30_low:
            if not self._or30_dn_ext_seen:
                first_or30_dn = True
                self._or30_dn_ext_seen = True
        if or15_ready and prev_day_high is not None and up_aligned and close_px > prev_day_high:
            if not self._pdh_ext_seen:
                first_pdh = True
                self._pdh_ext_seen = True
        if or15_ready and prev_day_low is not None and dn_aligned and close_px < prev_day_low:
            if not self._pdl_ext_seen:
                first_pdl = True
                self._pdl_ext_seen = True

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
            bar_high=high_px,
            bar_low=low_px,
            prev_session_high=prev_session_high,
            prev_session_low=prev_session_low,
            or15_high=self._or15_high if or15_ready else None,
            or15_low=self._or15_low if or15_ready else None,
            or30_high=self._or30_high if or30_ready else None,
            or30_low=self._or30_low if or30_ready else None,
            ker15=ker15,
            first_or15_up_ext=first_or15_up,
            first_or15_dn_ext=first_or15_dn,
            first_or30_up_ext=first_or30_up,
            first_or30_dn_ext=first_or30_dn,
            first_pdh_ext=first_pdh,
            first_pdl_ext=first_pdl,
        )


def is_panic_volatility(
    vix: float,
    vix1d: float,
    panic_vix1d_threshold: float = 30.0,
) -> bool:
    """Return True during crisis-level 0DTE vol (VIX1D >= 30), VIX backwardation, or missing/zero VIX/VIX1D (fail-closed)."""
    if vix <= 0.0 or vix1d <= 0.0:
        return True
    return vix1d >= vix or vix1d >= panic_vix1d_threshold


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
    max_theta_15m_pct: float = 0.18,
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
    require_level_conquest: bool = False,
    prev_day_high: Optional[float] = None,
    prev_day_low: Optional[float] = None,
    min_close_strength: float = 0.70,
    min_ker15: float = 0.35,
    max_vix1d: float = 28.0,
    min_norm_gamma_per_dollar: float = 45000.0,
) -> Optional[TradeTicket]:
    """Select high-conviction OTM Long Call / Long Put alerts using Greeks & structure.

    When ``require_level_conquest=True`` (Pack L-Balanced — production default):
    - Enforces Completed 1m Candle-Close Level Conquest inside [10:00 ET, 12:00 ET) (09:00–11:00 CST):
      * Calm Contango vol gate (VIX1D < VIX and VIX1D < 28)
      * EMA-9/21 + TWAP + directional body + Pre-Bar Session Extreme (HOD/LOD) conquered
      * Institutional boundary conquered on close: PDH/PDL, Dealer Call/Put Wall, or Coiled ORB30 (|spot-TWAP| <= 0.35 EM)
      * Anti-fakeout microstructure: Close Strength >= 0.70, KER15 >= 0.35, Wall Runway >= 0.20 EM (or Wall Conquered)
      * Scale-invariant SPX convexity: Gamma * Spot^2 / Mid >= 45,000 on liquid 25–35Δ strictly-OTM contracts
      * 2-Stage Wide Profit-Lock (-48% SL, Stage-1 +30% -> +10% floor / 24% pullback, Stage-2 +75% -> 20% pullback)

    When ``require_level_conquest=False`` (legacy C6-SL30 mode): evaluates original 5-pillar momentum & GEX gates.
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
    conquest_tag: Optional[str] = None
    close_str_val: float = 1.0

    if context is not None and require_level_conquest:
        if context.bar_count < min_warmup_bars or context.atr14 <= 0.0:
            return None
        if vix is not None and vix1d is not None:
            if vix <= 0.0 or vix1d <= 0.0 or vix1d >= vix or vix1d >= max_vix1d:
                return None

        if (
            context.ema9 > context.ema21
            and spot > context.ema9
            and spot > context.twap
            and context.bar_body > 0.0
        ):
            direction = "LONG_CALL"
        elif (
            context.ema9 < context.ema21
            and spot < context.ema9
            and spot < context.twap
            and context.bar_body < 0.0
        ):
            direction = "LONG_PUT"
        else:
            return None

        # Pre-bar session extreme must be conquered on completed 1m close (defeats prior wick fakeouts)
        if direction == "LONG_CALL":
            if context.prev_session_high is None or spot <= context.prev_session_high:
                return None
        else:
            if context.prev_session_low is None or spot >= context.prev_session_low:
                return None

        # Candle close strength (no rejection wick)
        if context.bar_high is not None and context.bar_low is not None:
            bar_rng = max(0.01, context.bar_high - context.bar_low)
            close_str_val = (
                (spot - context.bar_low) / bar_rng
                if direction == "LONG_CALL"
                else (context.bar_high - spot) / bar_rng
            )
            if close_str_val < min_close_strength:
                return None

        # 15-bar Kaufman Efficiency Ratio (clean directional thrust)
        if context.ker15 is not None and context.ker15 < min_ker15:
            return None

        # Wall runway check: either Wall is ALREADY conquered (<= 0) OR at least 0.20 EM runway ahead
        em_val = max(0.0, gex.expected_move)
        wall_room = (gex.call_wall - spot) if direction == "LONG_CALL" else (spot - gex.put_wall)
        if em_val > 0.0 and 0.0 < wall_room < 0.20 * em_val:
            return None

        # Institutional Boundary Conquest (STRICTLY on first aligned session-extreme break per boundary):
        # 1) PDH/PDL first break, 2) Dealer Wall conquered on first ORB15/ORB30 break, 3) Coiled ORB30 first break
        if direction == "LONG_CALL":
            pd_conq = bool(
                prev_day_high is not None
                and spot > prev_day_high
                and (context.first_pdh_ext or context.or15_high is None)
            )
            orb_fresh = context.first_or30_up_ext or context.first_or15_up_ext or context.or15_high is None
            wall_conq = wall_room <= 0.0 and orb_fresh and (
                (context.or30_high is not None and spot > context.or30_high)
                or (context.or15_high is not None and spot > context.or15_high)
                or context.or15_high is None
            )
            twap_coiled = em_val <= 0.0 or abs(spot - context.twap) <= max_twap_em_ratio * em_val
            orb30_conq = bool(
                context.or30_high is not None
                and spot > context.or30_high
                and twap_coiled
                and (context.first_or30_up_ext or context.or15_high is None)
            )
        else:
            pd_conq = bool(
                prev_day_low is not None
                and spot < prev_day_low
                and (context.first_pdl_ext or context.or15_low is None)
            )
            orb_fresh = context.first_or30_dn_ext or context.first_or15_dn_ext or context.or15_low is None
            wall_conq = wall_room <= 0.0 and orb_fresh and (
                (context.or30_low is not None and spot < context.or30_low)
                or (context.or15_low is not None and spot < context.or15_low)
                or context.or15_low is None
            )
            twap_coiled = em_val <= 0.0 or abs(spot - context.twap) <= max_twap_em_ratio * em_val
            orb30_conq = bool(
                context.or30_low is not None
                and spot < context.or30_low
                and twap_coiled
                and (context.first_or30_dn_ext or context.or15_low is None)
            )
        if wall_conq:
            conquest_tag = "Pack L · Wall-Break"
        elif pd_conq:
            conquest_tag = "Pack L · PDH" if direction == "LONG_CALL" else "Pack L · PDL"
        elif orb30_conq:
            conquest_tag = "Pack L · Coiled-ORB30"
        else:
            return None

        mom_atr = context.momentum / context.atr14
    elif context is not None:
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
        gamma_val = abs(float(row.get("gamma") or 0.0))
        iv_val = float(row.get("iv") or 0.15)
        spread_ratio = (float(row["ask"]) - float(row["bid"])) / float(row["calc_mid"])

        if context is not None and require_level_conquest:
            if ticker.upper() == "SPX" and min_norm_gamma_per_dollar > 0.0:
                norm_gpd = (gamma_val * (spot * spot)) / debit if debit > 0.0 else 0.0
                if norm_gpd < min_norm_gamma_per_dollar:
                    continue

            ker_val = float(context.ker15 or 0.0)
            score = 80
            if conquest_tag == "Pack L · Wall-Break":
                score += 6
            if ker_val >= 0.50:
                score += 5
            if close_str_val >= 0.85:
                score += 4
            if spread_ratio <= 0.05:
                score += 5
            final_score = min(100, score)
            reasons = [
                conquest_tag or "Pack L · Level-Conquest",
                f"KER15 {ker_val:.2f}",
                f"Close {round(close_str_val * 100)}%",
            ]
            rank_score = (0, abs(abs(delta_val) - target_delta), spread_ratio)
        elif context is not None:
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

            # Pillar 4: Options Greeks efficiency (calibrated for RTH trading-minute theta)
            score += 8 if theta_15m_pct <= 0.09 else (5 if theta_15m_pct <= 0.14 else 2)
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
    trailing_stage2_arm_multiplier: float = 0.0,
    trailing_stage2_pullback_pct: float = 0.20,
    time_stop_minutes: int = 30,
) -> tuple[
    float,
    Optional[Literal["EXIT_TAKE_PROFIT", "EXIT_STOP_LOSS", "EXIT_TRAILING_STOP", "EXIT_TIME_STOP"]],
]:
    """Reprice an open position and detect mechanical exits.

    - Credit Spreads (BULL_PUT_SPREAD / BEAR_CALL_SPREAD):
        TP when debit-to-close <= take_profit (50% max profit)
        SL when debit-to-close >= stop_loss (2x credit)
    - Long OTM Options (LONG_CALL / LONG_PUT — Pack L-Balanced):
        TP when take_profit > 0 and option mid >= take_profit (0.0 = Uncapped runner)
        SL when option mid <= stop_loss (-48% / 0.52x entry debit in Pack L-Balanced)
        Stage-1 Trailing Lock when peak >= 1.30x entry -> max(1.10x entry, (1 - 0.24) * peak)
        Stage-2 Runner Trail when peak >= 1.75x entry -> tightens pullback to 20%
        Time Stop when time_stop_minutes > 0, held >= time_stop_minutes, and mid < entry debit
    """
    if chain.is_empty():
        return position.current_mark, None

    if is_long_option_strategy(position.strategy):
        target_right = "C" if position.strategy == "LONG_CALL" else "P"
        leg = (
            chain.with_columns(
                pl.col("right").str.to_uppercase().str.slice(0, 1).alias("norm_right"),
                pl.col("bid").cast(pl.Float64).alias("_bid"),
                pl.col("ask").cast(pl.Float64).alias("_ask"),
                pl.col("mid").cast(pl.Float64).alias("_mid"),
            )
            .filter(
                (pl.col("expiration") == position.expiration)
                & (pl.col("norm_right") == target_right)
                & (pl.col("strike") == position.long_strike)
                & pl.col("_bid").is_finite()
                & pl.col("_ask").is_finite()
                & (pl.col("_bid") >= 0.0)
                & (pl.col("_ask") > 0.0)
                & (pl.col("_ask") >= pl.col("_bid"))
            )
        )
        if leg.is_empty():
            return position.current_mark, None

        row = leg.tail(1).row(0, named=True)
        b_v = float(row["_bid"])
        a_v = float(row["_ask"])
        m_v = float(row["_mid"]) if (row["_mid"] is not None and math.isfinite(float(row["_mid"])) and float(row["_mid"]) > 0.0) else (0.5 * (b_v + a_v))
        # Zero-bid glitch immunity: ignore transient $0.00 bid when ask > $0.15
        if b_v <= 0.0 and a_v > 0.15:
            return position.current_mark, None

        current_mark = max(0.0, round(m_v, 2))
        if position.take_profit > 0.0 and current_mark >= position.take_profit:
            return current_mark, "EXIT_TAKE_PROFIT"
        if current_mark <= position.stop_loss:
            return current_mark, "EXIT_STOP_LOSS"

        if peak_mark is not None and position.entry_credit > 0.0:
            effective_peak = max(peak_mark, current_mark)
            if effective_peak >= position.entry_credit * trailing_arm_multiplier:
                eff_pullback = (
                    trailing_stage2_pullback_pct
                    if (
                        trailing_stage2_arm_multiplier > 1.0
                        and effective_peak >= position.entry_credit * trailing_stage2_arm_multiplier
                    )
                    else trailing_pullback_pct
                )
                trail_stop = round(
                    max(
                        position.entry_credit * trailing_floor_multiplier,
                        effective_peak * (1.0 - eff_pullback),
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
            pl.col("bid").cast(pl.Float64).alias("_bid"),
            pl.col("ask").cast(pl.Float64).alias("_ask"),
            pl.col("mid").cast(pl.Float64).alias("_mid"),
        )
        .filter(
            (pl.col("expiration") == position.expiration)
            & (pl.col("norm_right") == target_right)
            & (pl.col("strike").is_in([position.short_strike, position.long_strike]))
            & pl.col("_bid").is_finite()
            & pl.col("_ask").is_finite()
            & (pl.col("_bid") >= 0.0)
            & (pl.col("_ask") > 0.0)
            & (pl.col("_ask") >= pl.col("_bid"))
        )
        .with_columns(
            pl.when(pl.col("_mid").is_finite() & (pl.col("_mid") > 0.0))
            .then(pl.col("_mid"))
            .otherwise((pl.col("_bid") + pl.col("_ask")) / 2.0)
            .alias("calc_mid"),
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
        if is_long and pos.entry_credit > 0.0:
            sl_drop_pct = round((1.0 - (pos.stop_loss / pos.entry_credit)) * 100.0)
            title = f"-{sl_drop_pct}% Stop-Loss Triggered"
        else:
            title = "2x Credit Stop-Loss Triggered"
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

FOMC_DECISION_DATES: frozenset[str] = _CALENDAR_FOMC_DATES

_IC_CONTRACT_RE = re.compile(
    r"([0-9]+(?:\.[0-9]+)?)/([0-9]+(?:\.[0-9]+)?)P\s*[·|]\s*([0-9]+(?:\.[0-9]+)?)/([0-9]+(?:\.[0-9]+)?)C",
    re.IGNORECASE,
)


def is_fomc_decision_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso (YYYY-MM-DD) is a scheduled FOMC announcement date (2022–2027+)."""
    return is_fomc_date(trade_date_iso)


def is_thursday_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso (YYYY-MM-DD) falls on a Thursday."""
    try:
        return datetime.strptime(trade_date_iso.strip()[:10], "%Y-%m-%d").weekday() == 3
    except ValueError:
        return False


def is_month_end_trading_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso is the last official NYSE trading day of its calendar month (holiday-aware)."""
    return is_month_end_trading_day(trade_date_iso)


def is_nfp_friday_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso (YYYY-MM-DD) is the US NFP release day (1st Friday, holiday-adjusted)."""
    return is_nfp_date(trade_date_iso)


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
            if la <= 0.0 or la < lb or lm < 0.0:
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
