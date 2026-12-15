import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import LiveLongStranglesPage from "@/app/long-strangles/page";
import HistoricalLongStranglesPage from "@/app/historical-long-strangles/page";

vi.mock("@/components/SessionTimeBar", () => ({
  SessionTimeBar: () => <div data-testid="session-time-bar" />,
}));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("Long Strangles (Month-End) Pages", () => {
  it("renders Live Long Strangles desk with both Primary 10:30 and Bonus 14:45 tranches", async () => {
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      json: async () => ({
        ticker: "SPX",
        timestamp_cst: "10:30:00 CST",
        session_date: "2026-11-30",
        data_source: "LIVE_FEED",
        is_month_end: true,
        is_quarter_end: false,
        next_month_end_date: "2026-11-30",
        next_month_end_is_quarter_end: false,
        days_until_next_month_end: 0,
        spot: 7350.0,
        vix: 18.2,
        vix1d: 16.0,
        net_gex_0dte_b: -4.25,
        mtd_ret_pct: -1.2,
        state: "ACTIONABLE",
        state_reason: "Month-End Rebalance Day",
        primary_1030: {
          tranche: "PRIMARY_1030",
          label: "Primary Retail Pick (10:30 CST · Plan 2B: No-FOMC · No POS-GEX Pin)",
          entry_window_cst: "10:30–10:34 CST",
          state: "ACTIONABLE",
          state_reason: "Primary 10:30 entry window LIVE",
          eligible_today: true,
          is_fired: false,
          gates: [{ key: "month_end", label: "Month-End Trading Day", status: "PASS", value: "ACTIVE", detail: "Active" }],
          preview_signal: null,
          triggered_alert: null,
        },
        bonus_1445: {
          tranche: "BONUS_1445",
          label: "Ultra-Low-Cost Bonus (14:45 CST · Plan 2B: Non-QE · IV≤1.8× · No Neg-GEX Up-Mo)",
          entry_window_cst: "14:45–14:48 CST",
          state: "READY_BEFORE_WINDOW",
          state_reason: "Waiting for 14:45 CST",
          eligible_today: true,
          is_fired: false,
          gates: [{ key: "non_quarter_end", label: "Non-Quarter-End Month", status: "PASS", value: "Non-QE", detail: "Active" }],
          preview_signal: null,
          triggered_alert: null,
        },
        triggered_alerts: [],
        notes: ["Plan 2B 5Y Natural Parity"],
      }),
    } as Response);

    render(<LiveLongStranglesPage />);
    await waitFor(() => {
      expect(screen.getByText(/Long Strangles \(Month-End\) — Live Desk/i)).toBeInTheDocument();
      expect(screen.getByText(/Primary Retail Pick \(10:30 CST · Plan 2B: No-FOMC/i)).toBeInTheDocument();
      expect(screen.getByText(/Ultra-Low-Cost Bonus \(14:45 CST · Plan 2B: Non-QE/i)).toBeInTheDocument();
      expect(screen.getByText(/-4.25B/)).toBeInTheDocument();
      expect(screen.getByText(/-1.20%/)).toBeInTheDocument();
    });
  });

  it("renders Historical Long Strangles backtest with Plan 2B payload and filters blotter by WIN/LOSS", async () => {
    const fetchSpy = vi.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      json: async () => ({
        ticker: "SPX",
        start_date: "2022-01-01",
        end_date: "2026-12-31",
        available_start_date: "2022-01-31",
        available_end_date: "2026-11-30",
        tranche_mode: "BOTH",
        structure_mode: "STRANGLE_25D",
        primary_exit_mode: "TP_200_BE",
        primary_skip_fomc: true,
        primary_skip_pos_gex_pin: true,
        primary_pos_gex_min_b: 1.0,
        bonus_exit_mode: "HTC",
        bonus_skip_quarter_end: true,
        bonus_skip_fomc: true,
        bonus_max_spread_pct: 10.0,
        bonus_max_iv_vix_ratio: 1.8,
        bonus_skip_neg_gex_up_month: true,
        bonus_up_month_mtd_pct: 1.5,
        summary: {
          total_month_end_days: 55,
          quarter_end_days: 17,
          non_quarter_end_days: 38,
          total_trades: 2,
          wins: 1,
          losses: 1,
          win_rate_pct: 50.0,
          avg_debit_natural: 670,
          avg_debit_mid: 650,
          total_natural_pnl: 1200,
          total_mid_pnl: 1300,
          roi_natural_pct: 89.5,
          profit_factor_natural: 3.0,
          profit_factor_mid: 3.2,
          max_drawdown_natural: 600,
          t_stat_natural: 4.01,
          t_stat_mid: 4.15,
          green_years: 5,
          total_years: 5,
          max_consecutive_losses: 1,
          primary_1030: {
            trades: 1, wins: 1, losses: 0, win_rate_pct: 100, avg_debit_natural: 950,
            total_natural_pnl: 1800, total_mid_pnl: 1850, roi_natural_pct: 189.5,
            profit_factor_natural: 99, profit_factor_mid: 99, max_drawdown_natural: 0,
            t_stat_natural: 3.0, green_years: 1, total_years: 1,
          },
          bonus_1445: {
            trades: 1, wins: 0, losses: 1, win_rate_pct: 0, avg_debit_natural: 390,
            total_natural_pnl: -600, total_mid_pnl: -550, roi_natural_pct: -100,
            profit_factor_natural: 0, profit_factor_mid: 0, max_drawdown_natural: 600,
            t_stat_natural: 3.22, green_years: 0, total_years: 1,
          },
          quarter_end_stats: {
            trades: 0, wins: 0, losses: 0, win_rate_pct: 0, avg_debit_natural: 0,
            total_natural_pnl: 0, total_mid_pnl: 0, roi_natural_pct: 0,
            profit_factor_natural: 0, profit_factor_mid: 0, max_drawdown_natural: 0,
            t_stat_natural: 0, green_years: 0, total_years: 0,
          },
          non_quarter_end_stats: {
            trades: 2, wins: 1, losses: 1, win_rate_pct: 50, avg_debit_natural: 670,
            total_natural_pnl: 1200, total_mid_pnl: 1300, roi_natural_pct: 89.5,
            profit_factor_natural: 3, profit_factor_mid: 3.2, max_drawdown_natural: 600,
            t_stat_natural: 4.01, green_years: 1, total_years: 1,
          },
        },
        yearly: [{ period: "2026", trades: 2, wins: 1, limit_pnl: 1300, natural_pnl: 1200 }],
        monthly: [],
        equity_curve: [
          { date: "2026-10-30", daily_limit_pnl: 1850, cumulative_limit_pnl: 1850, cumulative_natural_pnl: 1800 },
          { date: "2026-11-30", daily_limit_pnl: -550, cumulative_limit_pnl: 1300, cumulative_natural_pnl: 1200 },
        ],
        trades: [
          {
            date: "2026-11-30", tranche: "BONUS_1445", tranche_label: "Bonus 14:45 CST",
            structure_mode: "STRANGLE_25D", is_quarter_end: false, entry_time_cst: "14:45",
            exit_time_cst: "15:00", exit_reason: "CASH_SETTLED", spot_at_entry: 7350, settle_spot: 7351,
            realized_move_pct: 0.01, implied_move_pct: 0.2, vix: 18, call_strike: 7365, put_strike: 7335,
            debit_natural: 390, debit_mid: 370, exit_value_natural: 0, exit_value_mid: 0,
            natural_pnl: -600, mid_pnl: -550, roi_natural_pct: -100, mfe_pct: 10,
            cumulative_natural_pnl: 1200, is_win: false,
          },
          {
            date: "2026-10-30", tranche: "PRIMARY_1030", tranche_label: "Primary 10:30 CST",
            structure_mode: "STRANGLE_25D", is_quarter_end: false, entry_time_cst: "10:30",
            exit_time_cst: "13:40", exit_reason: "TP_+200%", spot_at_entry: 7200, settle_spot: 7280,
            realized_move_pct: 1.1, implied_move_pct: 0.5, vix: 17, call_strike: 7230, put_strike: 7170,
            debit_natural: 950, debit_mid: 930, exit_value_natural: 2850, exit_value_mid: 2850,
            natural_pnl: 1800, mid_pnl: 1850, roi_natural_pct: 189.5, mfe_pct: 205,
            cumulative_natural_pnl: 1800, is_win: true,
          },
        ],
      }),
    } as Response);

    render(<HistoricalLongStranglesPage />);
    await waitFor(() => {
      expect(screen.getByText(/Settled Month-End Trade Blotter \(2 of 2\)/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "WIN" }));
    expect(screen.getByText(/Settled Month-End Trade Blotter \(1 of 2\)/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "LOSS" }));
    expect(screen.getByText(/Settled Month-End Trade Blotter \(1 of 2\)/i)).toBeInTheDocument();

    // Verify Plan 2B Live Parity Lock payload sent to backend
    const body = JSON.parse(String(fetchSpy.mock.calls[0]?.[1]?.body ?? "{}"));
    expect(body).toMatchObject({
      primary_exit_mode: "TP_200_BE",
      primary_skip_fomc: true,
      primary_skip_pos_gex_pin: true,
      bonus_max_iv_vix_ratio: 1.8,
      bonus_skip_neg_gex_up_month: true,
    });
  });
});
