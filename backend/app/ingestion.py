from __future__ import annotations

import asyncio
import logging
import math
import random
import re
import threading
from datetime import date, datetime, time, timedelta, timezone
from statistics import median
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.bs_math import bs_gamma_from_iv, bs_implied_vol_and_greeks, time_to_expiry_years
from app.config import Settings
from app.models import CandleBar, MockScenario, RawMarketSnapshot

logger = logging.getLogger(__name__)

EASTERN_TZ = ZoneInfo("America/New_York")
CENTRAL_TZ = ZoneInfo("America/Chicago")
MARKET_POLL_START_CST = time(8, 25, 0)
MARKET_POLL_END_CST = time(15, 5, 0)

_THETA_CLIENT_LOCK = threading.Lock()
_SHARED_THETA_CLIENT: Optional[Any] = None
_SHARED_THETA_API_KEY: Optional[str] = None


def is_live_market_hours(now_utc: Optional[datetime] = None) -> bool:
    """Return True during official US trading days' live ThetaData polling window (08:25-15:05 CST, or 12:05 CST half-days)."""
    from app.market_calendar import is_us_half_day, is_us_trading_day

    ref = now_utc or datetime.now(timezone.utc)
    aware = ref.replace(tzinfo=timezone.utc) if ref.tzinfo is None else ref.astimezone(timezone.utc)
    local = aware.astimezone(CENTRAL_TZ)
    if not is_us_trading_day(local.date()):
        return False
    end_t = time(12, 5, 0) if is_us_half_day(local.date()) else MARKET_POLL_END_CST
    return MARKET_POLL_START_CST <= local.time() <= end_t


def is_thetadata_session_error(exc: Exception) -> bool:
    """Return True when ThetaData reports an expired or superseded session ID."""
    msg = str(exc).upper()
    return "UNAUTHENTICATED" in msg or "INVALID SESSION ID" in msg


def get_shared_theta_client(api_key: str) -> Any:
    """Return a single process-wide ThetaClient instance to avoid kicking active sessions."""
    global _SHARED_THETA_CLIENT, _SHARED_THETA_API_KEY
    key = api_key.strip()
    with _THETA_CLIENT_LOCK:
        if _SHARED_THETA_CLIENT is None or _SHARED_THETA_API_KEY != key:
            from thetadata import ThetaClient  # imported lazily to avoid startup overhead in mock mode

            kwargs: dict[str, object] = {"dataframe_type": "polars"}
            if key:
                kwargs["api_key"] = key
            _SHARED_THETA_CLIENT = ThetaClient(**kwargs)
            _SHARED_THETA_API_KEY = key
        return _SHARED_THETA_CLIENT


