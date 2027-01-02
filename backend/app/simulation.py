from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
import time as time_mod
import uuid
from collections import Counter, OrderedDict, defaultdict, deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any, Awaitable, Callable, Literal, Optional
from zoneinfo import ZoneInfo

import polars as pl
from fastapi import WebSocket

from app.bs_math import bs_gamma_from_iv, bs_implied_vol_and_greeks, time_to_expiry_years
from app.config import Settings
from app.db import Database
from app.ingestion import (
    CHAIN_SCHEMA,
    CandleStore,
    get_shared_theta_client,
    is_thetadata_no_data_error,
    is_thetadata_session_error,
    reset_shared_theta_client,
    resolve_candidate_expirations,
)
from app.live_alerts import compute_live_alerts_summary
from app.live_ticks import has_recorded_live_day, load_recorded_live_slices
from app.models import (
    AlertEvent,
    AlertStrategyMode,
    BacktestExecutionMode,
    BacktestExitReason,
    BacktestIndicatorPoint,
    BacktestRegimeMode,
    BacktestSessionLevels,
    CandleBar,
    DailyBacktestRow,
    LiveAlertRecord,
    LiveStrategyMode,
    LiveTickerTelemetry,
    LongOtmBacktestResponse,
    LongOtmBacktestSummary,
    LongOtmRangeBacktestSummary,
    LongOtmTradeRow,
    MarketStatePayload,
    RegimeBreakdownRow,
    SimControlAction,
    SimFramePayload,
    SimInterval,
    SimLiveAlertControlAction,
    SimLiveAlertDataSource,
    SimLiveAlertEventType,
    SimLiveAlertFramePayload,
    SimLiveAlertResolution,
    SimLiveAlertSessionInfo,
    SimLiveAlertSpeed,
    SimRunDetail,
    SimRunRecord,
    SimSpeed,
    SimStatus,
    TrackedPosition,
)
from app.quant_engine import compute_gex_metrics, evaluate_volatility_regime
from app.strategy import (
    BlackoutConfigLoader,
    IntradayContextTracker,
    IntradaySignalSnapshot,
    check_circuit_breakers,
    check_time_blackout_breakers,
    compute_iron_condor_settlement,
    compute_kaufman_efficiency_ratio,
    compute_position_pnl,
    evaluate_mechanical_exit,
    format_exit_alert_copy,
    format_ticket_alert_copy,
    is_calm_contango_regime,
    is_fomc_decision_date,
    is_long_option_strategy,
    is_long_otm_regime_allowed,
    is_month_end_trading_date,
    is_nfp_friday_date,
    is_panic_volatility,
    is_pos_gex_regime,
    is_sweet_spot_regime,
    is_thursday_date,
    load_prior_day_high_low,
    parse_hhmm_minutes,
    select_credit_spread,
    select_iron_condor,
    select_long_otm_option,
)

logger = logging.getLogger(__name__)

EASTERN_TZ = ZoneInfo("America/New_York")
CENTRAL_TZ = ZoneInfo("America/Chicago")

SPEED_DELAY_SECONDS: dict[SimSpeed, float] = {
    "1x": 1.0,
    "5x": 0.2,
    "15x": 1.0 / 15.0,
    "60x": 1.0 / 60.0,
    "INSTANT": 0.0,
}

ReplayInterval = Literal["5s", "15s", "1m", "5m"]
_INTERVAL_SECONDS: dict[str, int] = {
    "5s": 5,
    "15s": 15,
    "1m": 60,
    "5m": 300,
}

INDEX_TICKERS = frozenset({"SPX", "NDX", "RUT", "XSP", "DJX", "OEX", "VIX"})
INDEX_OPTION_ROOTS: dict[str, tuple[str, ...]] = {
    "SPX": ("SPXW", "SPX"),
    "NDX": ("NDXP", "NDX"),
    "RUT": ("RUTW", "RUT"),
}
TICKER_PATTERN = re.compile(r"^[A-Z][A-Z0-9.\-]{0,11}$")


