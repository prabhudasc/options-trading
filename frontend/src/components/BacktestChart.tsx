"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  LineSeries,
  LineStyle,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { Maximize2, TrendingUp } from "lucide-react";
import { formatCstAxisTime, formatTradeTimeCst } from "@/lib/timezone";
import type {
  BacktestExitReason,
  BacktestIndicatorPoint,
  BacktestSessionLevels,
  CandleBar,
  CandleInterval,
  LongOtmTradeRow,
} from "@/types/market";

export function formatCstTime(epochSec: number): string {
  return formatCstAxisTime(epochSec);
}

export function resampleCandles(candles: CandleBar[], interval: CandleInterval): CandleBar[] {
  if (interval === "1m" || candles.length === 0) {
    return candles;
  }
  const buckets = new Map<number, CandleBar>();
  for (const bar of candles) {
    const bucket = Math.floor(bar.time / 300) * 300;
    const existing = buckets.get(bucket);
    if (!existing) {
      buckets.set(bucket, {
        time: bucket,
        open: bar.open,
        high: bar.high,
        low: bar.low,
        close: bar.close,
      });
    } else {
      existing.high = Math.max(existing.high, bar.high);
      existing.low = Math.min(existing.low, bar.low);
      existing.close = bar.close;
    }
  }
  return Array.from(buckets.values()).sort((a, b) => a.time - b.time);
}

export function resampleIndicators(
  indicators: BacktestIndicatorPoint[],
  interval: CandleInterval
): BacktestIndicatorPoint[] {
  if (interval === "1m" || indicators.length === 0) {
    return indicators;
  }
  const buckets = new Map<number, BacktestIndicatorPoint>();
  for (const pt of indicators) {
    const bucket = Math.floor(pt.time / 300) * 300;
    buckets.set(bucket, {
      time: bucket,
      ema9: pt.ema9,
      ema21: pt.ema21,
      twap: pt.twap,
    });
  }
  return Array.from(buckets.values()).sort((a, b) => a.time - b.time);
}

function snapEpochToCandles(
  epoch: number,
  candles: CandleBar[],
  interval: CandleInterval
): number | null {
  if (candles.length === 0 || epoch <= 0) return null;
  const target = interval === "5m" ? Math.floor(epoch / 300) * 300 : epoch;
  let bestTime = candles[0].time;
  let bestDist = Math.abs(candles[0].time - target);
  for (let i = 1; i < candles.length; i += 1) {
    const dist = Math.abs(candles[i].time - target);
    if (dist < bestDist) {
      bestDist = dist;
      bestTime = candles[i].time;
    }
  }
  return bestTime;
}

function exitMarkerMeta(reason: BacktestExitReason, pnl: number): { color: string; text: string } {
  const sign = pnl >= 0 ? "+" : "-";
  const pnlStr = `${sign}$${Math.abs(pnl).toFixed(2)}`;
  if (reason === "TAKE_PROFIT") {
    return { color: "#10b981", text: `TP ${pnlStr}` };
  }
  if (reason === "TRAILING_STOP") {
    return { color: "#38bdf8", text: `TR ${pnlStr}` };
  }
  if (reason === "TIME_STOP") {
    return { color: "#f59e0b", text: `TIME ${pnlStr}` };
  }
  if (reason === "STOP_LOSS") {
    return { color: "#f43f5e", text: `SL ${pnlStr}` };
  }
  if (reason === "EXPIRATION") {
    return { color: pnl >= 0 ? "#818cf8" : "#f43f5e", text: `EXP ${pnlStr}` };
  }
  return { color: "#94a3b8", text: `EOD ${pnlStr}` };
}

