import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LiveGammaFlipPage from "@/app/gamma-flip/page";
import HistoricalGammaFlipPage from "@/app/historical-gamma-flip/page";
import SimulatedGammaFlipPage from "@/app/simulated-gamma-flip/page";
import { GAMMA_FLIP_STORAGE_KEY } from "@/components/GammaFlipControlsBar";
import { NAV_SECTIONS } from "@/config/navigation";

vi.mock("@/context/MarketStreamContext", () => ({
  useMarketStreamContext: () => ({
    ticker: "SPX",
    marketState: null,
    candles: [],
    positions: [],
    alerts: [],
    health: null,
    status: "connected",
  }),
}));

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const MOCK_GF_CONFIG = {
  window_start_cst: "08:55",
  window_end_cst: "11:00",
  min_vix: 16.0,
  delta_tier: "45D_OTM",
  max_entry_ask: null,
  side_mode: "BOTH",
  max_spread_pct: 0.05,
  require_vix_gate: true,
  require_liquidity_guard: true,
  require_fresh_flip: true,
  require_strong_close: true,
  require_wall_room: true,
  skip_fomc: true,
  require_active_open: true,
  require_pos_gex_iv_guard: true,
  auto_alert_enabled: true,
};

const MOCK_GF_CAND = {
  strategy: "LONG_CALL" as const,
  right: "C" as const,
  expiration: "2026-12-07",
  strike: 6015,
  delta_tier: "45D_OTM" as const,
  bid: 11.4,
  ask: 11.8,
  mid: 11.6,
  limit_entry: 11.7,
  spread_cost: 0.4,
  spread_pct: 0.0345,
  delta: 0.45,
  gamma: 0.014,
  iv: 0.19,
  max_risk_contract: 1182.6,
  limit_risk_contract: 1172.6,
  stop_loss_price: 7.67,
  stop_loss_risk_contract: 415.6,
  trail_arm_price: 16.52,
  trail_floor_price: 13.57,
  take_profit_price: 29.5,
  time_stop_minutes: 45,
  breakeven: 6026.8,
  gamma_flip_level: 6008.0,
  dist_from_gflip_pts: 4.5,
  passes_liquidity_guard: true,
  passes_risk_cap: true,
  order_ticket_text:
    "LONG CALL SCALP 1x SPX 2026-12-07 • BUY 6015C (45Δ) @ $11.80 Ask | SL $7.67 (-35%) • Trail $16.52 • TP $29.50 • 45m",
};

const MOCK_GF_ALT = {
  ...MOCK_GF_CAND,
  strike: 6000,
  delta_tier: "60D_ITM" as const,
  delta: 0.61,
  bid: 19.6,
  ask: 20.1,
  mid: 19.85,
  limit_entry: 19.98,
  stop_loss_price: 13.07,
  stop_loss_risk_contract: 705.6,
  trail_arm_price: 28.14,
  trail_floor_price: 23.12,
  take_profit_price: 50.25,
  max_risk_contract: 2012.6,
  order_ticket_text: "LONG CALL SCALP 1x SPX 6000C (61Δ)",
};

