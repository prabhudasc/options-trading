export type RegimeType = "MEAN_REVERSION" | "TREND_VOLATILE";
export type StrategyType =
  | "BULL_PUT_SPREAD"
  | "BEAR_CALL_SPREAD"
  | "BEAR_PUT_DEBIT"
  | "BULL_CALL_DEBIT"
  | "LONG_CALL"
  | "LONG_PUT"
  | "IRON_CONDOR"
  | "IRON_BUTTERFLY"
  | "LONG_STRANGLE";
export type AlertStrategyMode = "IRON_CONDOR" | "LONG_OTM";
export type LiveStrategyMode = "BOTH" | "IRON_CONDOR" | "LONG_OTM";
export type TicketStatus = "ACTIONABLE" | "BLOCKED" | "MONITORING";
export type TickerSymbol = "SPX" | "SPY";
export type CandleInterval = "1m" | "5m";
export type MockScenario =
  | "AUTO"
  | "MEAN_REVERSION"
  | "TREND_VOLATILE"
  | "OPENING_LOCKOUT"
  | "BLACKOUT";

export interface GexProfilePoint {
  strike: number;
  net_gex: number;
}

export interface GexMetrics {
  net_gex: number;
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
  expected_move: number;
  profile: GexProfilePoint[];
}

export interface TradeTicket {
  strategy: StrategyType;
  expiration: string;
  short_strike: number;
  long_strike: number;
  short_delta: number;
  credit: number;
  max_risk: number;
  take_profit: number;
  stop_loss: number;
  status: TicketStatus;
  conviction_score?: number | null;
  signal_reasons?: string[];
  panic_mode?: boolean;
}

export interface CircuitBreakerState {
  active: boolean;
  reason: string | null;
}

export interface MarketStatePayload {
  timestamp: string;
  ticker: string;
  spot: number;
  vix: number;
  vix1d: number;
  regime: RegimeType;
  gex: GexMetrics;
  active_ticket: TradeTicket | null;
  circuit_breaker: CircuitBreakerState;
}

export interface CandleBar {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
}

export interface TrackedPosition {
  id: number;
  ticker: string;
  strategy: StrategyType;
  expiration: string;
  short_strike: number;
  long_strike: number;
  short_delta: number;
  entry_credit: number;
  max_risk: number;
  take_profit: number;
  stop_loss: number;
  current_mark: number;
  unrealized_pnl: number;
  pnl_pct_of_max: number;
  status: "OPEN" | "CLOSED_TP" | "CLOSED_SL" | "CLOSED_MANUAL";
  opened_at: string;
  closed_at: string | null;
}

export interface AlertEvent {
  id?: number | null;
  timestamp: string;
  ticker: string;
  event_type:
    | "NEW_TICKET"
    | "EXIT_TAKE_PROFIT"
    | "EXIT_STOP_LOSS"
    | "EXIT_TRAILING_STOP"
    | "EXIT_TIME_STOP"
    | "MANUAL_CLOSE";
  strategy: StrategyType;
  title: string;
  message: string;
  details: Record<string, string | number>;
  webhook_sent: boolean;
}

export interface EngineHealth {
  status: string;
  mock_mode: boolean;
  mock_scenario: MockScenario | null;
  tickers: string[];
  ws_clients: number;
  webhooks_configured: boolean;
}

export interface BlackoutWindow {
  name: string;
  start: string;
  end: string;
  enabled: boolean;
}

export interface EngineRiskConfig {
  mock_mode: boolean;
  poll_interval_seconds: number;
  mock_tick_interval_seconds: number;
  tickers: string[];
  spx_spread_width: number;
  spy_spread_width: number;
  target_delta_min: number;
  target_delta_max: number;
  max_spread_liquidity_ratio: number;
  take_profit_pct: number;
  stop_loss_multiplier: number;
  long_otm_default_regime_mode?: BacktestRegimeMode;
  long_otm_delta_min: number;
  long_otm_delta_max: number;
  long_otm_max_mom_atr?: number;
  long_otm_max_twap_em_ratio?: number;
  long_otm_entry_cutoff_et?: string;
  long_otm_take_profit_multiplier: number;
  long_otm_stop_loss_multiplier: number;
  long_otm_trailing_arm_multiplier?: number;
  long_otm_trailing_pullback_pct?: number;
  long_otm_trailing_floor_multiplier?: number;
  opening_lockout_et: string;
  thetadata_configured: boolean;
  discord_configured: boolean;
  telegram_configured: boolean;
  gmail_configured?: boolean;
  gmail_alert_scope?: string;
}

export type SimSpeed = "1x" | "5x" | "15x" | "60x" | "INSTANT";
export type SimStatus = "IDLE" | "LOADING" | "RUNNING" | "PAUSED" | "COMPLETED" | "ERROR";
export type SimControlAction = "play" | "pause" | "reset" | "instant";

export interface SimRunRecord {
  id: number;
  ticker: string;
  sim_date: string;
  interval: CandleInterval;
  status: SimStatus;
  total_bars: number;
  completed_bars: number;
  total_alerts: number;
  tp_hits: number;
  sl_hits: number;
  net_pnl: number;
  error_message: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface SimFramePayload {
  run_id: number;
  status: SimStatus;
  bar_index: number;
  total_bars: number;
  progress_pct: number;
  speed: SimSpeed;
  market_state: MarketStatePayload;
  candle: CandleBar;
  positions: TrackedPosition[];
  alerts: AlertEvent[];
  summary: SimRunRecord;
}

export interface SimRunDetail {
  summary: SimRunRecord;
  positions: TrackedPosition[];
  alerts: AlertEvent[];
  candles: CandleBar[];
  latest_state: MarketStatePayload | null;
}

export type BacktestRegimeMode =
  | "POS_GEX_ONLY"
  | "CALM_CONTANGO_ONLY"
  | "TREND_VOLATILE_ONLY"
  | "SWEET_SPOT_ONLY"
  | "ALL_REGIMES";
export type BacktestExitReason =
  | "TAKE_PROFIT"
  | "STOP_LOSS"
  | "TRAILING_STOP"
  | "TIME_STOP"
  | "EOD_CLOSE"
  | "EXPIRATION";
export type BacktestExecutionMode = "HYBRID" | "PURE_1M";

export interface BacktestIndicatorPoint {
  time: number;
  ema9: number;
  ema21: number;
  twap: number;
}

export interface BacktestSessionLevels {
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
}

export interface LongOtmTradeRow {
  ticker: string;
  strategy: "LONG_CALL" | "LONG_PUT" | "IRON_CONDOR";
  contract: string;
  expiration: string;
  strike: number;
  delta: number;
  ticker_price_at_alert: number;
  entry_price: number;
  exit_price: number;
  profit_loss: number;
  profit_loss_pct: number;
  profit_loss_contract: number;
  estimated_net_pnl_contract?: number | null;
  max_risk_contract?: number | null;
  entry_time_et: string;
  exit_time_et: string;
  exit_reason: BacktestExitReason;
  entry_epoch?: number;
  exit_epoch?: number;
  exit_spot?: number;
  conviction_score?: number | null;
  signal_reasons?: string[];
  panic_mode?: boolean;
  regime?: RegimeType | null;
  sub_regime?: string | null;
  trade_date?: string | null;
}

export interface LongOtmBacktestSummary {
  total_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  tp_hits: number;
  sl_hits: number;
  trailing_stops?: number;
  time_stops?: number;
  eod_closes: number;
  net_pnl: number;
  net_pnl_contract: number;
  estimated_net_pnl_contract?: number | null;
}

export interface LongOtmBacktestResponse {
  ticker: string;
  sim_date: string;
  interval: CandleInterval;
  regime_mode: BacktestRegimeMode;
  execution_mode?: BacktestExecutionMode;
  strategy_mode?: AlertStrategyMode;
  total_bars: number;
  summary: LongOtmBacktestSummary;
  trades: LongOtmTradeRow[];
  candles?: CandleBar[];
  indicators?: BacktestIndicatorPoint[];
  session_levels?: BacktestSessionLevels | null;
}

export interface DailyBacktestRow {
  date: string;
  status: "ok" | "skipped" | "error";
  cached: boolean;
  reason?: string | null;
  total_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  net_pnl: number;
  net_pnl_contract: number;
  estimated_net_pnl_contract?: number | null;
  cumulative_pnl: number;
  cumulative_pnl_contract: number;
  dominant_regime?: string | null;
  dominant_sub_regime?: string | null;
}

export interface RegimeBreakdownRow {
  sub_regime: string;
  regime: string;
  trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  profit_factor: number;
  net_pnl: number;
  net_pnl_contract: number;
}

export interface LongOtmRangeBacktestSummary {
  completed_days: number;
  skipped_days: number;
  error_days: number;
  trading_days_with_trades: number;
  winning_days: number;
  losing_days: number;
  total_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  profit_factor: number;
  expectancy: number;
  max_drawdown: number;
  max_drawdown_contract: number;
  tp_hits: number;
  sl_hits: number;
  trailing_stops: number;
  time_stops: number;
  eod_closes: number;
  net_pnl: number;
  net_pnl_contract: number;
  estimated_net_pnl_contract?: number | null;
}

export type RangeBacktestStreamEvent =
  | {
      type: "start";
      ticker: string;
      start_date: string;
      end_date: string;
      interval: CandleInterval;
      regime_mode: BacktestRegimeMode;
      execution_mode?: BacktestExecutionMode;
      strategy_mode?: AlertStrategyMode;
      total_days: number;
      dates: string[];
    }
  | {
      type: "day";
      index: number;
      total_days: number;
      day: DailyBacktestRow;
      trades: LongOtmTradeRow[];
    }
  | {
      type: "complete";
      summary: LongOtmRangeBacktestSummary;
      regime_breakdown: RegimeBreakdownRow[];
    };

export type LiveAlertStatus = "OPEN" | "CLOSED";
export type LiveFeedMode = "THETADATA_AUTO" | "THETADATA_ON_DEMAND" | "MOCK_STANDBY";
export type LiveAlertExecutionMode = "HYBRID" | "PURE_1M" | "LIVE_5S";

export interface LiveAlertRecord {
  id: number;
  trade_date: string;
  triggered_at: string;
  ticker: string;
  strategy: "LONG_CALL" | "LONG_PUT" | "IRON_CONDOR";
  contract: string;
  expiration: string;
  strike: number;
  delta: number;
  macro_regime: RegimeType;
  sub_regime: string;
  ticker_price_at_alert: number;
  entry_price: number;
  take_profit: number;
  stop_loss: number;
  exit_price: number | null;
  exit_spot: number | null;
  profit_loss: number | null;
  profit_loss_pct: number | null;
  profit_loss_contract: number | null;
  exit_reason: BacktestExitReason | null;
  closed_at: string | null;
  conviction_score: number | null;
  signal_reasons: string[];
  panic_mode: boolean;
  status: LiveAlertStatus;
}

export interface LiveTickerTelemetry {
  ticker: string;
  spot: number;
  vix: number;
  vix1d: number;
  net_gex: number;
  macro_regime: RegimeType;
  sub_regime: string;
  warmup_bars: number;
  warmup_ready: boolean;
  greeks_tier: string | null;
  updated_at: string;
}

export interface LiveSessionStatus {
  active: boolean;
  session_date: string;
  session_window: string;
  current_time_cst: string;
  feed_mode: LiveFeedMode;
  feed_active: boolean;
  execution_mode?: LiveAlertExecutionMode;
  strategy_mode?: LiveStrategyMode;
  monitored_tickers: string[];
  last_poll_at: string | null;
  last_error: string | null;
  tickers: Record<string, LiveTickerTelemetry>;
}

export interface LiveAlertsSummary {
  total_alerts: number;
  open_alerts: number;
  closed_alerts: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  net_pnl: number;
  net_pnl_contract: number;
}

export interface LiveAlertsSnapshotResponse {
  session_date: string;
  available_dates: string[];
  status: LiveSessionStatus;
  summary: LiveAlertsSummary;
  alerts: LiveAlertRecord[];
}

export interface LiveAlertsHistoryDatesResponse {
  available_dates: string[];
  latest_date: string | null;
}

export interface LiveAlertsHistoryResponse {
  session_date: string;
  ticker: string;
  available_dates: string[];
  summary: LiveAlertsSummary;
  alerts: LiveAlertRecord[];
}

export type LiveAlertsWsMessage =
  | {
      type: "snapshot";
      session_date: string;
      available_dates: string[];
      status: LiveSessionStatus;
      alerts: LiveAlertRecord[];
    }
  | {
      type: "alert_created";
      alert: LiveAlertRecord;
      status: LiveSessionStatus;
    }
  | {
      type: "alert_updated";
      alert: LiveAlertRecord;
      status: LiveSessionStatus;
    }
  | {
      type: "status";
      status: LiveSessionStatus;
    };

export type SimLiveAlertSpeed = "1x" | "5x" | "15x" | "60x";
export type SimLiveAlertResolution = "5s" | "15s" | "1m";
export type SimLiveAlertDataSource = "HISTORICAL" | "RECORDED_LIVE";
export type SimLiveAlertControlAction = "play" | "pause" | "reset";
export type SimLiveAlertEventType =
  | "snapshot"
  | "tick"
  | "alert_created"
  | "alert_updated"
  | "completed"
  | "error";

export interface SimLiveAlertSessionInfo {
  session_id: string;
  ticker: string;
  sim_date: string;
  status: SimStatus;
  speed: SimLiveAlertSpeed;
  resolution?: SimLiveAlertResolution;
  strategy_mode?: LiveStrategyMode;
  data_source?: SimLiveAlertDataSource;
  bar_index: number;
  total_bars: number;
  progress_pct: number;
  current_time_cst: string;
}

export interface SimLiveAlertFramePayload {
  session_id: string;
  ticker: string;
  sim_date: string;
  status: SimStatus;
  speed: SimLiveAlertSpeed;
  resolution?: SimLiveAlertResolution;
  strategy_mode?: LiveStrategyMode;
  data_source?: SimLiveAlertDataSource;
  bar_index: number;
  total_bars: number;
  progress_pct: number;
  current_time_cst: string;
  current_timestamp: string;
  event_type: SimLiveAlertEventType;
  changed_alert_id: number | null;
  error_message: string | null;
  telemetry: LiveTickerTelemetry | null;
  summary: LiveAlertsSummary;
  alerts: LiveAlertRecord[];
}

export type GexHistorySource = "RECORDED_LIVE" | "THETADATA_CACHE" | "EMPTY";

export interface GexHistoryPoint {
  time: number;
  time_cst: string;
  spot: number;
  net_gex: number;
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
  expected_move: number;
  vix: number;
  vix1d: number;
  regime: RegimeType;
}

export interface GexHistoryResponse {
  ticker: string;
  date: string;
  source: GexHistorySource;
  available_dates: string[];
  points: GexHistoryPoint[];
}

export type Last30mGateStatus = "PASS" | "FAIL" | "WAIT" | "INFO";
export type Last30mReadinessState =
  | "ACTIONABLE"
  | "READY_BEFORE_WINDOW"
  | "STAND_DOWN"
  | "POST_WINDOW"
  | "NO_DATA";
export type Last30mDataSource = "LIVE_FEED" | "RECORDED_LIVE" | "THETADATA_CACHE" | "EMPTY";
export type Last30mSpreadStrategy = "BEAR_CALL_SPREAD" | "BULL_PUT_SPREAD";

export interface Last30mGateItem {
  key: string;
  label: string;
  status: Last30mGateStatus;
  value: string;
  detail: string;
}

export interface Last30mSpreadCandidate {
  strategy: Last30mSpreadStrategy;
  right: "C" | "P";
  expiration: string;
  short_strike: number;
  long_strike: number;
  wing_width: number;
  short_delta: number;
  short_bid: number;
  short_ask: number;
  short_mid: number;
  long_bid: number;
  long_ask: number;
  long_mid: number;
  credit_mid: number;
  credit_limit: number;
  credit_natural: number;
  net_credit_contract: number;
  max_risk_contract: number;
  return_on_risk_pct: number;
  breakeven: number;
  distance_to_short_pts: number;
  wall_level: number;
  wall_distance_pts: number;
  order_ticket_text: string;
}

export interface Last30mTriggeredAlert {
  alert_id: number;
  session_date: string;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  strategy: Last30mSpreadStrategy;
  spot_at_trigger: number;
  day_open: number;
  day_change_pts: number;
  net_gex: number;
  wall_level: number;
  wall_distance_pts: number;
  primary_10w: Last30mSpreadCandidate;
  alt_5w: Last30mSpreadCandidate | null;
  webhook_dispatched: boolean;
  settled_spot: number | null;
  settled_limit_pnl: number | null;
}

export interface Last30mKillSwitchState {
  status: "ARMED" | "STAND_DOWN";
  window_size: number;
  min_trades_to_trip: number;
  trades_in_window: number;
  rolling_natural_pnl: number;
  rolling_win_rate_pct: number;
  min_pnl_threshold_usd: number;
  min_wr_threshold_pct: number;
  tripped_reason?: string | null;
  tripped_at?: string | null;
  last_trade_date?: string | null;
  updated_at?: string | null;
}

export interface Last30mLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  source: Last30mDataSource;
  readiness: Last30mReadinessState;
  headline: string;
  subheadline: string;
  entry_time_cst: string;
  minutes_to_entry: number | null;
  spot: number;
  day_open: number;
  day_change_pts: number;
  day_change_pct: number;
  net_gex: number;
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
  expected_move: number;
  vix: number;
  vix1d: number;
  is_contango: boolean;
  active_wall_name: "CALL_WALL" | "PUT_WALL" | null;
  active_wall_level: number | null;
  active_wall_distance_pts: number | null;
  active_wall_intact: boolean;
  bias_strategy: Last30mSpreadStrategy | null;
  is_month_end?: boolean;
  rush_15m_pts?: number | null;
  vix_chg_30m?: number | null;
  bc_midday_ret_pct?: number | null;
  vix_ratio?: number | null;
  kill_switch?: Last30mKillSwitchState | null;
  gates: Last30mGateItem[];
  recommendation: Last30mSpreadCandidate | null;
  alt_width_recommendation: Last30mSpreadCandidate | null;
  triggered_alert?: Last30mTriggeredAlert | null;
  webhooks_configured?: boolean;
}

export interface Last30mTradeRecord {
  date: string;
  entry_time_cst: string;
  strategy: Last30mSpreadStrategy;
  right: "C" | "P";
  spot_entry: number;
  settle_spot: number;
  day_change_pts: number;
  net_gex: number;
  wall_level: number;
  wall_distance_pts: number;
  vix: number;
  vix1d: number;
  short_strike: number;
  long_strike: number;
  wing_width: number;
  short_delta: number;
  credit_mid: number;
  credit_limit: number;
  credit_natural: number;
  payout: number;
  limit_pnl: number;
  natural_pnl: number;
  cumulative_limit_pnl: number;
  is_win: boolean;
  max_loss: boolean;
  call_wall_0dte?: number | null;
  put_wall_0dte?: number | null;
  wing_smile_iv_pts?: number | null;
}

