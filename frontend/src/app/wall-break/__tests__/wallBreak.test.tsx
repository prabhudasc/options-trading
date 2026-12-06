import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import HistoricalWallBreakPage from "@/app/historical-wall-break/page";
import SimulatedWallBreakPage from "@/app/simulated-wall-break/page";
import LiveWallBreakPage from "@/app/wall-break/page";
import { WALL_BREAK_STORAGE_KEY } from "@/components/WallBreakControlsBar";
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

const MOCK_WB_CAND_15W = {
  strategy: "BEAR_PUT_DEBIT" as const,
  right: "P" as const,
  expiration: "2026-12-07",
  long_strike: 6000,
  short_strike: 5985,
  wing_width: 15,
  long_bid: 6.1,
  long_ask: 6.2,
  long_mid: 6.15,
  long_delta: -0.5,
  short_bid: 1.2,
  short_ask: 1.3,
  short_mid: 1.25,
  short_delta: -0.16,
  debit_mid: 4.9,
  debit_limit: 4.95,
  debit_natural: 5.0,
  spread_cost: 0.2,
  debit_pct_of_width: 0.33,
  max_risk_contract: 497.6,
  max_profit_contract: 1002.4,
  reward_to_risk: 2.01,
  breakeven: 5995.05,
  wall_level: 6000,
  wall_distance_pts: 2.0,
  passes_liquidity_guard: true,
  passes_debit_cap: true,
  order_ticket_text:
    "BEAR PUT DEBIT 1x SPX 2026-12-07 • BUY 6000P / SELL 5985P (15-Wide) @ $4.95 Limit Debit",
};

const MOCK_WB_CAND_10W = {
  ...MOCK_WB_CAND_15W,
  short_strike: 5990,
  wing_width: 10,
  debit_mid: 3.65,
  debit_limit: 3.7,
  debit_natural: 3.75,
  max_risk_contract: 372.6,
  max_profit_contract: 627.4,
  order_ticket_text: "BEAR PUT DEBIT 10-Wide",
};

const MOCK_WB_LIVE = {
  ticker: "SPX",
  timestamp: "2026-12-07T19:00:00Z",
  time_cst: "13:00:00 CST",
  session_date: "2026-12-07",
  source: "LIVE_FEED",
  readiness: "ACTIONABLE",
  headline: "ACTIONABLE — Buy 15-Wide Bear Put Debit Vertical",
  subheadline: "All 5 gates PASS inside 12:30–14:30 CST.",
  window_start_cst: "12:30",
  window_end_cst: "14:30",
  minutes_to_window: -30,
  spot: 5998.0,
  net_gex: -4500000000,
  call_wall: 6035,
  put_wall: 6000,
  gamma_flip: 6012,
  expected_move: 24.5,
  vix: 18.5,
  vix1d: 14.2,
  is_neg_gex: true,
  is_contango: true,
  wall_broken_side: "PUT_WALL",
  gates: [
    { key: "clock", label: "Afternoon Trigger Window", status: "PASS", value: "13:00 CST", detail: "Inside window." },
    { key: "gex", label: "Negative Dealer Gamma", status: "PASS", value: "NEG GEX (-$4.50B)", detail: "Short gamma." },
    { key: "volatility", label: "Contango (VIX1D < VIX)", status: "PASS", value: "14.20 vs 18.50", detail: "Contango." },
    { key: "wall_break", label: "GEX Wall Break Trigger", status: "PASS", value: "Put Wall 6000 Broken", detail: "Broken." },
    { key: "debit_liquidity", label: "Debit Risk & Liquidity Guard", status: "PASS", value: "$4.95 (33% width)", detail: "Tight book." },
  ],
  recommendation: MOCK_WB_CAND_15W,
  alt_width_recommendation: MOCK_WB_CAND_10W,
  webhooks_configured: true,
  triggered_alert: null,
};

