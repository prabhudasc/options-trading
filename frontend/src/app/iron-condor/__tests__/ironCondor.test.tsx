import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi, beforeEach } from "vitest";
import LiveIronCondorPage from "@/app/iron-condor/page";
import HistoricalIronCondorPage from "@/app/historical-iron-condor/page";

vi.mock("@/components/SessionTimeBar", () => ({
  SessionTimeBar: () => <div data-testid="session-time-bar" />,
}));

vi.mock("@/components/TradingDatePicker", () => ({
  TradingDatePicker: ({ value }: { value: string }) => <input data-testid="date-picker" value={value} readOnly />,
  getLastTradingDayBefore: () => "2026-12-10",
}));

class MockWebSocket {
  onopen: (() => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  close() {}
}

describe("Iron Condor standalone pages", () => {
  beforeEach(() => {
    vi.stubGlobal("WebSocket", MockWebSocket);
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string) => {
        if (String(url).includes("/api/iron-condor/readiness")) {
          return {
            ok: true,
            json: async () => ({
              session_date: "2026-12-11",
              time_cst: "09:40:00 CST",
              ticker: "SPX",
              spot: 7050.0,
              vix: 16.2,
              vix1d: 13.8,
              is_contango: true,
              morning_eff_ratio: 0.14,
              g3_all_clear: true,
              gates: [
                { key: "fomc", label: "Not FOMC Day", status: "PASS", value: "CLEAR", detail: "Clear" },
                { key: "thursday", label: "Not Thursday (G3)", status: "PASS", value: "CLEAR", detail: "Clear" },
                { key: "month_end", label: "Not Month-End (G3)", status: "PASS", value: "CLEAR", detail: "Clear" },
                { key: "nfp_morning", label: "Not NFP 1st Fri (G3+)", status: "PASS", value: "CLEAR", detail: "Clear" },
                { key: "eff_ratio", label: "Morning EffRatio ≤ 0.28 (G3)", status: "PASS", value: "0.14", detail: "Current EffR 0.14" },
                { key: "cushion", label: "Wing Cushion ≥ 0.40% (G3)", status: "PASS", value: "0.71%", detail: "Nearest short 0.71% OTM" },
                { key: "afternoon_morning_range", label: "Aft 09:45 Range Intact (G3+)", status: "PASS", value: "INTACT", detail: "Spot 7050 inside 09:45 ref" },
                { key: "afternoon_vix_surge", label: "Aft ΔVIX ≤ +1.00 (G3+)", status: "PASS", value: "+0.10", detail: "VIX +0.10 from 16.10 open" },
              ],
            }),
          };
        }
        return {
          ok: true,
          json: async () => ({
            session_date: "2026-12-11",
            available_dates: ["2026-12-11"],
            status: {
              active: true,
              feed_active: true,
              execution_mode: "HYBRID",
              strategy_mode: "BOTH",
              tickers: {
                SPX: {
                  ticker: "SPX",
                  spot: 7050.0,
                  vix: 16.2,
                  vix1d: 13.8,
                  macro_regime: "MEAN_REVERSION",
                  sub_regime: "POS_GEX",
                },
              },
            },
            alerts: [
              {
                id: 1,
                trade_date: "2026-12-11",
                ticker: "SPX",
                strategy: "IRON_CONDOR",
                contract: "SPX 7000/6990P · 7100/7110C",
                expiration: "2026-12-11",
                status: "OPEN",
                triggered_at: "2026-12-11T15:45:00+00:00",
                closed_at: null,
                ticker_price_at_alert: 7050.0,
                entry_price: 1.85,
                exit_price: null,
                exit_reason: null,
                profit_loss: null,
                profit_loss_contract: null,
                profit_loss_pct: null,
                macro_regime: "MEAN_REVERSION",
                sub_regime: "POS_GEX",
              },
              {
                id: 2,
                trade_date: "2026-12-11",
                ticker: "SPX",
                strategy: "LONG_CALL",
                contract: "SPX 7060C",
                expiration: "2026-12-11",
                status: "OPEN",
                triggered_at: "2026-12-11T15:15:00+00:00",
                closed_at: null,
                ticker_price_at_alert: 7045.0,
                entry_price: 8.5,
                exit_price: null,
                exit_reason: null,
                profit_loss: null,
                profit_loss_contract: null,
                profit_loss_pct: null,
                macro_regime: "MEAN_REVERSION",
                sub_regime: "POS_GEX",
              },
            ],
            summary: {
              total_days_scanned: 1,
              total_trades: 2,
              skipped_days: 0,
              wins: 1,
              losses: 1,
              win_rate_pct: 50,
              avg_credit_limit: 1.45,
              avg_credit_natural: 1.3,
              avg_max_risk_contract: 855,
              total_limit_pnl: -720.4,
              total_natural_pnl: -750.4,
              avg_trade_limit_pnl: -360.2,
              profit_factor: 0.17,
              profit_factor_natural: 0.15,
              max_drawdown: 865.2,
              t_stat: -0.7,
              green_years: 0,
              total_years: 1,
              green_months: 0,
              total_months: 1,
              max_consecutive_losses: 1,
              morning: { trades: 1, wins: 1, win_rate_pct: 100, avg_credit_limit: 1.5, limit_pnl: 144.8, natural_pnl: 129.8, profit_factor: 99.9, t_stat: 0 },
              afternoon: { trades: 1, wins: 0, win_rate_pct: 0, avg_credit_limit: 1.4, limit_pnl: -865.2, natural_pnl: -880.2, profit_factor: 0, t_stat: 0 },
            },
            yearly: [],
            monthly: [],
            equity_curve: [],
            trades: [
              {
                date: "2026-12-10",
                tranche: "MORNING",
                entry_time_cst: "09:45",
                exit_time_cst: "15:00",
                exit_reason: "CASH_SETTLED",
                spot_entry: 7000,
                settle_spot: 7005,
                vix: 16,
                vix1d: 13.5,
                net_gex: 5e8,
                is_pos_gex: true,
                is_contango: true,
                put_long_strike: 6940,
                put_short_strike: 6950,
                call_short_strike: 7050,
                call_long_strike: 7060,
                put_short_delta: -0.13,
                call_short_delta: 0.13,
                wing_width: 10,
                credit_limit: 1.5,
                credit_natural: 1.35,
                max_risk_contract: 850,
                exit_cost_limit: 0,
                exit_cost_natural: 0,
                limit_pnl: 144.8,
                natural_pnl: 129.8,
                cumulative_limit_pnl: 144.8,
                is_win: true,
              },
              {
                date: "2026-12-09",
                tranche: "AFTERNOON",
                entry_time_cst: "12:45",
                exit_time_cst: "15:00",
                exit_reason: "CASH_SETTLED",
                spot_entry: 7000,
                settle_spot: 7070,
                vix: 18,
                vix1d: 17,
                net_gex: -2e8,
                is_pos_gex: false,
                is_contango: true,
                put_long_strike: 6940,
                put_short_strike: 6950,
                call_short_strike: 7050,
                call_long_strike: 7060,
                put_short_delta: -0.15,
                call_short_delta: 0.15,
                wing_width: 10,
                credit_limit: 1.4,
                credit_natural: 1.25,
                max_risk_contract: 860,
                exit_cost_limit: 10,
                exit_cost_natural: 10,
                limit_pnl: -865.2,
                natural_pnl: -880.2,
                cumulative_limit_pnl: -720.4,
                is_win: false,
              },
            ],
          }),
        };
      })
    );
  });

  it("renders Live Iron Condor with G3+ 8-gate checklist, IC-only alerts, and cushion monitor", async () => {
    render(<LiveIronCondorPage />);
    expect(await screen.findByText("Live Iron Condor")).toBeInTheDocument();
    expect(await screen.findByText("G3+ ALL CLEAR")).toBeInTheDocument();
    expect(await screen.findByText(/Active Iron Condor Cushion Monitor/)).toBeInTheDocument();
    expect(screen.queryByText("SPX 7060C")).not.toBeInTheDocument();
  });

  it("renders Historical Iron Condor with G3+/G4+/Baseline presets, G3+ controls, and WIN/LOSS/ALL blotter filter", async () => {
    render(<HistoricalIronCondorPage />);
    expect(await screen.findByText("Historical Iron Condor")).toBeInTheDocument();
    expect(screen.getByText(/G3\+ Default/)).toBeInTheDocument();
    expect(screen.getByText(/G4\+ Contango/)).toBeInTheDocument();
    expect(screen.getByText(/Baseline/)).toBeInTheDocument();
    expect(screen.getByText("Skip NFP (1st Fri)")).toBeInTheDocument();
    expect(screen.getByText("Aft No Morn Breach")).toBeInTheDocument();
    expect(screen.getByText("Multi-Year Backtest")).toBeInTheDocument();
    expect(screen.getByText("Live SQLite Archive")).toBeInTheDocument();

    expect(await screen.findByText("2026-12-10")).toBeInTheDocument();
    expect(screen.getByText("2026-12-09")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "WIN (1)" }));
    expect(screen.getByText("2026-12-10")).toBeInTheDocument();
    expect(screen.queryByText("2026-12-09")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "LOSS (1)" }));
    expect(screen.getByText("2026-12-09")).toBeInTheDocument();
    expect(screen.queryByText("2026-12-10")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "ALL (2)" }));
    expect(screen.getByText("2026-12-10")).toBeInTheDocument();
    expect(screen.getByText("2026-12-09")).toBeInTheDocument();
  });
});