export interface Last30mSideStats {
  trades: number;
  wins: number;
  win_rate_pct: number;
  avg_credit_limit: number;
  limit_pnl: number;
  natural_pnl: number;
  profit_factor: number;
  t_stat: number;
}

export interface Last30mPeriodPnl {
  period: string;
  trades: number;
  wins: number;
  limit_pnl: number;
  natural_pnl: number;
}

export interface Last30mEquityPoint {
  date: string;
  daily_limit_pnl: number;
  cumulative_limit_pnl: number;
  cumulative_natural_pnl: number;
  strategy: Last30mSpreadStrategy | null;
  is_win: boolean | null;
}

export interface Last30mBacktestSummary {
  total_days_scanned: number;
  total_trades: number;
  skipped_days: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  avg_credit_limit: number;
  avg_credit_natural: number;
  total_limit_pnl: number;
  total_natural_pnl: number;
  avg_trade_limit_pnl: number;
  profit_factor: number;
  max_drawdown: number;
  t_stat: number;
  sharpe_ratio: number;
  green_months: number;
  total_months: number;
  max_consecutive_losses: number;
  kill_switch_skipped?: number;
  bear_call: Last30mSideStats;
  bull_put: Last30mSideStats;
}

export interface Last30mBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  available_start_date: string | null;
  available_end_date: string | null;
  wing_width: number;
  delta_min: number;
  delta_max: number;
  entry_time_cst: string;
  require_gex_alignment: boolean;
  require_day_direction: boolean;
  require_wall_intact: boolean;
  require_contango: boolean;
  anchor_to_wall: boolean;
  skip_month_end?: boolean;
  require_rush_guard?: boolean;
  require_min_credit?: boolean;
  require_vix_surge_guard?: boolean;
  require_bc_midday_trend?: boolean;
  require_bc_vol_guard?: boolean;
  enforce_kill_switch?: boolean;
  kill_switch?: Last30mKillSwitchState | null;
  summary: Last30mBacktestSummary;
  quarterly: Last30mPeriodPnl[];
  monthly: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: Last30mTradeRecord[];
}

export interface MiddayButterflyCandidate {
  strategy: "IRON_BUTTERFLY";
  expiration: string;
  center_strike: number;
  long_call_strike: number;
  long_put_strike: number;
  wing_width: number;
  short_call_bid: number;
  short_call_ask: number;
  short_call_mid: number;
  short_put_bid: number;
  short_put_ask: number;
  short_put_mid: number;
  long_call_bid: number;
  long_call_ask: number;
  long_call_mid: number;
  long_put_bid: number;
  long_put_ask: number;
  long_put_mid: number;
  credit_mid: number;
  credit_limit: number;
  credit_natural: number;
  net_credit_contract: number;
  max_risk_contract: number;
  reward_to_risk: number;
  lower_breakeven: number;
  upper_breakeven: number;
  profit_zone_pts: number;
  order_ticket_text: string;
}

export interface MiddayButterflyTriggeredAlert {
  alert_id: number;
  session_date: string;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  spot_at_trigger: number;
  net_gex: number;
  vix: number;
  vix1d: number;
  primary_20w: MiddayButterflyCandidate;
  alt_15w: MiddayButterflyCandidate | null;
  webhook_dispatched: boolean;
  settled_spot: number | null;
  settled_limit_pnl: number | null;
}

export interface MiddayButterflyKillSwitchState {
  status: "ARMED" | "STAND_DOWN";
  window_size: number;
  min_trades_to_trip: number;
  trades_in_window: number;
  rolling_limit_pnl: number;
  rolling_win_rate_pct: number;
  min_pnl_threshold_usd: number;
  min_wr_threshold_pct: number;
  tripped_reason: string | null;
  tripped_at: string | null;
  last_trade_date: string | null;
  updated_at: string | null;
}

export interface MiddayButterflyLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  source: Last30mDataSource;
  readiness: Last30mReadinessState;
  headline: string;
  subheadline: string;
  entry_time_cst: string;
  minutes_to_entry: number | null;
  spot: number;
  net_gex: number;
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
  expected_move: number;
  vix: number;
  vix1d: number;
  is_pos_gex: boolean;
  is_contango: boolean;
  is_wednesday?: boolean;
  is_thursday?: boolean;
  is_month_end?: boolean;
  call_wall_0dte?: number | null;
  put_wall_0dte?: number | null;
  net_gex_0dte?: number | null;
  is_inside_0dte_walls?: boolean;
  wing_smile_iv_pts?: number | null;
  is_steep_wing_smile?: boolean;
  morning_range_pct?: number | null;
  pos_in_morning_range?: number | null;
  is_extended_hod_rally?: boolean;
  is_low_vix_hod_creep?: boolean;
  ext_above_50dma_pct?: number | null;
  is_overbought_low_vix?: boolean;
  gates: Last30mGateItem[];
  recommendation: MiddayButterflyCandidate | null;
  alt_width_recommendation: MiddayButterflyCandidate | null;
  triggered_alert?: MiddayButterflyTriggeredAlert | null;
  webhooks_configured?: boolean;
  kill_switch?: MiddayButterflyKillSwitchState | null;
}

export interface MiddayButterflyTradeRecord {
  date: string;
  entry_time_cst: string;
  spot_entry: number;
  settle_spot: number;
  move_pts: number;
  net_gex: number;
  vix: number;
  vix1d: number;
  center_strike: number;
  long_put_strike: number;
  long_call_strike: number;
  wing_width: number;
  credit_mid: number;
  credit_limit: number;
  credit_natural: number;
  max_risk_contract: number;
  payout: number;
  limit_pnl: number;
  natural_pnl: number;
  cumulative_limit_pnl: number;
  is_win: boolean;
  max_loss: boolean;
  call_wall_0dte?: number | null;
  put_wall_0dte?: number | null;
  wing_smile_iv_pts?: number | null;
}

export interface MiddayButterflyBacktestSummary {
  total_days_scanned: number;
  total_trades: number;
  skipped_days: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  avg_credit_limit: number;
  avg_credit_natural: number;
  avg_max_risk_contract: number;
  total_limit_pnl: number;
  total_natural_pnl: number;
  avg_trade_limit_pnl: number;
  profit_factor: number;
  max_drawdown: number;
  t_stat: number;
  sharpe_ratio: number;
  green_months: number;
  total_months: number;
  max_consecutive_losses: number;
  kill_switch_blocked_trades?: number;
  kill_switch_trips?: number;
}

export interface MiddayButterflyBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  available_start_date: string | null;
  available_end_date: string | null;
  wing_width: number;
  entry_time_cst: string;
  require_pos_gex: boolean;
  require_contango: boolean;
  skip_wednesday?: boolean;
  skip_thursday?: boolean;
  skip_month_end?: boolean;
  skip_extended_hod_rally?: boolean;
  require_inside_0dte_walls?: boolean;
  skip_steep_wing_smile?: boolean;
  skip_low_vix_hod_creep?: boolean;
  skip_overbought_low_vix?: boolean;
  enforce_kill_switch?: boolean;
  kill_switch?: MiddayButterflyKillSwitchState | null;
  summary: MiddayButterflyBacktestSummary;
  quarterly: Last30mPeriodPnl[];
  monthly: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: MiddayButterflyTradeRecord[];
}

export interface MiddayButterflySimPositionState {
  status: "OPEN" | "SETTLED";
  entry_time_cst: string;
  entry_spot: number;
  ticket: MiddayButterflyCandidate;
  current_mark_debit: number;
  unrealized_pnl: number;
  unrealized_pnl_pct_of_max: number;
  peak_unrealized_pnl: number;
  trough_unrealized_pnl: number;
  in_profit_zone: boolean;
  dist_to_nearest_be_pts: number;
  settled_spot: number | null;
  settled_payout: number | null;
  settled_limit_pnl: number | null;
  settled_natural_pnl: number | null;
}

export interface MiddayButterflySimFrame {
  bar_index: number;
  time_epoch: number;
  time_cst: string;
  readiness: Last30mReadinessState;
  headline: string;
  subheadline: string;
  minutes_to_entry: number | null;
  spot: number;
  net_gex: number;
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
  expected_move: number;
  vix: number;
  vix1d: number;
  is_pos_gex: boolean;
  is_contango: boolean;
  is_wednesday?: boolean;
  is_thursday?: boolean;
  is_month_end?: boolean;
  call_wall_0dte?: number | null;
  put_wall_0dte?: number | null;
  net_gex_0dte?: number | null;
  is_inside_0dte_walls?: boolean;
  wing_smile_iv_pts?: number | null;
  is_steep_wing_smile?: boolean;
  morning_range_pct?: number | null;
  pos_in_morning_range?: number | null;
  is_extended_hod_rally?: boolean;
  is_low_vix_hod_creep?: boolean;
  ext_above_50dma_pct?: number | null;
  is_overbought_low_vix?: boolean;
  gates: Last30mGateItem[];
  recommendation: MiddayButterflyCandidate | null;
  alt_width_recommendation: MiddayButterflyCandidate | null;
  position: MiddayButterflySimPositionState | null;
}

export interface MiddayButterflySimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  wing_width: number;
  entry_time_cst: string;
  start_time_cst: string;
  require_pos_gex: boolean;
  require_contango: boolean;
  skip_wednesday?: boolean;
  skip_thursday?: boolean;
  skip_month_end?: boolean;
  skip_extended_hod_rally?: boolean;
  require_inside_0dte_walls?: boolean;
  skip_steep_wing_smile?: boolean;
  skip_low_vix_hod_creep?: boolean;
  skip_overbought_low_vix?: boolean;
  total_frames: number;
  entry_frame_index: number | null;
  triggered: boolean;
  settle_spot: number;
  final_limit_pnl: number | null;
  final_natural_pnl: number | null;
  enforce_kill_switch?: boolean;
  kill_switch?: MiddayButterflyKillSwitchState | null;
  frames: MiddayButterflySimFrame[];
}

export type WallBreakDirection = "BEAR_PUT_DEBIT" | "BULL_CALL_DEBIT";
export type WallBreakSideMode = "BOTH" | "PUT_ONLY";

export interface WallBreakCandidate {
  strategy: WallBreakDirection;
  right: "P" | "C";
  expiration: string;
  long_strike: number;
  short_strike: number;
  wing_width: number;
  long_bid: number;
  long_ask: number;
  long_mid: number;
  long_delta: number;
  short_bid: number;
  short_ask: number;
  short_mid: number;
  short_delta: number;
  debit_mid: number;
  debit_limit: number;
  debit_natural: number;
  spread_cost: number;
  debit_pct_of_width: number;
  max_risk_contract: number;
  max_profit_contract: number;
  reward_to_risk: number;
  breakeven: number;
  wall_level: number;
  wall_distance_pts: number;
  passes_liquidity_guard: boolean;
  passes_debit_cap: boolean;
  order_ticket_text: string;
}

export interface WallBreakTriggeredAlert {
  alert_id: number;
  session_date: string;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  direction: WallBreakDirection;
  spot_at_trigger: number;
  wall_level: number;
  net_gex: number;
  vix: number;
  vix1d: number;
  primary_15w: WallBreakCandidate;
  alt_10w: WallBreakCandidate | null;
  webhook_dispatched: boolean;
  settled_spot: number | null;
  settled_limit_pnl: number | null;
}

export interface WallBreakKillSwitchState {
  status: "ARMED" | "STAND_DOWN";
  window_size: number;
  min_trades_to_trip: number;
  trades_in_window: number;
  rolling_natural_pnl: number;
  rolling_win_rate_pct: number;
  min_pnl_threshold_usd: number;
  min_wr_threshold_pct: number;
  tripped_reason: string | null;
  tripped_at: string | null;
  last_trade_date: string | null;
  updated_at: string | null;
}

export interface WallBreakLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  source: Last30mDataSource;
  readiness: Last30mReadinessState;
  headline: string;
  subheadline: string;
  window_start_cst: string;
  window_end_cst: string;
  minutes_to_window: number | null;
  spot: number;
  net_gex: number;
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
  expected_move: number;
  vix: number;
  vix1d: number;
  is_neg_gex: boolean;
  is_contango: boolean;
  wall_broken_side: "PUT_WALL" | "CALL_WALL" | null;
  gates: Last30mGateItem[];
  recommendation: WallBreakCandidate | null;
  alt_width_recommendation: WallBreakCandidate | null;
  triggered_alert?: WallBreakTriggeredAlert | null;
  webhooks_configured?: boolean;
  kill_switch?: WallBreakKillSwitchState | null;
}

export interface WallBreakTradeRecord {
  date: string;
  trigger_time_cst: string;
  fill_time_cst: string;
  strategy: WallBreakDirection;
  right: "P" | "C";
  spot_entry: number;
  settle_spot: number;
  wall_level: number;
  move_in_favor_pts: number;
  net_gex: number;
  vix: number;
  vix1d: number;
  long_strike: number;
  short_strike: number;
  wing_width: number;
  debit_mid: number;
  debit_limit: number;
  debit_natural: number;
  spread_cost: number;
  max_risk_contract: number;
  payout: number;
  limit_pnl: number;
  natural_pnl: number;
  cumulative_limit_pnl: number;
  is_win: boolean;
  is_max_profit: boolean;
}

export interface WallBreakSideStats {
  trades: number;
  wins: number;
  win_rate_pct: number;
  avg_debit_limit: number;
  limit_pnl: number;
  natural_pnl: number;
  profit_factor: number;
  t_stat: number;
}

export interface WallBreakBacktestSummary {
  total_days_scanned: number;
  total_trades: number;
  skipped_days: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  avg_debit_limit: number;
  avg_debit_natural: number;
  avg_max_risk_contract: number;
  total_limit_pnl: number;
  total_natural_pnl: number;
  avg_trade_limit_pnl: number;
  profit_factor: number;
  max_drawdown: number;
  t_stat: number;
  sharpe_ratio: number;
  green_months: number;
  total_months: number;
  max_consecutive_losses: number;
  bear_put: WallBreakSideStats;
  bull_call: WallBreakSideStats;
  kill_switch_blocked_trades?: number;
  kill_switch_trips?: number;
}

export interface WallBreakBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  available_start_date: string | null;
  available_end_date: string | null;
  wing_width: number;
  window_start_cst: string;
  window_end_cst: string;
  side_mode: WallBreakSideMode;
  require_neg_gex: boolean;
  require_contango: boolean;
  require_liquidity_guard: boolean;
  require_sniper_pack?: boolean;
  require_fresh_break: boolean;
  confirm_bars: number;
  fill_delay_minutes: number;
  enforce_kill_switch?: boolean;
  kill_switch?: WallBreakKillSwitchState | null;
  summary: WallBreakBacktestSummary;
  quarterly: Last30mPeriodPnl[];
  monthly: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: WallBreakTradeRecord[];
}

export interface WallBreakSimPositionState {
  status: "OPEN" | "SETTLED";
  trigger_time_cst: string;
  entry_time_cst: string;
  entry_spot: number;
  ticket: WallBreakCandidate;
  current_mark_value: number;
  unrealized_pnl: number;
  unrealized_pnl_pct_of_max: number;
  peak_unrealized_pnl: number;
  trough_unrealized_pnl: number;
  in_profit_zone: boolean;
  dist_to_be_pts: number;
  settled_spot: number | null;
  settled_payout: number | null;
  settled_limit_pnl: number | null;
  settled_natural_pnl: number | null;
}

export interface WallBreakSimFrame {
  bar_index: number;
  time_epoch: number;
  time_cst: string;
  readiness: Last30mReadinessState;
  headline: string;
  subheadline: string;
  minutes_to_window: number | null;
  spot: number;
  net_gex: number;
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
  expected_move: number;
  vix: number;
  vix1d: number;
  is_neg_gex: boolean;
  is_contango: boolean;
  wall_broken_side: "PUT_WALL" | "CALL_WALL" | null;
  gates: Last30mGateItem[];
  recommendation: WallBreakCandidate | null;
  alt_width_recommendation: WallBreakCandidate | null;
  position: WallBreakSimPositionState | null;
}

export interface WallBreakSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  wing_width: number;
  window_start_cst: string;
  window_end_cst: string;
  start_time_cst: string;
  side_mode: WallBreakSideMode;
  require_neg_gex: boolean;
  require_contango: boolean;
  require_liquidity_guard: boolean;
  require_sniper_pack?: boolean;
  require_fresh_break: boolean;
  confirm_bars: number;
  fill_delay_minutes: number;
  total_frames: number;
  entry_frame_index: number | null;
  triggered: boolean;
  settle_spot: number;
  final_limit_pnl: number | null;
  final_natural_pnl: number | null;
  enforce_kill_switch?: boolean;
  kill_switch?: WallBreakKillSwitchState | null;
  frames: WallBreakSimFrame[];
}

export interface Last30mSimPositionState {
  status: "OPEN" | "SETTLED";
  entry_time_cst: string;
  entry_spot: number;
  ticket: Last30mSpreadCandidate;
  current_mark_debit: number;
  unrealized_pnl: number;
  unrealized_pnl_pct_of_max: number;
  peak_unrealized_pnl: number;
  trough_unrealized_pnl: number;
  short_strike_cushion_pts: number;
  in_profit_zone: boolean;
  dist_to_be_pts: number;
  wall_intact_now: boolean;
  settled_spot: number | null;
  settled_payout: number | null;
  settled_limit_pnl: number | null;
  settled_natural_pnl: number | null;
}

export interface Last30mSimFrame {
  bar_index: number;
  time_epoch: number;
  time_cst: string;
  readiness: Last30mReadinessState;
  headline: string;
  subheadline: string;
  minutes_to_entry: number | null;
  spot: number;
  day_open: number;
  day_change_pts: number;
  day_change_pct: number;
  net_gex: number;
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
  expected_move: number;
  vix: number;
  vix1d: number;
  is_contango: boolean;
  active_wall_name: "CALL_WALL" | "PUT_WALL" | null;
  active_wall_level: number;
  active_wall_distance_pts: number;
  active_wall_intact: boolean;
  bias_strategy: Last30mSpreadStrategy | null;
  is_month_end?: boolean;
  rush_15m_pts?: number | null;
  vix_chg_30m?: number | null;
  bc_midday_ret_pct?: number | null;
  vix_ratio?: number | null;
  kill_switch?: Last30mKillSwitchState | null;
  gates: Last30mGateItem[];
  recommendation: Last30mSpreadCandidate | null;
  alt_width_recommendation: Last30mSpreadCandidate | null;
  position: Last30mSimPositionState | null;
}

