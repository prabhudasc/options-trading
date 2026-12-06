import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import WeeklyMonthlyOtmBacktestPage from "@/app/backtest-range/page";
import { NAV_SECTIONS } from "@/config/navigation";

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function createNdjsonStream(events: unknown[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  const payload = events.map((ev) => `${JSON.stringify(ev)}\n`).join("");
  return new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(encoder.encode(payload));
      controller.close();
    },
  });
}

describe("WeeklyMonthlyOtmBacktestPage", () => {
  it("registers Weekly/Monthly OTM Backtest under the Replay & Backtest navigation group", () => {
    const group = NAV_SECTIONS.find((s) => s.id === "replay-backtest-group");
    const rangeItem = group?.items.find((i) => i.href === "/backtest-range");
    expect(rangeItem).toBeDefined();
    expect(rangeItem?.fullLabel).toBe("Weekly/Monthly OTM Backtest");
  });

  it("supports presets, streams daily results, and filters trades by clicked day", async () => {
    const events = [
      {
        type: "start",
        ticker: "SPX",
        start_date: "2026-11-24",
        end_date: "2026-11-25",
        interval: "1m",
        regime_mode: "CALM_CONTANGO_ONLY",
        total_days: 2,
        dates: ["2026-11-24", "2026-11-25"],
      },
      {
        type: "day",
        index: 1,
        total_days: 2,
        day: {
          date: "2026-11-24",
          status: "ok",
          cached: true,
          reason: null,
          total_trades: 1,
          wins: 1,
          losses: 0,
          win_rate_pct: 100.0,
          net_pnl: 2.5,
          net_pnl_contract: 250.0,
          cumulative_pnl: 2.5,
          cumulative_pnl_contract: 250.0,
          dominant_regime: "MEAN_REVERSION",
          dominant_sub_regime: "POS_GEX + CALM_CONTANGO",
        },
        trades: [
          {
            ticker: "SPX",
            strategy: "LONG_CALL",
            contract: "SPX 6005 C",
            expiration: "2026-11-24",
            strike: 6005,
            delta: 0.28,
            ticker_price_at_alert: 5992.5,
            entry_price: 5.0,
            exit_price: 7.5,
            profit_loss: 2.5,
            profit_loss_pct: 50.0,
            profit_loss_contract: 250.0,
            entry_time_et: "09:05 CST",
            exit_time_et: "09:20 CST",
            exit_reason: "TAKE_PROFIT",
            entry_epoch: 1795532700,
            exit_epoch: 1795533600,
            exit_spot: 5998.0,
            conviction_score: 88,
            signal_reasons: ["EMA9/21/50", "Mom +1.6ATR"],
            panic_mode: false,
            regime: "MEAN_REVERSION",
            sub_regime: "POS_GEX + CALM_CONTANGO",
            trade_date: "2026-11-24",
          },
        ],
      },
      {
        type: "day",
        index: 2,
        total_days: 2,
        day: {
          date: "2026-11-25",
          status: "ok",
          cached: false,
          reason: null,
          total_trades: 1,
          wins: 0,
          losses: 1,
          win_rate_pct: 0.0,
          net_pnl: -1.75,
          net_pnl_contract: -175.0,
          cumulative_pnl: 0.75,
          cumulative_pnl_contract: 75.0,
          dominant_regime: "TREND_VOLATILE",
          dominant_sub_regime: "NEG_GEX + CALM_CONTANGO",
        },
        trades: [
          {
            ticker: "SPX",
            strategy: "LONG_PUT",
            contract: "SPX 5970 P",
            expiration: "2026-11-25",
            strike: 5970,
            delta: -0.28,
            ticker_price_at_alert: 5978.0,
            entry_price: 5.0,
            exit_price: 3.25,
            profit_loss: -1.75,
            profit_loss_pct: -35.0,
            profit_loss_contract: -175.0,
            entry_time_et: "09:35 CST",
            exit_time_et: "09:50 CST",
            exit_reason: "STOP_LOSS",
            entry_epoch: 1795620900,
            exit_epoch: 1795621800,
            exit_spot: 5984.0,
            conviction_score: 74,
            signal_reasons: ["GEX-Aligned"],
            panic_mode: false,
            regime: "TREND_VOLATILE",
            sub_regime: "NEG_GEX + CALM_CONTANGO",
            trade_date: "2026-11-25",
          },
        ],
      },
      {
        type: "complete",
        summary: {
          completed_days: 2,
          skipped_days: 0,
          error_days: 0,
          trading_days_with_trades: 2,
          winning_days: 1,
          losing_days: 1,
          total_trades: 2,
          wins: 1,
          losses: 1,
          win_rate_pct: 50.0,
          profit_factor: 1.43,
          expectancy: 0.38,
          max_drawdown: 1.75,
          max_drawdown_contract: 175.0,
          tp_hits: 1,
          sl_hits: 1,
          trailing_stops: 0,
          time_stops: 0,
          eod_closes: 0,
          net_pnl: 0.75,
          net_pnl_contract: 75.0,
        },
        regime_breakdown: [
          {
            sub_regime: "POS_GEX + CALM_CONTANGO",
            regime: "MEAN_REVERSION",
            trades: 1,
            wins: 1,
            losses: 0,
            win_rate_pct: 100.0,
            profit_factor: 99.99,
            net_pnl: 2.5,
            net_pnl_contract: 250.0,
          },
          {
            sub_regime: "NEG_GEX + CALM_CONTANGO",
            regime: "TREND_VOLATILE",
            trades: 1,
            wins: 0,
            losses: 1,
            win_rate_pct: 0.0,
            profit_factor: 0.0,
            net_pnl: -1.75,
            net_pnl_contract: -175.0,
          },
        ],
      },
    ];

    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      body: createNdjsonStream(events),
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<WeeklyMonthlyOtmBacktestPage />);

    // Verify quick presets render cleanly and adjust date range
    expect(screen.getByRole("button", { name: "1D" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "1W (5D)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "1M (20D)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "3M (65D)" })).toBeInTheDocument();

    // Strategy Mode defaults to Iron Condor (0DTE); switch to Long OTM to verify Execution Mode & OTM streaming
    const stratGroup = screen.getByRole("group", { name: "Strategy Mode" });
    expect(stratGroup).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Iron Condor (0DTE)" })).toHaveAttribute(
      "aria-pressed",
      "true"
    );
    fireEvent.click(screen.getByRole("button", { name: "Long OTM" }));

    const execGroup = screen.getByRole("group", { name: "Execution Mode" });
    expect(execGroup).toBeInTheDocument();
    const hybridBtn = screen.getByRole("button", { name: "Hybrid 1m/5s" });
    const pureBtn = screen.getByRole("button", { name: "Pure 1m" });
    expect(hybridBtn).toHaveAttribute("aria-pressed", "true");
    expect(pureBtn).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(screen.getByRole("button", { name: "1M (20D)" }));
    fireEvent.click(screen.getByRole("button", { name: "Run Range Backtest" }));

    await waitFor(() => {
      expect(screen.getByText("Regime Performance Breakdown")).toBeInTheDocument();
    });

    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/api/backtest/long-otm/range-stream"),
      expect.objectContaining({
        method: "POST",
        body: expect.stringContaining('"strategy_mode":"LONG_OTM"'),
      })
    );
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/api/backtest/long-otm/range-stream"),
      expect.objectContaining({
        method: "POST",
        body: expect.stringContaining('"execution_mode":"HYBRID"'),
      })
    );

    // Switch execution mode to Pure 1m cleanly
    fireEvent.click(pureBtn);
    expect(pureBtn).toHaveAttribute("aria-pressed", "true");
    expect(hybridBtn).toHaveAttribute("aria-pressed", "false");

    // Scorecard, Equity chart, Regime breakdown, Daily P&L, and Trades table columns
    expect(screen.getByText("Daily P&L Breakdown")).toBeInTheDocument();
    expect(screen.getByLabelText("Range Backtest Equity and Daily PnL Chart")).toBeInTheDocument();
    expect(screen.getAllByRole("columnheader", { name: "Date" })).toHaveLength(2);
    expect(screen.getByRole("columnheader", { name: "Regime" })).toBeInTheDocument();
    expect(screen.getByText("6005 C")).toBeInTheDocument();
    expect(screen.getByText("5970 P")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export CSV" })).toBeInTheDocument();

    // Click 2026-11-24 row in Daily P&L table to filter trades to that date only
    const dateCells = screen.getAllByText("2026-11-24");
    const tableRowCell = dateCells.find((el) => el.closest("tbody"));
    expect(tableRowCell).toBeDefined();
    fireEvent.click(tableRowCell!);
    expect(screen.getByText("6005 C")).toBeInTheDocument();
    expect(screen.queryByText("5970 P")).not.toBeInTheDocument();

    // Switch equity chart to Daily P&L bar view cleanly
    fireEvent.click(screen.getByRole("button", { name: "Daily P&L" }));
    expect(screen.getByText("Daily Net P&L Breakdown (1 Contract)")).toBeInTheDocument();
  });
});
