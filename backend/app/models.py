from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Optional

import polars as pl
from pydantic import BaseModel, Field

RegimeType = Literal["MEAN_REVERSION", "TREND_VOLATILE"]
StrategyType = Literal["BULL_PUT_SPREAD", "BEAR_CALL_SPREAD", "LONG_CALL", "LONG_PUT", "IRON_CONDOR"]
AlertStrategyMode = Literal["IRON_CONDOR", "LONG_OTM"]
LiveStrategyMode = Literal["BOTH", "IRON_CONDOR", "LONG_OTM"]
TicketStatus = Literal["ACTIONABLE", "BLOCKED", "MONITORING"]
PositionStatus = Literal["OPEN", "CLOSED_TP", "CLOSED_SL", "CLOSED_MANUAL"]
MockScenario = Literal[
    "AUTO",
    "MEAN_REVERSION",
    "TREND_VOLATILE",
    "OPENING_LOCKOUT",
    "BLACKOUT",
]


class GexProfilePoint(BaseModel):
    strike: float
    net_gex: float


class GexMetrics(BaseModel):
    net_gex: float
    call_wall: float
    put_wall: float
    gamma_flip: float
    expected_move: float
    profile: list[GexProfilePoint]


class TradeTicket(BaseModel):
    strategy: StrategyType
    expiration: str
    short_strike: float
    long_strike: float
    short_delta: float
    credit: float
    max_risk: float
    take_profit: float
    stop_loss: float
    status: TicketStatus
    conviction_score: Optional[int] = None
    signal_reasons: list[str] = Field(default_factory=list)
    panic_mode: bool = False


class CircuitBreakerState(BaseModel):
    active: bool
    reason: Optional[str] = None


class MarketStatePayload(BaseModel):
    """Exact WebSocket JSON contract broadcast on WS /ws/market-state."""

    timestamp: str
    ticker: str
    spot: float
    vix: float
    vix1d: float
    regime: RegimeType
    gex: GexMetrics
    active_ticket: Optional[TradeTicket] = None
    circuit_breaker: CircuitBreakerState


class CandleBar(BaseModel):
    time: int = Field(description="Unix timestamp in seconds")
    open: float
    high: float
    low: float
    close: float


class TrackedPosition(BaseModel):
    id: int
    ticker: str
    strategy: StrategyType
    expiration: str
    short_strike: float
    long_strike: float
    short_delta: float
    entry_credit: float
    max_risk: float
    take_profit: float
    stop_loss: float
    current_mark: float
    unrealized_pnl: float
    pnl_pct_of_max: float
    status: PositionStatus
    opened_at: str
    closed_at: Optional[str] = None


class AlertEvent(BaseModel):
    id: Optional[int] = None
    timestamp: str
    ticker: str
    event_type: Literal["NEW_TICKET", "EXIT_TAKE_PROFIT", "EXIT_STOP_LOSS", "MANUAL_CLOSE"]
    strategy: StrategyType
    title: str
    message: str
    details: dict = Field(default_factory=dict)
    webhook_sent: bool = False


class BlackoutWindow(BaseModel):
    name: str
    start: str
    end: str
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class RawMarketSnapshot:
    """Immutable snapshot emitted by IngestionWorker into the Quant/Strategy pipeline."""

    timestamp: datetime
    ticker: str
    spot: float
    vix: float
    vix1d: float
    chain: pl.DataFrame
    simulated_et_override: Optional[datetime] = None
    force_blackout_reason: Optional[str] = None
    source: Literal["MOCK", "THETADATA"] = "MOCK"


SimSpeed = Literal["1x", "5x", "15x", "60x", "INSTANT"]
SimStatus = Literal["IDLE", "LOADING", "RUNNING", "PAUSED", "COMPLETED", "ERROR"]
SimInterval = Literal["1m", "5m"]
SimTicker = Literal["SPX", "SPY"]
SimControlAction = Literal["play", "pause", "reset", "instant"]


class SimStartRequest(BaseModel):
    ticker: SimTicker = "SPX"
    date: str = Field(description="Historical trading date in YYYY-MM-DD format")
    interval: SimInterval = "1m"
    speed: SimSpeed = "5x"


class SimControlRequest(BaseModel):
    action: SimControlAction
    speed: Optional[SimSpeed] = None


class SimRunRecord(BaseModel):
    id: int
    ticker: str
    sim_date: str
    interval: SimInterval
    status: SimStatus
    total_bars: int
    completed_bars: int
    total_alerts: int
    tp_hits: int
    sl_hits: int
    net_pnl: float
    error_message: Optional[str] = None
    created_at: str
    completed_at: Optional[str] = None


class SimFramePayload(BaseModel):
    run_id: int
    status: SimStatus
    bar_index: int
    total_bars: int
    progress_pct: float
    speed: SimSpeed
    market_state: MarketStatePayload
    candle: CandleBar
    positions: list[TrackedPosition]
    alerts: list[AlertEvent]
    summary: SimRunRecord


class SimRunDetail(BaseModel):
    summary: SimRunRecord
    positions: list[TrackedPosition]
    alerts: list[AlertEvent]
    candles: list[CandleBar] = Field(default_factory=list)
    latest_state: Optional[MarketStatePayload] = None