export interface Last30mSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  wing_width: number;
  delta_min: number;
  delta_max: number;
  entry_time_cst: string;
  start_time_cst: string;
  require_gex_alignment: boolean;
  require_day_direction: boolean;
  require_wall_intact: boolean;
  require_contango: boolean;
  anchor_to_wall: boolean;
  skip_month_end?: boolean;
  require_rush_guard?: boolean;
  require_min_credit?: boolean;
  require_vix_surge_guard?: boolean;
  require_bc_midday_trend?: boolean;
  require_bc_vol_guard?: boolean;
  day_open: number;
  total_frames: number;
  entry_frame_index: number | null;
  triggered: boolean;
  settle_spot: number;
  final_limit_pnl: number | null;
  final_natural_pnl: number | null;
  frames: Last30mSimFrame[];
}

// ==============================================================================
// Gamma-Flip Cross Core Scalp (45Δ, VIX >= 16, -35% SL / Trail +40% / +150% TP / 45m)
// ==============================================================================

export type GammaFlipDirection = "LONG_CALL" | "LONG_PUT";
export type GammaFlipSideMode = "BOTH" | "CALL_ONLY" | "PUT_ONLY";
export type GammaFlipDeltaTier = "45D_OTM" | "60D_ITM" | "30D_OTM";
export type GammaFlipExitReason =
  | "TRAILING_STOP"
  | "TAKE_PROFIT"
  | "STOP_LOSS"
  | "TIME_STOP"
  | "EOD_FLATTEN";

export interface GammaFlipConfig {
  window_start_cst: string;
  window_end_cst: string;
  min_vix: number;
  delta_tier: GammaFlipDeltaTier;
  max_entry_ask: number | null;
  side_mode: GammaFlipSideMode;
  max_spread_pct: number;
  require_vix_gate: boolean;
  require_liquidity_guard: boolean;
  require_fresh_flip: boolean;
  require_strong_close: boolean;
  require_wall_room: boolean;
  skip_fomc?: boolean;
  require_active_open?: boolean;
  require_pos_gex_iv_guard?: boolean;
  require_range_extreme?: boolean;
  require_below_50dma?: boolean;
  auto_alert_enabled: boolean;
}

export interface GammaFlipCandidate {
  strategy: GammaFlipDirection;
  right: "C" | "P";
  expiration: string;
  strike: number;
  delta_tier: GammaFlipDeltaTier;
  bid: number;
  ask: number;
  mid: number;
  limit_entry: number;
  spread_cost: number;
  spread_pct: number;
  delta: number;
  gamma: number;
  iv: number;
  max_risk_contract: number;
  limit_risk_contract: number;
  stop_loss_price: number;
  stop_loss_risk_contract: number;
  trail_arm_price: number;
  trail_floor_price: number;
  take_profit_price: number;
  time_stop_minutes: number;
  breakeven: number;
  gamma_flip_level: number;
  dist_from_gflip_pts: number;
  passes_liquidity_guard: boolean;
  passes_risk_cap: boolean;
  order_ticket_text: string;
}

export interface GammaFlipTriggeredAlert {
  alert_id: number;
  session_date: string;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  direction: GammaFlipDirection;
  spot_at_trigger: number;
  gamma_flip_level: number;
  net_gex: number;
  vix: number;
  ema9: number;
  atr14: number;
  mom5: number;
  primary: GammaFlipCandidate;
  alt_tier: GammaFlipCandidate | null;
  webhook_dispatched: boolean;
  status: "OPEN" | "CLOSED";
  current_bid: number | null;
  peak_bid: number | null;
  trail_armed: boolean;
  active_stop_price: number | null;
  unrealized_pnl: number | null;
  unrealized_roi_pct: number | null;
  minutes_held: number;
  minutes_remaining: number;
  exit_alert_id: number | null;
  exit_time_cst: string | null;
  exit_spot: number | null;
  exit_bid: number | null;
  exit_reason: GammaFlipExitReason | null;
  exit_natural_pnl: number | null;
  exit_limit_pnl: number | null;
  exit_roi_pct: number | null;
  exit_webhook_dispatched: boolean;
}

export interface GammaFlipKillSwitchState {
  status: "ARMED" | "STAND_DOWN";
  window_size: number;
  min_trades_to_trip: number;
  trades_in_window: number;
  rolling_natural_pnl: number;
  rolling_win_rate_pct: number;
  min_pnl_threshold_usd: number;
  min_wr_threshold_pct: number;
  tripped_reason: string | null;
  tripped_at: string | null;
  last_trade_date: string | null;
  updated_at: string | null;
}

export interface GammaFlipLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  source: Last30mDataSource;
  readiness: Last30mReadinessState;
  headline: string;
  subheadline: string;
  window_start_cst: string;
  window_end_cst: string;
  minutes_to_window: number | null;
  min_vix: number;
  delta_tier: GammaFlipDeltaTier;
  max_entry_ask: number | null;
  side_mode: GammaFlipSideMode;
  spot: number;
  prev_close: number;
  net_gex: number;
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
  prev_gamma_flip: number;
  expected_move: number;
  vix: number;
  vix1d: number;
  ema9: number;
  atr14: number;
  mom5: number;
  bar_body: number;
  close_strength: number;
  wall_room_pts: number;
  wall_room_em_ratio: number;
  opening_range_pts?: number;
  opening_range_em_ratio?: number;
  atm_iv_to_vix?: number;
  is_fomc_day?: boolean;
  pos_gex_iv_stood_down?: boolean;
  sma50?: number;
  below_50dma?: boolean;
  prior_crosses_before_window: number;
  dist_to_gflip_pts: number;
  pre_armed: boolean;
  pre_armed_direction: GammaFlipDirection | null;
  warmup_bars: number;
  cross_direction: GammaFlipDirection | null;
  gates: Last30mGateItem[];
  recommendation: GammaFlipCandidate | null;
  alt_tier_recommendation: GammaFlipCandidate | null;
  triggered_alert: GammaFlipTriggeredAlert | null;
  webhooks_configured: boolean;
  auto_alert_enabled: boolean;
  kill_switch?: GammaFlipKillSwitchState | null;
}

export interface GammaFlipTradeRecord {
  date: string;
  trigger_time_cst: string;
  fill_time_cst: string;
  exit_time_cst: string;
  hold_minutes: number;
  strategy: GammaFlipDirection;
  right: "C" | "P";
  spot_entry: number;
  exit_spot: number;
  gamma_flip_level: number;
  move_in_favor_pts: number;
  net_gex: number;
  vix: number;
  ema9: number;
  atr14: number;
  mom5: number;
  strike: number;
  delta: number;
  entry_mid: number;
  entry_limit: number;
  entry_ask: number;
  peak_bid: number;
  exit_bid: number;
  exit_reason: GammaFlipExitReason;
  trail_armed: boolean;
  spread_pct: number;
  max_risk_contract: number;
  stop_loss_risk_contract: number;
  natural_pnl: number;
  limit_pnl: number;
  roi_pct: number;
  equal_1k_pnl: number;
  cumulative_natural_pnl: number;
  cumulative_limit_pnl: number;
  is_win: boolean;
}

export interface GammaFlipSideStats {
  trades: number;
  wins: number;
  win_rate_pct: number;
  avg_entry_ask: number;
  natural_pnl: number;
  limit_pnl: number;
  avg_roi_pct: number;
  profit_factor: number;
  t_stat: number;
}

export interface GammaFlipBacktestSummary {
  total_days_scanned: number;
  total_trades: number;
  skipped_days: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  avg_entry_ask: number;
  median_entry_ask: number;
  avg_entry_limit: number;
  avg_max_risk_contract: number;
  avg_sl_risk_contract: number;
  avg_hold_minutes: number;
  trailing_stops: number;
  take_profits: number;
  stop_losses: number;
  time_stops: number;
  eod_flattens: number;
  total_natural_pnl: number;
  total_limit_pnl: number;
  total_equal_1k_pnl: number;
  avg_trade_natural_pnl: number;
  avg_roi_pct: number;
  profit_factor: number;
  max_drawdown: number;
  t_stat: number;
  sharpe_ratio: number;
  green_months: number;
  total_months: number;
  profitable_years: number;
  total_years: number;
  max_consecutive_losses: number;
  long_call: GammaFlipSideStats;
  long_put: GammaFlipSideStats;
  kill_switch_blocked_trades?: number;
  kill_switch_trips?: number;
}

export interface GammaFlipBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  available_start_date: string | null;
  available_end_date: string | null;
  window_start_cst: string;
  window_end_cst: string;
  min_vix: number;
  delta_tier: GammaFlipDeltaTier;
  max_entry_ask: number | null;
  side_mode: GammaFlipSideMode;
  require_vix_gate: boolean;
  require_liquidity_guard: boolean;
  require_fresh_flip: boolean;
  require_strong_close: boolean;
  require_wall_room: boolean;
  skip_fomc?: boolean;
  require_active_open?: boolean;
  require_pos_gex_iv_guard?: boolean;
  require_range_extreme?: boolean;
  require_below_50dma?: boolean;
  fill_delay_minutes: number;
  enforce_kill_switch?: boolean;
  kill_switch?: GammaFlipKillSwitchState | null;
  summary: GammaFlipBacktestSummary;
  yearly: Last30mPeriodPnl[];
  quarterly: Last30mPeriodPnl[];
  monthly: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: GammaFlipTradeRecord[];
}

export interface GammaFlipSimPositionState {
  status: "OPEN" | "CLOSED";
  trigger_time_cst: string;
  entry_time_cst: string;
  entry_spot: number;
  ticket: GammaFlipCandidate;
  current_mark_bid: number;
  peak_bid: number;
  trail_armed: boolean;
  active_stop_price: number;
  minutes_held: number;
  minutes_remaining: number;
  unrealized_pnl: number;
  unrealized_roi_pct: number;
  peak_unrealized_pnl: number;
  trough_unrealized_pnl: number;
  in_profit_zone: boolean;
  dist_to_be_pts: number;
  exit_time_cst: string | null;
  exit_spot: number | null;
  exit_bid: number | null;
  exit_reason: GammaFlipExitReason | null;
  exit_natural_pnl: number | null;
  exit_limit_pnl: number | null;
}

export interface GammaFlipSimFrame {
  bar_index: number;
  time_epoch: number;
  time_cst: string;
  readiness: Last30mReadinessState;
  headline: string;
  subheadline: string;
  minutes_to_window: number | null;
  spot: number;
  net_gex: number;
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
  expected_move: number;
  vix: number;
  vix1d: number;
  ema9: number;
  atr14: number;
  mom5: number;
  bar_body: number;
  opening_range_pts?: number;
  opening_range_em_ratio?: number;
  atm_iv_to_vix?: number;
  is_fomc_day?: boolean;
  pos_gex_iv_stood_down?: boolean;
  cross_direction: GammaFlipDirection | null;
  gates: Last30mGateItem[];
  recommendation: GammaFlipCandidate | null;
  alt_tier_recommendation: GammaFlipCandidate | null;
  position: GammaFlipSimPositionState | null;
}

export interface GammaFlipSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  window_start_cst: string;
  window_end_cst: string;
  start_time_cst: string;
  min_vix: number;
  delta_tier: GammaFlipDeltaTier;
  max_entry_ask: number | null;
  side_mode: GammaFlipSideMode;
  require_vix_gate: boolean;
  require_liquidity_guard: boolean;
  require_fresh_flip: boolean;
  require_strong_close: boolean;
  require_wall_room: boolean;
  skip_fomc?: boolean;
  require_active_open?: boolean;
  require_pos_gex_iv_guard?: boolean;
  require_range_extreme?: boolean;
  require_below_50dma?: boolean;
  fill_delay_minutes: number;
  total_frames: number;
  entry_frame_index: number | null;
  exit_frame_index: number | null;
  triggered: boolean;
  exit_reason: GammaFlipExitReason | null;
  exit_time_cst: string | null;
  exit_spot: number | null;
  hold_minutes: number | null;
  final_natural_pnl: number | null;
  final_limit_pnl: number | null;
  enforce_kill_switch?: boolean;
  kill_switch?: GammaFlipKillSwitchState | null;
  frames: GammaFlipSimFrame[];
}

// ---------------------------------------------------------------------------
// Consolidated Live Alerts — Multi-Desk Aggregator Types
// ---------------------------------------------------------------------------

export type ConsolidatedStrategyId =
  | "LIVE_ALERTS"
  | "IRON_CONDOR"
  | "GAMMA_FLIP"
  | "MIDDAY_BUTTERFLY"
  | "MIDDAY_DIAGONAL"
  | "BWB_DESK"
  | "NON_ME_STRANGLE"
  | "CALL_CONDOR_PIN"
  | "CALENDAR_DESK"
  | "VERTICAL_DESK"
  | "OPENING_DIP_FADE"
  | "MID_MORNING_GEX"
  | "CONVEX_CALL_1DTE"
  | "GAP_UP_TRAP"
  | "OVERNIGHT_FEAR_DIP"
  | "OPENING_BELL_SCALP"
  | "VWAP_THETA"
  | "WALL_BREAK"
  | "LAST_30_MINS"
  | "POST_MOC"
  | "CROWDED_FLOW"
  | "LAST_5_MINS"
  | "LONG_STRANGLE_ME";

export type ConsolidatedDeskState =
  | "FIRED"
  | "ACTIONABLE"
  | "PRE_ARMED"
  | "WAIT"
  | "STAND_DOWN"
  | "CLOSED"
  | "OFFLINE";

export type ConsolidatedAlertStatus = "OPEN" | "ACTIVE" | "CLOSED" | "SETTLED";
export type ConsolidatedDirection = "BULLISH" | "BEARISH" | "NEUTRAL";
export type ConsolidatedOrderSide = "CREDIT" | "DEBIT";

export interface ConsolidatedOrderLeg {
  action: "BUY" | "SELL";
  option_type: "CALL" | "PUT";
  strike: number;
  role: string;
}

export interface ConsolidatedDeskStatus {
  strategy_id: ConsolidatedStrategyId;
  label: string;
  window_label: string;
  href: string;
  status: ConsolidatedDeskState;
  status_text: string;
  detail: string;
  fired_count: number;
  active_count: number;
}

export interface ConsolidatedAlertItem {
  uid: string;
  strategy_id: ConsolidatedStrategyId;
  strategy_label: string;
  strategy_href: string;
  session_date: string;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  direction: ConsolidatedDirection;
  structure_label: string;
  status: ConsolidatedAlertStatus;
  status_detail: string;
  spot_at_trigger: number;
  headline: string;
  order_ticket_text: string;
  order_side: ConsolidatedOrderSide;
  robinhood_strategy_name: string;
  entry_price_label: string;
  max_risk_label: string;
  exit_rule_label: string;
  exit_price_label: string | null;
  live_pnl: number | null;
  live_pnl_pct: number | null;
  legs: ConsolidatedOrderLeg[];
  context_tags: string[];
}

export interface ConsolidatedLiveAlertsSummary {
  total_fired: number;
  active_count: number;
  closed_count: number;
  realized_or_settled_pnl: number;
  by_strategy: Record<string, number>;
}

export interface ConsolidatedLiveAlertsResponse {
  session_date: string;
  timestamp: string;
  time_cst: string;
  ticker_filter: string;
  spot: number;
  net_gex: number;
  vix: number;
  vix1d: number;
  is_live_feed: boolean;
  desks: ConsolidatedDeskStatus[];
  alerts: ConsolidatedAlertItem[];
  summary: ConsolidatedLiveAlertsSummary;
}

// ---------------------------------------------------------------------------
// Predicted Close Price — Dealer GEX Gravity Estimator Types (14:45–15:00 CST)
// ---------------------------------------------------------------------------

export type PredictedClosePhase = "PRE_WINDOW" | "LIVE_WINDOW" | "SETTLED" | "NO_DATA";
export type PredictedCloseConfidence = "HIGH" | "MEDIUM" | "LOW";
export type PostMocStatus =
  | "WAITING_1449"
  | "WATCHING_SHOCK"
  | "SIGNAL_FIRED"
  | "NO_SHOCK"
  | "SETTLED"
  | "NO_DATA";

export interface PostMocAltSpread {
  label: string;
  otm_cushion_pts: number;
  short_strike: number;
  long_strike: number;
  wing_width: number;
  credit_mid: number;
  credit_limit: number;
  credit_natural: number;
  net_credit_contract: number;
  max_risk_contract: number;
  breakeven: number;
  order_ticket_text: string;
  settled_limit_pnl: number | null;
  settled_natural_pnl: number | null;
  is_win: boolean | null;
}

export interface PostMocSignal {
  status: PostMocStatus;
  session_date: string;
  triggered_time_cst: string | null;
  spot_1449: number | null;
  spot_1451: number | null;
  moc_shock_pts: number | null;
  shock_threshold_pts: number;
  direction: "BULL_PUT_SPREAD" | "BEAR_CALL_SPREAD" | null;
  right: "P" | "C" | null;
  expiration: string | null;
  short_strike: number | null;
  long_strike: number | null;
  wing_width: number;
  credit_mid: number | null;
  credit_limit: number | null;
  credit_natural: number | null;
  net_credit_contract: number | null;
  max_risk_contract: number | null;
  breakeven: number | null;
  catastrophe_sl_debit: number | null;
  catastrophe_sl_note: string | null;
  order_ticket_text: string | null;
  headline: string;
  detail: string;
  settled_spot: number | null;
  settled_limit_pnl: number | null;
  settled_natural_pnl: number | null;
  is_win: boolean | null;
  conservative_otm: PostMocAltSpread | null;
}

export interface PredictedCloseStrikeBar {
  strike: number;
  net_gex: number;
  role: "MAGNET" | "REPELLER" | "NEUTRAL";
}

export interface PredictedCloseMinuteRow {
  time_epoch: number;
  time_cst: string;
  minutes_to_close: number;
  spot: number;
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
  net_gex: number;
  expected_move: number;
  vix: number;
  vix1d: number;
  primary_magnet_strike: number | null;
  primary_magnet_gex: number;
  repeller_strike: number | null;
  repeller_gex: number;
  predicted_close: number;
  predicted_low: number;
  predicted_high: number;
  gex_pull_pts: number;
  confidence: PredictedCloseConfidence;
  actual_close: number | null;
  diff_pts: number | null;
  diff_pct: number | null;
  naive_err_pts: number | null;
  pred_err_pts: number | null;
  beat_spot: boolean | null;
  regime_note: string;
}

export interface PredictedCloseDaySummary {
  rows_count: number;
  first_predicted_close: number | null;
  latest_predicted_close: number | null;
  actual_close: number | null;
  first_diff_pts: number | null;
  first_diff_pct: number | null;
  mean_abs_err_pts: number | null;
  mean_abs_err_pct: number | null;
  naive_mean_abs_err_pts: number | null;
  beat_spot_rate_pct: number | null;
}

export interface PredictedCloseDayResponse {
  ticker: string;
  date: string;
  is_today: boolean;
  source: Last30mDataSource;
  phase: PredictedClosePhase;
  current_time_cst: string;
  minutes_to_window: number | null;
  available_dates: string[];
  preview: PredictedCloseMinuteRow | null;
  post_moc: PostMocSignal | null;
  strike_profile: PredictedCloseStrikeBar[];
  summary: PredictedCloseDaySummary;
  rows: PredictedCloseMinuteRow[];
}

