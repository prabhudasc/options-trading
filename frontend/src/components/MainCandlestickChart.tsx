"use client";

import { useEffect, useRef } from "react";
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  LineStyle,
  createChart,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { formatCstAxisTime } from "@/lib/timezone";
import type { CandleBar, CandleInterval, MarketStatePayload, TickerSymbol } from "@/types/market";

interface MainCandlestickChartProps {
  ticker: TickerSymbol;
  interval: CandleInterval;
  onSelectInterval: (iv: CandleInterval) => void;
  candles: CandleBar[];
  marketState: MarketStatePayload | null;
}

export function MainCandlestickChart({
  ticker,
  interval,
  onSelectInterval,
  candles,
  marketState,
}: MainCandlestickChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const priceLinesRef = useRef<IPriceLine[]>([]);
  const hasFitRef = useRef<boolean>(false);

  // Initialize TradingView Lightweight Charts v5 instance
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = createChart(el, {
      layout: {
        background: { type: ColorType.Solid, color: "#0b111b" },
        textColor: "#94a3b8",
        fontFamily: "var(--font-jetbrains-mono), monospace",
        fontSize: 11,
      },
      grid: {
        vertLines: { color: "rgba(30, 41, 59, 0.45)" },
        horzLines: { color: "rgba(30, 41, 59, 0.45)" },
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: "#475569", labelBackgroundColor: "#1e293b" },
        horzLine: { color: "#475569", labelBackgroundColor: "#1e293b" },
      },
      localization: {
        timeFormatter: (time: Time) => `${formatCstAxisTime(Number(time))} CST`,
      },
      rightPriceScale: {
        borderColor: "#1e293b",
        scaleMargins: { top: 0.12, bottom: 0.12 },
      },
      timeScale: {
        borderColor: "#1e293b",
        timeVisible: true,
        secondsVisible: false,
        tickMarkFormatter: (time: Time) => formatCstAxisTime(Number(time)),
      },
      width: el.clientWidth,
      height: 450,
    });

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: "#10b981",
      downColor: "#f43f5e",
      borderUpColor: "#10b981",
      borderDownColor: "#f43f5e",
      wickUpColor: "#10b981",
      wickDownColor: "#f43f5e",
    });

    chartRef.current = chart;
    seriesRef.current = candleSeries;
    hasFitRef.current = false;

    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        chart.applyOptions({ width: Math.floor(entry.contentRect.width) });
      }
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
      priceLinesRef.current = [];
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
    };
  }, []);

  // Reset initial viewport fit when switching ticker or timeframe
  useEffect(() => {
    hasFitRef.current = false;
  }, [ticker, interval]);

  // Push 1m/5m candlestick data
  useEffect(() => {
    const series = seriesRef.current;
    const chart = chartRef.current;
    if (!series || !chart || candles.length === 0) return;

    const formatted = candles.map((bar) => ({
      time: bar.time as UTCTimestamp,
      open: bar.open,
      high: bar.high,
      low: bar.low,
      close: bar.close,
    }));

    series.setData(formatted);
    if (!hasFitRef.current) {
      chart.timeScale().fitContent();
      hasFitRef.current = true;
    }
  }, [candles]);

  // Update Call Wall, Put Wall, Gamma Flip, and Expected Move horizontal price lines
  useEffect(() => {
    const series = seriesRef.current;
    if (!series || !marketState) return;

    for (const line of priceLinesRef.current) {
      try {
        series.removePriceLine(line);
      } catch {
        // Ignore stale handle
      }
    }
    priceLinesRef.current = [];

    const { gex, spot } = marketState;
    const emUpper = Number((spot + gex.expected_move).toFixed(2));
    const emLower = Number((spot - gex.expected_move).toFixed(2));

    const specs = [
      {
        price: gex.call_wall,
        color: "#10b981",
        lineWidth: 2 as const,
        lineStyle: LineStyle.Dashed,
        title: `CALL WALL ${gex.call_wall.toFixed(0)}`,
      },
      {
        price: gex.put_wall,
        color: "#f43f5e",
        lineWidth: 2 as const,
        lineStyle: LineStyle.Dashed,
        title: `PUT WALL ${gex.put_wall.toFixed(0)}`,
      },
      {
        price: gex.gamma_flip,
        color: "#f59e0b",
        lineWidth: 2 as const,
        lineStyle: LineStyle.Dotted,
        title: `γ FLIP ${gex.gamma_flip.toFixed(1)}`,
      },
      {
        price: emUpper,
        color: "#38bdf8",
        lineWidth: 1 as const,
        lineStyle: LineStyle.SparseDotted,
        title: `+EM ${emUpper.toFixed(1)}`,
      },
      {
        price: emLower,
        color: "#38bdf8",
        lineWidth: 1 as const,
        lineStyle: LineStyle.SparseDotted,
        title: `-EM ${emLower.toFixed(1)}`,
      },
    ];

    priceLinesRef.current = specs.map((spec) =>
      series.createPriceLine({
        price: spec.price,
        color: spec.color,
        lineWidth: spec.lineWidth,
        lineStyle: spec.lineStyle,
        axisLabelVisible: true,
        title: spec.title,
      })
    );
  }, [marketState]);

  const lastBar = candles.length > 0 ? candles[candles.length - 1] : null;
  const gex = marketState?.gex ?? null;

  return (
    <section className="flex flex-col rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
      {/* Chart Panel Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-3">
          <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
            {ticker} Price Action &amp; Dealer Microstructure
          </h2>

          {/* 1m / 5m Timeframe Switcher */}
          <div className="flex rounded border border-slate-800 bg-[#070b11] p-0.5">
            {(["1m", "5m"] as CandleInterval[]).map((iv) => (
              <button
                key={iv}
                onClick={() => onSelectInterval(iv)}
                className={`rounded px-2.5 py-0.5 font-mono-num text-[11px] font-semibold transition-colors ${
                  interval === iv
                    ? "bg-sky-500/20 text-sky-300"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {iv}
              </button>
            ))}
          </div>

          {lastBar && (
            <div className="hidden xl:flex items-center gap-2.5 font-mono-num text-[11px] text-slate-400">
              <span>
                O <strong className="text-slate-200">{lastBar.open.toFixed(2)}</strong>
              </span>
              <span>
                H <strong className="text-emerald-400">{lastBar.high.toFixed(2)}</strong>
              </span>
              <span>
                L <strong className="text-rose-400">{lastBar.low.toFixed(2)}</strong>
              </span>
              <span>
                C <strong className="text-white">{lastBar.close.toFixed(2)}</strong>
              </span>
            </div>
          )}
        </div>

        {/* Microstructure Overlay Legend */}
        <div className="flex flex-wrap items-center gap-3 font-mono-num text-[11px]">
          <span className="flex items-center gap-1.5 text-emerald-400">
            <span className="h-0.5 w-3 bg-emerald-400" />
            CW {gex ? gex.call_wall.toFixed(0) : "--"}
          </span>
          <span className="flex items-center gap-1.5 text-rose-400">
            <span className="h-0.5 w-3 bg-rose-400" />
            PW {gex ? gex.put_wall.toFixed(0) : "--"}
          </span>
          <span className="flex items-center gap-1.5 text-amber-400">
            <span className="h-0.5 w-3 bg-amber-400" />
            FLIP {gex ? gex.gamma_flip.toFixed(1) : "--"}
          </span>
          <span className="flex items-center gap-1.5 text-sky-400">
            <span className="h-0.5 w-3 bg-sky-400" />
            EM ±{gex ? gex.expected_move.toFixed(1) : "--"}
          </span>
        </div>
      </div>

      {/* TradingView Lightweight Charts Canvas */}
      <div className="relative w-full bg-[#0b111b] px-1 py-1">
        <div ref={containerRef} className="w-full" />
      </div>
    </section>
  );
}
