import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import OtmBacktestPage from "@/app/backtest/page";
import { buildTradeMarkers, resampleCandles } from "@/components/BacktestChart";
import type { CandleBar, LongOtmTradeRow } from "@/types/market";

const chartMocks = vi.hoisted(() => ({
  setMarkers: vi.fn(),
  setVisibleRange: vi.fn(),
  fitContent: vi.fn(),
  createPriceLine: vi.fn(() => ({})),
  removePriceLine: vi.fn(),
  applyOptions: vi.fn(),
}));

vi.mock("lightweight-charts", () => ({
  ColorType: { Solid: "solid" },
  CrosshairMode: { Normal: 0 },
  LineStyle: { Solid: 0, Dotted: 1, Dashed: 2, LargeDashed: 3, SparseDotted: 4 },
  CandlestickSeries: "CandlestickSeries",
  LineSeries: "LineSeries",
  createSeriesMarkers: vi.fn(() => ({
    setMarkers: chartMocks.setMarkers,
    markers: () => [],
  })),
  createChart: vi.fn(() => ({
    addSeries: vi.fn(() => ({
      setData: vi.fn(),
      createPriceLine: chartMocks.createPriceLine,
      removePriceLine: chartMocks.removePriceLine,
      applyOptions: chartMocks.applyOptions,
    })),
    timeScale: vi.fn(() => ({
      fitContent: chartMocks.fitContent,
      setVisibleRange: chartMocks.setVisibleRange,
    })),
    subscribeCrosshairMove: vi.fn(),
    applyOptions: vi.fn(),
    remove: vi.fn(),
  })),
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("OtmBacktestPage", () => {
  it("renders ticker input, date picker, and displays the 5-column OTM backtest results", async () => {
    const mockResponse = {
      ticker: "SPX",
      sim_date: "2026-11-25",
      interval: "1m",
      regime_mode: "TREND_VOLATILE_ONLY",
      total_bars: 5,
      summary: {
        total_trades: 2,
        wins: 1,
        losses: 1,
        win_rate_pct: 50.0,
        tp_hits: 1,
        sl_hits: 1,
        eod_closes: 0,
        net_pnl: 0.75,
        net_pnl_contract: 75.0,
      },
      trades: [
        {
          ticker: "SPX",
          strategy: "LONG_CALL",
          contract: "SPX 6005 C",
          expiration: "2026-11-25",
          strike: 6005.0,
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
          entry_epoch: 1795619100,
          exit_epoch: 1795620000,
          exit_spot: 5998.0,
          conviction_score: 88,
          signal_reasons: ["PANIC-VOL", "EMA9/21/50", "Mom +1.6ATR"],
          panic_mode: true,
          regime: "TREND_VOLATILE",
          sub_regime: "NEG_GEX + PANIC_VOL",
        },
        {
          ticker: "SPX",
          strategy: "LONG_PUT",
          contract: "SPX 5970 P",
          expiration: "2026-11-25",
          strike: 5970.0,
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
          regime: "MEAN_REVERSION",
          sub_regime: "POS_GEX + CALM_CONTANGO",
        },
      ],
      candles: [
        { time: 1795617600, open: 5985.0, high: 5987.0, low: 5984.0, close: 5986.0 },
        { time: 1795619100, open: 5989.0, high: 5993.0, low: 5988.0, close: 5992.5 },
        { time: 1795620000, open: 5994.0, high: 5999.0, low: 5993.0, close: 5998.0 },
        { time: 1795620900, open: 5981.0, high: 5982.0, low: 5977.0, close: 5978.0 },
        { time: 1795621800, open: 5980.0, high: 5985.0, low: 5979.0, close: 5984.0 },
      ],
      indicators: [
        { time: 1795617600, ema9: 5985.2, ema21: 5985.0, twap: 5985.1 },
        { time: 1795619100, ema9: 5988.5, ema21: 5986.8, twap: 5987.0 },
        { time: 1795620000, ema9: 5993.0, ema21: 5989.5, twap: 5990.2 },
        { time: 1795620900, ema9: 5982.0, ema21: 5984.5, twap: 5986.5 },
        { time: 1795621800, ema9: 5981.5, ema21: 5983.8, twap: 5985.9 },
      ],
      session_levels: {
        call_wall: 6035.0,
        put_wall: 5940.0,
        gamma_flip: 5985.0,
      },
    };

    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => mockResponse,
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<OtmBacktestPage />);

    // Verify Ticker text box and TradingDatePicker
    const tickerInput = screen.getByLabelText("Ticker symbol") as HTMLInputElement;
    expect(tickerInput.value).toBe("SPX");
    fireEvent.change(tickerInput, { target: { value: "spx" } });

    const dateTrigger = screen.getByRole("button", { name: "Select trading date" });
    expect(dateTrigger).toBeInTheDocument();

    // Verify Strategy Mode defaults to Iron Condor (0DTE), then switch to Long OTM to verify Execution Mode & OTM flow
    const stratGroup = screen.getByRole("group", { name: "Strategy Mode" });
    expect(stratGroup).toBeInTheDocument();
    const icStratBtn = screen.getByRole("button", { name: "Iron Condor (0DTE)" });
    const otmStratBtn = screen.getByRole("button", { name: "Long OTM" });
    expect(icStratBtn).toHaveAttribute("aria-pressed", "true");
    expect(otmStratBtn).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByText("Hold to 15:00 CST · 10w")).toBeInTheDocument();

    fireEvent.click(otmStratBtn);
    expect(otmStratBtn).toHaveAttribute("aria-pressed", "true");

    // Verify the Calm Contango default regime mode and Hybrid 1m/5s default execution mode buttons are rendered and sent on submit
    expect(screen.getByRole("button", { name: "Calm Contango" })).toBeInTheDocument();
    const execGroup = screen.getByRole("group", { name: "Execution Mode" });
    expect(execGroup).toBeInTheDocument();
    const hybridBtn = screen.getByRole("button", { name: "Hybrid 1m/5s" });
    const pureBtn = screen.getByRole("button", { name: "Pure 1m" });
    expect(hybridBtn).toHaveAttribute("aria-pressed", "true");
    expect(pureBtn).toHaveAttribute("aria-pressed", "false");

    // Run simulation
    fireEvent.click(screen.getByRole("button", { name: "Run Simulation" }));

    await waitFor(() => {
      expect(screen.getByText("50.0%")).toBeInTheDocument();
    });
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/api/backtest/long-otm"),
      expect.objectContaining({
        body: expect.stringContaining('"strategy_mode":"LONG_OTM"'),
      })
    );
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/api/backtest/long-otm"),
      expect.objectContaining({
        body: expect.stringContaining('"execution_mode":"HYBRID"'),
      })
    );

    // Switch to Pure 1m and verify payload updates
    fireEvent.click(pureBtn);
    expect(pureBtn).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: "Run Simulation" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/api/backtest/long-otm"),
        expect.objectContaining({
          body: expect.stringContaining('"execution_mode":"PURE_1M"'),
        })
      );
    });

    // Verify the exact 6 requested columns including Regime
    expect(screen.getByRole("columnheader", { name: "Ticker" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Regime" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Ticker Price at Alert" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Entry Price" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Exit Price" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Profit / Loss" })).toBeInTheDocument();

    // Verify row values & day-trader enhancements (regime badge + inline time + conviction score + PANIC-VOL + TP/SL pills + CSV export)
    expect(screen.getByText("TREND_VOLATILE")).toBeInTheDocument();
    expect(screen.getByText("NEG_GEX + PANIC_VOL")).toBeInTheDocument();
    expect(screen.getByText("MEAN_REVERSION")).toBeInTheDocument();
    expect(screen.getByText("POS_GEX + CALM_CONTANGO")).toBeInTheDocument();
    expect(screen.getByText("6005 C")).toBeInTheDocument();
    expect(screen.getByText("5970 P")).toBeInTheDocument();
    expect(screen.getByText("Score 88")).toBeInTheDocument();
    expect(screen.getByText("PANIC-VOL")).toBeInTheDocument();
    expect(screen.getByText("EMA9/21/50 · Mom +1.6ATR")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sweet Spot (Neg GEX)" })).toBeInTheDocument();
    expect(screen.getByText("$5,992.50")).toBeInTheDocument();
    expect(screen.getByText("$7.50")).toBeInTheDocument();
    expect(screen.getByText("+$2.50")).toBeInTheDocument();
    expect(screen.getByText("-$1.75")).toBeInTheDocument();
    expect(screen.getByText("09:05 CST")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export CSV" })).toBeInTheDocument();

    // Verify Simulated Ticker Chart, Entry/Exit markers, Overlays, and Click-to-Spotlight zoom
    expect(screen.getByText("SPX Simulated Session (2026-11-25)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "EMA / TWAP" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "GEX Walls" })).toBeInTheDocument();
    expect(chartMocks.setMarkers).toHaveBeenCalled();
    const lastMarkers = chartMocks.setMarkers.mock.calls.at(-1)?.[0] as Array<{ text?: string }>;
    expect(lastMarkers.map((m) => m.text)).toEqual([
      "CALL 6005 · S88",
      "TP +$2.50",
      "PUT 5970 · S74",
      "SL -$1.75",
    ]);

    // Clicking first trade row zooms chart & shows spotlight recap bar
    fireEvent.click(screen.getByText("6005 C"));
    expect(chartMocks.setVisibleRange).toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Clear Spotlight" })).toBeInTheDocument();

    // Toggle 5m view without crashing
    fireEvent.click(screen.getByRole("button", { name: "5m" }));
    expect(chartMocks.setMarkers).toHaveBeenCalled();
  });

  it("resamples 1m candles to 5m buckets and keeps markers chronologically sorted", () => {
    const bars: CandleBar[] = [
      { time: 1795617600, open: 100, high: 102, low: 99, close: 101 },
      { time: 1795617660, open: 101, high: 105, low: 100, close: 104 },
      { time: 1795617900, open: 104, high: 106, low: 103, close: 105 },
    ];
    const fiveMin = resampleCandles(bars, "5m");
    expect(fiveMin).toEqual([
      { time: 1795617600, open: 100, high: 105, low: 99, close: 104 },
      { time: 1795617900, open: 104, high: 106, low: 103, close: 105 },
    ]);

    const trades: LongOtmTradeRow[] = [
      {
        ticker: "SPX",
        strategy: "LONG_CALL",
        contract: "SPX 6005 C",
        expiration: "2026-11-25",
        strike: 6005,
        delta: 0.3,
        ticker_price_at_alert: 5990,
        entry_price: 5.0,
        exit_price: 7.5,
        profit_loss: 2.5,
        profit_loss_pct: 50,
        profit_loss_contract: 250,
        entry_time_et: "09:40 ET",
        exit_time_et: "09:45 ET",
        exit_reason: "TAKE_PROFIT",
        entry_epoch: 1795617660,
        exit_epoch: 1795617900,
        conviction_score: 85,
      },
    ];
    const markers = buildTradeMarkers(trades, fiveMin, "5m", 0);
    expect(markers).toHaveLength(2);
    expect(Number(markers[0].time)).toBeLessThanOrEqual(Number(markers[1].time));
    expect(markers[0].size).toBe(2);
  });
});