export interface PredictedCloseHistoryRow {
  date: string;
  spot_1445: number;
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
  net_gex: number;
  primary_magnet_strike: number | null;
  predicted_close: number;
  predicted_low: number;
  predicted_high: number;
  actual_close: number;
  diff_pts: number;
  diff_pct: number;
  abs_err_pts: number;
  abs_err_pct: number;
  naive_err_pts: number;
  beat_spot: boolean;
  in_predicted_range: boolean;
  confidence: PredictedCloseConfidence;
}

export interface PredictedCloseHistorySummary {
  total_days: number;
  mean_abs_err_pts: number;
  median_abs_err_pts: number;
  mean_abs_err_pct: number;
  naive_mean_abs_err_pts: number;
  edge_vs_spot_pts: number;
  within_5pts_pct: number;
  within_10pts_pct: number;
  in_range_pct: number;
  beat_spot_pct: number;
  direction_accuracy_pct: number;
  direction_sample_size: number;
}

export interface PredictedCloseHistoryResponse {
  ticker: string;
  range_key: string;
  start_date: string;
  end_date: string;
  summary: PredictedCloseHistorySummary;
  rows: PredictedCloseHistoryRow[];
}

// ---------------------------------------------------------------------------
// Crowded-Flow Fade — OPRA Single-Leg Sweep Exhaustion 10-Wide Credit Spread
// ---------------------------------------------------------------------------

export type CrowdedFlowSideMode = "BOTH" | "BEAR_CALL_ONLY" | "BULL_PUT_ONLY";
export type CrowdedFlowDirection = "BEAR_CALL_SPREAD" | "BULL_PUT_SPREAD";

export interface CrowdedFlowSpreadCandidate {
  label: string;
  direction: CrowdedFlowDirection;
  right: "C" | "P";
  expiration: string;
  otm_distance_pts: number;
  short_strike: number;
  long_strike: number;
  wing_width: number;
  short_bid: number;
  short_ask: number;
  short_mid: number;
  short_delta: number;
  long_bid: number;
  long_ask: number;
  long_mid: number;
  credit_mid: number;
  credit_limit: number;
  credit_natural: number;
  net_credit_contract: number;
  max_risk_contract: number;
  return_on_risk_pct: number;
  breakeven: number;
  distance_to_short_pts: number;
  order_ticket_text: string;
}

export interface CrowdedFlowMinutePoint {
  time_epoch: number;
  time_cst: string;
  spot: number;
  aggr_ofi_1m: number;
  aggr_ofi_15m: number;
  sl_ofi_15m: number;
  kyles_lambda: number;
  amihud: number;
  markout_1m: number;
  atm_net_qi: number;
  sl_contracts: number;
  cob_contracts: number;
}

export interface CrowdedFlowTriggeredAlert {
  alert_id: number;
  session_date: string;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  direction: CrowdedFlowDirection;
  spot_at_trigger: number;
  aggr_ofi_15m: number;
  kyles_lambda: number;
  amihud: number;
  markout_1m: number;
  primary: CrowdedFlowSpreadCandidate;
  conservative_alt: CrowdedFlowSpreadCandidate | null;
  settled_spot: number | null;
  settled_limit_pnl: number | null;
  settled_natural_pnl: number | null;
  alt_settled_limit_pnl: number | null;
  webhook_dispatched: boolean;
}

export interface CrowdedFlowLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  source: Last30mDataSource;
  readiness: Last30mReadinessState;
  headline: string;
  subheadline: string;
  window_start_cst: string;
  window_end_cst: string;
  minutes_to_window: number | null;
  spot: number;
  vix: number;
  vix1d: number;
  aggr_ofi_15m: number;
  ofi_threshold: number;
  kyles_lambda: number;
  amihud: number;
  markout_1m: number;
  atm_net_qi: number;
  atm_mp_edge_abs: number;
  warmup_minutes: number;
  flow_feed_active: boolean;
  last_flow_sync_cst: string | null;
  gates: Last30mGateItem[];
  primary_recommendation: CrowdedFlowSpreadCandidate | null;
  conservative_alt_recommendation: CrowdedFlowSpreadCandidate | null;
  triggered_alert: CrowdedFlowTriggeredAlert | null;
  recent_bars: CrowdedFlowMinutePoint[];
  webhooks_configured: boolean;
}

export interface CrowdedFlowSimPositionState {
  status: "OPEN" | "SETTLED";
  entry_time_cst: string;
  entry_spot: number;
  entry_aggr_ofi_15m: number;
  entry_kyles_lambda: number;
  ticket: CrowdedFlowSpreadCandidate;
  current_mark_debit: number;
  unrealized_pnl: number;
  unrealized_pnl_pct_of_max: number;
  peak_unrealized_pnl: number;
  trough_unrealized_pnl: number;
  in_profit_zone: boolean;
  dist_to_short_pts: number;
  settled_spot: number | null;
  settled_payout: number | null;
  settled_limit_pnl: number | null;
  settled_natural_pnl: number | null;
}

export interface CrowdedFlowSimFrame {
  bar_index: number;
  time_epoch: number;
  time_cst: string;
  readiness: Last30mReadinessState;
  headline: string;
  spot: number;
  vix: number;
  vix1d: number;
  aggr_ofi_1m: number;
  aggr_ofi_15m: number;
  kyles_lambda: number;
  amihud: number;
  markout_1m: number;
  atm_net_qi: number;
  gates: Last30mGateItem[];
  recommendation: CrowdedFlowSpreadCandidate | null;
  conservative_alt: CrowdedFlowSpreadCandidate | null;
  position: CrowdedFlowSimPositionState | null;
}

export interface CrowdedFlowSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  cached_dates: string[];
  all_available_dates: string[];
  ofi_threshold: number;
  otm_distance_pts: number;
  wing_width: number;
  max_kyles_lambda: number | null;
  window_start_cst: string;
  window_end_cst: string;
  side_mode: CrowdedFlowSideMode;
  total_frames: number;
  entry_frame_index: number | null;
  triggered: boolean;
  direction: CrowdedFlowDirection | null;
  final_settle_spot: number | null;
  final_limit_pnl: number | null;
  final_natural_pnl: number | null;
  frames: CrowdedFlowSimFrame[];
}

export interface CrowdedFlowTradeRecord {
  date: string;
  entry_time_cst: string;
  direction: CrowdedFlowDirection;
  right: "C" | "P";
  spot_entry: number;
  settle_spot: number;
  move_pts: number;
  aggr_ofi_15m: number;
  kyles_lambda: number;
  amihud: number;
  markout_1m: number;
  vix: number;
  short_strike: number;
  long_strike: number;
  wing_width: number;
  credit_limit: number;
  credit_natural: number;
  max_risk_contract: number;
  payout: number;
  limit_pnl: number;
  natural_pnl: number;
  cumulative_limit_pnl: number;
  is_win: boolean;
}

export interface CrowdedFlowBacktestSummary {
  total_days_scanned: number;
  total_trades: number;
  skipped_days: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  avg_credit_limit: number;
  avg_credit_natural: number;
  total_limit_pnl: number;
  total_natural_pnl: number;
  avg_trade_limit_pnl: number;
  profit_factor: number;
  profit_factor_natural: number;
  max_drawdown: number;
  t_stat: number;
  green_months: number;
  total_months: number;
  max_consecutive_losses: number;
  placebo_follow_trades: number;
  placebo_follow_win_rate_pct: number;
  placebo_follow_limit_pnl: number;
  bear_call: Last30mSideStats;
  bull_put: Last30mSideStats;
}

export interface CrowdedFlowBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  cached_days_count: number;
  spx_sessions_in_range?: number;
  missing_dates_in_range?: number;
  available_start_date: string | null;
  available_end_date: string | null;
  ofi_threshold: number;
  otm_distance_pts: number;
  wing_width: number;
  max_kyles_lambda: number | null;
  window_start_cst: string;
  window_end_cst: string;
  side_mode: CrowdedFlowSideMode;
  summary: CrowdedFlowBacktestSummary;
  monthly: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: CrowdedFlowTradeRecord[];
}

export interface CrowdedFlowSyncResponse {
  ticker: string;
  synced_dates: string[];
  failed_dates: string[];
  already_cached_count: number;
  total_cached_count: number;
}

export interface PostMocTriggeredAlert {
  alert_id: number;
  session_date: string;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  signal: PostMocSignal;
  webhook_dispatched: boolean;
}

export type Last10mSideMode = "BOTH" | "BULL_PUT_ONLY" | "BEAR_CALL_ONLY";

export interface Last10mKillSwitchState {
  status: "ARMED" | "STAND_DOWN";
  window_size: number;
  min_trades_to_trip: number;
  trades_in_window: number;
  rolling_natural_pnl: number;
  rolling_win_rate_pct: number;
  min_pnl_threshold_usd: number;
  min_wr_threshold_pct: number;
  tripped_reason?: string | null;
  tripped_at?: string | null;
  last_trade_date?: string | null;
  updated_at?: string | null;
}

export interface Last10mLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  source: Last30mDataSource;
  readiness: Last30mReadinessState;
  headline: string;
  subheadline: string;
  minutes_to_trigger: number | null;
  spot: number;
  vix: number;
  vix1d: number;
  is_contango: boolean;
  is_month_end: boolean;
  spot_1449: number | null;
  spot_1450?: number | null;
  spot_1451: number | null;
  day_open?: number | null;
  day_change_pts?: number | null;
  moc_shock_pts: number | null;
  moc_bar_pts?: number | null;
  shock_threshold_pts: number;
  min_moc_bar_pts?: number;
  kill_switch?: Last10mKillSwitchState | null;
  gates: Last30mGateItem[];
  signal: PostMocSignal;
  triggered_alert: PostMocTriggeredAlert | null;
  webhooks_configured: boolean;
}

export interface Last10mSimPositionState {
  status: "OPEN" | "SETTLED";
  entry_time_cst: string;
  entry_spot: number;
  moc_shock_pts: number;
  direction: "BULL_PUT_SPREAD" | "BEAR_CALL_SPREAD";
  right: "P" | "C";
  short_strike: number;
  long_strike: number;
  wing_width: number;
  credit_limit: number;
  credit_natural: number;
  max_risk_contract: number;
  net_credit_contract: number;
  breakeven: number;
  catastrophe_sl_debit: number;
  order_ticket_text: string;
  current_mark_debit: number;
  sl_breached: boolean;
  unrealized_pnl: number;
  unrealized_pnl_pct_of_max: number;
  peak_unrealized_pnl: number;
  trough_unrealized_pnl: number;
  in_profit_zone: boolean;
  dist_to_short_pts: number;
  settled_spot: number | null;
  settled_payout: number | null;
  settled_limit_pnl: number | null;
  settled_natural_pnl: number | null;
}

export interface Last10mSimFrame {
  bar_index: number;
  time_epoch: number;
  time_cst: string;
  readiness: Last30mReadinessState;
  headline: string;
  spot: number;
  vix: number;
  vix1d: number;
  is_contango: boolean;
  spot_1449: number | null;
  live_shock_pts: number | null;
  gates: Last30mGateItem[];
  signal: PostMocSignal | null;
  position: Last10mSimPositionState | null;
}

export interface Last10mSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  wing_width: number;
  shock_threshold_pts: number;
  otm_cushion_pts: number;
  skip_month_end: boolean;
  require_contango: boolean;
  require_counter_day_trend?: boolean;
  min_moc_bar_pts?: number;
  side_mode: Last10mSideMode;
  is_month_end: boolean;
  day_open?: number | null;
  total_frames: number;
  entry_frame_index: number | null;
  triggered: boolean;
  direction: "BULL_PUT_SPREAD" | "BEAR_CALL_SPREAD" | null;
  spot_1449: number | null;
  spot_1451: number | null;
  moc_shock_pts: number | null;
  final_settle_spot: number | null;
  final_limit_pnl: number | null;
  final_natural_pnl: number | null;
  frames: Last10mSimFrame[];
}

export interface Last10mTradeRecord {
  date: string;
  direction: "BULL_PUT_SPREAD" | "BEAR_CALL_SPREAD";
  right: "P" | "C";
  day_open?: number;
  spot_1449: number;
  spot_1450?: number;
  spot_1451: number;
  moc_shock_pts: number;
  moc_bar_pts?: number;
  is_counter_day?: boolean;
  settle_spot: number;
  vix: number;
  vix1d: number;
  is_contango: boolean;
  is_month_end: boolean;
  short_strike: number;
  long_strike: number;
  wing_width: number;
  credit_limit: number;
  credit_natural: number;
  max_risk_contract: number;
  payout: number;
  limit_pnl: number;
  natural_pnl: number;
  cumulative_limit_pnl: number;
  is_win: boolean;
  dquote_reversal: boolean;
  dquote_reversal_time_cst: string | null;
}

export interface Last10mBacktestSummary {
  total_days_scanned: number;
  total_trades: number;
  skipped_days: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  avg_credit_limit: number;
  avg_credit_natural: number;
  total_limit_pnl: number;
  total_natural_pnl: number;
  avg_trade_limit_pnl: number;
  profit_factor: number;
  profit_factor_natural: number;
  max_drawdown: number;
  t_stat: number;
  green_years: number;
  total_years: number;
  green_months: number;
  total_months: number;
  max_consecutive_losses: number;
  kill_switch_skipped?: number;
  bull_put: Last30mSideStats;
  bear_call: Last30mSideStats;
}

export interface Last10mBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  available_start_date: string | null;
  available_end_date: string | null;
  wing_width: number;
  shock_threshold_pts: number;
  otm_cushion_pts: number;
  skip_month_end: boolean;
  require_contango: boolean;
  require_counter_day_trend?: boolean;
  min_moc_bar_pts?: number;
  side_mode: Last10mSideMode;
  enforce_kill_switch?: boolean;
  kill_switch?: Last10mKillSwitchState | null;
  summary: Last10mBacktestSummary;
  yearly: Last30mPeriodPnl[];
  monthly: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: Last10mTradeRecord[];
}

// ---------------------------------------------------------------------------
// Last 5 Mins — 14:56 CST d-Quote Follow Credit Spread Desk Types
// ---------------------------------------------------------------------------

export type Last5mDquoteType = "ACCEL" | "REVERSAL" | "FRESH";
export type Last5mDquoteFilter = "ALL" | "ACCEL" | "REVERSAL" | "FRESH";
export type Last5mTripleConflictMode = "STEP_OUT_10PT" | "SKIP" | "OFF";
export type Last5mSignalStatus =
  | "NO_DATA"
  | "WAITING_1455"
  | "WATCHING_DQUOTE"
  | "NO_SIGNAL"
  | "SIGNAL_FIRED"
  | "SETTLED";

export interface Last5mAltSpread {
  label: string;
  wing_width: number;
  otm_cushion_pts: number;
  short_strike: number;
  long_strike: number;
  right: "P" | "C";
  credit_mid: number;
  credit_limit: number;
  credit_natural: number;
  net_credit_contract: number;
  max_risk_contract: number;
  breakeven: number;
  order_ticket_text: string;
}

export interface Last5mSignal {
  status: Last5mSignalStatus;
  session_date: string;
  triggered_time_cst: string | null;
  headline: string;
  detail: string;
  spot_1449: number | null;
  spot_1454: number | null;
  spot_1456: number | null;
  moc_pre_pts: number | null;
  bar55_pts: number | null;
  bar55_threshold_pts: number;
  dquote_type: Last5mDquoteType | null;
  day_open?: number | null;
  net_gex?: number | null;
  triple_conflict?: boolean;
  stepped_out_10pt?: boolean;
  direction: "BULL_PUT_SPREAD" | "BEAR_CALL_SPREAD" | null;
  right: "P" | "C" | null;
  expiration: string | null;
  short_strike: number | null;
  long_strike: number | null;
  wing_width: number;
  otm_cushion_pts: number;
  credit_mid: number | null;
  credit_limit: number | null;
  credit_natural: number | null;
  net_credit_contract: number | null;
  max_risk_contract: number | null;
  breakeven: number | null;
  catastrophe_sl_debit: number | null;
  order_ticket_text: string | null;
  alt_otm0_spread: Last5mAltSpread | null;
  settled_spot: number | null;
  settled_payout: number | null;
  settled_limit_pnl: number | null;
  settled_natural_pnl: number | null;
}

export interface Last5mTriggeredAlert {
  alert_id: number;
  session_date: string;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  signal: Last5mSignal;
  webhook_dispatched: boolean;
}

export interface Last5mKillSwitchState {
  status: "ARMED" | "STAND_DOWN";
  window_size: number;
  min_trades_to_trip: number;
  trades_in_window: number;
  rolling_natural_pnl: number;
  rolling_win_rate_pct: number;
  min_pnl_threshold_usd: number;
  min_wr_threshold_pct: number;
  tripped_reason?: string | null;
  tripped_at?: string | null;
  last_trade_date?: string | null;
  updated_at?: string | null;
}

export interface Last5mLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  source: Last30mDataSource;
  readiness: Last30mReadinessState;
  headline: string;
  subheadline: string;
  minutes_to_trigger: number | null;
  spot: number;
  vix: number;
  vix1d: number;
  is_contango: boolean;
  is_month_end: boolean;
  spot_1449: number | null;
  spot_1454: number | null;
  spot_1456: number | null;
  moc_pre_pts: number | null;
  bar55_pts: number | null;
  bar55_threshold_pts: number;
  min_credit_limit: number;
  dquote_type: Last5mDquoteType | null;
  day_open?: number | null;
  net_gex?: number | null;
  triple_conflict?: boolean;
  triple_conflict_mode?: Last5mTripleConflictMode;
  kill_switch?: Last5mKillSwitchState | null;
  gates: Last30mGateItem[];
  signal: Last5mSignal;
  triggered_alert: Last5mTriggeredAlert | null;
  webhooks_configured: boolean;
}

export interface Last5mSimPositionState {
  status: "OPEN" | "SETTLED";
  entry_time_cst: string;
  entry_spot: number;
  bar55_pts: number;
  dquote_type: Last5mDquoteType;
  triple_conflict?: boolean;
  stepped_out_10pt?: boolean;
  direction: "BULL_PUT_SPREAD" | "BEAR_CALL_SPREAD";
  right: "P" | "C";
  short_strike: number;
  long_strike: number;
  wing_width: number;
  otm_cushion_pts: number;
  credit_limit: number;
  credit_natural: number;
  max_risk_contract: number;
  net_credit_contract: number;
  breakeven: number;
  catastrophe_sl_debit: number;
  order_ticket_text: string;
  current_mark_debit: number;
  sl_breached: boolean;
  unrealized_pnl: number;
  unrealized_pnl_pct_of_max: number;
  peak_unrealized_pnl: number;
  trough_unrealized_pnl: number;
  in_profit_zone: boolean;
  dist_to_short_pts: number;
  settled_spot: number | null;
  settled_payout: number | null;
  settled_limit_pnl: number | null;
  settled_natural_pnl: number | null;
}