const MOCK_GF_LIVE = {
  ticker: "SPX",
  timestamp: "2026-12-07T15:30:00Z",
  time_cst: "09:30:00 CST",
  session_date: "2026-12-07",
  source: "LIVE_FEED",
  readiness: "ACTIONABLE",
  headline: "ACTIONABLE — Gamma-Flip LONG CALL SCALP (45Δ Near-ATM OTM)",
  subheadline: "SPX 6006.00 → 6012.50 crossed GFlip 6008.0 (VIX 19.40).",
  window_start_cst: "08:55",
  window_end_cst: "11:00",
  minutes_to_window: -35,
  min_vix: 16.0,
  delta_tier: "45D_OTM",
  max_entry_ask: null,
  side_mode: "BOTH",
  spot: 6012.5,
  prev_close: 6006.0,
  net_gex: 1_200_000_000,
  call_wall: 6050,
  put_wall: 5980,
  gamma_flip: 6008.0,
  prev_gamma_flip: 6007.5,
  expected_move: 32.0,
  vix: 19.4,
  vix1d: 16.1,
  ema9: 6007.2,
  atr14: 4.5,
  mom5: 5.8,
  bar_body: 4.2,
  close_strength: 0.88,
  wall_room_pts: 37.5,
  wall_room_em_ratio: 1.17,
  prior_crosses_before_window: 0,
  dist_to_gflip_pts: 4.5,
  pre_armed: false,
  pre_armed_direction: null,
  warmup_bars: 60,
  cross_direction: "LONG_CALL",
  gates: [
    { key: "window", label: "Entry Window & Warmup", status: "PASS", value: "09:30 CST (60/15)", detail: "Inside Morning window." },
    { key: "vix", label: "Active Volatility (VIX ≥ 16)", status: "PASS", value: "VIX 19.40", detail: "Active vol regime." },
    { key: "cross", label: "Gamma-Flip Cross + Impulse", status: "PASS", value: "UPWARD CROSS", detail: "Clean reclaim above GFlip 6008." },
    { key: "contract_delta", label: "45Δ Near-ATM OTM Contract", status: "PASS", value: "6015C (45Δ)", detail: "Strictly OTM." },
    { key: "liquidity_risk", label: "Liquidity (Uncapped)", status: "PASS", value: "$11.80 Ask", detail: "Passes guard." },
    { key: "scalp_bracket", label: "1x/Day Core Scalp Bracket (SL / Trail / TP / 45m)", status: "PASS", value: "SL $7.67 • Trail $16.52", detail: "Locked Core Scalp." },
  ],
  recommendation: MOCK_GF_CAND,
  alt_tier_recommendation: MOCK_GF_ALT,
  triggered_alert: {
    alert_id: 42,
    session_date: "2026-12-07",
    triggered_at: "2026-12-07T15:30:00Z",
    triggered_time_cst: "09:30:00 CST",
    ticker: "SPX",
    direction: "LONG_CALL",
    spot_at_trigger: 6012.5,
    gamma_flip_level: 6008.0,
    net_gex: 1_200_000_000,
    vix: 19.4,
    ema9: 6007.2,
    atr14: 4.5,
    mom5: 5.8,
    primary: MOCK_GF_CAND,
    alt_tier: MOCK_GF_ALT,
    webhook_dispatched: true,
    status: "OPEN",
    current_bid: 17.2,
    peak_bid: 18.0,
    trail_armed: true,
    active_stop_price: 14.4,
    unrealized_pnl: 537.4,
    unrealized_roi_pct: 45.5,
    minutes_held: 11,
    minutes_remaining: 34,
    exit_alert_id: null,
    exit_time_cst: null,
    exit_spot: null,
    exit_bid: null,
    exit_reason: null,
    exit_natural_pnl: null,
    exit_limit_pnl: null,
    exit_roi_pct: null,
    exit_webhook_dispatched: false,
  },
  webhooks_configured: true,
  auto_alert_enabled: true,
};

