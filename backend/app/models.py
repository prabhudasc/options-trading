from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Optional

import polars as pl
from pydantic import BaseModel, Field

RegimeType = Literal["MEAN_REVERSION", "TREND_VOLATILE"]
StrategyType = Literal[
    "BULL_PUT_SPREAD",
    "BEAR_CALL_SPREAD",
    "BEAR_PUT_DEBIT",
    "BULL_CALL_DEBIT",
    "LONG_CALL",
    "LONG_PUT",
    "IRON_CONDOR",
    "IRON_BUTTERFLY",
    "LONG_STRANGLE",
    "DIAGONAL_SPREAD",
    "BROKEN_WING_BUTTERFLY",
]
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
    event_type: Literal[
        "NEW_TICKET",
        "EXIT_TAKE_PROFIT",
        "EXIT_STOP_LOSS",
        "EXIT_TIME_STOP",
        "EXIT_TRAILING_STOP",
        "MANUAL_CLOSE",
    ]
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


GexHistorySource = Literal["RECORDED_LIVE", "THETADATA_CACHE", "EMPTY"]


class GexHistoryPoint(BaseModel):
    time: int = Field(description="Unix timestamp in seconds")
    time_cst: str
    spot: float
    net_gex: float
    call_wall: float
    put_wall: float
    gamma_flip: float
    expected_move: float
    vix: float
    vix1d: float
    regime: RegimeType


class GexHistoryResponse(BaseModel):
    ticker: str
    date: str
    source: GexHistorySource
    available_dates: list[str] = Field(default_factory=list)
    points: list[GexHistoryPoint] = Field(default_factory=list)


# ==============================================================================
# Last 30 Mins (14:30–15:00 CST) GEX Wall-Intact Credit Spread Models
# ==============================================================================

Last30mGateStatus = Literal["PASS", "FAIL", "WAIT", "INFO"]
Last30mReadinessState = Literal[
    "ACTIONABLE",
    "READY_BEFORE_WINDOW",
    "STAND_DOWN",
    "POST_WINDOW",
    "NO_DATA",
]
Last30mDataSource = Literal["LIVE_FEED", "RECORDED_LIVE", "THETADATA_CACHE", "EMPTY"]
Last30mSpreadStrategy = Literal["BEAR_CALL_SPREAD", "BULL_PUT_SPREAD"]


class Last30mGateItem(BaseModel):
    key: str
    label: str
    status: Last30mGateStatus
    value: str
    detail: str


class Last30mSpreadCandidate(BaseModel):
    strategy: Last30mSpreadStrategy
    right: Literal["C", "P"]
    expiration: str
    short_strike: float
    long_strike: float
    wing_width: float
    short_delta: float
    short_bid: float
    short_ask: float
    short_mid: float
    long_bid: float
    long_ask: float
    long_mid: float
    credit_mid: float
    credit_limit: float
    credit_natural: float
    net_credit_contract: float
    max_risk_contract: float
    return_on_risk_pct: float
    breakeven: float
    distance_to_short_pts: float
    wall_level: float
    wall_distance_pts: float
    order_ticket_text: str


class Last30mTriggeredAlert(BaseModel):
    alert_id: int = 0
    session_date: str
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    strategy: Last30mSpreadStrategy
    spot_at_trigger: float
    day_open: float
    day_change_pts: float
    net_gex: float
    wall_level: float
    wall_distance_pts: float
    primary_10w: Last30mSpreadCandidate
    alt_5w: Optional[Last30mSpreadCandidate] = None
    webhook_dispatched: bool = False
    settled_spot: Optional[float] = None
    settled_limit_pnl: Optional[float] = None


class Last30mKillSwitchState(BaseModel):
    status: Literal["ARMED", "STAND_DOWN"] = "ARMED"
    window_size: int = 10
    min_trades_to_trip: int = 4
    trades_in_window: int = 0
    rolling_natural_pnl: float = 0.0
    rolling_win_rate_pct: float = 0.0
    min_pnl_threshold_usd: float = -1000.0
    min_wr_threshold_pct: float = 50.0
    tripped_reason: Optional[str] = None
    tripped_at: Optional[str] = None
    last_trade_date: Optional[str] = None
    updated_at: Optional[str] = None


class Last30mLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    source: Last30mDataSource
    readiness: Last30mReadinessState
    headline: str
    subheadline: str
    entry_time_cst: str
    minutes_to_entry: Optional[int] = None
    spot: float
    day_open: float
    day_change_pts: float
    day_change_pct: float
    net_gex: float
    call_wall: float
    put_wall: float
    gamma_flip: float
    expected_move: float
    vix: float
    vix1d: float
    is_contango: bool
    active_wall_name: Optional[Literal["CALL_WALL", "PUT_WALL"]] = None
    active_wall_level: Optional[float] = None
    active_wall_distance_pts: Optional[float] = None
    active_wall_intact: bool = False
    bias_strategy: Optional[Last30mSpreadStrategy] = None
    is_month_end: bool = False
    rush_15m_pts: Optional[float] = None
    vix_chg_30m: Optional[float] = None
    bc_midday_ret_pct: Optional[float] = None
    vix_ratio: Optional[float] = None
    kill_switch: Optional[Last30mKillSwitchState] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[Last30mSpreadCandidate] = None
    alt_width_recommendation: Optional[Last30mSpreadCandidate] = None
    triggered_alert: Optional[Last30mTriggeredAlert] = None
    webhooks_configured: bool = False


class Last30mBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = Field(default=None, description="Optional YYYY-MM-DD start")
    end_date: Optional[str] = Field(default=None, description="Optional YYYY-MM-DD end")
    wing_width: float = Field(default=10.0, ge=5.0, le=25.0)
    delta_min: float = Field(default=0.25, ge=0.05, le=0.45)
    delta_max: float = Field(default=0.35, ge=0.10, le=0.49)
    entry_time_cst: str = Field(default="14:30", pattern=r"^\d{2}:\d{2}$")
    require_gex_alignment: bool = True
    require_day_direction: bool = True
    require_wall_intact: bool = True
    require_contango: bool = False
    anchor_to_wall: bool = False
    skip_month_end: bool = True
    require_rush_guard: bool = True
    require_min_credit: bool = True
    require_vix_surge_guard: bool = True
    require_bc_midday_trend: bool = True
    require_bc_vol_guard: bool = True
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    enforce_kill_switch: bool = True


class Last30mTradeRecord(BaseModel):
    date: str
    entry_time_cst: str
    strategy: Last30mSpreadStrategy
    right: Literal["C", "P"]
    spot_entry: float
    settle_spot: float
    day_change_pts: float
    net_gex: float
    wall_level: float
    wall_distance_pts: float
    vix: float
    vix1d: float
    short_strike: float
    long_strike: float
    wing_width: float
    short_delta: float
    credit_mid: float
    credit_limit: float
    credit_natural: float
    payout: float
    limit_pnl: float
    natural_pnl: float
    cumulative_limit_pnl: float
    is_win: bool
    max_loss: bool


class Last30mSideStats(BaseModel):
    trades: int = 0
    wins: int = 0
    win_rate_pct: float = 0.0
    avg_credit_limit: float = 0.0
    limit_pnl: float = 0.0
    natural_pnl: float = 0.0
    profit_factor: float = 0.0
    t_stat: float = 0.0


class Last30mPeriodPnl(BaseModel):
    period: str
    trades: int
    wins: int
    limit_pnl: float
    natural_pnl: float


class Last30mEquityPoint(BaseModel):
    date: str
    daily_limit_pnl: float
    cumulative_limit_pnl: float
    cumulative_natural_pnl: float
    strategy: Optional[Last30mSpreadStrategy] = None
    is_win: Optional[bool] = None


class Last30mBacktestSummary(BaseModel):
    total_days_scanned: int
    total_trades: int
    skipped_days: int
    wins: int
    losses: int
    win_rate_pct: float
    avg_credit_limit: float
    avg_credit_natural: float
    total_limit_pnl: float
    total_natural_pnl: float
    avg_trade_limit_pnl: float
    profit_factor: float
    max_drawdown: float
    t_stat: float
    sharpe_ratio: float
    green_months: int
    total_months: int
    max_consecutive_losses: int
    kill_switch_skipped: int = 0
    bear_call: Last30mSideStats
    bull_put: Last30mSideStats


class Last30mBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    wing_width: float
    delta_min: float
    delta_max: float
    entry_time_cst: str
    require_gex_alignment: bool
    require_day_direction: bool
    require_wall_intact: bool
    require_contango: bool
    anchor_to_wall: bool
    skip_month_end: bool = True
    require_rush_guard: bool = True
    require_min_credit: bool = True
    require_vix_surge_guard: bool = True
    require_bc_midday_trend: bool = True
    require_bc_vol_guard: bool = True
    enforce_kill_switch: bool = True
    kill_switch: Optional[Last30mKillSwitchState] = None
    summary: Last30mBacktestSummary
    quarterly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[Last30mTradeRecord] = Field(default_factory=list)


# ==============================================================================
# Midday 12:00 CST POS_GEX ATM Iron Butterfly Models
# ==============================================================================


class MiddayButterflyCandidate(BaseModel):
    strategy: Literal["IRON_BUTTERFLY"] = "IRON_BUTTERFLY"
    expiration: str
    center_strike: float
    long_call_strike: float
    long_put_strike: float
    wing_width: float
    short_call_bid: float
    short_call_ask: float
    short_call_mid: float
    short_put_bid: float
    short_put_ask: float
    short_put_mid: float
    long_call_bid: float
    long_call_ask: float
    long_call_mid: float
    long_put_bid: float
    long_put_ask: float
    long_put_mid: float
    credit_mid: float
    credit_limit: float
    credit_natural: float
    net_credit_contract: float
    max_risk_contract: float
    reward_to_risk: float
    lower_breakeven: float
    upper_breakeven: float
    profit_zone_pts: float
    order_ticket_text: str


class MiddayButterflyTriggeredAlert(BaseModel):
    alert_id: int = 0
    session_date: str
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    spot_at_trigger: float
    net_gex: float
    vix: float
    vix1d: float
    primary_20w: MiddayButterflyCandidate
    alt_15w: Optional[MiddayButterflyCandidate] = None
    webhook_dispatched: bool = False
    settled_spot: Optional[float] = None
    settled_limit_pnl: Optional[float] = None


class MiddayButterflyKillSwitchState(BaseModel):
    status: Literal["ARMED", "STAND_DOWN"] = "ARMED"
    window_size: int = 10
    min_trades_to_trip: int = 4
    trades_in_window: int = 0
    rolling_limit_pnl: float = 0.0
    rolling_win_rate_pct: float = 0.0
    min_pnl_threshold_usd: float = -1800.0
    min_wr_threshold_pct: float = 40.0
    tripped_reason: Optional[str] = None
    tripped_at: Optional[str] = None
    last_trade_date: Optional[str] = None
    updated_at: Optional[str] = None


class MiddayButterflyLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    source: Last30mDataSource
    readiness: Last30mReadinessState
    headline: str
    subheadline: str
    entry_time_cst: str
    minutes_to_entry: Optional[int] = None
    spot: float
    net_gex: float
    call_wall: float
    put_wall: float
    gamma_flip: float
    expected_move: float
    vix: float
    vix1d: float
    is_pos_gex: bool
    is_contango: bool
    is_wednesday: bool = False
    is_thursday: bool = False
    is_month_end: bool = False
    call_wall_0dte: Optional[float] = None
    put_wall_0dte: Optional[float] = None
    net_gex_0dte: Optional[float] = None
    is_inside_0dte_walls: bool = True
    wing_smile_iv_pts: Optional[float] = None
    is_steep_wing_smile: bool = False
    morning_range_pct: Optional[float] = None
    pos_in_morning_range: Optional[float] = None
    is_extended_hod_rally: bool = False
    is_low_vix_hod_creep: bool = False
    ext_above_50dma_pct: Optional[float] = None
    is_overbought_low_vix: bool = False
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[MiddayButterflyCandidate] = None
    alt_width_recommendation: Optional[MiddayButterflyCandidate] = None
    triggered_alert: Optional[MiddayButterflyTriggeredAlert] = None
    webhooks_configured: bool = False
    kill_switch: Optional[MiddayButterflyKillSwitchState] = None


class MiddayButterflyBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = Field(default=None)
    end_date: Optional[str] = Field(default=None)
    wing_width: float = Field(default=20.0, ge=5.0, le=50.0)
    entry_time_cst: str = Field(default="12:00", pattern=r"^\d{2}:\d{2}$")
    require_pos_gex: bool = True
    require_contango: bool = True
    skip_wednesday: bool = True
    skip_thursday: bool = True
    skip_month_end: bool = True
    skip_extended_hod_rally: bool = True
    require_inside_0dte_walls: bool = True
    skip_steep_wing_smile: bool = True
    skip_low_vix_hod_creep: bool = True
    skip_overbought_low_vix: bool = True
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    enforce_kill_switch: bool = True


class MiddayButterflyTradeRecord(BaseModel):
    date: str
    entry_time_cst: str
    spot_entry: float
    settle_spot: float
    move_pts: float
    net_gex: float
    vix: float
    vix1d: float
    center_strike: float
    long_put_strike: float
    long_call_strike: float
    wing_width: float
    credit_mid: float
    credit_limit: float
    credit_natural: float
    max_risk_contract: float
    payout: float
    limit_pnl: float
    natural_pnl: float
    cumulative_limit_pnl: float
    is_win: bool
    max_loss: bool
    call_wall_0dte: Optional[float] = None
    put_wall_0dte: Optional[float] = None
    wing_smile_iv_pts: Optional[float] = None


class MiddayButterflyBacktestSummary(BaseModel):
    total_days_scanned: int
    total_trades: int
    skipped_days: int
    wins: int
    losses: int
    win_rate_pct: float
    avg_credit_limit: float
    avg_credit_natural: float
    avg_max_risk_contract: float
    total_limit_pnl: float
    total_natural_pnl: float
    avg_trade_limit_pnl: float
    profit_factor: float
    max_drawdown: float
    t_stat: float
    sharpe_ratio: float
    green_months: int
    total_months: int
    max_consecutive_losses: int
    kill_switch_blocked_trades: int = 0
    kill_switch_trips: int = 0


class MiddayButterflyBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    wing_width: float
    entry_time_cst: str
    require_pos_gex: bool
    require_contango: bool
    skip_wednesday: bool = True
    skip_thursday: bool = True
    skip_month_end: bool = True
    skip_extended_hod_rally: bool = True
    require_inside_0dte_walls: bool = True
    skip_steep_wing_smile: bool = True
    skip_low_vix_hod_creep: bool = True
    skip_overbought_low_vix: bool = True
    enforce_kill_switch: bool = True
    kill_switch: Optional[MiddayButterflyKillSwitchState] = None
    summary: MiddayButterflyBacktestSummary
    quarterly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[MiddayButterflyTradeRecord] = Field(default_factory=list)


class MiddayButterflySimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    wing_width: float = Field(default=20.0, ge=5.0, le=50.0)
    entry_time_cst: str = Field(default="12:00", pattern=r"^\d{2}:\d{2}$")
    start_time_cst: str = Field(default="11:30", pattern=r"^\d{2}:\d{2}$")
    require_pos_gex: bool = True
    require_contango: bool = True
    skip_wednesday: bool = True
    skip_thursday: bool = True
    skip_month_end: bool = True
    skip_extended_hod_rally: bool = True
    require_inside_0dte_walls: bool = True
    skip_steep_wing_smile: bool = True
    skip_low_vix_hod_creep: bool = True
    skip_overbought_low_vix: bool = True
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    enforce_kill_switch: bool = True


class MiddayButterflySimPositionState(BaseModel):
    status: Literal["OPEN", "SETTLED"]
    entry_time_cst: str
    entry_spot: float
    ticket: MiddayButterflyCandidate
    current_mark_debit: float
    unrealized_pnl: float
    unrealized_pnl_pct_of_max: float
    peak_unrealized_pnl: float
    trough_unrealized_pnl: float
    in_profit_zone: bool
    dist_to_nearest_be_pts: float
    settled_spot: Optional[float] = None
    settled_payout: Optional[float] = None
    settled_limit_pnl: Optional[float] = None
    settled_natural_pnl: Optional[float] = None


class MiddayButterflySimFrame(BaseModel):
    bar_index: int
    time_epoch: int
    time_cst: str
    readiness: Last30mReadinessState
    headline: str
    subheadline: str
    minutes_to_entry: Optional[int] = None
    spot: float
    net_gex: float
    call_wall: float
    put_wall: float
    gamma_flip: float
    expected_move: float
    vix: float
    vix1d: float
    is_pos_gex: bool
    is_contango: bool
    is_wednesday: bool = False
    is_thursday: bool = False
    is_month_end: bool = False
    call_wall_0dte: Optional[float] = None
    put_wall_0dte: Optional[float] = None
    net_gex_0dte: Optional[float] = None
    is_inside_0dte_walls: bool = True
    wing_smile_iv_pts: Optional[float] = None
    is_steep_wing_smile: bool = False
    morning_range_pct: Optional[float] = None
    pos_in_morning_range: Optional[float] = None
    is_extended_hod_rally: bool = False
    is_low_vix_hod_creep: bool = False
    ext_above_50dma_pct: Optional[float] = None
    is_overbought_low_vix: bool = False
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[MiddayButterflyCandidate] = None
    alt_width_recommendation: Optional[MiddayButterflyCandidate] = None
    position: Optional[MiddayButterflySimPositionState] = None


class MiddayButterflySimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    wing_width: float
    entry_time_cst: str
    start_time_cst: str
    require_pos_gex: bool
    require_contango: bool
    skip_wednesday: bool = True
    skip_thursday: bool = True
    skip_month_end: bool = True
    skip_extended_hod_rally: bool = True
    require_inside_0dte_walls: bool = True
    skip_steep_wing_smile: bool = True
    skip_low_vix_hod_creep: bool = True
    skip_overbought_low_vix: bool = True
    total_frames: int
    entry_frame_index: Optional[int] = None
    triggered: bool = False
    settle_spot: float = 0.0
    final_limit_pnl: Optional[float] = None
    final_natural_pnl: Optional[float] = None
    enforce_kill_switch: bool = True
    kill_switch: Optional[MiddayButterflyKillSwitchState] = None
    frames: list[MiddayButterflySimFrame] = Field(default_factory=list)


# ==============================================================================
# Dynamic NEG_GEX Wall-Break Debit Vertical (Live + Simulated + Historical)
# ==============================================================================

WallBreakDirection = Literal["BEAR_PUT_DEBIT", "BULL_CALL_DEBIT"]
WallBreakSideMode = Literal["BOTH", "PUT_ONLY"]


class WallBreakCandidate(BaseModel):
    strategy: WallBreakDirection
    right: Literal["P", "C"]
    expiration: str
    long_strike: float
    short_strike: float
    wing_width: float
    long_bid: float
    long_ask: float
    long_mid: float
    long_delta: float
    short_bid: float
    short_ask: float
    short_mid: float
    short_delta: float
    debit_mid: float
    debit_limit: float
    debit_natural: float
    spread_cost: float
    debit_pct_of_width: float
    max_risk_contract: float
    max_profit_contract: float
    reward_to_risk: float
    breakeven: float
    wall_level: float
    wall_distance_pts: float
    passes_liquidity_guard: bool = True
    passes_debit_cap: bool = True
    order_ticket_text: str


class WallBreakTriggeredAlert(BaseModel):
    alert_id: int
    session_date: str
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    direction: WallBreakDirection
    spot_at_trigger: float
    wall_level: float
    net_gex: float
    vix: float
    vix1d: float
    primary_15w: WallBreakCandidate
    alt_10w: Optional[WallBreakCandidate] = None
    webhook_dispatched: bool = False
    settled_spot: Optional[float] = None
    settled_limit_pnl: Optional[float] = None


class WallBreakKillSwitchState(BaseModel):
    status: Literal["ARMED", "STAND_DOWN"] = "ARMED"
    window_size: int = 10
    min_trades_to_trip: int = 4
    trades_in_window: int = 0
    rolling_natural_pnl: float = 0.0
    rolling_win_rate_pct: float = 0.0
    min_pnl_threshold_usd: float = 0.0
    min_wr_threshold_pct: float = 40.0
    tripped_reason: Optional[str] = None
    tripped_at: Optional[str] = None
    last_trade_date: Optional[str] = None
    updated_at: Optional[str] = None


class WallBreakLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    source: Last30mDataSource
    readiness: Last30mReadinessState
    headline: str
    subheadline: str
    window_start_cst: str
    window_end_cst: str
    minutes_to_window: Optional[int] = None
    spot: float
    net_gex: float
    call_wall: float
    put_wall: float
    gamma_flip: float
    expected_move: float
    vix: float
    vix1d: float
    is_neg_gex: bool
    is_contango: bool
    wall_broken_side: Optional[Literal["PUT_WALL", "CALL_WALL"]] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[WallBreakCandidate] = None
    alt_width_recommendation: Optional[WallBreakCandidate] = None
    triggered_alert: Optional[WallBreakTriggeredAlert] = None
    webhooks_configured: bool = False
    kill_switch: Optional[WallBreakKillSwitchState] = None


class WallBreakBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    wing_width: float = Field(default=15.0, ge=5.0, le=35.0)
    window_start_cst: str = Field(default="12:30", pattern=r"^\d{2}:\d{2}$")
    window_end_cst: str = Field(default="14:30", pattern=r"^\d{2}:\d{2}$")
    side_mode: WallBreakSideMode = "BOTH"
    require_neg_gex: bool = True
    require_contango: bool = True
    require_liquidity_guard: bool = True
    require_sniper_pack: bool = True
    max_debit_pct: float = Field(default=0.50, ge=0.20, le=0.85)
    max_spread_cost: float = Field(default=0.60, ge=0.10, le=5.0)
    require_fresh_break: bool = False
    max_wall_dist_past: float = Field(default=20.0, ge=2.0, le=200.0)
    confirm_bars: int = Field(default=1, ge=1, le=5)
    fill_delay_minutes: int = Field(default=1, ge=0, le=5)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    enforce_kill_switch: bool = True


class WallBreakTradeRecord(BaseModel):
    date: str
    trigger_time_cst: str
    fill_time_cst: str
    strategy: WallBreakDirection
    right: Literal["P", "C"]
    spot_entry: float
    settle_spot: float
    wall_level: float
    move_in_favor_pts: float
    net_gex: float
    vix: float
    vix1d: float
    long_strike: float
    short_strike: float
    wing_width: float
    debit_mid: float
    debit_limit: float
    debit_natural: float
    spread_cost: float
    max_risk_contract: float
    payout: float
    limit_pnl: float
    natural_pnl: float
    cumulative_limit_pnl: float
    is_win: bool
    is_max_profit: bool


class WallBreakSideStats(BaseModel):
    trades: int
    wins: int
    win_rate_pct: float
    avg_debit_limit: float
    limit_pnl: float
    natural_pnl: float
    profit_factor: float
    t_stat: float


class WallBreakBacktestSummary(BaseModel):
    total_days_scanned: int
    total_trades: int
    skipped_days: int
    wins: int
    losses: int
    win_rate_pct: float
    avg_debit_limit: float
    avg_debit_natural: float
    avg_max_risk_contract: float
    total_limit_pnl: float
    total_natural_pnl: float
    avg_trade_limit_pnl: float
    profit_factor: float
    max_drawdown: float
    t_stat: float
    sharpe_ratio: float
    green_months: int
    total_months: int
    max_consecutive_losses: int
    bear_put: WallBreakSideStats
    bull_call: WallBreakSideStats
    kill_switch_blocked_trades: int = 0
    kill_switch_trips: int = 0


class WallBreakBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    wing_width: float
    window_start_cst: str
    window_end_cst: str
    side_mode: WallBreakSideMode
    require_neg_gex: bool
    require_contango: bool
    require_liquidity_guard: bool
    require_sniper_pack: bool = True
    require_fresh_break: bool
    confirm_bars: int
    fill_delay_minutes: int
    enforce_kill_switch: bool = True
    kill_switch: Optional[WallBreakKillSwitchState] = None
    summary: WallBreakBacktestSummary
    quarterly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[WallBreakTradeRecord] = Field(default_factory=list)


class WallBreakSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    wing_width: float = Field(default=15.0, ge=5.0, le=35.0)
    window_start_cst: str = Field(default="12:30", pattern=r"^\d{2}:\d{2}$")
    window_end_cst: str = Field(default="14:30", pattern=r"^\d{2}:\d{2}$")
    start_time_cst: str = Field(default="12:00", pattern=r"^\d{2}:\d{2}$")
    side_mode: WallBreakSideMode = "BOTH"
    require_neg_gex: bool = True
    require_contango: bool = True
    require_liquidity_guard: bool = True
    require_sniper_pack: bool = True
    max_debit_pct: float = Field(default=0.50, ge=0.20, le=0.85)
    max_spread_cost: float = Field(default=0.60, ge=0.10, le=5.0)
    require_fresh_break: bool = False
    max_wall_dist_past: float = Field(default=20.0, ge=2.0, le=200.0)
    confirm_bars: int = Field(default=1, ge=1, le=5)
    fill_delay_minutes: int = Field(default=1, ge=0, le=5)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    enforce_kill_switch: bool = True


class WallBreakSimPositionState(BaseModel):
    status: Literal["OPEN", "SETTLED"]
    trigger_time_cst: str
    entry_time_cst: str
    entry_spot: float
    ticket: WallBreakCandidate
    current_mark_value: float
    unrealized_pnl: float
    unrealized_pnl_pct_of_max: float
    peak_unrealized_pnl: float
    trough_unrealized_pnl: float
    in_profit_zone: bool
    dist_to_be_pts: float
    settled_spot: Optional[float] = None
    settled_payout: Optional[float] = None
    settled_limit_pnl: Optional[float] = None
    settled_natural_pnl: Optional[float] = None


class WallBreakSimFrame(BaseModel):
    bar_index: int
    time_epoch: int
    time_cst: str
    readiness: Last30mReadinessState
    headline: str
    subheadline: str
    minutes_to_window: Optional[int] = None
    spot: float
    net_gex: float
    call_wall: float
    put_wall: float
    gamma_flip: float
    expected_move: float
    vix: float
    vix1d: float
    is_neg_gex: bool
    is_contango: bool
    wall_broken_side: Optional[Literal["PUT_WALL", "CALL_WALL"]] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[WallBreakCandidate] = None
    alt_width_recommendation: Optional[WallBreakCandidate] = None
    position: Optional[WallBreakSimPositionState] = None


class WallBreakSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    wing_width: float
    window_start_cst: str
    window_end_cst: str
    start_time_cst: str
    side_mode: WallBreakSideMode
    require_neg_gex: bool
    require_contango: bool
    require_liquidity_guard: bool
    require_sniper_pack: bool = True
    require_fresh_break: bool
    confirm_bars: int
    fill_delay_minutes: int
    total_frames: int
    entry_frame_index: Optional[int] = None
    triggered: bool = False
    settle_spot: float = 0.0
    final_limit_pnl: Optional[float] = None
    final_natural_pnl: Optional[float] = None
    enforce_kill_switch: bool = True
    kill_switch: Optional[WallBreakKillSwitchState] = None
    frames: list[WallBreakSimFrame] = Field(default_factory=list)


# ==============================================================================
# Simulated Last 30 Mins (Minute-by-Minute Replay)
# ==============================================================================