BacktestRegimeMode = Literal[
    "POS_GEX_ONLY",
    "CALM_CONTANGO_ONLY",
    "TREND_VOLATILE_ONLY",
    "SWEET_SPOT_ONLY",
    "ALL_REGIMES",
]
BacktestExitReason = Literal["TAKE_PROFIT", "STOP_LOSS", "TRAILING_STOP", "TIME_STOP", "EOD_CLOSE", "EXPIRATION"]
BacktestExecutionMode = Literal["HYBRID", "PURE_1M"]


class LongOtmBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Historical trading date in YYYY-MM-DD format")
    interval: SimInterval = "1m"
    regime_mode: Optional[BacktestRegimeMode] = None
    execution_mode: BacktestExecutionMode = "PURE_1M"
    strategy_mode: AlertStrategyMode = "LONG_OTM"


class BacktestIndicatorPoint(BaseModel):
    time: int = Field(description="Unix timestamp in seconds")
    ema9: float
    ema21: float
    twap: float


class BacktestSessionLevels(BaseModel):
    call_wall: float
    put_wall: float
    gamma_flip: float


class LongOtmTradeRow(BaseModel):
    ticker: str
    strategy: Literal["LONG_CALL", "LONG_PUT", "IRON_CONDOR"]
    contract: str
    expiration: str
    strike: float
    delta: float
    ticker_price_at_alert: float
    entry_price: float
    exit_price: float
    profit_loss: float
    profit_loss_pct: float
    profit_loss_contract: float
    estimated_net_pnl_contract: Optional[float] = None
    max_risk_contract: Optional[float] = None
    entry_time_et: str
    exit_time_et: str
    exit_reason: BacktestExitReason
    entry_epoch: int = 0
    exit_epoch: int = 0
    exit_spot: float = 0.0
    conviction_score: Optional[int] = None
    signal_reasons: list[str] = Field(default_factory=list)
    panic_mode: bool = False
    regime: Optional[RegimeType] = None
    sub_regime: Optional[str] = None
    trade_date: Optional[str] = None


class LongOtmBacktestSummary(BaseModel):
    total_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    tp_hits: int
    sl_hits: int
    trailing_stops: int = 0
    time_stops: int = 0
    eod_closes: int
    net_pnl: float
    net_pnl_contract: float
    estimated_net_pnl_contract: Optional[float] = None


class LongOtmBacktestResponse(BaseModel):
    ticker: str
    sim_date: str
    interval: SimInterval
    regime_mode: BacktestRegimeMode
    execution_mode: BacktestExecutionMode = "PURE_1M"
    strategy_mode: AlertStrategyMode = "LONG_OTM"
    total_bars: int
    summary: LongOtmBacktestSummary
    trades: list[LongOtmTradeRow]
    candles: list[CandleBar] = Field(default_factory=list)
    indicators: list[BacktestIndicatorPoint] = Field(default_factory=list)
    session_levels: Optional[BacktestSessionLevels] = None


class LongOtmRangeBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: str = Field(description="Range start trading date in YYYY-MM-DD format")
    end_date: str = Field(description="Range end trading date in YYYY-MM-DD format")
    interval: SimInterval = "1m"
    regime_mode: Optional[BacktestRegimeMode] = None
    execution_mode: BacktestExecutionMode = "PURE_1M"
    strategy_mode: AlertStrategyMode = "LONG_OTM"


class DailyBacktestRow(BaseModel):
    date: str
    status: Literal["ok", "skipped", "error"]
    cached: bool = False
    reason: Optional[str] = None
    total_trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    net_pnl: float = 0.0
    net_pnl_contract: float = 0.0
    estimated_net_pnl_contract: Optional[float] = None
    cumulative_pnl: float = 0.0
    cumulative_pnl_contract: float = 0.0
    dominant_regime: Optional[str] = None
    dominant_sub_regime: Optional[str] = None


class RegimeBreakdownRow(BaseModel):
    sub_regime: str
    regime: str
    trades: int
    wins: int
    losses: int
    win_rate_pct: float
    profit_factor: float
    net_pnl: float
    net_pnl_contract: float


class LongOtmRangeBacktestSummary(BaseModel):
    completed_days: int
    skipped_days: int
    error_days: int
    trading_days_with_trades: int
    winning_days: int
    losing_days: int
    total_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    profit_factor: float
    expectancy: float
    max_drawdown: float
    max_drawdown_contract: float
    tp_hits: int
    sl_hits: int
    trailing_stops: int = 0
    time_stops: int = 0
    eod_closes: int
    net_pnl: float
    net_pnl_contract: float
    estimated_net_pnl_contract: Optional[float] = None


LiveAlertStatus = Literal["OPEN", "CLOSED"]
LiveFeedMode = Literal["THETADATA_AUTO", "THETADATA_ON_DEMAND", "MOCK_STANDBY"]
LiveAlertExecutionMode = Literal["HYBRID", "PURE_1M", "LIVE_5S"]