const MOCK_GF_SIM = {
  ticker: "SPX",
  date: "2026-12-03",
  source: "THETADATA_CACHE",
  available_dates: ["2026-12-03", "2026-12-02"],
  window_start_cst: "08:55",
  window_end_cst: "11:00",
  start_time_cst: "08:45",
  min_vix: 16.0,
  delta_tier: "45D_OTM",
  max_entry_ask: null,
  side_mode: "BOTH",
  require_vix_gate: true,
  require_liquidity_guard: true,
  fill_delay_minutes: 0,
  total_frames: 2,
  entry_frame_index: 0,
  exit_frame_index: 1,
  triggered: true,
  exit_reason: "TRAILING_STOP",
  exit_time_cst: "09:28 CST",
  exit_spot: 7404.2,
  hold_minutes: 12,
  final_natural_pnl: 517.4,
  final_limit_pnl: 532.4,
  frames: [
    {
      bar_index: 0,
      time_epoch: 1796309700,
      time_cst: "09:16 CST",
      readiness: "ACTIONABLE",
      headline: "ACTIONABLE — Filled LONG CALL SCALP 7390C",
      subheadline: "Triggered 09:15 CST → Filled 09:16 CST @ $12.70 Ask.",
      minutes_to_window: -21,
      spot: 7386.5,
      net_gex: -1_000_000_000,
      call_wall: 7420,
      put_wall: 7340,
      gamma_flip: 7380.0,
      expected_move: 25.0,
      vix: 17.5,
      vix1d: 15.2,
      ema9: 7381.0,
      atr14: 3.1,
      mom5: 4.5,
      bar_body: 2.2,
      cross_direction: "LONG_CALL",
      gates: MOCK_GF_LIVE.gates,
      recommendation: MOCK_GF_CAND,
      alt_tier_recommendation: MOCK_GF_ALT,
      position: {
        status: "OPEN",
        trigger_time_cst: "09:15 CST",
        entry_time_cst: "09:16 CST",
        entry_spot: 7386.5,
        ticket: { ...MOCK_GF_CAND, strike: 7390, ask: 12.7 },
        current_mark_bid: 12.4,
        peak_bid: 12.7,
        trail_armed: false,
        active_stop_price: 8.26,
        minutes_held: 0,
        minutes_remaining: 45,
        unrealized_pnl: -32.6,
        unrealized_roi_pct: -2.6,
        peak_unrealized_pnl: -32.6,
        trough_unrealized_pnl: -32.6,
        in_profit_zone: false,
        dist_to_be_pts: -16.2,
        exit_time_cst: null,
        exit_spot: null,
        exit_bid: null,
        exit_reason: null,
        exit_natural_pnl: null,
        exit_limit_pnl: null,
      },
    },
    {
      bar_index: 1,
      time_epoch: 1796310420,
      time_cst: "09:28 CST",
      readiness: "POST_WINDOW",
      headline: "SCALP CLOSED [TRAILING STOP] — +$517 (12m)",
      subheadline: "Entered 09:16 CST @ $12.70 → Exited 09:28 CST @ $17.90 Bid.",
      minutes_to_window: -33,
      spot: 7404.2,
      net_gex: 500_000_000,
      call_wall: 7420,
      put_wall: 7340,
      gamma_flip: 7385.0,
      expected_move: 25.0,
      vix: 16.8,
      vix1d: 14.5,
      ema9: 7402.0,
      atr14: 2.5,
      mom5: 4.1,
      bar_body: 1.5,
      cross_direction: null,
      gates: MOCK_GF_LIVE.gates,
      recommendation: MOCK_GF_CAND,
      alt_tier_recommendation: MOCK_GF_ALT,
      position: {
        status: "CLOSED",
        trigger_time_cst: "09:15 CST",
        entry_time_cst: "09:16 CST",
        entry_spot: 7386.5,
        ticket: { ...MOCK_GF_CAND, strike: 7390, ask: 12.7 },
        current_mark_bid: 17.9,
        peak_bid: 22.4,
        trail_armed: true,
        active_stop_price: 17.92,
        minutes_held: 12,
        minutes_remaining: 0,
        unrealized_pnl: 517.4,
        unrealized_roi_pct: 40.7,
        peak_unrealized_pnl: 967.4,
        trough_unrealized_pnl: -32.6,
        in_profit_zone: true,
        dist_to_be_pts: 1.5,
        exit_time_cst: "09:28 CST",
        exit_spot: 7404.2,
        exit_bid: 17.9,
        exit_reason: "TRAILING_STOP",
        exit_natural_pnl: 517.4,
        exit_limit_pnl: 532.4,
      },
    },
  ],
};