class Last30mSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    wing_width: float = Field(default=10.0, ge=5.0, le=25.0)
    delta_min: float = Field(default=0.25, ge=0.05, le=0.45)
    delta_max: float = Field(default=0.35, ge=0.10, le=0.49)
    entry_time_cst: str = Field(default="14:30", pattern=r"^\d{2}:\d{2}$")
    start_time_cst: str = Field(default="14:00", pattern=r"^\d{2}:\d{2}$")
    require_gex_alignment: bool = True
    require_day_direction: bool = True
    require_wall_intact: bool = True
    require_contango: bool = False
    anchor_to_wall: bool = False
    skip_month_end: bool = True
    require_rush_guard: bool = True
    require_min_credit: bool = True
    require_vix_surge_guard: bool = True
    require_bc_midday_trend: bool = True
    require_bc_vol_guard: bool = True
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    enforce_kill_switch: bool = True


class Last30mSimPositionState(BaseModel):
    status: Literal["OPEN", "SETTLED"]
    entry_time_cst: str
    entry_spot: float
    ticket: Last30mSpreadCandidate
    current_mark_debit: float
    unrealized_pnl: float
    unrealized_pnl_pct_of_max: float
    peak_unrealized_pnl: float
    trough_unrealized_pnl: float
    short_strike_cushion_pts: float
    in_profit_zone: bool
    dist_to_be_pts: float
    wall_intact_now: bool
    settled_spot: Optional[float] = None
    settled_payout: Optional[float] = None
    settled_limit_pnl: Optional[float] = None
    settled_natural_pnl: Optional[float] = None


class Last30mSimFrame(BaseModel):
    bar_index: int
    time_epoch: int
    time_cst: str
    readiness: Last30mReadinessState
    headline: str
    subheadline: str
    minutes_to_entry: Optional[int] = None
    spot: float
    day_open: float
    day_change_pts: float
    day_change_pct: float
    net_gex: float
    call_wall: float
    put_wall: float
    gamma_flip: float
    expected_move: float
    vix: float
    vix1d: float
    is_contango: bool
    active_wall_name: Optional[Literal["CALL_WALL", "PUT_WALL"]] = None
    active_wall_level: float = 0.0
    active_wall_distance_pts: float = 0.0
    active_wall_intact: bool = True
    bias_strategy: Optional[Last30mSpreadStrategy] = None
    is_month_end: bool = False
    rush_15m_pts: Optional[float] = None
    vix_chg_30m: Optional[float] = None
    bc_midday_ret_pct: Optional[float] = None
    vix_ratio: Optional[float] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[Last30mSpreadCandidate] = None
    alt_width_recommendation: Optional[Last30mSpreadCandidate] = None
    position: Optional[Last30mSimPositionState] = None


class Last30mSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    wing_width: float
    delta_min: float
    delta_max: float
    entry_time_cst: str
    start_time_cst: str
    require_gex_alignment: bool
    require_day_direction: bool
    require_wall_intact: bool
    require_contango: bool
    anchor_to_wall: bool
    skip_month_end: bool = True
    require_rush_guard: bool = True
    require_min_credit: bool = True
    require_vix_surge_guard: bool = True
    require_bc_midday_trend: bool = True
    require_bc_vol_guard: bool = True
    day_open: float = 0.0
    total_frames: int
    entry_frame_index: Optional[int] = None
    triggered: bool = False
    settle_spot: float = 0.0
    final_limit_pnl: Optional[float] = None
    final_natural_pnl: Optional[float] = None
    frames: list[Last30mSimFrame] = Field(default_factory=list)


# ==============================================================================
# Gamma-Flip Cross Core Scalp (45Δ, VIX >= 16, -35% SL / Trail +40% / +150% TP / 45m)
# ==============================================================================

GammaFlipDirection = Literal["LONG_CALL", "LONG_PUT"]
GammaFlipSideMode = Literal["BOTH", "CALL_ONLY", "PUT_ONLY"]
GammaFlipDeltaTier = Literal["45D_OTM", "60D_ITM", "30D_OTM"]
GammaFlipExitReason = Literal["TRAILING_STOP", "TAKE_PROFIT", "STOP_LOSS", "TIME_STOP", "EOD_FLATTEN"]


class GammaFlipConfig(BaseModel):
    """Shared Live & Auto-Alert configuration for Dealer Gamma-Flip Cross Core Scalp."""

    window_start_cst: str = Field(default="08:55", pattern=r"^\d{2}:\d{2}$")
    window_end_cst: str = Field(
        default="11:00",
        pattern=r"^\d{2}:\d{2}$",
        description="Cutoff in CST (11:00 CST = Morning-Only 12:00 ET; 14:00 CST = Full-Session 15:00 ET)",
    )
    min_vix: float = Field(default=18.0, ge=0.0, le=80.0)
    delta_tier: GammaFlipDeltaTier = "45D_OTM"
    max_entry_ask: Optional[float] = Field(
        default=15.0,
        ge=2.0,
        le=100.0,
        description="Locked max option Ask cap in dollars ($15.0 = $1,500 max outlay for $3k survival); None = Uncapped",
    )
    side_mode: GammaFlipSideMode = "BOTH"
    max_spread_pct: float = Field(default=0.05, ge=0.02, le=0.35)
    require_vix_gate: bool = True
    require_liquidity_guard: bool = True
    require_fresh_flip: bool = True
    require_strong_close: bool = True
    require_wall_room: bool = True
    skip_fomc: bool = True
    require_active_open: bool = True
    require_pos_gex_iv_guard: bool = True
    require_range_extreme: bool = True
    require_below_50dma: bool = True
    auto_alert_enabled: bool = True


class GammaFlipCandidate(BaseModel):
    strategy: GammaFlipDirection
    right: Literal["C", "P"]
    expiration: str
    strike: float
    delta_tier: GammaFlipDeltaTier
    bid: float
    ask: float
    mid: float
    limit_entry: float
    spread_cost: float
    spread_pct: float
    delta: float
    gamma: float
    iv: float
    max_risk_contract: float
    limit_risk_contract: float
    stop_loss_price: float
    stop_loss_risk_contract: float
    trail_arm_price: float
    trail_floor_price: float
    take_profit_price: float
    time_stop_minutes: int = 45
    breakeven: float
    gamma_flip_level: float
    dist_from_gflip_pts: float
    passes_liquidity_guard: bool
    passes_risk_cap: bool
    order_ticket_text: str


class GammaFlipTriggeredAlert(BaseModel):
    alert_id: int
    session_date: str
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    direction: GammaFlipDirection
    spot_at_trigger: float
    gamma_flip_level: float
    net_gex: float
    vix: float
    ema9: float
    atr14: float
    mom5: float
    primary: GammaFlipCandidate
    alt_tier: Optional[GammaFlipCandidate] = None
    webhook_dispatched: bool = False
    status: Literal["OPEN", "CLOSED"] = "OPEN"
    current_bid: Optional[float] = None
    peak_bid: Optional[float] = None
    trail_armed: bool = False
    active_stop_price: Optional[float] = None
    unrealized_pnl: Optional[float] = None
    unrealized_roi_pct: Optional[float] = None
    minutes_held: int = 0
    minutes_remaining: int = 45
    exit_alert_id: Optional[int] = None
    exit_time_cst: Optional[str] = None
    exit_spot: Optional[float] = None
    exit_bid: Optional[float] = None
    exit_reason: Optional[GammaFlipExitReason] = None
    exit_natural_pnl: Optional[float] = None
    exit_limit_pnl: Optional[float] = None
    exit_roi_pct: Optional[float] = None
    exit_webhook_dispatched: bool = False


class GammaFlipKillSwitchState(BaseModel):
    status: Literal["ARMED", "STAND_DOWN"] = "ARMED"
    window_size: int = 10
    min_trades_to_trip: int = 4
    trades_in_window: int = 0
    rolling_natural_pnl: float = 0.0
    rolling_win_rate_pct: float = 0.0
    min_pnl_threshold_usd: float = -500.0
    min_wr_threshold_pct: float = 40.0
    tripped_reason: Optional[str] = None
    tripped_at: Optional[str] = None
    last_trade_date: Optional[str] = None
    updated_at: Optional[str] = None


class GammaFlipLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    source: Last30mDataSource
    readiness: Last30mReadinessState
    headline: str
    subheadline: str
    window_start_cst: str
    window_end_cst: str
    minutes_to_window: Optional[int] = None
    min_vix: float
    delta_tier: GammaFlipDeltaTier
    max_entry_ask: Optional[float] = None
    side_mode: GammaFlipSideMode
    spot: float
    prev_close: float
    net_gex: float
    call_wall: float
    put_wall: float
    gamma_flip: float
    prev_gamma_flip: float
    expected_move: float
    vix: float
    vix1d: float
    ema9: float
    atr14: float
    mom5: float
    bar_body: float
    close_strength: float = 0.0
    wall_room_pts: float = 0.0
    wall_room_em_ratio: float = 0.0
    opening_range_pts: float = 0.0
    opening_range_em_ratio: float = 0.0
    atm_iv_to_vix: float = 0.0
    is_fomc_day: bool = False
    pos_gex_iv_stood_down: bool = False
    sma50: float = 0.0
    below_50dma: bool = True
    prior_crosses_before_window: int = 0
    dist_to_gflip_pts: float = 0.0
    pre_armed: bool = False
    pre_armed_direction: Optional[GammaFlipDirection] = None
    warmup_bars: int
    cross_direction: Optional[GammaFlipDirection] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[GammaFlipCandidate] = None
    alt_tier_recommendation: Optional[GammaFlipCandidate] = None
    triggered_alert: Optional[GammaFlipTriggeredAlert] = None
    webhooks_configured: bool = False
    auto_alert_enabled: bool = True
    kill_switch: Optional[GammaFlipKillSwitchState] = None


class GammaFlipBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    window_start_cst: str = Field(default="08:55", pattern=r"^\d{2}:\d{2}$")
    window_end_cst: str = Field(default="11:00", pattern=r"^\d{2}:\d{2}$")
    min_vix: float = Field(default=18.0, ge=0.0, le=80.0)
    delta_tier: GammaFlipDeltaTier = "45D_OTM"
    max_entry_ask: Optional[float] = Field(default=15.0, ge=2.0, le=100.0)
    side_mode: GammaFlipSideMode = "BOTH"
    max_spread_pct: float = Field(default=0.05, ge=0.02, le=0.35)
    require_vix_gate: bool = True
    require_liquidity_guard: bool = True
    require_fresh_flip: bool = True
    require_strong_close: bool = True
    require_wall_room: bool = True
    skip_fomc: bool = True
    require_active_open: bool = True
    require_pos_gex_iv_guard: bool = True
    require_range_extreme: bool = True
    require_below_50dma: bool = True
    fill_delay_minutes: int = Field(default=0, ge=0, le=3)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    enforce_kill_switch: bool = True


class GammaFlipTradeRecord(BaseModel):
    date: str
    trigger_time_cst: str
    fill_time_cst: str
    exit_time_cst: str
    hold_minutes: int
    strategy: GammaFlipDirection
    right: Literal["C", "P"]
    spot_entry: float
    exit_spot: float
    gamma_flip_level: float
    move_in_favor_pts: float
    net_gex: float
    vix: float
    ema9: float
    atr14: float
    mom5: float
    strike: float
    delta: float
    entry_mid: float
    entry_limit: float
    entry_ask: float
    peak_bid: float
    exit_bid: float
    exit_reason: GammaFlipExitReason
    trail_armed: bool
    spread_pct: float
    max_risk_contract: float
    stop_loss_risk_contract: float
    natural_pnl: float
    limit_pnl: float
    roi_pct: float
    equal_1k_pnl: float
    cumulative_natural_pnl: float
    cumulative_limit_pnl: float
    is_win: bool


class GammaFlipSideStats(BaseModel):
    trades: int
    wins: int
    win_rate_pct: float
    avg_entry_ask: float
    natural_pnl: float
    limit_pnl: float
    avg_roi_pct: float
    profit_factor: float
    t_stat: float


class GammaFlipBacktestSummary(BaseModel):
    total_days_scanned: int
    total_trades: int
    skipped_days: int
    wins: int
    losses: int
    win_rate_pct: float
    avg_entry_ask: float
    median_entry_ask: float
    avg_entry_limit: float
    avg_max_risk_contract: float
    avg_sl_risk_contract: float
    avg_hold_minutes: float
    trailing_stops: int
    take_profits: int
    stop_losses: int
    time_stops: int
    eod_flattens: int
    total_natural_pnl: float
    total_limit_pnl: float
    total_equal_1k_pnl: float
    avg_trade_natural_pnl: float
    avg_roi_pct: float
    profit_factor: float
    max_drawdown: float
    t_stat: float
    sharpe_ratio: float
    green_months: int
    total_months: int
    profitable_years: int
    total_years: int
    max_consecutive_losses: int
    long_call: GammaFlipSideStats
    long_put: GammaFlipSideStats
    kill_switch_blocked_trades: int = 0
    kill_switch_trips: int = 0


class GammaFlipBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    window_start_cst: str
    window_end_cst: str
    min_vix: float
    delta_tier: GammaFlipDeltaTier
    max_entry_ask: Optional[float] = 15.0
    side_mode: GammaFlipSideMode
    require_vix_gate: bool
    require_liquidity_guard: bool
    require_fresh_flip: bool = True
    require_strong_close: bool = True
    require_wall_room: bool = True
    skip_fomc: bool = True
    require_active_open: bool = True
    require_pos_gex_iv_guard: bool = True
    require_range_extreme: bool = True
    require_below_50dma: bool = True
    fill_delay_minutes: int
    enforce_kill_switch: bool = True
    kill_switch: Optional[GammaFlipKillSwitchState] = None
    summary: GammaFlipBacktestSummary
    yearly: list[Last30mPeriodPnl] = Field(default_factory=list)
    quarterly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[GammaFlipTradeRecord] = Field(default_factory=list)


class GammaFlipSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    window_start_cst: str = Field(default="08:55", pattern=r"^\d{2}:\d{2}$")
    window_end_cst: str = Field(default="11:00", pattern=r"^\d{2}:\d{2}$")
    start_time_cst: str = Field(default="08:45", pattern=r"^\d{2}:\d{2}$")
    min_vix: float = Field(default=18.0, ge=0.0, le=80.0)
    delta_tier: GammaFlipDeltaTier = "45D_OTM"
    max_entry_ask: Optional[float] = Field(default=15.0, ge=2.0, le=100.0)
    side_mode: GammaFlipSideMode = "BOTH"
    max_spread_pct: float = Field(default=0.05, ge=0.02, le=0.35)
    require_vix_gate: bool = True
    require_liquidity_guard: bool = True
    require_fresh_flip: bool = True
    require_strong_close: bool = True
    require_wall_room: bool = True
    skip_fomc: bool = True
    require_active_open: bool = True
    require_pos_gex_iv_guard: bool = True
    require_range_extreme: bool = True
    require_below_50dma: bool = True
    fill_delay_minutes: int = Field(default=0, ge=0, le=3)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    enforce_kill_switch: bool = True


class GammaFlipSimPositionState(BaseModel):
    status: Literal["OPEN", "CLOSED"]
    trigger_time_cst: str
    entry_time_cst: str
    entry_spot: float
    ticket: GammaFlipCandidate
    current_mark_bid: float
    peak_bid: float
    trail_armed: bool
    active_stop_price: float
    minutes_held: int
    minutes_remaining: int
    unrealized_pnl: float
    unrealized_roi_pct: float
    peak_unrealized_pnl: float
    trough_unrealized_pnl: float
    in_profit_zone: bool
    dist_to_be_pts: float
    exit_time_cst: Optional[str] = None
    exit_spot: Optional[float] = None
    exit_bid: Optional[float] = None
    exit_reason: Optional[GammaFlipExitReason] = None
    exit_natural_pnl: Optional[float] = None
    exit_limit_pnl: Optional[float] = None


class GammaFlipSimFrame(BaseModel):
    bar_index: int
    time_epoch: int
    time_cst: str
    readiness: Last30mReadinessState
    headline: str
    subheadline: str
    minutes_to_window: Optional[int] = None
    spot: float
    net_gex: float
    call_wall: float
    put_wall: float
    gamma_flip: float
    expected_move: float
    vix: float
    vix1d: float
    ema9: float
    atr14: float
    mom5: float
    bar_body: float
    opening_range_pts: float = 0.0
    opening_range_em_ratio: float = 0.0
    atm_iv_to_vix: float = 0.0
    is_fomc_day: bool = False
    pos_gex_iv_stood_down: bool = False
    cross_direction: Optional[GammaFlipDirection] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[GammaFlipCandidate] = None
    alt_tier_recommendation: Optional[GammaFlipCandidate] = None
    position: Optional[GammaFlipSimPositionState] = None


class GammaFlipSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    window_start_cst: str
    window_end_cst: str
    start_time_cst: str
    min_vix: float
    delta_tier: GammaFlipDeltaTier
    max_entry_ask: Optional[float] = None
    side_mode: GammaFlipSideMode
    require_vix_gate: bool
    require_liquidity_guard: bool
    require_fresh_flip: bool = True
    require_strong_close: bool = True
    require_wall_room: bool = True
    skip_fomc: bool = True
    require_active_open: bool = True
    require_pos_gex_iv_guard: bool = True
    require_range_extreme: bool = True
    require_below_50dma: bool = True
    fill_delay_minutes: int
    total_frames: int
    entry_frame_index: Optional[int] = None
    exit_frame_index: Optional[int] = None
    triggered: bool = False
    exit_reason: Optional[GammaFlipExitReason] = None
    exit_time_cst: Optional[str] = None
    exit_spot: Optional[float] = None
    hold_minutes: Optional[int] = None
    final_natural_pnl: Optional[float] = None
    final_limit_pnl: Optional[float] = None
    enforce_kill_switch: bool = True
    kill_switch: Optional[GammaFlipKillSwitchState] = None
    frames: list[GammaFlipSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Consolidated Live Alerts — Read-only Multi-Desk Aggregator Models
# ---------------------------------------------------------------------------

ConsolidatedStrategyId = Literal[
    "LIVE_ALERTS",
    "IRON_CONDOR",
    "GAMMA_FLIP",
    "MIDDAY_BUTTERFLY",
    "MIDDAY_DIAGONAL",
    "BWB_DESK",
    "WALL_BREAK",
    "LAST_30_MINS",
    "POST_MOC",
    "CROWDED_FLOW",
    "LAST_5_MINS",
    "LONG_STRANGLE_ME",
    "NON_ME_STRANGLE",
    "CALL_CONDOR_PIN",
    "CALENDAR_DESK",
    "VERTICAL_DESK",
    "OPENING_DIP_FADE",
    "MID_MORNING_GEX",
    "CONVEX_CALL_1DTE",
    "GAP_UP_TRAP",
    "OVERNIGHT_FEAR_DIP",
    "OPENING_BELL_SCALP",
    "VWAP_THETA",
]
ConsolidatedDeskState = Literal[
    "FIRED",
    "ACTIONABLE",
    "PRE_ARMED",
    "WAIT",
    "STAND_DOWN",
    "CLOSED",
    "OFFLINE",
]
ConsolidatedAlertStatus = Literal["OPEN", "ACTIVE", "CLOSED", "SETTLED"]
ConsolidatedDirection = Literal["BULLISH", "BEARISH", "NEUTRAL"]
ConsolidatedOrderSide = Literal["CREDIT", "DEBIT"]


class ConsolidatedOrderLeg(BaseModel):
    action: Literal["BUY", "SELL"]
    option_type: Literal["CALL", "PUT"]
    strike: float
    role: str


class ConsolidatedDeskStatus(BaseModel):
    strategy_id: ConsolidatedStrategyId
    label: str
    window_label: str
    href: str
    status: ConsolidatedDeskState
    status_text: str
    detail: str
    fired_count: int = 0
    active_count: int = 0


class ConsolidatedAlertItem(BaseModel):
    uid: str
    strategy_id: ConsolidatedStrategyId
    strategy_label: str
    strategy_href: str
    session_date: str
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    direction: ConsolidatedDirection
    structure_label: str
    status: ConsolidatedAlertStatus
    status_detail: str
    spot_at_trigger: float
    headline: str
    order_ticket_text: str
    order_side: ConsolidatedOrderSide
    robinhood_strategy_name: str
    entry_price_label: str
    max_risk_label: str
    exit_rule_label: str
    exit_price_label: Optional[str] = None
    live_pnl: Optional[float] = None
    live_pnl_pct: Optional[float] = None
    legs: list[ConsolidatedOrderLeg] = Field(default_factory=list)
    context_tags: list[str] = Field(default_factory=list)


class ConsolidatedLiveAlertsSummary(BaseModel):
    total_fired: int = 0
    active_count: int = 0
    closed_count: int = 0
    realized_or_settled_pnl: float = 0.0
    by_strategy: dict[str, int] = Field(default_factory=dict)


class ConsolidatedLiveAlertsResponse(BaseModel):
    session_date: str
    timestamp: str
    time_cst: str
    ticker_filter: str = "ALL"
    spot: float = 0.0
    net_gex: float = 0.0
    vix: float = 0.0
    vix1d: float = 0.0
    is_live_feed: bool = False
    desks: list[ConsolidatedDeskStatus] = Field(default_factory=list)
    alerts: list[ConsolidatedAlertItem] = Field(default_factory=list)
    summary: ConsolidatedLiveAlertsSummary


# ---------------------------------------------------------------------------
# Predicted Close Price — Dealer GEX Gravity Close-Price Estimator (14:45–15:00 CST)
# ---------------------------------------------------------------------------

PredictedClosePhase = Literal["PRE_WINDOW", "LIVE_WINDOW", "SETTLED", "NO_DATA"]
PredictedCloseConfidence = Literal["HIGH", "MEDIUM", "LOW"]
PostMocStatus = Literal["WAITING_1449", "WATCHING_SHOCK", "SIGNAL_FIRED", "NO_SHOCK", "SETTLED", "NO_DATA"]


class PostMocAltSpread(BaseModel):
    label: str = "CONSERVATIVE (+5pt OTM · 90.0% WR)"
    otm_cushion_pts: float = 5.0
    short_strike: float
    long_strike: float
    wing_width: float = 10.0
    credit_mid: float
    credit_limit: float
    credit_natural: float
    net_credit_contract: float
    max_risk_contract: float
    breakeven: float
    order_ticket_text: str
    settled_limit_pnl: Optional[float] = None
    settled_natural_pnl: Optional[float] = None
    is_win: Optional[bool] = None


class PostMocSignal(BaseModel):
    status: PostMocStatus
    session_date: str
    triggered_time_cst: Optional[str] = None
    spot_1449: Optional[float] = None
    spot_1451: Optional[float] = None
    moc_shock_pts: Optional[float] = None
    shock_threshold_pts: float = 3.5
    direction: Optional[Literal["BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"]] = None
    right: Optional[Literal["P", "C"]] = None
    expiration: Optional[str] = None
    short_strike: Optional[float] = None
    long_strike: Optional[float] = None
    wing_width: float = 10.0
    credit_mid: Optional[float] = None
    credit_limit: Optional[float] = None
    credit_natural: Optional[float] = None
    net_credit_contract: Optional[float] = None
    max_risk_contract: Optional[float] = None
    breakeven: Optional[float] = None
    catastrophe_sl_debit: Optional[float] = None
    catastrophe_sl_note: Optional[str] = None
    order_ticket_text: Optional[str] = None
    headline: str = ""
    detail: str = ""
    settled_spot: Optional[float] = None
    settled_limit_pnl: Optional[float] = None
    settled_natural_pnl: Optional[float] = None
    is_win: Optional[bool] = None
    conservative_otm: Optional[PostMocAltSpread] = None


class PostMocTriggeredAlert(BaseModel):
    alert_id: int = 0
    session_date: str
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    signal: PostMocSignal
    webhook_dispatched: bool = False


class PredictedCloseStrikeBar(BaseModel):
    strike: float
    net_gex: float
    role: Literal["MAGNET", "REPELLER", "NEUTRAL"] = "NEUTRAL"


class PredictedCloseMinuteRow(BaseModel):
    time_epoch: int
    time_cst: str
    minutes_to_close: int
    spot: float
    call_wall: float
    put_wall: float
    gamma_flip: float
    net_gex: float
    expected_move: float
    vix: float
    vix1d: float
    primary_magnet_strike: Optional[float] = None
    primary_magnet_gex: float = 0.0
    repeller_strike: Optional[float] = None
    repeller_gex: float = 0.0
    predicted_close: float
    predicted_low: float
    predicted_high: float
    gex_pull_pts: float
    confidence: PredictedCloseConfidence = "MEDIUM"
    actual_close: Optional[float] = None
    diff_pts: Optional[float] = None
    diff_pct: Optional[float] = None
    naive_err_pts: Optional[float] = None
    pred_err_pts: Optional[float] = None
    beat_spot: Optional[bool] = None
    regime_note: str = ""


class PredictedCloseDaySummary(BaseModel):
    rows_count: int = 0
    first_predicted_close: Optional[float] = None
    latest_predicted_close: Optional[float] = None
    actual_close: Optional[float] = None
    first_diff_pts: Optional[float] = None
    first_diff_pct: Optional[float] = None
    mean_abs_err_pts: Optional[float] = None
    mean_abs_err_pct: Optional[float] = None
    naive_mean_abs_err_pts: Optional[float] = None
    beat_spot_rate_pct: Optional[float] = None


class PredictedCloseDayResponse(BaseModel):
    ticker: str
    date: str
    is_today: bool
    source: Last30mDataSource
    phase: PredictedClosePhase
    current_time_cst: str
    minutes_to_window: Optional[int] = None
    available_dates: list[str] = Field(default_factory=list)
    preview: Optional[PredictedCloseMinuteRow] = None
    post_moc: Optional[PostMocSignal] = None
    strike_profile: list[PredictedCloseStrikeBar] = Field(default_factory=list)
    summary: PredictedCloseDaySummary
    rows: list[PredictedCloseMinuteRow] = Field(default_factory=list)


class PredictedCloseHistoryRow(BaseModel):
    date: str
    spot_1445: float
    call_wall: float
    put_wall: float
    gamma_flip: float
    net_gex: float
    primary_magnet_strike: Optional[float] = None
    predicted_close: float
    predicted_low: float
    predicted_high: float
    actual_close: float
    diff_pts: float
    diff_pct: float
    abs_err_pts: float
    abs_err_pct: float
    naive_err_pts: float
    beat_spot: bool
    in_predicted_range: bool
    confidence: PredictedCloseConfidence = "MEDIUM"


class PredictedCloseHistorySummary(BaseModel):
    total_days: int = 0
    mean_abs_err_pts: float = 0.0
    median_abs_err_pts: float = 0.0
    mean_abs_err_pct: float = 0.0
    naive_mean_abs_err_pts: float = 0.0
    edge_vs_spot_pts: float = 0.0
    within_5pts_pct: float = 0.0
    within_10pts_pct: float = 0.0
    in_range_pct: float = 0.0
    beat_spot_pct: float = 0.0
    direction_accuracy_pct: float = 0.0
    direction_sample_size: int = 0


class PredictedCloseHistoryResponse(BaseModel):
    ticker: str
    range_key: str
    start_date: str
    end_date: str
    summary: PredictedCloseHistorySummary
    rows: list[PredictedCloseHistoryRow] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Crowded-Flow Fade — OPRA Single-Leg Sweep Exhaustion 10-Wide Credit Spread
# ---------------------------------------------------------------------------

CrowdedFlowSideMode = Literal["BOTH", "BEAR_CALL_ONLY", "BULL_PUT_ONLY"]
CrowdedFlowDirection = Literal["BEAR_CALL_SPREAD", "BULL_PUT_SPREAD"]


class CrowdedFlowSpreadCandidate(BaseModel):
    label: str = "STANDARD (15pt OTM · 10-Wide)"
    direction: CrowdedFlowDirection
    right: Literal["C", "P"]
    expiration: str
    otm_distance_pts: float
    short_strike: float
    long_strike: float
    wing_width: float = 10.0
    short_bid: float
    short_ask: float
    short_mid: float
    short_delta: float = 0.0
    long_bid: float
    long_ask: float
    long_mid: float
    credit_mid: float
    credit_limit: float
    credit_natural: float
    net_credit_contract: float
    max_risk_contract: float
    return_on_risk_pct: float
    breakeven: float
    distance_to_short_pts: float
    order_ticket_text: str


class CrowdedFlowMinutePoint(BaseModel):
    time_epoch: int
    time_cst: str
    spot: float
    aggr_ofi_1m: float
    aggr_ofi_15m: float
    sl_ofi_15m: float
    kyles_lambda: float
    amihud: float
    markout_1m: float
    atm_net_qi: float
    sl_contracts: int = 0
    cob_contracts: int = 0


class CrowdedFlowTriggeredAlert(BaseModel):
    alert_id: int = 0
    session_date: str
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    direction: CrowdedFlowDirection
    spot_at_trigger: float
    aggr_ofi_15m: float
    kyles_lambda: float
    amihud: float
    markout_1m: float
    primary: CrowdedFlowSpreadCandidate
    conservative_alt: Optional[CrowdedFlowSpreadCandidate] = None
    settled_spot: Optional[float] = None
    settled_limit_pnl: Optional[float] = None
    settled_natural_pnl: Optional[float] = None
    alt_settled_limit_pnl: Optional[float] = None
    webhook_dispatched: bool = False


class CrowdedFlowLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    source: Last30mDataSource
    readiness: Last30mReadinessState
    headline: str
    subheadline: str
    window_start_cst: str = "11:30"
    window_end_cst: str = "14:15"
    minutes_to_window: Optional[int] = None
    spot: float = 0.0
    vix: float = 0.0
    vix1d: float = 0.0
    aggr_ofi_15m: float = 0.0
    ofi_threshold: float = 2500.0
    kyles_lambda: float = 0.0
    amihud: float = 0.0
    markout_1m: float = 0.0
    atm_net_qi: float = 0.0
    atm_mp_edge_abs: float = 0.0
    warmup_minutes: int = 0
    flow_feed_active: bool = False
    last_flow_sync_cst: Optional[str] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)
    primary_recommendation: Optional[CrowdedFlowSpreadCandidate] = None
    conservative_alt_recommendation: Optional[CrowdedFlowSpreadCandidate] = None
    triggered_alert: Optional[CrowdedFlowTriggeredAlert] = None
    recent_bars: list[CrowdedFlowMinutePoint] = Field(default_factory=list)
    webhooks_configured: bool = False


class CrowdedFlowSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    ofi_threshold: float = Field(default=2500.0, ge=500.0, le=15000.0)
    otm_distance_pts: float = Field(default=15.0, ge=5.0, le=50.0)
    wing_width: float = Field(default=10.0, ge=5.0, le=25.0)
    max_kyles_lambda: Optional[float] = Field(default=None, ge=1.0, le=100.0)
    window_start_cst: str = Field(default="11:30", pattern=r"^\d{2}:\d{2}$")
    window_end_cst: str = Field(default="14:15", pattern=r"^\d{2}:\d{2}$")
    side_mode: CrowdedFlowSideMode = "BOTH"
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    auto_fetch_if_missing: bool = True


class CrowdedFlowSimPositionState(BaseModel):
    status: Literal["OPEN", "SETTLED"]
    entry_time_cst: str
    entry_spot: float
    entry_aggr_ofi_15m: float
    entry_kyles_lambda: float
    ticket: CrowdedFlowSpreadCandidate
    current_mark_debit: float
    unrealized_pnl: float
    unrealized_pnl_pct_of_max: float
    peak_unrealized_pnl: float
    trough_unrealized_pnl: float
    in_profit_zone: bool
    dist_to_short_pts: float
    settled_spot: Optional[float] = None
    settled_payout: Optional[float] = None
    settled_limit_pnl: Optional[float] = None
    settled_natural_pnl: Optional[float] = None


class CrowdedFlowSimFrame(BaseModel):
    bar_index: int
    time_epoch: int
    time_cst: str
    readiness: Last30mReadinessState
    headline: str
    spot: float
    vix: float
    vix1d: float
    aggr_ofi_1m: float
    aggr_ofi_15m: float
    kyles_lambda: float
    amihud: float
    markout_1m: float
    atm_net_qi: float
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[CrowdedFlowSpreadCandidate] = None
    conservative_alt: Optional[CrowdedFlowSpreadCandidate] = None
    position: Optional[CrowdedFlowSimPositionState] = None


class CrowdedFlowSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    cached_dates: list[str] = Field(default_factory=list)
    all_available_dates: list[str] = Field(default_factory=list)
    ofi_threshold: float
    otm_distance_pts: float
    wing_width: float
    max_kyles_lambda: Optional[float] = None
    window_start_cst: str
    window_end_cst: str
    side_mode: CrowdedFlowSideMode
    total_frames: int
    entry_frame_index: Optional[int] = None
    triggered: bool = False
    direction: Optional[CrowdedFlowDirection] = None
    final_settle_spot: Optional[float] = None
    final_limit_pnl: Optional[float] = None
    final_natural_pnl: Optional[float] = None
    frames: list[CrowdedFlowSimFrame] = Field(default_factory=list)


class CrowdedFlowBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    ofi_threshold: float = Field(default=2500.0, ge=500.0, le=15000.0)
    otm_distance_pts: float = Field(default=15.0, ge=5.0, le=50.0)
    wing_width: float = Field(default=10.0, ge=5.0, le=25.0)
    max_kyles_lambda: Optional[float] = Field(default=None, ge=1.0, le=100.0)
    window_start_cst: str = Field(default="11:30", pattern=r"^\d{2}:\d{2}$")
    window_end_cst: str = Field(default="14:15", pattern=r"^\d{2}:\d{2}$")
    side_mode: CrowdedFlowSideMode = "BOTH"
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class CrowdedFlowTradeRecord(BaseModel):
    date: str
    entry_time_cst: str
    direction: CrowdedFlowDirection
    right: Literal["C", "P"]
    spot_entry: float
    settle_spot: float
    move_pts: float
    aggr_ofi_15m: float
    kyles_lambda: float
    amihud: float
    markout_1m: float
    vix: float
    short_strike: float
    long_strike: float
    wing_width: float
    credit_limit: float
    credit_natural: float
    max_risk_contract: float
    payout: float
    limit_pnl: float
    natural_pnl: float
    cumulative_limit_pnl: float
    is_win: bool


class CrowdedFlowBacktestSummary(BaseModel):
    total_days_scanned: int = 0
    total_trades: int = 0
    skipped_days: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    avg_credit_limit: float = 0.0
    avg_credit_natural: float = 0.0
    total_limit_pnl: float = 0.0
    total_natural_pnl: float = 0.0
    avg_trade_limit_pnl: float = 0.0
    profit_factor: float = 0.0
    profit_factor_natural: float = 0.0
    max_drawdown: float = 0.0
    t_stat: float = 0.0
    green_months: int = 0
    total_months: int = 0
    max_consecutive_losses: int = 0
    placebo_follow_trades: int = 0
    placebo_follow_win_rate_pct: float = 0.0
    placebo_follow_limit_pnl: float = 0.0
    bear_call: Last30mSideStats = Field(
        default_factory=lambda: Last30mSideStats(
            trades=0,
            wins=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            limit_pnl=0.0,
            natural_pnl=0.0,
            profit_factor=0.0,
            t_stat=0.0,
        )
    )
    bull_put: Last30mSideStats = Field(
        default_factory=lambda: Last30mSideStats(
            trades=0,
            wins=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            limit_pnl=0.0,
            natural_pnl=0.0,
            profit_factor=0.0,
            t_stat=0.0,
        )
    )


class CrowdedFlowBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    cached_days_count: int = 0
    spx_sessions_in_range: int = 0
    missing_dates_in_range: int = 0
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    ofi_threshold: float
    otm_distance_pts: float
    wing_width: float
    max_kyles_lambda: Optional[float] = None
    window_start_cst: str
    window_end_cst: str
    side_mode: CrowdedFlowSideMode
    summary: CrowdedFlowBacktestSummary
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[CrowdedFlowTradeRecord] = Field(default_factory=list)


class CrowdedFlowSyncRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    max_days: int = Field(default=5, ge=1, le=20)


class CrowdedFlowSyncResponse(BaseModel):
    ticker: str
    synced_dates: list[str] = Field(default_factory=list)
    failed_dates: list[str] = Field(default_factory=list)
    already_cached_count: int = 0
    total_cached_count: int = 0


# ==============================================================================
# Last 10 Mins (14:51 CST Post-MOC Imbalance Follow) Dedicated Desk Models
# ==============================================================================

Last10mSideMode = Literal["BOTH", "BULL_PUT_ONLY", "BEAR_CALL_ONLY"]


class Last10mKillSwitchState(BaseModel):
    status: Literal["ARMED", "STAND_DOWN"] = "ARMED"
    window_size: int = 10
    min_trades_to_trip: int = 4
    trades_in_window: int = 0
    rolling_natural_pnl: float = 0.0
    rolling_win_rate_pct: float = 0.0
    min_pnl_threshold_usd: float = -600.0
    min_wr_threshold_pct: float = 50.0
    tripped_reason: Optional[str] = None
    tripped_at: Optional[str] = None
    last_trade_date: Optional[str] = None
    updated_at: Optional[str] = None


class Last10mLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    source: Last30mDataSource
    readiness: Last30mReadinessState
    headline: str
    subheadline: str
    minutes_to_trigger: Optional[int] = None
    spot: float = 0.0
    vix: float = 0.0
    vix1d: float = 0.0
    is_contango: bool = True
    is_month_end: bool = False
    spot_1449: Optional[float] = None
    spot_1450: Optional[float] = None
    spot_1451: Optional[float] = None
    day_open: Optional[float] = None
    day_change_pts: Optional[float] = None
    moc_shock_pts: Optional[float] = None
    moc_bar_pts: Optional[float] = None
    shock_threshold_pts: float = 3.5
    min_moc_bar_pts: float = 1.5
    kill_switch: Optional[Last10mKillSwitchState] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)
    signal: PostMocSignal
    triggered_alert: Optional[PostMocTriggeredAlert] = None
    webhooks_configured: bool = False


class Last10mSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    wing_width: float = Field(default=10.0, ge=5.0, le=25.0)
    shock_threshold_pts: float = Field(default=3.5, ge=1.0, le=15.0)
    otm_cushion_pts: float = Field(default=0.0, ge=0.0, le=15.0)
    skip_month_end: bool = True
    require_contango: bool = True
    require_counter_day_trend: bool = True
    min_moc_bar_pts: float = Field(default=1.5, ge=0.0, le=10.0)
    side_mode: Last10mSideMode = "BEAR_CALL_ONLY"
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    fetch_if_missing: bool = False


class Last10mSimPositionState(BaseModel):
    status: Literal["OPEN", "SETTLED"]
    entry_time_cst: str
    entry_spot: float
    moc_shock_pts: float
    direction: Literal["BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"]
    right: Literal["P", "C"]
    short_strike: float
    long_strike: float
    wing_width: float
    credit_limit: float
    credit_natural: float
    max_risk_contract: float
    net_credit_contract: float
    breakeven: float
    catastrophe_sl_debit: float
    order_ticket_text: str
    current_mark_debit: float
    sl_breached: bool = False
    unrealized_pnl: float
    unrealized_pnl_pct_of_max: float
    peak_unrealized_pnl: float
    trough_unrealized_pnl: float
    in_profit_zone: bool
    dist_to_short_pts: float
    settled_spot: Optional[float] = None
    settled_payout: Optional[float] = None
    settled_limit_pnl: Optional[float] = None
    settled_natural_pnl: Optional[float] = None


class Last10mSimFrame(BaseModel):
    bar_index: int
    time_epoch: int
    time_cst: str
    readiness: Last30mReadinessState
    headline: str
    spot: float
    vix: float
    vix1d: float
    is_contango: bool
    spot_1449: Optional[float] = None
    live_shock_pts: Optional[float] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)
    signal: Optional[PostMocSignal] = None
    position: Optional[Last10mSimPositionState] = None


class Last10mSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    wing_width: float
    shock_threshold_pts: float
    otm_cushion_pts: float
    skip_month_end: bool
    require_contango: bool
    require_counter_day_trend: bool = True
    min_moc_bar_pts: float = 1.5
    side_mode: Last10mSideMode
    is_month_end: bool = False
    day_open: Optional[float] = None
    total_frames: int
    entry_frame_index: Optional[int] = None
    triggered: bool = False
    direction: Optional[Literal["BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"]] = None
    spot_1449: Optional[float] = None
    spot_1451: Optional[float] = None
    moc_shock_pts: Optional[float] = None
    final_settle_spot: Optional[float] = None
    final_limit_pnl: Optional[float] = None
    final_natural_pnl: Optional[float] = None
    frames: list[Last10mSimFrame] = Field(default_factory=list)


class Last10mBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    wing_width: float = Field(default=10.0, ge=5.0, le=25.0)
    shock_threshold_pts: float = Field(default=3.5, ge=1.0, le=15.0)
    otm_cushion_pts: float = Field(default=0.0, ge=0.0, le=15.0)
    skip_month_end: bool = True
    require_contango: bool = True
    require_counter_day_trend: bool = True
    min_moc_bar_pts: float = Field(default=1.5, ge=0.0, le=10.0)
    side_mode: Last10mSideMode = "BEAR_CALL_ONLY"
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    enforce_kill_switch: bool = True


class Last10mTradeRecord(BaseModel):
    date: str
    direction: Literal["BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"]
    right: Literal["P", "C"]
    day_open: float = 0.0
    spot_1449: float
    spot_1450: float = 0.0
    spot_1451: float
    moc_shock_pts: float
    moc_bar_pts: float = 0.0
    is_counter_day: bool = True
    settle_spot: float
    vix: float
    vix1d: float
    is_contango: bool
    is_month_end: bool
    short_strike: float
    long_strike: float
    wing_width: float
    credit_limit: float
    credit_natural: float
    max_risk_contract: float
    payout: float
    limit_pnl: float
    natural_pnl: float
    cumulative_limit_pnl: float
    is_win: bool
    dquote_reversal: bool = False
    dquote_reversal_time_cst: Optional[str] = None


class Last10mBacktestSummary(BaseModel):
    total_days_scanned: int = 0
    total_trades: int = 0
    skipped_days: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    avg_credit_limit: float = 0.0
    avg_credit_natural: float = 0.0
    total_limit_pnl: float = 0.0
    total_natural_pnl: float = 0.0
    avg_trade_limit_pnl: float = 0.0
    profit_factor: float = 0.0
    profit_factor_natural: float = 0.0
    max_drawdown: float = 0.0
    t_stat: float = 0.0
    green_years: int = 0
    total_years: int = 0
    green_months: int = 0
    total_months: int = 0
    max_consecutive_losses: int = 0
    kill_switch_skipped: int = 0
    bull_put: Last30mSideStats = Field(
        default_factory=lambda: Last30mSideStats(
            trades=0,
            wins=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            limit_pnl=0.0,
            natural_pnl=0.0,
            profit_factor=0.0,
            t_stat=0.0,
        )
    )
    bear_call: Last30mSideStats = Field(
        default_factory=lambda: Last30mSideStats(
            trades=0,
            wins=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            limit_pnl=0.0,
            natural_pnl=0.0,
            profit_factor=0.0,
            t_stat=0.0,
        )
    )


class Last10mBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    wing_width: float
    shock_threshold_pts: float
    otm_cushion_pts: float
    skip_month_end: bool
    require_contango: bool
    require_counter_day_trend: bool = True
    min_moc_bar_pts: float = 1.5
    side_mode: Last10mSideMode
    enforce_kill_switch: bool = True
    kill_switch: Optional[Last10mKillSwitchState] = None
    summary: Last10mBacktestSummary
    yearly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[Last10mTradeRecord] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Last 5 Mins — 14:56 CST d-Quote Follow Credit Spread Desk Models
# ---------------------------------------------------------------------------

Last5mDquoteType = Literal["ACCEL", "REVERSAL", "FRESH"]
Last5mDquoteFilter = Literal["ALL", "ACCEL", "REVERSAL", "FRESH"]
Last5mTripleConflictMode = Literal["STEP_OUT_10PT", "SKIP", "OFF"]
Last5mSignalStatus = Literal[
    "NO_DATA",
    "WAITING_1455",
    "WATCHING_DQUOTE",
    "NO_SIGNAL",
    "SIGNAL_FIRED",
    "SETTLED",
]


class Last5mAltSpread(BaseModel):
    label: str
    wing_width: float
    otm_cushion_pts: float
    short_strike: float
    long_strike: float
    right: Literal["P", "C"]
    credit_mid: float
    credit_limit: float
    credit_natural: float
    net_credit_contract: float
    max_risk_contract: float
    breakeven: float
    order_ticket_text: str


class Last5mSignal(BaseModel):
    status: Last5mSignalStatus
    session_date: str
    triggered_time_cst: Optional[str] = None
    headline: str
    detail: str
    spot_1449: Optional[float] = None
    spot_1454: Optional[float] = None
    spot_1456: Optional[float] = None
    moc_pre_pts: Optional[float] = None
    bar55_pts: Optional[float] = None
    bar55_threshold_pts: float = 2.0
    dquote_type: Optional[Last5mDquoteType] = None
    day_open: Optional[float] = None
    net_gex: Optional[float] = None
    triple_conflict: bool = False
    stepped_out_10pt: bool = False
    direction: Optional[Literal["BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"]] = None
    right: Optional[Literal["P", "C"]] = None
    expiration: Optional[str] = None
    short_strike: Optional[float] = None
    long_strike: Optional[float] = None
    wing_width: float = 10.0
    otm_cushion_pts: float = 5.0
    credit_mid: Optional[float] = None
    credit_limit: Optional[float] = None
    credit_natural: Optional[float] = None
    net_credit_contract: Optional[float] = None
    max_risk_contract: Optional[float] = None
    breakeven: Optional[float] = None
    catastrophe_sl_debit: Optional[float] = None
    order_ticket_text: Optional[str] = None
    alt_otm0_spread: Optional[Last5mAltSpread] = None
    settled_spot: Optional[float] = None
    settled_payout: Optional[float] = None
    settled_limit_pnl: Optional[float] = None
    settled_natural_pnl: Optional[float] = None


class Last5mTriggeredAlert(BaseModel):
    alert_id: int
    session_date: str
    triggered_at: str
    triggered_time_cst: str
    ticker: str = "SPX"
    signal: Last5mSignal
    webhook_dispatched: bool = False


class Last5mKillSwitchState(BaseModel):
    status: Literal["ARMED", "STAND_DOWN"] = "ARMED"
    window_size: int = 10
    min_trades_to_trip: int = 4
    trades_in_window: int = 0
    rolling_natural_pnl: float = 0.0
    rolling_win_rate_pct: float = 0.0
    min_pnl_threshold_usd: float = -500.0
    min_wr_threshold_pct: float = 70.0
    tripped_reason: Optional[str] = None
    tripped_at: Optional[str] = None
    last_trade_date: Optional[str] = None
    updated_at: Optional[str] = None


class Last5mLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    source: Last30mDataSource
    readiness: Last30mReadinessState
    headline: str
    subheadline: str
    minutes_to_trigger: Optional[int] = None
    spot: float = 0.0
    vix: float = 0.0
    vix1d: float = 0.0
    is_contango: bool = True
    is_month_end: bool = False
    spot_1449: Optional[float] = None
    spot_1454: Optional[float] = None
    spot_1456: Optional[float] = None
    moc_pre_pts: Optional[float] = None
    bar55_pts: Optional[float] = None
    bar55_threshold_pts: float = 2.0
    min_credit_limit: float = 0.20
    dquote_type: Optional[Last5mDquoteType] = None
    day_open: Optional[float] = None
    net_gex: Optional[float] = None
    triple_conflict: bool = False
    triple_conflict_mode: Last5mTripleConflictMode = "STEP_OUT_10PT"
    kill_switch: Optional[Last5mKillSwitchState] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)
    signal: Last5mSignal
    triggered_alert: Optional[Last5mTriggeredAlert] = None
    webhooks_configured: bool = False


class Last5mSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    wing_width: float = Field(default=10.0, ge=5.0, le=25.0)
    otm_cushion_pts: float = Field(default=5.0, ge=0.0, le=15.0)
    bar55_threshold_pts: float = Field(default=2.0, ge=1.0, le=15.0)
    min_credit_limit: float = Field(default=0.20, ge=0.05, le=5.0)
    dquote_filter: Last5mDquoteFilter = "ALL"
    side_mode: Last10mSideMode = "BOTH"
    triple_conflict_mode: Last5mTripleConflictMode = "STEP_OUT_10PT"
    skip_month_end: bool = False
    require_contango: bool = False
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    fetch_if_missing: bool = True


class Last5mSimPositionState(BaseModel):
    status: Literal["OPEN", "SETTLED"]
    entry_time_cst: str
    entry_spot: float
    bar55_pts: float
    dquote_type: Last5mDquoteType
    triple_conflict: bool = False
    stepped_out_10pt: bool = False
    direction: Literal["BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"]
    right: Literal["P", "C"]
    short_strike: float
    long_strike: float
    wing_width: float
    otm_cushion_pts: float
    credit_limit: float
    credit_natural: float
    max_risk_contract: float
    net_credit_contract: float
    breakeven: float
    catastrophe_sl_debit: float
    order_ticket_text: str
    current_mark_debit: float
    sl_breached: bool = False
    unrealized_pnl: float
    unrealized_pnl_pct_of_max: float
    peak_unrealized_pnl: float
    trough_unrealized_pnl: float
    in_profit_zone: bool
    dist_to_short_pts: float
    settled_spot: Optional[float] = None
    settled_payout: Optional[float] = None
    settled_limit_pnl: Optional[float] = None
    settled_natural_pnl: Optional[float] = None


class Last5mSimFrame(BaseModel):
    bar_index: int
    time_epoch: int
    time_cst: str
    readiness: Last30mReadinessState
    headline: str
    spot: float
    vix: float
    vix1d: float
    is_contango: bool
    spot_1449: Optional[float] = None
    spot_1454: Optional[float] = None
    live_bar55_pts: Optional[float] = None
    dquote_type: Optional[Last5mDquoteType] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)
    signal: Optional[Last5mSignal] = None
    position: Optional[Last5mSimPositionState] = None


class Last5mSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    wing_width: float
    otm_cushion_pts: float
    bar55_threshold_pts: float
    min_credit_limit: float
    dquote_filter: Last5mDquoteFilter
    side_mode: Last10mSideMode
    triple_conflict_mode: Last5mTripleConflictMode = "STEP_OUT_10PT"
    skip_month_end: bool = False
    require_contango: bool = False
    is_month_end: bool = False
    day_open: Optional[float] = None
    net_gex: Optional[float] = None
    triple_conflict: bool = False
    total_frames: int
    entry_frame_index: Optional[int] = None
    triggered: bool = False
    direction: Optional[Literal["BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"]] = None
    dquote_type: Optional[Last5mDquoteType] = None
    spot_1449: Optional[float] = None
    spot_1454: Optional[float] = None
    spot_1456: Optional[float] = None
    moc_pre_pts: Optional[float] = None
    bar55_pts: Optional[float] = None
    final_settle_spot: Optional[float] = None
    final_limit_pnl: Optional[float] = None
    final_natural_pnl: Optional[float] = None
    frames: list[Last5mSimFrame] = Field(default_factory=list)


class Last5mBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    wing_width: float = Field(default=10.0, ge=5.0, le=25.0)
    otm_cushion_pts: float = Field(default=5.0, ge=0.0, le=15.0)
    bar55_threshold_pts: float = Field(default=2.0, ge=1.0, le=15.0)
    min_credit_limit: float = Field(default=0.20, ge=0.05, le=5.0)
    dquote_filter: Last5mDquoteFilter = "ALL"
    side_mode: Last10mSideMode = "BOTH"
    triple_conflict_mode: Last5mTripleConflictMode = "STEP_OUT_10PT"
    skip_month_end: bool = False
    require_contango: bool = False
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    enforce_kill_switch: bool = True


class Last5mTradeRecord(BaseModel):
    date: str
    direction: Literal["BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"]
    right: Literal["P", "C"]
    dquote_type: Last5mDquoteType
    day_open: float = 0.0
    net_gex: float = 0.0
    triple_conflict: bool = False
    stepped_out_10pt: bool = False
    spot_1449: float
    spot_1454: float
    spot_1456: float
    moc_pre_pts: float
    bar55_pts: float
    settle_spot: float
    vix: float
    vix1d: float
    is_contango: bool
    is_month_end: bool
    short_strike: float
    long_strike: float
    wing_width: float
    otm_cushion_pts: float
    credit_limit: float
    credit_natural: float
    max_risk_contract: float
    payout: float
    limit_pnl: float
    natural_pnl: float
    cumulative_limit_pnl: float
    is_win: bool


class Last5mBacktestSummary(BaseModel):
    total_days_scanned: int = 0
    total_trades: int = 0
    skipped_days: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    avg_credit_limit: float = 0.0
    avg_credit_natural: float = 0.0
    total_limit_pnl: float = 0.0
    total_natural_pnl: float = 0.0
    avg_trade_limit_pnl: float = 0.0
    profit_factor: float = 0.0
    profit_factor_natural: float = 0.0
    max_drawdown: float = 0.0
    t_stat: float = 0.0
    green_years: int = 0
    total_years: int = 0
    green_months: int = 0
    total_months: int = 0
    max_consecutive_losses: int = 0
    kill_switch_skipped: int = 0
    bull_put: Last30mSideStats = Field(
        default_factory=lambda: Last30mSideStats(
            trades=0,
            wins=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            limit_pnl=0.0,
            natural_pnl=0.0,
            profit_factor=0.0,
            t_stat=0.0,
        )
    )
    bear_call: Last30mSideStats = Field(
        default_factory=lambda: Last30mSideStats(
            trades=0,
            wins=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            limit_pnl=0.0,
            natural_pnl=0.0,
            profit_factor=0.0,
            t_stat=0.0,
        )
    )
    accel: Last30mSideStats = Field(
        default_factory=lambda: Last30mSideStats(
            trades=0,
            wins=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            limit_pnl=0.0,
            natural_pnl=0.0,
            profit_factor=0.0,
            t_stat=0.0,
        )
    )
    reversal: Last30mSideStats = Field(
        default_factory=lambda: Last30mSideStats(
            trades=0,
            wins=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            limit_pnl=0.0,
            natural_pnl=0.0,
            profit_factor=0.0,
            t_stat=0.0,
        )
    )
    fresh: Last30mSideStats = Field(
        default_factory=lambda: Last30mSideStats(
            trades=0,
            wins=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            limit_pnl=0.0,
            natural_pnl=0.0,
            profit_factor=0.0,
            t_stat=0.0,
        )
    )


class Last5mBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    wing_width: float
    otm_cushion_pts: float
    bar55_threshold_pts: float
    min_credit_limit: float
    dquote_filter: Last5mDquoteFilter
    side_mode: Last10mSideMode
    triple_conflict_mode: Last5mTripleConflictMode = "STEP_OUT_10PT"
    skip_month_end: bool = False
    require_contango: bool = False
    enforce_kill_switch: bool = True
    kill_switch: Optional[Last5mKillSwitchState] = None
    summary: Last5mBacktestSummary
    yearly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[Last5mTradeRecord] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Dedicated Iron Condor Multi-Year Backtest Models
# ---------------------------------------------------------------------------