class LiveAlertRecord(BaseModel):
    id: int
    trade_date: str
    triggered_at: str
    ticker: str
    strategy: Literal["LONG_CALL", "LONG_PUT", "IRON_CONDOR"]
    contract: str
    expiration: str
    strike: float
    delta: float
    macro_regime: RegimeType
    sub_regime: str
    ticker_price_at_alert: float
    entry_price: float
    take_profit: float
    stop_loss: float
    exit_price: Optional[float] = None
    exit_spot: Optional[float] = None
    profit_loss: Optional[float] = None
    profit_loss_pct: Optional[float] = None
    profit_loss_contract: Optional[float] = None
    exit_reason: Optional[BacktestExitReason] = None
    closed_at: Optional[str] = None
    conviction_score: Optional[int] = None
    signal_reasons: list[str] = Field(default_factory=list)
    panic_mode: bool = False
    status: LiveAlertStatus = "OPEN"


class LiveTickerTelemetry(BaseModel):
    ticker: str
    spot: float
    vix: float
    vix1d: float
    net_gex: float
    macro_regime: RegimeType
    sub_regime: str
    warmup_bars: int
    warmup_ready: bool
    greeks_tier: Optional[str] = None
    updated_at: str


class LiveSessionStatus(BaseModel):
    active: bool
    session_date: str
    session_window: str = "08:30 AM – 03:00 PM CST"
    current_time_cst: str
    feed_mode: LiveFeedMode
    feed_active: bool
    execution_mode: LiveAlertExecutionMode = "HYBRID"
    strategy_mode: LiveStrategyMode = "BOTH"
    monitored_tickers: list[str] = Field(default_factory=list)
    last_poll_at: Optional[str] = None
    last_error: Optional[str] = None
    tickers: dict[str, LiveTickerTelemetry] = Field(default_factory=dict)


class LiveAlertsSummary(BaseModel):
    total_alerts: int
    open_alerts: int
    closed_alerts: int
    wins: int
    losses: int
    win_rate_pct: float
    net_pnl: float
    net_pnl_contract: float


class LiveAlertsSnapshotResponse(BaseModel):
    session_date: str
    available_dates: list[str] = Field(default_factory=list)
    status: LiveSessionStatus
    summary: LiveAlertsSummary
    alerts: list[LiveAlertRecord] = Field(default_factory=list)


class LiveAlertsHistoryDatesResponse(BaseModel):
    available_dates: list[str] = Field(default_factory=list)
    latest_date: Optional[str] = None


class LiveAlertsHistoryResponse(BaseModel):
    session_date: str
    ticker: str
    available_dates: list[str] = Field(default_factory=list)
    summary: LiveAlertsSummary
    alerts: list[LiveAlertRecord] = Field(default_factory=list)


class LiveFeedToggleRequest(BaseModel):
    enabled: bool


class LiveExecutionModeRequest(BaseModel):
    mode: LiveAlertExecutionMode


class LiveStrategyModeRequest(BaseModel):
    mode: LiveStrategyMode


SimLiveAlertSpeed = Literal["1x", "5x", "15x", "60x"]
SimLiveAlertResolution = Literal["5s", "15s", "1m"]
SimLiveAlertDataSource = Literal["HISTORICAL", "RECORDED_LIVE"]
SimLiveAlertControlAction = Literal["play", "pause", "reset"]
SimLiveAlertEventType = Literal[
    "snapshot",
    "tick",
    "alert_created",
    "alert_updated",
    "completed",
    "error",
]


class SimLiveAlertStartRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Historical trading date in YYYY-MM-DD format")
    speed: SimLiveAlertSpeed = "5x"
    resolution: SimLiveAlertResolution = "5s"
    strategy_mode: LiveStrategyMode = "BOTH"


class SimLiveAlertControlRequest(BaseModel):
    action: SimLiveAlertControlAction
    speed: Optional[SimLiveAlertSpeed] = None


class SimLiveAlertSessionInfo(BaseModel):
    session_id: str
    ticker: str
    sim_date: str
    status: SimStatus
    speed: SimLiveAlertSpeed
    resolution: SimLiveAlertResolution = "5s"
    strategy_mode: LiveStrategyMode = "BOTH"
    data_source: SimLiveAlertDataSource = "HISTORICAL"
    bar_index: int
    total_bars: int
    progress_pct: float
    current_time_cst: str


class SimLiveAlertFramePayload(BaseModel):
    session_id: str
    ticker: str
    sim_date: str
    status: SimStatus
    speed: SimLiveAlertSpeed
    resolution: SimLiveAlertResolution = "5s"
    strategy_mode: LiveStrategyMode = "BOTH"
    data_source: SimLiveAlertDataSource = "HISTORICAL"
    bar_index: int
    total_bars: int
    progress_pct: float
    current_time_cst: str
    current_timestamp: str
    event_type: SimLiveAlertEventType
    changed_alert_id: Optional[int] = None
    error_message: Optional[str] = None
    telemetry: Optional[LiveTickerTelemetry] = None
    summary: LiveAlertsSummary
    alerts: list[LiveAlertRecord] = Field(default_factory=list)