const MOCK_GF_BT = {
  ticker: "SPX",
  start_date: "2022-01-03",
  end_date: "2026-12-04",
  available_start_date: "2022-01-03",
  available_end_date: "2026-12-04",
  window_start_cst: "08:55",
  window_end_cst: "11:00",
  min_vix: 16.0,
  delta_tier: "45D_OTM",
  max_entry_ask: null,
  side_mode: "BOTH",
  require_vix_gate: true,
  require_liquidity_guard: true,
  fill_delay_minutes: 0,
  summary: {
    total_days_scanned: 1197,
    total_trades: 394,
    skipped_days: 803,
    wins: 195,
    losses: 199,
    win_rate_pct: 49.5,
    avg_entry_ask: 12.4,
    median_entry_ask: 11.1,
    avg_entry_limit: 12.25,
    avg_max_risk_contract: 1242.6,
    avg_sl_risk_contract: 436.6,
    avg_hold_minutes: 26.4,
    trailing_stops: 108,
    take_profits: 23,
    stop_losses: 164,
    time_stops: 99,
    eod_flattens: 0,
    total_natural_pnl: 38396,
    total_limit_pnl: 40525,
    total_equal_1k_pnl: 28228,
    avg_trade_natural_pnl: 97.45,
    avg_roi_pct: 7.2,
    profit_factor: 1.4,
    max_drawdown: 8462,
    t_stat: 2.12,
    sharpe_ratio: 0.96,
    green_months: 34,
    total_months: 58,
    profitable_years: 3,
    total_years: 5,
    max_consecutive_losses: 7,
    long_call: {
      trades: 196,
      wins: 96,
      win_rate_pct: 49.0,
      avg_entry_ask: 11.8,
      natural_pnl: 17100,
      limit_pnl: 18100,
      avg_roi_pct: 6.5,
      profit_factor: 1.36,
      t_stat: 1.55,
    },
    long_put: {
      trades: 198,
      wins: 99,
      win_rate_pct: 50.0,
      avg_entry_ask: 13.0,
      natural_pnl: 21296,
      limit_pnl: 22425,
      avg_roi_pct: 7.9,
      profit_factor: 1.44,
      t_stat: 1.72,
    },
  },
  yearly: [
    { period: "2025", trades: 88, wins: 45, limit_pnl: 13000, natural_pnl: 12428 },
    { period: "2026", trades: 55, wins: 34, limit_pnl: 28400, natural_pnl: 28037 },
  ],
  quarterly: [{ period: "2026-Q4", trades: 20, wins: 13, limit_pnl: 12000, natural_pnl: 11500 }],
  monthly: [{ period: "2026-12", trades: 3, wins: 2, limit_pnl: 2000, natural_pnl: 1850 }],
  equity_curve: [
    { date: "2026-12-03", daily_limit_pnl: 517.4, cumulative_limit_pnl: 40525, cumulative_natural_pnl: 38396, strategy: null, is_win: true },
  ],
  trades: [
    {
      date: "2026-12-03",
      trigger_time_cst: "09:15 CST",
      fill_time_cst: "09:16 CST",
      exit_time_cst: "09:28 CST",
      hold_minutes: 12,
      strategy: "LONG_CALL",
      right: "C",
      spot_entry: 7386.5,
      exit_spot: 7404.2,
      gamma_flip_level: 7380.0,
      move_in_favor_pts: 17.7,
      net_gex: 500_000_000,
      vix: 17.2,
      ema9: 7381.0,
      atr14: 3.2,
      mom5: 5.4,
      strike: 7390,
      delta: 0.44,
      entry_mid: 12.5,
      entry_limit: 12.6,
      entry_ask: 12.7,
      peak_bid: 22.4,
      exit_bid: 17.9,
      exit_reason: "TRAILING_STOP",
      trail_armed: true,
      spread_pct: 0.032,
      max_risk_contract: 1272.6,
      stop_loss_risk_contract: 447.6,
      natural_pnl: 517.4,
      limit_pnl: 532.4,
      roi_pct: 40.7,
      equal_1k_pnl: 407.4,
      cumulative_natural_pnl: 38396,
      cumulative_limit_pnl: 40525,
      is_win: true,
    },
  ],
};

