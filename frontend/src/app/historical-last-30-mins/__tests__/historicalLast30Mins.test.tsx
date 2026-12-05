import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import HistoricalLast30MinsPage from "@/app/historical-last-30-mins/page";
import { LAST30M_CONFIG_STORAGE_KEY } from "@/components/Last30mControlsBar";

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const MOCK_BT_RESPONSE = {
  ticker: "SPX",
  start_date: "2024-12-02",
  end_date: "2026-12-03",
  available_start_date: "2024-12-02",
  available_end_date: "2026-12-03",
  wing_width: 10,
  delta_min: 0.25,
  delta_max: 0.35,
  entry_time_cst: "14:30",
  require_gex_alignment: true,
  require_day_direction: true,
  require_wall_intact: true,
  require_contango: false,
  anchor_to_wall: false,
  summary: {
    total_days_scanned: 498,
    total_trades: 201,
    skipped_days: 297,
    wins: 171,
    losses: 30,
    win_rate_pct: 85.1,
    avg_credit_limit: 1.6,
    avg_credit_natural: 1.54,
    total_limit_pnl: 12332,
    total_natural_pnl: 11563,
    avg_trade_limit_pnl: 61.4,
    profit_factor: 1.92,
    max_drawdown: -1504,
    t_stat: 3.62,
    sharpe_ratio: 2.53,
    green_months: 20,
    total_months: 25,
    max_consecutive_losses: 3,
    bear_call: {
      trades: 108,
      wins: 91,
      win_rate_pct: 84.3,
      avg_credit_limit: 1.56,
      limit_pnl: 5332,
      natural_pnl: 4920,
      profit_factor: 1.85,
      t_stat: 2.4,
    },
    bull_put: {
      trades: 93,
      wins: 80,
      win_rate_pct: 86.0,
      avg_credit_limit: 1.65,
      limit_pnl: 7001,
      natural_pnl: 6643,
      profit_factor: 2.01,
      t_stat: 2.8,
    },
  },
  quarterly: [
    { period: "2026Q3", trades: 28, wins: 24, limit_pnl: 2100, natural_pnl: 1980 },
    { period: "2026Q4", trades: 24, wins: 21, limit_pnl: 2540, natural_pnl: 2420 },
  ],
  monthly: [
    { period: "2026-11", trades: 11, wins: 10, limit_pnl: 1420, natural_pnl: 1360 },
    { period: "2026-12", trades: 2, wins: 2, limit_pnl: 266, natural_pnl: 259 },
  ],
  equity_curve: [
    {
      date: "2026-12-02",
      daily_limit_pnl: 131,
      cumulative_limit_pnl: 12197,
      cumulative_natural_pnl: 11431,
      strategy: "BEAR_CALL_SPREAD",
      is_win: true,
    },
    {
      date: "2026-12-03",
      daily_limit_pnl: 135,
      cumulative_limit_pnl: 12332,
      cumulative_natural_pnl: 11563,
      strategy: "BULL_PUT_SPREAD",
      is_win: true,
    },
  ],
  trades: [
    {
      date: "2026-12-03",
      entry_time_cst: "14:30 CST",
      strategy: "BULL_PUT_SPREAD",
      right: "P",
      spot_entry: 6002.1,
      settle_spot: 6008.4,
      day_change_pts: -14.2,
      net_gex: -180000000,
      wall_level: 5985,
      wall_distance_pts: 17.1,
      vix: 16.4,
      vix1d: 14.1,
      short_strike: 5995,
      long_strike: 5985,
      wing_width: 10,
      short_delta: -0.3,
      credit_mid: 1.44,
      credit_limit: 1.38,
      credit_natural: 1.35,
      payout: 0,
      limit_pnl: 135.4,
      natural_pnl: 132.4,
      cumulative_limit_pnl: 12332,
      is_win: true,
      max_loss: false,
    },
    {
      date: "2026-11-30",
      entry_time_cst: "14:30 CST",
      strategy: "BEAR_CALL_SPREAD",
      right: "C",
      spot_entry: 6040.0,
      settle_spot: 6035.0,
      day_change_pts: 18.0,
      net_gex: 320000000,
      wall_level: 6050,
      wall_distance_pts: 10.0,
      vix: 15.2,
      vix1d: 12.9,
      short_strike: 6045,
      long_strike: 6055,
      wing_width: 10,
      short_delta: 0.31,
      credit_mid: 1.72,
      credit_limit: 1.69,
      credit_natural: 1.62,
      payout: 0,
      limit_pnl: 166.4,
      natural_pnl: 159.4,
      cumulative_limit_pnl: 12066,
      is_win: true,
      max_loss: false,
    },
  ],
};

describe("HistoricalLast30MinsPage", () => {
  it("hydrates synced config from localStorage, auto-runs backtest, and re-runs on preset change", async () => {
    window.localStorage.setItem(
      LAST30M_CONFIG_STORAGE_KEY,
      JSON.stringify({ wingWidth: 5, entryTime: "14:25" })
    );

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/last30m/backtest") && init?.method === "POST") {
        return { ok: true, json: async () => MOCK_BT_RESPONSE };
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<HistoricalLast30MinsPage />);

    await waitFor(() => {
      expect(screen.getByText("85.1%")).toBeInTheDocument();
    });

    // Verified initial POST used the localStorage-synced 5-Wide + 14:25 CST values
    const firstBody = JSON.parse(String(fetchMock.mock.calls[0][1]?.body || "{}"));
    expect(firstBody.wing_width).toBe(5);
    expect(firstBody.entry_time_cst).toBe("14:25");

    expect(screen.getAllByText("+$12,332").length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("+$11,563").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("1.92")).toBeInTheDocument();
    expect(screen.getByText("20/25")).toBeInTheDocument();
    expect(screen.getByText("5995/5985P")).toBeInTheDocument();
    expect(screen.getByText("6045/6055C")).toBeInTheDocument();
    expect(screen.getByText("Spot Price")).toBeInTheDocument();
    expect(screen.getByText("6002.10")).toBeInTheDocument();

    // Monthly P&L Breakdown renders and clicking a month filters the trade log
    expect(screen.getByText(/Monthly P&L Breakdown/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /2026-11/i }));
    expect(screen.getByText("6045/6055C")).toBeInTheDocument();
    expect(screen.queryByText("5995/5985P")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Clear month filter \(2026-11\)/i }));
    expect(screen.getByText("5995/5985P")).toBeInTheDocument();

    // Switching back to 10-Wide re-runs backtest and updates localStorage
    fireEvent.click(screen.getByRole("button", { name: "10-Wide (~$1.60–$1.90)" }));
    await waitFor(() => {
      expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(2);
    });
    const lastBody = JSON.parse(
      String(fetchMock.mock.calls[fetchMock.mock.calls.length - 1][1]?.body || "{}")
    );
    expect(lastBody.wing_width).toBe(10);
  });
});
