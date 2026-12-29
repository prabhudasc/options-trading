export type RegimeType = "MEAN_REVERSION" | "TREND_VOLATILE";
export type TickerSymbol = "SPX" | "SPY";
export type CandleInterval = "1m" | "5m";
export type ConnectionStatus = "connecting" | "connected" | "reconnecting";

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
  strategy: string;
  expiration: string;
  short_strike: number;
  long_strike: number;
  short_delta: number;
  credit: number;
  max_risk: number;
  take_profit: number;
  stop_loss: number;
  status: "ACTIONABLE" | "BLOCKED" | "MONITORING";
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
  strategy: string;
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

export interface EngineHealth {
  status: string;
  mock_mode: boolean;
  tickers: string[];
  ws_clients: number;
  webhooks_configured: boolean;
}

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
  source: "RECORDED_LIVE" | "THETADATA_CACHE" | "EMPTY";
  available_dates: string[];
  points: GexHistoryPoint[];
}

export interface ConsolidatedOrderLeg {
  action: "BUY" | "SELL";
  option_type: "CALL" | "PUT";
  strike: number;
  role: string;
}

export type ConsolidatedDeskState =
  | "FIRED"
  | "ACTIONABLE"
  | "PRE_ARMED"
  | "WAIT"
  | "STAND_DOWN"
  | "CLOSED"
  | "OFFLINE";

export interface ConsolidatedDeskStatus {
  strategy_id: string;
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
  strategy_id: string;
  strategy_label: string;
  strategy_href: string;
  session_date: string;
  triggered_at: string;
  triggered_time_cst: string;
  ticker: string;
  direction: string;
  structure_label: string;
  status: "OPEN" | "ACTIVE" | "CLOSED" | "SETTLED";
  status_detail: string;
  spot_at_trigger: number;
  headline: string;
  order_ticket_text: string;
  order_side: "CREDIT" | "DEBIT";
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

export interface MobileSettingsResponse {
  mobile_push_enabled: boolean;
  registered_devices: number;
  devices: Array<{
    platform: string;
    device_name: string;
    updated_at: string;
    token_hint: string;
  }>;
  gmail_alert_scope: string;
  three_k_alerts_mail: boolean;
  five_k_alerts_mail: boolean;
  consolidated_alerts_mail: boolean;
}

export const THREE_K_STRATEGY_IDS = new Set([
  "VERTICAL_DESK",
  "MIDDAY_BUTTERFLY",
  "WALL_BREAK",
  "LAST_30_MINS",
  "GAMMA_FLIP",
  "LONG_STRANGLE_ME",
]);

export const FIVE_K_STRATEGY_IDS = new Set([
  "MIDDAY_BUTTERFLY",
  "LONG_STRANGLE_ME",
  "VERTICAL_DESK",
  "WALL_BREAK",
  "LAST_30_MINS",
  "MID_MORNING_GEX",
]);

export function isVerticalV1Alert(item: ConsolidatedAlertItem): boolean {
  if (item.strategy_id !== "VERTICAL_DESK") return false;
  const uid = (item.uid || "").toUpperCase();
  const headline = (item.headline || "").toUpperCase();
  const structure = (item.structure_label || "").toUpperCase();
  return (
    uid.includes("V1_") ||
    headline.startsWith("V1 ") ||
    headline.includes("V1 ·") ||
    headline.includes("09:30 BULL CALL DEBIT") ||
    structure.includes("V1")
  );
}

export function isLongStranglePrimary1030Alert(item: ConsolidatedAlertItem): boolean {
  if (item.strategy_id !== "LONG_STRANGLE_ME") return false;
  const uid = (item.uid || "").toUpperCase();
  const headline = (item.headline || "").toUpperCase();
  const structure = (item.structure_label || "").toUpperCase();
  const timeCst = (item.triggered_time_cst || "").trim();
  if (uid.includes("BONUS") || uid.includes("1445") || structure.includes("14:45")) return false;
  return (
    uid.includes("PRIMARY") ||
    uid.includes("1030") ||
    headline.includes("10:30") ||
    structure.includes("10:30") ||
    timeCst.startsWith("10:")
  );
}