IronCondorTrancheMode = Literal["BOTH", "MORNING", "AFTERNOON"]
IronCondorExitMode = Literal["HOLD_TO_CLOSE", "TP50_SL2X", "SPOT_TOUCH_TESTED"]
IronCondorRegimeFilter = Literal["ALL", "POS_GEX", "CONTANGO"]


class IronCondorKillSwitchState(BaseModel):
    status: Literal["ARMED", "STAND_DOWN"] = "ARMED"
    window_size: int = 10
    min_trades_to_trip: int = 4
    trades_in_window: int = 0
    rolling_natural_pnl: float = 0.0
    rolling_win_rate_pct: float = 0.0
    min_pnl_threshold_usd: float = -2000.0
    min_wr_threshold_pct: float = 60.0
    tripped_reason: Optional[str] = None
    tripped_at: Optional[str] = None
    last_trade_date: Optional[str] = None
    updated_at: Optional[str] = None


class IronCondorBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    tranche_mode: IronCondorTrancheMode = "BOTH"
    wing_width: float = Field(default=10.0, ge=1.0, le=50.0)
    exit_mode: IronCondorExitMode = "HOLD_TO_CLOSE"
    regime_filter: IronCondorRegimeFilter = "ALL"
    skip_fomc: bool = True
    skip_thursday: bool = True
    skip_month_end: bool = True
    skip_nfp_morning: bool = True
    max_morning_eff_ratio: float = Field(default=0.28, ge=0.0, le=1.0)
    min_short_dist_pct: float = Field(default=0.40, ge=0.0, le=5.0)
    afternoon_skip_morning_breach: bool = True
    afternoon_max_vix_chg: float = Field(default=1.0, ge=0.0, le=20.0)
    min_side_credit: float = Field(default=0.25, ge=0.05, le=5.0)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    enforce_kill_switch: bool = True


class IronCondorLiveReadiness(BaseModel):
    session_date: str
    time_cst: str
    ticker: str
    spot: float
    vix: float
    vix1d: float
    is_contango: bool
    morning_eff_ratio: float
    vix_change_from_open: Optional[float] = None
    morning_ref_put_short: Optional[float] = None
    morning_ref_call_short: Optional[float] = None
    g3_all_clear: bool
    kill_switch: Optional[IronCondorKillSwitchState] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)


class IronCondorTradeRecord(BaseModel):
    date: str
    tranche: Literal["MORNING", "AFTERNOON"]
    entry_time_cst: str
    exit_time_cst: str
    exit_reason: str
    spot_entry: float
    settle_spot: float
    vix: float
    vix1d: float
    net_gex: float
    is_pos_gex: bool
    is_contango: bool
    eff_ratio: float = 0.0
    min_short_dist_pct: float = 0.0
    put_long_strike: float
    put_short_strike: float
    call_short_strike: float
    call_long_strike: float
    put_short_delta: float
    call_short_delta: float
    wing_width: float
    credit_limit: float
    credit_natural: float
    max_risk_contract: float
    exit_cost_limit: float
    exit_cost_natural: float
    limit_pnl: float
    natural_pnl: float
    cumulative_limit_pnl: float
    is_win: bool


class IronCondorTrancheStats(BaseModel):
    trades: int = 0
    wins: int = 0
    win_rate_pct: float = 0.0
    avg_credit_limit: float = 0.0
    limit_pnl: float = 0.0
    natural_pnl: float = 0.0
    profit_factor: float = 0.0
    t_stat: float = 0.0


class IronCondorBacktestSummary(BaseModel):
    total_days_scanned: int = 0
    total_trades: int = 0
    skipped_days: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    avg_credit_limit: float = 0.0
    avg_credit_natural: float = 0.0
    avg_max_risk_contract: float = 0.0
    total_limit_pnl: float = 0.0
    total_natural_pnl: float = 0.0
    avg_trade_limit_pnl: float = 0.0
    profit_factor: float = 0.0
    profit_factor_natural: float = 0.0
    max_drawdown: float = 0.0
    t_stat: float = 0.0
    green_years: int = 0
    total_years: int = 0
    green_months: int = 0
    total_months: int = 0
    max_consecutive_losses: int = 0
    kill_switch_skipped: int = 0
    morning: IronCondorTrancheStats = Field(default_factory=IronCondorTrancheStats)
    afternoon: IronCondorTrancheStats = Field(default_factory=IronCondorTrancheStats)


class IronCondorBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    tranche_mode: IronCondorTrancheMode
    wing_width: float
    exit_mode: IronCondorExitMode
    regime_filter: IronCondorRegimeFilter
    skip_fomc: bool = True
    skip_thursday: bool = True
    skip_month_end: bool = True
    skip_nfp_morning: bool = True
    max_morning_eff_ratio: float = 0.28
    min_short_dist_pct: float = 0.40
    afternoon_skip_morning_breach: bool = True
    afternoon_max_vix_chg: float = 1.0
    enforce_kill_switch: bool = True
    kill_switch: Optional[IronCondorKillSwitchState] = None
    summary: IronCondorBacktestSummary
    yearly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[IronCondorTradeRecord] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Dedicated Long Strangles (Month-End) Live, Simulated & Historical Models
# ---------------------------------------------------------------------------

LongStrangleTranche = Literal["PRIMARY_1030", "BONUS_1445"]
LongStrangleTrancheMode = Literal["BOTH", "PRIMARY_1030", "BONUS_1445"]
LongStrangleStructureMode = Literal["STRANGLE_25D", "STRANGLE_15D", "STRADDLE"]
LongStranglePrimaryExitMode = Literal["TP_200_BE", "TP_200", "HTC", "TP_100", "TR_50_25"]
LongStrangleBonusExitMode = Literal["HTC", "TR_50_25", "TP_100"]


class LongStrangleSignal(BaseModel):
    tranche: LongStrangleTranche
    tranche_label: str
    structure_mode: LongStrangleStructureMode = "STRANGLE_25D"
    expiration: str
    entry_time_cst: str
    spot_at_entry: float
    call_strike: float
    put_strike: float
    call_delta: float
    put_delta: float
    call_ask: float
    call_mid: float
    call_bid: float
    put_ask: float
    put_mid: float
    put_bid: float
    debit_natural: float          # pts (call_ask + put_ask)
    debit_mid: float              # pts (call_mid + put_mid)
    debit_natural_contract: float # dollars
    debit_mid_contract: float     # dollars
    spread_pct: float
    tp_target_pts: Optional[float] = None       # 3.0x debit_natural for TP_200/TP_200_BE (or 2.0x for TP_100)
    tp_target_contract: Optional[float] = None
    be_arm_pts: Optional[float] = None          # 1.75x debit_natural (+75% MFE arms BE ratchet)
    be_floor_pts: Optional[float] = None        # 1.10x debit_natural (+10% protective floor)
    be_armed: bool = False
    be_armed_time_cst: Optional[str] = None
    mfe_pct: float = 0.0
    exit_rule_label: str
    is_quarter_end: bool = False
    vix: float = 0.0
    implied_move_pct: float = 0.0
    net_gex_0dte_b: Optional[float] = None
    spot_in_walls: Optional[bool] = None
    atm_iv_pct: Optional[float] = None
    iv_to_vix: Optional[float] = None
    mtd_ret_pct: Optional[float] = None
    order_ticket: str
    xsp_reference: str
    # Live / settled tracking
    status: Literal["OPEN", "TP_HIT", "BE_LOCK", "CASH_SETTLED"] = "OPEN"
    current_value_nat: Optional[float] = None
    current_value_mid: Optional[float] = None
    live_pnl_nat: Optional[float] = None
    live_pnl_mid: Optional[float] = None
    live_roi_nat_pct: Optional[float] = None
    exit_time_cst: Optional[str] = None
    exit_reason: Optional[str] = None
    settle_spot: Optional[float] = None
    settled_pnl_nat: Optional[float] = None
    settled_pnl_mid: Optional[float] = None


class LongStrangleTriggeredAlert(BaseModel):
    date: str
    tranche: LongStrangleTranche
    fired_at_cst: str
    fired_at_iso: str
    signal: LongStrangleSignal


class LongStrangleTrancheReadiness(BaseModel):
    tranche: LongStrangleTranche
    label: str
    entry_window_cst: str
    state: Last30mReadinessState
    state_reason: str
    eligible_today: bool
    is_fired: bool = False
    gates: list[Last30mGateItem] = Field(default_factory=list)
    preview_signal: Optional[LongStrangleSignal] = None
    triggered_alert: Optional[LongStrangleTriggeredAlert] = None


class LongStrangleKillSwitchTrancheStatus(BaseModel):
    tranche: LongStrangleTranche
    tranche_label: str
    window_size: int = 8
    trades_in_window: int = 0
    win_rate_pct: float = 0.0
    min_win_rate_pct: float = 45.0
    rolling_pnl_usd: float = 0.0
    avg_real_imp_ratio: Optional[float] = None
    min_real_imp_ratio: float = 1.05
    tripped: bool = False
    manually_rearmed: bool = False
    reason: str = "ARMED"


class LongStrangleKillSwitchStatus(BaseModel):
    any_tripped: bool = False
    live_trades_recorded: int = 0
    rearm_watermark_iso: Optional[str] = None
    tranches: list[LongStrangleKillSwitchTrancheStatus] = Field(default_factory=list)


class LongStrangleKillSwitchRearmRequest(BaseModel):
    target: Literal["ALL", "PRIMARY_1030", "BONUS_1445"] = "ALL"


class LongStrangleLiveResponse(BaseModel):
    ticker: str
    timestamp_cst: str
    session_date: str
    data_source: Last30mDataSource
    is_month_end: bool
    is_quarter_end: bool
    next_month_end_date: str
    next_month_end_is_quarter_end: bool
    days_until_next_month_end: int
    spot: float = 0.0
    vix: float = 0.0
    vix1d: float = 0.0
    net_gex_0dte_b: Optional[float] = None
    call_wall: Optional[float] = None
    put_wall: Optional[float] = None
    spot_in_walls: Optional[bool] = None
    mtd_ret_pct: Optional[float] = None
    state: Last30mReadinessState
    state_reason: str
    primary_1030: LongStrangleTrancheReadiness
    bonus_1445: LongStrangleTrancheReadiness
    triggered_alerts: list[LongStrangleTriggeredAlert] = Field(default_factory=list)
    kill_switch: Optional[LongStrangleKillSwitchStatus] = None
    notes: list[str] = Field(default_factory=list)


class LongStrangleSimRequest(BaseModel):
    ticker: str = "SPX"
    date: str
    tranche_mode: LongStrangleTrancheMode = "BOTH"
    structure_mode: LongStrangleStructureMode = "STRANGLE_25D"
    primary_exit_mode: LongStranglePrimaryExitMode = "TP_200_BE"
    primary_skip_fomc: bool = True
    primary_skip_dec_year_end: bool = True
    primary_max_am_exhaust_ratio: float = Field(default=1.90, ge=0.0, le=10.0)
    primary_skip_pos_gex_pin: bool = True
    primary_pos_gex_min_b: float = 1.0
    bonus_exit_mode: LongStrangleBonusExitMode = "HTC"
    bonus_skip_quarter_end: bool = True
    bonus_skip_fomc: bool = True
    bonus_max_spread_pct: float = 10.0
    bonus_max_iv_vix_ratio: float = 1.80
    bonus_skip_neg_gex_up_month: bool = True
    bonus_up_month_mtd_pct: float = 1.5
    allow_non_month_end: bool = False
    fee_per_leg: float = 1.30


class LongStrangleSimPositionState(BaseModel):
    tranche: LongStrangleTranche
    tranche_label: str
    status: Literal["WAITING", "SKIPPED", "OPEN", "TP_HIT", "BE_LOCK", "TRAIL_STOP", "CASH_SETTLED"]
    skip_reason: Optional[str] = None
    entry_time_cst: Optional[str] = None
    call_strike: Optional[float] = None
    put_strike: Optional[float] = None
    debit_natural: Optional[float] = None
    debit_mid: Optional[float] = None
    tp_target_pts: Optional[float] = None
    be_armed: bool = False
    be_floor_pts: Optional[float] = None
    current_value_nat: Optional[float] = None
    current_value_mid: Optional[float] = None
    mtm_pnl_nat: Optional[float] = None
    mtm_pnl_mid: Optional[float] = None
    mtm_roi_nat_pct: Optional[float] = None
    mfe_pct: Optional[float] = None
    exit_time_cst: Optional[str] = None
    exit_reason: Optional[str] = None
    order_ticket: Optional[str] = None


class LongStrangleSimFrame(BaseModel):
    time_cst: str
    epoch: int
    spot: float
    vix: float
    primary_pos: LongStrangleSimPositionState
    bonus_pos: LongStrangleSimPositionState
    combined_pnl_nat: float = 0.0
    combined_pnl_mid: float = 0.0


class LongStrangleSimResponse(BaseModel):
    ticker: str
    date: str
    is_month_end: bool
    is_quarter_end: bool
    day_open: float
    settle_spot: float
    day_range_pct: float
    tranche_mode: LongStrangleTrancheMode
    structure_mode: LongStrangleStructureMode
    primary_exit_mode: LongStranglePrimaryExitMode
    primary_skip_fomc: bool = True
    primary_skip_dec_year_end: bool = True
    primary_max_am_exhaust_ratio: float = 1.90
    primary_skip_pos_gex_pin: bool = True
    primary_pos_gex_min_b: float = 1.0
    bonus_exit_mode: LongStrangleBonusExitMode
    bonus_skip_quarter_end: bool
    bonus_skip_fomc: bool = True
    bonus_max_spread_pct: float = 10.0
    bonus_max_iv_vix_ratio: float = 1.80
    bonus_skip_neg_gex_up_month: bool = True
    bonus_up_month_mtd_pct: float = 1.5
    frames: list[LongStrangleSimFrame] = Field(default_factory=list)
    final_primary: LongStrangleSimPositionState
    final_bonus: LongStrangleSimPositionState
    combined_final_pnl_nat: float = 0.0
    combined_final_pnl_mid: float = 0.0


class LongStrangleBacktestRequest(BaseModel):
    ticker: str = "SPX"
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    tranche_mode: LongStrangleTrancheMode = "BOTH"
    structure_mode: LongStrangleStructureMode = "STRANGLE_25D"
    primary_exit_mode: LongStranglePrimaryExitMode = "TP_200_BE"
    primary_skip_fomc: bool = True
    primary_skip_dec_year_end: bool = True
    primary_max_am_exhaust_ratio: float = Field(default=1.90, ge=0.0, le=10.0)
    primary_skip_pos_gex_pin: bool = True
    primary_pos_gex_min_b: float = 1.0
    bonus_exit_mode: LongStrangleBonusExitMode = "HTC"
    bonus_skip_quarter_end: bool = True
    bonus_skip_fomc: bool = True
    bonus_max_spread_pct: float = 10.0
    bonus_max_iv_vix_ratio: float = 1.80
    bonus_skip_neg_gex_up_month: bool = True
    bonus_up_month_mtd_pct: float = 1.5
    fee_per_leg: float = 1.30


class LongStrangleTradeRecord(BaseModel):
    date: str
    tranche: LongStrangleTranche
    tranche_label: str
    structure_mode: LongStrangleStructureMode
    is_quarter_end: bool
    entry_time_cst: str
    exit_time_cst: str
    exit_reason: str
    spot_at_entry: float
    settle_spot: float
    realized_move_pct: float
    implied_move_pct: float
    vix: float
    call_strike: float
    put_strike: float
    debit_natural: float          # dollars
    debit_mid: float              # dollars
    exit_value_natural: float     # dollars
    exit_value_mid: float         # dollars
    natural_pnl: float            # dollars (after fees)
    mid_pnl: float                # dollars (after fees)
    roi_natural_pct: float
    mfe_pct: float
    cumulative_natural_pnl: float
    is_win: bool
    net_gex_0dte_b: Optional[float] = None
    spot_in_walls: Optional[bool] = None
    iv_to_vix: Optional[float] = None
    mtd_ret_pct: Optional[float] = None


class LongStrangleTrancheStats(BaseModel):
    trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    avg_debit_natural: float = 0.0
    total_natural_pnl: float = 0.0
    total_mid_pnl: float = 0.0
    roi_natural_pct: float = 0.0
    profit_factor_natural: float = 0.0
    profit_factor_mid: float = 0.0
    max_drawdown_natural: float = 0.0
    t_stat_natural: float = 0.0
    green_years: int = 0
    total_years: int = 0


class LongStrangleBacktestSummary(BaseModel):
    total_month_end_days: int = 0
    quarter_end_days: int = 0
    non_quarter_end_days: int = 0
    total_trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    avg_debit_natural: float = 0.0
    avg_debit_mid: float = 0.0
    total_natural_pnl: float = 0.0
    total_mid_pnl: float = 0.0
    roi_natural_pct: float = 0.0
    profit_factor_natural: float = 0.0
    profit_factor_mid: float = 0.0
    max_drawdown_natural: float = 0.0
    t_stat_natural: float = 0.0
    t_stat_mid: float = 0.0
    green_years: int = 0
    total_years: int = 0
    max_consecutive_losses: int = 0
    primary_1030: LongStrangleTrancheStats = Field(default_factory=LongStrangleTrancheStats)
    bonus_1445: LongStrangleTrancheStats = Field(default_factory=LongStrangleTrancheStats)
    quarter_end_stats: LongStrangleTrancheStats = Field(default_factory=LongStrangleTrancheStats)
    non_quarter_end_stats: LongStrangleTrancheStats = Field(default_factory=LongStrangleTrancheStats)


class LongStrangleBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    tranche_mode: LongStrangleTrancheMode
    structure_mode: LongStrangleStructureMode
    primary_exit_mode: LongStranglePrimaryExitMode
    primary_skip_fomc: bool = True
    primary_skip_dec_year_end: bool = True
    primary_max_am_exhaust_ratio: float = 1.90
    primary_skip_pos_gex_pin: bool = True
    primary_pos_gex_min_b: float = 1.0
    bonus_exit_mode: LongStrangleBonusExitMode
    bonus_skip_quarter_end: bool
    bonus_skip_fomc: bool = True
    bonus_max_spread_pct: float = 10.0
    bonus_max_iv_vix_ratio: float = 1.80
    bonus_skip_neg_gex_up_month: bool = True
    bonus_up_month_mtd_pct: float = 1.5
    summary: LongStrangleBacktestSummary
    yearly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[LongStrangleTradeRecord] = Field(default_factory=list)


# ==============================================================================
# Consolidated Alerts — Historical Portfolio Backtest & Single-Day Simulation
# ==============================================================================


class ConsolidatedHistoricalTrade(BaseModel):
    id: str
    date: str
    strategy_id: ConsolidatedStrategyId
    strategy_label: str
    direction: ConsolidatedDirection
    order_side: ConsolidatedOrderSide
    contract: str
    entry_time_cst: str
    exit_time_cst: str
    entry_mins_cst: int
    exit_mins_cst: int
    spot_entry: float
    spot_exit: float
    entry_price: float
    exit_value: float
    max_risk_contract: float
    limit_pnl: float
    natural_pnl: float
    cumulative_limit_pnl: float = 0.0
    exit_reason: str
    is_win: bool
    detail_note: str = ""


class ConsolidatedStrategyAttribution(BaseModel):
    strategy_id: ConsolidatedStrategyId
    strategy_label: str
    trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    limit_pnl: float = 0.0
    natural_pnl: float = 0.0
    profit_factor: float = 0.0
    max_drawdown: float = 0.0
    avg_trade_pnl: float = 0.0
    avg_max_risk: float = 0.0
    share_of_pnl_pct: float = 0.0


class ConsolidatedBacktestSummary(BaseModel):
    total_days_scanned: int = 0
    active_days: int = 0
    total_trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    total_limit_pnl: float = 0.0
    total_natural_pnl: float = 0.0
    avg_trade_limit_pnl: float = 0.0
    profit_factor: float = 0.0
    max_drawdown: float = 0.0
    t_stat: float = 0.0
    sharpe_ratio: float = 0.0
    green_months: int = 0
    total_months: int = 0
    max_consecutive_losses: int = 0
    peak_concurrent_risk: float = 0.0
    peak_concurrent_positions: int = 0
    peak_concurrent_date: Optional[str] = None
    peak_concurrent_time_cst: Optional[str] = None
    avg_daily_peak_risk: float = 0.0


class ConsolidatedBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = Field(default=None)
    end_date: Optional[str] = Field(default=None)
    strategies: Optional[list[ConsolidatedStrategyId]] = Field(default=None)


class ConsolidatedBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    active_strategies: list[ConsolidatedStrategyId] = Field(default_factory=list)
    summary: ConsolidatedBacktestSummary
    strategy_attribution: list[ConsolidatedStrategyAttribution] = Field(default_factory=list)
    quarterly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[ConsolidatedHistoricalTrade] = Field(default_factory=list)


class ConsolidatedSimBar(BaseModel):
    bar_index: int
    time_epoch: int
    time_cst: str
    mins_cst: int
    spot: float
    vix: float
    vix1d: float


class ConsolidatedSimDeskSummary(BaseModel):
    strategy_id: ConsolidatedStrategyId
    strategy_label: str
    window_cst: str
    fired_count: int = 0
    wins: int = 0
    limit_pnl: float = 0.0
    natural_pnl: float = 0.0


class ConsolidatedSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    fetch_if_missing: bool = True
    strategies: Optional[list[ConsolidatedStrategyId]] = Field(default=None)


class ConsolidatedSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    total_bars: int = 0
    total_alerts: int = 0
    wins: int = 0
    losses: int = 0
    total_limit_pnl: float = 0.0
    total_natural_pnl: float = 0.0
    peak_concurrent_risk: float = 0.0
    peak_concurrent_positions: int = 0
    peak_concurrent_time_cst: Optional[str] = None
    desk_summaries: list[ConsolidatedSimDeskSummary] = Field(default_factory=list)
    bars: list[ConsolidatedSimBar] = Field(default_factory=list)
    alerts: list[ConsolidatedHistoricalTrade] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Midday Diagonal (0DTE / 1DTE) — SF-2b (Pos GEX) & PT-1b (Neg GEX) Models
# ---------------------------------------------------------------------------

MiddayDiagonalRegime = Literal["SF_2B_POS_GEX", "PT_1B_NEG_GEX"]
MiddayDiagonalMode = Literal["BOTH", "SF_2B_ONLY", "PT_1B_ONLY"]
MiddayDiagonalExitReason = Literal["TAKE_PROFIT", "STOP_LOSS", "EOD_CLOSE"]


class MiddayDiagonalCandidate(BaseModel):
    regime: MiddayDiagonalRegime
    regime_label: str
    direction: Literal["BULLISH", "BEARISH", "NEUTRAL"]
    option_type: Literal["CALL", "PUT"]
    short_expiration: str
    long_expiration: str
    short_strike: float
    long_strike: float
    strike_offset_pts: float
    short_bid: float
    short_ask: float
    short_mid: float
    short_delta: float
    long_bid: float
    long_ask: float
    long_mid: float
    long_delta: float
    debit_mid: float
    debit_cob: float
    debit_harsh: float
    debit_contract: float
    risk_basis_contract: float
    tp_pct: float
    sl_pct: float
    tp_target_value: float
    sl_stop_value: float
    order_ticket_text: str


class MiddayDiagonalTriggeredAlert(BaseModel):
    alert_id: int = 0
    session_date: str
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    spot_at_trigger: float
    twap_at_trigger: float
    net_gex: float
    vix: float
    vix1d: float
    dvix_am: float
    candidate: MiddayDiagonalCandidate
    webhook_dispatched: bool = False
    exit_time_cst: Optional[str] = None
    exit_reason: Optional[MiddayDiagonalExitReason] = None
    exit_spot: Optional[float] = None
    exit_value_mid: Optional[float] = None
    settled_cob_pnl: Optional[float] = None
    settled_harsh_pnl: Optional[float] = None


class MiddayDiagonalLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    source: Last30mDataSource
    readiness: Last30mReadinessState
    headline: str
    subheadline: str
    entry_time_cst: str
    exit_time_cst: str
    minutes_to_entry: Optional[int] = None
    active_regime: Optional[MiddayDiagonalRegime] = None
    spot: float
    open_price: float
    twap: float
    net_gex: float
    vix: float
    vix1d: float
    dvix_am: float
    is_pos_gex: bool
    is_neg_gex: bool
    is_above_twap: bool
    same_dir_as_open: bool
    has_1dte_chain: bool = False
    short_expiration: Optional[str] = None
    long_expiration: Optional[str] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[MiddayDiagonalCandidate] = None
    triggered_alert: Optional[MiddayDiagonalTriggeredAlert] = None
    webhooks_configured: bool = False


class MiddayDiagonalBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = Field(default=None)
    end_date: Optional[str] = Field(default=None)
    mode: MiddayDiagonalMode = "SF_2B_ONLY"
    entry_time_cst: str = Field(default="12:00", pattern=r"^\d{2}:\d{2}$")
    exit_time_cst: str = Field(default="14:50", pattern=r"^\d{2}:\d{2}$")
    sf_offset_pts: float = Field(default=15.0, ge=5.0, le=25.0)
    sf_min_vix: float = Field(default=15.0, ge=0.0, le=50.0)
    sf_max_dvix_am: float = Field(default=1.0, ge=-5.0, le=10.0)
    sf_tp_pct: float = Field(default=0.25, ge=0.05, le=1.0)
    sf_sl_pct: float = Field(default=0.45, ge=0.05, le=1.0)
    pt_min_vix: float = Field(default=20.0, ge=0.0, le=50.0)
    pt_require_same_dir_open: bool = True
    pt_long_delta: float = Field(default=0.60, ge=0.50, le=0.75)
    pt_short_delta: float = Field(default=0.30, ge=0.15, le=0.45)
    pt_tp_pct: float = Field(default=0.30, ge=0.05, le=1.0)
    pt_sl_pct: float = Field(default=0.30, ge=0.05, le=1.0)
    cob_slippage_per_side: float = Field(default=0.05, ge=0.0, le=1.0)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class MiddayDiagonalTradeRecord(BaseModel):
    date: str
    regime: MiddayDiagonalRegime
    regime_label: str
    option_type: Literal["CALL", "PUT"]
    entry_time_cst: str
    exit_time_cst: str
    exit_reason: MiddayDiagonalExitReason
    spot_entry: float
    spot_exit: float
    move_pts: float
    twap_entry: float
    net_gex: float
    vix: float
    vix1d: float
    dvix_am: float
    short_expiration: str
    long_expiration: str
    short_strike: float
    long_strike: float
    debit_mid_contract: float
    risk_basis_contract: float
    mid_pnl: float
    cob_pnl: float
    harsh_pnl: float
    roi_cob_pct: float
    win: bool


class MiddayDiagonalBacktestSummary(BaseModel):
    total_sessions_scanned: int
    multi_exp_sessions: int
    total_trades: int
    sf_trades: int
    pt_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    total_mid_pnl: float
    total_cob_pnl: float
    total_harsh_pnl: float
    avg_cob_pnl: float
    avg_debit_contract: float
    roi_cob_pct: float
    profit_factor_cob: float
    profit_factor_harsh: float
    t_stat_cob: float
    t_stat_harsh: float
    max_drawdown_cob: float
    max_drawdown_harsh: float
    sf_cob_pnl: float
    sf_win_rate_pct: float
    pt_cob_pnl: float
    pt_win_rate_pct: float


class MiddayDiagonalBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    mode: MiddayDiagonalMode
    entry_time_cst: str
    exit_time_cst: str
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    summary: MiddayDiagonalBacktestSummary
    yearly_pnl: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly_pnl: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[MiddayDiagonalTradeRecord] = Field(default_factory=list)


class MiddayDiagonalSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    mode: MiddayDiagonalMode = "SF_2B_ONLY"
    entry_time_cst: str = Field(default="12:00", pattern=r"^\d{2}:\d{2}$")
    exit_time_cst: str = Field(default="14:50", pattern=r"^\d{2}:\d{2}$")
    sf_offset_pts: float = Field(default=15.0, ge=5.0, le=25.0)
    fetch_if_missing: bool = True


class MiddayDiagonalSimPositionState(BaseModel):
    status: Literal["NONE", "OPEN", "CLOSED"] = "NONE"
    regime: Optional[MiddayDiagonalRegime] = None
    regime_label: Optional[str] = None
    option_type: Optional[Literal["CALL", "PUT"]] = None
    short_expiration: Optional[str] = None
    long_expiration: Optional[str] = None
    short_strike: Optional[float] = None
    long_strike: Optional[float] = None
    entry_time_cst: Optional[str] = None
    exit_time_cst: Optional[str] = None
    exit_reason: Optional[MiddayDiagonalExitReason] = None
    debit_mid_contract: float = 0.0
    risk_basis_contract: float = 0.0
    current_value_mid: float = 0.0
    tp_target_value: float = 0.0
    sl_stop_value: float = 0.0
    unrealized_cob_pnl: float = 0.0
    realized_cob_pnl: Optional[float] = None
    realized_harsh_pnl: Optional[float] = None


class MiddayDiagonalSimFrame(BaseModel):
    bar_index: int
    timestamp: str
    time_cst: str
    open: float
    high: float
    low: float
    close: float
    twap: float
    spot: float
    net_gex: float
    vix: float
    vix1d: float
    dvix_am: float
    readiness: Last30mReadinessState
    headline: str
    active_regime: Optional[MiddayDiagonalRegime] = None
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[MiddayDiagonalCandidate] = None
    position: MiddayDiagonalSimPositionState = Field(default_factory=MiddayDiagonalSimPositionState)
    event_note: Optional[str] = None


class MiddayDiagonalSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    mode: MiddayDiagonalMode
    entry_time_cst: str
    exit_time_cst: str
    total_bars: int
    entry_bar_index: Optional[int] = None
    exit_bar_index: Optional[int] = None
    final_position: MiddayDiagonalSimPositionState = Field(default_factory=MiddayDiagonalSimPositionState)
    frames: list[MiddayDiagonalSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Broken-Wing Butterfly (BWB) Desk B-OPT-HOLD (09:00 / 12:00 / 13:00 CST)
# ---------------------------------------------------------------------------

BwbTrancheId = Literal["B1_0900_PUT_BWB", "B2_1200_PUT_BWB_25D", "B3_1300_CALL_BWB"]
BwbTrancheMode = Literal["ALL", "B1_ONLY", "B2_ONLY", "B3_ONLY"]


class BwbCandidate(BaseModel):
    tranche: BwbTrancheId
    tranche_label: str
    entry_time_cst: str
    option_type: Literal["CALL", "PUT"]
    direction: Literal["BULLISH", "BEARISH", "NEUTRAL"]
    expiration: str
    long_inner_strike: float
    short_center_strike: float
    long_outer_strike: float
    inner_width: float
    outer_width: float
    long_inner_mid: float
    short_center_mid: float
    long_outer_mid: float
    net_debit_mid: float            # negative = Net Credit (zero risk on narrow side!)
    net_debit_cob: float
    max_risk_contract: float
    max_reward_contract: float
    zero_risk_side: Literal["UPSIDE", "DOWNSIDE", "NONE"]
    order_ticket_text: str


class BwbTriggeredAlert(BaseModel):
    alert_id: int = 0
    session_date: str
    tranche: BwbTrancheId
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    spot_at_trigger: float
    vix: float
    vix1d: float
    dvix_am: float
    put_skew_slope: float
    smile_bfly: float
    rv_intra: float
    candidate: BwbCandidate
    webhook_dispatched: bool = False
    settled_spot: Optional[float] = None
    settled_cob_pnl: Optional[float] = None
    settled_harsh_pnl: Optional[float] = None


class BwbTrancheReadiness(BaseModel):
    tranche: BwbTrancheId
    tranche_label: str
    entry_time_cst: str
    readiness: Last30mReadinessState
    headline: str
    minutes_to_entry: Optional[int] = None
    is_shadow_only: bool = False
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[BwbCandidate] = None
    triggered_alert: Optional[BwbTriggeredAlert] = None


class BwbLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    source: Last30mDataSource
    overall_readiness: Last30mReadinessState
    headline: str
    spot: float
    open_price: float
    vix: float
    vix1d: float
    dvix_am: float
    iv_atm: float
    put_skew_slope: float
    smile_bfly: float
    rv_intra: float
    net_gex: float
    tranches: list[BwbTrancheReadiness] = Field(default_factory=list)
    triggered_alerts: list[BwbTriggeredAlert] = Field(default_factory=list)
    webhooks_configured: bool = False


class BwbBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = Field(default=None)
    end_date: Optional[str] = Field(default=None)
    tranche_mode: BwbTrancheMode = "B3_ONLY"
    b1_min_put_slope: float = Field(default=1.5, ge=0.0, le=10.0)
    b2_min_put_slope: float = Field(default=2.0, ge=0.0, le=10.0)
    b2_max_vix: float = Field(default=25.0, ge=10.0, le=60.0)
    b3_max_smile_bfly: float = Field(default=1.0, ge=-5.0, le=10.0)
    b3_max_rv_intra: float = Field(default=15.0, ge=5.0, le=60.0)
    max_risk_cap: float = Field(default=1050.0, ge=200.0, le=2000.0)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class BwbTradeRecord(BaseModel):
    date: str
    tranche: BwbTrancheId
    tranche_label: str
    entry_time_cst: str
    option_type: Literal["CALL", "PUT"]
    spot_entry: float
    settle_spot: float
    move_pts: float
    vix: float
    dvix_am: float
    put_skew_slope: float
    smile_bfly: float
    rv_intra: float
    long_inner_strike: float
    short_center_strike: float
    long_outer_strike: float
    net_debit_usd: float
    max_risk_contract: float
    max_reward_contract: float
    mid_pnl: float
    cob_pnl: float
    harsh_pnl: float
    roi_cob_pct: float
    win: bool


class BwbBacktestSummary(BaseModel):
    total_sessions_scanned: int
    total_trades: int
    b1_trades: int
    b2_trades: int
    b3_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    total_mid_pnl: float
    total_cob_pnl: float
    total_harsh_pnl: float
    avg_cob_pnl: float
    avg_max_risk: float
    roi_cob_pct: float
    profit_factor_cob: float
    profit_factor_harsh: float
    t_stat_cob: float
    t_stat_harsh: float
    max_drawdown_cob: float
    max_drawdown_harsh: float
    b1_cob_pnl: float
    b1_win_rate_pct: float
    b2_cob_pnl: float
    b2_win_rate_pct: float
    b3_cob_pnl: float
    b3_win_rate_pct: float


class BwbBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    tranche_mode: BwbTrancheMode
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    summary: BwbBacktestSummary
    yearly_pnl: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly_pnl: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[BwbTradeRecord] = Field(default_factory=list)


class BwbSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    tranche_mode: BwbTrancheMode = "B3_ONLY"


class BwbSimPosition(BaseModel):
    tranche: BwbTrancheId
    tranche_label: str
    status: Literal["OPEN", "SETTLED"]
    option_type: Literal["CALL", "PUT"]
    entry_time_cst: str
    long_inner_strike: float
    short_center_strike: float
    long_outer_strike: float
    net_debit_usd: float
    max_risk_contract: float
    current_value_usd: float
    unrealized_cob_pnl: float
    settled_cob_pnl: Optional[float] = None
    settled_harsh_pnl: Optional[float] = None


class BwbSimFrame(BaseModel):
    bar_index: int
    timestamp: str
    time_cst: str
    spot: float
    vix: float
    dvix_am: float
    put_skew_slope: float
    smile_bfly: float
    rv_intra: float
    positions: list[BwbSimPosition] = Field(default_factory=list)
    event_note: Optional[str] = None


class BwbSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    tranche_mode: BwbTrancheMode
    total_bars: int
    settle_spot: float
    total_settled_cob_pnl: float
    total_settled_harsh_pnl: float
    final_positions: list[BwbSimPosition] = Field(default_factory=list)
    frames: list[BwbSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Non-Month-End Long Strangles (Sniper Retail-Cap & Sniper Apex)
# ---------------------------------------------------------------------------

NonMeStranglePreset = Literal["RETAIL_CAP", "APEX"]
NonMeStrangleTrancheId = Literal["E1_0900_PW_BREAK", "E2_1430_TERM_DISC"]
NonMeStrangleTrancheMode = Literal["ALL", "E1_0900_PW_BREAK", "E2_1430_TERM_DISC"]
NonMeStrangleE2Structure = Literal["STRANGLE_30D", "STRANGLE_35D", "STRADDLE_ATM"]


class NonMeStrangleCandidate(BaseModel):
    tranche: NonMeStrangleTrancheId
    tranche_label: str
    preset: NonMeStranglePreset
    structure_label: str            # e.g. "20Δ Strangle", "15Δ Strangle (Stepped)", "30Δ Strangle", "ATM Straddle"
    put_strike: float
    call_strike: float
    put_ask: float
    call_ask: float
    put_mid: float
    call_mid: float
    debit_nat_usd: float
    debit_cob_usd: float
    spread_pct: float
    exit_rule_label: str
    order_ticket_text: str


class NonMeStrangleTriggeredAlert(BaseModel):
    alert_id: int = 0
    session_date: str
    tranche: NonMeStrangleTrancheId
    preset: NonMeStranglePreset
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    spot_at_trigger: float
    vix: float
    hv5: float
    hv20: float
    hv5_hv20_ratio: float
    put_wall: float
    iv_atm: float
    iv_1dte: float
    term_slope: float
    pre30m_range_pts: float
    candidate: NonMeStrangleCandidate
    webhook_dispatched: bool = False
    exit_reason: Optional[str] = None
    exit_time_cst: Optional[str] = None
    settled_spot: Optional[float] = None
    settled_nat_pnl: Optional[float] = None
    settled_cob_pnl: Optional[float] = None


class NonMeStrangleTrancheReadiness(BaseModel):
    tranche: NonMeStrangleTrancheId
    tranche_label: str
    entry_time_cst: str
    readiness: Last30mReadinessState
    headline: str
    minutes_to_entry: Optional[int] = None
    is_shadow_only: bool = False
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[NonMeStrangleCandidate] = None
    triggered_alert: Optional[NonMeStrangleTriggeredAlert] = None


class NonMeStrangleKillSwitchTrancheStatus(BaseModel):
    tranche: NonMeStrangleTrancheId
    tranche_label: str
    status: Literal["ARMED", "STAND_DOWN"] = "ARMED"
    window_size: int = 10
    min_trades_to_trip: int = 4
    trades_in_window: int = 0
    rolling_nat_pnl: float = 0.0
    rolling_win_rate_pct: float = 0.0
    min_pnl_threshold_usd: float = -1000.0
    min_wr_threshold_pct: float = 40.0
    tripped_reason: Optional[str] = None
    tripped_at: Optional[str] = None
    last_trade_date: Optional[str] = None


class NonMeStrangleKillSwitchState(BaseModel):
    preset: NonMeStranglePreset = "RETAIL_CAP"
    overall_status: Literal["ARMED", "PARTIAL_STAND_DOWN", "STAND_DOWN"] = "ARMED"
    window_size: int = 10
    min_trades_to_trip: int = 4
    tranches: list[NonMeStrangleKillSwitchTrancheStatus] = Field(default_factory=list)
    updated_at: Optional[str] = None


class NonMeStrangleKillSwitchRearmRequest(BaseModel):
    preset: NonMeStranglePreset = "RETAIL_CAP"
    tranche: Literal["ALL", "E1_0900_PW_BREAK", "E2_1430_TERM_DISC"] = "ALL"


class NonMeStrangleLiveResponse(BaseModel):
    ticker: str
    preset: NonMeStranglePreset
    timestamp: str
    time_cst: str
    session_date: str
    source: Last30mDataSource
    overall_readiness: Last30mReadinessState
    headline: str
    is_month_end: bool
    is_fomc: bool
    spot: float
    open_price: float
    vix: float
    hv5: float
    hv20: float
    hv5_hv20_ratio: float
    put_wall: float
    call_wall: float
    net_gex: float
    iv_atm: float
    iv_1dte: float
    term_slope: float
    pre30m_range_pts: float
    tranches: list[NonMeStrangleTrancheReadiness] = Field(default_factory=list)
    triggered_alerts: list[NonMeStrangleTriggeredAlert] = Field(default_factory=list)
    webhooks_configured: bool = False
    kill_switch: Optional[NonMeStrangleKillSwitchState] = None


class NonMeStrangleBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = Field(default=None)
    end_date: Optional[str] = Field(default=None)
    preset: NonMeStranglePreset = "RETAIL_CAP"
    tranche_mode: NonMeStrangleTrancheMode = "ALL"
    e2_structure_override: Optional[NonMeStrangleE2Structure] = None
    e1_min_hv_ratio: float = Field(default=1.25, ge=0.80, le=2.50)
    e1_step_cap_usd: float = Field(default=1200.0, ge=400.0, le=5000.0)
    e2_max_term_slope: float = Field(default=-2.0, ge=-10.0, le=2.0)
    e2_min_pre30m_range: float = Field(default=8.0, ge=0.0, le=40.0)
    e2_min_iv_atm: float = Field(default=13.0, ge=0.0, le=40.0)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)
    enforce_kill_switch: bool = True


class NonMeStrangleTradeRecord(BaseModel):
    date: str
    tranche: NonMeStrangleTrancheId
    tranche_label: str
    preset: NonMeStranglePreset
    structure_label: str
    entry_time_cst: str
    exit_time_cst: str
    exit_reason: str
    spot_entry: float
    settle_spot: float
    move_pts: float
    vix: float
    hv5_hv20_ratio: float
    put_wall: float
    iv_atm: float
    term_slope: float
    pre30m_range_pts: float
    put_strike: float
    call_strike: float
    debit_nat_usd: float
    debit_cob_usd: float
    nat_pnl: float
    cob_pnl: float
    roi_nat_pct: float
    mfe_nat_pct: float
    win: bool


class NonMeStrangleBacktestSummary(BaseModel):
    total_sessions_scanned: int
    total_trades: int
    e1_trades: int
    e2_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    total_nat_pnl: float
    total_cob_pnl: float
    avg_nat_pnl: float
    avg_debit_nat: float
    max_debit_nat: float
    roi_nat_pct: float
    profit_factor_nat: float
    profit_factor_cob: float
    t_stat_nat: float
    t_stat_cob: float
    max_drawdown_nat: float
    max_drawdown_cob: float
    max_losing_streak: int
    green_months: int
    total_months: int
    e1_nat_pnl: float
    e1_win_rate_pct: float
    e2_nat_pnl: float
    e2_win_rate_pct: float
    kill_switch_blocked_trades: int = 0
    kill_switch_trips: int = 0


class NonMeStrangleBacktestResponse(BaseModel):
    ticker: str
    preset: NonMeStranglePreset
    start_date: str
    end_date: str
    tranche_mode: NonMeStrangleTrancheMode
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    enforce_kill_switch: bool = True
    kill_switch: Optional[NonMeStrangleKillSwitchState] = None
    summary: NonMeStrangleBacktestSummary
    yearly_pnl: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly_pnl: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[NonMeStrangleTradeRecord] = Field(default_factory=list)


class NonMeStrangleSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    preset: NonMeStranglePreset = "RETAIL_CAP"
    tranche_mode: NonMeStrangleTrancheMode = "ALL"
    e2_structure_override: Optional[NonMeStrangleE2Structure] = None
    enforce_kill_switch: bool = True


class NonMeStrangleSimPosition(BaseModel):
    tranche: NonMeStrangleTrancheId
    tranche_label: str
    structure_label: str
    status: Literal["OPEN", "CLOSED", "SETTLED"]
    entry_time_cst: str
    exit_time_cst: Optional[str] = None
    exit_reason: Optional[str] = None
    put_strike: float
    call_strike: float
    debit_nat_usd: float
    current_value_usd: float
    unrealized_nat_pnl: float
    be_ratchet_armed: bool = False
    settled_nat_pnl: Optional[float] = None
    settled_cob_pnl: Optional[float] = None


class NonMeStrangleSimFrame(BaseModel):
    bar_index: int
    timestamp: str
    time_cst: str
    spot: float
    vix: float
    put_wall: float
    iv_atm: float
    term_slope: float
    pre30m_range_pts: float
    positions: list[NonMeStrangleSimPosition] = Field(default_factory=list)
    event_note: Optional[str] = None


class NonMeStrangleSimResponse(BaseModel):
    ticker: str
    date: str
    preset: NonMeStranglePreset
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    tranche_mode: NonMeStrangleTrancheMode
    is_month_end: bool
    is_fomc: bool
    hv5: float
    hv20: float
    hv5_hv20_ratio: float
    total_bars: int
    settle_spot: float
    total_settled_nat_pnl: float
    total_settled_cob_pnl: float
    enforce_kill_switch: bool = True
    kill_switch: Optional[NonMeStrangleKillSwitchState] = None
    final_positions: list[NonMeStrangleSimPosition] = Field(default_factory=list)
    frames: list[NonMeStrangleSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Call Condor Pin Desk (3-Tranche Cash-Settled All-Call Condor: C2 / C3 / C1)
# ---------------------------------------------------------------------------

CallCondorTrancheId = Literal["C2_1100_VOL_COMP", "C3_1300_FLAT_SMILE", "C1_1430_TERM_SPIKE"]
CallCondorTrancheMode = Literal["ALL", "C2_1100_VOL_COMP", "C3_1300_FLAT_SMILE", "C1_1430_TERM_SPIKE"]


class CallCondorCandidate(BaseModel):
    tranche: CallCondorTrancheId
    tranche_label: str
    k1_long_low: float
    k2_short_low: float
    k3_short_high: float
    k4_long_high: float
    debit_mid_usd: float
    debit_cob_usd: float
    debit_harsh_usd: float
    max_risk_contract: float
    max_reward_contract: float
    order_ticket_text: str


class CallCondorTriggeredAlert(BaseModel):
    alert_id: int = 0
    session_date: str
    tranche: CallCondorTrancheId
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    spot_at_trigger: float
    vix: float
    hv5_hv20_ratio: float
    skew_25d: float
    smile_bfly: float
    term_slope: float
    pre30m_range_pts: float
    candidate: CallCondorCandidate
    webhook_dispatched: bool = False
    settled_spot: Optional[float] = None
    settled_cob_pnl: Optional[float] = None
    settled_harsh_pnl: Optional[float] = None


class CallCondorTrancheReadiness(BaseModel):
    tranche: CallCondorTrancheId
    tranche_label: str
    entry_time_cst: str
    readiness: Last30mReadinessState
    headline: str
    minutes_to_entry: Optional[int] = None
    is_shadow_only: bool = False
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[CallCondorCandidate] = None
    triggered_alert: Optional[CallCondorTriggeredAlert] = None


class CallCondorLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    source: Last30mDataSource
    overall_readiness: Last30mReadinessState
    headline: str
    spot: float
    vix: float
    hv5: float
    hv20: float
    hv5_hv20_ratio: float
    iv_atm: float
    iv_1dte: float
    term_slope: float
    skew_25d: float
    smile_bfly: float
    pre30m_range_pts: float
    tranches: list[CallCondorTrancheReadiness] = Field(default_factory=list)
    triggered_alerts: list[CallCondorTriggeredAlert] = Field(default_factory=list)
    webhooks_configured: bool = False


class CallCondorBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = Field(default=None)
    end_date: Optional[str] = Field(default=None)
    tranche_mode: CallCondorTrancheMode = "C1_1430_TERM_SPIKE"
    c2_max_hv_ratio: float = Field(default=0.85, ge=0.40, le=1.50)
    c2_min_skew: float = Field(default=3.0, ge=0.0, le=10.0)
    c3_max_smile_bfly: float = Field(default=0.5, ge=-5.0, le=5.0)
    c3_min_skew: float = Field(default=3.0, ge=0.0, le=10.0)
    c1_max_pre30m_range: float = Field(default=8.0, ge=2.0, le=30.0)
    c1_min_term_slope: float = Field(default=2.0, ge=-5.0, le=15.0)
    max_risk_cap: float = Field(default=1050.0, ge=200.0, le=2000.0)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class CallCondorTradeRecord(BaseModel):
    date: str
    tranche: CallCondorTrancheId
    tranche_label: str
    entry_time_cst: str
    spot_entry: float
    settle_spot: float
    move_pts: float
    vix: float
    hv5_hv20_ratio: float
    skew_25d: float
    smile_bfly: float
    term_slope: float
    pre30m_range_pts: float
    k1_long_low: float
    k2_short_low: float
    k3_short_high: float
    k4_long_high: float
    debit_mid_usd: float
    max_risk_contract: float
    max_reward_contract: float
    cob_pnl: float
    harsh_pnl: float
    roi_cob_pct: float
    win: bool


class CallCondorBacktestSummary(BaseModel):
    total_sessions_scanned: int
    total_trades: int
    c2_trades: int
    c3_trades: int
    c1_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    total_cob_pnl: float
    total_harsh_pnl: float
    avg_cob_pnl: float
    avg_max_risk: float
    roi_cob_pct: float
    profit_factor_cob: float
    profit_factor_harsh: float
    t_stat_cob: float
    t_stat_harsh: float
    max_drawdown_cob: float
    max_drawdown_harsh: float
    max_losing_streak: int
    green_months: int
    total_months: int
    c2_cob_pnl: float
    c2_win_rate_pct: float
    c3_cob_pnl: float
    c3_win_rate_pct: float
    c1_cob_pnl: float
    c1_win_rate_pct: float


class CallCondorBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    tranche_mode: CallCondorTrancheMode
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    summary: CallCondorBacktestSummary
    yearly_pnl: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly_pnl: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[CallCondorTradeRecord] = Field(default_factory=list)


class CallCondorSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    tranche_mode: CallCondorTrancheMode = "C1_1430_TERM_SPIKE"


class CallCondorSimPosition(BaseModel):
    tranche: CallCondorTrancheId
    tranche_label: str
    status: Literal["OPEN", "SETTLED"]
    entry_time_cst: str
    k1_long_low: float
    k2_short_low: float
    k3_short_high: float
    k4_long_high: float
    debit_mid_usd: float
    max_risk_contract: float
    current_value_usd: float
    unrealized_cob_pnl: float
    settled_cob_pnl: Optional[float] = None
    settled_harsh_pnl: Optional[float] = None


class CallCondorSimFrame(BaseModel):
    bar_index: int
    timestamp: str
    time_cst: str
    spot: float
    vix: float
    skew_25d: float
    smile_bfly: float
    term_slope: float
    pre30m_range_pts: float
    positions: list[CallCondorSimPosition] = Field(default_factory=list)
    event_note: Optional[str] = None


class CallCondorSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    tranche_mode: CallCondorTrancheMode
    hv5: float
    hv20: float
    hv5_hv20_ratio: float
    total_bars: int
    settle_spot: float
    total_settled_cob_pnl: float
    total_settled_harsh_pnl: float
    final_positions: list[CallCondorSimPosition] = Field(default_factory=list)
    frames: list[CallCondorSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Horizontal Calendar Desk — Desk M-FULL (H3 09:00 / H4 11:00 / H1 13:00 CST)
# ---------------------------------------------------------------------------

CalendarDeskTrancheId = Literal["H3_0900_OTM_PUT", "H4_1100_OTM_CALL", "H1_1300_ATM_CALL"]
CalendarDeskTrancheMode = Literal["ALL", "H3_0900_OTM_PUT", "H4_1100_OTM_CALL", "H1_1300_ATM_CALL"]


class CalendarDeskCandidate(BaseModel):
    tranche: CalendarDeskTrancheId
    tranche_label: str
    option_type: Literal["CALL", "PUT"]
    strike: float
    short_expiration: str
    long_expiration: str
    debit_mid_usd: float
    debit_cob_usd: float
    debit_harsh_usd: float
    tp_pct: float
    sl_pct: float
    exit_rule_label: str
    order_ticket_text: str


class CalendarDeskTriggeredAlert(BaseModel):
    alert_id: int = 0
    session_date: str
    tranche: CalendarDeskTrancheId
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    spot_at_trigger: float
    vix: float
    dvix_am: float
    rv_intra: float
    put_skew_slope: float
    skew_25d: float
    smile_bfly: float
    candidate: CalendarDeskCandidate
    webhook_dispatched: bool = False
    exit_reason: Optional[str] = None
    exit_time_cst: Optional[str] = None
    settled_cob_pnl: Optional[float] = None
    settled_harsh_pnl: Optional[float] = None


class CalendarDeskTrancheReadiness(BaseModel):
    tranche: CalendarDeskTrancheId
    tranche_label: str
    entry_time_cst: str
    readiness: Last30mReadinessState
    headline: str
    minutes_to_entry: Optional[int] = None
    is_shadow_only: bool = False
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[CalendarDeskCandidate] = None
    triggered_alert: Optional[CalendarDeskTriggeredAlert] = None


class CalendarDeskLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    source: Last30mDataSource
    overall_readiness: Last30mReadinessState
    headline: str
    spot: float
    open_price: float
    vix: float
    dvix_am: float
    rv_intra: float
    put_skew_slope: float
    skew_25d: float
    smile_bfly: float
    has_1dte_chain: bool
    tranches: list[CalendarDeskTrancheReadiness] = Field(default_factory=list)
    triggered_alerts: list[CalendarDeskTriggeredAlert] = Field(default_factory=list)
    webhooks_configured: bool = False


class CalendarDeskBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = Field(default=None)
    end_date: Optional[str] = Field(default=None)
    tranche_mode: CalendarDeskTrancheMode = "ALL"
    h3_max_rv: float = Field(default=12.0, ge=5.0, le=30.0)
    h4_min_put_slope: float = Field(default=1.5, ge=0.0, le=10.0)
    h1_min_skew: float = Field(default=3.0, ge=0.0, le=10.0)
    h1_max_smile: float = Field(default=0.5, ge=-5.0, le=5.0)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class CalendarDeskTradeRecord(BaseModel):
    date: str
    tranche: CalendarDeskTrancheId
    tranche_label: str
    option_type: Literal["CALL", "PUT"]
    strike: float
    short_expiration: str
    long_expiration: str
    entry_time_cst: str
    exit_time_cst: str
    exit_reason: str
    spot_entry: float
    vix: float
    rv_intra: float
    put_skew_slope: float
    skew_25d: float
    smile_bfly: float
    debit_mid_usd: float
    cob_pnl: float
    harsh_pnl: float
    roi_cob_pct: float
    win: bool


class CalendarDeskBacktestSummary(BaseModel):
    total_sessions_scanned: int
    total_trades: int
    h3_trades: int
    h4_trades: int
    h1_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    total_cob_pnl: float
    total_harsh_pnl: float
    avg_cob_pnl: float
    avg_debit_usd: float
    roi_cob_pct: float
    profit_factor_cob: float
    profit_factor_harsh: float
    t_stat_cob: float
    t_stat_harsh: float
    max_drawdown_cob: float
    max_drawdown_harsh: float
    max_losing_streak: int
    green_months: int
    total_months: int
    h3_cob_pnl: float
    h3_win_rate_pct: float
    h4_cob_pnl: float
    h4_win_rate_pct: float
    h1_cob_pnl: float
    h1_win_rate_pct: float


class CalendarDeskBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    tranche_mode: CalendarDeskTrancheMode
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    summary: CalendarDeskBacktestSummary
    yearly_pnl: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly_pnl: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[CalendarDeskTradeRecord] = Field(default_factory=list)


class CalendarDeskSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    tranche_mode: CalendarDeskTrancheMode = "ALL"


class CalendarDeskSimPosition(BaseModel):
    tranche: CalendarDeskTrancheId
    tranche_label: str
    option_type: Literal["CALL", "PUT"]
    status: Literal["OPEN", "CLOSED"]
    entry_time_cst: str
    exit_time_cst: Optional[str] = None
    exit_reason: Optional[str] = None
    strike: float
    short_expiration: str
    long_expiration: str
    debit_mid_usd: float
    current_value_usd: float
    unrealized_cob_pnl: float
    settled_cob_pnl: Optional[float] = None
    settled_harsh_pnl: Optional[float] = None


class CalendarDeskSimFrame(BaseModel):
    bar_index: int
    timestamp: str
    time_cst: str
    spot: float
    vix: float
    dvix_am: float
    rv_intra: float
    put_skew_slope: float
    skew_25d: float
    smile_bfly: float
    positions: list[CalendarDeskSimPosition] = Field(default_factory=list)
    event_note: Optional[str] = None


class CalendarDeskSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    tranche_mode: CalendarDeskTrancheMode
    total_bars: int
    total_settled_cob_pnl: float
    total_settled_harsh_pnl: float
    final_positions: list[CalendarDeskSimPosition] = Field(default_factory=list)
    frames: list[CalendarDeskSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Vertical Spread Desk — Clean All-4 Verticals (V1 + V2 + V3 + V4)
# ---------------------------------------------------------------------------

VerticalDeskTrancheId = Literal[
    "V1_0930_CALL_DEBIT",
    "V2_1200_CALL_CREDIT",
    "V3_1330_PUT_DEBIT",
    "V4_1330_PUT_CREDIT",
]
VerticalDeskTrancheMode = Literal[
    "ALL",
    "V1_0930_CALL_DEBIT",
    "V2_1200_CALL_CREDIT",
    "V3_1330_PUT_DEBIT",
    "V4_1330_PUT_CREDIT",
]
VerticalDeskOrderSide = Literal["DEBIT", "CREDIT"]


class VerticalDeskCandidate(BaseModel):
    tranche: VerticalDeskTrancheId
    tranche_label: str
    family: Literal["CALL_DEBIT", "CALL_CREDIT", "PUT_DEBIT", "PUT_CREDIT"]
    option_type: Literal["CALL", "PUT"]
    order_side: VerticalDeskOrderSide
    long_strike: float
    short_strike: float
    width: float = 10.0
    expiration: str
    entry_mid_usd: float
    entry_cob_usd: float
    entry_nat_usd: float
    max_risk_cob_usd: float
    max_risk_nat_usd: float
    max_reward_cob_usd: float
    max_reward_nat_usd: float
    exit_rule_label: str
    order_ticket_text: str


class VerticalDeskTriggeredAlert(BaseModel):
    alert_id: int = 0
    session_date: str
    tranche: VerticalDeskTrancheId
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    spot_at_trigger: float
    vix: float
    dvix_am: float
    prev_day_ret_pct: float
    pc_oi_ratio: float
    put_skew_slope: float
    call_wall: float
    candidate: VerticalDeskCandidate
    webhook_dispatched: bool = False
    exit_reason: Optional[str] = None
    exit_time_cst: Optional[str] = None
    settled_cob_pnl: Optional[float] = None
    settled_nat_pnl: Optional[float] = None


class VerticalDeskTrancheReadiness(BaseModel):
    tranche: VerticalDeskTrancheId
    tranche_label: str
    family: Literal["CALL_DEBIT", "CALL_CREDIT", "PUT_DEBIT", "PUT_CREDIT"]
    entry_time_cst: str
    readiness: Last30mReadinessState
    headline: str
    minutes_to_entry: Optional[int] = None
    is_shadow_only: bool = False
    gates: list[Last30mGateItem] = Field(default_factory=list)
    recommendation: Optional[VerticalDeskCandidate] = None
    triggered_alert: Optional[VerticalDeskTriggeredAlert] = None


class VerticalDeskKillSwitchTrancheStatus(BaseModel):
    tranche: VerticalDeskTrancheId
    tranche_label: str
    kind: Literal["DEBIT", "CREDIT"]
    window_size: int
    trades_in_window: int
    win_rate_pct: float
    profit_factor: float
    big_losses_in_window: int = 0
    rolling_pnl_usd: float = 0.0
    tripped: bool = False
    manually_rearmed: bool = False
    reason: str = "HEALTHY"


class VerticalDeskKillSwitchStatus(BaseModel):
    desk_tripped: bool = False
    desk_drawdown_usd: float = 0.0
    desk_hard_stop_usd: float = -1200.0
    desk_peak_equity_usd: float = 0.0
    desk_current_equity_usd: float = 0.0
    desk_reason: str = "HEALTHY"
    any_tripped: bool = False
    live_trades_recorded: int = 0
    rearm_watermark_iso: Optional[str] = None
    tranches: list[VerticalDeskKillSwitchTrancheStatus] = Field(default_factory=list)


class VerticalDeskKillSwitchRearmRequest(BaseModel):
    target: Literal[
        "ALL",
        "DESK",
        "V1_0930_CALL_DEBIT",
        "V2_1200_CALL_CREDIT",
        "V3_1330_PUT_DEBIT",
        "V4_1330_PUT_CREDIT",
    ] = "ALL"


class VerticalDeskLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    source: Last30mDataSource
    overall_readiness: Last30mReadinessState
    headline: str
    spot: float
    open_price: float
    vix: float
    dvix_am: float
    prev_day_ret_pct: float
    sma200: float = 0.0
    above_sma200: bool = True
    pc_oi_ratio: float
    put_skew_slope: float
    call_wall: float
    above_call_wall: bool
    quad: str
    tranches: list[VerticalDeskTrancheReadiness] = Field(default_factory=list)
    triggered_alerts: list[VerticalDeskTriggeredAlert] = Field(default_factory=list)
    kill_switch: Optional[VerticalDeskKillSwitchStatus] = None
    webhooks_configured: bool = False


class VerticalDeskBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = Field(default=None)
    end_date: Optional[str] = Field(default=None)
    tranche_mode: VerticalDeskTrancheMode = "ALL"
    v1_min_prev_ret: float = Field(default=0.50, ge=0.0, le=3.0)
    v1_require_above_sma200: bool = Field(default=True)
    v2_max_pc_oi: float = Field(default=0.85, ge=0.3, le=2.0)
    v2_max_put_slope: float = Field(default=1.0, ge=-2.0, le=5.0)
    v3_min_pc_oi: float = Field(default=1.20, ge=0.8, le=3.0)
    v4_max_pc_oi: float = Field(default=0.95, ge=0.3, le=2.0)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class VerticalDeskTradeRecord(BaseModel):
    date: str
    tranche: VerticalDeskTrancheId
    tranche_label: str
    family: Literal["CALL_DEBIT", "CALL_CREDIT", "PUT_DEBIT", "PUT_CREDIT"]
    option_type: Literal["CALL", "PUT"]
    order_side: VerticalDeskOrderSide
    long_strike: float
    short_strike: float
    entry_time_cst: str
    exit_time_cst: str
    exit_reason: str
    spot_entry: float
    settle_spot: float
    vix: float
    prev_day_ret_pct: float
    pc_oi_ratio: float
    put_skew_slope: float
    call_wall: float
    max_risk_nat_usd: float
    cob_pnl: float
    nat_pnl: float
    roi_nat_pct: float
    win: bool


class VerticalDeskBacktestSummary(BaseModel):
    total_sessions_scanned: int
    total_trades: int
    v1_trades: int
    v2_trades: int
    v3_trades: int
    v4_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    total_cob_pnl: float
    total_nat_pnl: float
    avg_cob_pnl: float
    avg_nat_pnl: float
    avg_risk_nat_usd: float
    roi_cob_pct: float
    roi_nat_pct: float
    profit_factor_cob: float
    profit_factor_nat: float
    t_stat_cob: float
    t_stat_nat: float
    max_drawdown_cob: float
    max_drawdown_nat: float
    max_losing_streak: int
    green_months: int
    total_months: int
    v1_nat_pnl: float
    v1_win_rate_pct: float
    v2_nat_pnl: float
    v2_win_rate_pct: float
    v3_nat_pnl: float
    v3_win_rate_pct: float
    v4_nat_pnl: float
    v4_win_rate_pct: float


class VerticalDeskBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    tranche_mode: VerticalDeskTrancheMode
    available_start_date: Optional[str] = None
    available_end_date: Optional[str] = None
    summary: VerticalDeskBacktestSummary
    yearly_pnl: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly_pnl: list[Last30mPeriodPnl] = Field(default_factory=list)
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    trades: list[VerticalDeskTradeRecord] = Field(default_factory=list)


class VerticalDeskSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    tranche_mode: VerticalDeskTrancheMode = "ALL"


class VerticalDeskSimPosition(BaseModel):
    tranche: VerticalDeskTrancheId
    tranche_label: str
    family: Literal["CALL_DEBIT", "CALL_CREDIT", "PUT_DEBIT", "PUT_CREDIT"]
    option_type: Literal["CALL", "PUT"]
    order_side: VerticalDeskOrderSide
    status: Literal["OPEN", "CLOSED"]
    entry_time_cst: str
    exit_time_cst: Optional[str] = None
    exit_reason: Optional[str] = None
    long_strike: float
    short_strike: float
    max_risk_nat_usd: float
    entry_cob_usd: float
    current_value_usd: float
    unrealized_cob_pnl: float
    settled_cob_pnl: Optional[float] = None
    settled_nat_pnl: Optional[float] = None


class VerticalDeskSimFrame(BaseModel):
    bar_index: int
    timestamp: str
    time_cst: str
    spot: float
    vix: float
    dvix_am: float
    prev_day_ret_pct: float
    pc_oi_ratio: float
    put_skew_slope: float
    call_wall: float
    positions: list[VerticalDeskSimPosition] = Field(default_factory=list)
    event_note: Optional[str] = None


class VerticalDeskSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    tranche_mode: VerticalDeskTrancheMode
    total_bars: int
    total_settled_cob_pnl: float
    total_settled_nat_pnl: float
    final_positions: list[VerticalDeskSimPosition] = Field(default_factory=list)
    frames: list[VerticalDeskSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Opening GEX-Pin Dip Fade Desk (08:34–08:45 CST, Bull Put Credit Spread -> 15:00 CST)
# ---------------------------------------------------------------------------

OpeningDipFadeReadinessState = Literal[
    "WAITING_WINDOW",
    "SCANNING",
    "ARMED",
    "TRIGGERED",
    "SKIPPED",
    "LOCKED_KILL_SWITCH",
    "CLOSED",
]


class OpeningDipFadeGateItem(BaseModel):
    key: str
    label: str
    passed: bool
    value: str
    requirement: str


class OpeningDipFadeKillSwitchState(BaseModel):
    active: bool = False
    reason: Optional[str] = None
    window_size: int = 8
    min_trades: int = 4
    pnl_floor_usd: float = -1200.0
    wr_floor_pct: float = 65.0
    rolling_trades: int = 0
    rolling_wins: int = 0
    rolling_wr_pct: float = 0.0
    rolling_natural_pnl: float = 0.0
    recent_pnls: list[float] = Field(default_factory=list)
    updated_at: Optional[str] = None


class OpeningDipFadeCandidate(BaseModel):
    expiration: str
    short_strike: float
    long_strike: float
    width_pts: float
    short_delta: float
    short_bid: float
    short_ask: float
    short_mid: float
    long_bid: float
    long_ask: float
    long_mid: float
    credit_mid: float
    credit_cob: float
    credit_harsh: float
    credit_nat: float
    credit_cob_usd: float
    credit_nat_usd: float
    max_risk_cob_usd: float
    max_risk_nat_usd: float
    spread_pts: float
    order_ticket_text: str


class OpeningDipFadeTriggeredAlert(BaseModel):
    alert_id: int = 0
    session_date: str
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    open_spot: float
    spot_at_trigger: float
    ret_open_pct: float
    dip_threshold_pct: float
    net_gex: float
    vix: float
    candidate: OpeningDipFadeCandidate
    tp_frac: Optional[float] = None
    exit_reason: Optional[str] = None
    settled_cob_pnl: Optional[float] = None
    settled_nat_pnl: Optional[float] = None


class OpeningDipFadeLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    state: OpeningDipFadeReadinessState
    state_label: str
    in_entry_window: bool
    window_label: str = "08:34–08:45 CST"
    open_spot: float = 0.0
    spot: float = 0.0
    ret_open_pct: float = 0.0
    dip_threshold_pct: float = -0.20
    width_pts: float = 10.0
    target_delta: float = 0.25
    tp_frac: Optional[float] = None
    net_gex: float = 0.0
    vix: float = 0.0
    gates: list[OpeningDipFadeGateItem] = Field(default_factory=list)
    candidate: Optional[OpeningDipFadeCandidate] = None
    triggered_today: Optional[OpeningDipFadeTriggeredAlert] = None
    kill_switch: OpeningDipFadeKillSwitchState = Field(default_factory=OpeningDipFadeKillSwitchState)
    rationale: str = ""


class OpeningDipFadeTradeRecord(BaseModel):
    date: str
    entry_time_cst: str
    exit_time_cst: str
    exit_reason: Literal["CASH_SETTLE", "TAKE_PROFIT_50"]
    open_spot: float
    entry_spot: float
    eod_spot: float
    ret_open_pct: float
    net_gex: float
    vix: float
    short_strike: float
    long_strike: float
    width_pts: float
    short_delta: float
    credit_cob_usd: float
    credit_nat_usd: float
    max_risk_nat_usd: float
    cob_pnl: float
    harsh_pnl: float
    natural_pnl: float
    delay1m_natural_pnl: Optional[float] = None
    kill_switch_halted: bool = False


class OpeningDipFadeBacktestSummary(BaseModel):
    total_sessions: int = 0
    pos_gex_sessions: int = 0
    total_trades: int = 0
    wins_nat: int = 0
    losses_nat: int = 0
    win_rate_nat: float = 0.0
    win_rate_cob: float = 0.0
    total_cob_pnl: float = 0.0
    total_harsh_pnl: float = 0.0
    total_natural_pnl: float = 0.0
    avg_cob_pnl: float = 0.0
    avg_natural_pnl: float = 0.0
    avg_delay1m_natural_pnl: float = 0.0
    profit_factor_cob: float = 0.0
    profit_factor_nat: float = 0.0
    max_drawdown_nat: float = 0.0
    worst_day_nat: float = 0.0
    avg_credit_nat_usd: float = 0.0
    avg_max_risk_nat_usd: float = 0.0
    kill_switch_halts: int = 0


class OpeningDipFadeBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=10, pattern=r"^[A-Za-z0-9]{1,10}$")
    start_date: str = Field(default="2022-01-03")
    end_date: str = Field(default_factory=lambda: date.today().isoformat())
    dip_threshold_pct: float = Field(default=-0.20, ge=-1.0, le=-0.05)
    width_pts: float = Field(default=10.0, ge=5.0, le=25.0)
    target_delta: float = Field(default=0.25, ge=0.10, le=0.40)
    tp_frac: Optional[float] = Field(default=None, ge=0.10, le=0.90)
    enable_kill_switch: bool = False
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class OpeningDipFadeBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    dip_threshold_pct: float
    width_pts: float
    target_delta: float
    tp_frac: Optional[float] = None
    enable_kill_switch: bool = False
    summary: OpeningDipFadeBacktestSummary
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    yearly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    trades: list[OpeningDipFadeTradeRecord] = Field(default_factory=list)


class OpeningDipFadeSimFrame(BaseModel):
    bar_index: int
    timestamp: str
    time_cst: str
    spot: float
    open_spot: float
    ret_open_pct: float
    net_gex: float
    vix: float
    in_entry_window: bool
    position_status: Literal["NONE", "OPEN", "CLOSED"]
    entry_time_cst: Optional[str] = None
    exit_time_cst: Optional[str] = None
    exit_reason: Optional[str] = None
    short_strike: Optional[float] = None
    long_strike: Optional[float] = None
    entry_cob_usd: float = 0.0
    entry_nat_usd: float = 0.0
    current_debit_cob_usd: float = 0.0
    unrealized_cob_pnl: float = 0.0
    settled_cob_pnl: Optional[float] = None
    settled_nat_pnl: Optional[float] = None
    event_note: Optional[str] = None


class OpeningDipFadeSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    dip_threshold_pct: float = Field(default=-0.20, ge=-1.0, le=-0.05)
    width_pts: float = Field(default=10.0, ge=5.0, le=25.0)
    target_delta: float = Field(default=0.25, ge=0.10, le=0.40)
    tp_frac: Optional[float] = Field(default=None, ge=0.10, le=0.90)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class OpeningDipFadeSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    dip_threshold_pct: float
    width_pts: float
    target_delta: float
    tp_frac: Optional[float] = None
    open_spot: float = 0.0
    eod_spot: float = 0.0
    total_bars: int = 0
    triggered: bool = False
    trade: Optional[OpeningDipFadeTradeRecord] = None
    frames: list[OpeningDipFadeSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Mid-Morning GEX Desk (M1 10:00 Pos-GEX Bear Call + M2 10:30 3d-VIX-Crush Bull Put)
# ---------------------------------------------------------------------------

MidMorningTrancheId = Literal["M1_1000_BCS", "M2_1030_BPS"]
MidMorningTrancheMode = Literal["BOTH", "M1_ONLY", "M2_ONLY"]
MidMorningReadinessState = Literal[
    "WAITING_WINDOW",
    "SCANNING",
    "ARMED",
    "TRIGGERED",
    "SKIPPED",
    "LOCKED_KILL_SWITCH",
    "CLOSED",
]


class MidMorningGateItem(BaseModel):
    key: str
    label: str
    passed: bool
    value: str
    requirement: str


class MidMorningTrancheKillSwitch(BaseModel):
    tranche: MidMorningTrancheId
    active: bool = False
    reason: Optional[str] = None
    window_size: int = 8
    min_trades: int = 4
    pnl_floor_usd: float = -1200.0
    wr_floor_pct: float = 65.0
    rolling_trades: int = 0
    rolling_wins: int = 0
    rolling_wr_pct: float = 0.0
    rolling_natural_pnl: float = 0.0
    recent_pnls: list[float] = Field(default_factory=list)
    updated_at: Optional[str] = None


class MidMorningKillSwitchStatus(BaseModel):
    any_tripped: bool = False
    all_tripped: bool = False
    m1: MidMorningTrancheKillSwitch
    m2: MidMorningTrancheKillSwitch


class MidMorningCandidate(BaseModel):
    tranche: MidMorningTrancheId
    tranche_label: str
    option_type: Literal["CALL", "PUT"]
    direction: Literal["BEARISH", "BULLISH"]
    expiration: str
    short_strike: float
    long_strike: float
    width_pts: float
    short_delta: float
    short_bid: float
    short_ask: float
    short_mid: float
    long_bid: float
    long_ask: float
    long_mid: float
    credit_mid: float
    credit_cob: float
    credit_harsh: float
    credit_nat: float
    credit_cob_usd: float
    credit_nat_usd: float
    max_risk_cob_usd: float
    max_risk_nat_usd: float
    order_ticket_text: str


class MidMorningTriggeredAlert(BaseModel):
    alert_id: int = 0
    tranche: MidMorningTrancheId
    session_date: str
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    open_spot: float
    spot_at_trigger: float
    ret_open_pct: float
    dvix_3d: Optional[float] = None
    net_gex: float
    vix: float
    candidate: MidMorningCandidate
    exit_reason: Optional[str] = None
    settled_cob_pnl: Optional[float] = None
    settled_nat_pnl: Optional[float] = None


class MidMorningTrancheLiveView(BaseModel):
    tranche: MidMorningTrancheId
    label: str
    window_label: str
    state: MidMorningReadinessState
    state_label: str
    in_window: bool
    gates: list[MidMorningGateItem] = Field(default_factory=list)
    candidate: Optional[MidMorningCandidate] = None
    triggered_today: Optional[MidMorningTriggeredAlert] = None
    kill_switch: MidMorningTrancheKillSwitch
    rationale: str = ""


class MidMorningGexLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    overall_state: MidMorningReadinessState
    open_spot: float = 0.0
    spot: float = 0.0
    ret_open_pct: float = 0.0
    dvix_3d: Optional[float] = None
    net_gex: float = 0.0
    vix: float = 0.0
    m1_dip_threshold_pct: float = -0.20
    m1_target_delta: float = 0.25
    m2_dvix3d_threshold: float = -2.0
    m2_target_delta: float = 0.25
    width_pts: float = 10.0
    tranches: list[MidMorningTrancheLiveView] = Field(default_factory=list)
    kill_switch: MidMorningKillSwitchStatus


class MidMorningTradeRecord(BaseModel):
    date: str
    tranche: MidMorningTrancheId
    tranche_label: str
    option_type: Literal["CALL", "PUT"]
    direction: Literal["BEARISH", "BULLISH"]
    entry_time_cst: str
    exit_time_cst: str = "15:00 CST"
    exit_reason: str = "CASH_SETTLE"
    open_spot: float
    entry_spot: float
    eod_spot: float
    ret_open_pct: float
    dvix_3d: Optional[float] = None
    net_gex: float
    vix: float
    short_strike: float
    long_strike: float
    width_pts: float
    short_delta: float
    credit_cob_usd: float
    credit_nat_usd: float
    max_risk_nat_usd: float
    cob_pnl: float
    harsh_pnl: float
    natural_pnl: float
    delay1m_natural_pnl: Optional[float] = None


class MidMorningBacktestSummary(BaseModel):
    total_sessions: int = 0
    total_trades: int = 0
    m1_trades: int = 0
    m2_trades: int = 0
    wins_nat: int = 0
    losses_nat: int = 0
    win_rate_nat: float = 0.0
    total_cob_pnl: float = 0.0
    total_harsh_pnl: float = 0.0
    total_natural_pnl: float = 0.0
    avg_cob_pnl: float = 0.0
    avg_natural_pnl: float = 0.0
    avg_delay1m_natural_pnl: float = 0.0
    profit_factor_cob: float = 0.0
    profit_factor_nat: float = 0.0
    max_drawdown_nat: float = 0.0
    worst_day_nat: float = 0.0
    avg_max_risk_nat_usd: float = 0.0
    kill_switch_halts: int = 0


class MidMorningBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=10, pattern=r"^[A-Za-z0-9]{1,10}$")
    start_date: str = Field(default="2022-01-03")
    end_date: str = Field(default_factory=lambda: date.today().isoformat())
    tranche_mode: MidMorningTrancheMode = "BOTH"
    m1_dip_threshold_pct: float = Field(default=-0.20, ge=-1.0, le=-0.05)
    m1_target_delta: float = Field(default=0.25, ge=0.12, le=0.35)
    m2_dvix3d_threshold: float = Field(default=-2.0, ge=-8.0, le=-0.5)
    m2_target_delta: float = Field(default=0.25, ge=0.12, le=0.35)
    width_pts: float = Field(default=10.0, ge=5.0, le=20.0)
    enable_kill_switch: bool = False
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class MidMorningBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    tranche_mode: MidMorningTrancheMode
    summary: MidMorningBacktestSummary
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    yearly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    trades: list[MidMorningTradeRecord] = Field(default_factory=list)


class MidMorningSimFrame(BaseModel):
    bar_index: int
    timestamp: str
    time_cst: str
    spot: float
    open_spot: float
    ret_open_pct: float
    net_gex: float
    vix: float
    active_tranches: list[str] = Field(default_factory=list)
    unrealized_cob_pnl: float = 0.0
    event_note: Optional[str] = None


class MidMorningSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Trading date YYYY-MM-DD")
    tranche_mode: MidMorningTrancheMode = "BOTH"
    m1_dip_threshold_pct: float = Field(default=-0.20, ge=-1.0, le=-0.05)
    m1_target_delta: float = Field(default=0.25, ge=0.12, le=0.35)
    m2_dvix3d_threshold: float = Field(default=-2.0, ge=-8.0, le=-0.5)
    m2_target_delta: float = Field(default=0.25, ge=0.12, le=0.35)
    width_pts: float = Field(default=10.0, ge=5.0, le=20.0)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class MidMorningSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    tranche_mode: MidMorningTrancheMode
    open_spot: float = 0.0
    eod_spot: float = 0.0
    dvix_3d: Optional[float] = None
    total_bars: int = 0
    total_settled_cob_pnl: float = 0.0
    total_settled_nat_pnl: float = 0.0
    trades: list[MidMorningTradeRecord] = Field(default_factory=list)
    frames: list[MidMorningSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 1DTE Convex Call Desk (C1 14:45 VIX1D>VIX + C2 10:30 3-Red-Days Trailing Runner)
# ---------------------------------------------------------------------------

ConvexCallTrancheId = Literal["C1_VIX1D_INV", "C2_DOWN3D_1030"]
ConvexCallTrancheMode = Literal["BOTH", "C1_ONLY", "C2_ONLY"]
ConvexCallC1Variant = Literal["CORE_25D_0930", "FREEROLL_35D"]
ConvexCallLiveProfile = Literal["CRO_V3", "LEGACY_BASELINE", "CUSTOM"]
ConvexCallReadinessState = Literal[
    "WAITING_WINDOW",
    "SCANNING",
    "ARMED",
    "TRIGGERED",
    "SKIPPED",
    "LOCKED_KILL_SWITCH",
    "CLOSED",
]


class ConvexCallLiveConfig(BaseModel):
    profile: ConvexCallLiveProfile = "CRO_V3"
    c1_variant: ConvexCallC1Variant = "CORE_25D_0930"
    c1_ratio_gate: bool = True
    c1_open_veto: bool = True
    c1_ask_cap: bool = True
    c2_sma50_gate: bool = True
    no_concurrent: bool = True
    updated_at: Optional[str] = None


class ConvexCallLiveConfigUpdate(BaseModel):
    preset: Optional[Literal["CRO_V3", "LEGACY_BASELINE"]] = None
    c1_variant: Optional[ConvexCallC1Variant] = None
    c1_ratio_gate: Optional[bool] = None
    c1_open_veto: Optional[bool] = None
    c1_ask_cap: Optional[bool] = None
    c2_sma50_gate: Optional[bool] = None
    no_concurrent: Optional[bool] = None


class ConvexCallGateItem(BaseModel):
    key: str
    label: str
    passed: bool
    value: str
    requirement: str


class ConvexCallTrancheKillSwitch(BaseModel):
    tranche: ConvexCallTrancheId
    active: bool = False
    reason: Optional[str] = None
    window_size: int = 10
    min_trades: int = 6
    pnl_floor_usd: float = -8000.0
    wr_floor_pct: float = 15.0
    rolling_trades: int = 0
    rolling_wins: int = 0
    rolling_wr_pct: float = 0.0
    rolling_natural_pnl: float = 0.0
    recent_pnls: list[float] = Field(default_factory=list)
    updated_at: Optional[str] = None


class ConvexCallKillSwitchStatus(BaseModel):
    any_tripped: bool = False
    all_tripped: bool = False
    c1: ConvexCallTrancheKillSwitch
    c2: ConvexCallTrancheKillSwitch


class ConvexCallCandidate(BaseModel):
    tranche: ConvexCallTrancheId
    tranche_label: str
    expiration: str
    strike: float
    delta: float
    bid: float
    ask: float
    mid: float
    ask_usd: float
    mid_usd: float
    spread_pct: float
    iv_pct: float
    xsp_strike_ref: float
    xsp_est_cost_usd: float
    exit_rule_label: str
    order_ticket_text: str
    xsp_ticket_text: str


class ConvexCallTriggeredAlert(BaseModel):
    alert_id: int = 0
    tranche: ConvexCallTrancheId
    session_date: str
    expiration: str
    triggered_at: str
    triggered_time_cst: str
    ticker: str
    spot_at_trigger: float
    vix: float
    vix1d: float
    prior_3d_rets_pct: list[float] = Field(default_factory=list)
    candidate: ConvexCallCandidate
    status: Literal["OPEN", "EXITED", "SETTLED"] = "OPEN"
    peak_bid: float = 0.0
    trail_armed: bool = False
    exit_time_cst: Optional[str] = None
    exit_reason: Optional[str] = None
    settled_nat_pnl: Optional[float] = None
    settled_mid_pnl: Optional[float] = None


class ConvexCallTrancheLiveView(BaseModel):
    tranche: ConvexCallTrancheId
    label: str
    window_label: str
    state: ConvexCallReadinessState
    state_label: str
    in_window: bool
    gates: list[ConvexCallGateItem] = Field(default_factory=list)
    candidate: Optional[ConvexCallCandidate] = None
    triggered_today: Optional[ConvexCallTriggeredAlert] = None
    kill_switch: ConvexCallTrancheKillSwitch
    rationale: str = ""


class ConvexCallLiveResponse(BaseModel):
    ticker: str
    timestamp: str
    time_cst: str
    session_date: str
    next_expiration: Optional[str] = None
    overall_state: ConvexCallReadinessState
    spot: float = 0.0
    day_open_spot: Optional[float] = None
    open_to_spot_pct: Optional[float] = None
    sma50: Optional[float] = None
    vix: float = 0.0
    vix1d: float = 0.0
    vix1d_minus_vix: float = 0.0
    vix1d_over_vix: float = 0.0
    net_gex_0dte: float = 0.0
    c1_min_vix_ratio: float = 1.08
    c1_min_open_ret_pct: float = -1.0
    c1_max_ask_usd: float = 2500.0
    c2_max_ask_usd: float = 3500.0
    c2_require_above_sma50: bool = True
    enforce_no_concurrent: bool = True
    config_profile: ConvexCallLiveProfile = "CRO_V3"
    last_c1_expiration: Optional[str] = None
    last_c2_expiration: Optional[str] = None
    is_down_3d: bool = False
    prior_3d_rets_pct: list[float] = Field(default_factory=list)
    prior_3d_dates: list[str] = Field(default_factory=list)
    c1_variant: ConvexCallC1Variant = "CORE_25D_0930"
    tranches: list[ConvexCallTrancheLiveView] = Field(default_factory=list)
    kill_switch: ConvexCallKillSwitchStatus


class ConvexCallTradeRecord(BaseModel):
    date: str
    expiration: str
    tranche: ConvexCallTrancheId
    tranche_label: str
    entry_time_cst: str
    exit_time_cst: str
    exit_reason: str
    entry_spot: float
    exit_spot: float
    vix: float
    vix1d: float
    vix_ratio: Optional[float] = None
    open_to_entry_pct: Optional[float] = None
    sma50: Optional[float] = None
    net_gex_0dte: float = 0.0
    strike: float
    delta: float
    entry_ask_usd: float
    entry_mid_usd: float
    xsp_est_cost_usd: float
    exit_val_usd: float
    peak_mult: float
    natural_pnl: float
    mid_pnl: float
    delay1m_natural_pnl: Optional[float] = None


class ConvexCallBacktestSummary(BaseModel):
    total_sessions: int = 0
    total_trades: int = 0
    c1_trades: int = 0
    c2_trades: int = 0
    wins_nat: int = 0
    losses_nat: int = 0
    win_rate_nat: float = 0.0
    total_natural_pnl: float = 0.0
    total_mid_pnl: float = 0.0
    avg_natural_pnl: float = 0.0
    avg_delay1m_natural_pnl: float = 0.0
    profit_factor_nat: float = 0.0
    max_drawdown_nat: float = 0.0
    worst_trade_nat: float = 0.0
    best_trade_nat: float = 0.0
    avg_entry_ask_usd: float = 0.0
    avg_xsp_cost_usd: float = 0.0
    kill_switch_halts: int = 0


class ConvexCallBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=10, pattern=r"^[A-Za-z0-9]{1,10}$")
    start_date: str = Field(default="2022-01-03")
    end_date: str = Field(default_factory=lambda: date.today().isoformat())
    tranche_mode: ConvexCallTrancheMode = "BOTH"
    c1_variant: ConvexCallC1Variant = "CORE_25D_0930"
    c1_min_vix_ratio: float = Field(default=1.08, ge=1.0, le=2.0)
    c1_min_open_ret_pct: float = Field(default=-1.0, ge=-20.0, le=5.0)
    c1_max_ask_usd: float = Field(default=2500.0, ge=250.0, le=15000.0)
    c2_require_neg_gex: bool = True
    c2_require_above_sma50: bool = True
    c2_max_ask_usd: float = Field(default=3500.0, ge=500.0, le=15000.0)
    enforce_no_concurrent: bool = True
    enable_kill_switch: bool = False
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class ConvexCallBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    tranche_mode: ConvexCallTrancheMode
    c1_variant: ConvexCallC1Variant
    summary: ConvexCallBacktestSummary
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    yearly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    trades: list[ConvexCallTradeRecord] = Field(default_factory=list)


class ConvexCallSimFrame(BaseModel):
    bar_index: int
    day_label: str
    timestamp: str
    time_cst: str
    spot: float
    vix: float
    vix1d: float
    active_tranches: list[str] = Field(default_factory=list)
    unrealized_nat_pnl: float = 0.0
    event_note: Optional[str] = None


class ConvexCallSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str = Field(description="Entry trading date YYYY-MM-DD (simulates Day T entry through Day T+1 exit)")
    tranche_mode: ConvexCallTrancheMode = "BOTH"
    c1_variant: ConvexCallC1Variant = "CORE_25D_0930"
    c1_min_vix_ratio: float = Field(default=1.08, ge=1.0, le=2.0)
    c1_min_open_ret_pct: float = Field(default=-1.0, ge=-20.0, le=5.0)
    c1_max_ask_usd: float = Field(default=2500.0, ge=250.0, le=15000.0)
    c2_require_neg_gex: bool = True
    c2_require_above_sma50: bool = True
    c2_max_ask_usd: float = Field(default=3500.0, ge=500.0, le=15000.0)
    enforce_no_concurrent: bool = True
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class ConvexCallSimResponse(BaseModel):
    ticker: str
    date: str
    next_date: Optional[str] = None
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    tranche_mode: ConvexCallTrancheMode
    c1_variant: ConvexCallC1Variant
    is_down_3d: bool = False
    prior_3d_rets_pct: list[float] = Field(default_factory=list)
    total_bars: int = 0
    total_settled_nat_pnl: float = 0.0
    total_settled_mid_pnl: float = 0.0
    trades: list[ConvexCallTradeRecord] = Field(default_factory=list)
    frames: list[ConvexCallSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Gap-Up Trap Desk (09:30 CST Overnight Gap-Up Bull-Trap Bear Call Ceiling)
# ---------------------------------------------------------------------------

DeskSimpleState = Literal[
    "WAITING_WINDOW",
    "SCANNING",
    "ARMED",
    "TRIGGERED",
    "SKIPPED",
    "CLOSED",
    "LOCKED_KILL_SWITCH",
]


class SimpleGateItem(BaseModel):
    key: str
    label: str
    passed: bool
    value: str
    requirement: str


class SimpleKillSwitchStatus(BaseModel):
    active: bool = False
    reason: Optional[str] = None
    window_size: int = 8
    min_trades: int = 4
    rolling_trades: int = 0
    rolling_wins: int = 0
    rolling_wr_pct: float = 0.0
    rolling_natural_pnl: float = 0.0
    recent_pnls: list[float] = Field(default_factory=list)
    updated_at: Optional[str] = None


class GapUpTrapCandidate(BaseModel):
    expiration: str
    short_strike: float
    long_strike: float
    width_pts: float = 10.0
    short_delta: float = 0.0
    short_bid: float = 0.0
    short_ask: float = 0.0
    long_bid: float = 0.0
    long_ask: float = 0.0
    credit_mid: float = 0.0
    credit_cob: float = 0.0
    credit_nat: float = 0.0
    credit_cob_usd: float = 0.0
    credit_nat_usd: float = 0.0
    max_risk_cob_usd: float = 0.0
    max_risk_nat_usd: float = 0.0
    order_ticket_text: str


class GapUpTrapTriggeredAlert(BaseModel):
    session_date: str
    ticker: str = "SPX"
    triggered_at: str
    triggered_time_cst: str
    spot_at_trigger: float
    gap_pct: float
    ib_vwap: float
    call_wall: float
    candidate: GapUpTrapCandidate
    settled: bool = False
    settled_spot: Optional[float] = None
    settled_nat_pnl: Optional[float] = None
    settled_cob_pnl: Optional[float] = None


class GapUpTrapLiveResponse(BaseModel):
    ticker: str = "SPX"
    session_date: str
    timestamp: str
    time_cst: str
    state: DeskSimpleState
    state_label: str
    in_window: bool
    spot: float
    prior_close: Optional[float] = None
    open_0830: Optional[float] = None
    gap_pct: Optional[float] = None
    ib_vwap: Optional[float] = None
    call_wall: Optional[float] = None
    net_gex: float = 0.0
    vix: float = 0.0
    width_pts: float = 10.0
    gates: list[SimpleGateItem] = Field(default_factory=list)
    candidate: Optional[GapUpTrapCandidate] = None
    triggered_today: Optional[GapUpTrapTriggeredAlert] = None
    kill_switch: SimpleKillSwitchStatus
    rationale: str = ""


class GapUpTrapTradeRecord(BaseModel):
    date: str
    entry_time_cst: str = "09:30 CST"
    exit_time_cst: str = "15:00 CST"
    spot_entry: float
    spot_settle: float
    gap_pct: float
    ib_vwap: float
    call_wall: float
    short_strike: float
    long_strike: float
    width_pts: float
    short_delta: float
    credit_nat: float
    credit_cob: float
    credit_delay1m: float
    max_risk_nat_usd: float
    natural_pnl: float
    limit_pnl: float
    delay1m_pnl: float
    won: bool
    contract: str


class GapUpTrapBacktestSummary(BaseModel):
    total_trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    net_nat_pnl: float = 0.0
    net_cob_pnl: float = 0.0
    net_delay1m_pnl: float = 0.0
    profit_factor_nat: float = 0.0
    profit_factor_cob: float = 0.0
    max_dd_nat: float = 0.0
    avg_risk_nat: float = 0.0
    green_years: int = 0
    total_years: int = 0
    t_stat: float = 0.0


class GapUpTrapBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    width_pts: float = Field(default=10.0, ge=5.0, le=20.0)
    min_gap_pct: float = Field(default=0.20, ge=0.0, le=2.0)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class GapUpTrapBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    width_pts: float
    summary: GapUpTrapBacktestSummary
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    yearly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    trades: list[GapUpTrapTradeRecord] = Field(default_factory=list)


class GapUpTrapSimFrame(BaseModel):
    bar_index: int
    timestamp: str
    time_cst: str
    spot: float
    vix: float
    unrealized_nat_pnl: float = 0.0
    event_note: Optional[str] = None


class GapUpTrapSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str
    width_pts: float = Field(default=10.0, ge=5.0, le=20.0)
    min_gap_pct: float = Field(default=0.20, ge=0.0, le=2.0)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class GapUpTrapSimResponse(BaseModel):
    ticker: str
    date: str
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    width_pts: float = 10.0
    gap_pct: Optional[float] = None
    open_0830: float = 0.0
    ib_vwap: float = 0.0
    call_wall: float = 0.0
    trade: Optional[GapUpTrapTradeRecord] = None
    frames: list[GapUpTrapSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Overnight Fear-Dip 1DTE Desk (14:50 CST Bull-Regime Fear-Dip 1DTE Bull Put)
# ---------------------------------------------------------------------------


class OvernightFearDipCandidate(BaseModel):
    expiration: str
    short_strike: float
    long_strike: float
    width_pts: float = 10.0
    short_delta: float = 0.0
    short_bid: float = 0.0
    short_ask: float = 0.0
    long_bid: float = 0.0
    long_ask: float = 0.0
    credit_mid: float = 0.0
    credit_cob: float = 0.0
    credit_nat: float = 0.0
    credit_cob_usd: float = 0.0
    credit_nat_usd: float = 0.0
    max_risk_cob_usd: float = 0.0
    max_risk_nat_usd: float = 0.0
    order_ticket_text: str


class OvernightFearDipTriggeredAlert(BaseModel):
    session_date: str
    expiration: str
    ticker: str = "SPX"
    triggered_at: str
    triggered_time_cst: str
    spot_at_trigger: float
    day_ret_pct: float
    sma200: float
    vix: float
    candidate: OvernightFearDipCandidate
    settled: bool = False
    settled_spot: Optional[float] = None
    settled_nat_pnl: Optional[float] = None
    settled_cob_pnl: Optional[float] = None


class OvernightFearDipLiveResponse(BaseModel):
    ticker: str = "SPX"
    session_date: str
    next_expiration: Optional[str] = None
    timestamp: str
    time_cst: str
    state: DeskSimpleState
    state_label: str
    in_window: bool
    spot: float
    prior_close: Optional[float] = None
    day_ret_pct: Optional[float] = None
    sma200: Optional[float] = None
    vix: float = 0.0
    vix1d: float = 0.0
    gates: list[SimpleGateItem] = Field(default_factory=list)
    candidate: Optional[OvernightFearDipCandidate] = None
    triggered_today: Optional[OvernightFearDipTriggeredAlert] = None
    kill_switch: SimpleKillSwitchStatus
    rationale: str = ""


class OvernightFearDipTradeRecord(BaseModel):
    date: str
    expiration: str
    entry_time_cst: str = "14:50 CST"
    exit_time_cst: str = "15:00 CST (T+1)"
    spot_entry: float
    spot_settle: float
    day_ret_pct: float
    sma200: float
    vix: float
    short_strike: float
    long_strike: float
    width_pts: float = 10.0
    short_delta: float
    credit_nat: float
    credit_cob: float
    credit_delay1m: float
    max_risk_nat_usd: float
    natural_pnl: float
    limit_pnl: float
    delay1m_pnl: float
    won: bool
    contract: str


class OvernightFearDipBacktestSummary(BaseModel):
    total_trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    net_nat_pnl: float = 0.0
    net_cob_pnl: float = 0.0
    net_delay1m_pnl: float = 0.0
    profit_factor_nat: float = 0.0
    profit_factor_cob: float = 0.0
    max_dd_nat: float = 0.0
    avg_risk_nat: float = 0.0
    green_years: int = 0
    total_years: int = 0
    t_stat: float = 0.0


class OvernightFearDipBacktestRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    width_pts: float = Field(default=10.0, ge=5.0, le=20.0)
    target_delta: float = Field(default=0.18, ge=0.10, le=0.35)
    min_vix: float = Field(default=14.0, ge=8.0, le=40.0)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class OvernightFearDipBacktestResponse(BaseModel):
    ticker: str
    start_date: str
    end_date: str
    summary: OvernightFearDipBacktestSummary
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    yearly: list[Last30mPeriodPnl] = Field(default_factory=list)
    monthly: list[Last30mPeriodPnl] = Field(default_factory=list)
    trades: list[OvernightFearDipTradeRecord] = Field(default_factory=list)


class OvernightFearDipSimFrame(BaseModel):
    bar_index: int
    day_label: str
    timestamp: str
    time_cst: str
    spot: float
    vix: float
    unrealized_nat_pnl: float = 0.0
    event_note: Optional[str] = None


class OvernightFearDipSimRequest(BaseModel):
    ticker: str = Field(default="SPX", min_length=1, max_length=12)
    date: str
    width_pts: float = Field(default=10.0, ge=5.0, le=20.0)
    target_delta: float = Field(default=0.18, ge=0.10, le=0.35)
    min_vix: float = Field(default=14.0, ge=8.0, le=40.0)
    fee_per_leg: float = Field(default=1.30, ge=0.0, le=10.0)


class OvernightFearDipSimResponse(BaseModel):
    ticker: str
    date: str
    next_date: Optional[str] = None
    source: Last30mDataSource
    available_dates: list[str] = Field(default_factory=list)
    day_ret_pct: Optional[float] = None
    sma200: Optional[float] = None
    vix_at_entry: float = 0.0
    trade: Optional[OvernightFearDipTradeRecord] = None
    frames: list[OvernightFearDipSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 08:30 Opening Scalp Desk (08:32–08:59 CST PDH/PDL Asymmetric Ignition Scalp)
# ---------------------------------------------------------------------------

OpeningScalpBracket = Literal["OPTION_A", "OPTION_B"]
OpeningScalpBracketView = Literal["OPTION_A", "OPTION_B", "COMPARE"]
OpeningScalpInstrument = Literal["SPX", "XSP"]
OpeningScalpDeltaTier = Literal[50, 45, 35]
OpeningScalpSideFilter = Literal["ALL", "CALL", "PUT"]


class OpeningBellScalpConfig(BaseModel):
    active_bracket: OpeningScalpBracket = "OPTION_B"
    delta_tier: OpeningScalpDeltaTier = 50
    instrument: OpeningScalpInstrument = "SPX"
    updated_at: Optional[str] = None


class OpeningBellScalpConfigUpdate(BaseModel):
    active_bracket: Optional[OpeningScalpBracket] = None
    delta_tier: Optional[OpeningScalpDeltaTier] = None
    instrument: Optional[OpeningScalpInstrument] = None


class OpeningBellScalpBracketPrices(BaseModel):
    bracket: OpeningScalpBracket
    label: str
    entry_ask: float
    entry_outlay_usd: float
    tp_price: float
    sl_price: float
    max_risk_usd: float
    trail_arm_price: Optional[float] = None
    trail_floor_price: Optional[float] = None
    max_hold_mins: int
    hard_flat_cst: str = "08:59 CST"
    robinhood_copy_text: str


class OpeningBellScalpCandidate(BaseModel):
    side: Literal["CALL", "PUT"]
    instrument: OpeningScalpInstrument = "SPX"
    expiration: str
    spx_strike: float
    display_strike: float
    delta: float
    gamma: float
    bid: float
    ask: float
    spread_pct: float
    option_a: OpeningBellScalpBracketPrices
    option_b: OpeningBellScalpBracketPrices


class OpeningBellScalpActiveTicket(BaseModel):
    session_date: str
    side: Literal["CALL", "PUT"]
    active_bracket: OpeningScalpBracket
    spx_strike: float
    xsp_strike: float
    delta_at_entry: float
    triggered_at: str
    triggered_time_cst: str
    entry_min_cst: int
    spot_at_entry: float
    spx_entry_ask: float
    xsp_entry_ask: float
    current_spx_bid: float
    peak_spx_bid: float
    trail_armed: bool = False
    active_stop_spx: float
    tp_target_spx: float
    deadline_cst: str
    status: Literal["OPEN", "CLOSED"] = "OPEN"
    exit_reason: Optional[str] = None
    exit_time_cst: Optional[str] = None
    spx_exit_bid: Optional[float] = None
    spx_net_pnl: Optional[float] = None
    xsp_net_pnl: Optional[float] = None


class OpeningBellScalpLiveResponse(BaseModel):
    session_date: str
    timestamp: str
    time_cst: str
    state: DeskSimpleState
    state_label: str
    in_entry_window: bool
    mins_until_0859_flat: int
    config: OpeningBellScalpConfig
    instrument: OpeningScalpInstrument
    active_bracket: OpeningScalpBracket
    delta_tier: OpeningScalpDeltaTier
    spot: float
    open_0830: Optional[float] = None
    prior_day_high: Optional[float] = None
    prior_day_low: Optional[float] = None
    expected_move: float = 0.0
    put_wall: Optional[float] = None
    vix: float = 0.0
    ker: float = 0.0
    atr_1m: float = 0.0
    travel_em_frac: float = 0.0
    straddle_iv_change_pct: float = 0.0
    preflight_gates: list[SimpleGateItem] = Field(default_factory=list)
    call_gates: list[SimpleGateItem] = Field(default_factory=list)
    put_gates: list[SimpleGateItem] = Field(default_factory=list)
    call_candidate: Optional[OpeningBellScalpCandidate] = None
    put_candidate: Optional[OpeningBellScalpCandidate] = None
    active_ticket: Optional[OpeningBellScalpActiveTicket] = None
    kill_switch: SimpleKillSwitchStatus
    rationale: str = ""


class OpeningBellScalpTradeRecord(BaseModel):
    date: str
    side: Literal["CALL", "PUT"]
    instrument: OpeningScalpInstrument
    strike: float
    spx_strike: float
    delta: float
    entry_time_cst: str
    spot_entry: float
    pdh: float
    pdl: float
    vix: float
    ker: float
    entry_ask: float
    entry_outlay_usd: float
    # Primary selected bracket metrics
    exit_time_cst: str
    hold_mins: int
    exit_bid: float
    exit_reason: str
    net_pnl: float
    delay1m_pnl: float
    won: bool
    # Side-by-side Option A & Option B P&L for instant comparison
    option_a_pnl: float
    option_a_exit_reason: str
    option_a_hold_mins: int
    option_b_pnl: float
    option_b_exit_reason: str
    option_b_hold_mins: int
    contract: str


class OpeningBellScalpSideStats(BaseModel):
    trades: int = 0
    wins: int = 0
    win_rate_pct: float = 0.0
    net_pnl: float = 0.0
    profit_factor: float = 0.0


class OpeningBellScalpBacktestSummary(BaseModel):
    bracket: OpeningScalpBracket
    instrument: OpeningScalpInstrument
    total_trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    net_pnl: float = 0.0
    delay1m_net_pnl: float = 0.0
    profit_factor: float = 0.0
    max_dd: float = 0.0
    avg_outlay_usd: float = 0.0
    avg_max_stop_risk_usd: float = 0.0
    median_hold_mins: float = 0.0
    green_years: int = 0
    total_years: int = 0
    t_stat: float = 0.0
    calls: OpeningBellScalpSideStats = Field(default_factory=OpeningBellScalpSideStats)
    puts: OpeningBellScalpSideStats = Field(default_factory=OpeningBellScalpSideStats)


class OpeningBellScalpEquityPoint(BaseModel):
    date: str
    option_a_cum_pnl: float
    option_b_cum_pnl: float
    selected_cum_pnl: float


class OpeningBellScalpYearRow(BaseModel):
    year: str
    trades: int
    calls: int
    puts: int
    option_a_wr_pct: float
    option_a_pnl: float
    option_b_wr_pct: float
    option_b_pnl: float


class OpeningBellScalpBacktestRequest(BaseModel):
    instrument: OpeningScalpInstrument = "SPX"
    bracket_view: OpeningScalpBracketView = "OPTION_B"
    delta_tier: OpeningScalpDeltaTier = 50
    side_filter: OpeningScalpSideFilter = "ALL"
    start_date: Optional[str] = None
    end_date: Optional[str] = None


class OpeningBellScalpBacktestResponse(BaseModel):
    instrument: OpeningScalpInstrument
    bracket_view: OpeningScalpBracketView
    delta_tier: OpeningScalpDeltaTier
    side_filter: OpeningScalpSideFilter
    start_date: str
    end_date: str
    fee_round_trip_usd: float
    summary_selected: OpeningBellScalpBacktestSummary
    summary_option_a: OpeningBellScalpBacktestSummary
    summary_option_b: OpeningBellScalpBacktestSummary
    equity_curve: list[OpeningBellScalpEquityPoint] = Field(default_factory=list)
    yearly: list[OpeningBellScalpYearRow] = Field(default_factory=list)
    trades: list[OpeningBellScalpTradeRecord] = Field(default_factory=list)


class OpeningBellScalpSimFrame(BaseModel):
    bar_index: int
    time_cst: str
    spot: float
    vix: float
    option_bid: Optional[float] = None
    tp_line: Optional[float] = None
    stop_line: Optional[float] = None
    unrealized_pnl: float = 0.0
    event_note: Optional[str] = None


class OpeningBellScalpSimRequest(BaseModel):
    date: str
    instrument: OpeningScalpInstrument = "SPX"
    bracket: OpeningScalpBracket = "OPTION_B"
    delta_tier: OpeningScalpDeltaTier = 50


class OpeningBellScalpSimResponse(BaseModel):
    date: str
    instrument: OpeningScalpInstrument
    bracket: OpeningScalpBracket
    delta_tier: OpeningScalpDeltaTier
    available_dates: list[str] = Field(default_factory=list)
    pdh: Optional[float] = None
    pdl: Optional[float] = None
    open_0830: float = 0.0
    trade: Optional[OpeningBellScalpTradeRecord] = None
    frames: list[OpeningBellScalpSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# VWAP Theta Desk (09:35 Post-IB VWAP + 13:00 Afternoon Bull Put · 0DTE)
# ---------------------------------------------------------------------------

VwapThetaInstrument = Literal["SPX", "XSP"]
VwapThetaWidth = Literal[10, 15, 20]
VwapThetaDeltaTier = Literal[12, 15]
VwapThetaTrancheId = Literal["T1_0935", "T2_1300"]
VwapThetaTrancheFilter = Literal["ALL", "T1_0935", "T2_1300"]
VwapThetaSideFilter = Literal["ALL", "BULL_PUT", "BEAR_CALL"]
VwapThetaGuardrailMode = Literal["CORE", "STRICT_SNIPER", "UNFILTERED"]
VwapThetaExitMode = Literal["CASH_SETTLE", "DEEP_BREACH_8PT", "THESIS_DEATH_STOP"]


class VwapThetaConfig(BaseModel):
    instrument: VwapThetaInstrument = "SPX"
    width_pts: VwapThetaWidth = 20
    delta_tier: VwapThetaDeltaTier = 15
    guardrail_mode: VwapThetaGuardrailMode = "STRICT_SNIPER"
    exit_mode: VwapThetaExitMode = "THESIS_DEATH_STOP"
    enable_0935: bool = True
    enable_1300: bool = True
    updated_at: Optional[str] = None


class VwapThetaConfigUpdate(BaseModel):
    instrument: Optional[VwapThetaInstrument] = None
    width_pts: Optional[VwapThetaWidth] = None
    delta_tier: Optional[VwapThetaDeltaTier] = None
    guardrail_mode: Optional[VwapThetaGuardrailMode] = None
    exit_mode: Optional[VwapThetaExitMode] = None
    enable_0935: Optional[bool] = None
    enable_1300: Optional[bool] = None


class VwapThetaCandidate(BaseModel):
    tranche: VwapThetaTrancheId
    tranche_label: str
    side: Literal["BULL_PUT", "BEAR_CALL"]
    right: Literal["P", "C"]
    instrument: VwapThetaInstrument
    expiration: str
    spx_short_strike: float
    spx_long_strike: float
    display_short_strike: float
    display_long_strike: float
    display_width_pts: float
    short_delta: float
    credit_nat: float
    credit_cob: float
    max_risk_nat_usd: float
    order_ticket_text: str
    xsp_order_ticket_text: str


class VwapThetaTriggeredTicket(BaseModel):
    session_date: str
    tranche: VwapThetaTrancheId
    tranche_label: str
    side: Literal["BULL_PUT", "BEAR_CALL"]
    right: Literal["P", "C"]
    triggered_at: str
    triggered_time_cst: str
    spot_at_trigger: float
    vwap_at_trigger: float
    vix_at_trigger: float
    width_pts: VwapThetaWidth
    delta_tier: VwapThetaDeltaTier
    guardrail_mode: VwapThetaGuardrailMode = "STRICT_SNIPER"
    exit_mode: VwapThetaExitMode = "THESIS_DEATH_STOP"
    spx_short_strike: float
    spx_long_strike: float
    xsp_short_strike: float
    xsp_long_strike: float
    xsp_width_pts: float
    short_delta: float
    spx_credit_nat: float
    spx_credit_cob: float
    xsp_credit_nat: float
    xsp_credit_cob: float
    max_risk_spx_usd: float
    gap_up_trap_overlap: bool = False
    net_gex_at_trigger: float = 0.0
    gamma_flip_at_trigger: float = 0.0
    entered_danger_zone: bool = False
    order_ticket_text: str
    xsp_order_ticket_text: str
    settled: bool = False
    settled_spot: Optional[float] = None
    exit_reason: Optional[str] = None
    exit_time_cst: Optional[str] = None
    exit_debit_nat: Optional[float] = None
    spx_nat_pnl: Optional[float] = None
    spx_cob_pnl: Optional[float] = None
    xsp_nat_pnl: Optional[float] = None


class VwapThetaTrancheLiveStatus(BaseModel):
    tranche: VwapThetaTrancheId
    label: str
    window_cst: str
    enabled: bool = True
    state: DeskSimpleState
    state_label: str
    gates: list[SimpleGateItem] = Field(default_factory=list)
    candidate: Optional[VwapThetaCandidate] = None
    triggered: Optional[VwapThetaTriggeredTicket] = None
    gap_up_trap_overlap: bool = False


class VwapThetaLiveResponse(BaseModel):
    session_date: str
    timestamp: str
    time_cst: str
    state: DeskSimpleState
    state_label: str
    instrument: VwapThetaInstrument
    width_pts: VwapThetaWidth
    delta_tier: VwapThetaDeltaTier
    guardrail_mode: VwapThetaGuardrailMode = "STRICT_SNIPER"
    exit_mode: VwapThetaExitMode = "THESIS_DEATH_STOP"
    config: VwapThetaConfig
    spot: float = 0.0
    vwap: float = 0.0
    spot_vs_vwap_pts: float = 0.0
    open_0830: Optional[float] = None
    ib_high: Optional[float] = None
    ib_low: Optional[float] = None
    vix: float = 0.0
    vix_0830: Optional[float] = None
    dvix_open: Optional[float] = None
    vwap_slope_15m: float = 0.0
    mom_15m: float = 0.0
    em_pts: float = 25.0
    net_gex: Optional[float] = None
    gamma_flip: Optional[float] = None
    straddle_em: Optional[float] = None
    prev_close: Optional[float] = None
    vix_gap: Optional[float] = None
    gap_up_trap_active: bool = False
    tranche_0935: VwapThetaTrancheLiveStatus
    tranche_1300: VwapThetaTrancheLiveStatus
    kill_switch: SimpleKillSwitchStatus
    rationale: str = ""


class VwapThetaTradeRecord(BaseModel):
    date: str
    tranche: VwapThetaTrancheId
    tranche_label: str
    side: Literal["BULL_PUT", "BEAR_CALL"]
    right: Literal["P", "C"]
    instrument: VwapThetaInstrument
    entry_time_cst: str
    exit_time_cst: str = "15:00 CST"
    exit_reason: str = "15:00 Cash Settle"
    spot_entry: float
    vwap_entry: float
    spot_settle: float
    vix: float
    dvix_open: float = 0.0
    vwap_slope_15m: float = 0.0
    net_gex: Optional[float] = None
    straddle_vs_vix_em: Optional[float] = None
    vix_gap: Optional[float] = None
    short_strike: float
    long_strike: float
    width_pts: float
    short_delta: float
    credit_nat: float
    credit_cob: float
    max_risk_usd: float
    natural_pnl: float
    limit_pnl: float
    delay1m_pnl: float
    won: bool
    contract: str


class VwapThetaSubStats(BaseModel):
    trades: int = 0
    wins: int = 0
    win_rate_pct: float = 0.0
    net_nat_pnl: float = 0.0
    net_cob_pnl: float = 0.0
    profit_factor: float = 0.0


class VwapThetaBacktestSummary(BaseModel):
    instrument: VwapThetaInstrument = "SPX"
    width_pts: float = 20.0
    delta_tier: VwapThetaDeltaTier = 15
    total_trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    net_nat_pnl: float = 0.0
    net_cob_pnl: float = 0.0
    net_delay1m_pnl: float = 0.0
    profit_factor_nat: float = 0.0
    profit_factor_cob: float = 0.0
    max_dd_nat: float = 0.0
    calmar: float = 0.0
    avg_risk_usd: float = 0.0
    green_years: int = 0
    total_years: int = 0
    t_stat: float = 0.0
    t1_0935: VwapThetaSubStats = Field(default_factory=VwapThetaSubStats)
    t2_1300: VwapThetaSubStats = Field(default_factory=VwapThetaSubStats)
    bull_puts: VwapThetaSubStats = Field(default_factory=VwapThetaSubStats)
    bear_calls: VwapThetaSubStats = Field(default_factory=VwapThetaSubStats)


class VwapThetaBacktestRequest(BaseModel):
    instrument: VwapThetaInstrument = "SPX"
    width_pts: VwapThetaWidth = 20
    delta_tier: VwapThetaDeltaTier = 15
    guardrail_mode: VwapThetaGuardrailMode = "STRICT_SNIPER"
    exit_mode: VwapThetaExitMode = "THESIS_DEATH_STOP"
    tranche_filter: VwapThetaTrancheFilter = "ALL"
    side_filter: VwapThetaSideFilter = "ALL"
    start_date: Optional[str] = None
    end_date: Optional[str] = None


class VwapThetaBacktestResponse(BaseModel):
    instrument: VwapThetaInstrument
    width_pts: VwapThetaWidth
    delta_tier: VwapThetaDeltaTier
    guardrail_mode: VwapThetaGuardrailMode = "STRICT_SNIPER"
    exit_mode: VwapThetaExitMode = "THESIS_DEATH_STOP"
    tranche_filter: VwapThetaTrancheFilter
    side_filter: VwapThetaSideFilter
    start_date: str
    end_date: str
    fee_round_trip_usd: float = 2.60
    summary: VwapThetaBacktestSummary
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    yearly: list[Last30mPeriodPnl] = Field(default_factory=list)
    trades: list[VwapThetaTradeRecord] = Field(default_factory=list)


class VwapThetaSimFrame(BaseModel):
    bar_index: int
    time_cst: str
    spot: float
    vwap: float
    vix: float
    t1_mtm_pnl: float = 0.0
    t2_mtm_pnl: float = 0.0
    total_mtm_pnl: float = 0.0
    event_note: Optional[str] = None


class VwapThetaSimRequest(BaseModel):
    date: str
    instrument: VwapThetaInstrument = "SPX"
    width_pts: VwapThetaWidth = 20
    delta_tier: VwapThetaDeltaTier = 15
    guardrail_mode: VwapThetaGuardrailMode = "STRICT_SNIPER"
    exit_mode: VwapThetaExitMode = "THESIS_DEATH_STOP"


class VwapThetaSimResponse(BaseModel):
    date: str
    instrument: VwapThetaInstrument
    width_pts: VwapThetaWidth
    delta_tier: VwapThetaDeltaTier
    guardrail_mode: VwapThetaGuardrailMode = "STRICT_SNIPER"
    exit_mode: VwapThetaExitMode = "THESIS_DEATH_STOP"
    available_dates: list[str] = Field(default_factory=list)
    open_0830: float = 0.0
    close_1500: float = 0.0
    trades: list[VwapThetaTradeRecord] = Field(default_factory=list)
    frames: list[VwapThetaSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Standalone Long OTM Desk (Pack L-Balanced Level-Conquest 09:00–11:00 CST)
# ---------------------------------------------------------------------------

LongOtmInstrument = Literal["SPX", "XSP"]
LongOtmGuardrailMode = Literal["PACK_L_BALANCED", "STRICT_SNIPER", "UNFILTERED"]
LongOtmSetupFilter = Literal["ALL", "PDH_PDL", "WALL_BREAK", "ORB30"]
LongOtmSideFilter = Literal["ALL", "LONG_CALL", "LONG_PUT"]


class LongOtmConfig(BaseModel):
    instrument: LongOtmInstrument = "SPX"
    guardrail_mode: LongOtmGuardrailMode = "PACK_L_BALANCED"
    enable_calls: bool = True
    enable_puts: bool = True
    enable_pdh_pdl: bool = True
    enable_wall_break: bool = True
    enable_orb30: bool = True
    updated_at: Optional[str] = None


class LongOtmConfigUpdate(BaseModel):
    instrument: Optional[LongOtmInstrument] = None
    guardrail_mode: Optional[LongOtmGuardrailMode] = None
    enable_calls: Optional[bool] = None
    enable_puts: Optional[bool] = None
    enable_pdh_pdl: Optional[bool] = None
    enable_wall_break: Optional[bool] = None
    enable_orb30: Optional[bool] = None


class LongOtmProximityLevel(BaseModel):
    key: str
    label: str
    level: Optional[float] = None
    distance_pts: Optional[float] = None
    conquered: bool = False
    direction: Literal["BULLISH", "BEARISH", "NEUTRAL"] = "NEUTRAL"


class LongOtmCandidate(BaseModel):
    direction: Literal["LONG_CALL", "LONG_PUT"]
    right: Literal["C", "P"]
    setup_type: Literal["PDH_PDL", "WALL_BREAK", "ORB30"]
    setup_label: str
    instrument: LongOtmInstrument
    expiration: str
    spx_strike: float
    display_strike: float
    delta: float
    entry_mid: float
    entry_ask: float
    stop_loss_px: float
    trail_stage1_px: float
    trail_stage2_px: float
    max_risk_usd: float
    conviction_score: int = 0
    signal_reasons: list[str] = Field(default_factory=list)
    order_ticket_text: str
    xsp_order_ticket_text: str


class LongOtmTriggeredTicket(BaseModel):
    session_date: str
    direction: Literal["LONG_CALL", "LONG_PUT"]
    right: Literal["C", "P"]
    setup_type: Literal["PDH_PDL", "WALL_BREAK", "ORB30"]
    setup_label: str
    triggered_at: str
    triggered_time_cst: str
    spot_at_trigger: float
    vix_at_trigger: float
    vix1d_at_trigger: float
    guardrail_mode: LongOtmGuardrailMode = "PACK_L_BALANCED"
    spx_strike: float
    xsp_strike: float
    delta: float
    spx_entry_ask: float
    spx_entry_mid: float
    xsp_entry_ask: float
    stop_loss_px: float
    trail_stage1_px: float
    trail_stage2_px: float
    peak_mid_px: float = 0.0
    active_stop_px: float = 0.0
    stage1_armed: bool = False
    stage2_armed: bool = False
    current_mid_px: Optional[float] = None
    current_mtm_spx_usd: Optional[float] = None
    conviction_score: int = 0
    signal_reasons: list[str] = Field(default_factory=list)
    order_ticket_text: str
    xsp_order_ticket_text: str
    settled: bool = False
    settled_spot: Optional[float] = None
    exit_reason: Optional[str] = None
    exit_time_cst: Optional[str] = None
    exit_bid_spx: Optional[float] = None
    spx_nat_pnl: Optional[float] = None
    spx_mid_pnl: Optional[float] = None
    xsp_nat_pnl: Optional[float] = None


class LongOtmLiveResponse(BaseModel):
    session_date: str
    timestamp: str
    time_cst: str
    state: DeskSimpleState
    state_label: str
    instrument: LongOtmInstrument
    guardrail_mode: LongOtmGuardrailMode = "PACK_L_BALANCED"
    config: LongOtmConfig
    spot: float = 0.0
    vix: float = 0.0
    vix1d: float = 0.0
    net_gex: float = 0.0
    call_wall: Optional[float] = None
    put_wall: Optional[float] = None
    gamma_flip: Optional[float] = None
    expected_move: float = 0.0
    pdh: Optional[float] = None
    pdl: Optional[float] = None
    orb30_high: Optional[float] = None
    orb30_low: Optional[float] = None
    ker15: float = 0.0
    contango_ok: bool = False
    proximity_levels: list[LongOtmProximityLevel] = Field(default_factory=list)
    gates: list[SimpleGateItem] = Field(default_factory=list)
    candidate: Optional[LongOtmCandidate] = None
    triggered: Optional[LongOtmTriggeredTicket] = None
    kill_switch: SimpleKillSwitchStatus
    rationale: str = ""


class LongOtmTradeRecord(BaseModel):
    date: str
    direction: Literal["LONG_CALL", "LONG_PUT"]
    right: Literal["C", "P"]
    setup_type: Literal["PDH_PDL", "WALL_BREAK", "ORB30"]
    setup_label: str
    instrument: LongOtmInstrument
    entry_time_cst: str
    exit_time_cst: str
    exit_reason: str
    spot_entry: float
    spot_exit: float
    strike: float
    entry_price: float
    exit_value: float
    max_risk_usd: float
    natural_pnl: float
    limit_pnl: float
    conviction_score: int = 0
    signal_reasons: list[str] = Field(default_factory=list)
    won: bool
    contract: str


class LongOtmSubStats(BaseModel):
    label: str = ""
    trades: int = 0
    wins: int = 0
    win_rate_pct: float = 0.0
    net_nat_pnl: float = 0.0
    net_cob_pnl: float = 0.0
    profit_factor: float = 0.0


class LongOtmDeskBacktestSummary(BaseModel):
    instrument: LongOtmInstrument = "SPX"
    guardrail_mode: LongOtmGuardrailMode = "PACK_L_BALANCED"
    total_trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: float = 0.0
    net_nat_pnl: float = 0.0
    net_cob_pnl: float = 0.0
    profit_factor_nat: float = 0.0
    profit_factor_cob: float = 0.0
    max_dd_nat: float = 0.0
    calmar: float = 0.0
    avg_risk_usd: float = 0.0
    green_years: int = 0
    total_years: int = 0
    t_stat: float = 0.0
    calls: LongOtmSubStats = Field(default_factory=LongOtmSubStats)
    puts: LongOtmSubStats = Field(default_factory=LongOtmSubStats)
    by_setup: list[LongOtmSubStats] = Field(default_factory=list)
    by_exit: list[LongOtmSubStats] = Field(default_factory=list)


class LongOtmDeskBacktestRequest(BaseModel):
    instrument: LongOtmInstrument = "SPX"
    guardrail_mode: LongOtmGuardrailMode = "PACK_L_BALANCED"
    setup_filter: LongOtmSetupFilter = "ALL"
    side_filter: LongOtmSideFilter = "ALL"
    start_date: Optional[str] = None
    end_date: Optional[str] = None


class LongOtmDeskBacktestResponse(BaseModel):
    instrument: LongOtmInstrument
    guardrail_mode: LongOtmGuardrailMode = "PACK_L_BALANCED"
    setup_filter: LongOtmSetupFilter = "ALL"
    side_filter: LongOtmSideFilter = "ALL"
    start_date: str
    end_date: str
    fee_round_trip_usd: float = 1.30
    summary: LongOtmDeskBacktestSummary
    equity_curve: list[Last30mEquityPoint] = Field(default_factory=list)
    yearly: list[Last30mPeriodPnl] = Field(default_factory=list)
    trades: list[LongOtmTradeRecord] = Field(default_factory=list)


class LongOtmSimFrame(BaseModel):
    bar_index: int
    time_cst: str
    spot: float
    vix: float
    vix1d: float
    option_mid: Optional[float] = None
    mtm_pnl: float = 0.0
    stage1_armed: bool = False
    stage2_armed: bool = False
    event_note: Optional[str] = None


class LongOtmSimRequest(BaseModel):
    date: str
    instrument: LongOtmInstrument = "SPX"
    guardrail_mode: LongOtmGuardrailMode = "PACK_L_BALANCED"


class LongOtmSimResponse(BaseModel):
    date: str
    instrument: LongOtmInstrument
    guardrail_mode: LongOtmGuardrailMode = "PACK_L_BALANCED"
    available_dates: list[str] = Field(default_factory=list)
    pdh: Optional[float] = None
    pdl: Optional[float] = None
    orb30_high: Optional[float] = None
    orb30_low: Optional[float] = None
    call_wall: Optional[float] = None
    put_wall: Optional[float] = None
    trades: list[LongOtmTradeRecord] = Field(default_factory=list)
    frames: list[LongOtmSimFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Decoupled Alpaca Execution Engine Models ($0/mo Basic Tier + ThetaData OPRA)
# ---------------------------------------------------------------------------

ExecutionAccountLane = Literal["5K", "3K"]
ExecutionMode = Literal["OFF", "SHADOW", "PAPER", "LIVE"]
ExecutionPreset = Literal["FIVE_K_CHALLENGE", "THREE_K_CHALLENGE", "CUSTOM"]
ExecutionInstrument = Literal["SPXW", "XSP"]
ExecutionOrderSide = Literal["DEBIT", "CREDIT"]
ExecutionIntentAction = Literal["OPEN", "CLOSE"]
ExecutionOrderRole = Literal["ENTRY", "RESTING_TP", "EXIT"]


class ExecutionDeskRule(BaseModel):
    source_tag: str
    label: str
    enabled: bool = False
    qty: int = Field(default=1, ge=1, le=50)
    instrument_override: Optional[ExecutionInstrument] = None
    require_approval_override: Optional[bool] = None


class ExecutionConfig(BaseModel):
    account_lane: ExecutionAccountLane = "5K"
    mode: ExecutionMode = "OFF"
    preset: ExecutionPreset = "FIVE_K_CHALLENGE"
    default_instrument: ExecutionInstrument = "SPXW"
    default_qty: int = Field(default=1, ge=1, le=50)
    require_approval: bool = False
    email_notifications_enabled: bool = True
    approval_ttl_seconds: int = Field(default=60, ge=15, le=300)
    starting_capital_usd: float = Field(default=5000.0, ge=500.0, le=1000000.0)
    max_deployed_pct: float = Field(default=60.0, ge=10.0, le=100.0)
    max_risk_per_trade_usd: float = Field(default=1600.0, ge=25.0, le=50000.0)
    max_daily_loss_usd: float = Field(default=1200.0, ge=50.0, le=100000.0)
    max_concurrent_positions: int = Field(default=3, ge=1, le=20)
    max_spread_pct: float = Field(default=35.0, ge=2.0, le=100.0)
    max_quote_age_seconds: float = Field(default=15.0, ge=2.0, le=120.0)
    max_leg_quote_age_seconds: float = Field(default=60.0, ge=5.0, le=300.0)
    zero_dte_entry_cutoff_cst: Optional[str] = Field(
        default=None,
        description="Optional hard HH:MM CST cutoff blocking new 0DTE broker entries (e.g. '14:25' if broker enforces 15:30 ET cutoff)",
    )
    resting_tp_enabled: bool = True
    urgent_exit_max_retries: int = Field(default=3, ge=0, le=5)
    walk_step_seconds: float = Field(default=4.0, ge=1.0, le=30.0)
    walk_ttl_seconds: float = Field(default=20.0, ge=4.0, le=120.0)
    max_slippage_pct_of_spread: float = Field(default=100.0, ge=0.0, le=100.0)
    ledger_reset_at: Optional[str] = None
    enabled_desks: list[str] = Field(
        default_factory=lambda: [
            "MIDDAY_BUTTERFLY",
            "LONG_STRANGLE_ME",
            "VERTICAL_DESK",
            "WALL_BREAK",
            "LAST_30_MINS",
            "MID_MORNING_GEX",
        ]
    )
    desk_overrides: dict[str, ExecutionDeskRule] = Field(default_factory=dict)
    updated_at: Optional[str] = None


class ExecutionConfigUpdate(BaseModel):
    mode: Optional[ExecutionMode] = None
    preset: Optional[ExecutionPreset] = None
    default_instrument: Optional[ExecutionInstrument] = None
    default_qty: Optional[int] = Field(default=None, ge=1, le=50)
    require_approval: Optional[bool] = None
    email_notifications_enabled: Optional[bool] = None
    approval_ttl_seconds: Optional[int] = Field(default=None, ge=15, le=300)
    starting_capital_usd: Optional[float] = Field(default=None, ge=500.0, le=1000000.0)
    max_deployed_pct: Optional[float] = Field(default=None, ge=10.0, le=100.0)
    max_risk_per_trade_usd: Optional[float] = Field(default=None, ge=25.0, le=50000.0)
    max_daily_loss_usd: Optional[float] = Field(default=None, ge=50.0, le=100000.0)
    max_concurrent_positions: Optional[int] = Field(default=None, ge=1, le=20)
    max_spread_pct: Optional[float] = Field(default=None, ge=2.0, le=100.0)
    max_quote_age_seconds: Optional[float] = Field(default=None, ge=2.0, le=120.0)
    max_leg_quote_age_seconds: Optional[float] = Field(default=None, ge=5.0, le=300.0)
    zero_dte_entry_cutoff_cst: Optional[str] = None
    resting_tp_enabled: Optional[bool] = None
    urgent_exit_max_retries: Optional[int] = Field(default=None, ge=0, le=5)
    walk_step_seconds: Optional[float] = Field(default=None, ge=1.0, le=30.0)
    walk_ttl_seconds: Optional[float] = Field(default=None, ge=4.0, le=120.0)
    max_slippage_pct_of_spread: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    ledger_reset_at: Optional[str] = None
    enabled_desks: Optional[list[str]] = None
    desk_overrides: Optional[dict[str, ExecutionDeskRule]] = None


class ExecutionLegSpec(BaseModel):
    occ_symbol: str
    root_symbol: str
    expiration: str
    strike: float
    right: Literal["C", "P"]
    side: Literal["buy", "sell"]
    position_intent: Literal["buy_to_open", "sell_to_open", "buy_to_close", "sell_to_close"]
    ratio_qty: int = Field(default=1, ge=1, le=10)
    bid: float = 0.0
    ask: float = 0.0
    mid: float = 0.0
    role: str = ""


class ExecutionIntentRecord(BaseModel):
    intent_id: str
    account_lane: ExecutionAccountLane = "5K"
    session_date: str
    created_at: str
    expires_at: Optional[str] = None
    source_tag: str
    tranche_key: str
    action: ExecutionIntentAction
    mode: ExecutionMode
    instrument: ExecutionInstrument
    order_class: Literal["simple", "mleg"]
    order_side: ExecutionOrderSide
    qty: int = 1
    legs: list[ExecutionLegSpec] = Field(default_factory=list)
    net_mid: float = 0.0
    net_natural: float = 0.0
    initial_limit_price: float = 0.0
    max_risk_usd: float = 0.0
    spread_width_pts: float = 0.0
    quote_age_seconds: Optional[float] = None
    max_leg_quote_age_seconds: Optional[float] = None
    failsafe_stop_price: Optional[float] = None
    failsafe_deadline_utc: Optional[str] = None
    urgent_marketable: bool = False
    verdict: str = "PENDING"
    verdict_detail: str = ""
    headline: str = ""
    structure_id: Optional[str] = None


class ExecutionOrderRecord(BaseModel):
    client_order_id: str
    alpaca_order_id: Optional[str] = None
    account_lane: ExecutionAccountLane = "5K"
    session_date: str = ""
    tranche_key: str = "PRIMARY"
    order_role: ExecutionOrderRole = "ENTRY"
    intent_id: str
    structure_id: Optional[str] = None
    env: Literal["SHADOW", "PAPER", "LIVE"]
    source_tag: str
    action: ExecutionIntentAction
    instrument: ExecutionInstrument
    order_class: Literal["simple", "mleg"]
    order_side: ExecutionOrderSide
    qty: int = 1
    legs: list[ExecutionLegSpec] = Field(default_factory=list)
    initial_mid: float = 0.0
    natural_price: float = 0.0
    current_limit_price: float = 0.0
    max_risk_usd: float = 0.0
    filled_avg_price: Optional[float] = None
    filled_qty: int = 0
    walk_step: int = 0
    retry_round: int = 0
    status: str = "NEW"
    status_detail: str = ""
    created_at: str
    updated_at: str


class ExecutionStructureRecord(BaseModel):
    structure_id: str
    account_lane: ExecutionAccountLane = "5K"
    session_date: str
    env: Literal["SHADOW", "PAPER", "LIVE"]
    source_tag: str
    tranche_key: str
    instrument: ExecutionInstrument
    order_class: Literal["simple", "mleg"]
    order_side: ExecutionOrderSide
    qty: int = 1
    legs: list[ExecutionLegSpec] = Field(default_factory=list)
    entry_order_id: str
    resting_tp_order_id: Optional[str] = None
    resting_tp_alpaca_id: Optional[str] = None
    resting_tp_price: Optional[float] = None
    failsafe_stop_price: Optional[float] = None
    failsafe_deadline_utc: Optional[str] = None
    exit_order_id: Optional[str] = None
    entry_price: float = 0.0
    current_mark: Optional[float] = None
    exit_price: Optional[float] = None
    max_risk_usd: float = 0.0
    unrealized_pnl_usd: float = 0.0
    realized_pnl_usd: Optional[float] = None
    status: Literal["OPEN", "CLOSING", "CLOSED", "CASH_SETTLED"] = "OPEN"
    exit_reason: Optional[str] = None
    opened_at: str
    closed_at: Optional[str] = None


class AlpacaAccountSnapshot(BaseModel):
    env: Literal["PAPER", "LIVE"]
    configured: bool = False
    connected: bool = False
    account_number: Optional[str] = None
    status: Optional[str] = None
    equity: float = 0.0
    cash: float = 0.0
    buying_power: float = 0.0
    options_buying_power: float = 0.0
    options_approved_level: int = 0
    open_broker_positions_count: int = 0
    orphan_broker_symbols: list[str] = Field(default_factory=list)
    ws_connected: bool = False
    error: Optional[str] = None
    fetched_at: Optional[str] = None


class ExecutionStatusResponse(BaseModel):
    account_lane: ExecutionAccountLane = "5K"
    config: ExecutionConfig
    paper_configured: bool = False
    live_configured: bool = False
    active_account: Optional[AlpacaAccountSnapshot] = None
    daily_halt_tripped: bool = False
    daily_halt_reason: Optional[str] = None
    session_date: str
    today_realized_pnl_usd: float = 0.0
    today_unrealized_pnl_usd: float = 0.0
    today_total_pnl_usd: float = 0.0
    challenge_starting_capital_usd: float = 5000.0
    challenge_cumulative_pnl_usd: float = 0.0
    challenge_equity_usd: float = 5000.0
    max_deployed_cap_usd: float = 3000.0
    current_deployed_risk_usd: float = 0.0
    remaining_deployed_cap_usd: float = 3000.0
    last_readiness_check_at: Optional[str] = None
    last_readiness_ok: bool = True
    last_readiness_detail: str = ""
    open_structures: list[ExecutionStructureRecord] = Field(default_factory=list)
    pending_approvals: list[ExecutionIntentRecord] = Field(default_factory=list)
    recent_orders: list[ExecutionOrderRecord] = Field(default_factory=list)
    recent_intents: list[ExecutionIntentRecord] = Field(default_factory=list)
    available_desks: list[ExecutionDeskRule] = Field(default_factory=list)


class ExecutionMultiStatusResponse(BaseModel):
    lanes: dict[ExecutionAccountLane, ExecutionStatusResponse]


class ExecutionFlattenResponse(BaseModel):
    ok: bool = True
    account_lane: Optional[ExecutionAccountLane] = None
    mode_after: ExecutionMode = "OFF"
    cancelled_orders: int = 0
    closed_positions: int = 0
    detail: str = ""