describe("WallBreakSuite", () => {
  it("registers Live, Simulated, and Historical Wall-Break in Live Desk navigation", () => {
    const liveDesk = NAV_SECTIONS.find((sec) => sec.title === "Live Desk");
    const items = liveDesk?.items ?? [];
    const liveIdx = items.findIndex((i) => i.href === "/wall-break");
    const simIdx = items.findIndex((i) => i.href === "/simulated-wall-break");
    const histIdx = items.findIndex((i) => i.href === "/historical-wall-break");
    expect(liveIdx).toBeGreaterThanOrEqual(0);
    expect(simIdx).toBe(liveIdx + 1);
    expect(histIdx).toBe(simIdx + 1);
    expect(items[liveIdx].label).toBe("Live Wall-Break");
    expect(items[simIdx].label).toBe("Simulated Wall-Break");
    expect(items[histIdx].label).toBe("Historical Wall-Break");
  });

  it("renders Live Wall-Break 5 gates, 2-leg ticket, and syncs 10-Wide switch to localStorage", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/wall-break/live")) {
        return { ok: true, json: async () => MOCK_WB_LIVE };
      }
      throw new Error(`Unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<LiveWallBreakPage />);

    await waitFor(() => {
      expect(screen.getByText(/ACTIONABLE — Buy 15-Wide Bear Put Debit Vertical/i)).toBeInTheDocument();
    });
    expect(screen.getByText("Debit Risk & Liquidity Guard")).toBeInTheDocument();
    expect(screen.getByText("BUY 6000P / SELL 5985P")).toBeInTheDocument();
    expect(screen.getByText("$4.95")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Switch to 10-Wide/i }));
    await waitFor(() => {
      expect(fetchMock.mock.calls.some(([u]) => String(u).includes("wing_width=10"))).toBe(true);
    });
    const stored = JSON.parse(window.localStorage.getItem(WALL_BREAK_STORAGE_KEY) || "{}");
    expect(stored.wingWidth).toBe(10);
  });

  it("runs Simulated Wall-Break and populates Readiness, 2-Leg Ticket, Fill, Settlement, and Chart", async () => {
    const simPayload = {
      ticker: "SPX",
      date: "2026-12-03",
      source: "THETADATA_CACHE",
      available_dates: ["2026-12-03"],
      wing_width: 15,
      window_start_cst: "12:30",
      window_end_cst: "14:30",
      start_time_cst: "12:00",
      side_mode: "BOTH",
      require_neg_gex: true,
      require_contango: true,
      require_liquidity_guard: true,
      require_fresh_break: false,
      confirm_bars: 1,
      fill_delay_minutes: 1,
      total_frames: 2,
      entry_frame_index: 0,
      triggered: true,
      settle_spot: 5980.0,
      final_limit_pnl: 1002.4,
      final_natural_pnl: 997.4,
      frames: [
        {
          bar_index: 0,
          time_epoch: 1796323500,
          time_cst: "12:35 CST",
          readiness: "ACTIONABLE",
          headline: "ACTIONABLE — Filled 15-Wide Bear Put Debit",
          subheadline: "Triggered 12:34 CST -> Filled 12:35 CST.",
          minutes_to_window: -5,
          spot: 5998.0,
          net_gex: -4500000000,
          call_wall: 6035,
          put_wall: 6000,
          gamma_flip: 6012,
          expected_move: 24.0,
          vix: 18.5,
          vix1d: 14.2,
          is_neg_gex: true,
          is_contango: true,
          wall_broken_side: "PUT_WALL",
          gates: MOCK_WB_LIVE.gates,
          recommendation: MOCK_WB_CAND_15W,
          alt_width_recommendation: MOCK_WB_CAND_10W,
          position: {
            status: "OPEN",
            trigger_time_cst: "12:34 CST",
            entry_time_cst: "12:35 CST",
            entry_spot: 5998.0,
            ticket: MOCK_WB_CAND_15W,
            current_mark_value: 4.9,
            unrealized_pnl: -7.6,
            unrealized_pnl_pct_of_max: -0.8,
            peak_unrealized_pnl: -7.6,
            trough_unrealized_pnl: -7.6,
            in_profit_zone: false,
            dist_to_be_pts: -2.95,
            settled_spot: null,
            settled_payout: null,
            settled_limit_pnl: null,
            settled_natural_pnl: null,
          },
        },
        {
          bar_index: 1,
          time_epoch: 1796331600,
          time_cst: "15:00 CST",
          readiness: "POST_WINDOW",
          headline: "15:00 CST CASH SETTLED — SPX 5980.00",
          subheadline: "Max profit settled.",
          minutes_to_window: -150,
          spot: 5980.0,
          net_gex: -4800000000,
          call_wall: 6035,
          put_wall: 6000,
          gamma_flip: 6012,
          expected_move: 18.0,
          vix: 19.0,
          vix1d: 14.5,
          is_neg_gex: true,
          is_contango: true,
          wall_broken_side: "PUT_WALL",
          gates: MOCK_WB_LIVE.gates,
          recommendation: MOCK_WB_CAND_15W,
          alt_width_recommendation: MOCK_WB_CAND_10W,
          position: {
            status: "SETTLED",
            trigger_time_cst: "12:34 CST",
            entry_time_cst: "12:35 CST",
            entry_spot: 5998.0,
            ticket: MOCK_WB_CAND_15W,
            current_mark_value: 15.0,
            unrealized_pnl: 1002.4,
            unrealized_pnl_pct_of_max: 100.0,
            peak_unrealized_pnl: 1002.4,
            trough_unrealized_pnl: -7.6,
            in_profit_zone: true,
            dist_to_be_pts: 15.05,
            settled_spot: 5980.0,
            settled_payout: 15.0,
            settled_limit_pnl: 1002.4,
            settled_natural_pnl: 997.4,
          },
        },
      ],
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/wall-break/simulate/dates")) {
        return { ok: true, json: async () => ({ ticker: "SPX", available_dates: ["2026-12-03"], latest_date: "2026-12-03" }) };
      }
      if (url.includes("/api/wall-break/simulate") && init?.method === "POST") {
        return { ok: true, json: async () => simPayload };
      }
      throw new Error(`Unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<SimulatedWallBreakPage />);
    await waitFor(() => expect(screen.getByText("2026-12-03")).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: /Run Simulation/i }));
    await waitFor(() => {
      expect(screen.getByText(/SIMULATED POSITION OPEN/i)).toBeInTheDocument();
    });
    expect(screen.getByRole("img", { name: /Simulated Wall-Break Intraday Spot and PnL Chart/i })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Jump to 15:00 Settle/i }));
    await waitFor(() => {
      expect(screen.getByText("15:00 CST CASH SETTLED")).toBeInTheDocument();
    });
  });

  it("renders Historical Wall-Break KPIs, side breakdown, quarterly/monthly cards, and trade log", async () => {
    const btPayload = {
      ticker: "SPX",
      start_date: "2025-01-02",
      end_date: "2026-12-03",
      available_start_date: "2023-03-01",
      available_end_date: "2026-12-03",
      wing_width: 15,
      window_start_cst: "12:30",
      window_end_cst: "14:30",
      side_mode: "BOTH",
      require_neg_gex: true,
      require_contango: true,
      require_liquidity_guard: true,
      require_fresh_break: false,
      confirm_bars: 1,
      fill_delay_minutes: 1,
      summary: {
        total_days_scanned: 649,
        total_trades: 252,
        skipped_days: 397,
        wins: 122,
        losses: 130,
        win_rate_pct: 48.4,
        avg_debit_limit: 4.77,
        avg_debit_natural: 4.84,
        avg_max_risk_contract: 480.0,
        total_limit_pnl: 36280,
        total_natural_pnl: 34633,
        avg_trade_limit_pnl: 144,
        profit_factor: 1.66,
        max_drawdown: -5120,
        t_stat: 3.6,
        sharpe_ratio: 2.05,
        green_months: 21,
        total_months: 31,
        max_consecutive_losses: 6,
        bear_put: { trades: 230, wins: 112, win_rate_pct: 48.7, avg_debit_limit: 4.75, limit_pnl: 32500, natural_pnl: 31000, profit_factor: 1.65, t_stat: 3.4 },
        bull_call: { trades: 22, wins: 10, win_rate_pct: 45.5, avg_debit_limit: 4.95, limit_pnl: 3780, natural_pnl: 3633, profit_factor: 1.72, t_stat: 1.2 },
      },
      quarterly: [{ period: "2026Q3", trades: 26, wins: 15, limit_pnl: 6615, natural_pnl: 6400 }],
      monthly: [{ period: "2026-08", trades: 9, wins: 6, limit_pnl: 3200, natural_pnl: 3100 }],
      equity_curve: [
        { date: "2026-08-03", daily_limit_pnl: 1002.4, cumulative_limit_pnl: 1002.4, cumulative_natural_pnl: 997.4, strategy: null, is_win: true },
      ],
      trades: [
        {
          date: "2026-08-03",
          trigger_time_cst: "12:34 CST",
          fill_time_cst: "12:35 CST",
          strategy: "BEAR_PUT_DEBIT",
          right: "P",
          spot_entry: 5998.0,
          settle_spot: 5980.0,
          wall_level: 6000.0,
          move_in_favor_pts: 18.0,
          net_gex: -4500000000,
          vix: 18.5,
          vix1d: 14.2,
          long_strike: 6000,
          short_strike: 5985,
          wing_width: 15,
          debit_mid: 4.9,
          debit_limit: 4.95,
          debit_natural: 5.0,
          spread_cost: 0.2,
          max_risk_contract: 497.6,
          payout: 15.0,
          limit_pnl: 1002.4,
          natural_pnl: 997.4,
          cumulative_limit_pnl: 1002.4,
          is_win: true,
          is_max_profit: true,
        },
      ],
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/api/wall-break/backtest")) {
        return { ok: true, json: async () => btPayload };
      }
      throw new Error(`Unexpected URL: ${String(input)}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<HistoricalWallBreakPage />);
    await waitFor(() => {
      expect(screen.getByText("+$36,280")).toBeInTheDocument();
    });
    expect(screen.getByText("Bear Put Wall-Breaks (SPX ≤ Put Wall)")).toBeInTheDocument();
    expect(screen.getByText("2026Q3")).toBeInTheDocument();
    expect(screen.getByText("6000P/5985P")).toBeInTheDocument();
  });
});