def reset_shared_theta_client(expected_client: Optional[Any] = None) -> None:
    """Clear the cached shared ThetaClient and close the detached instance outside the lock."""
    global _SHARED_THETA_CLIENT, _SHARED_THETA_API_KEY
    old_client: Optional[Any] = None
    with _THETA_CLIENT_LOCK:
        if _SHARED_THETA_CLIENT is not None and (
            expected_client is None or _SHARED_THETA_CLIENT is expected_client
        ):
            old_client = _SHARED_THETA_CLIENT
            _SHARED_THETA_CLIENT = None
            _SHARED_THETA_API_KEY = None
    if old_client is not None:
        close_fn = getattr(old_client, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass
        else:
            stub = getattr(old_client, "stub", None)
            chan = getattr(stub, "_channel", None) if stub is not None else getattr(old_client, "_channel", None)
            chan_close = getattr(chan, "close", None) if chan is not None else None
            if callable(chan_close):
                try:
                    chan_close()
                except Exception:
                    pass

CHAIN_SCHEMA = {
    "expiration": pl.Utf8,
    "strike": pl.Float64,
    "right": pl.Utf8,
    "bid": pl.Float64,
    "ask": pl.Float64,
    "mid": pl.Float64,
    "delta": pl.Float64,
    "gamma": pl.Float64,
    "iv": pl.Float64,
    "open_interest": pl.Float64,
}

LIVE_CHAIN_SCHEMA = {
    **CHAIN_SCHEMA,
    "quote_epoch": pl.Float64,
}


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _bs_option_metrics(
    spot: float,
    strike: float,
    t_years: float,
    sigma: float,
    right: str,
    r: float = 0.045,
) -> tuple[float, float, float]:
    """Deterministic analytic Black-Scholes price, delta, and gamma."""
    t_eff = max(t_years, 1e-5)
    vol = max(sigma, 0.04)
    sqrt_t = math.sqrt(t_eff)
    d1 = (math.log(spot / strike) + (r + 0.5 * vol * vol) * t_eff) / (vol * sqrt_t)
    d2 = d1 - vol * sqrt_t
    disc = math.exp(-r * t_eff)

    if right == "C":
        price = max(0.01, spot * _norm_cdf(d1) - strike * disc * _norm_cdf(d2))
        delta = _norm_cdf(d1)
    else:
        price = max(0.01, strike * disc * _norm_cdf(-d2) - spot * _norm_cdf(-d1))
        delta = _norm_cdf(d1) - 1.0

    gamma = _norm_pdf(d1) / (spot * vol * sqrt_t)
    return price, delta, gamma


def get_zero_and_one_dte_expirations(ref_date: Optional[date] = None) -> tuple[date, date]:
    """Return the nearest trading 0DTE and next trading 1DTE expiration dates."""
    d0 = ref_date or datetime.now(EASTERN_TZ).date()
    while d0.weekday() >= 5:
        d0 += timedelta(days=1)
    d1 = d0 + timedelta(days=1)
    while d1.weekday() >= 5:
        d1 += timedelta(days=1)
    return d0, d1


def is_thetadata_no_data_error(exc: Exception) -> bool:
    """Return True when ThetaData reports that no contracts/bars exist (e.g. market holiday)."""
    msg = str(exc).upper()
    return (
        "NO DATA FOUND" in msg
        or "NO_DATA" in msg
        or "NOT_FOUND" in msg
        or "STATUS 472" in msg
        or "HTTP 472" in msg
    )


def parse_expiration_date(val: Any) -> Optional[date]:
    """Parse an expiration value (date, datetime, YYYY-MM-DD, or YYYYMMDD) into a date."""
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    if not text:
        return None
    if len(text) == 8 and text.isdigit():
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        try:
            return datetime.fromisoformat(text.replace("Z", "")).date()
        except ValueError:
            return None


def resolve_candidate_expirations(
    client: Any,
    option_roots: tuple[str, ...],
    base_date: date,
    next_weekday_fn: Callable[[date], date],
    *,
    fallback_count: int = 4,
) -> list[date]:
    """Resolve real >= base_date expirations via ThetaData (skipping holidays) or weekday fallback."""
    if hasattr(client, "option_list_expirations"):
        for root in option_roots:
            try:
                exp_df = client.option_list_expirations(symbol=root)
                if exp_df is not None and not exp_df.is_empty():
                    col = (
                        "expiration"
                        if "expiration" in exp_df.columns
                        else ("date" if "date" in exp_df.columns else None)
                    )
                    if col is not None:
                        parsed: set[date] = set()
                        for raw_val in exp_df.get_column(col).drop_nulls().to_list():
                            dt_val = parse_expiration_date(raw_val)
                            if dt_val is not None and dt_val >= base_date:
                                parsed.add(dt_val)
                        if parsed:
                            return sorted(parsed)[:2]
            except Exception as exc:
                if is_thetadata_session_error(exc):
                    raise
                logger.debug("option_list_expirations(%s) unavailable: %s", root, exc)

    # Fallback: base_date + next N weekdays (handles multi-day holiday gaps cleanly)
    candidates: list[date] = [base_date]
    cur = base_date
    for _ in range(max(1, fallback_count - 1)):
        cur = next_weekday_fn(cur)
        candidates.append(cur)
    return candidates


class CandleStore:
    """Maintains rolling 1-minute OHLC bars per ticker and resamples with Polars (thread-safe)."""

    def __init__(self, max_bars: int = 390) -> None:
        self._max_bars = max_bars
        self._bars: dict[str, list[dict[str, float | int]]] = {}
        self._lock = threading.Lock()

    def seed_synthetic_history(
        self,
        ticker: str,
        end_spot: float,
        minutes: int = 90,
        seed: int = 42,
    ) -> None:
        rng = random.Random(seed + (101 if ticker == "SPY" else 0))
        step_scale = 0.00055 * end_spot
        now_sec = int(datetime.now(timezone.utc).timestamp())
        current_min = (now_sec // 60) * 60

        # Generate backward random walk that lands cleanly near end_spot
        closes: list[float] = [end_spot]
        for _ in range(minutes - 1):
            drift = rng.gauss(0.0, step_scale)
            closes.append(max(1.0, closes[-1] - drift))
        closes.reverse()

        bars: list[dict[str, float | int]] = []
        for idx, close_px in enumerate(closes):
            bar_time = current_min - (minutes - 1 - idx) * 60
            open_px = closes[idx - 1] if idx > 0 else close_px + rng.gauss(0.0, step_scale * 0.4)
            wick_up = abs(rng.gauss(0.0, step_scale * 0.65))
            wick_dn = abs(rng.gauss(0.0, step_scale * 0.65))
            high_px = max(open_px, close_px) + wick_up
            low_px = min(open_px, close_px) - wick_dn
            bars.append(
                {
                    "time": int(bar_time),
                    "open": round(open_px, 2),
                    "high": round(high_px, 2),
                    "low": round(low_px, 2),
                    "close": round(close_px, 2),
                }
            )
        with self._lock:
            self._bars[ticker] = bars

    def update_tick(self, ticker: str, timestamp: datetime, price: float) -> None:
        bucket = (int(timestamp.timestamp()) // 60) * 60
        px = round(float(price), 2)
        with self._lock:
            bars = self._bars.setdefault(ticker.upper(), [])
            if bars and int(bars[-1]["time"]) == bucket:
                last = bars[-1]
                last["high"] = round(max(float(last["high"]), px), 2)
                last["low"] = round(min(float(last["low"]), px), 2)
                last["close"] = px
            else:
                open_px = px
                bars.append(
                    {
                        "time": bucket,
                        "open": open_px,
                        "high": open_px,
                        "low": open_px,
                        "close": px,
                    }
                )
                if len(bars) > self._max_bars:
                    del bars[: len(bars) - self._max_bars]

    def seed_bar(
        self,
        ticker: str,
        bar_time_epoch: int,
        open_px: float,
        high_px: float,
        low_px: float,
        close_px: float,
    ) -> None:
        """Seed or replace a complete 1m OHLC candle directly (e.g., warmup history)."""
        bucket = (int(bar_time_epoch) // 60) * 60
        entry: dict[str, float | int] = {
            "time": bucket,
            "open": round(float(open_px), 2),
            "high": round(float(high_px), 2),
            "low": round(float(low_px), 2),
            "close": round(float(close_px), 2),
        }
        with self._lock:
            bars = self._bars.setdefault(ticker.upper(), [])
            if bars and int(bars[-1]["time"]) == bucket:
                bars[-1] = entry
            else:
                bars.append(entry)
                if len(bars) > self._max_bars:
                    del bars[: len(bars) - self._max_bars]

    def get_candles(self, ticker: str, interval: str = "1m") -> list[CandleBar]:
        with self._lock:
            raw = [dict(b) for b in self._bars.get(ticker.upper(), [])]
        if not raw:
            return []

        df = pl.DataFrame(raw)
        if interval == "5m":
            df = (
                df.with_columns(((pl.col("time") // 300) * 300).alias("bucket"))
                .group_by("bucket")
                .agg(
                    pl.col("open").first().alias("open"),
                    pl.col("high").max().alias("high"),
                    pl.col("low").min().alias("low"),
                    pl.col("close").last().alias("close"),
                )
                .rename({"bucket": "time"})
                .sort("time")
            )
        else:
            df = df.sort("time")

        return [
            CandleBar(
                time=int(row["time"]),
                open=round(float(row["open"]), 2),
                high=round(float(row["high"]), 2),
                low=round(float(row["low"]), 2),
                close=round(float(row["close"]), 2),
            )
            for row in df.iter_rows(named=True)
        ]


class MockMarketFeed:
    """Realistic synthetic SPX/SPY/VIX/VIX1D tick & 0DTE/1DTE chain generator for MOCK_MODE."""

    def __init__(self, candle_store: CandleStore, seed: int = 2026) -> None:
        self._rng = random.Random(seed)
        self._candle_store = candle_store
        self._scenario: MockScenario = "AUTO"
        self._tick_count = 0

        self._spx_anchor = 5985.50
        self._spx_spot = 5985.50
        self._vix = 14.20
        self._vix1d = 12.85

        self._candle_store.seed_synthetic_history("SPX", self._spx_spot, minutes=90, seed=seed)
        self._candle_store.seed_synthetic_history("SPY", round(self._spx_spot / 10.0, 2), minutes=90, seed=seed)

    @property
    def scenario(self) -> MockScenario:
        return self._scenario

    def set_scenario(self, scenario: MockScenario) -> None:
        self._scenario = scenario
        logger.info("MockMarketFeed scenario switched to %s", scenario)

    def _build_chain(
        self,
        ticker: str,
        spot: float,
        vix: float,
        vix1d: float,
        negative_gamma: bool,
        quote_epoch: float = 0.0,
    ) -> pl.DataFrame:
        exp0, exp1 = get_zero_and_one_dte_expirations()
        step = 5.0 if ticker == "SPX" else 1.0
        atm = round(spot / step) * step

        # Anchor institutional walls so 10-15 delta strikes appear cleanly outside wall + expected move
        call_wall_offset = 25.0 if ticker == "SPX" else 2.5
        put_wall_offset = 20.0 if ticker == "SPX" else 2.0
        call_wall_center = round((spot + call_wall_offset) / step) * step
        put_wall_center = round((spot - put_wall_offset) / step) * step

        # Effective intraday implied vol aligned to VIX1D / VIX
        base_iv_0dte = max(0.08, (vix1d / 100.0) * 1.05)
        base_iv_1dte = max(0.09, (vix / 100.0) * 1.02)

        expirations = [
            (exp0.isoformat(), 0.24 / 252.0, base_iv_0dte),
            (exp1.isoformat(), 1.24 / 252.0, base_iv_1dte),
        ]

        rows: list[dict[str, object]] = []
        strike_offsets = range(-18, 19)
        for exp_str, t_years, base_iv in expirations:
            for offset_idx in strike_offsets:
                strike = round(atm + offset_idx * step, 2)
                if strike <= 0:
                    continue
                moneyness = (strike - spot) / spot
                # Realistic put skew (higher IV on OTM puts)
                skew_iv = max(0.06, base_iv - 1.35 * moneyness + 4.0 * (moneyness ** 2))

                # Construct realistic OI distribution with distinct Call Wall & Put Wall concentrations
                dist_call_wall = abs(strike - call_wall_center) / step
                dist_put_wall = abs(strike - put_wall_center) / step
                base_oi = 1200.0 if ticker == "SPX" else 8500.0

                if not negative_gamma:
                    call_oi = base_oi * (1.2 + 5.2 * math.exp(-0.35 * dist_call_wall ** 2))
                    put_oi = base_oi * (0.9 + 3.4 * math.exp(-0.40 * dist_put_wall ** 2))
                    if strike > spot:
                        call_oi *= 1.35
                    else:
                        put_oi *= 1.15
                else:
                    # Negative gamma regime: heavy dealer short-put gamma near spot
                    call_oi = base_oi * (0.65 + 1.5 * math.exp(-0.35 * dist_call_wall ** 2))
                    put_oi = base_oi * (2.4 + 5.8 * math.exp(-0.30 * dist_put_wall ** 2))

                for right in ("C", "P"):
                    theo, delta, gamma = _bs_option_metrics(spot, strike, t_years, skew_iv, right)
                    # Tight NBBO spreads on active strikes; occasional illiquid far wings
                    rel_spread = 0.035 if abs(delta) >= 0.08 else 0.22
                    half_spread = max(0.02 if ticker == "SPX" else 0.01, theo * rel_spread * 0.5)
                    bid = round(max(0.0, theo - half_spread), 2)
                    ask = round(max(bid + (0.05 if ticker == "SPX" else 0.01), theo + half_spread), 2)
                    # Force far deep OTM wings occasionally to zero bid to exercise liquidity filter
                    if abs(offset_idx) >= 16 and theo < 0.15:
                        bid = 0.0
                    mid = round((bid + ask) / 2.0, 2)
                    oi = round(call_oi if right == "C" else put_oi, 0)

                    rows.append(
                        {
                            "expiration": exp_str,
                            "strike": strike,
                            "right": right,
                            "bid": bid,
                            "ask": ask,
                            "mid": mid,
                            "delta": round(delta, 4),
                            "gamma": round(gamma, 6),
                            "iv": round(skew_iv, 4),
                            "open_interest": oi,
                            "quote_epoch": float(quote_epoch) if quote_epoch > 0.0 else datetime.now(timezone.utc).timestamp(),
                        }
                    )

        return pl.DataFrame(rows, schema=LIVE_CHAIN_SCHEMA)

    async def next_snapshots(self, tickers: list[str]) -> list[RawMarketSnapshot]:
        self._tick_count += 1
        now_utc = datetime.now(timezone.utc)

        # Smooth tick evolution depending on active mock scenario
        negative_gamma = False
        simulated_et_override: Optional[datetime] = None
        force_blackout_reason: Optional[str] = None

        if self._scenario == "TREND_VOLATILE":
            negative_gamma = True
            self._spx_spot += self._rng.gauss(-1.8, 3.2)
            self._vix = max(16.0, min(28.0, self._vix + self._rng.gauss(0.25, 0.2)))
            self._vix1d = round(self._vix + abs(self._rng.gauss(1.6, 0.35)), 2)
        else:
            # Gentle mean-reversion around anchor in AUTO / MEAN_REVERSION / LOCKOUT / BLACKOUT
            reversion = (self._spx_anchor - self._spx_spot) * 0.12
            self._spx_spot += reversion + self._rng.gauss(0.0, 1.35)
            self._vix = max(11.5, min(18.5, self._vix + (14.20 - self._vix) * 0.15 + self._rng.gauss(0.0, 0.12)))
            self._vix1d = round(max(9.5, self._vix - (1.35 + self._rng.uniform(-0.25, 0.35))), 2)

            if self._scenario == "OPENING_LOCKOUT":
                et_today = now_utc.astimezone(EASTERN_TZ).date()
                simulated_et_override = datetime(
                    et_today.year, et_today.month, et_today.day, 9, 42, 0, tzinfo=EASTERN_TZ
                )
            elif self._scenario == "BLACKOUT":
                force_blackout_reason = "Macro blackout window: FOMC Rate Decision (Simulated)"

        self._spx_spot = round(self._spx_spot, 2)
        self._vix = round(self._vix, 2)
        self._vix1d = round(self._vix1d, 2)

        snapshots: list[RawMarketSnapshot] = []
        for ticker in tickers:
            t_upper = ticker.upper()
            spot = self._spx_spot if t_upper == "SPX" else round(self._spx_spot / 10.0, 2)
            self._candle_store.update_tick(t_upper, now_utc, spot)
            chain = await asyncio.to_thread(
                self._build_chain, t_upper, spot, self._vix, self._vix1d, negative_gamma, now_utc.timestamp()
            )
            snapshots.append(
                RawMarketSnapshot(
                    timestamp=now_utc,
                    ticker=t_upper,
                    spot=spot,
                    vix=self._vix,
                    vix1d=self._vix1d,
                    chain=chain,
                    simulated_et_override=simulated_et_override,
                    force_blackout_reason=force_blackout_reason,
                )
            )
        return snapshots


class ThetaDataFeed:
    """Direct-connection ThetaData v3 Polars feed (no local Java terminal required)."""

    def __init__(
        self,
        settings: Settings,
        candle_store: CandleStore,
        client_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._settings = settings
        self._candle_store = candle_store
        self._client_factory = client_factory
        self._client = None
        self._oi_cache: dict[tuple[str, str], tuple[datetime, pl.DataFrame]] = {}
        self._oi_ttl = timedelta(minutes=15)
        self._expirations_cache: dict[tuple[str, date], list[date]] = {}
        self._ohlc_cache: dict[tuple[str, date], tuple[float, list[tuple[datetime, float, float, float, float]]]] = {}
        self._ohlc_cache_lock = threading.Lock()
        self._greeks_tier: str = "all"
        self._last_valid_vix1d: Optional[tuple[datetime, float]] = None
        self._vix1d_cache_ttl = timedelta(seconds=60)

    @property
    def greeks_tier(self) -> Optional[str]:
        return self._greeks_tier

    @staticmethod
    def _is_no_data_error(exc: Exception) -> bool:
        return is_thetadata_no_data_error(exc)

    @staticmethod
    def _is_permission_denied(exc: Exception) -> bool:
        msg = str(exc).upper()
        return "PERMISSION_DENIED" in msg or "403" in msg or "SUBSCRIPTION" in msg

    def _resolve_live_expirations(self, client: Any, option_root: str, today_et: date) -> list[date]:
        cache_key = (option_root, today_et)
        cached = self._expirations_cache.get(cache_key)
        if cached is not None:
            return cached

        def _next_wd(d: date) -> date:
            nxt = d + timedelta(days=1)
            while nxt.weekday() >= 5:
                nxt += timedelta(days=1)
            return nxt

        resolved = resolve_candidate_expirations(
            client=client,
            option_roots=(option_root,),
            base_date=today_et,
            next_weekday_fn=_next_wd,
            fallback_count=4,
        )
        self._expirations_cache[cache_key] = resolved
        return resolved

    def _fetch_snapshot_greeks_tier_aware(
        self,
        client,
        option_root: str,
        exp_dt: date,
        now_utc: datetime,
        spot: float,
        quotes_df: pl.DataFrame,
    ) -> pl.DataFrame:
        tiers = ["all", "first_and_second", "first_plus_bs", "quote_plus_bs"]
        start_idx = tiers.index(self._greeks_tier) if self._greeks_tier in tiers else 0
        now_epoch = int(now_utc.timestamp())

        for tier in tiers[start_idx:]:
            try:
                if tier == "all":
                    df = client.option_snapshot_greeks_all(symbol=option_root, expiration=exp_dt)
                    self._greeks_tier = "all"
                    return df
                if tier == "first_and_second":
                    first_df = client.option_snapshot_greeks_first_order(symbol=option_root, expiration=exp_dt)
                    second_df = client.option_snapshot_greeks_second_order(symbol=option_root, expiration=exp_dt)
                    self._greeks_tier = "first_and_second"
                    if first_df.is_empty() or second_df.is_empty() or "gamma" not in second_df.columns:
                        return first_df
                    s_norm = second_df.select(
                        pl.col("strike").cast(pl.Float64),
                        pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right"),
                        pl.col("gamma").cast(pl.Float64),
                    )
                    return first_df.with_columns(
                        pl.col("strike").cast(pl.Float64),
                        pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right"),
                    ).join(s_norm, on=["strike", "right"], how="left").with_columns(pl.col("gamma").fill_null(0.0))
                if tier == "first_plus_bs":
                    first_df = client.option_snapshot_greeks_first_order(symbol=option_root, expiration=exp_dt)
                    self._greeks_tier = "first_plus_bs"
                    if first_df.is_empty():
                        return first_df
                    iv_col = "implied_vol" if "implied_vol" in first_df.columns else ("iv" if "iv" in first_df.columns else None)
                    t_yr = time_to_expiry_years(now_epoch, exp_dt)
                    gammas = [
                        round(
                            bs_gamma_from_iv(
                                spot,
                                float(row["strike"]),
                                t_yr,
                                float(row[iv_col]) if (iv_col and row[iv_col] is not None) else 0.15,
                            ),
                            6,
                        )
                        for row in first_df.iter_rows(named=True)
                    ]
                    return first_df.with_columns(pl.Series("gamma", gammas, dtype=pl.Float64))
                if tier == "quote_plus_bs":
                    self._greeks_tier = "quote_plus_bs"
                    if quotes_df.is_empty():
                        return pl.DataFrame()
                    t_yr = time_to_expiry_years(now_epoch, exp_dt)
                    ivs, deltas, gammas_q = [], [], []
                    for row in quotes_df.iter_rows(named=True):
                        mid_px = 0.5 * (float(row["bid"]) + float(row["ask"]))
                        iv_v, d_v, g_v = bs_implied_vol_and_greeks(
                            mid_px, spot, float(row["strike"]), t_yr, str(row["right"])
                        )
                        ivs.append(round(iv_v, 4))
                        deltas.append(round(d_v, 4))
                        gammas_q.append(round(g_v, 6))
                    return quotes_df.select(
                        pl.col("strike").cast(pl.Float64),
                        pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right"),
                    ).with_columns(
                        pl.Series("implied_vol", ivs, dtype=pl.Float64),
                        pl.Series("delta", deltas, dtype=pl.Float64),
                        pl.Series("gamma", gammas_q, dtype=pl.Float64),
                    )
            except Exception as exc:
                if is_thetadata_session_error(exc):
                    self._reset_client(client)
                    raise
                if self._is_no_data_error(exc):
                    logger.info(
                        "Live ThetaData snapshot returned no Greeks for %s exp %s",
                        option_root,
                        exp_dt.isoformat(),
                    )
                    return pl.DataFrame()
                if self._is_permission_denied(exc):
                    logger.info("Live ThetaData snapshot tier '%s' denied; trying next tier", tier)
                    continue
                raise
        return pl.DataFrame()

    def _ensure_client(self):
        if self._client is None:
            if self._client_factory is not None:
                self._client = self._client_factory()
            else:
                self._client = get_shared_theta_client(self._settings.thetadata_api_key)
        return self._client

    def _reset_client(self, client: Any) -> None:
        if self._client_factory is None:
            reset_shared_theta_client(expected_client=client)
        if self._client is client:
            self._client = None

    @staticmethod
    def _extract_last_price(df: pl.DataFrame) -> float:
        if df is None or df.is_empty():
            return 0.0
        for col in ("price", "last", "close", "mid"):
            if col in df.columns:
                val = df.select(pl.col(col).last()).item()
                if val is not None and float(val) > 0:
                    return round(float(val), 2)
        if "bid" in df.columns and "ask" in df.columns:
            row = df.tail(1).row(0, named=True)
            bid = float(row.get("bid") or 0.0)
            ask = float(row.get("ask") or 0.0)
            if bid > 0 and ask > 0:
                return round((bid + ask) / 2.0, 2)
        return 0.0

    def _safe_index_price(self, client: Any, symbol: str) -> float:
        try:
            return self._extract_last_price(client.index_snapshot_price(symbol=symbol))
        except Exception as exc:
            if is_thetadata_session_error(exc):
                self._reset_client(client)
                raise
            logger.warning("ThetaData index_snapshot_price(%s) unavailable: %s", symbol, exc)
            return 0.0

    @staticmethod
    def _derive_spot_from_option_quotes(quotes_df: pl.DataFrame) -> float:
        if quotes_df is None or quotes_df.is_empty():
            return 0.0
        cols = set(quotes_df.columns)
        if not {"strike", "right", "bid", "ask"}.issubset(cols):
            return 0.0
        norm = quotes_df.select(
            pl.col("strike").cast(pl.Float64),
            pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right"),
            pl.col("bid").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
            pl.col("ask").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
        ).with_columns((0.5 * (pl.col("bid") + pl.col("ask"))).alias("mid"))
        liquid = norm.filter((pl.col("bid") > 0.0) & (pl.col("ask") >= pl.col("bid")) & (pl.col("mid") > 0.0))
        work = liquid if not liquid.is_empty() else norm.filter(pl.col("mid") > 0.0)
        if work.is_empty():
            return 0.0
        calls = work.filter(pl.col("right") == "C").select("strike", pl.col("mid").alias("c_mid"))
        puts = work.filter(pl.col("right") == "P").select("strike", pl.col("mid").alias("p_mid"))
        pairs = calls.join(puts, on="strike", how="inner").with_columns(
            (pl.col("strike") + pl.col("c_mid") - pl.col("p_mid")).alias("implied_spot"),
            (pl.col("c_mid") - pl.col("p_mid")).abs().alias("abs_diff"),
        )
        if pairs.is_empty():
            return 0.0
        near_atm = pairs.sort("abs_diff").head(3)
        vals = [float(v) for v in near_atm.get_column("implied_spot").to_list() if v and v > 0.0]
        return round(float(median(vals)), 2) if vals else 0.0

    @staticmethod
    def _extract_quote_epoch_df(quotes_df: pl.DataFrame, today_et: date) -> tuple[pl.DataFrame, bool]:
        """Attach UTC `quote_epoch` (Float64 seconds) from ThetaData's OPRA timestamp column if present."""
        ts_col: Optional[str] = None
        for cand in ("timestamp", "quote_timestamp", "ts"):
            if cand in quotes_df.columns:
                ts_col = cand
                break
        if ts_col is not None:
            dtype = quotes_df.schema[ts_col]
            try:
                if isinstance(dtype, pl.Datetime):
                    if dtype.time_zone is not None:
                        ep_expr = pl.col(ts_col).dt.convert_time_zone("UTC").dt.epoch("ms").cast(pl.Float64) / 1000.0
                    else:
                        ep_expr = (
                            pl.col(ts_col)
                            .dt.replace_time_zone("America/New_York", ambiguous="earliest", non_existent="null")
                            .dt.convert_time_zone("UTC")
                            .dt.epoch("ms")
                            .cast(pl.Float64)
                            / 1000.0
                        )
                    return quotes_df.with_columns(ep_expr.fill_null(0.0).alias("quote_epoch")), True
                if dtype == pl.Utf8:
                    sample = str(quotes_df.select(pl.col(ts_col).drop_nulls().first()).item() or "")
                    has_tz = sample.endswith("Z") or bool(re.search(r"[+-]\d{2}:\d{2}$", sample))
                    if has_tz:
                        ep_expr = (
                            pl.col(ts_col)
                            .str.to_datetime(time_zone="UTC", strict=False)
                            .dt.epoch("ms")
                            .cast(pl.Float64)
                            / 1000.0
                        )
                    else:
                        ep_expr = (
                            pl.col(ts_col)
                            .str.to_datetime(strict=False)
                            .dt.replace_time_zone("America/New_York", ambiguous="earliest", non_existent="null")
                            .dt.convert_time_zone("UTC")
                            .dt.epoch("ms")
                            .cast(pl.Float64)
                            / 1000.0
                        )
                    return quotes_df.with_columns(ep_expr.fill_null(0.0).alias("quote_epoch")), True
                if dtype in (pl.Float64, pl.Float32, pl.Int64, pl.Int32):
                    raw_col = pl.col(ts_col).cast(pl.Float64)
                    # Normalize ms epoch (> 1e12) vs s epoch
                    ep_expr = pl.when(raw_col > 1e12).then(raw_col / 1000.0).otherwise(raw_col)
                    return quotes_df.with_columns(ep_expr.fill_nan(0.0).fill_null(0.0).alias("quote_epoch")), True
            except Exception as ts_exc:
                logger.debug("Failed parsing quote timestamp column '%s': %s", ts_col, ts_exc)
                return quotes_df.with_columns(pl.lit(0.0).alias("quote_epoch")), True

        if "ms_of_day" in quotes_df.columns:
            midnight_et = datetime(today_et.year, today_et.month, today_et.day, 0, 0, 0, tzinfo=EASTERN_TZ)
            base_ep = float(midnight_et.astimezone(timezone.utc).timestamp())
            return quotes_df.with_columns(
                (pl.lit(base_ep) + (pl.col("ms_of_day").cast(pl.Float64).fill_nan(0.0).fill_null(0.0) / 1000.0)).alias("quote_epoch")
            ), True

        return quotes_df.with_columns(pl.lit(0.0).alias("quote_epoch")), False

    def _fetch_sync(self, tickers: list[str]) -> list[RawMarketSnapshot]:
        client = self._ensure_client()
        now_utc = datetime.now(timezone.utc)
        today_et = now_utc.astimezone(EASTERN_TZ).date()
        exp0, exp1 = get_zero_and_one_dte_expirations()

        vix = self._safe_index_price(client, "VIX")
        vix1d = self._safe_index_price(client, "VIX1D")
        if vix1d > 0.0:
            self._last_valid_vix1d = (now_utc, vix1d)
        elif (
            self._last_valid_vix1d is not None
            and (now_utc - self._last_valid_vix1d[0]) <= self._vix1d_cache_ttl
        ):
            vix1d = self._last_valid_vix1d[1]

        snapshots: list[RawMarketSnapshot] = []
        for ticker in tickers:
            t_upper = ticker.upper()
            prefetched_quotes: dict[date, pl.DataFrame] = {}
            if t_upper in ("SPX", "XSP"):
                spot = self._safe_index_price(client, t_upper)
                option_root = "SPXW" if t_upper == "SPX" else "XSP"
            else:
                spot = 0.0
                option_root = t_upper
                try:
                    spot = self._extract_last_price(client.stock_snapshot_quote(symbol=t_upper))
                except Exception as exc:
                    if is_thetadata_session_error(exc):
                        self._reset_client(client)
                        raise
                    logger.info("stock_snapshot_quote(%s) unavailable (%s); trying Put-Call Parity", t_upper, exc)

            try:
                candidate_expirations = self._resolve_live_expirations(client, option_root, exp0)
            except Exception as exc:
                if is_thetadata_session_error(exc):
                    self._reset_client(client)
                raise

            if spot <= 0.0 and candidate_expirations:
                first_exp = candidate_expirations[0]
                try:
                    q_first = client.option_snapshot_quote(
                        symbol=option_root,
                        expiration=first_exp,
                        strike="*",
                        right="both",
                    )
                    if q_first is not None and not q_first.is_empty():
                        prefetched_quotes[first_exp] = q_first
                        spot = self._derive_spot_from_option_quotes(q_first)
                except Exception as exc:
                    if is_thetadata_session_error(exc):
                        self._reset_client(client)
                        raise
                    logger.debug("Fallback option quote spot derivation failed for %s: %s", t_upper, exc)

            if spot <= 0.0:
                logger.warning("ThetaData returned non-positive spot for %s; skipping tick", t_upper)
                continue

            self._candle_store.update_tick(t_upper, now_utc, spot)

            frames: list[pl.DataFrame] = []
            nearest_has_ts_col = False
            nearest_max_quote_epoch = 0.0
            for exp_dt in candidate_expirations:
                exp_str = exp_dt.isoformat()
                try:
                    quotes_df = prefetched_quotes.get(exp_dt)
                    if quotes_df is None:
                        quotes_df = client.option_snapshot_quote(
                            symbol=option_root,
                            expiration=exp_dt,
                            strike="*",
                            right="both",
                        )
                except Exception as exc:
                    if is_thetadata_session_error(exc):
                        self._reset_client(client)
                        raise
                    if self._is_no_data_error(exc):
                        logger.info(
                            "Live ThetaData snapshot returned no quotes for %s exp %s; skipping",
                            option_root,
                            exp_str,
                        )
                        continue
                    raise

                greeks_df: pl.DataFrame = self._fetch_snapshot_greeks_tier_aware(
                    client=client,
                    option_root=option_root,
                    exp_dt=exp_dt,
                    now_utc=now_utc,
                    spot=spot,
                    quotes_df=quotes_df,
                )

                cache_key = (option_root, exp_str)
                cached = self._oi_cache.get(cache_key)
                if cached is None or (now_utc - cached[0]) > self._oi_ttl:
                    try:
                        oi_df: pl.DataFrame = client.option_snapshot_open_interest(
                            symbol=option_root,
                            expiration=exp_dt,
                        )
                    except Exception as exc:
                        if is_thetadata_session_error(exc):
                            self._reset_client(client)
                            raise
                        if self._is_no_data_error(exc) or self._is_permission_denied(exc):
                            oi_df = pl.DataFrame()
                        else:
                            raise
                    if not oi_df.is_empty():
                        if len(self._oi_cache) > 24:
                            self._oi_cache.clear()
                        self._oi_cache[cache_key] = (now_utc, oi_df)
                else:
                    oi_df = cached[1]

                if greeks_df.is_empty() or quotes_df.is_empty():
                    continue

                iv_expr = (
                    pl.col("implied_vol").cast(pl.Float64).alias("iv")
                    if "implied_vol" in greeks_df.columns
                    else (
                        pl.col("iv").cast(pl.Float64).alias("iv")
                        if "iv" in greeks_df.columns
                        else pl.lit(0.15).alias("iv")
                    )
                )
                norm_greeks = (
                    greeks_df.select(
                        pl.lit(exp_str).alias("expiration"),
                        pl.col("strike").cast(pl.Float64),
                        pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right"),
                        pl.col("delta").cast(pl.Float64),
                        pl.col("gamma").cast(pl.Float64),
                        iv_expr,
                    )
                    .filter(pl.col("strike").is_finite() & (pl.col("strike") > 0.0))
                    .with_columns(
                        pl.when(pl.col("delta").is_finite()).then(pl.col("delta")).otherwise(0.0).alias("delta"),
                        pl.when(pl.col("gamma").is_finite()).then(pl.col("gamma")).otherwise(0.0).alias("gamma"),
                        pl.when(pl.col("iv").is_finite() & (pl.col("iv") >= 0.0)).then(pl.col("iv")).otherwise(0.0).alias("iv"),
                    )
                    .unique(subset=["strike", "right"], keep="last")
                )

                quotes_with_ep, has_ts_col = self._extract_quote_epoch_df(quotes_df, today_et)
                norm_quotes = (
                    quotes_with_ep.select(
                        pl.col("strike").cast(pl.Float64),
                        pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right"),
                        pl.col("bid").cast(pl.Float64),
                        pl.col("ask").cast(pl.Float64),
                        pl.col("quote_epoch").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
                    )
                    .filter(
                        pl.col("strike").is_finite()
                        & (pl.col("strike") > 0.0)
                        & pl.col("bid").is_finite()
                        & pl.col("ask").is_finite()
                        & (pl.col("bid") >= 0.0)
                        & (pl.col("ask") >= pl.col("bid"))
                    )
                    .sort("quote_epoch")
                    .unique(subset=["strike", "right"], keep="last")
                    .with_columns(((pl.col("bid") + pl.col("ask")) / 2.0).alias("mid"))
                )

                if norm_quotes.is_empty():
                    continue

                if len(frames) == 0:
                    nearest_has_ts_col = has_ts_col
                    max_ep_val = norm_quotes.select(pl.col("quote_epoch").max()).item()
                    if max_ep_val is not None and math.isfinite(float(max_ep_val)) and float(max_ep_val) > 0.0:
                        nearest_max_quote_epoch = float(max_ep_val)

                merged = norm_greeks.join(norm_quotes, on=["strike", "right"], how="inner")

                if oi_df is not None and not oi_df.is_empty() and "open_interest" in oi_df.columns:
                    norm_oi = (
                        oi_df.select(
                            pl.col("strike").cast(pl.Float64),
                            pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right"),
                            pl.col("open_interest").cast(pl.Float64),
                        )
                        .with_columns(
                            pl.when(pl.col("open_interest").is_finite() & (pl.col("open_interest") >= 0.0))
                            .then(pl.col("open_interest"))
                            .otherwise(0.0)
                            .alias("open_interest")
                        )
                        .unique(subset=["strike", "right"], keep="last")
                    )
                    merged = merged.join(norm_oi, on=["strike", "right"], how="left").with_columns(
                        pl.col("open_interest").fill_null(0.0)
                    )
                else:
                    merged = merged.with_columns(pl.lit(0.0).alias("open_interest"))

                frames.append(merged.select(list(LIVE_CHAIN_SCHEMA.keys())))
                if len(frames) >= 2:
                    break

            chain_df = pl.concat(frames) if frames else pl.DataFrame(schema=LIVE_CHAIN_SCHEMA)
            eff_vix1d = vix1d
            if eff_vix1d <= 0.0 and spot > 0.0 and not chain_df.is_empty():
                from app.quant_engine import synthesize_vix1d_from_chain

                eff_vix1d = synthesize_vix1d_from_chain(chain_df, spot)

            # Stamp snapshot timestamp from real OPRA 0DTE exchange timestamp when available
            # (if the feed included a timestamp column with no valid timestamps, stamp epoch 0 so freshness gate fails closed).
            if nearest_max_quote_epoch > 0.0:
                snap_ts = datetime.fromtimestamp(nearest_max_quote_epoch, tz=timezone.utc)
            elif nearest_has_ts_col:
                snap_ts = datetime(1970, 1, 1, tzinfo=timezone.utc)
            else:
                snap_ts = now_utc

            snapshots.append(
                RawMarketSnapshot(
                    timestamp=snap_ts,
                    ticker=t_upper,
                    spot=spot,
                    vix=vix,
                    vix1d=eff_vix1d,
                    chain=chain_df,
                    source="THETADATA",
                )
            )
        return snapshots

    def fetch_intraday_ohlc_today(
        self,
        ticker: str,
        trade_date: date,
    ) -> list[tuple[datetime, float, float, float, float]]:
        """Best-effort fetch of today's 1m OHLC bars from ThetaData for mid-session EMA warmup."""
        t_upper = ticker.strip().upper()
        client = None
        try:
            client = self._ensure_client()
            if t_upper in {"SPX", "NDX", "RUT", "XSP", "DJX", "OEX", "VIX"}:
                raw_df = client.index_history_ohlc(
                    symbol=t_upper,
                    start_date=trade_date,
                    end_date=trade_date,
                    interval="1m",
                    start_time="09:30:00",
                    end_time="16:00:00",
                )
            else:
                raw_df = client.stock_history_ohlc(
                    symbol=t_upper,
                    date=trade_date,
                    interval="1m",
                    start_time="09:30:00",
                    end_time="16:00:00",
                )
        except Exception as exc:
            if client is not None and is_thetadata_session_error(exc):
                self._reset_client(client)
            logger.info("ThetaData intraday warmup OHLC unavailable for %s (%s): %s", t_upper, trade_date, exc)
            return []

        if raw_df is None or raw_df.is_empty():
            return []

        try:
            if "timestamp" in raw_df.columns:
                dtype = raw_df.schema["timestamp"]
                if isinstance(dtype, pl.Datetime) and dtype.time_zone is not None:
                    norm = raw_df.filter(pl.col("timestamp").is_not_null()).with_columns(
                        pl.col("timestamp").dt.convert_time_zone("UTC").dt.epoch("s").cast(pl.Int64).alias("bar_epoch")
                    )
                elif dtype == pl.Utf8:
                    # Preserve explicit timezone offsets (Z or ±HH:MM) by converting directly to UTC;
                    # only localize naive strings as America/New_York.
                    sample_ts = str(raw_df.select(pl.col("timestamp").drop_nulls().first()).item() or "")
                    has_tz = sample_ts.endswith("Z") or bool(re.search(r"[+-]\d{2}:\d{2}$", sample_ts))
                    if has_tz:
                        norm = (
                            raw_df.with_columns(
                                pl.col("timestamp").str.to_datetime(time_zone="UTC", strict=False).alias("_dt_utc")
                            )
                            .filter(pl.col("_dt_utc").is_not_null())
                            .with_columns(pl.col("_dt_utc").dt.epoch("s").cast(pl.Int64).alias("bar_epoch"))
                        )
                    else:
                        norm = (
                            raw_df.with_columns(pl.col("timestamp").str.to_datetime(strict=False).alias("_dt"))
                            .filter(pl.col("_dt").is_not_null())
                            .with_columns(
                                pl.col("_dt")
                                .dt.replace_time_zone("America/New_York", ambiguous="earliest", non_existent="null")
                                .dt.convert_time_zone("UTC")
                                .dt.epoch("s")
                                .cast(pl.Int64)
                                .alias("bar_epoch")
                            )
                            .filter(pl.col("bar_epoch").is_not_null())
                        )
                else:
                    cleaned = raw_df.with_columns(pl.col("timestamp").cast(pl.Datetime).alias("_dt"))
                    norm = (
                        cleaned.filter(pl.col("_dt").is_not_null())
                        .with_columns(
                            pl.col("_dt")
                            .dt.replace_time_zone("America/New_York", ambiguous="earliest", non_existent="null")
                            .dt.convert_time_zone("UTC")
                            .dt.epoch("s")
                            .cast(pl.Int64)
                            .alias("bar_epoch")
                        )
                        .filter(pl.col("bar_epoch").is_not_null())
                    )
            elif "ms_of_day" in raw_df.columns:
                midnight_et = datetime(trade_date.year, trade_date.month, trade_date.day, 0, 0, 0, tzinfo=EASTERN_TZ)
                base_epoch = int(midnight_et.astimezone(timezone.utc).timestamp())
                norm = raw_df.with_columns(
                    (pl.lit(base_epoch) + (pl.col("ms_of_day").cast(pl.Int64) // 1000)).alias("bar_epoch")
                )
            else:
                return []

            norm = (
                norm.with_columns(
                    pl.col("open").cast(pl.Float64),
                    pl.col("high").cast(pl.Float64),
                    pl.col("low").cast(pl.Float64),
                    pl.col("close").cast(pl.Float64),
                )
                .filter(pl.col("close").is_finite() & (pl.col("close") > 0.0))
                .sort("bar_epoch")
            )

            bars: list[tuple[datetime, float, float, float, float]] = []
            for row in norm.iter_rows(named=True):
                ep = int(row["bar_epoch"])
                dt_utc = datetime.fromtimestamp(ep, tz=timezone.utc)
                et_t = dt_utc.astimezone(EASTERN_TZ).time()
                if time(9, 30, 0) <= et_t < time(16, 0, 0):
                    c = float(row["close"])
                    o = float(row["open"]) if row.get("open") is not None else c
                    h = float(row["high"]) if row.get("high") is not None else c
                    l = float(row["low"]) if row.get("low") is not None else c
                    bars.append((dt_utc, o, h, l, c))
            return bars
        except Exception as exc:
            logger.info("Failed parsing ThetaData intraday warmup OHLC for %s: %s", t_upper, exc)
            return []

    async def get_intraday_ohlc_today(
        self,
        ticker: str,
        trade_date: date,
    ) -> list[tuple[datetime, float, float, float, float]]:
        import time as _time

        key = (ticker.strip().upper(), trade_date)
        now_m = _time.monotonic()
        with self._ohlc_cache_lock:
            hit = self._ohlc_cache.get(key)
            if hit is not None and (now_m - hit[0]) < 30.0:
                return list(hit[1])
        bars = await asyncio.to_thread(self.fetch_intraday_ohlc_today, ticker, trade_date)
        if bars:
            with self._ohlc_cache_lock:
                if len(self._ohlc_cache) > 16:
                    self._ohlc_cache.clear()
                self._ohlc_cache[key] = (_time.monotonic(), list(bars))
        return bars

    def fetch_prior_day_mtd_return_pct(
        self,
        ticker: str,
        session_date: date,
    ) -> Optional[float]:
        """Best-effort fetch of strictly causal prior-day Month-to-Date return (%) from ThetaData."""
        t_upper = ticker.strip().upper() or "SPX"
        if t_upper not in {"SPX", "NDX", "RUT", "XSP", "DJX", "OEX", "VIX"}:
            return None
        month_start = session_date.replace(day=1)
        prev_day = session_date - timedelta(days=1)
        if prev_day < month_start:
            return None
        query_start = month_start - timedelta(days=7)
        client = None
        try:
            client = self._ensure_client()
            raw_df = client.index_history_ohlc(
                symbol=t_upper,
                start_date=query_start,
                end_date=prev_day,
                interval="1h",
                start_time="15:00:00",
                end_time="16:00:00",
            )
        except Exception as exc:
            if client is not None and is_thetadata_session_error(exc):
                self._reset_client(client)
            logger.info("ThetaData MTD OHLC unavailable for %s (%s): %s", t_upper, session_date, exc)
            return None

        if raw_df is None or raw_df.is_empty():
            return None

        try:
            ts_col = "timestamp" if "timestamp" in raw_df.columns else None
            if ts_col is None or "close" not in raw_df.columns:
                return None
            dtype = raw_df.schema[ts_col]
            if isinstance(dtype, pl.Datetime) and dtype.time_zone is not None:
                cleaned = raw_df.with_columns(
                    pl.col(ts_col).dt.convert_time_zone("America/New_York").dt.replace_time_zone(None).alias("_dt")
                )
            elif dtype == pl.Utf8:
                sample_ts = str(raw_df.select(pl.col(ts_col).drop_nulls().first()).item() or "")
                has_tz = sample_ts.endswith("Z") or bool(re.search(r"[+-]\d{2}:\d{2}$", sample_ts))
                if has_tz:
                    cleaned = raw_df.with_columns(
                        pl.col(ts_col)
                        .str.to_datetime(time_zone="UTC", strict=False)
                        .dt.convert_time_zone("America/New_York")
                        .dt.replace_time_zone(None)
                        .alias("_dt")
                    )
                else:
                    cleaned = raw_df.with_columns(
                        pl.col(ts_col).str.to_datetime(strict=False).alias("_dt")
                    )
            elif isinstance(dtype, pl.Datetime):
                cleaned = raw_df.with_columns(pl.col(ts_col).alias("_dt"))
            else:
                return None

            cleaned = cleaned.filter(pl.col("_dt").is_not_null()).sort("_dt")
            if cleaned.is_empty():
                return None

            prev_month_close: Optional[float] = None
            first_month_open: Optional[float] = None
            prev_day_close: Optional[float] = None
            for row in cleaned.to_dicts():
                dt_val = row.get("_dt")
                c_val = float(row.get("close") or 0.0)
                o_val = float(row.get("open") or c_val)
                if not isinstance(dt_val, datetime) or c_val <= 0.0:
                    continue
                d_val = dt_val.date()
                if d_val < month_start:
                    prev_month_close = c_val
                elif d_val < session_date:
                    if first_month_open is None and o_val > 0.0:
                        first_month_open = o_val
                    prev_day_close = c_val

            base_px = prev_month_close if prev_month_close and prev_month_close > 0.0 else first_month_open
            if base_px is None or base_px <= 0.0 or prev_day_close is None or prev_day_close <= 0.0:
                return None
            return round(100.0 * (prev_day_close - base_px) / base_px, 2)
        except Exception as exc:
            logger.info("Failed parsing ThetaData MTD return for %s: %s", t_upper, exc)
            return None

    async def get_prior_day_mtd_return_pct(
        self,
        ticker: str,
        session_date: date,
    ) -> Optional[float]:
        return await asyncio.to_thread(self.fetch_prior_day_mtd_return_pct, ticker, session_date)

    async def next_snapshots(self, tickers: list[str]) -> list[RawMarketSnapshot]:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._fetch_sync, tickers),
                timeout=25.0,
            )
        except asyncio.TimeoutError as exc:
            self._reset_client(self._client)
            raise TimeoutError("ThetaData snapshot poll timed out after 25s; client reset.") from exc


class IngestionWorker:
    """Async ingestion loop decoupled from quant evaluation via bounded queue."""

    def __init__(
        self,
        settings: Settings,
        candle_store: CandleStore,
        output_queue: asyncio.Queue[RawMarketSnapshot],
        *,
        now_fn: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        live_feed: Optional[ThetaDataFeed] = None,
    ) -> None:
        self._settings = settings
        self._candle_store = candle_store
        self._queue = output_queue
        self._now_fn = now_fn
        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event = asyncio.Event()

        if settings.mock_mode:
            self._mock_feed: Optional[MockMarketFeed] = MockMarketFeed(candle_store)
            self._live_feed: Optional[ThetaDataFeed] = None
        else:
            self._mock_feed = None
            self._live_feed = live_feed if live_feed is not None else ThetaDataFeed(settings, candle_store)

    @property
    def mock_feed(self) -> Optional[MockMarketFeed]:
        return self._mock_feed

    @property
    def live_greeks_tier(self) -> Optional[str]:
        return self._live_feed.greeks_tier if self._live_feed is not None else None

    @property
    def live_feed(self) -> Optional[ThetaDataFeed]:
        return self._live_feed

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop(), name="ingestion-worker")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def _enqueue_latest(self, snapshot: RawMarketSnapshot) -> None:
        """Drop oldest queued item if full so ingestion never blocks evaluation."""
        if self._queue.full():
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except asyncio.QueueEmpty:
                pass
        try:
            self._queue.put_nowait(snapshot)
        except asyncio.QueueFull:
            pass

    async def _run_loop(self) -> None:
        tickers = self._settings.ticker_list
        interval = (
            self._settings.mock_tick_interval_seconds
            if self._settings.mock_mode
            else self._settings.poll_interval_seconds
        )
        logger.info(
            "IngestionWorker started (mock_mode=%s, tickers=%s, interval=%.2fs)",
            self._settings.mock_mode,
            tickers,
            interval,
        )

        paused_for_after_hours = False
        while not self._stop_event.is_set():
            if self._mock_feed is None and self._live_feed is not None:
                if not is_live_market_hours(self._now_fn()):
                    if not paused_for_after_hours:
                        logger.info(
                            "Market closed (outside 08:25–15:05 CST Mon–Fri); pausing live ThetaData polling until next session"
                        )
                        paused_for_after_hours = True
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=30.0)
                    except asyncio.TimeoutError:
                        continue
                    continue
                if paused_for_after_hours:
                    logger.info("Market hours active; resuming live ThetaData polling")
                    paused_for_after_hours = False

            wait_timeout = interval
            try:
                if self._mock_feed is not None:
                    snapshots = await self._mock_feed.next_snapshots(tickers)
                elif self._live_feed is not None:
                    snapshots = await self._live_feed.next_snapshots(tickers)
                else:
                    snapshots = []

                for snap in snapshots:
                    self._enqueue_latest(snap)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if is_thetadata_session_error(exc):
                    wait_timeout = max(15.0, interval)
                    logger.warning(
                        "ThetaData session invalidated (%s); client reset, retrying after %.0fs backoff",
                        exc,
                        wait_timeout,
                    )
                else:
                    logger.exception("IngestionWorker error during fetch: %s", exc)

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=wait_timeout)
            except asyncio.TimeoutError:
                continue