describe("GammaFlipCoreScalpSuite", () => {
  it("registers Live, Simulated, and Historical Gamma-Flip Cross in a demarcated nav section", () => {
    const group = NAV_SECTIONS.find((sec) => sec.id === "gamma-flip-group");
    expect(group).toBeDefined();
    expect(group?.dividerAfter).toBe(true);
    expect(group?.items.map((i) => i.href)).toEqual([
      "/gamma-flip",
      "/simulated-gamma-flip",
      "/historical-gamma-flip",
    ]);
  });

  it("renders Live Core Scalp desk, shows active OPEN trail-armed monitor & broker bracket, and syncs $15 Risk Cap to backend", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/gamma-flip/config") && init?.method === "POST") {
        return new Response(init.body as string, { status: 200 });
      }
      if (url.includes("/api/gamma-flip/config")) {
        return new Response(JSON.stringify(MOCK_GF_CONFIG), { status: 200 });
      }
      return new Response(JSON.stringify(MOCK_GF_LIVE), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<LiveGammaFlipPage />);

    await waitFor(() => {
      expect(screen.getByText(/Live Scalp Monitor OPEN/i)).toBeInTheDocument();
    });
    expect(screen.getByText(/TRAIL ARMED \(\+15% Floor Locked\)/i)).toBeInTheDocument();
    expect(screen.getByText(/34m left/i)).toBeInTheDocument();
    expect(screen.getByText(/BUY 1x SPX 2026-12-07 6015C/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /\$15 Cap/i }));
    await waitFor(() => {
      const postCall = fetchMock.mock.calls.find(
        ([u, init]) => String(u).includes("/api/gamma-flip/config") && init?.method === "POST"
      );
      expect(postCall).toBeDefined();
      const body = JSON.parse(String(postCall?.[1]?.body));
      expect(body.max_entry_ask).toBe(15);
    });

    const stored = JSON.parse(window.localStorage.getItem(GAMMA_FLIP_STORAGE_KEY) || "{}");
    expect(stored.maxEntryAsk).toBe(15);

    // Toggle Sniper Pack v2 pills -> syncs require_fresh_flip=false & require_pos_gex_iv_guard=false to backend config
    fireEvent.click(screen.getByRole("button", { name: /Fresh Flip \(0 Pre-08:55 Crosses\)/i }));
    await waitFor(() => {
      const postCalls = fetchMock.mock.calls.filter(
        ([u, init]) => String(u).includes("/api/gamma-flip/config") && init?.method === "POST"
      );
      const lastBody = JSON.parse(String(postCalls[postCalls.length - 1]?.[1]?.body));
      expect(lastBody.require_fresh_flip).toBe(false);
    });

    fireEvent.click(screen.getByRole("button", { name: /Pos-GEX IV Guard \(≤1\.35×\)/i }));
    await waitFor(() => {
      const postCalls = fetchMock.mock.calls.filter(
        ([u, init]) => String(u).includes("/api/gamma-flip/config") && init?.method === "POST"
      );
      const lastBody = JSON.parse(String(postCalls[postCalls.length - 1]?.[1]?.body));
      expect(lastBody.require_pos_gex_iv_guard).toBe(false);
    });
  });

  it("displays Pre-Armed staging banner on Live when SPX approaches within 5 points of Gamma Flip", async () => {
    const preArmedLive = {
      ...MOCK_GF_LIVE,
      readiness: "READY_BEFORE_WINDOW",
      cross_direction: null,
      triggered_alert: null,
      pre_armed: true,
      pre_armed_direction: "LONG_CALL",
      dist_to_gflip_pts: -2.4,
    };
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/gamma-flip/config")) {
        return new Response(JSON.stringify(MOCK_GF_CONFIG), { status: 200 });
      }
      return new Response(JSON.stringify(preArmedLive), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<LiveGammaFlipPage />);

    await waitFor(() => {
      expect(screen.getByText(/PRE-ARMED \(SPX 2\.4p FROM GAMMA FLIP\)/i)).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: /Stage \/ Copy Ticket/i })).toBeInTheDocument();
  });

  it("runs Simulated Core Scalp replay and lets trader jump directly to Trailing Stop exit", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/gamma-flip/simulate/dates")) {
        return new Response(
          JSON.stringify({ available_dates: ["2026-12-03"], latest_date: "2026-12-03" }),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify(MOCK_GF_SIM), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<SimulatedGammaFlipPage />);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Run Simulation/i })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /Run Simulation/i }));

    await waitFor(() => {
      expect(screen.getByText(/Scalp P&L: \+\$517/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Jump to Exit/i }));
    await waitFor(() => {
      expect(screen.getByText(/Closed Core Scalp Summary/i)).toBeInTheDocument();
    });
  });

  it("renders Historical 5-Year Core Scalp backtest with Exit Reason Breakdown and Replay link", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(MOCK_GF_BT), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    render(<HistoricalGammaFlipPage />);

    await waitFor(() => {
      expect(screen.getAllByText(/\+\$38,396/).length).toBeGreaterThanOrEqual(1);
    });
    expect(screen.getByText(/Trailing Stops \(\+40%\/20%\)/i)).toBeInTheDocument();
    expect(screen.getByText(/45m Time Stops/i)).toBeInTheDocument();
    expect(screen.getByText(/Strict Stop Losses \(-35%\)/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Replay" })).toHaveAttribute(
      "href",
      "/simulated-gamma-flip?date=2026-12-03"
    );
  });
});