class SimulationDataError(Exception):
    """Raised when ThetaData historical data cannot be loaded for a simulation run."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class HistoricalBarSlice:
    timestamp_utc: datetime
    candle: CandleBar
    spot: float
    vix: float
    vix1d: float
    chain: pl.DataFrame


@dataclass(frozen=True, slots=True)
class HistoricalDayDataset:
    ticker: str
    sim_date: date
    interval: ReplayInterval
    bars: list[HistoricalBarSlice]


def _next_trading_day(d: date) -> date:
    from app.market_calendar import is_us_trading_day

    nxt = d + timedelta(days=1)
    while not is_us_trading_day(nxt):
        nxt += timedelta(days=1)
    return nxt


def _normalize_timestamp_column(df: pl.DataFrame, sim_date: date) -> pl.DataFrame:
    """Normalize ThetaData v3 timestamp (or legacy date+ms_of_day) into UTC epoch seconds."""
    if df.is_empty():
        return df

    if "timestamp" in df.columns:
        dtype = df.schema["timestamp"]
        if isinstance(dtype, pl.Datetime) and dtype.time_zone is not None:
            return (
                df.filter(pl.col("timestamp").is_not_null())
                .with_columns(
                    pl.col("timestamp").dt.convert_time_zone("UTC").dt.epoch("s").cast(pl.Int64).alias("bar_epoch")
                )
            )
        if dtype == pl.Utf8:
            sample_ts = str(df.select(pl.col("timestamp").drop_nulls().first()).item() or "")
            has_tz = sample_ts.endswith("Z") or bool(re.search(r"[+-]\d{2}:\d{2}$", sample_ts))
            if has_tz:
                return (
                    df.with_columns(
                        pl.col("timestamp").str.to_datetime(time_zone="UTC", strict=False).alias("_dt_utc")
                    )
                    .filter(pl.col("_dt_utc").is_not_null())
                    .with_columns(pl.col("_dt_utc").dt.epoch("s").cast(pl.Int64).alias("bar_epoch"))
                    .drop("_dt_utc")
                )
            cleaned = df.with_columns(pl.col("timestamp").str.to_datetime(strict=False).alias("_dt"))
        elif isinstance(dtype, pl.Datetime):
            cleaned = df.with_columns(pl.col("timestamp").alias("_dt"))
        else:
            cleaned = df.with_columns(pl.col("timestamp").cast(pl.Datetime).alias("_dt"))

        return (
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
            .drop("_dt")
        )

    if "ms_of_day" in df.columns:
        midnight_et = datetime(sim_date.year, sim_date.month, sim_date.day, 0, 0, 0, tzinfo=EASTERN_TZ)
        base_epoch = int(midnight_et.astimezone(timezone.utc).timestamp())
        return df.with_columns(
            (pl.lit(base_epoch) + (pl.col("ms_of_day").cast(pl.Int64) // 1000)).alias("bar_epoch")
        )

    raise SimulationDataError(
        "ThetaData historical response is missing a recognizable timestamp column.",
        status_code=502,
    )


def _extract_price_column(df: pl.DataFrame) -> str:
    for col in ("close", "price", "last", "mid"):
        if col in df.columns:
            return col
    raise SimulationDataError(
        f"ThetaData index price response is missing expected price column (found: {df.columns}).",
        status_code=502,
    )


def _derive_put_call_parity_bars(
    chain_df: pl.DataFrame,
    exp_dt: date,
    r: float = 0.045,
) -> pl.DataFrame:
    """Derive continuous underlying OHLC bars from matched option pairs via Put-Call Parity:

        S_pair(t, K) = K * exp(-r * T) + C_mid(t, K) - P_mid(t, K)

    Selects up to 3 nearest-ATM Call/Put pairs (minimum |C - P|) per bar_epoch to minimize
    American early-exercise skew and wide-spread noise, taking median(S_pair) as bar close
    and previous bar close as bar open.
    """
    if chain_df.is_empty():
        return pl.DataFrame(
            schema={
                "bar_epoch": pl.Int64,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
            }
        )

    cols = set(chain_df.columns)
    if "mid" in cols and "bid" in cols and "ask" in cols:
        base = chain_df.with_columns(
            pl.when(pl.col("mid").cast(pl.Float64) > 0.0)
            .then(pl.col("mid").cast(pl.Float64))
            .otherwise(0.5 * (pl.col("bid").cast(pl.Float64) + pl.col("ask").cast(pl.Float64)))
            .alias("_mid"),
            pl.col("bid").cast(pl.Float64).fill_nan(0.0).fill_null(0.0).alias("_bid"),
            pl.col("ask").cast(pl.Float64).fill_nan(0.0).fill_null(0.0).alias("_ask"),
        )
    elif "bid" in cols and "ask" in cols:
        base = chain_df.with_columns(
            (0.5 * (pl.col("bid").cast(pl.Float64) + pl.col("ask").cast(pl.Float64))).alias("_mid"),
            pl.col("bid").cast(pl.Float64).fill_nan(0.0).fill_null(0.0).alias("_bid"),
            pl.col("ask").cast(pl.Float64).fill_nan(0.0).fill_null(0.0).alias("_ask"),
        )
    elif "mid" in cols:
        base = chain_df.with_columns(
            pl.col("mid").cast(pl.Float64).fill_nan(0.0).fill_null(0.0).alias("_mid"),
            pl.col("mid").cast(pl.Float64).fill_nan(0.0).fill_null(0.0).alias("_bid"),
            pl.col("mid").cast(pl.Float64).fill_nan(0.0).fill_null(0.0).alias("_ask"),
        )
    else:
        return pl.DataFrame(
            schema={
                "bar_epoch": pl.Int64,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
            }
        )

    base = base.with_columns(
        pl.col("bar_epoch").cast(pl.Int64),
        pl.col("strike").cast(pl.Float64),
        pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("_right"),
    )

    liquid = base.filter(
        (pl.col("_bid") > 0.0)
        & (pl.col("_ask") >= pl.col("_bid"))
        & (pl.col("_mid") > 0.0)
        & (((pl.col("_ask") - pl.col("_bid")) / pl.col("_mid")) <= 0.25)
    )
    if liquid.is_empty():
        liquid = base.filter(pl.col("_mid").is_finite() & (pl.col("_mid") > 0.0))
    if liquid.is_empty():
        return pl.DataFrame(
            schema={
                "bar_epoch": pl.Int64,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
            }
        )

    calls = (
        liquid.filter(pl.col("_right") == "C")
        .group_by(["bar_epoch", "strike"])
        .agg(pl.col("_mid").last().alias("call_mid"))
    )
    puts = (
        liquid.filter(pl.col("_right") == "P")
        .group_by(["bar_epoch", "strike"])
        .agg(pl.col("_mid").last().alias("put_mid"))
    )

    pairs = calls.join(puts, on=["bar_epoch", "strike"], how="inner")
    if pairs.is_empty():
        return pl.DataFrame(
            schema={
                "bar_epoch": pl.Int64,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
            }
        )

    close_et = datetime(exp_dt.year, exp_dt.month, exp_dt.day, 16, 0, 0, tzinfo=EASTERN_TZ)
    close_epoch = int(close_et.astimezone(timezone.utc).timestamp())

    ranked = (
        pairs.with_columns(
            (
                (pl.lit(close_epoch) - pl.col("bar_epoch"))
                .cast(pl.Float64)
                .clip(lower_bound=60.0)
                / (365.0 * 86400.0)
            ).alias("_t_yr"),
            (pl.col("call_mid") - pl.col("put_mid")).abs().alias("_atm_gap"),
        )
        .with_columns(
            (pl.col("strike") * (-r * pl.col("_t_yr")).exp() + pl.col("call_mid") - pl.col("put_mid")).alias(
                "_s_pair"
            )
        )
        .filter(pl.col("_s_pair").is_finite() & (pl.col("_s_pair") > 0.0))
        .sort(["bar_epoch", "_atm_gap"])
    )

    if ranked.is_empty():
        return pl.DataFrame(
            schema={
                "bar_epoch": pl.Int64,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
            }
        )

    return (
        ranked.group_by("bar_epoch", maintain_order=True)
        .head(3)
        .group_by("bar_epoch")
        .agg(
            pl.col("_s_pair").median().round(2).alias("close"),
            pl.col("_s_pair").max().round(2).alias("_p_max"),
            pl.col("_s_pair").min().round(2).alias("_p_min"),
        )
        .sort("bar_epoch")
        .with_columns(pl.col("close").shift(1).fill_null(pl.col("close")).alias("open"))
        .select(
            pl.col("bar_epoch"),
            pl.col("open"),
            pl.max_horizontal("open", "close", "_p_max").alias("high"),
            pl.min_horizontal("open", "close", "_p_min").alias("low"),
            pl.col("close"),
        )
    )


def _derive_spot_by_epoch_from_parity(
    df: pl.DataFrame,
    exp_dt: date,
    r: float = 0.045,
) -> dict[int, float]:
    bars = _derive_put_call_parity_bars(df, exp_dt, r=r)
    if bars.is_empty():
        return {}
    return {
        int(row["bar_epoch"]): float(row["close"])
        for row in bars.select(["bar_epoch", "close"]).iter_rows(named=True)
    }


class ThetaDataHistoricalLoader:
    """Strictly ThetaData v3 historical Polars data loader (zero pandas, zero synthetic fallback)."""

    def __init__(
        self,
        settings: Settings,
        client_factory: Optional[Callable[[], Any]] = None,
        cache_size: int = 3,
    ) -> None:
        self._settings = settings
        self._client_factory = client_factory
        self._cache_size = cache_size
        self._cache: OrderedDict[tuple[str, str, str], HistoricalDayDataset] = OrderedDict()
        self._cache_dir = settings.resolved_cache_dir
        # Remember highest permitted ThetaData Greeks tier so denied endpoints are not retried
        self._greeks_tier: str = "all"
        self._contract_quote_cache: dict[tuple[str, str, str, float, str], dict[int, float]] = {}

    def _cache_entry_dir(self, ticker: str, sim_date: date, interval: ReplayInterval) -> Path:
        return self._cache_dir / f"{ticker}_{sim_date.isoformat()}_{interval}"

    @staticmethod
    def _should_persist_to_disk(sim_date: date) -> bool:
        now_et = datetime.now(EASTERN_TZ)
        if sim_date < now_et.date():
            return True
        if sim_date == now_et.date():
            return now_et.time() >= time(16, 15, 0)
        return False

    @staticmethod
    def _reprice_chain_delta_gamma(base_chain: pl.DataFrame, delta_spot: float) -> pl.DataFrame:
        """Reprice 1m base option quotes and deltas intrabar across a sub-minute spot delta via Delta-Gamma Taylor approximation."""
        if abs(delta_spot) < 0.01 or base_chain.is_empty():
            return base_chain
        return (
            base_chain.with_columns(
                (pl.col("mid") + pl.col("delta") * delta_spot + 0.5 * pl.col("gamma") * (delta_spot * delta_spot))
                .clip(lower_bound=0.05)
                .alias("_new_mid"),
                (pl.col("ask") - pl.col("bid")).clip(lower_bound=0.05).alias("_spr"),
                pl.when(pl.col("right") == "C")
                .then((pl.col("delta") + pl.col("gamma") * delta_spot).clip(0.001, 0.999))
                .otherwise((pl.col("delta") + pl.col("gamma") * delta_spot).clip(-0.999, -0.001))
                .alias("delta"),
            )
            .with_columns(
                pl.col("_new_mid").round(2).alias("mid"),
                (pl.col("_new_mid") - 0.5 * pl.col("_spr")).clip(lower_bound=0.05).round(2).alias("bid"),
                (pl.col("_new_mid") + 0.5 * pl.col("_spr")).clip(lower_bound=0.05).round(2).alias("ask"),
            )
            .drop(["_new_mid", "_spr"])
        )

    @classmethod
    def _build_dataset_from_frames(
        cls,
        ticker: str,
        sim_date: date,
        interval: ReplayInterval,
        timeline: pl.DataFrame,
        all_chains: pl.DataFrame,
    ) -> HistoricalDayDataset:
        bucket_sec = _INTERVAL_SECONDS.get(interval, 60)
        is_sub_minute = bucket_sec < 60
        chains_by_epoch: dict[int, pl.DataFrame] = {}
        if not all_chains.is_empty():
            for part in all_chains.partition_by("bar_epoch", as_dict=False):
                epoch_key = int(part.select(pl.col("bar_epoch").first()).item())
                bucket_key = (epoch_key // 60) * 60 if is_sub_minute else epoch_key
                chains_by_epoch[bucket_key] = part.select(list(CHAIN_SCHEMA.keys()))

        timeline_rows = list(timeline.iter_rows(named=True))
        vix_by_epoch: dict[int, tuple[float, float]] = {
            int(r["bar_epoch"]): (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2))
            for r in timeline_rows
        }
        # ThetaData 1m/5m OHLC rows are stamped at bar START while option quotes/VIX are point-in-time.
        # Pair each completed OHLC bar [T, T+bucket_sec) with the chain/VIX at bar CLOSE (T+bucket_sec)
        # whenever consecutive bars exist, eliminating 60s/300s look-ahead bias in backtests & replay.
        has_close_aligned_chains = (
            (not is_sub_minute)
            and bool(chains_by_epoch)
            and any((int(r["bar_epoch"]) + bucket_sec) in chains_by_epoch for r in timeline_rows)
        )
        max_chain_epoch = max(chains_by_epoch) if chains_by_epoch else None

        empty_chain = pl.DataFrame(schema=CHAIN_SCHEMA)
        bars: list[HistoricalBarSlice] = []
        last_chain = empty_chain
        min_open_spot: dict[int, float] = {}

        for row in timeline_rows:
            epoch = int(row["bar_epoch"])
            candle = CandleBar(
                time=epoch,
                open=round(float(row["open"]), 2),
                high=round(float(row["high"]), 2),
                low=round(float(row["low"]), 2),
                close=round(float(row["close"]), 2),
            )
            if is_sub_minute:
                min_epoch = (epoch // 60) * 60
                if min_epoch not in min_open_spot:
                    min_open_spot[min_epoch] = candle.open
                base_chain = chains_by_epoch.get(min_epoch, last_chain)
                if not base_chain.is_empty():
                    last_chain = base_chain
                chain_slice = cls._reprice_chain_delta_gamma(
                    base_chain, candle.open - min_open_spot[min_epoch]
                )
                slice_epoch = epoch
                vix_val = round(float(row["vix"]), 2)
                vix1d_val = round(float(row["vix1d"]), 2)
            elif has_close_aligned_chains:
                close_epoch = epoch + bucket_sec
                if max_chain_epoch is not None and close_epoch > max_chain_epoch:
                    continue
                chain_slice = chains_by_epoch.get(close_epoch, last_chain)
                if not chain_slice.is_empty():
                    last_chain = chain_slice
                vix_val, vix1d_val = vix_by_epoch.get(
                    close_epoch,
                    (round(float(row["vix"]), 2), round(float(row["vix1d"]), 2)),
                )
                slice_epoch = close_epoch
            else:
                chain_slice = chains_by_epoch.get(epoch, last_chain)
                if not chain_slice.is_empty():
                    last_chain = chain_slice
                vix_val = round(float(row["vix"]), 2)
                vix1d_val = round(float(row["vix1d"]), 2)
                slice_epoch = epoch

            bars.append(
                HistoricalBarSlice(
                    timestamp_utc=datetime.fromtimestamp(slice_epoch, tz=timezone.utc),
                    candle=candle,
                    spot=candle.open if is_sub_minute else candle.close,
                    vix=vix_val,
                    vix1d=vix1d_val,
                    chain=chain_slice,
                )
            )

        return HistoricalDayDataset(
            ticker=ticker,
            sim_date=sim_date,
            interval=interval,
            bars=bars,
        )

    def is_day_cached(self, ticker: str, date_str: str, interval: ReplayInterval) -> bool:
        """Return True when both bars.parquet and chains.parquet exist locally for ticker/date/interval."""
        try:
            t_upper, sim_date = self._validate_inputs(ticker, date_str)
        except SimulationDataError:
            return False
        entry_dir = self._cache_entry_dir(t_upper, sim_date, interval)
        return (entry_dir / "bars.parquet").exists() and (entry_dir / "chains.parquet").exists()

    def _read_disk_cache_sync(
        self,
        ticker: str,
        sim_date: date,
        interval: ReplayInterval,
    ) -> Optional[HistoricalDayDataset]:
        entry_dir = self._cache_entry_dir(ticker, sim_date, interval)
        bars_path = entry_dir / "bars.parquet"
        chains_path = entry_dir / "chains.parquet"
        if not bars_path.exists() or not chains_path.exists():
            return None

        try:
            timeline = pl.read_parquet(bars_path)
            all_chains = pl.read_parquet(chains_path)
            if timeline.is_empty() or all_chains.is_empty():
                return None
            from app.quant_engine import synthesize_vix1d_bars_if_proxy

            timeline = synthesize_vix1d_bars_if_proxy(timeline, all_chains, sim_date.isoformat())
            logger.info(
                "Loaded ThetaData historical cache from disk (%s %s %s)",
                ticker,
                sim_date.isoformat(),
                interval,
            )
            return self._build_dataset_from_frames(ticker, sim_date, interval, timeline, all_chains)
        except Exception as exc:
            logger.warning("Failed to read ThetaData disk cache at %s: %s", entry_dir, exc)
            return None

    def _write_disk_cache_sync(
        self,
        ticker: str,
        sim_date: date,
        interval: ReplayInterval,
        timeline: pl.DataFrame,
        all_chains: pl.DataFrame,
    ) -> None:
        entry_dir = self._cache_entry_dir(ticker, sim_date, interval)
        entry_dir.mkdir(parents=True, exist_ok=True)

        bars_cols = ["bar_epoch", "open", "high", "low", "close", "vix", "vix1d"]
        chain_cols = ["bar_epoch", *list(CHAIN_SCHEMA.keys())]

        pid = os.getpid()
        tid = threading.get_ident()
        bars_tmp = entry_dir / f"bars.{pid}.{tid}.parquet.tmp"
        chains_tmp = entry_dir / f"chains.{pid}.{tid}.parquet.tmp"
        bars_final = entry_dir / "bars.parquet"
        chains_final = entry_dir / "chains.parquet"

        try:
            timeline.select(bars_cols).write_parquet(bars_tmp)
            all_chains.select(chain_cols).write_parquet(chains_tmp)
            os.replace(bars_tmp, bars_final)
            os.replace(chains_tmp, chains_final)
        finally:
            for tmp_f in (bars_tmp, chains_tmp):
                if tmp_f.exists():
                    try:
                        tmp_f.unlink()
                    except OSError:
                        pass
        logger.info(
            "Saved ThetaData historical data to local Parquet cache (%s)",
            entry_dir,
        )

    @staticmethod
    def _is_no_data_error(exc: Exception) -> bool:
        return is_thetadata_no_data_error(exc)

    @staticmethod
    def _is_permission_denied(exc: Exception) -> bool:
        msg = str(exc).upper()
        return "PERMISSION_DENIED" in msg or "403" in msg or "SUBSCRIPTION" in msg

    def _resolve_candidate_expirations(
        self,
        client: Any,
        option_roots: tuple[str, ...],
        sim_date: date,
    ) -> list[date]:
        return resolve_candidate_expirations(
            client=client,
            option_roots=option_roots,
            base_date=sim_date,
            next_weekday_fn=_next_trading_day,
            fallback_count=6,
        )

    def _fetch_expiration_greeks_tier_aware(
        self,
        client: Any,
        root: str,
        exp_dt: date,
        sim_date: date,
        interval: ReplayInterval,
        bucket_sec: int,
        spot_by_epoch: dict[int, float],
        strike_range: int = 30,
    ) -> Optional[pl.DataFrame]:
        """Fetch historical option Greeks adapting automatically to Pro / Standard / Value / Quote tiers."""
        tiers = ["all", "first_and_second", "first_plus_bs", "quote_plus_bs"]
        start_idx = tiers.index(self._greeks_tier) if self._greeks_tier in tiers else 0
        last_perm_err: Optional[Exception] = None

        for tier in tiers[start_idx:]:
            try:
                if tier == "all":
                    raw = client.option_history_greeks_all(
                        symbol=root,
                        expiration=exp_dt,
                        interval=interval,
                        date=sim_date,
                        strike="*",
                        right="both",
                        start_time="09:30:00",
                        end_time="16:00:00",
                        strike_range=strike_range,
                    )
                    if raw is None or raw.is_empty():
                        return None
                    self._greeks_tier = "all"
                    return raw

                if tier == "first_and_second":
                    first_df = client.option_history_greeks_first_order(
                        symbol=root,
                        expiration=exp_dt,
                        interval=interval,
                        date=sim_date,
                        strike="*",
                        right="both",
                        start_time="09:30:00",
                        end_time="16:00:00",
                        strike_range=strike_range,
                    )
                    if first_df is None or first_df.is_empty():
                        return None
                    second_df = client.option_history_greeks_second_order(
                        symbol=root,
                        expiration=exp_dt,
                        interval=interval,
                        date=sim_date,
                        strike="*",
                        right="both",
                        start_time="09:30:00",
                        end_time="16:00:00",
                        strike_range=strike_range,
                    )
                    self._greeks_tier = "first_and_second"
                    if second_df is None or second_df.is_empty() or "gamma" not in second_df.columns:
                        return first_df

                    f_norm = _normalize_timestamp_column(first_df, sim_date).with_columns(
                        ((pl.col("bar_epoch") // bucket_sec) * bucket_sec).alias("bar_epoch"),
                        pl.col("strike").cast(pl.Float64),
                        pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right"),
                    )
                    s_norm = (
                        _normalize_timestamp_column(second_df, sim_date)
                        .with_columns(
                            ((pl.col("bar_epoch") // bucket_sec) * bucket_sec).alias("bar_epoch"),
                            pl.col("strike").cast(pl.Float64),
                            pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right"),
                            pl.col("gamma").cast(pl.Float64),
                        )
                        .group_by(["bar_epoch", "strike", "right"])
                        .agg(pl.col("gamma").last())
                    )
                    return f_norm.join(s_norm, on=["bar_epoch", "strike", "right"], how="left").with_columns(
                        pl.col("gamma").fill_null(0.0)
                    )

                if tier == "first_plus_bs":
                    first_df = client.option_history_greeks_first_order(
                        symbol=root,
                        expiration=exp_dt,
                        interval=interval,
                        date=sim_date,
                        strike="*",
                        right="both",
                        start_time="09:30:00",
                        end_time="16:00:00",
                        strike_range=strike_range,
                    )
                    if first_df is None or first_df.is_empty():
                        return None
                    self._greeks_tier = "first_plus_bs"
                    logger.info(
                        "ThetaData tier fallback: using option_history_greeks_first_order + Black-Scholes gamma"
                    )
                    f_norm = _normalize_timestamp_column(first_df, sim_date).with_columns(
                        ((pl.col("bar_epoch") // bucket_sec) * bucket_sec).alias("bar_epoch"),
                        pl.col("strike").cast(pl.Float64),
                    )
                    local_spots: dict[int, float] = {}
                    if not spot_by_epoch and "bid" in f_norm.columns and "ask" in f_norm.columns:
                        local_spots = _derive_spot_by_epoch_from_parity(f_norm, exp_dt)
                    iv_col = "implied_vol" if "implied_vol" in f_norm.columns else ("iv" if "iv" in f_norm.columns else None)
                    ep_list = f_norm.get_column("bar_epoch").to_list()
                    strike_list = f_norm.get_column("strike").to_list()
                    upx_list = (
                        f_norm.get_column("underlying_price").to_list()
                        if "underlying_price" in f_norm.columns
                        else [None] * len(ep_list)
                    )
                    iv_list = (
                        f_norm.get_column(iv_col).to_list()
                        if iv_col is not None
                        else [None] * len(ep_list)
                    )
                    gammas: list[float] = []
                    for ep_raw, strike_raw, upx_raw, iv_raw in zip(ep_list, strike_list, upx_list, iv_list):
                        ep = int(ep_raw)
                        spot_val = (
                            float(upx_raw or 0.0)
                            or spot_by_epoch.get(ep, 0.0)
                            or local_spots.get(ep, 0.0)
                        )
                        iv_val = float(iv_raw) if iv_raw is not None else 0.15
                        t_yr = time_to_expiry_years(ep, exp_dt)
                        gammas.append(round(bs_gamma_from_iv(spot_val, float(strike_raw), t_yr, iv_val), 6))
                    return f_norm.with_columns(pl.Series("gamma", gammas, dtype=pl.Float64))

                if tier == "quote_plus_bs":
                    quote_df = client.option_history_quote(
                        symbol=root,
                        expiration=exp_dt,
                        interval=interval,
                        date=sim_date,
                        strike="*",
                        right="both",
                        start_time="09:30:00",
                        end_time="16:00:00",
                        strike_range=strike_range,
                    )
                    if quote_df is None or quote_df.is_empty():
                        return None
                    self._greeks_tier = "quote_plus_bs"
                    logger.info(
                        "ThetaData tier fallback: using option_history_quote + deterministic Black-Scholes Greeks"
                    )
                    q_norm = _normalize_timestamp_column(quote_df, sim_date).with_columns(
                        ((pl.col("bar_epoch") // bucket_sec) * bucket_sec).alias("bar_epoch"),
                        pl.col("strike").cast(pl.Float64),
                        pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right"),
                        pl.col("bid").cast(pl.Float64),
                        pl.col("ask").cast(pl.Float64),
                    )
                    local_spots_q: dict[int, float] = (
                        {} if spot_by_epoch else _derive_spot_by_epoch_from_parity(q_norm, exp_dt)
                    )
                    ivs: list[float] = []
                    deltas: list[float] = []
                    gammas_q: list[float] = []
                    ep_list = q_norm.get_column("bar_epoch").to_list()
                    strike_list = q_norm.get_column("strike").to_list()
                    right_list = q_norm.get_column("right").to_list()
                    bid_list = q_norm.get_column("bid").to_list()
                    ask_list = q_norm.get_column("ask").to_list()
                    for ep_raw, strike_raw, right_raw, bid_raw, ask_raw in zip(
                        ep_list, strike_list, right_list, bid_list, ask_list
                    ):
                        ep = int(ep_raw)
                        spot_val = spot_by_epoch.get(ep, 0.0) or local_spots_q.get(ep, 0.0)
                        mid_px = 0.5 * (float(bid_raw) + float(ask_raw))
                        t_yr = time_to_expiry_years(ep, exp_dt)
                        iv_v, d_v, g_v = bs_implied_vol_and_greeks(
                            mid_px, spot_val, float(strike_raw), t_yr, str(right_raw)
                        )
                        ivs.append(round(iv_v, 4))
                        deltas.append(round(d_v, 4))
                        gammas_q.append(round(g_v, 6))
                    return q_norm.with_columns(
                        pl.Series("implied_vol", ivs, dtype=pl.Float64),
                        pl.Series("delta", deltas, dtype=pl.Float64),
                        pl.Series("gamma", gammas_q, dtype=pl.Float64),
                    )
            except Exception as exc:
                if self._is_no_data_error(exc):
                    logger.info(
                        "ThetaData returned no option Greeks data for %s exp %s on %s",
                        root,
                        exp_dt.isoformat(),
                        sim_date.isoformat(),
                    )
                    return None
                if self._is_permission_denied(exc):
                    last_perm_err = exc
                    logger.info("ThetaData tier '%s' denied for %s (%s); trying next tier", tier, root, exp_dt)
                    continue
                raise

        if last_perm_err is not None:
            raise SimulationDataError(
                f"ThetaData denied access (PERMISSION_DENIED) to historical options data for {root} "
                f"on {sim_date.isoformat()} across Greeks and Quote endpoints. Verify your ThetaData Options "
                "subscription tier covers historical options quotes/Greeks for this date.",
                status_code=403,
            ) from last_perm_err
        return None

    def _create_client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory()
        return get_shared_theta_client(self._settings.thetadata_api_key)

    def _validate_inputs(self, ticker: str, date_str: str) -> tuple[str, date]:
        t_upper = ticker.strip().upper()
        if not TICKER_PATTERN.fullmatch(t_upper):
            raise SimulationDataError(
                f"Invalid ticker symbol '{ticker}'. Enter a valid equity, ETF, or index ticker (e.g. SPX, SPY, TSLA, QQQ).",
                status_code=400,
            )

        try:
            sim_date = date.fromisoformat(date_str)
        except ValueError as exc:
            raise SimulationDataError(
                f"Invalid date '{date_str}'. Expected YYYY-MM-DD format.",
                status_code=400,
            ) from exc

        if sim_date.weekday() >= 5:
            raise SimulationDataError(
                f"{date_str} falls on a weekend. Select a weekday market session (Mon–Fri).",
                status_code=400,
            )

        today_et = datetime.now(EASTERN_TZ).date()
        if sim_date > today_et:
            raise SimulationDataError(
                f"{date_str} is in the future. Select a historical trading date on or before {today_et.isoformat()}.",
                status_code=400,
            )

        return t_upper, sim_date

    def _fetch_sync(self, ticker: str, sim_date: date, interval: ReplayInterval) -> HistoricalDayDataset:
        for attempt in range(2):
            try:
                client = self._create_client()
            except Exception as exc:
                raise SimulationDataError(
                    f"Failed to initialize ThetaData client: {exc}",
                    status_code=502,
                ) from exc
            try:
                return self._fetch_sync_with_client(client, ticker, sim_date, interval)
            except Exception as exc:
                is_session_err = is_thetadata_session_error(exc) or (
                    exc.__cause__ is not None and is_thetadata_session_error(exc.__cause__)
                )
                if is_session_err:
                    if self._client_factory is None:
                        reset_shared_theta_client(expected_client=client)
                        if attempt == 0:
                            logger.warning(
                                "ThetaData historical session invalidated; resetting shared client and retrying"
                            )
                            continue
                raise

        raise RuntimeError("Unreachable fetch retry exit")

    def _fetch_sync_with_client(
        self,
        client: Any,
        ticker: str,
        sim_date: date,
        interval: ReplayInterval,
    ) -> HistoricalDayDataset:

        bucket_sec = _INTERVAL_SECONDS.get(interval, 60)
        is_sub_minute = bucket_sec < 60
        chain_interval: ReplayInterval = "1m" if is_sub_minute else interval
        chain_bucket_sec = 60 if is_sub_minute else bucket_sec
        strike_range = 30

        # 1. Underlying historical bars/ticks (09:30 - 16:00 ET)
        #    Sub-minute replay prefers index_history_ohlc(5s/15s) to preserve real intrabar high/low extremes,
        #    falling back to index_history_price if OHLC is unavailable.
        ohlc_raw: Optional[pl.DataFrame] = None
        ohlc_df: Optional[pl.DataFrame] = None
        if ticker in INDEX_TICKERS:
            ohlc_exc: Optional[Exception] = None
            try:
                ohlc_raw = client.index_history_ohlc(
                    symbol=ticker,
                    start_date=sim_date,
                    end_date=sim_date,
                    interval=interval,
                    start_time="09:30:00",
                    end_time="16:00:00",
                )
            except Exception as exc:
                ohlc_exc = exc
                ohlc_raw = None

            if (ohlc_raw is None or ohlc_raw.is_empty()) and is_sub_minute:
                try:
                    price_raw = client.index_history_price(
                        symbol=ticker,
                        interval=interval,
                        date=sim_date,
                        start_time="09:30:00",
                        end_time="16:00:00",
                    )
                    if price_raw is not None and not price_raw.is_empty():
                        pcol = _extract_price_column(price_raw)
                        ohlc_df = (
                            _normalize_timestamp_column(price_raw, sim_date)
                            .select(
                                ((pl.col("bar_epoch") // bucket_sec) * bucket_sec).alias("bar_epoch"),
                                pl.col(pcol).cast(pl.Float64).fill_nan(None).alias("_px"),
                            )
                            .filter(pl.col("_px").is_finite() & (pl.col("_px") > 0.0))
                            .group_by("bar_epoch")
                            .agg(pl.col("_px").last())
                            .sort("bar_epoch")
                            .select(
                                pl.col("bar_epoch"),
                                pl.col("_px").alias("open"),
                                pl.col("_px").alias("high"),
                                pl.col("_px").alias("low"),
                                pl.col("_px").alias("close"),
                            )
                        )
                        if ohlc_df.is_empty():
                            ohlc_df = None
                except Exception as price_exc:
                    if is_thetadata_session_error(price_exc):
                        raise
                    logger.info(
                        "index_history_price(%s, %s) fallback unavailable on %s (%s)",
                        ticker,
                        interval,
                        sim_date.isoformat(),
                        price_exc,
                    )
                    ohlc_df = None

            if ohlc_df is None and (ohlc_raw is None or ohlc_raw.is_empty()):
                if ohlc_exc is not None:
                    if self._is_no_data_error(ohlc_exc):
                        raise SimulationDataError(
                            f"No ThetaData historical {ticker} price bars found for {sim_date.isoformat()}. "
                            "The date may be a market holiday or outside your ThetaData subscription tier.",
                            status_code=400,
                        ) from ohlc_exc
                    if self._is_permission_denied(ohlc_exc):
                        raise SimulationDataError(
                            f"ThetaData denied access (PERMISSION_DENIED) to historical {ticker} OHLC bars on "
                            f"{sim_date.isoformat()}. Verify your ThetaData Index subscription tier covers {ticker}.",
                            status_code=403,
                        ) from ohlc_exc
                    raise SimulationDataError(
                        f"ThetaData failed to fetch historical {ticker} OHLC for {sim_date.isoformat()}: {ohlc_exc}",
                        status_code=502,
                    ) from ohlc_exc
                raise SimulationDataError(
                    f"No ThetaData historical {ticker} price bars found for {sim_date.isoformat()}. "
                    "The date may be a market holiday or outside your ThetaData subscription tier.",
                    status_code=400,
                )
        else:
            try:
                ohlc_raw = client.stock_history_ohlc(
                    symbol=ticker,
                    date=sim_date,
                    interval=interval,
                    start_time="09:30:00",
                    end_time="16:00:00",
                )
            except Exception as exc:
                if is_thetadata_session_error(exc):
                    raise
                logger.info(
                    "stock_history_ohlc unavailable for %s on %s (%s); will derive price via Put-Call Parity",
                    ticker,
                    sim_date.isoformat(),
                    exc,
                )
                ohlc_raw = None

        if ohlc_df is None and ohlc_raw is not None and not ohlc_raw.is_empty():
            ohlc_df = (
                _normalize_timestamp_column(ohlc_raw, sim_date)
                .with_columns(
                    ((pl.col("bar_epoch") // bucket_sec) * bucket_sec).alias("bar_epoch"),
                    pl.col("open").cast(pl.Float64).fill_nan(None),
                    pl.col("high").cast(pl.Float64).fill_nan(None),
                    pl.col("low").cast(pl.Float64).fill_nan(None),
                    pl.col("close").cast(pl.Float64).fill_nan(None),
                )
                .filter(pl.col("close").is_finite() & (pl.col("close") > 0.0))
                .group_by("bar_epoch")
                .agg(
                    pl.col("open").drop_nulls().first().alias("open"),
                    pl.col("high").drop_nulls().max().alias("high"),
                    pl.col("low").drop_nulls().min().alias("low"),
                    pl.col("close").drop_nulls().last().alias("close"),
                )
                .with_columns(
                    pl.col("open").fill_null(pl.col("close")),
                    pl.col("high").fill_null(pl.col("close")),
                    pl.col("low").fill_null(pl.col("close")),
                )
                .filter(pl.col("close").is_finite() & (pl.col("close") > 0.0))
                .sort("bar_epoch")
            )
            if ohlc_df.is_empty():
                ohlc_df = None

        if ohlc_df is None and ticker in INDEX_TICKERS:
            raise SimulationDataError(
                f"ThetaData returned zero valid OHLC bars for {ticker} on {sim_date.isoformat()}.",
                status_code=400,
            )

        # 2. VIX & VIX1D intraday historical prices (with NaN filtering & OHLC fallback)
        def _load_index_series(sym: str, col_alias: str) -> pl.DataFrame:
            raw: Optional[pl.DataFrame] = None
            try:
                raw = client.index_history_price(
                    symbol=sym,
                    interval=interval,
                    date=sim_date,
                    start_time="09:30:00",
                    end_time="16:00:00",
                )
            except Exception as exc:
                if is_thetadata_session_error(exc):
                    raise
                logger.warning("index_history_price(%s) failed for %s: %s", sym, sim_date, exc)

            def _clean(df: Optional[pl.DataFrame]) -> pl.DataFrame:
                if df is None or df.is_empty():
                    return pl.DataFrame(schema={"bar_epoch": pl.Int64, col_alias: pl.Float64})
                pcol = _extract_price_column(df)
                return (
                    _normalize_timestamp_column(df, sim_date)
                    .select(
                        ((pl.col("bar_epoch") // bucket_sec) * bucket_sec).alias("bar_epoch"),
                        pl.col(pcol).cast(pl.Float64).fill_nan(None).alias(col_alias),
                    )
                    .filter(pl.col(col_alias).is_finite() & (pl.col(col_alias) > 0.0))
                    .group_by("bar_epoch")
                    .agg(pl.col(col_alias).last())
                    .sort("bar_epoch")
                )

            cleaned = _clean(raw)
            if not cleaned.is_empty():
                return cleaned

            # Secondary fallback: ThetaData index_history_ohlc (handles dates where price endpoint returns NaN/empty)
            try:
                ohlc_idx = client.index_history_ohlc(
                    symbol=sym,
                    start_date=sim_date,
                    end_date=sim_date,
                    interval=interval,
                    start_time="09:30:00",
                    end_time="16:00:00",
                )
                return _clean(ohlc_idx)
            except Exception:
                return cleaned

        vix_df = _load_index_series("VIX", "vix")
        vix1d_df = _load_index_series("VIX1D", "vix1d")

        if vix_df.is_empty():
            raise SimulationDataError(
                f"ThetaData did not return finite historical VIX data for {sim_date.isoformat()}. "
                "Verify your ThetaData subscription includes Index history (VIX).",
                status_code=400,
            )

        # 3. Historical Option Greeks + NBBO Quotes + Open Interest (always 1m for sub-minute hybrid repricing)
        all_chains: Optional[pl.DataFrame] = None
        if is_sub_minute:
            cached_1m_chains = self._cache_entry_dir(ticker, sim_date, "1m") / "chains.parquet"
            if cached_1m_chains.exists():
                try:
                    cached_df = pl.read_parquet(cached_1m_chains)
                    if not cached_df.is_empty():
                        logger.info(
                            "Reusing local 1m chains cache for sub-minute hybrid replay (%s %s %s)",
                            ticker,
                            sim_date.isoformat(),
                            interval,
                        )
                        all_chains = cached_df
                except Exception as exc:
                    logger.warning("Failed reading 1m chains cache %s: %s", cached_1m_chains, exc)

        if all_chains is None:
            if is_sub_minute and ohlc_df is not None:
                chain_spot_by_epoch: dict[int, float] = {
                    int(r["min_epoch"]): float(r["open"])
                    for r in ohlc_df.with_columns(((pl.col("bar_epoch") // 60) * 60).alias("min_epoch"))
                    .group_by("min_epoch")
                    .agg(pl.col("open").first())
                    .iter_rows(named=True)
                }
            elif ohlc_df is not None:
                chain_spot_by_epoch = {
                    int(r["bar_epoch"]): float(r["close"])
                    for r in ohlc_df.select(["bar_epoch", "close"]).iter_rows(named=True)
                }
            else:
                chain_spot_by_epoch = {}

            option_roots = INDEX_OPTION_ROOTS.get(ticker, (ticker,))
            candidate_expirations = self._resolve_candidate_expirations(client, option_roots, sim_date)
            chain_frames: list[pl.DataFrame] = []
            loaded_expirations = 0

            for exp_dt in candidate_expirations:
                exp_str = exp_dt.isoformat()
                greeks_raw: Optional[pl.DataFrame] = None
                used_root = option_roots[0]

                for root in option_roots:
                    try:
                        candidate = self._fetch_expiration_greeks_tier_aware(
                            client=client,
                            root=root,
                            exp_dt=exp_dt,
                            sim_date=sim_date,
                            interval=chain_interval,
                            bucket_sec=chain_bucket_sec,
                            spot_by_epoch=chain_spot_by_epoch,
                            strike_range=strike_range,
                        )
                        if candidate is not None and not candidate.is_empty():
                            greeks_raw = candidate
                            used_root = root
                            break
                    except SimulationDataError:
                        if root == option_roots[-1]:
                            raise
                    except Exception as exc:
                        if self._is_no_data_error(exc):
                            logger.info(
                                "ThetaData returned no historical Greeks for %s exp %s on %s; skipping root",
                                root,
                                exp_str,
                                sim_date.isoformat(),
                            )
                            continue
                        if root == option_roots[-1]:
                            raise SimulationDataError(
                                f"ThetaData failed to fetch historical option Greeks for {root} exp {exp_str} "
                                f"on {sim_date.isoformat()}: {exc}",
                                status_code=502,
                            ) from exc

                if greeks_raw is None or greeks_raw.is_empty():
                    continue

                if "bar_epoch" not in greeks_raw.columns:
                    g_base = _normalize_timestamp_column(greeks_raw, sim_date).with_columns(
                        ((pl.col("bar_epoch") // chain_bucket_sec) * chain_bucket_sec).alias("bar_epoch")
                    )
                else:
                    g_base = greeks_raw

                g_norm = g_base.with_columns(
                    pl.lit(exp_str).alias("expiration"),
                    pl.col("strike").cast(pl.Float64),
                    pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right"),
                    pl.col("delta").cast(pl.Float64),
                    pl.col("gamma").cast(pl.Float64),
                    (
                        pl.col("implied_vol").cast(pl.Float64)
                        if "implied_vol" in g_base.columns
                        else (
                            pl.col("iv").cast(pl.Float64)
                            if "iv" in g_base.columns
                            else pl.lit(0.15)
                        )
                    ).alias("iv"),
                )

                # Join historical quotes if bid/ask not already included in Greeks frame
                if "bid" in g_norm.columns and "ask" in g_norm.columns:
                    g_with_quotes = g_norm.with_columns(
                        pl.col("bid").cast(pl.Float64),
                        pl.col("ask").cast(pl.Float64),
                    )
                else:
                    try:
                        quotes_raw: Optional[pl.DataFrame] = client.option_history_quote(
                            symbol=used_root,
                            expiration=exp_dt,
                            interval=chain_interval,
                            date=sim_date,
                            strike="*",
                            right="both",
                            start_time="09:30:00",
                            end_time="16:00:00",
                            strike_range=strike_range,
                        )
                    except Exception as exc:
                        if self._is_no_data_error(exc):
                            quotes_raw = None
                        else:
                            raise SimulationDataError(
                                f"ThetaData failed to fetch historical option quotes for {used_root} exp {exp_str}: {exc}",
                                status_code=502,
                            ) from exc

                    if quotes_raw is None or quotes_raw.is_empty():
                        continue

                    q_norm = (
                        _normalize_timestamp_column(quotes_raw, sim_date)
                        .with_columns(
                            ((pl.col("bar_epoch") // chain_bucket_sec) * chain_bucket_sec).alias("bar_epoch"),
                            pl.col("strike").cast(pl.Float64),
                            pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right"),
                            pl.col("bid").cast(pl.Float64),
                            pl.col("ask").cast(pl.Float64),
                        )
                        .group_by(["bar_epoch", "strike", "right"])
                        .agg(pl.col("bid").last(), pl.col("ask").last())
                    )
                    g_with_quotes = g_norm.join(q_norm, on=["bar_epoch", "strike", "right"], how="inner")

                # Fetch start-of-day Open Interest for GEX calculation
                try:
                    oi_raw: Optional[pl.DataFrame] = client.option_history_open_interest(
                        symbol=used_root,
                        expiration=exp_dt,
                        date=sim_date,
                        strike="*",
                        right="both",
                    )
                except Exception as exc:
                    if self._is_no_data_error(exc):
                        oi_raw = None
                    else:
                        raise SimulationDataError(
                            f"ThetaData failed to fetch historical open interest for {used_root} exp {exp_str}: {exc}",
                            status_code=502,
                        ) from exc

                if oi_raw is not None and not oi_raw.is_empty() and "open_interest" in oi_raw.columns:
                    oi_norm = (
                        oi_raw.select(
                            pl.col("strike").cast(pl.Float64),
                            pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right"),
                            pl.col("open_interest").cast(pl.Float64),
                        )
                        .group_by(["strike", "right"])
                        .agg(pl.col("open_interest").last())
                    )
                    merged = g_with_quotes.join(oi_norm, on=["strike", "right"], how="left").with_columns(
                        pl.col("open_interest").fill_null(0.0)
                    )
                else:
                    merged = g_with_quotes.with_columns(pl.lit(0.0).alias("open_interest"))

                merged = (
                    merged.with_columns(
                        pl.col("bid").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
                        pl.col("ask").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
                        pl.col("delta").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
                        pl.col("gamma").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
                        pl.col("iv").cast(pl.Float64).fill_nan(0.15).fill_null(0.15),
                        pl.col("open_interest").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
                    )
                    .with_columns(((pl.col("bid") + pl.col("ask")) / 2.0).alias("mid"))
                    .group_by(["bar_epoch", "expiration", "strike", "right"])
                    .agg(
                        pl.col("bid").last(),
                        pl.col("ask").last(),
                        pl.col("mid").last(),
                        pl.col("delta").last(),
                        pl.col("gamma").last(),
                        pl.col("iv").last(),
                        pl.col("open_interest").last(),
                    )
                )
                chain_frames.append(merged)
                loaded_expirations += 1
                if loaded_expirations >= 2:
                    break

            if not chain_frames:
                raise SimulationDataError(
                    f"ThetaData returned no 0DTE/1DTE historical option chain Greeks for {ticker} on {sim_date.isoformat()}. "
                    "Verify your ThetaData subscription includes historical Option Greeks.",
                    status_code=400,
                )

            all_chains = pl.concat(chain_frames)

        # Derive synthetic OHLC bars via Put-Call Parity if Stock OHLC was unavailable
        if ohlc_df is None or ohlc_df.is_empty():
            nearest_exp_str = str(all_chains.select(pl.col("expiration").min()).item())
            try:
                nearest_exp_dt = date.fromisoformat(nearest_exp_str)
            except ValueError:
                nearest_exp_dt = sim_date
            ohlc_df = _derive_put_call_parity_bars(
                all_chains.filter(pl.col("expiration") == nearest_exp_str),
                nearest_exp_dt,
            )
            if ohlc_df.is_empty():
                ohlc_df = _derive_put_call_parity_bars(all_chains, nearest_exp_dt)
            if ohlc_df.is_empty():
                raise SimulationDataError(
                    f"Could not derive {ticker} underlying prices via Put-Call Parity on {sim_date.isoformat()} "
                    "(no matched liquid Call/Put strike pairs).",
                    status_code=400,
                )
            logger.info(
                "Derived %d synthetic %s OHLC bars via Put-Call Parity (exp %s)",
                ohlc_df.height,
                ticker,
                nearest_exp_str,
            )

        timeline = ohlc_df.join_asof(vix_df, on="bar_epoch", strategy="nearest").with_columns(
            pl.col("vix").forward_fill().backward_fill()
        )
        if not vix1d_df.is_empty():
            timeline = timeline.join_asof(vix1d_df, on="bar_epoch", strategy="nearest").with_columns(
                pl.col("vix1d").forward_fill().backward_fill()
            )
        else:
            logger.warning(
                "No finite VIX1D ticks returned by ThetaData for %s; defaulting vix1d=vix (conservative).",
                sim_date.isoformat(),
            )
            timeline = timeline.with_columns(pl.col("vix").alias("vix1d"))

        timeline = timeline.with_columns(
            pl.col("vix").fill_nan(None).forward_fill().backward_fill().fill_null(0.0),
            pl.col("vix1d").fill_nan(None).forward_fill().backward_fill().fill_null(pl.col("vix")),
        )
        from app.quant_engine import synthesize_vix1d_bars_if_proxy

        timeline = synthesize_vix1d_bars_if_proxy(timeline, all_chains, sim_date.isoformat())

        dataset = self._build_dataset_from_frames(ticker, sim_date, interval, timeline, all_chains)
        if self._should_persist_to_disk(sim_date):
            try:
                self._write_disk_cache_sync(ticker, sim_date, interval, timeline, all_chains)
            except Exception as exc:
                logger.warning("Failed to persist ThetaData cache to disk: %s", exc)
        return dataset

    async def load_day(self, ticker: str, date_str: str, interval: ReplayInterval) -> HistoricalDayDataset:
        t_upper, sim_date = self._validate_inputs(ticker, date_str)
        cache_key = (t_upper, sim_date.isoformat(), interval)

        # 1. L1 in-memory LRU cache
        if cache_key in self._cache:
            self._cache.move_to_end(cache_key)
            return self._cache[cache_key]

        # 2. L2 persistent local Parquet disk cache (shared by /simulation & /backtest)
        disk_dataset = await asyncio.to_thread(
            self._read_disk_cache_sync, t_upper, sim_date, interval
        )
        if disk_dataset is not None:
            self._cache[cache_key] = disk_dataset
            if len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
            return disk_dataset

        # 3. Cache miss -> strictly require ThetaData API key and fetch
        if not self._settings.thetadata_api_key.strip():
            raise SimulationDataError(
                "THETADATA_API_KEY is not configured in backend/.env. "
                "Historical Simulation strictly requires a valid ThetaData API key.",
                status_code=400,
            )

        dataset = await asyncio.to_thread(self._fetch_sync, t_upper, sim_date, interval)
        self._cache[cache_key] = dataset
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return dataset

    def load_contract_quotes_5s_sync(
        self,
        ticker: str,
        sim_date: date,
        expiration: str,
        strike: float,
        right: str,
    ) -> dict[int, float]:
        """Fetch and disk-cache 5s ThetaData NBBO mid quotes for a single opened option contract."""
        t_upper = ticker.strip().upper()
        exp_str = str(expiration).strip()
        r_norm = right.strip().upper()[:1]
        strike_val = round(float(strike), 2)
        cache_key = (t_upper, sim_date.isoformat(), exp_str, strike_val, r_norm)

        if cache_key in self._contract_quote_cache:
            return self._contract_quote_cache[cache_key]

        strike_label = str(int(strike_val)) if strike_val.is_integer() else f"{strike_val:g}"
        cache_dir = self._cache_entry_dir(t_upper, sim_date, "5s")
        cache_file = cache_dir / f"quote_{exp_str}_{strike_label}_{r_norm}.parquet"
        if cache_file.exists():
            try:
                q_cached = pl.read_parquet(cache_file)
                if not q_cached.is_empty():
                    mapping = {
                        int(r["bar_epoch"]): float(r["mid"])
                        for r in q_cached.select(["bar_epoch", "mid"]).iter_rows(named=True)
                    }
                    self._contract_quote_cache[cache_key] = mapping
                    return mapping
            except Exception as exc:
                logger.warning("Failed reading cached 5s contract quote %s: %s", cache_file, exc)

        if not self._settings.thetadata_api_key.strip():
            return {}

        try:
            exp_dt = date.fromisoformat(exp_str)
            client = self._create_client()
        except Exception as exc:
            logger.debug("Unable to fetch 5s contract quotes for %s %s: %s", t_upper, strike_label, exc)
            return {}

        right_param = "call" if r_norm == "C" else "put"
        option_roots = INDEX_OPTION_ROOTS.get(t_upper, (t_upper,))
        q_norm: Optional[pl.DataFrame] = None

        for root in option_roots:
            try:
                raw = client.option_history_quote(
                    symbol=root,
                    expiration=exp_dt,
                    interval="5s",
                    date=sim_date,
                    strike=strike_label,
                    right=right_param,
                    start_time="09:30:00",
                    end_time="16:00:00",
                )
                if raw is None or raw.is_empty():
                    continue
                q_norm = (
                    _normalize_timestamp_column(raw, sim_date)
                    .with_columns(
                        ((pl.col("bar_epoch") // 5) * 5).alias("bar_epoch"),
                        pl.col("bid").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
                        pl.col("ask").cast(pl.Float64).fill_nan(0.0).fill_null(0.0),
                    )
                    .filter((pl.col("ask") >= pl.col("bid")) & ((pl.col("bid") > 0.0) | (pl.col("ask") > 0.0)))
                    .with_columns(((pl.col("bid") + pl.col("ask")) / 2.0).round(2).alias("mid"))
                    .group_by("bar_epoch")
                    .agg(pl.col("mid").last())
                    .sort("bar_epoch")
                )
                if not q_norm.is_empty():
                    break
            except Exception as exc:
                if is_thetadata_session_error(exc):
                    if self._client_factory is None:
                        reset_shared_theta_client(expected_client=client)
                    break
                logger.debug("option_history_quote(5s, %s %s%s) error: %s", root, strike_label, r_norm, exc)

        if q_norm is None or q_norm.is_empty():
            self._contract_quote_cache[cache_key] = {}
            return {}

        if self._should_persist_to_disk(sim_date):
            try:
                cache_dir.mkdir(parents=True, exist_ok=True)
                tmp_path = cache_file.with_suffix(".parquet.tmp")
                q_norm.select(["bar_epoch", "mid"]).write_parquet(tmp_path)
                os.replace(tmp_path, cache_file)
            except Exception as exc:
                logger.warning("Failed persisting 5s contract quotes %s: %s", cache_file, exc)

        mapping = {
            int(r["bar_epoch"]): float(r["mid"])
            for r in q_norm.select(["bar_epoch", "mid"]).iter_rows(named=True)
        }
        self._contract_quote_cache[cache_key] = mapping
        return mapping

    async def load_contract_quotes_5s(
        self,
        ticker: str,
        sim_date: date,
        expiration: str,
        strike: float,
        right: str,
    ) -> dict[int, float]:
        return await asyncio.to_thread(
            self.load_contract_quotes_5s_sync,
            ticker,
            sim_date,
            expiration,
            strike,
            right,
        )


class SimulationSession:
    """Runs a single interactive historical replay using the exact production quant & strategy math."""

    def __init__(
        self,
        run_record: SimRunRecord,
        dataset: HistoricalDayDataset,
        settings: Settings,
        db: Database,
        blackouts: BlackoutConfigLoader,
        speed: SimSpeed,
    ) -> None:
        self.summary = run_record
        self.dataset = dataset
        self._settings = settings
        self._db = db
        self._blackouts = blackouts
        self.speed: SimSpeed = speed
        self.status: SimStatus = "RUNNING"

        self.bar_index: int = 0
        self.emitted_candles: list[CandleBar] = []
        self.latest_state: Optional[MarketStatePayload] = None
        self.latest_frame: Optional[SimFramePayload] = None

        self._open_positions: dict[int, TrackedPosition] = {}
        self._pos_meta: dict[int, dict[str, float]] = {}
        self._all_positions: list[TrackedPosition] = []
        self._alerts: list[AlertEvent] = []
        self._last_ticket_key: Optional[str] = None
        self._context_tracker = IntradayContextTracker(
            momentum_lookback=settings.momentum_lookback_bars
        )
        self._otm_cooldown_until_epoch: float = 0.0
        self._otm_daily_trades: int = 0
        self._otm_consecutive_losses: int = 0

        self._subscribers: set[WebSocket] = set()
        self._play_event = asyncio.Event()
        self._play_event.set()
        self._stop_requested = False
        self._task: Optional[asyncio.Task[None]] = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_requested = False
            self._play_event.set()
            self._task = asyncio.create_task(self._run_loop(), name=f"sim-run-{self.summary.id}")

    async def stop(self) -> None:
        self._stop_requested = True
        self._play_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def add_subscriber(self, ws: WebSocket) -> None:
        self._subscribers.add(ws)

    def remove_subscriber(self, ws: WebSocket) -> None:
        self._subscribers.discard(ws)

    async def apply_control(self, action: SimControlAction, speed: Optional[SimSpeed] = None) -> SimRunRecord:
        if speed is not None:
            self.speed = speed

        if action == "pause":
            if self.status == "RUNNING":
                self.status = "PAUSED"
                self._play_event.clear()
                await self._persist_summary()
                await self._broadcast_current()
        elif action == "play":
            if self.status == "PAUSED":
                self.status = "RUNNING"
                self._play_event.set()
                await self._persist_summary()
                await self._broadcast_current()
        elif action == "instant":
            self.speed = "INSTANT"
            if self.status == "PAUSED":
                self.status = "RUNNING"
                self._play_event.set()
        elif action == "reset":
            await self.stop()
            await self._db.clear_sim_run_results(self.summary.id)
            self.bar_index = 0
            self.emitted_candles = []
            self.latest_state = None
            self.latest_frame = None
            self._open_positions = {}
            self._pos_meta = {}
            self._all_positions = []
            self._alerts = []
            self._last_ticket_key = None
            self._context_tracker.reset()
            self._otm_cooldown_until_epoch = 0.0
            self._otm_daily_trades = 0
            self._otm_consecutive_losses = 0
            self.status = "RUNNING"
            self.summary = self.summary.model_copy(
                update={
                    "status": "RUNNING",
                    "completed_bars": 0,
                    "total_alerts": 0,
                    "tp_hits": 0,
                    "sl_hits": 0,
                    "net_pnl": 0.0,
                    "error_message": None,
                    "completed_at": None,
                }
            )
            self.start()

        return self.summary

    async def _broadcast_current(self) -> None:
        if self.latest_frame is None or not self._subscribers:
            return
        frame = self.latest_frame.model_copy(
            update={"status": self.status, "speed": self.speed, "summary": self.summary}
        )
        self.latest_frame = frame
        await self._broadcast_frame(frame)

    async def _broadcast_frame(self, frame: SimFramePayload) -> None:
        if not self._subscribers:
            return
        text = frame.model_dump_json()
        targets = list(self._subscribers)

        async def _send_one(ws: WebSocket) -> Optional[WebSocket]:
            try:
                await asyncio.wait_for(ws.send_text(text), timeout=2.0)
                return None
            except Exception:
                return ws

        results = await asyncio.gather(*(_send_one(ws) for ws in targets))
        for dead in results:
            if dead is not None:
                self._subscribers.discard(dead)

    async def _persist_summary(self, completed_at: Optional[str] = None) -> None:
        tp_hits = sum(1 for p in self._all_positions if p.status == "CLOSED_TP")
        sl_hits = sum(1 for p in self._all_positions if p.status == "CLOSED_SL")
        net_pnl = round(sum(p.unrealized_pnl for p in self._all_positions), 2)
        self.summary = self.summary.model_copy(
            update={
                "status": self.status,
                "completed_bars": self.bar_index,
                "total_alerts": len(self._alerts),
                "tp_hits": tp_hits,
                "sl_hits": sl_hits,
                "net_pnl": net_pnl,
                "completed_at": completed_at or self.summary.completed_at,
            }
        )
        await self._db.update_sim_run(
            self.summary.id,
            status=self.status,
            completed_bars=self.bar_index,
            total_alerts=len(self._alerts),
            tp_hits=tp_hits,
            sl_hits=sl_hits,
            net_pnl=net_pnl,
            completed_at=completed_at,
        )

    async def _step_bar(self, bar: HistoricalBarSlice, blackout_windows: list) -> SimFramePayload:
        ts_iso = bar.timestamp_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        ticker = self.dataset.ticker
        bar_epoch = float(bar.timestamp_utc.timestamp())

        # 1. Exact production Polars GEX, Volatility Regime, & Intraday Greeks/Structure Tracker
        pdh_sim, pdl_sim = load_prior_day_high_low(
            self._settings.resolved_cache_dir, ticker, self.dataset.sim_date.isoformat()
        )
        ctx = self._context_tracker.update(
            timestamp_utc=bar.timestamp_utc,
            open_px=bar.candle.open,
            high_px=bar.candle.high,
            low_px=bar.candle.low,
            close_px=bar.spot,
            vix1d=bar.vix1d,
            chain=bar.chain,
            prev_day_high=pdh_sim,
            prev_day_low=pdl_sim,
        )
        min_warmup = (
            self._settings.long_otm_min_warmup_bars
            if self.dataset.interval == "1m"
            else min(5, self._settings.long_otm_min_warmup_bars)
        )

        gex_metrics = compute_gex_metrics(bar.chain, bar.spot)
        regime = evaluate_volatility_regime(gex_metrics.net_gex, bar.vix, bar.vix1d)

        # 2. Exact production Hard Circuit Breakers (using historical bar ET timestamp)
        time_cb = check_time_blackout_breakers(
            timestamp_utc=bar.timestamp_utc,
            blackout_windows=blackout_windows,
        )
        circuit_breaker = check_circuit_breakers(
            timestamp_utc=bar.timestamp_utc,
            regime=regime,
            vix=bar.vix,
            vix1d=bar.vix1d,
            net_gex=gex_metrics.net_gex,
            blackout_windows=blackout_windows,
        )

        # 3. Exact production Mechanical Exit Monitor on simulated positions
        for pos in list(self._open_positions.values()):
            meta = self._pos_meta.setdefault(
                pos.id,
                {"peak_mark": float(pos.current_mark), "opened_epoch": bar_epoch},
            )
            held_minutes = max(0.0, (bar_epoch - meta["opened_epoch"]) / 60.0)
            current_mark, trigger = evaluate_mechanical_exit(
                pos,
                bar.chain,
                peak_mark=meta["peak_mark"],
                held_minutes=held_minutes,
                trailing_arm_multiplier=self._settings.long_otm_trailing_arm_multiplier,
                trailing_pullback_pct=self._settings.long_otm_trailing_pullback_pct,
                trailing_floor_multiplier=self._settings.long_otm_trailing_floor_multiplier,
                trailing_stage2_arm_multiplier=self._settings.long_otm_trailing_stage2_arm_multiplier,
                trailing_stage2_pullback_pct=self._settings.long_otm_trailing_stage2_pullback_pct,
                time_stop_minutes=self._settings.long_otm_time_stop_minutes,
            )
            meta["peak_mark"] = max(meta["peak_mark"], current_mark)
            unrealized_pnl, pnl_pct = compute_position_pnl(pos, current_mark)

            if trigger in ("EXIT_TAKE_PROFIT", "EXIT_STOP_LOSS", "EXIT_TRAILING_STOP", "EXIT_TIME_STOP"):
                exit_mark = (
                    min(current_mark, pos.take_profit)
                    if trigger == "EXIT_TAKE_PROFIT"
                    and is_long_option_strategy(pos.strategy)
                    and pos.take_profit > 0.0
                    else current_mark
                )
                unrealized_pnl, pnl_pct = compute_position_pnl(pos, exit_mark)
                is_win_exit = trigger in ("EXIT_TAKE_PROFIT", "EXIT_TRAILING_STOP") and unrealized_pnl >= 0
                new_status = "CLOSED_TP" if is_win_exit else "CLOSED_SL"
                alert_event_type = (
                    "EXIT_TAKE_PROFIT"
                    if trigger in ("EXIT_TAKE_PROFIT", "EXIT_TRAILING_STOP")
                    else "EXIT_STOP_LOSS"
                )
                closed = pos.model_copy(
                    update={
                        "current_mark": exit_mark,
                        "unrealized_pnl": unrealized_pnl,
                        "pnl_pct_of_max": pnl_pct,
                        "status": new_status,
                        "closed_at": ts_iso,
                    }
                )
                await self._db.update_sim_position_mark(
                    pos.id, exit_mark, unrealized_pnl, pnl_pct, status=new_status, closed_at=ts_iso
                )
                self._open_positions.pop(pos.id, None)
                self._pos_meta.pop(pos.id, None)
                if is_long_option_strategy(pos.strategy):
                    cd_mins = (
                        self._settings.long_otm_cooldown_tp_minutes
                        if unrealized_pnl >= 0
                        else self._settings.long_otm_cooldown_sl_minutes
                    )
                    self._otm_cooldown_until_epoch = bar_epoch + cd_mins * 60.0
                    if unrealized_pnl < 0:
                        self._otm_consecutive_losses += 1
                    else:
                        self._otm_consecutive_losses = 0
                self._replace_position(closed)
                exit_title, exit_msg, exit_details = format_exit_alert_copy(
                    pos, trigger, exit_mark, unrealized_pnl, pnl_pct
                )
                alert = await self._db.log_sim_alert(
                    self.summary.id,
                    AlertEvent(
                        timestamp=ts_iso,
                        ticker=ticker,
                        event_type=alert_event_type,
                        strategy=pos.strategy,
                        title=exit_title,
                        message=exit_msg,
                        details=exit_details,
                        webhook_sent=False,
                    ),
                )
                self._alerts.insert(0, alert)
            else:
                updated = pos.model_copy(
                    update={
                        "current_mark": current_mark,
                        "unrealized_pnl": unrealized_pnl,
                        "pnl_pct_of_max": pnl_pct,
                    }
                )
                self._open_positions[pos.id] = updated
                self._replace_position(updated)
                await self._db.update_sim_position_mark(pos.id, current_mark, unrealized_pnl, pnl_pct)

        # 4. Exact production Dual-Regime Strategy Selection (Tier 1):
        #    Evaluate OTM Long Call/Put breakouts (C6-SL30: default POS_GEX_ONLY),
        #    falling back to 10-15 delta Credit Spreads in MEAN_REVERSION when no OTM triggers.
        active_ticket = None
        if not time_cb.active:
            if is_long_otm_regime_allowed(
                self._settings.long_otm_default_regime_mode,
                regime,
                gex_metrics.net_gex,
                bar.vix,
                bar.vix1d,
                self._settings.long_otm_panic_vix1d_threshold,
            ):
                has_open_otm = any(
                    is_long_option_strategy(p.strategy) for p in self._open_positions.values()
                )
                if (
                    not has_open_otm
                    and bar_epoch >= self._otm_cooldown_until_epoch
                    and self._otm_daily_trades < self._settings.long_otm_max_daily_trades
                    and self._otm_consecutive_losses < self._settings.long_otm_max_consecutive_losses
                ):
                    prev_day_high, prev_day_low = load_prior_day_high_low(
                        self._settings.resolved_cache_dir, ticker, bar.timestamp_utc.astimezone(CENTRAL_TZ).date().isoformat()
                    )
                    active_ticket = select_long_otm_option(
                        chain=bar.chain,
                        spot=bar.spot,
                        gex=gex_metrics,
                        momentum=ctx.momentum,
                        delta_min=self._settings.long_otm_delta_min,
                        delta_max=self._settings.long_otm_delta_max,
                        max_spread_ratio=self._settings.long_otm_max_spread_ratio,
                        take_profit_multiplier=self._settings.long_otm_take_profit_multiplier,
                        stop_loss_multiplier=self._settings.long_otm_stop_loss_multiplier,
                        context=ctx,
                        timestamp_utc=bar.timestamp_utc,
                        ticker=ticker,
                        min_conviction_score=self._settings.long_otm_min_conviction_score,
                        max_theta_15m_pct=self._settings.long_otm_max_theta_15m_pct,
                        max_mom_atr=self._settings.long_otm_max_mom_atr,
                        max_twap_em_ratio=self._settings.long_otm_max_twap_em_ratio,
                        entry_start_et=self._settings.long_otm_entry_start_et,
                        entry_cutoff_et=self._settings.long_otm_entry_cutoff_et,
                        min_warmup_bars=min_warmup,
                        vix=bar.vix,
                        vix1d=bar.vix1d,
                        panic_vix1d_threshold=self._settings.long_otm_panic_vix1d_threshold,
                        panic_min_conviction_score=self._settings.long_otm_panic_min_conviction_score,
                        panic_stop_loss_multiplier=self._settings.long_otm_panic_stop_loss_multiplier,
                        require_level_conquest=self._settings.long_otm_require_level_conquest,
                        prev_day_high=prev_day_high,
                        prev_day_low=prev_day_low,
                        min_close_strength=self._settings.long_otm_min_close_strength,
                        min_ker15=self._settings.long_otm_min_ker15,
                        max_vix1d=self._settings.long_otm_max_vix1d,
                        min_norm_gamma_per_dollar=self._settings.long_otm_min_norm_gamma_per_dollar,
                    )

            if active_ticket is None and regime == "MEAN_REVERSION":
                active_ticket = select_credit_spread(
                    chain=bar.chain,
                    spot=bar.spot,
                    gex=gex_metrics,
                    spread_width=self._settings.spread_width_for(ticker),
                    delta_min=self._settings.target_delta_min,
                    delta_max=self._settings.target_delta_max,
                    max_spread_ratio=self._settings.max_spread_liquidity_ratio,
                    take_profit_pct=self._settings.take_profit_pct,
                    stop_loss_multiplier=self._settings.stop_loss_multiplier,
                )

        if active_ticket is not None:
            ticket_key = (
                f"{ticker}:{active_ticket.strategy}:{active_ticket.expiration}:"
                f"{active_ticket.short_strike}:{active_ticket.long_strike}"
            )
            if self._last_ticket_key != ticket_key:
                self._last_ticket_key = ticket_key
                has_same_open = any(
                    p.status == "OPEN"
                    and p.strategy == active_ticket.strategy
                    and p.expiration == active_ticket.expiration
                    and p.short_strike == active_ticket.short_strike
                    and p.long_strike == active_ticket.long_strike
                    for p in self._open_positions.values()
                )
                if not has_same_open:
                    pos = await self._db.create_sim_position(self.summary.id, ticker, active_ticket, ts_iso)
                    self._open_positions[pos.id] = pos
                    self._pos_meta[pos.id] = {
                        "peak_mark": float(pos.entry_credit),
                        "opened_epoch": bar_epoch,
                    }
                    if is_long_option_strategy(active_ticket.strategy):
                        self._otm_daily_trades += 1
                    self._all_positions.insert(0, pos)

                alert_title, alert_msg, alert_details = format_ticket_alert_copy(active_ticket)
                alert = await self._db.log_sim_alert(
                    self.summary.id,
                    AlertEvent(
                        timestamp=ts_iso,
                        ticker=ticker,
                        event_type="NEW_TICKET",
                        strategy=active_ticket.strategy,
                        title=alert_title,
                        message=alert_msg,
                        details=alert_details,
                        webhook_sent=False,
                    ),
                )
                self._alerts.insert(0, alert)

        market_state = MarketStatePayload(
            timestamp=ts_iso,
            ticker=ticker,
            spot=round(bar.spot, 2),
            vix=round(bar.vix, 2),
            vix1d=round(bar.vix1d, 2),
            regime=regime,
            gex=gex_metrics,
            active_ticket=active_ticket,
            circuit_breaker=circuit_breaker,
        )

        self.bar_index += 1
        self.emitted_candles.append(bar.candle)
        self.latest_state = market_state

        total = len(self.dataset.bars)
        is_last = self.bar_index >= total
        if is_last:
            self.status = "COMPLETED"

        # Update summary metrics in memory (persist on every bar when paced, or periodically in INSTANT)
        tp_hits = sum(1 for p in self._all_positions if p.status == "CLOSED_TP")
        sl_hits = sum(1 for p in self._all_positions if p.status == "CLOSED_SL")
        net_pnl = round(sum(p.unrealized_pnl for p in self._all_positions), 2)
        completed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if is_last else None
        self.summary = self.summary.model_copy(
            update={
                "status": self.status,
                "completed_bars": self.bar_index,
                "total_alerts": len(self._alerts),
                "tp_hits": tp_hits,
                "sl_hits": sl_hits,
                "net_pnl": net_pnl,
                "completed_at": completed_at,
            }
        )

        frame = SimFramePayload(
            run_id=self.summary.id,
            status=self.status,
            bar_index=self.bar_index,
            total_bars=total,
            progress_pct=round((self.bar_index / total) * 100.0, 1) if total > 0 else 100.0,
            speed=self.speed,
            market_state=market_state,
            candle=bar.candle,
            positions=list(self._all_positions),
            alerts=list(self._alerts),
            summary=self.summary,
        )
        self.latest_frame = frame
        return frame

    def _replace_position(self, updated: TrackedPosition) -> None:
        for i, existing in enumerate(self._all_positions):
            if existing.id == updated.id:
                self._all_positions[i] = updated
                return

    async def _run_loop(self) -> None:
        total = len(self.dataset.bars)
        try:
            blackout_windows = await self._blackouts.get_windows()
            while self.bar_index < total and not self._stop_requested:
                await self._play_event.wait()
                if self._stop_requested:
                    break

                bar = self.dataset.bars[self.bar_index]
                frame = await self._step_bar(bar, blackout_windows)

                delay = SPEED_DELAY_SECONDS.get(self.speed, 0.2)
                if delay > 0.0:
                    await self._persist_summary(completed_at=self.summary.completed_at)
                    await self._broadcast_frame(frame)
                    await asyncio.sleep(delay)
                else:
                    # INSTANT mode: yield periodically so FastAPI event loop remains responsive
                    if self.bar_index % 15 == 0 or self.bar_index >= total:
                        await self._persist_summary(completed_at=self.summary.completed_at)
                        await self._broadcast_frame(frame)
                        await asyncio.sleep(0)

            if not self._stop_requested and self.bar_index >= total:
                self.status = "COMPLETED"
                completed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                await self._persist_summary(completed_at=completed_at)
                await self._broadcast_current()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Simulation run %s failed: %s", self.summary.id, exc)
            self.status = "ERROR"
            self.summary = self.summary.model_copy(update={"status": "ERROR", "error_message": str(exc)})
            await self._db.update_sim_run(
                self.summary.id,
                status="ERROR",
                completed_bars=self.bar_index,
                total_alerts=len(self._alerts),
                tp_hits=self.summary.tp_hits,
                sl_hits=self.summary.sl_hits,
                net_pnl=self.summary.net_pnl,
                error_message=str(exc),
            )
            await self._broadcast_current()


class LiveAlertReplaySession:
    """Isolated, in-memory bar-by-bar Live Alerts historical replay engine."""

    _TRIGGER_TO_REASON: dict[str, BacktestExitReason] = {
        "EXIT_TAKE_PROFIT": "TAKE_PROFIT",
        "EXIT_STOP_LOSS": "STOP_LOSS",
        "EXIT_TRAILING_STOP": "TRAILING_STOP",
        "EXIT_TIME_STOP": "TIME_STOP",
    }

    def __init__(
        self,
        session_id: str,
        dataset: HistoricalDayDataset,
        settings: Settings,
        blackouts: BlackoutConfigLoader,
        speed: SimLiveAlertSpeed = "5x",
        resolution: Optional[SimLiveAlertResolution] = None,
        strategy_mode: LiveStrategyMode = "BOTH",
        data_source: SimLiveAlertDataSource = "HISTORICAL",
        contract_quote_loader: Optional[
            Callable[[str, date, str, float, str], Awaitable[dict[int, float]]]
        ] = None,
    ) -> None:
        self.session_id = session_id
        self.dataset = dataset
        self._settings = settings
        self._blackouts = blackouts
        self.speed: SimLiveAlertSpeed = speed
        derived_res: SimLiveAlertResolution = (
            dataset.interval if dataset.interval in ("5s", "15s", "1m") else "1m"  # type: ignore[assignment]
        )
        self.resolution: SimLiveAlertResolution = resolution if resolution is not None else derived_res
        self.strategy_mode: LiveStrategyMode = strategy_mode
        self.data_source: SimLiveAlertDataSource = data_source
        self._contract_quote_loader = contract_quote_loader
        self._bucket_sec: int = _INTERVAL_SECONDS.get(self.dataset.interval, 60)
        self._is_sub_minute: bool = self._bucket_sec < 60

        self.status: SimStatus = "RUNNING"
        self.bar_index: int = 0
        self.total_bars: int = len(dataset.bars)
        self.latest_frame: Optional[SimLiveAlertFramePayload] = None

        self._tracker = IntradayContextTracker(momentum_lookback=settings.momentum_lookback_bars)
        self._live_candle_store = CandleStore()
        self._last_bar_minute: Optional[int] = None
        self._last_ctx: Optional[IntradaySignalSnapshot] = None
        self._alerts: list[LiveAlertRecord] = []
        self._open_alert: Optional[LiveAlertRecord] = None
        self._open_meta: dict[str, float] = {}
        self._open_contract_quotes: dict[int, float] = {}
        self._open_ic_alerts: dict[int, tuple[LiveAlertRecord, tuple[float, float, float, float]]] = {}
        self._ic_tranches_fired: set[str] = set()
        self._ic_morning_ref_range: Optional[tuple[float, float]] = None
        self._ic_open_vix: Optional[float] = None
        self._next_alert_id: int = 1
        self._cooldown_until_epoch: float = 0.0
        self._daily_trades: int = 0
        self._consecutive_losses: int = 0

        self._subscribers: set[WebSocket] = set()
        self._play_event = asyncio.Event()
        self._play_event.set()
        self._stop_requested = False
        self._task: Optional[asyncio.Task[None]] = None

    def start(self) -> None:
        self._stop_requested = False
        self._play_event.set()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(
                self._run_loop(), name=f"sim-live-alerts-{self.session_id}"
            )

    async def stop(self) -> None:
        self._stop_requested = True
        self._play_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def add_subscriber(self, ws: WebSocket) -> None:
        self._subscribers.add(ws)

    def remove_subscriber(self, ws: WebSocket) -> None:
        self._subscribers.discard(ws)

    def _current_time_cst_label(self) -> str:
        if self.latest_frame is not None:
            return self.latest_frame.current_time_cst
        if self.dataset.bars:
            return self.dataset.bars[0].timestamp_utc.astimezone(CENTRAL_TZ).strftime("%H:%M:%S CST")
        return "08:30:00 CST"

    def get_info(self) -> SimLiveAlertSessionInfo:
        progress = round((self.bar_index / self.total_bars) * 100.0, 1) if self.total_bars > 0 else 100.0
        return SimLiveAlertSessionInfo(
            session_id=self.session_id,
            ticker=self.dataset.ticker,
            sim_date=self.dataset.sim_date.isoformat(),
            status=self.status,
            speed=self.speed,
            resolution=self.resolution,
            strategy_mode=self.strategy_mode,
            data_source=self.data_source,
            bar_index=self.bar_index,
            total_bars=self.total_bars,
            progress_pct=progress,
            current_time_cst=self._current_time_cst_label(),
        )

    def build_snapshot_frame(self, event_type: SimLiveAlertEventType = "snapshot") -> SimLiveAlertFramePayload:
        progress = round((self.bar_index / self.total_bars) * 100.0, 1) if self.total_bars > 0 else 100.0
        cur_bar = (
            self.dataset.bars[min(max(self.bar_index - 1, 0), self.total_bars - 1)]
            if self.dataset.bars
            else None
        )
        cur_ts = (
            cur_bar.timestamp_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            if cur_bar is not None
            else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        cur_cst = (
            cur_bar.timestamp_utc.astimezone(CENTRAL_TZ).strftime("%H:%M:%S CST")
            if cur_bar is not None
            else "08:30:00 CST"
        )
        return SimLiveAlertFramePayload(
            session_id=self.session_id,
            ticker=self.dataset.ticker,
            sim_date=self.dataset.sim_date.isoformat(),
            status=self.status,
            speed=self.speed,
            resolution=self.resolution,
            strategy_mode=self.strategy_mode,
            data_source=self.data_source,
            bar_index=self.bar_index,
            total_bars=self.total_bars,
            progress_pct=progress,
            current_time_cst=cur_cst,
            current_timestamp=cur_ts,
            event_type=event_type,
            changed_alert_id=None,
            error_message=None,
            telemetry=self.latest_frame.telemetry if self.latest_frame else None,
            summary=compute_live_alerts_summary(self._alerts),
            alerts=list(self._alerts),
        )

    async def apply_control(
        self,
        action: SimLiveAlertControlAction,
        speed: Optional[SimLiveAlertSpeed] = None,
    ) -> SimLiveAlertSessionInfo:
        if speed is not None:
            self.speed = speed

        if action == "pause":
            if self.status == "RUNNING":
                self.status = "PAUSED"
                self._play_event.clear()
                await self._broadcast_current("snapshot")
            elif speed is not None:
                await self._broadcast_current("snapshot")
        elif action == "play":
            if self.status == "PAUSED":
                self.status = "RUNNING"
                self._play_event.set()
                await self._broadcast_current("snapshot")
            elif speed is not None:
                await self._broadcast_current("snapshot")
        elif action == "reset":
            await self.stop()
            self.bar_index = 0
            self.status = "RUNNING"
            self.latest_frame = None
            self._alerts = []
            self._open_alert = None
            self._open_meta = {}
            self._open_contract_quotes = {}
            self._open_ic_alerts = {}
            self._ic_tranches_fired = set()
            self._ic_morning_ref_range = None
            self._ic_open_vix = None
            self._next_alert_id = 1
            self._cooldown_until_epoch = 0.0
            self._daily_trades = 0
            self._consecutive_losses = 0
            self._tracker.reset()
            self._live_candle_store = CandleStore()
            self._last_bar_minute = None
            self._last_ctx = None
            reset_frame = self.build_snapshot_frame("snapshot")
            self.latest_frame = reset_frame
            await self._broadcast_frame(reset_frame)
            self.start()

        return self.get_info()

    async def _broadcast_current(self, event_type: SimLiveAlertEventType = "snapshot") -> None:
        if not self._subscribers:
            return
        frame = (
            self.latest_frame.model_copy(
                update={"status": self.status, "speed": self.speed, "event_type": event_type}
            )
            if self.latest_frame is not None
            else self.build_snapshot_frame(event_type)
        )
        self.latest_frame = frame
        await self._broadcast_frame(frame)

    async def _broadcast_frame(self, frame: SimLiveAlertFramePayload) -> None:
        if not self._subscribers:
            return
        text = frame.model_dump_json()
        targets = list(self._subscribers)

        async def _send_one(ws: WebSocket) -> Optional[WebSocket]:
            try:
                await asyncio.wait_for(ws.send_text(text), timeout=2.0)
                return None
            except Exception:
                return ws

        results = await asyncio.gather(*(_send_one(ws) for ws in targets))
        for dead in results:
            if dead is not None:
                self._subscribers.discard(dead)

    @staticmethod
    def _build_temp_position(alert: LiveAlertRecord, last_mark: float) -> TrackedPosition:
        return TrackedPosition(
            id=alert.id,
            ticker=alert.ticker,
            strategy=alert.strategy,
            expiration=alert.expiration,
            short_strike=alert.strike,
            long_strike=alert.strike,
            short_delta=alert.delta,
            entry_credit=alert.entry_price,
            max_risk=alert.entry_price,
            take_profit=alert.take_profit,
            stop_loss=alert.stop_loss,
            current_mark=last_mark,
            unrealized_pnl=0.0,
            pnl_pct_of_max=0.0,
            status="OPEN",
            opened_at=alert.triggered_at,
            closed_at=None,
        )

    def _step_bar(
        self,
        bar: HistoricalBarSlice,
        blackout_windows: list,
        *,
        is_last_bar: bool,
    ) -> SimLiveAlertFramePayload:
        ts_iso = bar.timestamp_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        bar_epoch = float(bar.timestamp_utc.timestamp())
        local_cst = bar.timestamp_utc.astimezone(CENTRAL_TZ)
        trade_date_cst = local_cst.date().isoformat()
        time_cst_label = local_cst.strftime("%H:%M:%S CST")
        ticker = self.dataset.ticker

        if self._is_sub_minute:
            # Mirror LiveAlertEngine: update CandleStore on every tick, advance IntradayContextTracker once per minute
            self._live_candle_store.update_tick(ticker, bar.timestamp_utc, bar.spot)
            bar_min = int(bar_epoch // 60)
            ctx: Optional[IntradaySignalSnapshot] = self._last_ctx
            if self._last_bar_minute != bar_min or ctx is None:
                candles = self._live_candle_store.get_candles(ticker, interval="1m")
                last_candle = candles[-1] if candles else None
                open_px = last_candle.open if last_candle is not None else bar.spot
                high_px = last_candle.high if last_candle is not None else bar.spot
                low_px = last_candle.low if last_candle is not None else bar.spot
                if len(candles) >= 2 and open_px == round(float(bar.spot), 2):
                    open_px = candles[-2].close
                    high_px = max(high_px, open_px)
                    low_px = min(low_px, open_px)
                pdh_sim, pdl_sim = load_prior_day_high_low(
                    self._settings.resolved_cache_dir, ticker, trade_date_cst
                )
                ctx = self._tracker.update(
                    timestamp_utc=bar.timestamp_utc,
                    open_px=open_px,
                    high_px=high_px,
                    low_px=low_px,
                    close_px=bar.spot,
                    vix1d=bar.vix1d,
                    chain=bar.chain,
                    prev_day_high=pdh_sim,
                    prev_day_low=pdl_sim,
                )
                self._last_ctx = ctx
                self._last_bar_minute = bar_min
        else:
            pdh_sim, pdl_sim = load_prior_day_high_low(
                self._settings.resolved_cache_dir, ticker, trade_date_cst
            )
            ctx = self._tracker.update(
                timestamp_utc=bar.timestamp_utc,
                open_px=bar.candle.open,
                high_px=bar.candle.high,
                low_px=bar.candle.low,
                close_px=bar.spot,
                vix1d=bar.vix1d,
                chain=bar.chain,
                prev_day_high=pdh_sim,
                prev_day_low=pdl_sim,
            )

        gex_metrics = compute_gex_metrics(bar.chain, bar.spot)
        macro_regime = evaluate_volatility_regime(gex_metrics.net_gex, bar.vix, bar.vix1d)
        entry_panic = is_panic_volatility(
            bar.vix,
            bar.vix1d,
            self._settings.long_otm_panic_vix1d_threshold,
        )
        sub_regime = (
            f"{'NEG_GEX' if gex_metrics.net_gex < 0.0 else 'POS_GEX'} + "
            f"{'PANIC_VOL' if entry_panic else 'CALM_CONTANGO'}"
        )

        telemetry = LiveTickerTelemetry(
            ticker=ticker,
            spot=round(bar.spot, 2),
            vix=round(bar.vix, 2),
            vix1d=round(bar.vix1d, 2),
            net_gex=round(gex_metrics.net_gex, 2),
            macro_regime=macro_regime,
            sub_regime=sub_regime,
            warmup_bars=ctx.bar_count,
            warmup_ready=ctx.bar_count >= self._settings.long_otm_min_warmup_bars,
            greeks_tier="historical",
            updated_at=ts_iso,
        )

        event_type: SimLiveAlertEventType = "tick"
        changed_alert_id: Optional[int] = None

        # Step A: Reprice / Exit any currently OPEN simulated alert
        if self._open_alert is not None:
            open_alert = self._open_alert
            held_minutes = max(0.0, (bar_epoch - self._open_meta["opened_epoch"]) / 60.0)
            temp_pos = self._build_temp_position(open_alert, self._open_meta["last_mark"])
            opt_r = "C" if open_alert.strategy == "LONG_CALL" else "P"
            exit_chain = bar.chain
            real_mid: Optional[float] = None
            if self._open_contract_quotes:
                real_mid = self._open_contract_quotes.get((int(bar_epoch) // 5) * 5)
                if real_mid is not None and real_mid > 0.0 and not exit_chain.is_empty():
                    exit_chain = exit_chain.with_columns(
                        pl.when(
                            (pl.col("expiration") == open_alert.expiration)
                            & (pl.col("right").str.to_uppercase().str.slice(0, 1) == opt_r)
                            & (pl.col("strike") == open_alert.strike)
                        )
                        .then(pl.lit(float(real_mid)))
                        .otherwise(pl.col("mid"))
                        .alias("mid")
                    )

            current_mark, trigger = evaluate_mechanical_exit(
                temp_pos,
                exit_chain,
                peak_mark=self._open_meta["peak_mark"],
                held_minutes=held_minutes,
                trailing_arm_multiplier=self._settings.long_otm_trailing_arm_multiplier,
                trailing_pullback_pct=self._settings.long_otm_trailing_pullback_pct,
                trailing_floor_multiplier=self._settings.long_otm_trailing_floor_multiplier,
                trailing_stage2_arm_multiplier=self._settings.long_otm_trailing_stage2_arm_multiplier,
                trailing_stage2_pullback_pct=self._settings.long_otm_trailing_stage2_pullback_pct,
                time_stop_minutes=self._settings.long_otm_time_stop_minutes,
            )
            exit_spot_val = round(bar.spot, 2)

            # Evaluate intrabar extremes inside sub-minute OHLC bars (pessimistic SL-before-TP tie-breaking)
            if (
                trigger is None
                and self._is_sub_minute
                and self.data_source == "HISTORICAL"
                and not exit_chain.is_empty()
            ):
                leg_df = exit_chain.filter(
                    (pl.col("expiration") == open_alert.expiration)
                    & (pl.col("right").str.to_uppercase().str.slice(0, 1) == opt_r)
                    & (pl.col("strike") == open_alert.strike)
                )
                if not leg_df.is_empty():
                    leg_row = leg_df.row(0, named=True)
                    base_mid = float(real_mid if (real_mid is not None and real_mid > 0.0) else leg_row["mid"])
                    d_val = float(leg_row["delta"])
                    g_val = float(leg_row["gamma"])

                    # 1. Pessimistic Stop-Loss check FIRST against adverse intrabar spot wick
                    adverse_spot = (
                        bar.candle.high if open_alert.strategy == "LONG_PUT" else bar.candle.low
                    )
                    d_adv = adverse_spot - bar.spot
                    if (open_alert.strategy == "LONG_PUT" and d_adv > 0.01) or (
                        open_alert.strategy == "LONG_CALL" and d_adv < -0.01
                    ):
                        intrabar_trough = round(
                            max(0.01, base_mid + d_val * d_adv + 0.5 * g_val * d_adv * d_adv),
                            2,
                        )
                        if open_alert.stop_loss > 0.0 and intrabar_trough <= open_alert.stop_loss:
                            current_mark = intrabar_trough
                            trigger = "EXIT_STOP_LOSS"
                            exit_spot_val = round(adverse_spot, 2)

                    # 2. Favorable Take-Profit check ONLY if stop-loss was not breached intrabar
                    if trigger is None:
                        favorable_spot = (
                            bar.candle.low if open_alert.strategy == "LONG_PUT" else bar.candle.high
                        )
                        d_s = favorable_spot - bar.spot
                        if (open_alert.strategy == "LONG_PUT" and d_s < -0.01) or (
                            open_alert.strategy == "LONG_CALL" and d_s > 0.01
                        ):
                            intrabar_peak = round(
                                max(0.05, base_mid + d_val * d_s + 0.5 * g_val * d_s * d_s),
                                2,
                            )
                            self._open_meta["peak_mark"] = max(self._open_meta["peak_mark"], intrabar_peak)
                            if open_alert.take_profit > 0.0 and intrabar_peak >= open_alert.take_profit:
                                current_mark = intrabar_peak
                                trigger = "EXIT_TAKE_PROFIT"
                                exit_spot_val = round(favorable_spot, 2)

            self._open_meta["peak_mark"] = max(self._open_meta["peak_mark"], current_mark)
            self._open_meta["last_mark"] = current_mark
            self._open_meta["last_spot"] = exit_spot_val

            if trigger in self._TRIGGER_TO_REASON or is_last_bar:
                exit_reason: BacktestExitReason = (
                    self._TRIGGER_TO_REASON[trigger] if trigger in self._TRIGGER_TO_REASON else "EOD_CLOSE"
                )
                fill_price = (
                    min(current_mark, open_alert.take_profit)
                    if exit_reason == "TAKE_PROFIT" and open_alert.take_profit > 0.0
                    else current_mark
                )
                exit_px = round(max(0.0, fill_price), 2)
                pnl = round(exit_px - open_alert.entry_price, 2)
                pnl_pct = round((pnl / open_alert.entry_price) * 100.0, 1) if open_alert.entry_price > 0 else 0.0
                pnl_contract = round(pnl * 100.0, 2)

                closed_alert = open_alert.model_copy(
                    update={
                        "exit_price": exit_px,
                        "exit_spot": exit_spot_val,
                        "profit_loss": pnl,
                        "profit_loss_pct": pnl_pct,
                        "profit_loss_contract": pnl_contract,
                        "exit_reason": exit_reason,
                        "closed_at": ts_iso,
                        "status": "CLOSED",
                    }
                )
                for idx, item in enumerate(self._alerts):
                    if item.id == closed_alert.id:
                        self._alerts[idx] = closed_alert
                        break

                self._open_alert = None
                self._open_meta = {}
                self._open_contract_quotes = {}
                cd_mins = (
                    self._settings.long_otm_cooldown_tp_minutes
                    if pnl >= 0.0
                    else self._settings.long_otm_cooldown_sl_minutes
                )
                self._cooldown_until_epoch = bar_epoch + cd_mins * 60.0
                if pnl < 0.0:
                    self._consecutive_losses += 1
                else:
                    self._consecutive_losses = 0

                event_type = "alert_updated"
                changed_alert_id = closed_alert.id

        # Step A2: Cash-settle any open 0DTE Iron Condor tranches on the final bar (15:00 CST)
        if is_last_bar and self._open_ic_alerts:
            for ic_id, (ic_alert, ic_strikes) in list(self._open_ic_alerts.items()):
                payout = compute_iron_condor_settlement(
                    ic_strikes[0], ic_strikes[1], ic_strikes[2], ic_strikes[3], bar.spot
                )
                pnl = round(ic_alert.entry_price - payout, 2)
                max_risk = max(0.01, round(self._settings.ic_wing_width - ic_alert.entry_price, 2))
                pnl_pct = round((pnl / max_risk) * 100.0, 1)
                closed_ic = ic_alert.model_copy(
                    update={
                        "exit_price": payout,
                        "exit_spot": round(float(bar.spot), 2),
                        "profit_loss": pnl,
                        "profit_loss_pct": pnl_pct,
                        "profit_loss_contract": round(pnl * 100.0, 2),
                        "exit_reason": "EXPIRATION",
                        "closed_at": ts_iso,
                        "status": "CLOSED",
                    }
                )
                for idx, item in enumerate(self._alerts):
                    if item.id == closed_ic.id:
                        self._alerts[idx] = closed_ic
                        break
                self._open_ic_alerts.pop(ic_id, None)
                event_type = "alert_updated"
                changed_alert_id = closed_ic.id

        # Step B: Scan for new entries
        time_cb = check_time_blackout_breakers(
            timestamp_utc=bar.timestamp_utc,
            blackout_windows=blackout_windows,
        )

        # Step B1: 0DTE Iron Condor Morning (09:45 CST) + Afternoon (12:45 CST) tranches (G3+ guards)
        mins_cst = local_cst.hour * 60 + local_cst.minute
        morning_min = parse_hhmm_minutes(self._settings.ic_morning_entry_cst, 585)
        afternoon_min = parse_hhmm_minutes(self._settings.ic_afternoon_entry_cst, 765)
        window_mins = max(1, int(self._settings.ic_entry_window_minutes))
        if self._ic_open_vix is None and mins_cst >= 8 * 60 + 30 and bar.vix > 0.0:
            self._ic_open_vix = float(bar.vix)
        if (
            self._ic_morning_ref_range is None
            and morning_min <= mins_cst < (morning_min + window_mins)
        ):
            ref_setup = select_iron_condor(
                chain=bar.chain,
                spot=bar.spot,
                ticker=ticker,
                tranche="MORNING",
                wing_width=self._settings.ic_wing_width,
                delta_min=self._settings.ic_morning_delta_min,
                delta_max=self._settings.ic_morning_delta_max,
                min_side_credit=self._settings.ic_min_side_credit,
                min_short_dist_pct=0.0,
                entry_label=self._settings.ic_morning_entry_cst,
            )
            if ref_setup is not None:
                self._ic_morning_ref_range = (
                    float(ref_setup.put_short_strike),
                    float(ref_setup.call_short_strike),
                )

        ic_calendar_blocked = (
            is_fomc_decision_date(trade_date_cst)
            or (self._settings.ic_skip_thursday and is_thursday_date(trade_date_cst))
            or (self._settings.ic_skip_month_end and is_month_end_trading_date(trade_date_cst))
        )
        if (
            self.strategy_mode in ("IRON_CONDOR", "BOTH")
            and not is_last_bar
            and not time_cb.active
            and not ic_calendar_blocked
        ):
            in_morning = "MORNING" not in self._ic_tranches_fired and morning_min <= mins_cst < (
                morning_min + window_mins
            )
            in_afternoon = "AFTERNOON" not in self._ic_tranches_fired and afternoon_min <= mins_cst < (
                afternoon_min + window_mins
            )
            morning_eff = 0.0
            if in_morning and self._settings.ic_max_morning_eff_ratio > 0.0:
                m_closes_by_min: dict[int, float] = {}
                for b_prev in self.dataset.bars[: self.bar_index + 1]:
                    b_cst = b_prev.timestamp_utc.astimezone(CENTRAL_TZ)
                    b_m = b_cst.hour * 60 + b_cst.minute
                    if 8 * 60 + 30 <= b_m <= morning_min:
                        if not m_closes_by_min:
                            m_closes_by_min[b_m - 1] = float(b_prev.candle.open)
                        m_closes_by_min[b_m] = float(b_prev.spot)
                morning_eff = compute_kaufman_efficiency_ratio(
                    [m_closes_by_min[k] for k in sorted(m_closes_by_min.keys())]
                )
            for tranche_name, active, d_min, d_max, entry_lbl in (
                (
                    "MORNING",
                    in_morning,
                    self._settings.ic_morning_delta_min,
                    self._settings.ic_morning_delta_max,
                    self._settings.ic_morning_entry_cst,
                ),
                (
                    "AFTERNOON",
                    in_afternoon,
                    self._settings.ic_afternoon_delta_min,
                    self._settings.ic_afternoon_delta_max,
                    self._settings.ic_afternoon_entry_cst,
                ),
            ):
                if not active:
                    continue
                if tranche_name == "MORNING":
                    if self._settings.ic_skip_nfp_morning and is_nfp_friday_date(trade_date_cst):
                        continue
                    if (
                        self._settings.ic_max_morning_eff_ratio > 0.0
                        and morning_eff > self._settings.ic_max_morning_eff_ratio
                    ):
                        continue
                else:
                    if (
                        self._settings.ic_afternoon_skip_morning_breach
                        and self._ic_morning_ref_range is not None
                        and (bar.spot <= self._ic_morning_ref_range[0] or bar.spot >= self._ic_morning_ref_range[1])
                    ):
                        continue
                    if (
                        self._settings.ic_afternoon_max_vix_chg > 0.0
                        and self._ic_open_vix is not None
                        and self._ic_open_vix > 0.0
                        and (bar.vix - self._ic_open_vix) > self._settings.ic_afternoon_max_vix_chg
                    ):
                        continue
                contango_ok = (bar.vix1d < bar.vix) if self._settings.ic_require_contango else True
                regime_ok = (
                    (contango_ok and bar.vix1d < 26.0)
                    if tranche_name == "MORNING"
                    else (contango_ok and bar.vix1d < self._settings.long_otm_panic_vix1d_threshold)
                )
                if not regime_ok:
                    continue
                setup = select_iron_condor(
                    chain=bar.chain,
                    spot=bar.spot,
                    ticker=ticker,
                    tranche=tranche_name,  # type: ignore[arg-type]
                    wing_width=self._settings.ic_wing_width,
                    delta_min=d_min,
                    delta_max=d_max,
                    min_side_credit=self._settings.ic_min_side_credit,
                    min_short_dist_pct=(
                        self._settings.ic_min_short_dist_pct if tranche_name == "MORNING" else 0.0
                    ),
                    entry_label=entry_lbl,
                )
                if setup is None:
                    continue
                ic_record = LiveAlertRecord(
                    id=self._next_alert_id,
                    trade_date=trade_date_cst,
                    triggered_at=ts_iso,
                    ticker=ticker,
                    strategy="IRON_CONDOR",
                    contract=setup.contract,
                    expiration=setup.expiration,
                    strike=round(float(setup.put_short_strike), 2),
                    delta=round(float(setup.put_short_delta), 3),
                    macro_regime=macro_regime,
                    sub_regime=sub_regime,
                    ticker_price_at_alert=round(float(bar.spot), 2),
                    entry_price=round(float(setup.total_credit_mid), 2),
                    take_profit=0.0,
                    stop_loss=round(float(setup.wing_width), 2),
                    exit_price=None,
                    exit_spot=None,
                    profit_loss=None,
                    profit_loss_pct=None,
                    profit_loss_contract=None,
                    exit_reason=None,
                    closed_at=None,
                    conviction_score=None,
                    signal_reasons=list(setup.signal_reasons),
                    panic_mode=entry_panic,
                    status="OPEN",
                )
                self._next_alert_id += 1
                self._ic_tranches_fired.add(tranche_name)
                self._alerts.insert(0, ic_record)
                self._open_ic_alerts[ic_record.id] = (
                    ic_record,
                    (
                        setup.put_short_strike,
                        setup.put_long_strike,
                        setup.call_short_strike,
                        setup.call_long_strike,
                    ),
                )
                event_type = "alert_created"
                changed_alert_id = ic_record.id

        # Step B2: Scan for new Long OTM Call/Put trigger independently
        if (
            self.strategy_mode in ("LONG_OTM", "BOTH")
            and self._open_alert is None
            and not is_last_bar
            and not time_cb.active
            and bar_epoch >= self._cooldown_until_epoch
            and self._daily_trades < self._settings.long_otm_max_daily_trades
            and self._consecutive_losses < self._settings.long_otm_max_consecutive_losses
            and is_long_otm_regime_allowed(
                self._settings.long_otm_default_regime_mode,
                macro_regime,
                gex_metrics.net_gex,
                bar.vix,
                bar.vix1d,
                self._settings.long_otm_panic_vix1d_threshold,
            )
        ):
            prev_day_high, prev_day_low = load_prior_day_high_low(
                self._settings.resolved_cache_dir, ticker, trade_date_cst
            )
            ticket = select_long_otm_option(
                chain=bar.chain,
                spot=bar.spot,
                gex=gex_metrics,
                momentum=ctx.momentum,
                delta_min=self._settings.long_otm_delta_min,
                delta_max=self._settings.long_otm_delta_max,
                max_spread_ratio=self._settings.long_otm_max_spread_ratio,
                take_profit_multiplier=self._settings.long_otm_take_profit_multiplier,
                stop_loss_multiplier=self._settings.long_otm_stop_loss_multiplier,
                context=ctx,
                timestamp_utc=bar.timestamp_utc,
                ticker=ticker,
                min_conviction_score=self._settings.long_otm_min_conviction_score,
                max_theta_15m_pct=self._settings.long_otm_max_theta_15m_pct,
                max_mom_atr=self._settings.long_otm_max_mom_atr,
                max_twap_em_ratio=self._settings.long_otm_max_twap_em_ratio,
                entry_start_et=self._settings.long_otm_entry_start_et,
                entry_cutoff_et=self._settings.long_otm_entry_cutoff_et,
                min_warmup_bars=self._settings.long_otm_min_warmup_bars,
                vix=bar.vix,
                vix1d=bar.vix1d,
                panic_vix1d_threshold=self._settings.long_otm_panic_vix1d_threshold,
                panic_min_conviction_score=self._settings.long_otm_panic_min_conviction_score,
                panic_stop_loss_multiplier=self._settings.long_otm_panic_stop_loss_multiplier,
                require_level_conquest=self._settings.long_otm_require_level_conquest,
                prev_day_high=prev_day_high,
                prev_day_low=prev_day_low,
                min_close_strength=self._settings.long_otm_min_close_strength,
                min_ker15=self._settings.long_otm_min_ker15,
                max_vix1d=self._settings.long_otm_max_vix1d,
                min_norm_gamma_per_dollar=self._settings.long_otm_min_norm_gamma_per_dollar,
            )
            if ticket is not None and ticket.strategy in ("LONG_CALL", "LONG_PUT"):
                opt_letter = "C" if ticket.strategy == "LONG_CALL" else "P"
                new_alert = LiveAlertRecord(
                    id=self._next_alert_id,
                    trade_date=trade_date_cst,
                    triggered_at=ts_iso,
                    ticker=ticker,
                    strategy=ticket.strategy,
                    contract=f"{ticker} {ticket.long_strike:g} {opt_letter}",
                    expiration=ticket.expiration,
                    strike=round(float(ticket.long_strike), 2),
                    delta=round(float(ticket.short_delta), 3),
                    macro_regime=macro_regime,
                    sub_regime=sub_regime,
                    ticker_price_at_alert=round(float(bar.spot), 2),
                    entry_price=round(float(ticket.max_risk), 2),
                    take_profit=round(float(ticket.take_profit), 2),
                    stop_loss=round(float(ticket.stop_loss), 2),
                    exit_price=None,
                    exit_spot=None,
                    profit_loss=None,
                    profit_loss_pct=None,
                    profit_loss_contract=None,
                    exit_reason=None,
                    closed_at=None,
                    conviction_score=ticket.conviction_score,
                    signal_reasons=list(ticket.signal_reasons),
                    panic_mode=bool(ticket.panic_mode),
                    status="OPEN",
                )
                self._next_alert_id += 1
                self._daily_trades += 1
                self._alerts.insert(0, new_alert)
                self._open_alert = new_alert
                self._open_meta = {
                    "peak_mark": float(new_alert.entry_price),
                    "last_mark": float(new_alert.entry_price),
                    "last_spot": float(new_alert.ticker_price_at_alert),
                    "opened_epoch": bar_epoch,
                }
                event_type = "alert_created"
                changed_alert_id = new_alert.id

        self.bar_index += 1
        if is_last_bar:
            self.status = "COMPLETED"
            if event_type == "tick":
                event_type = "completed"

        progress = round((self.bar_index / self.total_bars) * 100.0, 1) if self.total_bars > 0 else 100.0
        frame = SimLiveAlertFramePayload(
            session_id=self.session_id,
            ticker=ticker,
            sim_date=self.dataset.sim_date.isoformat(),
            status=self.status,
            speed=self.speed,
            resolution=self.resolution,
            strategy_mode=self.strategy_mode,
            data_source=self.data_source,
            bar_index=self.bar_index,
            total_bars=self.total_bars,
            progress_pct=progress,
            current_time_cst=time_cst_label,
            current_timestamp=ts_iso,
            event_type=event_type,
            changed_alert_id=changed_alert_id,
            error_message=None,
            telemetry=telemetry,
            summary=compute_live_alerts_summary(self._alerts),
            alerts=list(self._alerts),
        )
        self.latest_frame = frame
        return frame

    async def _run_loop(self) -> None:
        total = self.total_bars
        try:
            blackout_windows = await self._blackouts.get_windows()
            if self.bar_index == 0:
                await asyncio.sleep(0.03)
            last_tick_broadcast = 0.0
            while self.bar_index < total and not self._stop_requested:
                await self._play_event.wait()
                if self._stop_requested:
                    break

                bar = self.dataset.bars[self.bar_index]
                is_last = (self.bar_index + 1) >= total
                frame = self._step_bar(bar, blackout_windows, is_last_bar=is_last)

                if (
                    frame.event_type == "alert_created"
                    and self._is_sub_minute
                    and self.data_source == "HISTORICAL"
                    and self._contract_quote_loader is not None
                    and self._open_alert is not None
                ):
                    try:
                        opt_r = "C" if self._open_alert.strategy == "LONG_CALL" else "P"
                        self._open_contract_quotes = await self._contract_quote_loader(
                            self.dataset.ticker,
                            self.dataset.sim_date,
                            self._open_alert.expiration,
                            float(self._open_alert.strike),
                            opt_r,
                        )
                    except Exception as exc:
                        logger.debug("Sub-minute contract quote hydration failed: %s", exc)
                        self._open_contract_quotes = {}

                now_mono = time_mod.monotonic()
                should_broadcast = (
                    not self._is_sub_minute
                    or frame.event_type != "tick"
                    or is_last
                    or (now_mono - last_tick_broadcast) >= 0.05
                )
                if should_broadcast:
                    await self._broadcast_frame(frame)
                    last_tick_broadcast = now_mono

                if not is_last:
                    base_delay = SPEED_DELAY_SECONDS.get(self.speed, 0.2)
                    delay = base_delay * (self._bucket_sec / 60.0) if self._is_sub_minute else base_delay
                    if self._is_sub_minute and self.speed == "60x":
                        if should_broadcast or (self.bar_index % 20 == 0):
                            await asyncio.sleep(0)
                    elif delay > 0.0:
                        await asyncio.sleep(delay)

            if not self._stop_requested and self.bar_index >= total:
                self.status = "COMPLETED"
                if self.latest_frame is not None and self.latest_frame.event_type != "completed":
                    done_frame = self.latest_frame.model_copy(
                        update={"status": "COMPLETED", "event_type": "completed", "changed_alert_id": None}
                    )
                    self.latest_frame = done_frame
                    await self._broadcast_frame(done_frame)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Simulated Live Alerts session %s failed: %s", self.session_id, exc)
            self.status = "ERROR"
            err_frame = self.build_snapshot_frame("error").model_copy(
                update={"status": "ERROR", "error_message": str(exc)}
            )
            self.latest_frame = err_frame
            await self._broadcast_frame(err_frame)


class SimulationManager:
    """Coordinates historical ThetaData loading, active replay sessions, and SQLite run history."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        blackouts: BlackoutConfigLoader,
        loader: Optional[ThetaDataHistoricalLoader] = None,
    ) -> None:
        self._settings = settings
        self._db = db
        self._blackouts = blackouts
        self._loader = loader or ThetaDataHistoricalLoader(settings)
        self._sessions: dict[int, SimulationSession] = {}
        self._live_alert_sessions: dict[str, LiveAlertReplaySession] = {}

    async def ensure_day_cached(
        self,
        ticker: str,
        date_str: str,
        interval: ReplayInterval = "1m",
    ) -> HistoricalDayDataset:
        """Load a trading day from local cache or fetch and persist it from ThetaData."""
        return await self._loader.load_day(ticker, date_str, interval)

    async def start_run(
        self,
        ticker: str,
        date_str: str,
        interval: SimInterval,
        speed: SimSpeed,
    ) -> SimRunRecord:
        dataset = await self._loader.load_day(ticker, date_str, interval)
        created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        record = await self._db.create_sim_run(
            ticker=dataset.ticker,
            sim_date=dataset.sim_date.isoformat(),
            interval=interval,
            total_bars=len(dataset.bars),
            created_at=created_at,
            status="RUNNING",
        )

        session = SimulationSession(
            run_record=record,
            dataset=dataset,
            settings=self._settings,
            db=self._db,
            blackouts=self._blackouts,
            speed=speed,
        )
        # Evict oldest completed simulation sessions to keep RAM bounded
        if len(self._sessions) >= 5:
            for old_id, old_sess in list(self._sessions.items()):
                if old_sess.record.status in ("COMPLETED", "ERROR", "STOPPED") and len(self._sessions) >= 5:
                    self._sessions.pop(old_id, None)
        self._sessions[record.id] = session
        session.start()
        return record

    def get_session(self, run_id: int) -> Optional[SimulationSession]:
        return self._sessions.get(run_id)

    async def control_run(
        self,
        run_id: int,
        action: SimControlAction,
        speed: Optional[SimSpeed] = None,
    ) -> Optional[SimRunRecord]:
        session = self._sessions.get(run_id)
        if session is None:
            return None
        return await session.apply_control(action, speed=speed)

    async def get_run_detail(self, run_id: int) -> Optional[SimRunDetail]:
        record = await self._db.get_sim_run(run_id)
        if record is None:
            return None
        positions = await self._db.get_sim_positions(run_id)
        alerts = await self._db.get_sim_alerts(run_id)
        session = self._sessions.get(run_id)
        return SimRunDetail(
            summary=session.summary if session else record,
            positions=positions,
            alerts=alerts,
            candles=list(session.emitted_candles) if session else [],
            latest_state=session.latest_state if session else None,
        )

    async def shutdown(self) -> None:
        for session in list(self._sessions.values()):
            await session.stop()
        self._sessions.clear()
        for replay_session in list(self._live_alert_sessions.values()):
            await replay_session.stop()
        self._live_alert_sessions.clear()

    async def start_live_alert_replay(
        self,
        ticker: str,
        date_str: str,
        speed: SimLiveAlertSpeed = "5x",
        resolution: SimLiveAlertResolution = "5s",
        strategy_mode: LiveStrategyMode = "BOTH",
    ) -> SimLiveAlertSessionInfo:
        t_upper = ticker.strip().upper()
        if not TICKER_PATTERN.fullmatch(t_upper):
            raise SimulationDataError(
                f"Invalid ticker symbol '{ticker}'. Enter a valid equity, ETF, or index ticker (e.g. SPX, SPY, TSLA).",
                status_code=400,
            )
        try:
            sim_date = date.fromisoformat(date_str)
        except ValueError as exc:
            raise SimulationDataError(
                f"Invalid date '{date_str}'. Expected YYYY-MM-DD format.",
                status_code=400,
            ) from exc

        data_source: SimLiveAlertDataSource = "HISTORICAL"
        dataset: Optional[HistoricalDayDataset] = None
        ticks_dir = self._settings.resolved_live_ticks_dir

        if resolution == "5s" and has_recorded_live_day(ticks_dir, t_upper, sim_date.isoformat()):
            rec_slices = await asyncio.to_thread(
                load_recorded_live_slices,
                ticks_dir,
                t_upper,
                sim_date.isoformat(),
                ThetaDataHistoricalLoader._reprice_chain_delta_gamma,
            )
            if rec_slices:
                bars = [
                    HistoricalBarSlice(
                        timestamp_utc=ts_utc,
                        candle=CandleBar(
                            time=int(ts_utc.timestamp()),
                            open=spot,
                            high=spot,
                            low=spot,
                            close=spot,
                        ),
                        spot=spot,
                        vix=vix,
                        vix1d=vix1d,
                        chain=chain_df,
                    )
                    for ts_utc, spot, vix, vix1d, chain_df in rec_slices
                ]
                dataset = HistoricalDayDataset(
                    ticker=t_upper,
                    sim_date=sim_date,
                    interval="5s",
                    bars=bars,
                )
                data_source = "RECORDED_LIVE"

        if dataset is None:
            dataset = await self._loader.load_day(ticker, date_str, resolution)

        # Keep memory bounded by stopping oldest replay session when exceeding 5 active sessions
        while len(self._live_alert_sessions) >= 5:
            oldest_key = next(iter(self._live_alert_sessions))
            old_session = self._live_alert_sessions.pop(oldest_key)
            await old_session.stop()

        session_id = uuid.uuid4().hex[:12]
        replay = LiveAlertReplaySession(
            session_id=session_id,
            dataset=dataset,
            settings=self._settings,
            blackouts=self._blackouts,
            speed=speed,
            resolution=resolution,
            strategy_mode=strategy_mode,
            data_source=data_source,
            contract_quote_loader=getattr(self._loader, "load_contract_quotes_5s", None),
        )
        self._live_alert_sessions[session_id] = replay
        replay.start()
        return replay.get_info()

    def get_live_alert_session(self, session_id: str) -> Optional[LiveAlertReplaySession]:
        return self._live_alert_sessions.get(session_id)

    async def control_live_alert_replay(
        self,
        session_id: str,
        action: SimLiveAlertControlAction,
        speed: Optional[SimLiveAlertSpeed] = None,
    ) -> Optional[SimLiveAlertSessionInfo]:
        replay = self._live_alert_sessions.get(session_id)
        if replay is None:
            return None
        return await replay.apply_control(action, speed=speed)

    async def _run_iron_condor_backtest(
        self,
        dataset: HistoricalDayDataset,
        sim_date_iso: str,
        interval: SimInterval,
        regime_mode: BacktestRegimeMode,
        execution_mode: BacktestExecutionMode,
        blackout_windows: list,
        include_series: bool,
    ) -> LongOtmBacktestResponse:
        """Run 2-tranche (Morning + Afternoon) 10-wide 0DTE Cash-Settled Iron Condor backtest."""
        tracker = IntradayContextTracker(momentum_lookback=self._settings.momentum_lookback_bars)
        morning_min = parse_hhmm_minutes(self._settings.ic_morning_entry_cst, 585)
        afternoon_min = parse_hhmm_minutes(self._settings.ic_afternoon_entry_cst, 765)
        window_mins = max(1, int(self._settings.ic_entry_window_minutes))
        skip_fomc = is_fomc_decision_date(sim_date_iso)
        skip_thu = bool(self._settings.ic_skip_thursday and is_thursday_date(sim_date_iso))
        skip_me = bool(self._settings.ic_skip_month_end and is_month_end_trading_date(sim_date_iso))
        skip_nfp_am = bool(self._settings.ic_skip_nfp_morning and is_nfp_friday_date(sim_date_iso))
        morning_closes_ic: list[float] = []
        morning_short_range_ic: Optional[tuple[float, float]] = None
        open_vix_ic: Optional[float] = None

        candles_out: list[CandleBar] = []
        indicators_out: list[BacktestIndicatorPoint] = []
        cw_samples: list[float] = []
        pw_samples: list[float] = []
        flip_samples: list[float] = []

        open_tranches: list[dict[str, Any]] = []
        fired_tranches: set[str] = set()
        last_cst_str = "15:00 CST"
        last_bar_epoch = 0
        last_spot = 0.0

        for idx, bar in enumerate(dataset.bars):
            if idx > 0 and idx % 25 == 0:
                await asyncio.sleep(0)

            bar_epoch = float(bar.timestamp_utc.timestamp())
            local_cst = bar.timestamp_utc.astimezone(CENTRAL_TZ)
            mins_cst = local_cst.hour * 60 + local_cst.minute
            bar_cst_str = local_cst.strftime("%H:%M CST")
            last_cst_str = bar_cst_str
            last_bar_epoch = int(bar_epoch)
            last_spot = round(bar.spot, 2)

            if include_series:
                ctx = tracker.update(
                    timestamp_utc=bar.timestamp_utc,
                    open_px=bar.candle.open,
                    high_px=bar.candle.high,
                    low_px=bar.candle.low,
                    close_px=bar.spot,
                    vix1d=bar.vix1d,
                    chain=bar.chain,
                )
                candles_out.append(bar.candle)
                indicators_out.append(
                    BacktestIndicatorPoint(
                        time=bar.candle.time,
                        ema9=round(ctx.ema9, 2),
                        ema21=round(ctx.ema21, 2),
                        twap=round(ctx.twap, 2),
                    )
                )

            if open_vix_ic is None and bar.vix > 0.0:
                open_vix_ic = float(bar.vix)
            if mins_cst <= morning_min:
                morning_closes_ic.append(float(bar.spot))

            in_morning = (
                "MORNING" not in fired_tranches
                and not skip_nfp_am
                and morning_min <= mins_cst < (morning_min + window_mins)
            )
            in_afternoon = (
                "AFTERNOON" not in fired_tranches
                and afternoon_min <= mins_cst < (afternoon_min + window_mins)
            )

            need_gex = include_series or in_morning or in_afternoon
            if not need_gex:
                continue

            gex_metrics = compute_gex_metrics(bar.chain, bar.spot)
            if include_series and gex_metrics.net_gex != 0.0 and gex_metrics.call_wall > 0.0:
                cw_samples.append(gex_metrics.call_wall)
                pw_samples.append(gex_metrics.put_wall)
                flip_samples.append(gex_metrics.gamma_flip)

            if skip_fomc or skip_thu or skip_me or not (in_morning or in_afternoon):
                continue

            # G3+ Morning / Afternoon guards matching iron_condor.py & LiveAlertReplaySession
            if in_morning and self._settings.ic_max_morning_eff_ratio > 0.0 and len(morning_closes_ic) >= 5:
                ker = compute_kaufman_efficiency_ratio(morning_closes_ic)
                if ker > self._settings.ic_max_morning_eff_ratio:
                    fired_tranches.add("MORNING")
                    continue
            if in_afternoon:
                if (
                    self._settings.ic_afternoon_skip_morning_breach
                    and morning_short_range_ic is not None
                    and (bar.spot <= morning_short_range_ic[0] or bar.spot >= morning_short_range_ic[1])
                ):
                    fired_tranches.add("AFTERNOON")
                    continue
                if (
                    self._settings.ic_afternoon_max_vix_chg > 0.0
                    and open_vix_ic is not None
                    and (bar.vix - open_vix_ic) > self._settings.ic_afternoon_max_vix_chg
                ):
                    fired_tranches.add("AFTERNOON")
                    continue
                if self._settings.ic_require_contango and bar.vix > 0.0 and bar.vix1d >= bar.vix:
                    fired_tranches.add("AFTERNOON")
                    continue

            time_cb = check_time_blackout_breakers(
                timestamp_utc=bar.timestamp_utc,
                blackout_windows=blackout_windows,
            )
            if time_cb.active:
                continue

            regime = evaluate_volatility_regime(gex_metrics.net_gex, bar.vix, bar.vix1d)
            entry_panic = is_panic_volatility(
                bar.vix, bar.vix1d, self._settings.long_otm_panic_vix1d_threshold
            )
            entry_sub_regime = (
                f"{'NEG_GEX' if gex_metrics.net_gex < 0.0 else 'POS_GEX'} + "
                f"{'PANIC_VOL' if entry_panic else 'CALM_CONTANGO'}"
            )

            for tranche_name, active, d_min, d_max, entry_lbl in (
                (
                    "MORNING",
                    in_morning,
                    self._settings.ic_morning_delta_min,
                    self._settings.ic_morning_delta_max,
                    self._settings.ic_morning_entry_cst,
                ),
                (
                    "AFTERNOON",
                    in_afternoon,
                    self._settings.ic_afternoon_delta_min,
                    self._settings.ic_afternoon_delta_max,
                    self._settings.ic_afternoon_entry_cst,
                ),
            ):
                if not active:
                    continue
                # Regime gate: Morning requires Calm Contango (VIX1D < VIX & < 26); Afternoon allows non-crisis (< 30)
                if regime_mode == "ALL_REGIMES":
                    allowed = True
                elif regime_mode == "POS_GEX_ONLY":
                    allowed = is_pos_gex_regime(gex_metrics.net_gex)
                elif regime_mode == "SWEET_SPOT_ONLY":
                    allowed = is_sweet_spot_regime(
                        gex_metrics.net_gex,
                        bar.vix,
                        bar.vix1d,
                        self._settings.long_otm_panic_vix1d_threshold,
                    )
                elif regime_mode == "TREND_VOLATILE_ONLY":
                    allowed = regime == "TREND_VOLATILE"
                else:
                    if tranche_name == "MORNING":
                        allowed = bar.vix1d < bar.vix and bar.vix1d < 26.0
                    else:
                        allowed = bar.vix1d < self._settings.long_otm_panic_vix1d_threshold
                if not allowed:
                    continue

                setup = select_iron_condor(
                    chain=bar.chain,
                    spot=bar.spot,
                    ticker=dataset.ticker,
                    tranche=tranche_name,  # type: ignore[arg-type]
                    wing_width=self._settings.ic_wing_width,
                    delta_min=d_min,
                    delta_max=d_max,
                    min_side_credit=self._settings.ic_min_side_credit,
                    entry_label=entry_lbl,
                )
                if setup is None:
                    continue
                fired_tranches.add(tranche_name)
                open_tranches.append(
                    {
                        "setup": setup,
                        "entry_spot": round(bar.spot, 2),
                        "entry_time_et": bar_cst_str,
                        "entry_epoch": int(bar_epoch),
                        "regime": regime,
                        "sub_regime": entry_sub_regime,
                        "panic_mode": entry_panic,
                    }
                )

        # Cash-settle all opened tranches at 15:00 CST final RTH print (zero exit slippage/fees)
        closed_rows: list[LongOtmTradeRow] = []
        entry_fees = 4.0 * float(self._settings.ic_fee_per_leg)
        for item in open_tranches:
            setup = item["setup"]
            settle_val = compute_iron_condor_settlement(
                setup.put_short_strike,
                setup.put_long_strike,
                setup.call_short_strike,
                setup.call_long_strike,
                last_spot,
            )
            pnl = round(setup.total_credit_mid - settle_val, 2)
            pnl_pct = round((pnl / setup.max_risk) * 100.0, 1) if setup.max_risk > 0 else 0.0
            est_net_contract = round(
                (setup.total_credit_limit - settle_val) * 100.0 - entry_fees,
                2,
            )
            closed_rows.append(
                LongOtmTradeRow(
                    ticker=dataset.ticker,
                    strategy="IRON_CONDOR",
                    contract=setup.contract,
                    expiration=setup.expiration,
                    strike=setup.put_short_strike,
                    delta=setup.put_short_delta,
                    ticker_price_at_alert=item["entry_spot"],
                    entry_price=setup.total_credit_mid,
                    exit_price=settle_val,
                    profit_loss=pnl,
                    profit_loss_pct=pnl_pct,
                    profit_loss_contract=round(pnl * 100.0, 2),
                    estimated_net_pnl_contract=est_net_contract,
                    max_risk_contract=round(setup.max_risk * 100.0, 2),
                    entry_time_et=item["entry_time_et"],
                    exit_time_et=last_cst_str,
                    exit_reason="EXPIRATION",
                    entry_epoch=item["entry_epoch"],
                    exit_epoch=last_bar_epoch,
                    exit_spot=last_spot,
                    conviction_score=None,
                    signal_reasons=setup.signal_reasons,
                    panic_mode=item["panic_mode"],
                    regime=item["regime"],
                    sub_regime=item["sub_regime"],
                    trade_date=sim_date_iso,
                )
            )

        session_levels = (
            BacktestSessionLevels(
                call_wall=round(float(median(cw_samples)), 2),
                put_wall=round(float(median(pw_samples)), 2),
                gamma_flip=round(float(median(flip_samples)), 2),
            )
            if (include_series and cw_samples)
            else None
        )

        total_trades = len(closed_rows)
        wins = sum(1 for r in closed_rows if r.profit_loss > 0)
        losses = sum(1 for r in closed_rows if r.profit_loss < 0)
        win_rate = round((wins / total_trades) * 100.0, 1) if total_trades > 0 else 0.0
        net_pnl = round(sum(r.profit_loss for r in closed_rows), 2)
        net_pnl_contract = round(sum(r.profit_loss_contract for r in closed_rows), 2)
        est_net_total = round(
            sum(float(r.estimated_net_pnl_contract or 0.0) for r in closed_rows), 2
        )

        return LongOtmBacktestResponse(
            ticker=dataset.ticker,
            sim_date=sim_date_iso,
            interval=interval,
            regime_mode=regime_mode,
            execution_mode=execution_mode,
            strategy_mode="IRON_CONDOR",
            total_bars=len(dataset.bars),
            summary=LongOtmBacktestSummary(
                total_trades=total_trades,
                wins=wins,
                losses=losses,
                win_rate_pct=win_rate,
                tp_hits=0,
                sl_hits=0,
                trailing_stops=0,
                time_stops=0,
                eod_closes=total_trades,
                net_pnl=net_pnl,
                net_pnl_contract=net_pnl_contract,
                estimated_net_pnl_contract=est_net_total,
            ),
            trades=closed_rows,
            candles=candles_out,
            indicators=indicators_out,
            session_levels=session_levels,
        )

    async def run_long_otm_backtest(
        self,
        ticker: str,
        date_str: str,
        interval: SimInterval = "1m",
        regime_mode: Optional[BacktestRegimeMode] = None,
        execution_mode: BacktestExecutionMode = "PURE_1M",
        strategy_mode: AlertStrategyMode = "LONG_OTM",
        include_series: bool = True,
    ) -> LongOtmBacktestResponse:
        """Run an isolated 0DTE Iron Condor or Long OTM backtest via ThetaData."""
        resolved_regime_mode: BacktestRegimeMode = (
            regime_mode
            if regime_mode is not None
            else (
                "CALM_CONTANGO_ONLY"
                if strategy_mode == "IRON_CONDOR"
                else self._settings.long_otm_default_regime_mode  # type: ignore[assignment]
            )
        )
        regime_mode = resolved_regime_mode
        dataset = await self._loader.load_day(ticker, date_str, interval)
        sim_date_iso = dataset.sim_date.isoformat()
        blackout_windows = await self._blackouts.get_windows()

        if strategy_mode == "IRON_CONDOR":
            return await self._run_iron_condor_backtest(
                dataset=dataset,
                sim_date_iso=sim_date_iso,
                interval=interval,
                regime_mode=regime_mode,
                execution_mode=execution_mode,
                blackout_windows=blackout_windows,
                include_series=include_series,
            )

        tracker = IntradayContextTracker(momentum_lookback=self._settings.momentum_lookback_bars)
        min_warmup = (
            self._settings.long_otm_min_warmup_bars
            if interval == "1m"
            else min(5, self._settings.long_otm_min_warmup_bars)
        )
        open_trade: Optional[dict[str, Any]] = None
        cooldown_until_epoch = 0.0
        daily_trades = 0
        consecutive_losses = 0
        closed_rows: list[LongOtmTradeRow] = []
        candles_out: list[CandleBar] = []
        indicators_out: list[BacktestIndicatorPoint] = []
        cw_samples: list[float] = []
        pw_samples: list[float] = []
        flip_samples: list[float] = []

        def _extract_leg_bid_ask(
            chain_df: pl.DataFrame,
            exp_str: str,
            right_letter: str,
            strike_px: float,
        ) -> Optional[tuple[float, float]]:
            if chain_df.is_empty():
                return None
            leg = (
                chain_df.with_columns(
                    pl.col("right").str.to_uppercase().str.slice(0, 1).alias("norm_right"),
                )
                .filter(
                    (pl.col("expiration") == exp_str)
                    & (pl.col("norm_right") == right_letter)
                    & (pl.col("strike") == strike_px)
                )
            )
            if leg.is_empty():
                return None
            bid_v = max(0.0, round(float(leg.select(pl.col("bid").last()).item() or 0.0), 2))
            ask_v = max(bid_v, round(float(leg.select(pl.col("ask").last()).item() or bid_v), 2))
            return bid_v, ask_v

        rt_fees_contract = 2.0 * float(self._settings.long_otm_fee_per_leg)

        def _build_closed_row(
            state: dict[str, Any],
            exit_price: float,
            exit_bid: float,
            exit_time_et: str,
            exit_reason: BacktestExitReason,
            exit_epoch: int,
            exit_spot: float,
        ) -> LongOtmTradeRow:
            pos: TrackedPosition = state["pos"]
            entry_price = round(pos.entry_credit, 2)
            exit_px = round(exit_price, 2)
            pnl = round(exit_px - entry_price, 2)
            pnl_pct = round((pnl / entry_price) * 100.0, 1) if entry_price > 0 else 0.0
            est_exit = exit_px if exit_reason == "TAKE_PROFIT" else round(max(0.0, exit_bid), 2)
            est_net_contract = round((est_exit - entry_price) * 100.0 - rt_fees_contract, 2)
            opt_letter = "C" if pos.strategy == "LONG_CALL" else "P"
            strike_fmt = f"{pos.long_strike:g}"
            return LongOtmTradeRow(
                ticker=pos.ticker,
                strategy=pos.strategy,  # type: ignore[arg-type]
                contract=f"{pos.ticker} {strike_fmt} {opt_letter}",
                expiration=pos.expiration,
                strike=pos.long_strike,
                delta=pos.short_delta,
                ticker_price_at_alert=state["alert_spot"],
                entry_price=entry_price,
                exit_price=exit_px,
                profit_loss=pnl,
                profit_loss_pct=pnl_pct,
                profit_loss_contract=round(pnl * 100.0, 2),
                estimated_net_pnl_contract=est_net_contract,
                max_risk_contract=round(entry_price * 100.0, 2),
                entry_time_et=state["entry_time_et"],
                exit_time_et=exit_time_et,
                exit_reason=exit_reason,
                entry_epoch=int(state["entry_epoch"]),
                exit_epoch=int(exit_epoch),
                exit_spot=round(exit_spot, 2),
                conviction_score=state.get("conviction_score"),
                signal_reasons=state.get("signal_reasons", []),
                panic_mode=bool(state.get("panic_mode", False)),
                regime=state.get("regime"),
                sub_regime=state.get("sub_regime"),
                trade_date=sim_date_iso,
            )

        trigger_to_reason: dict[str, BacktestExitReason] = {
            "EXIT_TAKE_PROFIT": "TAKE_PROFIT",
            "EXIT_STOP_LOSS": "STOP_LOSS",
            "EXIT_TRAILING_STOP": "TRAILING_STOP",
            "EXIT_TIME_STOP": "TIME_STOP",
        }

        def _close_open_trade(
            fill_price: float,
            exit_bid: float,
            exit_time_str: str,
            exit_reason: BacktestExitReason,
            exit_epoch_int: int,
            exit_spot_px: float,
            exit_ts_epoch: float,
        ) -> None:
            nonlocal open_trade, cooldown_until_epoch, consecutive_losses
            assert open_trade is not None
            row = _build_closed_row(
                open_trade,
                fill_price,
                exit_bid,
                exit_time_str,
                exit_reason,
                exit_epoch_int,
                exit_spot_px,
            )
            closed_rows.append(row)
            open_trade = None
            cd_mins = (
                self._settings.long_otm_cooldown_tp_minutes
                if row.profit_loss >= 0
                else self._settings.long_otm_cooldown_sl_minutes
            )
            cooldown_until_epoch = exit_ts_epoch + cd_mins * 60.0
            if row.profit_loss < 0:
                consecutive_losses += 1
            else:
                consecutive_losses = 0

        last_et_time = "15:00 CST"
        last_bar_epoch = 0
        last_spot = 0.0
        for idx, bar in enumerate(dataset.bars):
            if idx > 0 and idx % 25 == 0:
                await asyncio.sleep(0)

            bar_epoch = float(bar.timestamp_utc.timestamp())
            bar_et_str = bar.timestamp_utc.astimezone(CENTRAL_TZ).strftime("%H:%M CST")
            last_et_time = bar_et_str
            last_bar_epoch = int(bar_epoch)
            last_spot = round(bar.spot, 2)

            # 1. Reprice active OTM position (Uncapped Convexity Trail / -30% SL / 30m Time Stop)
            if open_trade is not None:
                pos: TrackedPosition = open_trade["pos"]
                opt_r = "C" if pos.strategy == "LONG_CALL" else "P"
                bar_ba = _extract_leg_bid_ask(bar.chain, pos.expiration, opt_r, pos.long_strike)
                if bar_ba is not None:
                    open_trade["last_bid"] = bar_ba[0]
                q5s: dict[int, float] = open_trade.get("q5s") or {}
                q5s_keys: list[int] = open_trade.get("q5s_keys") or []
                if execution_mode == "HYBRID" and interval == "1m" and q5s:
                    last_checked = float(open_trade.get("last_checked_epoch", open_trade["opened_epoch"]))
                    for ep in q5s_keys:
                        if ep <= last_checked:
                            continue
                        if ep > bar_epoch:
                            break
                        mark = max(0.0, round(float(q5s[ep]), 2))
                        held_minutes = max(0.0, (ep - open_trade["opened_epoch"]) / 60.0)
                        trig_reason: Optional[BacktestExitReason] = None
                        fill_price = mark
                        if pos.take_profit > 0.0 and mark >= pos.take_profit:
                            trig_reason = "TAKE_PROFIT"
                            fill_price = min(mark, pos.take_profit)
                        elif mark <= pos.stop_loss:
                            trig_reason = "STOP_LOSS"
                        else:
                            effective_peak = max(open_trade["peak_mark"], mark)
                            if (
                                pos.entry_credit > 0.0
                                and effective_peak >= pos.entry_credit * self._settings.long_otm_trailing_arm_multiplier
                            ):
                                s2_arm = self._settings.long_otm_trailing_stage2_arm_multiplier
                                eff_pb = (
                                    self._settings.long_otm_trailing_stage2_pullback_pct
                                    if (s2_arm > 1.0 and effective_peak >= pos.entry_credit * s2_arm)
                                    else self._settings.long_otm_trailing_pullback_pct
                                )
                                trail_stop = round(
                                    max(
                                        pos.entry_credit * self._settings.long_otm_trailing_floor_multiplier,
                                        effective_peak * (1.0 - eff_pb),
                                    ),
                                    2,
                                )
                                if mark <= trail_stop:
                                    trig_reason = "TRAILING_STOP"
                            if (
                                trig_reason is None
                                and self._settings.long_otm_time_stop_minutes > 0
                                and held_minutes >= float(self._settings.long_otm_time_stop_minutes)
                                and mark < pos.entry_credit
                            ):
                                trig_reason = "TIME_STOP"

                        open_trade["peak_mark"] = max(open_trade["peak_mark"], mark)
                        pnl, pnl_pct = compute_position_pnl(pos, mark)
                        pos = pos.model_copy(
                            update={
                                "current_mark": mark,
                                "unrealized_pnl": pnl,
                                "pnl_pct_of_max": pnl_pct,
                            }
                        )
                        open_trade["pos"] = pos
                        if trig_reason is not None:
                            exit_time_cst = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ).strftime(
                                "%H:%M:%S CST"
                            )
                            est_bid_5s = (
                                fill_price
                                if trig_reason == "TAKE_PROFIT"
                                else max(0.0, round(fill_price - 0.5 * float(open_trade.get("entry_spread", 0.15)), 2))
                            )
                            _close_open_trade(
                                fill_price,
                                est_bid_5s,
                                exit_time_cst,
                                trig_reason,
                                int(ep),
                                bar.spot,
                                float(ep),
                            )
                            break
                    if open_trade is not None:
                        open_trade["last_checked_epoch"] = bar_epoch
                else:
                    held_minutes = max(0.0, (bar_epoch - open_trade["opened_epoch"]) / 60.0)
                    current_mark, trigger = evaluate_mechanical_exit(
                        pos,
                        bar.chain,
                        peak_mark=open_trade["peak_mark"],
                        held_minutes=held_minutes,
                        trailing_arm_multiplier=self._settings.long_otm_trailing_arm_multiplier,
                        trailing_pullback_pct=self._settings.long_otm_trailing_pullback_pct,
                        trailing_floor_multiplier=self._settings.long_otm_trailing_floor_multiplier,
                        trailing_stage2_arm_multiplier=self._settings.long_otm_trailing_stage2_arm_multiplier,
                        trailing_stage2_pullback_pct=self._settings.long_otm_trailing_stage2_pullback_pct,
                        time_stop_minutes=self._settings.long_otm_time_stop_minutes,
                    )
                    open_trade["peak_mark"] = max(open_trade["peak_mark"], current_mark)
                    if trigger in trigger_to_reason:
                        exit_reason = trigger_to_reason[trigger]
                        fill_price = (
                            min(current_mark, pos.take_profit)
                            if trigger == "EXIT_TAKE_PROFIT" and pos.take_profit > 0.0
                            else current_mark
                        )
                        exit_bid_1m = (
                            fill_price
                            if exit_reason == "TAKE_PROFIT"
                            else float(open_trade.get("last_bid", max(0.0, fill_price - 0.5 * float(open_trade.get("entry_spread", 0.15)))))
                        )
                        _close_open_trade(
                            fill_price,
                            exit_bid_1m,
                            bar_et_str,
                            exit_reason,
                            int(bar_epoch),
                            bar.spot,
                            bar_epoch,
                        )
                    else:
                        pnl, pnl_pct = compute_position_pnl(pos, current_mark)
                        open_trade["pos"] = pos.model_copy(
                            update={
                                "current_mark": current_mark,
                                "unrealized_pnl": pnl,
                                "pnl_pct_of_max": pnl_pct,
                            }
                        )

            pdh_bt, pdl_bt = load_prior_day_high_low(
                self._settings.resolved_cache_dir, dataset.ticker, sim_date_iso
            )
            ctx = tracker.update(
                timestamp_utc=bar.timestamp_utc,
                open_px=bar.candle.open,
                high_px=bar.candle.high,
                low_px=bar.candle.low,
                close_px=bar.spot,
                vix1d=bar.vix1d,
                chain=bar.chain,
                prev_day_high=pdh_bt,
                prev_day_low=pdl_bt,
            )

            if include_series:
                candles_out.append(bar.candle)
                indicators_out.append(
                    BacktestIndicatorPoint(
                        time=bar.candle.time,
                        ema9=round(ctx.ema9, 2),
                        ema21=round(ctx.ema21, 2),
                        twap=round(ctx.twap, 2),
                    )
                )

            gex_metrics = compute_gex_metrics(bar.chain, bar.spot)
            if include_series and gex_metrics.net_gex != 0.0 and gex_metrics.call_wall > 0.0:
                cw_samples.append(gex_metrics.call_wall)
                pw_samples.append(gex_metrics.put_wall)
                flip_samples.append(gex_metrics.gamma_flip)

            regime = evaluate_volatility_regime(gex_metrics.net_gex, bar.vix, bar.vix1d)
            time_cb = check_time_blackout_breakers(
                timestamp_utc=bar.timestamp_utc,
                blackout_windows=blackout_windows,
            )

            # 2. Scan for high-conviction OTM LONG_CALL / LONG_PUT only (single pos + cooldown + 2-loss halt)
            regime_allowed = is_long_otm_regime_allowed(
                regime_mode,
                regime,
                gex_metrics.net_gex,
                bar.vix,
                bar.vix1d,
                self._settings.long_otm_panic_vix1d_threshold,
            )

            if (
                open_trade is None
                and bar_epoch >= cooldown_until_epoch
                and daily_trades < self._settings.long_otm_max_daily_trades
                and consecutive_losses < self._settings.long_otm_max_consecutive_losses
                and not time_cb.active
                and regime_allowed
            ):
                prev_day_high, prev_day_low = load_prior_day_high_low(
                    self._settings.resolved_cache_dir, dataset.ticker, sim_date_iso
                )
                ticket = select_long_otm_option(
                    chain=bar.chain,
                    spot=bar.spot,
                    gex=gex_metrics,
                    momentum=ctx.momentum,
                    delta_min=self._settings.long_otm_delta_min,
                    delta_max=self._settings.long_otm_delta_max,
                    max_spread_ratio=self._settings.long_otm_max_spread_ratio,
                    take_profit_multiplier=self._settings.long_otm_take_profit_multiplier,
                    stop_loss_multiplier=self._settings.long_otm_stop_loss_multiplier,
                    context=ctx,
                    timestamp_utc=bar.timestamp_utc,
                    ticker=dataset.ticker,
                    min_conviction_score=self._settings.long_otm_min_conviction_score,
                    max_theta_15m_pct=self._settings.long_otm_max_theta_15m_pct,
                    max_mom_atr=self._settings.long_otm_max_mom_atr,
                    max_twap_em_ratio=self._settings.long_otm_max_twap_em_ratio,
                    entry_start_et=self._settings.long_otm_entry_start_et,
                    entry_cutoff_et=self._settings.long_otm_entry_cutoff_et,
                    min_warmup_bars=min_warmup,
                    vix=bar.vix,
                    vix1d=bar.vix1d,
                    panic_vix1d_threshold=self._settings.long_otm_panic_vix1d_threshold,
                    panic_min_conviction_score=self._settings.long_otm_panic_min_conviction_score,
                    panic_stop_loss_multiplier=self._settings.long_otm_panic_stop_loss_multiplier,
                    require_level_conquest=self._settings.long_otm_require_level_conquest,
                    prev_day_high=prev_day_high,
                    prev_day_low=prev_day_low,
                    min_close_strength=self._settings.long_otm_min_close_strength,
                    min_ker15=self._settings.long_otm_min_ker15,
                    max_vix1d=self._settings.long_otm_max_vix1d,
                    min_norm_gamma_per_dollar=self._settings.long_otm_min_norm_gamma_per_dollar,
                )
                if ticket is not None:
                    daily_trades += 1
                    entry_panic = is_panic_volatility(
                        bar.vix, bar.vix1d, self._settings.long_otm_panic_vix1d_threshold
                    )
                    entry_sub_regime = (
                        f"{'NEG_GEX' if gex_metrics.net_gex < 0.0 else 'POS_GEX'} + "
                        f"{'PANIC_VOL' if entry_panic else 'CALM_CONTANGO'}"
                    )
                    opt_letter = "C" if ticket.strategy == "LONG_CALL" else "P"
                    entry_ba = _extract_leg_bid_ask(bar.chain, ticket.expiration, opt_letter, ticket.long_strike)
                    entry_spread = round(max(0.0, entry_ba[1] - entry_ba[0]), 2) if entry_ba is not None else 0.15
                    entry_bid = entry_ba[0] if entry_ba is not None else max(0.0, round(ticket.max_risk - 0.5 * entry_spread, 2))
                    q5s_map: dict[int, float] = {}
                    if execution_mode == "HYBRID" and interval == "1m":
                        q5s_map = await self._loader.load_contract_quotes_5s(
                            dataset.ticker,
                            dataset.sim_date,
                            ticket.expiration,
                            ticket.long_strike,
                            opt_letter,
                        )
                    open_trade = {
                        "pos": TrackedPosition(
                            id=len(closed_rows) + 1,
                            ticker=dataset.ticker,
                            strategy=ticket.strategy,
                            expiration=ticket.expiration,
                            short_strike=ticket.short_strike,
                            long_strike=ticket.long_strike,
                            short_delta=ticket.short_delta,
                            entry_credit=ticket.max_risk,
                            max_risk=ticket.max_risk,
                            take_profit=ticket.take_profit,
                            stop_loss=ticket.stop_loss,
                            current_mark=ticket.max_risk,
                            unrealized_pnl=0.0,
                            pnl_pct_of_max=0.0,
                            status="OPEN",
                            opened_at=bar.timestamp_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        ),
                        "alert_spot": round(bar.spot, 2),
                        "entry_time_et": bar_et_str,
                        "entry_epoch": int(bar_epoch),
                        "peak_mark": ticket.max_risk,
                        "opened_epoch": bar_epoch,
                        "last_checked_epoch": bar_epoch,
                        "entry_spread": entry_spread,
                        "last_bid": entry_bid,
                        "q5s": q5s_map,
                        "q5s_keys": sorted(q5s_map.keys()) if q5s_map else [],
                        "conviction_score": ticket.conviction_score,
                        "signal_reasons": ticket.signal_reasons,
                        "panic_mode": ticket.panic_mode,
                        "regime": regime,
                        "sub_regime": entry_sub_regime,
                    }

        # 3. Mark any remaining open trade to market at EOD close (16:00 ET)
        if open_trade is not None:
            pos = open_trade["pos"]
            eod_bid = (
                max(0.0, round(pos.current_mark - 0.5 * float(open_trade.get("entry_spread", 0.15)), 2))
                if (execution_mode == "HYBRID" and open_trade.get("q5s"))
                else float(open_trade.get("last_bid", pos.current_mark))
            )
            closed_rows.append(
                _build_closed_row(
                    open_trade,
                    pos.current_mark,
                    eod_bid,
                    last_et_time,
                    "EOD_CLOSE",
                    last_bar_epoch,
                    last_spot,
                )
            )

        session_levels = (
            BacktestSessionLevels(
                call_wall=round(float(median(cw_samples)), 2),
                put_wall=round(float(median(pw_samples)), 2),
                gamma_flip=round(float(median(flip_samples)), 2),
            )
            if (include_series and cw_samples)
            else None
        )

        total_trades = len(closed_rows)
        wins = sum(1 for r in closed_rows if r.profit_loss > 0)
        losses = sum(1 for r in closed_rows if r.profit_loss < 0)
        win_rate = round((wins / total_trades) * 100.0, 1) if total_trades > 0 else 0.0
        tp_hits = sum(1 for r in closed_rows if r.exit_reason == "TAKE_PROFIT")
        sl_hits = sum(1 for r in closed_rows if r.exit_reason == "STOP_LOSS")
        trailing_stops = sum(1 for r in closed_rows if r.exit_reason == "TRAILING_STOP")
        time_stops = sum(1 for r in closed_rows if r.exit_reason == "TIME_STOP")
        eod_closes = sum(1 for r in closed_rows if r.exit_reason == "EOD_CLOSE")
        net_pnl = round(sum(r.profit_loss for r in closed_rows), 2)
        net_pnl_contract = round(sum(r.profit_loss_contract for r in closed_rows), 2)
        est_net_total = round(
            sum(float(r.estimated_net_pnl_contract or 0.0) for r in closed_rows), 2
        )

        return LongOtmBacktestResponse(
            ticker=dataset.ticker,
            sim_date=dataset.sim_date.isoformat(),
            interval=interval,
            regime_mode=regime_mode,
            execution_mode=execution_mode,
            strategy_mode="LONG_OTM",
            total_bars=len(dataset.bars),
            summary=LongOtmBacktestSummary(
                total_trades=total_trades,
                wins=wins,
                losses=losses,
                win_rate_pct=win_rate,
                tp_hits=tp_hits,
                sl_hits=sl_hits,
                trailing_stops=trailing_stops,
                time_stops=time_stops,
                eod_closes=eod_closes,
                net_pnl=net_pnl,
                net_pnl_contract=net_pnl_contract,
                estimated_net_pnl_contract=est_net_total,
            ),
            trades=closed_rows,
            candles=candles_out,
            indicators=indicators_out,
            session_levels=session_levels,
        )

    def validate_range_request(
        self,
        ticker: str,
        start_date_str: str,
        end_date_str: str,
    ) -> tuple[str, list[date]]:
        """Validate ticker and range bounds, returning weekday dates (1..65 trading sessions)."""
        t_upper = ticker.strip().upper()
        if not TICKER_PATTERN.fullmatch(t_upper):
            raise SimulationDataError(
                f"Invalid ticker symbol '{ticker}'. Enter a valid equity, ETF, or index ticker (e.g. SPX, SPY, TSLA).",
                status_code=400,
            )

        try:
            start_dt = date.fromisoformat(start_date_str.strip())
            end_dt = date.fromisoformat(end_date_str.strip())
        except ValueError as exc:
            raise SimulationDataError(
                "Invalid date format. Expected YYYY-MM-DD for start_date and end_date.",
                status_code=400,
            ) from exc

        if start_dt > end_dt:
            raise SimulationDataError(
                f"Start date ({start_dt.isoformat()}) must be on or before end date ({end_dt.isoformat()}).",
                status_code=400,
            )

        today_et = datetime.now(EASTERN_TZ).date()
        if end_dt > today_et:
            today_ct = datetime.now(CENTRAL_TZ).date()
            raise SimulationDataError(
                f"End date ({end_dt.isoformat()}) cannot be in the future (today is {today_ct.isoformat()} CST).",
                status_code=400,
            )

        weekdays: list[date] = []
        cur = start_dt
        while cur <= end_dt:
            if cur.weekday() < 5:
                weekdays.append(cur)
            cur += timedelta(days=1)

        if not weekdays:
            raise SimulationDataError(
                f"Selected range {start_dt.isoformat()} to {end_dt.isoformat()} contains no weekday market sessions.",
                status_code=400,
            )
        if len(weekdays) > 65:
            raise SimulationDataError(
                f"Selected range spans {len(weekdays)} weekdays; maximum allowed is 65 trading days (~3 months).",
                status_code=400,
            )
        return t_upper, weekdays

    async def stream_long_otm_range_backtest(
        self,
        ticker: str,
        dates: list[date],
        interval: SimInterval = "1m",
        regime_mode: Optional[BacktestRegimeMode] = None,
        execution_mode: BacktestExecutionMode = "PURE_1M",
        strategy_mode: AlertStrategyMode = "LONG_OTM",
    ) -> AsyncIterator[dict[str, Any]]:
        """Execute 0DTE Iron Condor or Long OTM backtests day-by-day, streaming NDJSON progress & aggregate metrics."""
        resolved_regime_mode: BacktestRegimeMode = (
            regime_mode
            if regime_mode is not None
            else (
                "CALM_CONTANGO_ONLY"
                if strategy_mode == "IRON_CONDOR"
                else self._settings.long_otm_default_regime_mode  # type: ignore[assignment]
            )
        )
        regime_mode = resolved_regime_mode
        yield {
            "type": "start",
            "ticker": ticker,
            "start_date": dates[0].isoformat(),
            "end_date": dates[-1].isoformat(),
            "interval": interval,
            "regime_mode": regime_mode,
            "execution_mode": execution_mode,
            "strategy_mode": strategy_mode,
            "total_days": len(dates),
            "dates": [d.isoformat() for d in dates],
        }

        all_trades: list[LongOtmTradeRow] = []
        daily_rows: list[DailyBacktestRow] = []
        cum_pnl = 0.0
        completed_days = 0
        skipped_days = 0
        error_days = 0

        for idx, d in enumerate(dates, start=1):
            d_str = d.isoformat()
            cached = self._loader.is_day_cached(ticker, d_str, interval)
            day_trades: list[LongOtmTradeRow] = []

            try:
                res = await self.run_long_otm_backtest(
                    ticker=ticker,
                    date_str=d_str,
                    interval=interval,
                    regime_mode=regime_mode,
                    execution_mode=execution_mode,
                    strategy_mode=strategy_mode,
                    include_series=False,
                )
                completed_days += 1
                day_trades = res.trades
                all_trades.extend(day_trades)

                day_net = round(res.summary.net_pnl, 2)
                cum_pnl = round(cum_pnl + day_net, 2)

                dom_regime: Optional[str] = None
                dom_sub: Optional[str] = None
                if day_trades:
                    reg_counts = Counter(t.regime for t in day_trades if t.regime)
                    sub_counts = Counter(t.sub_regime for t in day_trades if t.sub_regime)
                    dom_regime = reg_counts.most_common(1)[0][0] if reg_counts else None
                    dom_sub = sub_counts.most_common(1)[0][0] if sub_counts else None

                day_row = DailyBacktestRow(
                    date=d_str,
                    status="ok",
                    cached=cached,
                    total_trades=res.summary.total_trades,
                    wins=res.summary.wins,
                    losses=res.summary.losses,
                    win_rate_pct=res.summary.win_rate_pct,
                    net_pnl=day_net,
                    net_pnl_contract=round(day_net * 100.0, 2),
                    estimated_net_pnl_contract=res.summary.estimated_net_pnl_contract,
                    cumulative_pnl=cum_pnl,
                    cumulative_pnl_contract=round(cum_pnl * 100.0, 2),
                    dominant_regime=dom_regime,
                    dominant_sub_regime=dom_sub,
                )
            except SimulationDataError as exc:
                is_holiday_or_empty = (
                    exc.status_code == 400 and "THETADATA_API_KEY" not in exc.message
                )
                status: Literal["skipped", "error"] = "skipped" if is_holiday_or_empty else "error"
                if is_holiday_or_empty:
                    skipped_days += 1
                else:
                    error_days += 1
                day_row = DailyBacktestRow(
                    date=d_str,
                    status=status,
                    cached=cached,
                    reason=exc.message,
                    cumulative_pnl=cum_pnl,
                    cumulative_pnl_contract=round(cum_pnl * 100.0, 2),
                )

            daily_rows.append(day_row)
            yield {
                "type": "day",
                "index": idx,
                "total_days": len(dates),
                "day": day_row.model_dump(),
                "trades": [t.model_dump() for t in day_trades],
            }

        # Aggregate range summary & regime performance breakdown
        total_trades = len(all_trades)
        win_pnls = [t.profit_loss for t in all_trades if t.profit_loss > 0]
        loss_pnls = [t.profit_loss for t in all_trades if t.profit_loss < 0]
        wins = len(win_pnls)
        losses = len(loss_pnls)
        gross_wins = sum(win_pnls)
        gross_losses = abs(sum(loss_pnls))
        net_pnl = round(sum(t.profit_loss for t in all_trades), 2)
        net_pnl_contract = round(net_pnl * 100.0, 2)
        win_rate_pct = round((wins / total_trades) * 100.0, 1) if total_trades > 0 else 0.0
        profit_factor = (
            round(gross_wins / gross_losses, 2)
            if gross_losses > 0
            else (99.99 if gross_wins > 0 else 0.0)
        )
        expectancy = round(net_pnl / total_trades, 2) if total_trades > 0 else 0.0

        peak = 0.0
        running = 0.0
        max_dd = 0.0
        for t in all_trades:
            running += t.profit_loss
            if running > peak:
                peak = running
            dd = peak - running
            if dd > max_dd:
                max_dd = dd
        max_dd = round(max_dd, 2)

        est_net_vals = [
            float(t.estimated_net_pnl_contract)
            for t in all_trades
            if t.estimated_net_pnl_contract is not None
        ]
        est_net_total = (
            round(sum(est_net_vals), 2)
            if (strategy_mode == "IRON_CONDOR" or est_net_vals)
            else None
        )

        ok_with_trades = [d for d in daily_rows if d.status == "ok" and d.total_trades > 0]
        summary = LongOtmRangeBacktestSummary(
            completed_days=completed_days,
            skipped_days=skipped_days,
            error_days=error_days,
            trading_days_with_trades=len(ok_with_trades),
            winning_days=sum(1 for d in ok_with_trades if d.net_pnl > 0),
            losing_days=sum(1 for d in ok_with_trades if d.net_pnl < 0),
            total_trades=total_trades,
            wins=wins,
            losses=losses,
            win_rate_pct=win_rate_pct,
            profit_factor=profit_factor,
            expectancy=expectancy,
            max_drawdown=max_dd,
            max_drawdown_contract=round(max_dd * 100.0, 2),
            tp_hits=sum(1 for t in all_trades if t.exit_reason == "TAKE_PROFIT"),
            sl_hits=sum(1 for t in all_trades if t.exit_reason == "STOP_LOSS"),
            trailing_stops=sum(1 for t in all_trades if t.exit_reason == "TRAILING_STOP"),
            time_stops=sum(1 for t in all_trades if t.exit_reason == "TIME_STOP"),
            eod_closes=sum(
                1 for t in all_trades if t.exit_reason in ("EOD_CLOSE", "EXPIRATION")
            ),
            net_pnl=net_pnl,
            net_pnl_contract=net_pnl_contract,
            estimated_net_pnl_contract=est_net_total,
        )

        grouped: dict[str, list[LongOtmTradeRow]] = defaultdict(list)
        for tr in all_trades:
            grouped[tr.sub_regime or "UNKNOWN"].append(tr)

        breakdown: list[RegimeBreakdownRow] = []
        for sub_key, grp in sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            g_wins = [t.profit_loss for t in grp if t.profit_loss > 0]
            g_losses = [t.profit_loss for t in grp if t.profit_loss < 0]
            g_gw = sum(g_wins)
            g_gl = abs(sum(g_losses))
            g_net = round(sum(t.profit_loss for t in grp), 2)
            g_pf = round(g_gw / g_gl, 2) if g_gl > 0 else (99.99 if g_gw > 0 else 0.0)
            g_reg = grp[0].regime or "TREND_VOLATILE"
            breakdown.append(
                RegimeBreakdownRow(
                    sub_regime=sub_key,
                    regime=g_reg,
                    trades=len(grp),
                    wins=len(g_wins),
                    losses=len(g_losses),
                    win_rate_pct=round((len(g_wins) / len(grp)) * 100.0, 1),
                    profit_factor=g_pf,
                    net_pnl=g_net,
                    net_pnl_contract=round(g_net * 100.0, 2),
                )
            )

        yield {
            "type": "complete",
            "summary": summary.model_dump(),
            "regime_breakdown": [r.model_dump() for r in breakdown],
        }