export interface Last5mSimFrame {
  bar_index: number;
  time_epoch: number;
  time_cst: string;
  readiness: Last30mReadinessState;
  headline: string;
  spot: number;
  vix: number;
  vix1d: number;
  is_contango: boolean;
  spot_1449: number | null;
  spot_1454: number | null;
  live_bar55_pts: number | null;
  dquote_type: Last5mDquoteType | null;
  gates: Last30mGateItem[];
  signal: Last5mSignal | null;
  position: Last5mSimPositionState | null;
}

export interface Last5mSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  wing_width: number;
  otm_cushion_pts: number;
  bar55_threshold_pts: number;
  min_credit_limit: number;
  dquote_filter: Last5mDquoteFilter;
  side_mode: Last10mSideMode;
  triple_conflict_mode?: Last5mTripleConflictMode;
  skip_month_end: boolean;
  require_contango: boolean;
  is_month_end: boolean;
  day_open?: number | null;
  net_gex?: number | null;
  triple_conflict?: boolean;
  total_frames: number;
  entry_frame_index: number | null;
  triggered: boolean;
  direction: "BULL_PUT_SPREAD" | "BEAR_CALL_SPREAD" | null;
  dquote_type: Last5mDquoteType | null;
  spot_1449: number | null;
  spot_1454: number | null;
  spot_1456: number | null;
  moc_pre_pts: number | null;
  bar55_pts: number | null;
  final_settle_spot: number | null;
  final_limit_pnl: number | null;
  final_natural_pnl: number | null;
  frames: Last5mSimFrame[];
}

export interface Last5mTradeRecord {
  date: string;
  direction: "BULL_PUT_SPREAD" | "BEAR_CALL_SPREAD";
  right: "P" | "C";
  dquote_type: Last5mDquoteType;
  day_open?: number;
  net_gex?: number;
  triple_conflict?: boolean;
  stepped_out_10pt?: boolean;
  spot_1449: number;
  spot_1454: number;
  spot_1456: number;
  moc_pre_pts: number;
  bar55_pts: number;
  settle_spot: number;
  vix: number;
  vix1d: number;
  is_contango: boolean;
  is_month_end: boolean;
  short_strike: number;
  long_strike: number;
  wing_width: number;
  otm_cushion_pts: number;
  credit_limit: number;
  credit_natural: number;
  max_risk_contract: number;
  payout: number;
  limit_pnl: number;
  natural_pnl: number;
  cumulative_limit_pnl: number;
  is_win: boolean;
}

export interface Last5mBacktestSummary {
  total_days_scanned: number;
  total_trades: number;
  skipped_days: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  avg_credit_limit: number;
  avg_credit_natural: number;
  total_limit_pnl: number;
  total_natural_pnl: number;
  avg_trade_limit_pnl: number;
  profit_factor: number;
  profit_factor_natural: number;
  max_drawdown: number;
  t_stat: number;
  green_years: number;
  total_years: number;
  green_months: number;
  total_months: number;
  max_consecutive_losses: number;
  kill_switch_skipped?: number;
  bull_put: Last30mSideStats;
  bear_call: Last30mSideStats;
  accel: Last30mSideStats;
  reversal: Last30mSideStats;
  fresh: Last30mSideStats;
}

export interface Last5mBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  available_start_date: string | null;
  available_end_date: string | null;
  wing_width: number;
  otm_cushion_pts: number;
  bar55_threshold_pts: number;
  min_credit_limit: number;
  dquote_filter: Last5mDquoteFilter;
  side_mode: Last10mSideMode;
  triple_conflict_mode?: Last5mTripleConflictMode;
  skip_month_end: boolean;
  require_contango: boolean;
  enforce_kill_switch?: boolean;
  kill_switch?: Last5mKillSwitchState | null;
  summary: Last5mBacktestSummary;
  yearly: Last30mPeriodPnl[];
  monthly: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: Last5mTradeRecord[];
}

// ---------------------------------------------------------------------------
// Dedicated Iron Condor Multi-Year Backtest Types
// ---------------------------------------------------------------------------

export type IronCondorTrancheMode = "BOTH" | "MORNING" | "AFTERNOON";
export type IronCondorExitMode = "HOLD_TO_CLOSE" | "TP50_SL2X" | "SPOT_TOUCH_TESTED";
export type IronCondorRegimeFilter = "ALL" | "POS_GEX" | "CONTANGO";

export interface IronCondorKillSwitchState {
  status: "ARMED" | "STAND_DOWN";
  window_size: number;
  min_trades_to_trip: number;
  trades_in_window: number;
  rolling_natural_pnl: number;
  rolling_win_rate_pct: number;
  min_pnl_threshold_usd: number;
  min_wr_threshold_pct: number;
  tripped_reason?: string | null;
  tripped_at?: string | null;
  last_trade_date?: string | null;
  updated_at?: string | null;
}

export interface IronCondorLiveReadiness {
  session_date: string;
  time_cst: string;
  ticker: string;
  spot: number;
  vix: number;
  vix1d: number;
  is_contango: boolean;
  morning_eff_ratio: number;
  vix_change_from_open?: number | null;
  morning_ref_put_short?: number | null;
  morning_ref_call_short?: number | null;
  g3_all_clear: boolean;
  kill_switch?: IronCondorKillSwitchState | null;
  gates: Last30mGateItem[];
}

export interface IronCondorTradeRecord {
  date: string;
  tranche: "MORNING" | "AFTERNOON";
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason: string;
  spot_entry: number;
  settle_spot: number;
  vix: number;
  vix1d: number;
  net_gex: number;
  is_pos_gex: boolean;
  is_contango: boolean;
  eff_ratio?: number;
  min_short_dist_pct?: number;
  put_long_strike: number;
  put_short_strike: number;
  call_short_strike: number;
  call_long_strike: number;
  put_short_delta: number;
  call_short_delta: number;
  wing_width: number;
  credit_limit: number;
  credit_natural: number;
  max_risk_contract: number;
  exit_cost_limit: number;
  exit_cost_natural: number;
  limit_pnl: number;
  natural_pnl: number;
  cumulative_limit_pnl: number;
  is_win: boolean;
}

export interface IronCondorTrancheStats {
  trades: number;
  wins: number;
  win_rate_pct: number;
  avg_credit_limit: number;
  limit_pnl: number;
  natural_pnl: number;
  profit_factor: number;
  t_stat: number;
}

export interface IronCondorBacktestSummary {
  total_days_scanned: number;
  total_trades: number;
  skipped_days: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  avg_credit_limit: number;
  avg_credit_natural: number;
  avg_max_risk_contract: number;
  total_limit_pnl: number;
  total_natural_pnl: number;
  avg_trade_limit_pnl: number;
  profit_factor: number;
  profit_factor_natural: number;
  max_drawdown: number;
  t_stat: number;
  green_years: number;
  total_years: number;
  green_months: number;
  total_months: number;
  max_consecutive_losses: number;
  kill_switch_skipped?: number;
  morning: IronCondorTrancheStats;
  afternoon: IronCondorTrancheStats;
}

export interface IronCondorBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  available_start_date: string | null;
  available_end_date: string | null;
  tranche_mode: IronCondorTrancheMode;
  wing_width: number;
  exit_mode: IronCondorExitMode;
  regime_filter: IronCondorRegimeFilter;
  skip_fomc: boolean;
  skip_thursday: boolean;
  skip_month_end: boolean;
  skip_nfp_morning: boolean;
  max_morning_eff_ratio: number;
  min_short_dist_pct: number;
  afternoon_skip_morning_breach: boolean;
  afternoon_max_vix_chg: number;
  enforce_kill_switch?: boolean;
  kill_switch?: IronCondorKillSwitchState | null;
  summary: IronCondorBacktestSummary;
  yearly: Last30mPeriodPnl[];
  monthly: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: IronCondorTradeRecord[];
}

// ---------------------------------------------------------------------------
// Dedicated Long Strangles (Month-End) Live, Simulated & Historical Types
// ---------------------------------------------------------------------------

export type LongStrangleTranche = "PRIMARY_1030" | "BONUS_1445";
export type LongStrangleTrancheMode = "BOTH" | "PRIMARY_1030" | "BONUS_1445";
export type LongStrangleStructureMode = "STRANGLE_25D" | "STRANGLE_15D" | "STRADDLE";
export type LongStranglePrimaryExitMode = "TP_200_BE" | "TP_200" | "HTC" | "TP_100" | "TR_50_25";
export type LongStrangleBonusExitMode = "HTC" | "TR_50_25" | "TP_100";

export interface LongStrangleSignal {
  tranche: LongStrangleTranche;
  tranche_label: string;
  structure_mode: LongStrangleStructureMode;
  expiration: string;
  entry_time_cst: string;
  spot_at_entry: number;
  call_strike: number;
  put_strike: number;
  call_delta: number;
  put_delta: number;
  call_ask: number;
  call_mid: number;
  call_bid: number;
  put_ask: number;
  put_mid: number;
  put_bid: number;
  debit_natural: number;
  debit_mid: number;
  debit_natural_contract: number;
  debit_mid_contract: number;
  spread_pct: number;
  tp_target_pts: number | null;
  tp_target_contract: number | null;
  be_arm_pts?: number | null;
  be_floor_pts?: number | null;
  be_armed?: boolean;
  be_armed_time_cst?: string | null;
  mfe_pct?: number;
  exit_rule_label: string;
  is_quarter_end: boolean;
  vix: number;
  implied_move_pct: number;
  net_gex_0dte_b?: number | null;
  spot_in_walls?: boolean | null;
  atm_iv_pct?: number | null;
  iv_to_vix?: number | null;
  mtd_ret_pct?: number | null;
  order_ticket: string;
  xsp_reference: string;
  status: "OPEN" | "TP_HIT" | "BE_LOCK" | "CASH_SETTLED";
  current_value_nat: number | null;
  current_value_mid: number | null;
  live_pnl_nat: number | null;
  live_pnl_mid: number | null;
  live_roi_nat_pct: number | null;
  exit_time_cst: string | null;
  exit_reason: string | null;
  settle_spot: number | null;
  settled_pnl_nat: number | null;
  settled_pnl_mid: number | null;
}

export interface LongStrangleTriggeredAlert {
  date: string;
  tranche: LongStrangleTranche;
  fired_at_cst: string;
  fired_at_iso: string;
  signal: LongStrangleSignal;
}

export interface LongStrangleTrancheReadiness {
  tranche: LongStrangleTranche;
  label: string;
  entry_window_cst: string;
  state: Last30mReadinessState;
  state_reason: string;
  eligible_today: boolean;
  is_fired: boolean;
  gates: Last30mGateItem[];
  preview_signal: LongStrangleSignal | null;
  triggered_alert: LongStrangleTriggeredAlert | null;
}

export interface LongStrangleKillSwitchTrancheStatus {
  tranche: LongStrangleTranche;
  tranche_label: string;
  window_size: number;
  trades_in_window: number;
  win_rate_pct: number;
  min_win_rate_pct: number;
  rolling_pnl_usd: number;
  avg_real_imp_ratio: number | null;
  min_real_imp_ratio: number;
  tripped: boolean;
  manually_rearmed: boolean;
  reason: string;
}

export interface LongStrangleKillSwitchStatus {
  any_tripped: boolean;
  live_trades_recorded: number;
  rearm_watermark_iso: string | null;
  tranches: LongStrangleKillSwitchTrancheStatus[];
}

export interface LongStrangleLiveResponse {
  ticker: string;
  timestamp_cst: string;
  session_date: string;
  data_source: Last30mDataSource;
  is_month_end: boolean;
  is_quarter_end: boolean;
  next_month_end_date: string;
  next_month_end_is_quarter_end: boolean;
  days_until_next_month_end: number;
  spot: number;
  vix: number;
  vix1d: number;
  net_gex_0dte_b?: number | null;
  call_wall?: number | null;
  put_wall?: number | null;
  spot_in_walls?: boolean | null;
  mtd_ret_pct?: number | null;
  state: Last30mReadinessState;
  state_reason: string;
  primary_1030: LongStrangleTrancheReadiness;
  bonus_1445: LongStrangleTrancheReadiness;
  triggered_alerts: LongStrangleTriggeredAlert[];
  kill_switch?: LongStrangleKillSwitchStatus | null;
  notes: string[];
}

export interface LongStrangleSimPositionState {
  tranche: LongStrangleTranche;
  tranche_label: string;
  status: "WAITING" | "SKIPPED" | "OPEN" | "TP_HIT" | "BE_LOCK" | "TRAIL_STOP" | "CASH_SETTLED";
  skip_reason: string | null;
  entry_time_cst: string | null;
  call_strike: number | null;
  put_strike: number | null;
  debit_natural: number | null;
  debit_mid: number | null;
  tp_target_pts: number | null;
  be_armed?: boolean;
  be_floor_pts?: number | null;
  current_value_nat: number | null;
  current_value_mid: number | null;
  mtm_pnl_nat: number | null;
  mtm_pnl_mid: number | null;
  mtm_roi_nat_pct: number | null;
  mfe_pct: number | null;
  exit_time_cst: string | null;
  exit_reason: string | null;
  order_ticket: string | null;
}

export interface LongStrangleSimFrame {
  time_cst: string;
  epoch: number;
  spot: number;
  vix: number;
  primary_pos: LongStrangleSimPositionState;
  bonus_pos: LongStrangleSimPositionState;
  combined_pnl_nat: number;
  combined_pnl_mid: number;
}

export interface LongStrangleSimResponse {
  ticker: string;
  date: string;
  is_month_end: boolean;
  is_quarter_end: boolean;
  day_open: number;
  settle_spot: number;
  day_range_pct: number;
  tranche_mode: LongStrangleTrancheMode;
  structure_mode: LongStrangleStructureMode;
  primary_exit_mode: LongStranglePrimaryExitMode;
  primary_skip_fomc?: boolean;
  primary_skip_dec_year_end?: boolean;
  primary_max_am_exhaust_ratio?: number;
  primary_skip_pos_gex_pin?: boolean;
  primary_pos_gex_min_b?: number;
  bonus_exit_mode: LongStrangleBonusExitMode;
  bonus_skip_quarter_end: boolean;
  bonus_skip_fomc: boolean;
  bonus_max_spread_pct: number;
  bonus_max_iv_vix_ratio?: number;
  bonus_skip_neg_gex_up_month?: boolean;
  bonus_up_month_mtd_pct?: number;
  frames: LongStrangleSimFrame[];
  final_primary: LongStrangleSimPositionState;
  final_bonus: LongStrangleSimPositionState;
  combined_final_pnl_nat: number;
  combined_final_pnl_mid: number;
}

export interface LongStrangleTradeRecord {
  date: string;
  tranche: LongStrangleTranche;
  tranche_label: string;
  structure_mode: LongStrangleStructureMode;
  is_quarter_end: boolean;
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason: string;
  spot_at_entry: number;
  settle_spot: number;
  realized_move_pct: number;
  implied_move_pct: number;
  vix: number;
  call_strike: number;
  put_strike: number;
  debit_natural: number;
  debit_mid: number;
  exit_value_natural: number;
  exit_value_mid: number;
  natural_pnl: number;
  mid_pnl: number;
  roi_natural_pct: number;
  mfe_pct: number;
  cumulative_natural_pnl: number;
  is_win: boolean;
  net_gex_0dte_b?: number | null;
  spot_in_walls?: boolean | null;
  iv_to_vix?: number | null;
  mtd_ret_pct?: number | null;
}

export interface LongStrangleTrancheStats {
  trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  avg_debit_natural: number;
  total_natural_pnl: number;
  total_mid_pnl: number;
  roi_natural_pct: number;
  profit_factor_natural: number;
  profit_factor_mid: number;
  max_drawdown_natural: number;
  t_stat_natural: number;
  green_years: number;
  total_years: number;
}

export interface LongStrangleBacktestSummary {
  total_month_end_days: number;
  quarter_end_days: number;
  non_quarter_end_days: number;
  total_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  avg_debit_natural: number;
  avg_debit_mid: number;
  total_natural_pnl: number;
  total_mid_pnl: number;
  roi_natural_pct: number;
  profit_factor_natural: number;
  profit_factor_mid: number;
  max_drawdown_natural: number;
  t_stat_natural: number;
  t_stat_mid: number;
  green_years: number;
  total_years: number;
  max_consecutive_losses: number;
  primary_1030: LongStrangleTrancheStats;
  bonus_1445: LongStrangleTrancheStats;
  quarter_end_stats: LongStrangleTrancheStats;
  non_quarter_end_stats: LongStrangleTrancheStats;
}

export interface LongStrangleBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  available_start_date: string | null;
  available_end_date: string | null;
  tranche_mode: LongStrangleTrancheMode;
  structure_mode: LongStrangleStructureMode;
  primary_exit_mode: LongStranglePrimaryExitMode;
  primary_skip_fomc?: boolean;
  primary_skip_dec_year_end?: boolean;
  primary_max_am_exhaust_ratio?: number;
  primary_skip_pos_gex_pin?: boolean;
  primary_pos_gex_min_b?: number;
  bonus_exit_mode: LongStrangleBonusExitMode;
  bonus_skip_quarter_end: boolean;
  bonus_skip_fomc: boolean;
  bonus_max_spread_pct: number;
  bonus_max_iv_vix_ratio?: number;
  bonus_skip_neg_gex_up_month?: boolean;
  bonus_up_month_mtd_pct?: number;
  summary: LongStrangleBacktestSummary;
  yearly: Last30mPeriodPnl[];
  monthly: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: LongStrangleTradeRecord[];
}

export interface ConsolidatedHistoricalTrade {
  id: string;
  date: string;
  strategy_id: ConsolidatedStrategyId;
  strategy_label: string;
  direction: ConsolidatedDirection;
  order_side: ConsolidatedOrderSide;
  contract: string;
  entry_time_cst: string;
  exit_time_cst: string;
  entry_mins_cst: number;
  exit_mins_cst: number;
  spot_entry: number;
  spot_exit: number;
  entry_price: number;
  exit_value: number;
  max_risk_contract: number;
  limit_pnl: number;
  natural_pnl: number;
  cumulative_limit_pnl: number;
  exit_reason: string;
  is_win: boolean;
  detail_note: string;
}

export interface ConsolidatedStrategyAttribution {
  strategy_id: ConsolidatedStrategyId;
  strategy_label: string;
  trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  limit_pnl: number;
  natural_pnl: number;
  profit_factor: number;
  max_drawdown: number;
  avg_trade_pnl: number;
  avg_max_risk: number;
  share_of_pnl_pct: number;
}

export interface ConsolidatedBacktestSummary {
  total_days_scanned: number;
  active_days: number;
  total_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  total_limit_pnl: number;
  total_natural_pnl: number;
  avg_trade_limit_pnl: number;
  profit_factor: number;
  max_drawdown: number;
  t_stat: number;
  sharpe_ratio: number;
  green_months: number;
  total_months: number;
  max_consecutive_losses: number;
  peak_concurrent_risk: number;
  peak_concurrent_positions: number;
  peak_concurrent_date: string | null;
  peak_concurrent_time_cst: string | null;
  avg_daily_peak_risk: number;
}

