import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import HistoricalCrowdedFlowPage from "../../historical-crowded-flow/page";
import type { CrowdedFlowBacktestResponse } from "@/types/market";

const MOCK_BT: CrowdedFlowBacktestResponse = {
  ticker: "SPX",
  start_date: "2026-03-16",
  end_date: "2026-12-04",
  cached_days_count: 60,
  spx_sessions_in_range: 180,
  missing_dates_in_range: 120,
  available_start_date: "2026-03-16",
  available_end_date: "2026-12-04",
  ofi_threshold: 2500,
  otm_distance_pts: 15,
  wing_width: 10,
  max_kyles_lambda: null,
  window_start_cst: "11:30",
  window_end_cst: "14:15",
  side_mode: "BOTH",
  summary: {
    total_days_scanned: 60,
    total_trades: 3,
    skipped_days: 57,
    wins: 2,
    losses: 1,
    win_rate_pct: 66.7,
    avg_credit_limit: 1.4,
    avg_credit_natural: 1.3,
    total_limit_pnl: -260,
    total_natural_pnl: -290,
    avg_trade_limit_pnl: -86.7,
    profit_factor: 0.45,
    profit_factor_natural: 0.42,
    max_drawdown: 600,
    t_stat: -0.4,
    green_months: 1,
    total_months: 2,
    max_consecutive_losses: 1,
    placebo_follow_trades: 3,
    placebo_follow_win_rate_pct: 33.3,
    placebo_follow_limit_pnl: -950,
    bear_call: {
      trades: 2,
      wins: 1,
      win_rate_pct: 50,
      avg_credit_limit: 1.3,
      limit_pnl: -450,
      natural_pnl: -470,
      profit_factor: 0.25,
      t_stat: -0.7,
    },
    bull_put: {
      trades: 1,
      wins: 1,
      win_rate_pct: 100,
      avg_credit_limit: 1.6,
      limit_pnl: 190,
      natural_pnl: 180,
      profit_factor: 99,
      t_stat: 0,
    },
  },
  monthly: [
    { period: "2026-10", trades: 1, wins: 1, limit_pnl: 150, natural_pnl: 140 },
    { period: "2026-11", trades: 2, wins: 1, limit_pnl: -410, natural_pnl: -430 },
  ],
  equity_curve: [
    { date: "2026-10-20", daily_limit_pnl: 150, cumulative_limit_pnl: 150, cumulative_natural_pnl: 140, strategy: "BEAR_CALL_SPREAD", is_win: true },
    { date: "2026-11-05", daily_limit_pnl: -600, cumulative_limit_pnl: -450, cumulative_natural_pnl: -470, strategy: "BEAR_CALL_SPREAD", is_win: false },
    { date: "2026-11-19", daily_limit_pnl: 190, cumulative_limit_pnl: -260, cumulative_natural_pnl: -290, strategy: "BULL_PUT_SPREAD", is_win: true },
  ],
  trades: [
    {
      date: "2026-11-19",
      entry_time_cst: "13:45 CST",
      direction: "BULL_PUT_SPREAD",
      right: "P",
      spot_entry: 7000,
      settle_spot: 7010,
      move_pts: 10,
      aggr_ofi_15m: -3200,
      kyles_lambda: 4.5,
      amihud: 1.1,
      markout_1m: -0.02,
      vix: 15.2,
      short_strike: 6985,
      long_strike: 6975,
      wing_width: 10,
      credit_limit: 1.9,
      credit_natural: 1.8,
      max_risk_contract: 812.6,
      payout: 0,
      limit_pnl: 190,
      natural_pnl: 180,
      cumulative_limit_pnl: -260,
      is_win: true,
    },
    {
      date: "2026-11-05",
      entry_time_cst: "12:45 CST",
      direction: "BEAR_CALL_SPREAD",
      right: "C",
      spot_entry: 6950,
      settle_spot: 6972,
      move_pts: 22,
      aggr_ofi_15m: 3600,
      kyles_lambda: 11.4,
      amihud: 2.3,
      markout_1m: 0.12,
      vix: 20.1,
      short_strike: 6965,
      long_strike: 6975,
      wing_width: 10,
      credit_limit: 1.1,
      credit_natural: 1.0,
      max_risk_contract: 892.6,
      payout: 7.0,
      limit_pnl: -600,
      natural_pnl: -610,
      cumulative_limit_pnl: -450,
      is_win: false,
    },
    {
      date: "2026-10-20",
      entry_time_cst: "11:45 CST",
      direction: "BEAR_CALL_SPREAD",
      right: "C",
      spot_entry: 6900,
      settle_spot: 6895,
      move_pts: -5,
      aggr_ofi_15m: 2800,
      kyles_lambda: 5.2,
      amihud: 0.9,
      markout_1m: -0.04,
      vix: 16.0,
      short_strike: 6915,
      long_strike: 6925,
      wing_width: 10,
      credit_limit: 1.5,
      credit_natural: 1.4,
      max_risk_contract: 852.6,
      payout: 0,
      limit_pnl: 150,
      natural_pnl: 140,
      cumulative_limit_pnl: 150,
      is_win: true,
    },
  ],
};

