import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import HistoricalConsolidatedAlertsPage from "@/app/historical-consolidated-alerts/page";
import { NAV_SECTIONS } from "@/config/navigation";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const MOCK_CONSOLIDATED_BT = {
  ticker: "SPX",
  start_date: "2026-11-02",
  end_date: "2026-12-07",
  available_start_date: "2022-01-03",
  available_end_date: "2026-12-07",
  active_strategies: ["MIDDAY_BUTTERFLY", "LAST_30_MINS"],
  summary: {
    total_days_scanned: 25,
    active_days: 2,
    total_trades: 2,
    wins: 2,
    losses: 0,
    win_rate_pct: 100.0,
    total_limit_pnl: 950.0,
    total_natural_pnl: 900.0,
    avg_trade_limit_pnl: 475.0,
    profit_factor: 99.0,
    max_drawdown: 0.0,
    t_stat: 4.2,
    sharpe_ratio: 3.1,
    green_months: 2,
    total_months: 2,
    max_consecutive_losses: 0,
    peak_concurrent_risk: 1550.0,
    peak_concurrent_positions: 2,
    peak_concurrent_date: "2026-12-07",
    peak_concurrent_time_cst: "14:30 CST",
    avg_daily_peak_risk: 1100.0,
  },
  strategy_attribution: [
    {
      strategy_id: "MIDDAY_BUTTERFLY",
      strategy_label: "Midday Butterfly",
      trades: 1,
      wins: 1,
      losses: 0,
      win_rate_pct: 100.0,
      limit_pnl: 600.0,
      natural_pnl: 570.0,
      profit_factor: 99.0,
      max_drawdown: 0.0,
      avg_trade_pnl: 600.0,
      avg_max_risk: 850.0,
      share_of_pnl_pct: 63.2,
    },
    {
      strategy_id: "LAST_30_MINS",
      strategy_label: "Last 30 Mins",
      trades: 1,
      wins: 1,
      losses: 0,
      win_rate_pct: 100.0,
      limit_pnl: 350.0,
      natural_pnl: 330.0,
      profit_factor: 99.0,
      max_drawdown: 0.0,
      avg_trade_pnl: 350.0,
      avg_max_risk: 700.0,
      share_of_pnl_pct: 36.8,
    },
  ],
  quarterly: [
    { period: "2026Q4", trades: 2, wins: 2, limit_pnl: 950.0, natural_pnl: 900.0 },
  ],
  monthly: [
    { period: "2026-11", trades: 1, wins: 1, limit_pnl: 350.0, natural_pnl: 330.0 },
    { period: "2026-12", trades: 1, wins: 1, limit_pnl: 600.0, natural_pnl: 570.0 },
  ],
  equity_curve: [
    {
      date: "2026-11-18",
      daily_limit_pnl: 350.0,
      cumulative_limit_pnl: 350.0,
      cumulative_natural_pnl: 330.0,
      strategy: null,
      is_win: true,
    },
    {
      date: "2026-12-07",
      daily_limit_pnl: 600.0,
      cumulative_limit_pnl: 950.0,
      cumulative_natural_pnl: 900.0,
      strategy: null,
      is_win: true,
    },
  ],
  trades: [
    {
      id: "2026-12-07:MIDDAY_BUTTERFLY:0",
      date: "2026-12-07",
      strategy_id: "MIDDAY_BUTTERFLY",
      strategy_label: "Midday Butterfly",
      direction: "NEUTRAL",
      order_side: "CREDIT",
      contract: "5980P / 6000P+C / 6020C (20w)",
      entry_time_cst: "12:00 CST",
      exit_time_cst: "15:00 CST",
      entry_mins_cst: 720,
      exit_mins_cst: 900,
      spot_entry: 6000.0,
      spot_exit: 6002.0,
      entry_price: 11.5,
      exit_value: 2.0,
      max_risk_contract: 850.0,
      limit_pnl: 600.0,
      natural_pnl: 570.0,
      cumulative_limit_pnl: 950.0,
      exit_reason: "CASH_SETTLED",
      is_win: true,
      detail_note: "Smile +0.50v",
    },
    {
      id: "2026-11-18:LAST_30_MINS:0",
      date: "2026-11-18",
      strategy_id: "LAST_30_MINS",
      strategy_label: "Last 30 Mins",
      direction: "BULLISH",
      order_side: "CREDIT",
      contract: "5950/5940P (10w)",
      entry_time_cst: "14:30 CST",
      exit_time_cst: "15:00 CST",
      entry_mins_cst: 870,
      exit_mins_cst: 900,
      spot_entry: 5960.0,
      spot_exit: 5965.0,
      entry_price: 3.55,
      exit_value: 0.0,
      max_risk_contract: 700.0,
      limit_pnl: 350.0,
      natural_pnl: 330.0,
      cumulative_limit_pnl: 350.0,
      exit_reason: "CASH_SETTLED",
      is_win: true,
      detail_note: "Pack H-Clean A",
    },
  ],
};

describe("HistoricalConsolidatedAlertsPage", () => {
  it("registers Consolidated Alerts group with Simulated and Historical sub-links", () => {
    const grp = NAV_SECTIONS.find((s) => s.id === "consolidated-alerts-group");
    expect(grp).toBeDefined();
    expect(grp?.title).toBe("Consolidated Alerts");
    expect(grp?.items.map((i) => i.href)).toEqual([
      "/simulated-consolidated-alerts",
      "/historical-consolidated-alerts",
    ]);
  });

  it("renders Quarterly & Monthly breakdowns, Peak Concurrent Risk, Strategy Attribution, and supports live month & strategy filtering", async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true,
      json: async () => MOCK_CONSOLIDATED_BT,
    }));
    vi.stubGlobal("fetch", fetchMock);

    render(<HistoricalConsolidatedAlertsPage />);

    await waitFor(() => {
      expect(screen.getByText(/Quarterly P&L Breakdown \(1 Contract\)/i)).toBeInTheDocument();
    });

    expect(
      screen.getByText(/Monthly P&L Breakdown \(Click Month to Filter Trade Log\)/i)
    ).toBeInTheDocument();
    expect(screen.getByText(/Peak Concurrent Capital \/ Overlap Risk/i)).toBeInTheDocument();
    expect(screen.getByText("$1,550")).toBeInTheDocument();
    expect(screen.getByText("5980P / 6000P+C / 6020C (20w)")).toBeInTheDocument();
    expect(screen.getByText("5950/5940P (10w)")).toBeInTheDocument();

    // Click 2026-11 month tile to filter trade log
    fireEvent.click(screen.getByRole("button", { name: /2026-11/i }));
    expect(screen.getByText("5950/5940P (10w)")).toBeInTheDocument();
    expect(screen.queryByText("5980P / 6000P+C / 6020C (20w)")).not.toBeInTheDocument();

    // Replay Day link points to simulated consolidated alerts with ?date=
    const replayLink = screen.getByRole("link", { name: /Replay Day/i });
    expect(replayLink).toHaveAttribute("href", "/simulated-consolidated-alerts?date=2026-11-18");
  });
});