export interface ConsolidatedBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  available_start_date: string | null;
  available_end_date: string | null;
  active_strategies: ConsolidatedStrategyId[];
  summary: ConsolidatedBacktestSummary;
  strategy_attribution: ConsolidatedStrategyAttribution[];
  quarterly: Last30mPeriodPnl[];
  monthly: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: ConsolidatedHistoricalTrade[];
}

export interface ConsolidatedSimBar {
  bar_index: number;
  time_epoch: number;
  time_cst: string;
  mins_cst: number;
  spot: number;
  vix: number;
  vix1d: number;
}

export interface ConsolidatedSimDeskSummary {
  strategy_id: ConsolidatedStrategyId;
  strategy_label: string;
  window_cst: string;
  fired_count: number;
  wins: number;
  limit_pnl: number;
  natural_pnl: number;
}

export interface ConsolidatedSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  total_bars: number;
  total_alerts: number;
  wins: number;
  losses: number;
  total_limit_pnl: number;
  total_natural_pnl: number;
  peak_concurrent_risk: number;
  peak_concurrent_positions: number;
  peak_concurrent_time_cst: string | null;
  desk_summaries: ConsolidatedSimDeskSummary[];
  bars: ConsolidatedSimBar[];
  alerts: ConsolidatedHistoricalTrade[];
}

// ---------------------------------------------------------------------------
// Midday Diagonal (0DTE / 1DTE) — SF-2b (Pos GEX) & PT-1b (Neg GEX)
// ---------------------------------------------------------------------------

export type MiddayDiagonalRegime = "SF_2B_POS_GEX" | "PT_1B_NEG_GEX";
export type MiddayDiagonalMode = "BOTH" | "SF_2B_ONLY" | "PT_1B_ONLY";
export type MiddayDiagonalExitReason = "TAKE_PROFIT" | "STOP_LOSS" | "EOD_CLOSE";

export interface MiddayDiagonalCandidate {
  regime: MiddayDiagonalRegime;
  regime_label: string;
  direction: "BULLISH" | "BEARISH" | "NEUTRAL";
  option_type: "CALL" | "PUT";
  short_expiration: string;
  long_expiration: string;
  short_strike: number;
  long_strike: number;
  strike_offset_pts: number;
  short_bid: number;
  short_ask: number;
  short_mid: number;
  short_delta: number;
  long_bid: number;
  long_ask: number;
  long_mid: number;
  long_delta: number;
  debit_mid: number;
  debit_cob: number;
  debit_harsh: number;
  debit_contract: number;
  risk_basis_contract: number;
  tp_pct: number;
  sl_pct: number;
  tp_target_value: number;
  sl_stop_value: number;
  order_ticket_text: string;
}

export interface MiddayDiagonalTriggeredAlert {
  alert_id: number;
  session_date: string;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  spot_at_trigger: number;
  twap_at_trigger: number;
  net_gex: number;
  vix: number;
  vix1d: number;
  dvix_am: number;
  candidate: MiddayDiagonalCandidate;
  webhook_dispatched: boolean;
  exit_time_cst: string | null;
  exit_reason: MiddayDiagonalExitReason | null;
  exit_spot: number | null;
  exit_value_mid: number | null;
  settled_cob_pnl: number | null;
  settled_harsh_pnl: number | null;
}

export interface MiddayDiagonalLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  source: Last30mDataSource;
  readiness: Last30mReadinessState;
  headline: string;
  subheadline: string;
  entry_time_cst: string;
  exit_time_cst: string;
  minutes_to_entry: number | null;
  active_regime: MiddayDiagonalRegime | null;
  spot: number;
  open_price: number;
  twap: number;
  net_gex: number;
  vix: number;
  vix1d: number;
  dvix_am: number;
  is_pos_gex: boolean;
  is_neg_gex: boolean;
  is_above_twap: boolean;
  same_dir_as_open: boolean;
  has_1dte_chain: boolean;
  short_expiration: string | null;
  long_expiration: string | null;
  gates: Last30mGateItem[];
  recommendation: MiddayDiagonalCandidate | null;
  triggered_alert: MiddayDiagonalTriggeredAlert | null;
  webhooks_configured: boolean;
}

export interface MiddayDiagonalTradeRecord {
  date: string;
  regime: MiddayDiagonalRegime;
  regime_label: string;
  option_type: "CALL" | "PUT";
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason: MiddayDiagonalExitReason;
  spot_entry: number;
  spot_exit: number;
  move_pts: number;
  twap_entry: number;
  net_gex: number;
  vix: number;
  vix1d: number;
  dvix_am: number;
  short_expiration: string;
  long_expiration: string;
  short_strike: number;
  long_strike: number;
  debit_mid_contract: number;
  risk_basis_contract: number;
  mid_pnl: number;
  cob_pnl: number;
  harsh_pnl: number;
  roi_cob_pct: number;
  win: boolean;
}

export interface MiddayDiagonalBacktestSummary {
  total_sessions_scanned: number;
  multi_exp_sessions: number;
  total_trades: number;
  sf_trades: number;
  pt_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  total_mid_pnl: number;
  total_cob_pnl: number;
  total_harsh_pnl: number;
  avg_cob_pnl: number;
  avg_debit_contract: number;
  roi_cob_pct: number;
  profit_factor_cob: number;
  profit_factor_harsh: number;
  t_stat_cob: number;
  t_stat_harsh: number;
  max_drawdown_cob: number;
  max_drawdown_harsh: number;
  sf_cob_pnl: number;
  sf_win_rate_pct: number;
  pt_cob_pnl: number;
  pt_win_rate_pct: number;
}

export interface MiddayDiagonalBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  mode: MiddayDiagonalMode;
  entry_time_cst: string;
  exit_time_cst: string;
  available_start_date: string | null;
  available_end_date: string | null;
  summary: MiddayDiagonalBacktestSummary;
  yearly_pnl: Last30mPeriodPnl[];
  monthly_pnl: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: MiddayDiagonalTradeRecord[];
}

export interface MiddayDiagonalSimPositionState {
  status: "NONE" | "OPEN" | "CLOSED";
  regime: MiddayDiagonalRegime | null;
  regime_label: string | null;
  option_type: "CALL" | "PUT" | null;
  short_expiration: string | null;
  long_expiration: string | null;
  short_strike: number | null;
  long_strike: number | null;
  entry_time_cst: string | null;
  exit_time_cst: string | null;
  exit_reason: MiddayDiagonalExitReason | null;
  debit_mid_contract: number;
  risk_basis_contract: number;
  current_value_mid: number;
  tp_target_value: number;
  sl_stop_value: number;
  unrealized_cob_pnl: number;
  realized_cob_pnl: number | null;
  realized_harsh_pnl: number | null;
}

export interface MiddayDiagonalSimFrame {
  bar_index: number;
  timestamp: string;
  time_cst: string;
  open: number;
  high: number;
  low: number;
  close: number;
  twap: number;
  spot: number;
  net_gex: number;
  vix: number;
  vix1d: number;
  dvix_am: number;
  readiness: Last30mReadinessState;
  headline: string;
  active_regime: MiddayDiagonalRegime | null;
  gates: Last30mGateItem[];
  recommendation: MiddayDiagonalCandidate | null;
  position: MiddayDiagonalSimPositionState;
  event_note: string | null;
}

export interface MiddayDiagonalSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  mode: MiddayDiagonalMode;
  entry_time_cst: string;
  exit_time_cst: string;
  total_bars: number;
  entry_bar_index: number | null;
  exit_bar_index: number | null;
  final_position: MiddayDiagonalSimPositionState;
  frames: MiddayDiagonalSimFrame[];
}

// ---------------------------------------------------------------------------
// Broken-Wing Butterfly (BWB) Desk B-OPT-HOLD (09:00 / 12:00 / 13:00 CST)
// ---------------------------------------------------------------------------

export type BwbTrancheId = "B1_0900_PUT_BWB" | "B2_1200_PUT_BWB_25D" | "B3_1300_CALL_BWB";
export type BwbTrancheMode = "ALL" | "B1_ONLY" | "B2_ONLY" | "B3_ONLY";

export interface BwbCandidate {
  tranche: BwbTrancheId;
  tranche_label: string;
  entry_time_cst: string;
  option_type: "CALL" | "PUT";
  direction: "BULLISH" | "BEARISH" | "NEUTRAL";
  expiration: string;
  long_inner_strike: number;
  short_center_strike: number;
  long_outer_strike: number;
  inner_width: number;
  outer_width: number;
  long_inner_mid: number;
  short_center_mid: number;
  long_outer_mid: number;
  net_debit_mid: number;
  net_debit_cob: number;
  max_risk_contract: number;
  max_reward_contract: number;
  zero_risk_side: "UPSIDE" | "DOWNSIDE" | "NONE";
  order_ticket_text: string;
}

export interface BwbTriggeredAlert {
  alert_id: number;
  session_date: string;
  tranche: BwbTrancheId;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  spot_at_trigger: number;
  vix: number;
  vix1d: number;
  dvix_am: number;
  put_skew_slope: number;
  smile_bfly: number;
  rv_intra: number;
  candidate: BwbCandidate;
  webhook_dispatched: boolean;
  settled_spot: number | null;
  settled_cob_pnl: number | null;
  settled_harsh_pnl: number | null;
}

export interface BwbTrancheReadiness {
  tranche: BwbTrancheId;
  tranche_label: string;
  entry_time_cst: string;
  readiness: Last30mReadinessState;
  headline: string;
  minutes_to_entry: number | null;
  is_shadow_only?: boolean;
  gates: Last30mGateItem[];
  recommendation: BwbCandidate | null;
  triggered_alert: BwbTriggeredAlert | null;
}

export interface BwbLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  source: Last30mDataSource;
  overall_readiness: Last30mReadinessState;
  headline: string;
  spot: number;
  open_price: number;
  vix: number;
  vix1d: number;
  dvix_am: number;
  iv_atm: number;
  put_skew_slope: number;
  smile_bfly: number;
  rv_intra: number;
  net_gex: number;
  tranches: BwbTrancheReadiness[];
  triggered_alerts: BwbTriggeredAlert[];
  webhooks_configured: boolean;
}

export interface BwbTradeRecord {
  date: string;
  tranche: BwbTrancheId;
  tranche_label: string;
  entry_time_cst: string;
  option_type: "CALL" | "PUT";
  spot_entry: number;
  settle_spot: number;
  move_pts: number;
  vix: number;
  dvix_am: number;
  put_skew_slope: number;
  smile_bfly: number;
  rv_intra: number;
  long_inner_strike: number;
  short_center_strike: number;
  long_outer_strike: number;
  net_debit_usd: number;
  max_risk_contract: number;
  max_reward_contract: number;
  mid_pnl: number;
  cob_pnl: number;
  harsh_pnl: number;
  roi_cob_pct: number;
  win: boolean;
}

export interface BwbBacktestSummary {
  total_sessions_scanned: number;
  total_trades: number;
  b1_trades: number;
  b2_trades: number;
  b3_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  total_mid_pnl: number;
  total_cob_pnl: number;
  total_harsh_pnl: number;
  avg_cob_pnl: number;
  avg_max_risk: number;
  roi_cob_pct: number;
  profit_factor_cob: number;
  profit_factor_harsh: number;
  t_stat_cob: number;
  t_stat_harsh: number;
  max_drawdown_cob: number;
  max_drawdown_harsh: number;
  b1_cob_pnl: number;
  b1_win_rate_pct: number;
  b2_cob_pnl: number;
  b2_win_rate_pct: number;
  b3_cob_pnl: number;
  b3_win_rate_pct: number;
}

export interface BwbBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  tranche_mode: BwbTrancheMode;
  available_start_date: string | null;
  available_end_date: string | null;
  summary: BwbBacktestSummary;
  yearly_pnl: Last30mPeriodPnl[];
  monthly_pnl: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: BwbTradeRecord[];
}

export interface BwbSimPosition {
  tranche: BwbTrancheId;
  tranche_label: string;
  status: "OPEN" | "SETTLED";
  option_type: "CALL" | "PUT";
  entry_time_cst: string;
  long_inner_strike: number;
  short_center_strike: number;
  long_outer_strike: number;
  net_debit_usd: number;
  max_risk_contract: number;
  current_value_usd: number;
  unrealized_cob_pnl: number;
  settled_cob_pnl: number | null;
  settled_harsh_pnl: number | null;
}

export interface BwbSimFrame {
  bar_index: number;
  timestamp: string;
  time_cst: string;
  spot: number;
  vix: number;
  dvix_am: number;
  put_skew_slope: number;
  smile_bfly: number;
  rv_intra: number;
  positions: BwbSimPosition[];
  event_note: string | null;
}

export interface BwbSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  tranche_mode: BwbTrancheMode;
  total_bars: number;
  settle_spot: number;
  total_settled_cob_pnl: number;
  total_settled_harsh_pnl: number;
  final_positions: BwbSimPosition[];
  frames: BwbSimFrame[];
}

// ---------------------------------------------------------------------------
// Non-Month-End Long Strangles (Sniper Retail-Cap & Sniper Apex)
// ---------------------------------------------------------------------------

export type NonMeStranglePreset = "RETAIL_CAP" | "APEX";
export type NonMeStrangleTrancheId = "E1_0900_PW_BREAK" | "E2_1430_TERM_DISC";
export type NonMeStrangleTrancheMode = "ALL" | "E1_0900_PW_BREAK" | "E2_1430_TERM_DISC";
export type NonMeStrangleE2Structure = "STRANGLE_30D" | "STRANGLE_35D" | "STRADDLE_ATM";

export interface NonMeStrangleCandidate {
  tranche: NonMeStrangleTrancheId;
  tranche_label: string;
  preset: NonMeStranglePreset;
  structure_label: string;
  put_strike: number;
  call_strike: number;
  put_ask: number;
  call_ask: number;
  put_mid: number;
  call_mid: number;
  debit_nat_usd: number;
  debit_cob_usd: number;
  spread_pct: number;
  exit_rule_label: string;
  order_ticket_text: string;
}

export interface NonMeStrangleTriggeredAlert {
  alert_id: number;
  session_date: string;
  tranche: NonMeStrangleTrancheId;
  preset: NonMeStranglePreset;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  spot_at_trigger: number;
  vix: number;
  hv5: number;
  hv20: number;
  hv5_hv20_ratio: number;
  put_wall: number;
  iv_atm: number;
  iv_1dte: number;
  term_slope: number;
  pre30m_range_pts: number;
  candidate: NonMeStrangleCandidate;
  webhook_dispatched: boolean;
  exit_reason: string | null;
  exit_time_cst: string | null;
  settled_spot: number | null;
  settled_nat_pnl: number | null;
  settled_cob_pnl: number | null;
}

export interface NonMeStrangleTrancheReadiness {
  tranche: NonMeStrangleTrancheId;
  tranche_label: string;
  entry_time_cst: string;
  readiness: Last30mReadinessState;
  headline: string;
  minutes_to_entry: number | null;
  is_shadow_only?: boolean;
  gates: Last30mGateItem[];
  recommendation: NonMeStrangleCandidate | null;
  triggered_alert: NonMeStrangleTriggeredAlert | null;
}

export interface NonMeStrangleKillSwitchTrancheStatus {
  tranche: NonMeStrangleTrancheId;
  tranche_label: string;
  status: "ARMED" | "STAND_DOWN";
  window_size: number;
  min_trades_to_trip: number;
  trades_in_window: number;
  rolling_nat_pnl: number;
  rolling_win_rate_pct: number;
  min_pnl_threshold_usd: number;
  min_wr_threshold_pct: number;
  tripped_reason: string | null;
  tripped_at: string | null;
  last_trade_date: string | null;
}

export interface NonMeStrangleKillSwitchState {
  preset: NonMeStranglePreset;
  overall_status: "ARMED" | "PARTIAL_STAND_DOWN" | "STAND_DOWN";
  window_size: number;
  min_trades_to_trip: number;
  tranches: NonMeStrangleKillSwitchTrancheStatus[];
  updated_at: string | null;
}

export interface NonMeStrangleLiveResponse {
  ticker: string;
  preset: NonMeStranglePreset;
  timestamp: string;
  time_cst: string;
  session_date: string;
  source: Last30mDataSource;
  overall_readiness: Last30mReadinessState;
  headline: string;
  is_month_end: boolean;
  is_fomc: boolean;
  spot: number;
  open_price: number;
  vix: number;
  hv5: number;
  hv20: number;
  hv5_hv20_ratio: number;
  put_wall: number;
  call_wall: number;
  net_gex: number;
  iv_atm: number;
  iv_1dte: number;
  term_slope: number;
  pre30m_range_pts: number;
  tranches: NonMeStrangleTrancheReadiness[];
  triggered_alerts: NonMeStrangleTriggeredAlert[];
  webhooks_configured: boolean;
  kill_switch?: NonMeStrangleKillSwitchState | null;
}

export interface NonMeStrangleTradeRecord {
  date: string;
  tranche: NonMeStrangleTrancheId;
  tranche_label: string;
  preset: NonMeStranglePreset;
  structure_label: string;
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason: string;
  spot_entry: number;
  settle_spot: number;
  move_pts: number;
  vix: number;
  hv5_hv20_ratio: number;
  put_wall: number;
  iv_atm: number;
  term_slope: number;
  pre30m_range_pts: number;
  put_strike: number;
  call_strike: number;
  debit_nat_usd: number;
  debit_cob_usd: number;
  nat_pnl: number;
  cob_pnl: number;
  roi_nat_pct: number;
  mfe_nat_pct: number;
  win: boolean;
}

export interface NonMeStrangleBacktestSummary {
  total_sessions_scanned: number;
  total_trades: number;
  e1_trades: number;
  e2_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  total_nat_pnl: number;
  total_cob_pnl: number;
  avg_nat_pnl: number;
  avg_debit_nat: number;
  max_debit_nat: number;
  roi_nat_pct: number;
  profit_factor_nat: number;
  profit_factor_cob: number;
  t_stat_nat: number;
  t_stat_cob: number;
  max_drawdown_nat: number;
  max_drawdown_cob: number;
  max_losing_streak: number;
  green_months: number;
  total_months: number;
  e1_nat_pnl: number;
  e1_win_rate_pct: number;
  e2_nat_pnl: number;
  e2_win_rate_pct: number;
  kill_switch_blocked_trades?: number;
  kill_switch_trips?: number;
}

export interface NonMeStrangleBacktestResponse {
  ticker: string;
  preset: NonMeStranglePreset;
  start_date: string;
  end_date: string;
  tranche_mode: NonMeStrangleTrancheMode;
  available_start_date: string | null;
  available_end_date: string | null;
  enforce_kill_switch?: boolean;
  kill_switch?: NonMeStrangleKillSwitchState | null;
  summary: NonMeStrangleBacktestSummary;
  yearly_pnl: Last30mPeriodPnl[];
  monthly_pnl: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: NonMeStrangleTradeRecord[];
}