describe("HistoricalCrowdedFlowPage", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockImplementation(async (url: string) => {
      if (url.includes("/api/crowded-flow/sync")) {
        return {
          ok: true,
          json: async () => ({
            ticker: "SPX",
            synced_dates: ["2026-06-01"],
            failed_dates: [],
            already_cached_count: 60,
            total_cached_count: 61,
          }),
        };
      }
      return {
        ok: true,
        json: async () => MOCK_BT,
      };
    });
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it("renders date range selector, cache coverage, microstructure diagnostics, clickable monthly cards, and WIN/LOSS blotter filter", async () => {
    render(<HistoricalCrowdedFlowPage />);

    await waitFor(() => {
      expect(screen.getByTestId("cf-bt-trades-table")).toBeInTheDocument();
    });

    // Cache coverage badge shows cached vs missing
    expect(screen.getByTestId("cf-cache-coverage-badge")).toHaveTextContent("60/180");
    expect(screen.getByTestId("cf-cache-coverage-badge")).toHaveTextContent("120 uncached in range");

    // Microstructure Diagnostics Strip: Entry-Time Buckets & Kyle's Lambda split
    expect(screen.getByTestId("cf-time-bucket-11:30-12:30")).toHaveTextContent("1W/0L");
    expect(screen.getByTestId("cf-time-bucket-12:30-13:30")).toHaveTextContent("0W/1L");
    expect(screen.getByTestId("cf-time-bucket-13:30-14:15")).toHaveTextContent("1W/0L");
    expect(screen.getByTestId("cf-lambda-regime-LOW_LAMBDA")).toHaveTextContent("100.0% WR");
    expect(screen.getByTestId("cf-lambda-regime-HIGH_LAMBDA")).toHaveTextContent("0.0% WR");

    // Initial blotter shows all 3 trades
    const table = screen.getByTestId("cf-bt-trades-table");
    expect(table).toHaveTextContent("2026-11-19");
    expect(table).toHaveTextContent("2026-11-05");
    expect(table).toHaveTextContent("2026-10-20");

    // Filter blotter to LOSS only
    fireEvent.click(screen.getByTestId("cf-blotter-filter-LOSS"));
    expect(table).toHaveTextContent("2026-11-05");
    expect(table).not.toHaveTextContent("2026-11-19");
    expect(table).not.toHaveTextContent("2026-10-20");

    // Filter blotter to WIN only
    fireEvent.click(screen.getByTestId("cf-blotter-filter-WIN"));
    expect(table).toHaveTextContent("2026-11-19");
    expect(table).toHaveTextContent("2026-10-20");
    expect(table).not.toHaveTextContent("2026-11-05");

    // Reset to ALL and click 2026-10 Monthly Card to cross-filter blotter
    fireEvent.click(screen.getByTestId("cf-blotter-filter-ALL"));
    fireEvent.click(screen.getByTestId("cf-month-card-2026-10"));
    expect(table).toHaveTextContent("2026-10-20");
    expect(table).not.toHaveTextContent("2026-11-19");
    expect(screen.getByTestId("cf-blotter-filter-ALL")).toHaveTextContent("ALL (1)");
    expect(screen.getByTestId("cf-blotter-filter-LOSS")).toHaveTextContent("LOSS (0)");

    // Clear month filter
    fireEvent.click(screen.getByTestId("cf-clear-month-filter"));
    expect(table).toHaveTextContent("2026-11-19");

    // Custom date range + Run sends start_date and end_date to backend
    fireEvent.change(screen.getByTestId("cf-start-date"), { target: { value: "2026-10-01" } });
    fireEvent.change(screen.getByTestId("cf-end-date"), { target: { value: "2026-11-30" } });
    fireEvent.click(screen.getByTestId("cf-run-btn"));

    await waitFor(() => {
      const btCalls = fetchMock.mock.calls.filter(([u]) => String(u).includes("/api/crowded-flow/backtest"));
      const lastBody = JSON.parse(String(btCalls[btCalls.length - 1][1]?.body ?? "{}"));
      expect(lastBody.start_date).toBe("2026-10-01");
      expect(lastBody.end_date).toBe("2026-11-30");
    });

    // Sync +5 Dates targets the selected Start/End range
    fireEvent.click(screen.getByTestId("cf-sync-range-btn"));
    await waitFor(() => {
      const syncCall = fetchMock.mock.calls.find(([u]) => String(u).includes("/api/crowded-flow/sync"));
      expect(syncCall).toBeDefined();
      const syncBody = JSON.parse(String(syncCall?.[1]?.body ?? "{}"));
      expect(syncBody.start_date).toBe("2026-10-01");
      expect(syncBody.end_date).toBe("2026-11-30");
      expect(syncBody.max_days).toBe(5);
    });
  });
});