export function buildTradeMarkers(
  trades: LongOtmTradeRow[],
  candles: CandleBar[],
  interval: CandleInterval,
  selectedTradeIndex: number | null
): SeriesMarker<Time>[] {
  if (trades.length === 0 || candles.length === 0) return [];

  const staged: Array<{ timeNum: number; order: number; marker: SeriesMarker<Time> }> = [];

  trades.forEach((trade, idx) => {
    const isIc = trade.strategy === "IRON_CONDOR";
    const isCall = trade.strategy === "LONG_CALL";
    const isSelected = selectedTradeIndex === idx;
    const entryEpoch = trade.entry_epoch ?? 0;
    const exitEpoch = trade.exit_epoch ?? 0;

    const entryTime = snapEpochToCandles(entryEpoch, candles, interval);
    if (entryTime !== null) {
      const scoreSuffix = trade.conviction_score != null ? ` · S${trade.conviction_score}` : "";
      staged.push({
        timeNum: entryTime,
        order: 0,
        marker: isIc
          ? {
              time: entryTime as UTCTimestamp,
              position: "belowBar",
              shape: "circle",
              color: "#818cf8",
              size: isSelected ? 2 : 1,
              text: `IC ${trade.contract.replace(/^[A-Z]+\s+/, "")}`,
            }
          : {
              time: entryTime as UTCTimestamp,
              position: isCall ? "belowBar" : "aboveBar",
              shape: isCall ? "arrowUp" : "arrowDown",
              color: isCall ? "#10b981" : "#f43f5e",
              size: isSelected ? 2 : 1,
              text: `${isCall ? "CALL" : "PUT"} ${trade.strike}${scoreSuffix}`,
            },
      });
    }

    const exitTime = snapEpochToCandles(exitEpoch, candles, interval);
    if (exitTime !== null) {
      const meta = exitMarkerMeta(trade.exit_reason, trade.profit_loss);
      staged.push({
        timeNum: exitTime,
        order: 1,
        marker: {
          time: exitTime as UTCTimestamp,
          position: isIc || isCall ? "aboveBar" : "belowBar",
          shape:
            trade.exit_reason === "EOD_CLOSE" || trade.exit_reason === "EXPIRATION"
              ? "square"
              : "circle",
          color: meta.color,
          size: isSelected ? 2 : 1,
          text: meta.text,
        },
      });
    }
  });

  staged.sort((a, b) => a.timeNum - b.timeNum || a.order - b.order);
  return staged.map((s) => s.marker);
}

interface BacktestChartProps {
  ticker: string;
  simDate: string;
  candles: CandleBar[];
  indicators: BacktestIndicatorPoint[];
  sessionLevels: BacktestSessionLevels | null;
  trades: LongOtmTradeRow[];
  selectedTradeIndex: number | null;
  onClearSelection: () => void;
}