export interface NonMeStrangleSimPosition {
  tranche: NonMeStrangleTrancheId;
  tranche_label: string;
  structure_label: string;
  status: "OPEN" | "CLOSED" | "SETTLED";
  entry_time_cst: string;
  exit_time_cst: string | null;
  exit_reason: string | null;
  put_strike: number;
  call_strike: number;
  debit_nat_usd: number;
  current_value_usd: number;
  unrealized_nat_pnl: number;
  be_ratchet_armed: boolean;
  settled_nat_pnl: number | null;
  settled_cob_pnl: number | null;
}

export interface NonMeStrangleSimFrame {
  bar_index: number;
  timestamp: string;
  time_cst: string;
  spot: number;
  vix: number;
  put_wall: number;
  iv_atm: number;
  term_slope: number;
  pre30m_range_pts: number;
  positions: NonMeStrangleSimPosition[];
  event_note: string | null;
}

export interface NonMeStrangleSimResponse {
  ticker: string;
  date: string;
  preset: NonMeStranglePreset;
  source: Last30mDataSource;
  available_dates: string[];
  tranche_mode: NonMeStrangleTrancheMode;
  is_month_end: boolean;
  is_fomc: boolean;
  hv5: number;
  hv20: number;
  hv5_hv20_ratio: number;
  total_bars: number;
  settle_spot: number;
  total_settled_nat_pnl: number;
  total_settled_cob_pnl: number;
  enforce_kill_switch?: boolean;
  kill_switch?: NonMeStrangleKillSwitchState | null;
  final_positions: NonMeStrangleSimPosition[];
  frames: NonMeStrangleSimFrame[];
}

// ---------------------------------------------------------------------------
// Call Condor Pin Desk (3-Tranche Cash-Settled All-Call Condor: C2 / C3 / C1)
// ---------------------------------------------------------------------------

export type CallCondorTrancheId = "C2_1100_VOL_COMP" | "C3_1300_FLAT_SMILE" | "C1_1430_TERM_SPIKE";
export type CallCondorTrancheMode = "ALL" | CallCondorTrancheId;

export interface CallCondorCandidate {
  tranche: CallCondorTrancheId;
  tranche_label: string;
  k1_long_low: number;
  k2_short_low: number;
  k3_short_high: number;
  k4_long_high: number;
  debit_mid_usd: number;
  debit_cob_usd: number;
  debit_harsh_usd: number;
  max_risk_contract: number;
  max_reward_contract: number;
  order_ticket_text: string;
}

export interface CallCondorTriggeredAlert {
  alert_id: number;
  session_date: string;
  tranche: CallCondorTrancheId;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  spot_at_trigger: number;
  vix: number;
  hv5_hv20_ratio: number;
  skew_25d: number;
  smile_bfly: number;
  term_slope: number;
  pre30m_range_pts: number;
  candidate: CallCondorCandidate;
  webhook_dispatched: boolean;
  settled_spot: number | null;
  settled_cob_pnl: number | null;
  settled_harsh_pnl: number | null;
}

export interface CallCondorTrancheReadiness {
  tranche: CallCondorTrancheId;
  tranche_label: string;
  entry_time_cst: string;
  readiness: Last30mReadinessState;
  headline: string;
  minutes_to_entry: number | null;
  is_shadow_only?: boolean;
  gates: Last30mGateItem[];
  recommendation: CallCondorCandidate | null;
  triggered_alert: CallCondorTriggeredAlert | null;
}

export interface CallCondorLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  source: Last30mDataSource;
  overall_readiness: Last30mReadinessState;
  headline: string;
  spot: number;
  vix: number;
  hv5: number;
  hv20: number;
  hv5_hv20_ratio: number;
  iv_atm: number;
  iv_1dte: number;
  term_slope: number;
  skew_25d: number;
  smile_bfly: number;
  pre30m_range_pts: number;
  tranches: CallCondorTrancheReadiness[];
  triggered_alerts: CallCondorTriggeredAlert[];
  webhooks_configured: boolean;
}

export interface CallCondorTradeRecord {
  date: string;
  tranche: CallCondorTrancheId;
  tranche_label: string;
  entry_time_cst: string;
  spot_entry: number;
  settle_spot: number;
  move_pts: number;
  vix: number;
  hv5_hv20_ratio: number;
  skew_25d: number;
  smile_bfly: number;
  term_slope: number;
  pre30m_range_pts: number;
  k1_long_low: number;
  k2_short_low: number;
  k3_short_high: number;
  k4_long_high: number;
  debit_mid_usd: number;
  max_risk_contract: number;
  max_reward_contract: number;
  cob_pnl: number;
  harsh_pnl: number;
  roi_cob_pct: number;
  win: boolean;
}

export interface CallCondorBacktestSummary {
  total_sessions_scanned: number;
  total_trades: number;
  c2_trades: number;
  c3_trades: number;
  c1_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  total_cob_pnl: number;
  total_harsh_pnl: number;
  avg_cob_pnl: number;
  avg_max_risk: number;
  roi_cob_pct: number;
  profit_factor_cob: number;
  profit_factor_harsh: number;
  t_stat_cob: number;
  t_stat_harsh: number;
  max_drawdown_cob: number;
  max_drawdown_harsh: number;
  max_losing_streak: number;
  green_months: number;
  total_months: number;
  c2_cob_pnl: number;
  c2_win_rate_pct: number;
  c3_cob_pnl: number;
  c3_win_rate_pct: number;
  c1_cob_pnl: number;
  c1_win_rate_pct: number;
}

export interface CallCondorBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  tranche_mode: CallCondorTrancheMode;
  available_start_date: string | null;
  available_end_date: string | null;
  summary: CallCondorBacktestSummary;
  yearly_pnl: Last30mPeriodPnl[];
  monthly_pnl: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: CallCondorTradeRecord[];
}

export interface CallCondorSimPosition {
  tranche: CallCondorTrancheId;
  tranche_label: string;
  status: "OPEN" | "SETTLED";
  entry_time_cst: string;
  k1_long_low: number;
  k2_short_low: number;
  k3_short_high: number;
  k4_long_high: number;
  debit_mid_usd: number;
  max_risk_contract: number;
  current_value_usd: number;
  unrealized_cob_pnl: number;
  settled_cob_pnl: number | null;
  settled_harsh_pnl: number | null;
}

export interface CallCondorSimFrame {
  bar_index: number;
  timestamp: string;
  time_cst: string;
  spot: number;
  vix: number;
  skew_25d: number;
  smile_bfly: number;
  term_slope: number;
  pre30m_range_pts: number;
  positions: CallCondorSimPosition[];
  event_note: string | null;
}

export interface CallCondorSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  tranche_mode: CallCondorTrancheMode;
  hv5: number;
  hv20: number;
  hv5_hv20_ratio: number;
  total_bars: number;
  settle_spot: number;
  total_settled_cob_pnl: number;
  total_settled_harsh_pnl: number;
  final_positions: CallCondorSimPosition[];
  frames: CallCondorSimFrame[];
}

// ---------------------------------------------------------------------------
// Horizontal Calendar Desk — Desk M-FULL (H3 09:00 / H4 11:00 / H1 13:00 CST)
// ---------------------------------------------------------------------------

export type CalendarDeskTrancheId = "H3_0900_OTM_PUT" | "H4_1100_OTM_CALL" | "H1_1300_ATM_CALL";
export type CalendarDeskTrancheMode = "ALL" | CalendarDeskTrancheId;

export interface CalendarDeskCandidate {
  tranche: CalendarDeskTrancheId;
  tranche_label: string;
  option_type: "CALL" | "PUT";
  strike: number;
  short_expiration: string;
  long_expiration: string;
  debit_mid_usd: number;
  debit_cob_usd: number;
  debit_harsh_usd: number;
  tp_pct: number;
  sl_pct: number;
  exit_rule_label: string;
  order_ticket_text: string;
}

export interface CalendarDeskTriggeredAlert {
  alert_id: number;
  session_date: string;
  tranche: CalendarDeskTrancheId;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  spot_at_trigger: number;
  vix: number;
  dvix_am: number;
  rv_intra: number;
  put_skew_slope: number;
  skew_25d: number;
  smile_bfly: number;
  candidate: CalendarDeskCandidate;
  webhook_dispatched: boolean;
  exit_reason: string | null;
  exit_time_cst: string | null;
  settled_cob_pnl: number | null;
  settled_harsh_pnl: number | null;
}

export interface CalendarDeskTrancheReadiness {
  tranche: CalendarDeskTrancheId;
  tranche_label: string;
  entry_time_cst: string;
  readiness: Last30mReadinessState;
  headline: string;
  minutes_to_entry: number | null;
  is_shadow_only?: boolean;
  gates: Last30mGateItem[];
  recommendation: CalendarDeskCandidate | null;
  triggered_alert: CalendarDeskTriggeredAlert | null;
}

export interface CalendarDeskLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  source: Last30mDataSource;
  overall_readiness: Last30mReadinessState;
  headline: string;
  spot: number;
  open_price: number;
  vix: number;
  dvix_am: number;
  rv_intra: number;
  put_skew_slope: number;
  skew_25d: number;
  smile_bfly: number;
  has_1dte_chain: boolean;
  tranches: CalendarDeskTrancheReadiness[];
  triggered_alerts: CalendarDeskTriggeredAlert[];
  webhooks_configured: boolean;
}

export interface CalendarDeskTradeRecord {
  date: string;
  tranche: CalendarDeskTrancheId;
  tranche_label: string;
  option_type: "CALL" | "PUT";
  strike: number;
  short_expiration: string;
  long_expiration: string;
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason: string;
  spot_entry: number;
  vix: number;
  rv_intra: number;
  put_skew_slope: number;
  skew_25d: number;
  smile_bfly: number;
  debit_mid_usd: number;
  cob_pnl: number;
  harsh_pnl: number;
  roi_cob_pct: number;
  win: boolean;
}

export interface CalendarDeskBacktestSummary {
  total_sessions_scanned: number;
  total_trades: number;
  h3_trades: number;
  h4_trades: number;
  h1_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  total_cob_pnl: number;
  total_harsh_pnl: number;
  avg_cob_pnl: number;
  avg_debit_usd: number;
  roi_cob_pct: number;
  profit_factor_cob: number;
  profit_factor_harsh: number;
  t_stat_cob: number;
  t_stat_harsh: number;
  max_drawdown_cob: number;
  max_drawdown_harsh: number;
  max_losing_streak: number;
  green_months: number;
  total_months: number;
  h3_cob_pnl: number;
  h3_win_rate_pct: number;
  h4_cob_pnl: number;
  h4_win_rate_pct: number;
  h1_cob_pnl: number;
  h1_win_rate_pct: number;
}

export interface CalendarDeskBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  tranche_mode: CalendarDeskTrancheMode;
  available_start_date: string | null;
  available_end_date: string | null;
  summary: CalendarDeskBacktestSummary;
  yearly_pnl: Last30mPeriodPnl[];
  monthly_pnl: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: CalendarDeskTradeRecord[];
}

export interface CalendarDeskSimPosition {
  tranche: CalendarDeskTrancheId;
  tranche_label: string;
  option_type: "CALL" | "PUT";
  status: "OPEN" | "CLOSED";
  entry_time_cst: string;
  exit_time_cst: string | null;
  exit_reason: string | null;
  strike: number;
  short_expiration: string;
  long_expiration: string;
  debit_mid_usd: number;
  current_value_usd: number;
  unrealized_cob_pnl: number;
  settled_cob_pnl: number | null;
  settled_harsh_pnl: number | null;
}

export interface CalendarDeskSimFrame {
  bar_index: number;
  timestamp: string;
  time_cst: string;
  spot: number;
  vix: number;
  dvix_am: number;
  rv_intra: number;
  put_skew_slope: number;
  skew_25d: number;
  smile_bfly: number;
  positions: CalendarDeskSimPosition[];
  event_note: string | null;
}

export interface CalendarDeskSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  tranche_mode: CalendarDeskTrancheMode;
  total_bars: number;
  total_settled_cob_pnl: number;
  total_settled_harsh_pnl: number;
  final_positions: CalendarDeskSimPosition[];
  frames: CalendarDeskSimFrame[];
}

export type VerticalDeskTrancheId =
  | "V1_0930_CALL_DEBIT"
  | "V2_1200_CALL_CREDIT"
  | "V3_1330_PUT_DEBIT"
  | "V4_1330_PUT_CREDIT";
export type VerticalDeskTrancheMode = "ALL" | VerticalDeskTrancheId;
export type VerticalDeskFamily = "CALL_DEBIT" | "CALL_CREDIT" | "PUT_DEBIT" | "PUT_CREDIT";
export type VerticalDeskOrderSide = "DEBIT" | "CREDIT";

export interface VerticalDeskCandidate {
  tranche: VerticalDeskTrancheId;
  tranche_label: string;
  family: VerticalDeskFamily;
  option_type: "CALL" | "PUT";
  order_side: VerticalDeskOrderSide;
  long_strike: number;
  short_strike: number;
  width: number;
  expiration: string;
  entry_mid_usd: number;
  entry_cob_usd: number;
  entry_nat_usd: number;
  max_risk_cob_usd: number;
  max_risk_nat_usd: number;
  max_reward_cob_usd: number;
  max_reward_nat_usd: number;
  exit_rule_label: string;
  order_ticket_text: string;
}

export interface VerticalDeskTriggeredAlert {
  alert_id: number;
  session_date: string;
  tranche: VerticalDeskTrancheId;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  spot_at_trigger: number;
  vix: number;
  dvix_am: number;
  prev_day_ret_pct: number;
  pc_oi_ratio: number;
  put_skew_slope: number;
  call_wall: number;
  candidate: VerticalDeskCandidate;
  webhook_dispatched: boolean;
  exit_reason: string | null;
  exit_time_cst: string | null;
  settled_cob_pnl: number | null;
  settled_nat_pnl: number | null;
}

export interface VerticalDeskTrancheReadiness {
  tranche: VerticalDeskTrancheId;
  tranche_label: string;
  family: VerticalDeskFamily;
  entry_time_cst: string;
  readiness: Last30mReadinessState;
  headline: string;
  minutes_to_entry: number | null;
  is_shadow_only?: boolean;
  gates: Last30mGateItem[];
  recommendation: VerticalDeskCandidate | null;
  triggered_alert: VerticalDeskTriggeredAlert | null;
}

export interface VerticalDeskKillSwitchTrancheStatus {
  tranche: VerticalDeskTrancheId;
  tranche_label: string;
  kind: "DEBIT" | "CREDIT";
  window_size: number;
  trades_in_window: number;
  win_rate_pct: number;
  profit_factor: number;
  big_losses_in_window: number;
  rolling_pnl_usd: number;
  tripped: boolean;
  manually_rearmed: boolean;
  reason: string;
}

export interface VerticalDeskKillSwitchStatus {
  desk_tripped: boolean;
  desk_drawdown_usd: number;
  desk_hard_stop_usd: number;
  desk_peak_equity_usd: number;
  desk_current_equity_usd: number;
  desk_reason: string;
  any_tripped: boolean;
  live_trades_recorded: number;
  rearm_watermark_iso: string | null;
  tranches: VerticalDeskKillSwitchTrancheStatus[];
}

export interface VerticalDeskLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  source: Last30mDataSource;
  overall_readiness: Last30mReadinessState;
  headline: string;
  spot: number;
  open_price: number;
  vix: number;
  dvix_am: number;
  prev_day_ret_pct: number;
  pc_oi_ratio: number;
  put_skew_slope: number;
  call_wall: number;
  above_call_wall: boolean;
  sma200: number;
  above_sma200: boolean;
  quad: string;
  tranches: VerticalDeskTrancheReadiness[];
  triggered_alerts: VerticalDeskTriggeredAlert[];
  kill_switch: VerticalDeskKillSwitchStatus | null;
  webhooks_configured: boolean;
}

export interface VerticalDeskTradeRecord {
  date: string;
  tranche: VerticalDeskTrancheId;
  tranche_label: string;
  family: VerticalDeskFamily;
  option_type: "CALL" | "PUT";
  order_side: VerticalDeskOrderSide;
  long_strike: number;
  short_strike: number;
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason: string;
  spot_entry: number;
  settle_spot: number;
  vix: number;
  prev_day_ret_pct: number;
  pc_oi_ratio: number;
  put_skew_slope: number;
  call_wall: number;
  max_risk_nat_usd: number;
  cob_pnl: number;
  nat_pnl: number;
  roi_nat_pct: number;
  win: boolean;
}

export interface VerticalDeskBacktestSummary {
  total_sessions_scanned: number;
  total_trades: number;
  v1_trades: number;
  v2_trades: number;
  v3_trades: number;
  v4_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  total_cob_pnl: number;
  total_nat_pnl: number;
  avg_cob_pnl: number;
  avg_nat_pnl: number;
  avg_risk_nat_usd: number;
  roi_cob_pct: number;
  roi_nat_pct: number;
  profit_factor_cob: number;
  profit_factor_nat: number;
  t_stat_cob: number;
  t_stat_nat: number;
  max_drawdown_cob: number;
  max_drawdown_nat: number;
  max_losing_streak: number;
  green_months: number;
  total_months: number;
  v1_nat_pnl: number;
  v1_win_rate_pct: number;
  v2_nat_pnl: number;
  v2_win_rate_pct: number;
  v3_nat_pnl: number;
  v3_win_rate_pct: number;
  v4_nat_pnl: number;
  v4_win_rate_pct: number;
}

export interface VerticalDeskBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  tranche_mode: VerticalDeskTrancheMode;
  available_start_date: string | null;
  available_end_date: string | null;
  summary: VerticalDeskBacktestSummary;
  yearly_pnl: Last30mPeriodPnl[];
  monthly_pnl: Last30mPeriodPnl[];
  equity_curve: Last30mEquityPoint[];
  trades: VerticalDeskTradeRecord[];
}

export interface VerticalDeskSimPosition {
  tranche: VerticalDeskTrancheId;
  tranche_label: string;
  family: VerticalDeskFamily;
  option_type: "CALL" | "PUT";
  order_side: VerticalDeskOrderSide;
  status: "OPEN" | "CLOSED";
  entry_time_cst: string;
  exit_time_cst: string | null;
  exit_reason: string | null;
  long_strike: number;
  short_strike: number;
  max_risk_nat_usd: number;
  entry_cob_usd: number;
  current_value_usd: number;
  unrealized_cob_pnl: number;
  settled_cob_pnl: number | null;
  settled_nat_pnl: number | null;
}

export interface VerticalDeskSimFrame {
  bar_index: number;
  timestamp: string;
  time_cst: string;
  spot: number;
  vix: number;
  dvix_am: number;
  prev_day_ret_pct: number;
  pc_oi_ratio: number;
  put_skew_slope: number;
  call_wall: number;
  positions: VerticalDeskSimPosition[];
  event_note: string | null;
}

export interface VerticalDeskSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  tranche_mode: VerticalDeskTrancheMode;
  total_bars: number;
  total_settled_cob_pnl: number;
  total_settled_nat_pnl: number;
  final_positions: VerticalDeskSimPosition[];
  frames: VerticalDeskSimFrame[];
}

// ---------------------------------------------------------------------------
// Opening GEX-Pin Dip Fade Desk (08:34–08:45 CST, 0DTE Bull Put -> 15:00 CST)
// ---------------------------------------------------------------------------

export type OpeningDipFadeReadinessState =
  | "WAITING_WINDOW"
  | "SCANNING"
  | "ARMED"
  | "TRIGGERED"
  | "SKIPPED"
  | "LOCKED_KILL_SWITCH"
  | "CLOSED";

export interface OpeningDipFadeGateItem {
  key: string;
  label: string;
  passed: boolean;
  value: string;
  requirement: string;
}

export interface OpeningDipFadeKillSwitchState {
  active: boolean;
  reason: string | null;
  window_size: number;
  min_trades: number;
  pnl_floor_usd: number;
  wr_floor_pct: number;
  rolling_trades: number;
  rolling_wins: number;
  rolling_wr_pct: number;
  rolling_natural_pnl: number;
  recent_pnls: number[];
  updated_at: string | null;
}

export interface OpeningDipFadeCandidate {
  expiration: string;
  short_strike: number;
  long_strike: number;
  width_pts: number;
  short_delta: number;
  short_bid: number;
  short_ask: number;
  short_mid: number;
  long_bid: number;
  long_ask: number;
  long_mid: number;
  credit_mid: number;
  credit_cob: number;
  credit_harsh: number;
  credit_nat: number;
  credit_cob_usd: number;
  credit_nat_usd: number;
  max_risk_cob_usd: number;
  max_risk_nat_usd: number;
  spread_pts: number;
  order_ticket_text: string;
}

export interface OpeningDipFadeTriggeredAlert {
  alert_id: number;
  session_date: string;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  open_spot: number;
  spot_at_trigger: number;
  ret_open_pct: number;
  dip_threshold_pct: number;
  net_gex: number;
  vix: number;
  candidate: OpeningDipFadeCandidate;
  tp_frac: number | null;
  exit_reason: string | null;
  settled_cob_pnl: number | null;
  settled_nat_pnl: number | null;
}

export interface OpeningDipFadeLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  state: OpeningDipFadeReadinessState;
  state_label: string;
  in_entry_window: boolean;
  window_label: string;
  open_spot: number;
  spot: number;
  ret_open_pct: number;
  dip_threshold_pct: number;
  width_pts: number;
  target_delta: number;
  tp_frac: number | null;
  net_gex: number;
  vix: number;
  gates: OpeningDipFadeGateItem[];
  candidate: OpeningDipFadeCandidate | null;
  triggered_today: OpeningDipFadeTriggeredAlert | null;
  kill_switch: OpeningDipFadeKillSwitchState;
  rationale: string;
}

export interface OpeningDipFadeTradeRecord {
  date: string;
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason: "CASH_SETTLE" | "TAKE_PROFIT_50";
  open_spot: number;
  entry_spot: number;
  eod_spot: number;
  ret_open_pct: number;
  net_gex: number;
  vix: number;
  short_strike: number;
  long_strike: number;
  width_pts: number;
  short_delta: number;
  credit_cob_usd: number;
  credit_nat_usd: number;
  max_risk_nat_usd: number;
  cob_pnl: number;
  harsh_pnl: number;
  natural_pnl: number;
  delay1m_natural_pnl: number | null;
  kill_switch_halted: boolean;
}

export interface OpeningDipFadeBacktestSummary {
  total_sessions: number;
  pos_gex_sessions: number;
  total_trades: number;
  wins_nat: number;
  losses_nat: number;
  win_rate_nat: number;
  win_rate_cob: number;
  total_cob_pnl: number;
  total_harsh_pnl: number;
  total_natural_pnl: number;
  avg_cob_pnl: number;
  avg_natural_pnl: number;
  avg_delay1m_natural_pnl: number;
  profit_factor_cob: number;
  profit_factor_nat: number;
  max_drawdown_nat: number;
  worst_day_nat: number;
  avg_credit_nat_usd: number;
  avg_max_risk_nat_usd: number;
  kill_switch_halts: number;
}

export interface OpeningDipFadeBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  dip_threshold_pct: number;
  width_pts: number;
  target_delta: number;
  tp_frac: number | null;
  enable_kill_switch: boolean;
  summary: OpeningDipFadeBacktestSummary;
  equity_curve: Last30mEquityPoint[];
  yearly: Last30mPeriodPnl[];
  monthly: Last30mPeriodPnl[];
  trades: OpeningDipFadeTradeRecord[];
}

export interface OpeningDipFadeSimFrame {
  bar_index: number;
  timestamp: string;
  time_cst: string;
  spot: number;
  open_spot: number;
  ret_open_pct: number;
  net_gex: number;
  vix: number;
  in_entry_window: boolean;
  position_status: "NONE" | "OPEN" | "CLOSED";
  entry_time_cst: string | null;
  exit_time_cst: string | null;
  exit_reason: string | null;
  short_strike: number | null;
  long_strike: number | null;
  entry_cob_usd: number;
  entry_nat_usd: number;
  current_debit_cob_usd: number;
  unrealized_cob_pnl: number;
  settled_cob_pnl: number | null;
  settled_nat_pnl: number | null;
  event_note: string | null;
}

export interface OpeningDipFadeSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  dip_threshold_pct: number;
  width_pts: number;
  target_delta: number;
  tp_frac: number | null;
  open_spot: number;
  eod_spot: number;
  total_bars: number;
  triggered: boolean;
  trade: OpeningDipFadeTradeRecord | null;
  frames: OpeningDipFadeSimFrame[];
}

// ---------------------------------------------------------------------------
// Mid-Morning GEX Desk (M1 10:00 Pos-GEX Bear Call + M2 10:30 3d-VIX-Crush Bull Put)
// ---------------------------------------------------------------------------

export type MidMorningTrancheId = "M1_1000_BCS" | "M2_1030_BPS";
export type MidMorningTrancheMode = "BOTH" | "M1_ONLY" | "M2_ONLY";
export type MidMorningReadinessState =
  | "WAITING_WINDOW"
  | "SCANNING"
  | "ARMED"
  | "TRIGGERED"
  | "SKIPPED"
  | "LOCKED_KILL_SWITCH"
  | "CLOSED";

export interface MidMorningGateItem {
  key: string;
  label: string;
  passed: boolean;
  value: string;
  requirement: string;
}

export interface MidMorningTrancheKillSwitch {
  tranche: MidMorningTrancheId;
  active: boolean;
  reason: string | null;
  window_size: number;
  min_trades: number;
  pnl_floor_usd: number;
  wr_floor_pct: number;
  rolling_trades: number;
  rolling_wins: number;
  rolling_wr_pct: number;
  rolling_natural_pnl: number;
  recent_pnls: number[];
  updated_at: string | null;
}

export interface MidMorningKillSwitchStatus {
  any_tripped: boolean;
  all_tripped: boolean;
  m1: MidMorningTrancheKillSwitch;
  m2: MidMorningTrancheKillSwitch;
}

export interface MidMorningCandidate {
  tranche: MidMorningTrancheId;
  tranche_label: string;
  option_type: "CALL" | "PUT";
  direction: "BEARISH" | "BULLISH";
  expiration: string;
  short_strike: number;
  long_strike: number;
  width_pts: number;
  short_delta: number;
  short_bid: number;
  short_ask: number;
  short_mid: number;
  long_bid: number;
  long_ask: number;
  long_mid: number;
  credit_mid: number;
  credit_cob: number;
  credit_harsh: number;
  credit_nat: number;
  credit_cob_usd: number;
  credit_nat_usd: number;
  max_risk_cob_usd: number;
  max_risk_nat_usd: number;
  order_ticket_text: string;
}

export interface MidMorningTriggeredAlert {
  alert_id: number;
  tranche: MidMorningTrancheId;
  session_date: string;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  open_spot: number;
  spot_at_trigger: number;
  ret_open_pct: number;
  dvix_3d: number | null;
  net_gex: number;
  vix: number;
  candidate: MidMorningCandidate;
  exit_reason: string | null;
  settled_cob_pnl: number | null;
  settled_nat_pnl: number | null;
}

export interface MidMorningTrancheLiveView {
  tranche: MidMorningTrancheId;
  label: string;
  window_label: string;
  state: MidMorningReadinessState;
  state_label: string;
  in_window: boolean;
  gates: MidMorningGateItem[];
  candidate: MidMorningCandidate | null;
  triggered_today: MidMorningTriggeredAlert | null;
  kill_switch: MidMorningTrancheKillSwitch;
  rationale: string;
}

export interface MidMorningGexLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  overall_state: MidMorningReadinessState;
  open_spot: number;
  spot: number;
  ret_open_pct: number;
  dvix_3d: number | null;
  net_gex: number;
  vix: number;
  m1_dip_threshold_pct: number;
  m1_target_delta: number;
  m2_dvix3d_threshold: number;
  m2_target_delta: number;
  width_pts: number;
  tranches: MidMorningTrancheLiveView[];
  kill_switch: MidMorningKillSwitchStatus;
}

export interface MidMorningTradeRecord {
  date: string;
  tranche: MidMorningTrancheId;
  tranche_label: string;
  option_type: "CALL" | "PUT";
  direction: "BEARISH" | "BULLISH";
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason: string;
  open_spot: number;
  entry_spot: number;
  eod_spot: number;
  ret_open_pct: number;
  dvix_3d: number | null;
  net_gex: number;
  vix: number;
  short_strike: number;
  long_strike: number;
  width_pts: number;
  short_delta: number;
  credit_cob_usd: number;
  credit_nat_usd: number;
  max_risk_nat_usd: number;
  cob_pnl: number;
  harsh_pnl: number;
  natural_pnl: number;
  delay1m_natural_pnl: number | null;
}

export interface MidMorningBacktestSummary {
  total_sessions: number;
  total_trades: number;
  m1_trades: number;
  m2_trades: number;
  wins_nat: number;
  losses_nat: number;
  win_rate_nat: number;
  total_cob_pnl: number;
  total_harsh_pnl: number;
  total_natural_pnl: number;
  avg_cob_pnl: number;
  avg_natural_pnl: number;
  avg_delay1m_natural_pnl: number;
  profit_factor_cob: number;
  profit_factor_nat: number;
  max_drawdown_nat: number;
  worst_day_nat: number;
  avg_max_risk_nat_usd: number;
  kill_switch_halts: number;
}

export interface MidMorningBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  tranche_mode: MidMorningTrancheMode;
  summary: MidMorningBacktestSummary;
  equity_curve: Last30mEquityPoint[];
  yearly: Last30mPeriodPnl[];
  monthly: Last30mPeriodPnl[];
  trades: MidMorningTradeRecord[];
}

export interface MidMorningSimFrame {
  bar_index: number;
  timestamp: string;
  time_cst: string;
  spot: number;
  open_spot: number;
  ret_open_pct: number;
  net_gex: number;
  vix: number;
  active_tranches: string[];
  unrealized_cob_pnl: number;
  event_note: string | null;
}

export interface MidMorningSimResponse {
  ticker: string;
  date: string;
  source: Last30mDataSource;
  available_dates: string[];
  tranche_mode: MidMorningTrancheMode;
  open_spot: number;
  eod_spot: number;
  dvix_3d: number | null;
  total_bars: number;
  total_settled_cob_pnl: number;
  total_settled_nat_pnl: number;
  trades: MidMorningTradeRecord[];
  frames: MidMorningSimFrame[];
}

// ---------------------------------------------------------------------------
// 1DTE Convex Call Desk (C1 14:45 VIX1D>VIX + C2 10:30 3-Red-Days Runner)
// ---------------------------------------------------------------------------

export type ConvexCallTrancheId = "C1_VIX1D_INV" | "C2_DOWN3D_1030";
export type ConvexCallTrancheMode = "BOTH" | "C1_ONLY" | "C2_ONLY";
export type ConvexCallC1Variant = "CORE_25D_0930" | "FREEROLL_35D";
export type ConvexCallLiveProfile = "CRO_V3" | "LEGACY_BASELINE" | "CUSTOM";

export interface ConvexCallLiveConfig {
  profile: ConvexCallLiveProfile;
  c1_variant: ConvexCallC1Variant;
  c1_ratio_gate: boolean;
  c1_open_veto: boolean;
  c1_ask_cap: boolean;
  c2_sma50_gate: boolean;
  no_concurrent: boolean;
  updated_at?: string | null;
}
export type ConvexCallReadinessState =
  | "WAITING_WINDOW"
  | "SCANNING"
  | "ARMED"
  | "TRIGGERED"
  | "SKIPPED"
  | "LOCKED_KILL_SWITCH"
  | "CLOSED";

export interface ConvexCallGateItem {
  key: string;
  label: string;
  passed: boolean;
  value: string;
  requirement: string;
}

export interface ConvexCallTrancheKillSwitch {
  tranche: ConvexCallTrancheId;
  active: boolean;
  reason: string | null;
  window_size: number;
  min_trades: number;
  pnl_floor_usd: number;
  wr_floor_pct: number;
  rolling_trades: number;
  rolling_wins: number;
  rolling_wr_pct: number;
  rolling_natural_pnl: number;
  recent_pnls: number[];
  updated_at: string | null;
}

export interface ConvexCallKillSwitchStatus {
  any_tripped: boolean;
  all_tripped: boolean;
  c1: ConvexCallTrancheKillSwitch;
  c2: ConvexCallTrancheKillSwitch;
}

export interface ConvexCallCandidate {
  tranche: ConvexCallTrancheId;
  tranche_label: string;
  expiration: string;
  strike: number;
  delta: number;
  bid: number;
  ask: number;
  mid: number;
  ask_usd: number;
  mid_usd: number;
  spread_pct: number;
  iv_pct: number;
  xsp_strike_ref: number;
  xsp_est_cost_usd: number;
  exit_rule_label: string;
  order_ticket_text: string;
  xsp_ticket_text: string;
}

export interface ConvexCallTriggeredAlert {
  alert_id: number;
  tranche: ConvexCallTrancheId;
  session_date: string;
  expiration: string;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  spot_at_trigger: number;
  vix: number;
  vix1d: number;
  prior_3d_rets_pct: number[];
  candidate: ConvexCallCandidate;
  status: "OPEN" | "EXITED" | "SETTLED";
  peak_bid: number;
  trail_armed: boolean;
  exit_time_cst: string | null;
  exit_reason: string | null;
  settled_nat_pnl: number | null;
  settled_mid_pnl: number | null;
}

export interface ConvexCallTrancheLiveView {
  tranche: ConvexCallTrancheId;
  label: string;
  window_label: string;
  state: ConvexCallReadinessState;
  state_label: string;
  in_window: boolean;
  gates: ConvexCallGateItem[];
  candidate: ConvexCallCandidate | null;
  triggered_today: ConvexCallTriggeredAlert | null;
  kill_switch: ConvexCallTrancheKillSwitch;
  rationale: string;
}

export interface ConvexCallLiveResponse {
  ticker: string;
  timestamp: string;
  time_cst: string;
  session_date: string;
  next_expiration: string | null;
  overall_state: ConvexCallReadinessState;
  spot: number;
  day_open_spot?: number | null;
  open_to_spot_pct?: number | null;
  sma50?: number | null;
  vix: number;
  vix1d: number;
  vix1d_minus_vix: number;
  vix1d_over_vix?: number;
  net_gex_0dte?: number;
  c1_min_vix_ratio?: number;
  c1_min_open_ret_pct?: number;
  c1_max_ask_usd?: number;
  c2_max_ask_usd?: number;
  c2_require_above_sma50?: boolean;
  enforce_no_concurrent?: boolean;
  config_profile?: ConvexCallLiveProfile;
  last_c1_expiration?: string | null;
  last_c2_expiration?: string | null;
  is_down_3d: boolean;
  prior_3d_rets_pct: number[];
  prior_3d_dates: string[];
  c1_variant: ConvexCallC1Variant;
  tranches: ConvexCallTrancheLiveView[];
  kill_switch: ConvexCallKillSwitchStatus;
}

export interface ConvexCallTradeRecord {
  date: string;
  expiration: string;
  tranche: ConvexCallTrancheId;
  tranche_label: string;
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason: string;
  entry_spot: number;
  exit_spot: number;
  vix: number;
  vix1d: number;
  vix_ratio?: number | null;
  open_to_entry_pct?: number | null;
  sma50?: number | null;
  net_gex_0dte?: number;
  strike: number;
  delta: number;
  entry_ask_usd: number;
  entry_mid_usd: number;
  xsp_est_cost_usd: number;
  exit_val_usd: number;
  peak_mult: number;
  natural_pnl: number;
  mid_pnl: number;
  delay1m_natural_pnl: number | null;
}

export interface ConvexCallBacktestSummary {
  total_sessions: number;
  total_trades: number;
  c1_trades: number;
  c2_trades: number;
  wins_nat: number;
  losses_nat: number;
  win_rate_nat: number;
  total_natural_pnl: number;
  total_mid_pnl: number;
  avg_natural_pnl: number;
  avg_delay1m_natural_pnl: number;
  profit_factor_nat: number;
  max_drawdown_nat: number;
  worst_trade_nat: number;
  best_trade_nat: number;
  avg_entry_ask_usd: number;
  avg_xsp_cost_usd: number;
  kill_switch_halts: number;
}

export interface ConvexCallBacktestResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  tranche_mode: ConvexCallTrancheMode;
  c1_variant: ConvexCallC1Variant;
  summary: ConvexCallBacktestSummary;
  equity_curve: Last30mEquityPoint[];
  yearly: Last30mPeriodPnl[];
  monthly: Last30mPeriodPnl[];
  trades: ConvexCallTradeRecord[];
}

export interface ConvexCallSimFrame {
  bar_index: number;
  day_label: string;
  timestamp: string;
  time_cst: string;
  spot: number;
  vix: number;
  vix1d: number;
  active_tranches: string[];
  unrealized_nat_pnl: number;
  event_note: string | null;
}

export interface ConvexCallSimResponse {
  ticker: string;
  date: string;
  next_date: string | null;
  source: Last30mDataSource;
  available_dates: string[];
  tranche_mode: ConvexCallTrancheMode;
  c1_variant: ConvexCallC1Variant;
  is_down_3d: boolean;
  prior_3d_rets_pct: number[];
  total_bars: number;
  total_settled_nat_pnl: number;
  total_settled_mid_pnl: number;
  trades: ConvexCallTradeRecord[];
  frames: ConvexCallSimFrame[];
}