export function BacktestChart({
  ticker,
  simDate,
  candles,
  indicators,
  sessionLevels,
  trades,
  selectedTradeIndex,
  onClearSelection,
}: BacktestChartProps) {
  const [chartInterval, setChartInterval] = useState<CandleInterval>("1m");
  const [showEmaTwap, setShowEmaTwap] = useState<boolean>(true);
  const [showGexWalls, setShowGexWalls] = useState<boolean>(true);
  const [hoveredTime, setHoveredTime] = useState<number | null>(null);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const ema9SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const ema21SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const twapSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const markersApiRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const priceLinesRef = useRef<IPriceLine[]>([]);

  const viewCandles = useMemo(
    () => resampleCandles(candles, chartInterval),
    [candles, chartInterval]
  );
  const viewIndicators = useMemo(
    () => resampleIndicators(indicators, chartInterval),
    [indicators, chartInterval]
  );

  const indicatorByTime = useMemo(() => {
    const map = new Map<number, BacktestIndicatorPoint>();
    for (const pt of viewIndicators) {
      map.set(pt.time, pt);
    }
    return map;
  }, [viewIndicators]);

  const candleByTime = useMemo(() => {
    const map = new Map<number, CandleBar>();
    for (const bar of viewCandles) {
      map.set(bar.time, bar);
    }
    return map;
  }, [viewCandles]);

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
        scaleMargins: { top: 0.14, bottom: 0.14 },
      },
      timeScale: {
        borderColor: "#1e293b",
        timeVisible: true,
        secondsVisible: false,
        tickMarkFormatter: (time: Time) => formatCstAxisTime(Number(time)),
      },
      width: el.clientWidth || 800,
      height: 390,
    });

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: "#10b981",
      downColor: "#f43f5e",
      borderUpColor: "#10b981",
      borderDownColor: "#f43f5e",
      wickUpColor: "#10b981",
      wickDownColor: "#f43f5e",
    });

    const ema9Series = chart.addSeries(LineSeries, {
      color: "#38bdf8",
      lineWidth: 1,
      priceLineVisible: false,
      lastValueVisible: false,
    });
    const ema21Series = chart.addSeries(LineSeries, {
      color: "#f59e0b",
      lineWidth: 1,
      priceLineVisible: false,
      lastValueVisible: false,
    });
    const twapSeries = chart.addSeries(LineSeries, {
      color: "#a78bfa",
      lineWidth: 2,
      lineStyle: LineStyle.Dashed,
      priceLineVisible: false,
      lastValueVisible: false,
    });

    const markersApi = createSeriesMarkers(candleSeries, []);

    chart.subscribeCrosshairMove((param) => {
      if (param && param.time != null) {
        setHoveredTime(Number(param.time));
      } else {
        setHoveredTime(null);
      }
    });

    chartRef.current = chart;
    candleSeriesRef.current = candleSeries;
    ema9SeriesRef.current = ema9Series;
    ema21SeriesRef.current = ema21Series;
    twapSeriesRef.current = twapSeries;
    markersApiRef.current = markersApi;

    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver((entries) => {
        for (const entry of entries) {
          chart.applyOptions({ width: Math.floor(entry.contentRect.width) });
        }
      });
      observer.observe(el);
    }

    return () => {
      observer?.disconnect();
      priceLinesRef.current = [];
      markersApiRef.current = null;
      chart.remove();
      chartRef.current = null;
      candleSeriesRef.current = null;
      ema9SeriesRef.current = null;
      ema21SeriesRef.current = null;
      twapSeriesRef.current = null;
    };
  }, []);

  // Push candlesticks, indicator lines, and entry/exit markers
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    const ema9Series = ema9SeriesRef.current;
    const ema21Series = ema21SeriesRef.current;
    const twapSeries = twapSeriesRef.current;
    const markersApi = markersApiRef.current;
    const chart = chartRef.current;
    if (!candleSeries || !chart) return;

    candleSeries.setData(
      viewCandles.map((b) => ({
        time: b.time as UTCTimestamp,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
      }))
    );

    if (ema9Series && ema21Series && twapSeries) {
      ema9Series.setData(
        viewIndicators.map((pt) => ({ time: pt.time as UTCTimestamp, value: pt.ema9 }))
      );
      ema21Series.setData(
        viewIndicators.map((pt) => ({ time: pt.time as UTCTimestamp, value: pt.ema21 }))
      );
      twapSeries.setData(
        viewIndicators.map((pt) => ({ time: pt.time as UTCTimestamp, value: pt.twap }))
      );
    }

    if (markersApi) {
      const markers = buildTradeMarkers(trades, viewCandles, chartInterval, selectedTradeIndex);
      markersApi.setMarkers(markers);
    }
  }, [viewCandles, viewIndicators, trades, chartInterval, selectedTradeIndex]);

  // Toggle EMA/TWAP line visibility cleanly
  useEffect(() => {
    ema9SeriesRef.current?.applyOptions({ visible: showEmaTwap });
    ema21SeriesRef.current?.applyOptions({ visible: showEmaTwap });
    twapSeriesRef.current?.applyOptions({ visible: showEmaTwap });
  }, [showEmaTwap]);

  // Manage GEX Walls horizontal price lines
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    if (!candleSeries) return;

    for (const line of priceLinesRef.current) {
      try {
        candleSeries.removePriceLine(line);
      } catch {
        // Ignore stale price line handle
      }
    }
    priceLinesRef.current = [];

    if (!showGexWalls || !sessionLevels) return;

    const specs = [
      {
        price: sessionLevels.call_wall,
        color: "#10b981",
        lineWidth: 1 as const,
        lineStyle: LineStyle.Dashed,
        title: `CW ${sessionLevels.call_wall.toFixed(0)}`,
      },
      {
        price: sessionLevels.put_wall,
        color: "#f43f5e",
        lineWidth: 1 as const,
        lineStyle: LineStyle.Dashed,
        title: `PW ${sessionLevels.put_wall.toFixed(0)}`,
      },
      {
        price: sessionLevels.gamma_flip,
        color: "#f59e0b",
        lineWidth: 1 as const,
        lineStyle: LineStyle.Dotted,
        title: `γ FLIP ${sessionLevels.gamma_flip.toFixed(0)}`,
      },
    ];

    priceLinesRef.current = specs.map((s) =>
      candleSeries.createPriceLine({
        price: s.price,
        color: s.color,
        lineWidth: s.lineWidth,
        lineStyle: s.lineStyle,
        axisLabelVisible: true,
        title: s.title,
      })
    );
  }, [showGexWalls, sessionLevels]);

  // Zoom chart smoothly to selected trade window or fit full day
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart || viewCandles.length === 0) return;

    const firstTime = viewCandles[0].time;
    const lastTime = viewCandles[viewCandles.length - 1].time;
    const trade =
      selectedTradeIndex != null ? trades[selectedTradeIndex] ?? null : null;

    if (
      trade &&
      (trade.entry_epoch ?? 0) > 0 &&
      (trade.exit_epoch ?? 0) > 0 &&
      lastTime > firstTime
    ) {
      const fromEpoch = Math.max(firstTime, (trade.entry_epoch ?? firstTime) - 900);
      const toEpoch = Math.min(lastTime, (trade.exit_epoch ?? lastTime) + 900);
      if (fromEpoch < toEpoch) {
        chart.timeScale().setVisibleRange({
          from: fromEpoch as UTCTimestamp,
          to: toEpoch as UTCTimestamp,
        });
        return;
      }
    }

    chart.timeScale().fitContent();
  }, [selectedTradeIndex, trades, viewCandles]);

  const activeBar =
    (hoveredTime !== null ? candleByTime.get(hoveredTime) : null) ??
    (viewCandles.length > 0 ? viewCandles[viewCandles.length - 1] : null);
  const activeInd = activeBar ? indicatorByTime.get(activeBar.time) ?? null : null;
  const selectedTrade =
    selectedTradeIndex != null ? trades[selectedTradeIndex] ?? null : null;

  const selectedHoldMins =
    selectedTrade &&
    (selectedTrade.exit_epoch ?? 0) > (selectedTrade.entry_epoch ?? 0)
      ? Math.round(((selectedTrade.exit_epoch ?? 0) - (selectedTrade.entry_epoch ?? 0)) / 60)
      : null;

  const handleResetFullDay = () => {
    onClearSelection();
    chartRef.current?.timeScale().fitContent();
  };

  return (
    <section className="flex flex-col rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-3">
          <h2 className="flex items-center gap-2 text-xs font-bold tracking-wider text-slate-200 uppercase">
            <TrendingUp className="h-3.5 w-3.5 text-sky-400" />
            {ticker} Simulated Session ({simDate})
          </h2>

          {/* 1m / 5m Visual Switcher */}
          <div className="flex rounded border border-slate-800 bg-[#070b11] p-0.5">
            {(["1m", "5m"] as CandleInterval[]).map((iv) => (
              <button
                key={iv}
                type="button"
                onClick={() => setChartInterval(iv)}
                className={`rounded px-2 py-0.5 font-mono-num text-[11px] font-semibold transition-colors ${
                  chartInterval === iv
                    ? "bg-sky-500/20 text-sky-300"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {iv}
              </button>
            ))}
          </div>

          {/* Engine Overlay Toggles */}
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => setShowEmaTwap((v) => !v)}
              className={`rounded border px-2 py-0.5 text-[10px] font-semibold transition-colors ${
                showEmaTwap
                  ? "border-sky-500/40 bg-sky-500/15 text-sky-300"
                  : "border-slate-800 bg-[#070b11] text-slate-500 hover:text-slate-300"
              }`}
            >
              EMA / TWAP
            </button>
            {sessionLevels && (
              <button
                type="button"
                onClick={() => setShowGexWalls((v) => !v)}
                className={`rounded border px-2 py-0.5 text-[10px] font-semibold transition-colors ${
                  showGexWalls
                    ? "border-amber-500/40 bg-amber-500/15 text-amber-300"
                    : "border-slate-800 bg-[#070b11] text-slate-500 hover:text-slate-300"
                }`}
              >
                GEX Walls
              </button>
            )}
            <button
              type="button"
              onClick={handleResetFullDay}
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800/70 px-2 py-0.5 text-[10px] font-semibold text-slate-200 hover:bg-slate-700 transition-colors"
            >
              <Maximize2 className="h-2.5 w-2.5" />
              Full Day
            </button>
          </div>
        </div>

        {/* OHLC + Indicator Live Readout */}
        {activeBar && (
          <div className="flex flex-wrap items-center gap-2.5 font-mono-num text-[11px] text-slate-400">
            <span className="text-slate-300">{formatCstAxisTime(activeBar.time)} CST</span>
            <span>
              O <strong className="text-slate-200">{activeBar.open.toFixed(2)}</strong>
            </span>
            <span>
              H <strong className="text-emerald-400">{activeBar.high.toFixed(2)}</strong>
            </span>
            <span>
              L <strong className="text-rose-400">{activeBar.low.toFixed(2)}</strong>
            </span>
            <span>
              C <strong className="text-white">{activeBar.close.toFixed(2)}</strong>
            </span>
            {showEmaTwap && activeInd && (
              <>
                <span className="text-sky-400">E9 {activeInd.ema9.toFixed(1)}</span>
                <span className="text-amber-400">E21 {activeInd.ema21.toFixed(1)}</span>
                <span className="text-violet-400">TWAP {activeInd.twap.toFixed(1)}</span>
              </>
            )}
          </div>
        )}
      </div>

      {/* Selected Trade Spotlight Recap */}
      {selectedTrade && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-500/30 bg-sky-950/25 px-4 py-2 text-[11px]">
          <div className="flex flex-wrap items-center gap-2.5 font-mono-num">
            <span
              className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${
                selectedTrade.strategy === "LONG_CALL"
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  : "border-rose-500/40 bg-rose-500/15 text-rose-300"
              }`}
            >
              {selectedTrade.contract}
            </span>
            <span className="text-slate-300">
              {formatTradeTimeCst(selectedTrade.entry_epoch, selectedTrade.entry_time_et)} →{" "}
              {formatTradeTimeCst(selectedTrade.exit_epoch, selectedTrade.exit_time_et)}
              {selectedHoldMins !== null ? ` (${selectedHoldMins}m)` : ""}
            </span>
            <span className="text-slate-400">
              Spot ${selectedTrade.ticker_price_at_alert.toFixed(2)}
              {(selectedTrade.exit_spot ?? 0) > 0
                ? ` → $${selectedTrade.exit_spot?.toFixed(2)}`
                : ""}
            </span>
            <span
              className={`font-bold ${
                selectedTrade.profit_loss >= 0 ? "text-emerald-400" : "text-rose-400"
              }`}
            >
              {selectedTrade.profit_loss >= 0 ? "+" : "-"}$
              {Math.abs(selectedTrade.profit_loss).toFixed(2)} (
              {selectedTrade.profit_loss_pct >= 0 ? "+" : ""}
              {selectedTrade.profit_loss_pct.toFixed(1)}%)
            </span>
            {selectedTrade.signal_reasons && selectedTrade.signal_reasons.length > 0 && (
              <span className="text-slate-400">
                [{selectedTrade.signal_reasons.join(" · ")}]
              </span>
            )}
          </div>
          <button
            type="button"
            onClick={handleResetFullDay}
            className="text-[10px] font-semibold text-sky-300 hover:text-sky-200 underline"
          >
            Clear Spotlight
          </button>
        </div>
      )}

      {/* Lightweight Charts Container */}
      <div ref={containerRef} className="w-full" style={{ height: 390 }} />
    </section>
  );
}
