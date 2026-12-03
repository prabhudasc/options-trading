"use client";

import { useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  CalendarRange,
  CheckCircle2,
  Download,
  Loader2,
  Play,
  Square,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import { RangeEquityChart } from "@/components/RangeEquityChart";
import {
  TradingDatePicker,
  formatIsoDate,
  getLastTradingDayBefore,
  parseIsoDate,
} from "@/components/TradingDatePicker";
import { formatTradeTimeCst } from "@/lib/timezone";
import type {
  AlertStrategyMode,
  BacktestExecutionMode,
  BacktestExitReason,
  BacktestRegimeMode,
  DailyBacktestRow,
  LongOtmRangeBacktestSummary,
  LongOtmTradeRow,
  RangeBacktestStreamEvent,
  RegimeBreakdownRow,
  RegimeType,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function shiftTradingWeekdaysBack(endIso: string, tradingDays: number): string {
  const parsed = parseIsoDate(endIso);
  const dt = parsed
    ? new Date(Date.UTC(parsed.year, parsed.monthIndex, parsed.day))
    : new Date();

  // Snap to weekday if endIso landed on weekend
  while (dt.getUTCDay() === 0 || dt.getUTCDay() === 6) {
    dt.setUTCDate(dt.getUTCDate() - 1);
  }

  let remaining = Math.max(0, tradingDays - 1);
  while (remaining > 0) {
    dt.setUTCDate(dt.getUTCDate() - 1);
    const dow = dt.getUTCDay();
    if (dow !== 0 && dow !== 6) {
      remaining -= 1;
    }
  }
  return formatIsoDate(dt.getUTCFullYear(), dt.getUTCMonth(), dt.getUTCDate());
}

function formatExitBadge(reason: BacktestExitReason) {
  if (reason === "TAKE_PROFIT") {
    return {
      label: "TP",
      cls: "bg-emerald-500/20 text-emerald-300 border-emerald-500/40",
    };
  }
  if (reason === "TRAILING_STOP") {
    return {
      label: "TRAIL",
      cls: "bg-sky-500/20 text-sky-300 border-sky-500/40",
    };
  }
  if (reason === "TIME_STOP") {
    return {
      label: "TIME",
      cls: "bg-amber-500/20 text-amber-300 border-amber-500/40",
    };
  }
  if (reason === "STOP_LOSS") {
    return {
      label: "SL",
      cls: "bg-rose-500/20 text-rose-300 border-rose-500/40",
    };
  }
  if (reason === "EXPIRATION") {
    return {
      label: "EXP",
      cls: "bg-indigo-500/20 text-indigo-300 border-indigo-500/40",
    };
  }
  return {
    label: "EOD",
    cls: "bg-slate-700/60 text-slate-300 border-slate-600",
  };
}

function formatRegimeBadge(regime?: RegimeType | string | null, subRegime?: string | null) {
  if (regime === "MEAN_REVERSION") {
    return {
      label: "MEAN_REVERSION",
      cls: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
    };
  }
  if (regime === "TREND_VOLATILE") {
    const isPanic = subRegime?.includes("PANIC_VOL");
    return {
      label: "TREND_VOLATILE",
      cls: isPanic
        ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
        : "border-sky-500/40 bg-sky-500/15 text-sky-300",
    };
  }
  return {
    label: "—",
    cls: "border-slate-700 bg-slate-800/60 text-slate-300",
  };
}

function formatUsdSigned(val: number, decimals = 2): string {
  const abs = Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  return `${val >= 0 ? "+" : "-"}$${abs}`;
}

export default function WeeklyMonthlyOtmBacktestPage() {
  const maxDate = useMemo(() => new Date().toISOString().slice(0, 10), []);
  const defaultEnd = useMemo(() => getLastTradingDayBefore(maxDate), [maxDate]);
  const defaultStart = useMemo(() => shiftTradingWeekdaysBack(defaultEnd, 5), [defaultEnd]);

  const [tickerInput, setTickerInput] = useState<string>("SPX");
  const [startDate, setStartDate] = useState<string>(defaultStart);
  const [endDate, setEndDate] = useState<string>(defaultEnd);
  const [strategyMode, setStrategyMode] = useState<AlertStrategyMode>("IRON_CONDOR");
  const [regimeMode, setRegimeMode] = useState<BacktestRegimeMode>("CALM_CONTANGO_ONLY");
  const [executionMode, setExecutionMode] = useState<BacktestExecutionMode>("HYBRID");

  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [hasStarted, setHasStarted] = useState<boolean>(false);
  const [cancelled, setCancelled] = useState<boolean>(false);

  const [runMeta, setRunMeta] = useState<{
    ticker: string;
    startDate: string;
    endDate: string;
    totalDays: number;
  } | null>(null);
  const [progress, setProgress] = useState<{
    completed: number;
    total: number;
    currentDate: string | null;
    lastCached: boolean;
  }>({ completed: 0, total: 0, currentDate: null, lastCached: true });

  const [dailyResults, setDailyResults] = useState<DailyBacktestRow[]>([]);
  const [trades, setTrades] = useState<LongOtmTradeRow[]>([]);
  const [summary, setSummary] = useState<LongOtmRangeBacktestSummary | null>(null);
  const [regimeBreakdown, setRegimeBreakdown] = useState<RegimeBreakdownRow[]>([]);
  const [selectedDateFilter, setSelectedDateFilter] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);

  const applyPreset = (tradingDays: number) => {
    const end = parseIsoDate(endDate) ? endDate : defaultEnd;
    setStartDate(shiftTradingWeekdaysBack(end, tradingDays));
  };

  const handleCancel = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    setCancelled(true);
    setLoading(false);
  };

  const handleRunRangeBacktest = async (e?: React.FormEvent) => {
    e?.preventDefault();
    const cleanedTicker = tickerInput.trim().toUpperCase();
    if (!cleanedTicker) {
      setError("Please enter a ticker symbol (e.g. SPX, SPY, or TSLA).");
      return;
    }
    if (startDate > endDate) {
      setError("Start Date must be on or before End Date.");
      return;
    }

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setLoading(true);
    setError(null);
    setCancelled(false);
    setHasStarted(true);
    setDailyResults([]);
    setTrades([]);
    setSummary(null);
    setRegimeBreakdown([]);
    setSelectedDateFilter(null);
    setRunMeta(null);
    setProgress({ completed: 0, total: 0, currentDate: null, lastCached: true });

    try {
      const res = await fetch(`${API_BASE}/api/backtest/long-otm/range-stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          ticker: cleanedTicker,
          start_date: startDate,
          end_date: endDate,
          interval: "1m",
          regime_mode: regimeMode,
          execution_mode: executionMode,
          strategy_mode: strategyMode,
        }),
      });

      if (!res.ok) {
        let msg = `Range backtest failed (HTTP ${res.status})`;
        try {
          const body = await res.json();
          if (body?.detail) msg = String(body.detail);
        } catch {
          // ignore
        }
        setError(msg);
        setLoading(false);
        return;
      }

      if (!res.body) {
        setError("Streaming response body was unavailable from backend.");
        setLoading(false);
        return;
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      const handleEvent = (ev: RangeBacktestStreamEvent) => {
        if (ev.type === "start") {
          setRunMeta({
            ticker: ev.ticker,
            startDate: ev.start_date,
            endDate: ev.end_date,
            totalDays: ev.total_days,
          });
          setProgress({
            completed: 0,
            total: ev.total_days,
            currentDate: ev.dates[0] ?? null,
            lastCached: true,
          });
        } else if (ev.type === "day") {
          setProgress({
            completed: ev.index,
            total: ev.total_days,
            currentDate: ev.day.date,
            lastCached: ev.day.cached,
          });
          setDailyResults((prev) => [...prev, ev.day]);
          if (ev.trades.length > 0) {
            setTrades((prev) => [...prev, ...ev.trades]);
          }
        } else if (ev.type === "complete") {
          setSummary(ev.summary);
          setRegimeBreakdown(ev.regime_breakdown);
        }
      };

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const rawLine of lines) {
          const line = rawLine.trim();
          if (!line) continue;
          handleEvent(JSON.parse(line) as RangeBacktestStreamEvent);
        }
      }
      if (buffer.trim()) {
        handleEvent(JSON.parse(buffer.trim()) as RangeBacktestStreamEvent);
      }
    } catch (err) {
      if (err instanceof Error && err.name === "AbortError") {
        // User cancelled cleanly; partial streamed results remain visible
        return;
      }
      setError(
        err instanceof Error
          ? `Cannot complete range backtest: ${err.message}`
          : "Failed to run Weekly/Monthly OTM backtest."
      );
    } finally {
      abortRef.current = null;
      setLoading(false);
    }
  };

  // Derive live incremental scorecard while streaming before final complete event arrives
  const liveStats = useMemo(() => {
    if (summary) {
      return summary;
    }
    const completedDays = dailyResults.filter((d) => d.status === "ok").length;
    const skippedDays = dailyResults.filter((d) => d.status === "skipped").length;
    const errorDays = dailyResults.filter((d) => d.status === "error").length;
    const okWithTrades = dailyResults.filter((d) => d.status === "ok" && d.total_trades > 0);
    const winningDays = okWithTrades.filter((d) => d.net_pnl > 0).length;
    const losingDays = okWithTrades.filter((d) => d.net_pnl < 0).length;

    const totalTrades = trades.length;
    const winsList = trades.filter((t) => t.profit_loss > 0);
    const lossesList = trades.filter((t) => t.profit_loss < 0);
    const wins = winsList.length;
    const losses = lossesList.length;
    const grossWins = winsList.reduce((acc, t) => acc + t.profit_loss, 0);
    const grossLosses = Math.abs(lossesList.reduce((acc, t) => acc + t.profit_loss, 0));
    const netPnl = Number(trades.reduce((acc, t) => acc + t.profit_loss, 0).toFixed(2));
    const netPnlContract = Number((netPnl * 100).toFixed(2));
    const winRatePct = totalTrades > 0 ? Number(((wins / totalTrades) * 100).toFixed(1)) : 0;
    const profitFactor =
      grossLosses > 0
        ? Number((grossWins / grossLosses).toFixed(2))
        : grossWins > 0
          ? 99.99
          : 0;
    const expectancy = totalTrades > 0 ? Number((netPnl / totalTrades).toFixed(2)) : 0;

    let peak = 0;
    let cum = 0;
    let maxDd = 0;
    for (const t of trades) {
      cum += t.profit_loss;
      if (cum > peak) peak = cum;
      const dd = peak - cum;
      if (dd > maxDd) maxDd = dd;
    }

    const estNetValues = trades
      .map((t) => t.estimated_net_pnl_contract)
      .filter((v): v is number => typeof v === "number");
    const estNetContract =
      estNetValues.length > 0
        ? Number(estNetValues.reduce((acc, v) => acc + v, 0).toFixed(2))
        : null;

    return {
      completed_days: completedDays,
      skipped_days: skippedDays,
      error_days: errorDays,
      trading_days_with_trades: okWithTrades.length,
      winning_days: winningDays,
      losing_days: losingDays,
      total_trades: totalTrades,
      wins,
      losses,
      win_rate_pct: winRatePct,
      profit_factor: profitFactor,
      expectancy,
      max_drawdown: Number(maxDd.toFixed(2)),
      max_drawdown_contract: Number((maxDd * 100).toFixed(2)),
      tp_hits: trades.filter((t) => t.exit_reason === "TAKE_PROFIT").length,
      sl_hits: trades.filter((t) => t.exit_reason === "STOP_LOSS").length,
      trailing_stops: trades.filter((t) => t.exit_reason === "TRAILING_STOP").length,
      time_stops: trades.filter((t) => t.exit_reason === "TIME_STOP").length,
      eod_closes: trades.filter(
        (t) => t.exit_reason === "EOD_CLOSE" || t.exit_reason === "EXPIRATION"
      ).length,
      net_pnl: netPnl,
      net_pnl_contract: netPnlContract,
      estimated_net_pnl_contract: estNetContract,
    } satisfies LongOtmRangeBacktestSummary;
  }, [summary, dailyResults, trades]);

  const displayedTrades = useMemo(() => {
    if (!selectedDateFilter) return trades;
    return trades.filter((t) => (t.trade_date ?? "") === selectedDateFilter);
  }, [trades, selectedDateFilter]);

  const handleExportCsv = () => {
    if (trades.length === 0) return;
    const headers = [
      "Date",
      "Ticker",
      "Contract",
      "Strategy",
      "Regime",
      "Sub-Regime",
      "Conviction Score",
      "Panic Mode",
      "Signal Reasons",
      "Ticker Price at Alert",
      "Entry Price",
      "Entry Time CST",
      "Exit Price",
      "Exit Reason",
      "Exit Time CST",
      "Profit / Loss ($/sh)",
      "Profit / Loss (%)",
      "Profit / Loss ($/contract)",
    ];
    const rows = displayedTrades.map((t) => [
      t.trade_date ?? "",
      t.ticker,
      t.contract,
      t.strategy,
      t.regime ?? "",
      t.sub_regime ?? "",
      t.conviction_score != null ? String(t.conviction_score) : "",
      t.panic_mode ? "YES" : "NO",
      `"${(t.signal_reasons ?? []).join(" | ").replaceAll('"', '""')}"`,
      t.ticker_price_at_alert.toFixed(2),
      t.entry_price.toFixed(2),
      formatTradeTimeCst(t.entry_epoch, t.entry_time_et),
      t.exit_price.toFixed(2),
      t.exit_reason,
      formatTradeTimeCst(t.exit_epoch, t.exit_time_et),
      t.profit_loss.toFixed(2),
      t.profit_loss_pct.toFixed(1),
      t.profit_loss_contract.toFixed(2),
    ]);
    const csv = [headers.join(","), ...rows.map((r) => r.join(","))].join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${runMeta?.ticker ?? tickerInput}_${runMeta?.startDate ?? startDate}_${
      runMeta?.endDate ?? endDate
    }_otm_range.csv`;
    link.click();
    URL.revokeObjectURL(url);
  };

  const progressPct =
    progress.total > 0 ? Math.min(100, Math.round((progress.completed / progress.total) * 100)) : 0;

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="flex items-center gap-2 text-base font-bold tracking-wider text-white uppercase">
            <CalendarRange className="h-4 w-4 text-emerald-400" />
            {strategyMode === "IRON_CONDOR"
              ? "Weekly / Monthly 0DTE Iron Condor Backtest"
              : "Weekly / Monthly OTM Backtest"}
          </h1>
          <p className="text-xs text-slate-400">
            {strategyMode === "IRON_CONDOR"
              ? "Multi-day 2-Tranche 10-Wide Cash-Settled Iron Condor (09:45 + 12:45 CST · Hold to 15:00 CST · FOMC Blackout) with Mid & Est. Net P&L"
              : "Multi-day C6-SL30 Long OTM (09:05–11:00 CST · TWAP ≤ 0.25 EM · Mom ≤ 2.2 ATR · POS_GEX · Uncapped Trail +45%/+20% Floor · -30% SL) with Mid & Est. Net P&L"}
          </p>
        </div>
      </div>

      {/* Control Bar */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-3">
        <form
          onSubmit={handleRunRangeBacktest}
          className="flex flex-wrap items-end justify-between gap-3"
        >
          <div className="flex flex-wrap items-end gap-3">
            {/* Strategy Mode Toggle */}
            <div>
              <span className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1">
                Strategy
              </span>
              <div
                role="group"
                aria-label="Strategy Mode"
                className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5"
              >
                <button
                  type="button"
                  disabled={loading}
                  aria-pressed={strategyMode === "IRON_CONDOR"}
                  onClick={() => {
                    setStrategyMode("IRON_CONDOR");
                    setRegimeMode("CALM_CONTANGO_ONLY");
                  }}
                  className={`rounded px-2.5 py-1.5 text-[11px] font-semibold transition-colors disabled:opacity-50 ${
                    strategyMode === "IRON_CONDOR"
                      ? "bg-indigo-500/25 text-indigo-200"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  Iron Condor (0DTE)
                </button>
                <button
                  type="button"
                  disabled={loading}
                  aria-pressed={strategyMode === "LONG_OTM"}
                  onClick={() => {
                    setStrategyMode("LONG_OTM");
                    setRegimeMode("POS_GEX_ONLY");
                  }}
                  className={`rounded px-2.5 py-1.5 text-[11px] font-semibold transition-colors disabled:opacity-50 ${
                    strategyMode === "LONG_OTM"
                      ? "bg-emerald-500/20 text-emerald-300"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  Long OTM
                </button>
              </div>
            </div>

            {/* Ticker */}
            <div>
              <label
                htmlFor="range-ticker-input"
                className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1"
              >
                Ticker
              </label>
              <input
                id="range-ticker-input"
                type="text"
                aria-label="Ticker symbol"
                value={tickerInput}
                onChange={(e) => setTickerInput(e.target.value.toUpperCase())}
                placeholder="SPX"
                maxLength={10}
                disabled={loading}
                className="font-mono-num w-24 rounded-md border border-slate-800 bg-[#070b11] px-3 py-1.5 text-xs font-bold uppercase text-white placeholder-slate-500 focus:border-sky-500 focus:outline-none disabled:opacity-60"
              />
            </div>

            {/* Start Date */}
            <div>
              <label
                htmlFor="range-start-picker"
                className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1"
              >
                Start Date
              </label>
              <TradingDatePicker
                id="range-start-picker"
                value={startDate}
                maxDate={maxDate}
                onChange={setStartDate}
                disabled={loading}
              />
            </div>

            {/* End Date */}
            <div>
              <label
                htmlFor="range-end-picker"
                className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1"
              >
                End Date
              </label>
              <TradingDatePicker
                id="range-end-picker"
                value={endDate}
                maxDate={maxDate}
                onChange={setEndDate}
                disabled={loading}
              />
            </div>

            {/* Quick Presets */}
            <div>
              <span className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1">
                Quick Range
              </span>
              <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 font-mono-num">
                {[
                  { label: "1D", days: 1 },
                  { label: "1W (5D)", days: 5 },
                  { label: "1M (20D)", days: 20 },
                  { label: "3M (65D)", days: 65 },
                ].map((preset) => (
                  <button
                    key={preset.label}
                    type="button"
                    disabled={loading}
                    onClick={() => applyPreset(preset.days)}
                    className="rounded px-2.5 py-1.5 text-[11px] font-semibold text-slate-300 hover:bg-slate-800 hover:text-white disabled:opacity-50 transition-colors"
                  >
                    {preset.label}
                  </button>
                ))}
              </div>
            </div>

            {/* Regime Filter */}
            <div>
              <span className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1">
                Regime Filter
              </span>
              <div className="flex flex-wrap rounded-md border border-slate-800 bg-[#070b11] p-0.5">
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => setRegimeMode("POS_GEX_ONLY")}
                  className={`rounded px-2.5 py-1.5 text-[11px] font-semibold transition-colors ${
                    regimeMode === "POS_GEX_ONLY"
                      ? "bg-emerald-500/20 text-emerald-300"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  POS_GEX (Net GEX &gt; 0)
                </button>
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => setRegimeMode("CALM_CONTANGO_ONLY")}
                  className={`rounded px-2.5 py-1.5 text-[11px] font-semibold transition-colors ${
                    regimeMode === "CALM_CONTANGO_ONLY"
                      ? "bg-emerald-500/20 text-emerald-300"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  Calm Contango
                </button>
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => setRegimeMode("SWEET_SPOT_ONLY")}
                  className={`rounded px-2.5 py-1.5 text-[11px] font-semibold transition-colors ${
                    regimeMode === "SWEET_SPOT_ONLY"
                      ? "bg-emerald-500/20 text-emerald-300"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  Sweet Spot (Neg GEX)
                </button>
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => setRegimeMode("TREND_VOLATILE_ONLY")}
                  className={`rounded px-2.5 py-1.5 text-[11px] font-semibold transition-colors ${
                    regimeMode === "TREND_VOLATILE_ONLY"
                      ? "bg-sky-500/20 text-sky-300"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  Engine Rules (TREND_VOLATILE)
                </button>
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => setRegimeMode("ALL_REGIMES")}
                  className={`rounded px-2.5 py-1.5 text-[11px] font-semibold transition-colors ${
                    regimeMode === "ALL_REGIMES"
                      ? "bg-sky-500/20 text-sky-300"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  All Regimes
                </button>
              </div>
            </div>

            {/* Execution Mode Toggle (Long OTM) or Settlement Info (Iron Condor) */}
            {strategyMode === "IRON_CONDOR" ? (
              <div>
                <span className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1">
                  Settlement
                </span>
                <div className="rounded-md border border-indigo-500/30 bg-indigo-500/10 px-2.5 py-1.5 font-mono-num text-[11px] font-semibold text-indigo-200">
                  Hold to 15:00 CST · 10w
                </div>
              </div>
            ) : (
              <div>
                <span className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1">
                  Execution Mode
                </span>
                <div
                  role="group"
                  aria-label="Execution Mode"
                  className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5"
                >
                  <button
                    type="button"
                    disabled={loading}
                    aria-pressed={executionMode === "HYBRID"}
                    title="Completed 1m entries · Real 5s exit monitoring"
                    onClick={() => setExecutionMode("HYBRID")}
                    className={`rounded px-2.5 py-1.5 text-[11px] font-semibold transition-colors disabled:opacity-50 ${
                      executionMode === "HYBRID"
                        ? "bg-emerald-500/20 text-emerald-300"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    Hybrid 1m/5s
                  </button>
                  <button
                    type="button"
                    disabled={loading}
                    aria-pressed={executionMode === "PURE_1M"}
                    title="Completed 1m entries · 1m bar exit monitoring (fastest)"
                    onClick={() => setExecutionMode("PURE_1M")}
                    className={`rounded px-2.5 py-1.5 text-[11px] font-semibold transition-colors disabled:opacity-50 ${
                      executionMode === "PURE_1M"
                        ? "bg-sky-500/20 text-sky-300"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    Pure 1m
                  </button>
                </div>
              </div>
            )}
          </div>

          <div className="flex items-center gap-2">
            {loading && (
              <button
                type="button"
                onClick={handleCancel}
                className="inline-flex items-center gap-1.5 rounded-md border border-rose-500/50 bg-rose-500/15 px-3 py-2 text-xs font-bold text-rose-200 hover:bg-rose-500/25 transition-colors"
              >
                <Square className="h-3 w-3 fill-current" />
                Cancel
              </button>
            )}
            <button
              type="submit"
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded-md bg-emerald-600 px-4 py-2 text-xs font-bold tracking-wide text-white hover:bg-emerald-500 disabled:opacity-50 transition-colors"
            >
              {loading ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  Running Range...
                </>
              ) : (
                <>
                  <Play className="h-3.5 w-3.5" />
                  Run Range Backtest
                </>
              )}
            </button>
          </div>
        </form>

        {/* Live Progress Bar */}
        {(loading || (hasStarted && progress.total > 0)) && (
          <div className="rounded-md border border-slate-800/80 bg-[#070b11] px-3.5 py-2.5 space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono-num">
              <div className="flex items-center gap-2 text-slate-300">
                {loading ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-400" />
                ) : (
                  <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                )}
                <span>
                  {loading
                    ? `Processing Day ${Math.min(progress.completed + 1, progress.total)} / ${progress.total}`
                    : cancelled
                      ? `Cancelled at ${progress.completed} / ${progress.total} trading days`
                      : `Completed ${progress.completed} / ${progress.total} trading days`}
                  {progress.currentDate ? ` • Last: ${progress.currentDate}` : ""}
                  {progress.completed > 0 && !loading
                    ? ""
                    : progress.completed > 0
                      ? progress.lastCached
                        ? " (cached)"
                        : " (ThetaData)"
                      : ""}
                </span>
              </div>
              <div className="flex items-center gap-3">
                {liveStats.skipped_days > 0 && (
                  <span className="text-amber-300">
                    {liveStats.skipped_days} holiday/empty skipped
                  </span>
                )}
                <span
                  className={`font-bold ${
                    liveStats.net_pnl_contract >= 0 ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  Running P&amp;L: {formatUsdSigned(liveStats.net_pnl_contract)}
                </span>
                <span className="text-slate-400">{progressPct}%</span>
              </div>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
              <div
                className={`h-full transition-all duration-200 ${
                  cancelled ? "bg-amber-500" : "bg-emerald-500"
                }`}
                style={{ width: `${progressPct}%` }}
              />
            </div>
          </div>
        )}

        {error && (
          <div className="flex items-start gap-2.5 rounded-md border border-rose-500/50 bg-rose-950/35 px-3.5 py-2.5 text-xs text-rose-200">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
            <div>
              <div className="font-bold text-rose-300 uppercase tracking-wide text-[11px]">
                ThetaData Range Backtest Error
              </div>
              <p className="mt-0.5 leading-relaxed">{error}</p>
            </div>
          </div>
        )}
      </section>

      {/* Range Scorecard */}
      {hasStarted && (dailyResults.length > 0 || summary) && (
        <section className="grid grid-cols-2 gap-3 lg:grid-cols-5">
          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5">
            <div className="flex items-center justify-between text-[10px] font-semibold text-slate-500 uppercase">
              <span>Net P&amp;L (1 Contract)</span>
              {liveStats.net_pnl >= 0 ? (
                <TrendingUp className="h-3.5 w-3.5 text-emerald-400" />
              ) : (
                <TrendingDown className="h-3.5 w-3.5 text-rose-400" />
              )}
            </div>
            <div
              className={`font-mono-num mt-1 text-xl font-bold ${
                liveStats.net_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
              }`}
            >
              {formatUsdSigned(liveStats.net_pnl_contract)}
            </div>
            <div className="font-mono-num text-[11px] text-slate-400">
              {formatUsdSigned(liveStats.net_pnl)} / option
            </div>
            {liveStats.estimated_net_pnl_contract != null && (
              <div
                className={`font-mono-num text-[11px] font-semibold ${
                  liveStats.estimated_net_pnl_contract >= 0 ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                Est. Net: {formatUsdSigned(liveStats.estimated_net_pnl_contract)}
              </div>
            )}
          </div>

          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5">
            <div className="text-[10px] font-semibold text-slate-500 uppercase">Win Rate</div>
            <div className="font-mono-num mt-1 text-xl font-bold text-sky-400">
              {liveStats.win_rate_pct.toFixed(1)}%
            </div>
            <div className="font-mono-num text-[11px] text-slate-400">
              {liveStats.total_trades} trades ({liveStats.wins}W / {liveStats.losses}L)
            </div>
          </div>

          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5">
            <div className="text-[10px] font-semibold text-slate-500 uppercase">
              Profit Factor
            </div>
            <div className="font-mono-num mt-1 text-xl font-bold text-white">
              {liveStats.profit_factor.toFixed(2)}
            </div>
            <div className="font-mono-num text-[11px] text-slate-400">
              Exp: {formatUsdSigned(liveStats.expectancy)} / sh
            </div>
          </div>

          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5">
            <div className="text-[10px] font-semibold text-slate-500 uppercase">
              Max Drawdown
            </div>
            <div className="font-mono-num mt-1 text-xl font-bold text-rose-300">
              -${liveStats.max_drawdown_contract.toFixed(0)}
            </div>
            <div className="font-mono-num text-[11px] text-slate-400">
              Days: {liveStats.winning_days}W / {liveStats.losing_days}L ({liveStats.completed_days} ok)
            </div>
          </div>

          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5 flex flex-col justify-between">
            <div>
              <div className="text-[10px] font-semibold text-slate-500 uppercase">
                Exits (TP / TR / SL / TM)
              </div>
              <div className="font-mono-num mt-1 text-sm font-bold">
                <span className="text-emerald-400">{liveStats.tp_hits} TP</span>
                <span className="text-slate-600"> / </span>
                <span className="text-sky-400">{liveStats.trailing_stops} TR</span>
                <span className="text-slate-600"> / </span>
                <span className="text-rose-400">{liveStats.sl_hits} SL</span>
                <span className="text-slate-600"> / </span>
                <span className="text-amber-400">{liveStats.time_stops} TM</span>
              </div>
            </div>
            {trades.length > 0 && (
              <button
                type="button"
                onClick={handleExportCsv}
                className="mt-2 inline-flex items-center justify-center gap-1.5 rounded border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-[11px] font-semibold text-slate-200 hover:bg-slate-700 transition-colors"
              >
                <Download className="h-3 w-3 text-sky-400" />
                Export CSV
              </button>
            )}
          </div>
        </section>
      )}

      {/* Equity & Daily P&L Chart */}
      {dailyResults.length > 0 && (
        <RangeEquityChart
          dailyResults={dailyResults}
          selectedDate={selectedDateFilter}
          onSelectDate={setSelectedDateFilter}
        />
      )}

      {/* Regime Performance Breakdown Card */}
      {regimeBreakdown.length > 0 && (
        <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
          <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-2.5">
            <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
              Regime Performance Breakdown
            </h2>
            <span className="font-mono-num text-[11px] text-slate-400">
              {regimeBreakdown.length} active sub-regime{regimeBreakdown.length === 1 ? "" : "s"}
            </span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-[#080d15] text-[10px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="px-4 py-2">Sub-Regime</th>
                  <th className="px-4 py-2">Macro Regime</th>
                  <th className="px-4 py-2">Trades</th>
                  <th className="px-4 py-2">W / L</th>
                  <th className="px-4 py-2">Win Rate</th>
                  <th className="px-4 py-2">Profit Factor</th>
                  <th className="px-4 py-2 text-right">Net P&amp;L (1 ct)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono-num">
                {regimeBreakdown.map((rb) => {
                  const badge = formatRegimeBadge(rb.regime, rb.sub_regime);
                  return (
                    <tr key={rb.sub_regime} className="hover:bg-slate-800/20">
                      <td className="px-4 py-2 font-semibold text-white">{rb.sub_regime}</td>
                      <td className="px-4 py-2">
                        <span
                          className={`inline-block rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase ${badge.cls}`}
                        >
                          {badge.label}
                        </span>
                      </td>
                      <td className="px-4 py-2 text-slate-200">{rb.trades}</td>
                      <td className="px-4 py-2 text-slate-300">
                        {rb.wins} / {rb.losses}
                      </td>
                      <td className="px-4 py-2 text-sky-400 font-semibold">
                        {rb.win_rate_pct.toFixed(1)}%
                      </td>
                      <td className="px-4 py-2 text-slate-200">{rb.profit_factor.toFixed(2)}</td>
                      <td
                        className={`px-4 py-2 text-right font-bold ${
                          rb.net_pnl_contract >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {formatUsdSigned(rb.net_pnl_contract)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Daily P&L Breakdown Table */}
      {dailyResults.length > 0 && (
        <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
          <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-2.5">
            <div className="flex items-center gap-3">
              <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                Daily P&amp;L Breakdown
              </h2>
              <span className="hidden sm:inline text-[11px] text-slate-500">
                Click any date row to filter alerts below
              </span>
            </div>
            <span className="font-mono-num text-[11px] text-slate-400">
              {dailyResults.length} session{dailyResults.length === 1 ? "" : "s"}
            </span>
          </div>
          <div className="max-h-72 overflow-y-auto overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-[#080d15] text-[10px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="px-4 py-2">Date</th>
                  <th className="px-4 py-2">Status</th>
                  <th className="px-4 py-2">Trades</th>
                  <th className="px-4 py-2">W / L</th>
                  <th className="px-4 py-2">Win Rate</th>
                  <th className="px-4 py-2">Dominant Regime</th>
                  <th className="px-4 py-2 text-right">Day P&amp;L (1 ct)</th>
                  <th className="px-4 py-2 text-right">Cumulative P&amp;L</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono-num">
                {dailyResults.map((day) => {
                  const isSel = selectedDateFilter === day.date;
                  const regBadge = formatRegimeBadge(
                    day.dominant_regime,
                    day.dominant_sub_regime
                  );
                  return (
                    <tr
                      key={day.date}
                      onClick={() =>
                        setSelectedDateFilter((prev) => (prev === day.date ? null : day.date))
                      }
                      className={`cursor-pointer transition-colors ${
                        isSel
                          ? "bg-sky-500/10 ring-1 ring-inset ring-sky-500/40"
                          : "hover:bg-slate-800/30"
                      }`}
                    >
                      <td className="px-4 py-2 font-bold text-white">{day.date}</td>
                      <td className="px-4 py-2">
                        {day.status === "ok" ? (
                          <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold uppercase text-emerald-300">
                            OK
                          </span>
                        ) : day.status === "skipped" ? (
                          <span
                            title={day.reason ?? "Skipped holiday or empty session"}
                            className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-bold uppercase text-amber-300"
                          >
                            SKIPPED
                          </span>
                        ) : (
                          <span
                            title={day.reason ?? "Error loading session"}
                            className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 text-[10px] font-bold uppercase text-rose-300"
                          >
                            ERROR
                          </span>
                        )}
                      </td>
                      <td className="px-4 py-2 text-slate-200">{day.total_trades}</td>
                      <td className="px-4 py-2 text-slate-300">
                        {day.wins} / {day.losses}
                      </td>
                      <td className="px-4 py-2 text-sky-400">
                        {day.total_trades > 0 ? `${day.win_rate_pct.toFixed(1)}%` : "—"}
                      </td>
                      <td className="px-4 py-2">
                        {day.dominant_regime ? (
                          <span
                            className={`inline-block rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase ${regBadge.cls}`}
                          >
                            {regBadge.label}
                          </span>
                        ) : (
                          <span className="text-slate-500">—</span>
                        )}
                      </td>
                      <td
                        className={`px-4 py-2 text-right font-semibold ${
                          day.total_trades === 0
                            ? "text-slate-500"
                            : day.net_pnl_contract >= 0
                              ? "text-emerald-400"
                              : "text-rose-400"
                        }`}
                      >
                        {day.total_trades > 0 ? formatUsdSigned(day.net_pnl_contract) : "$0.00"}
                      </td>
                      <td
                        className={`px-4 py-2 text-right font-bold ${
                          day.cumulative_pnl_contract >= 0 ? "text-sky-300" : "text-rose-300"
                        }`}
                      >
                        {formatUsdSigned(day.cumulative_pnl_contract)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Trades Table */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-2.5">
          <div className="flex items-center gap-3">
            <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
              Range Simulated OTM Call / Put Alerts
            </h2>
            {selectedDateFilter && (
              <button
                type="button"
                onClick={() => setSelectedDateFilter(null)}
                className="rounded border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 text-[10px] font-semibold text-sky-300 hover:bg-sky-500/25"
              >
                Filtered to {selectedDateFilter} • Clear
              </button>
            )}
          </div>
          <span className="font-mono-num text-[11px] text-slate-400">
            {hasStarted
              ? `${displayedTrades.length} trade${displayedTrades.length === 1 ? "" : "s"}`
              : "Ready"}
          </span>
        </div>

        <div className="overflow-x-auto">
          {!hasStarted ? (
            <div className="flex h-48 items-center justify-center text-xs text-slate-500">
              Select a ticker, date range (daily, weekly, or monthly), and click Run Range Backtest.
            </div>
          ) : displayedTrades.length === 0 ? (
            <div className="flex h-48 items-center justify-center text-xs text-slate-400">
              {loading
                ? "Scanning sessions for high-conviction OTM Call & Put triggers..."
                : selectedDateFilter
                  ? `No OTM trades triggered on ${selectedDateFilter}.`
                  : "No OTM trades triggered across the selected date range."}
            </div>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="bg-[#080d15] text-[10px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="px-4 py-2.5">Date</th>
                  <th className="px-4 py-2.5">Ticker</th>
                  <th className="px-4 py-2.5">Regime</th>
                  <th className="px-4 py-2.5">Ticker Price at Alert</th>
                  <th className="px-4 py-2.5">Entry Price</th>
                  <th className="px-4 py-2.5">Exit Price</th>
                  <th className="px-4 py-2.5 text-right">Profit / Loss</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono-num">
                {displayedTrades.map((trade, idx) => {
                  const isWin = trade.profit_loss >= 0;
                  const badge = formatExitBadge(trade.exit_reason);
                  const regimeBadge = formatRegimeBadge(trade.regime, trade.sub_regime);
                  const isIc = trade.strategy === "IRON_CONDOR";
                  const isCall = trade.strategy === "LONG_CALL";

                  return (
                    <tr
                      key={`${trade.trade_date ?? ""}-${trade.contract}-${trade.entry_time_et}-${idx}`}
                      className="hover:bg-slate-800/30 transition-colors"
                    >
                      {/* 1. Date */}
                      <td className="px-4 py-3 font-semibold text-slate-200">
                        {trade.trade_date ?? "—"}
                      </td>

                      {/* 2. Ticker */}
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-bold text-white">{trade.ticker}</span>
                          <span
                            className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${
                              isIc
                                ? "border-indigo-500/40 bg-indigo-500/15 text-indigo-300"
                                : isCall
                                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                                  : "border-rose-500/40 bg-rose-500/15 text-rose-300"
                            }`}
                          >
                            {isIc
                              ? `IC · ${trade.contract.replace(/^[A-Z]+\s+/, "")}`
                              : `${trade.strike} ${isCall ? "C" : "P"}`}
                          </span>
                          {trade.conviction_score != null && (
                            <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-bold text-amber-300">
                              Score {trade.conviction_score}
                            </span>
                          )}
                          {trade.panic_mode && (
                            <span className="rounded border border-rose-500/50 bg-rose-500/20 px-1.5 py-0.5 text-[10px] font-bold text-rose-200">
                              PANIC-VOL
                            </span>
                          )}
                        </div>
                        {trade.signal_reasons &&
                          trade.signal_reasons.filter((r) => !trade.panic_mode || r !== "PANIC-VOL")
                            .length > 0 && (
                            <div className="mt-0.5 text-[10px] text-slate-400">
                              {trade.signal_reasons
                                .filter((r) => !trade.panic_mode || r !== "PANIC-VOL")
                                .join(" · ")}
                            </div>
                          )}
                      </td>

                      {/* 3. Regime */}
                      <td className="px-4 py-3">
                        <div>
                          <span
                            className={`inline-block rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase ${regimeBadge.cls}`}
                          >
                            {regimeBadge.label}
                          </span>
                        </div>
                        {trade.sub_regime && (
                          <div className="mt-0.5 text-[10px] text-slate-400">
                            {trade.sub_regime}
                          </div>
                        )}
                      </td>

                      {/* 4. Ticker Price at Alert */}
                      <td className="px-4 py-3 font-semibold text-slate-100">
                        ${trade.ticker_price_at_alert.toLocaleString("en-US", {
                          minimumFractionDigits: 2,
                          maximumFractionDigits: 2,
                        })}
                      </td>

                      {/* 5. Entry Price */}
                      <td className="px-4 py-3">
                        <div className="font-semibold text-slate-100">
                          ${trade.entry_price.toFixed(2)}
                        </div>
                        <div className="text-[10px] text-slate-500">
                          {formatTradeTimeCst(trade.entry_epoch, trade.entry_time_et)}
                        </div>
                      </td>

                      {/* 6. Exit Price */}
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-1.5">
                          <span className="font-semibold text-white">
                            ${trade.exit_price.toFixed(2)}
                          </span>
                          <span
                            className={`rounded border px-1.5 py-0.2 text-[9px] font-bold uppercase ${badge.cls}`}
                          >
                            {badge.label}
                          </span>
                        </div>
                        <div className="text-[10px] text-slate-500">
                          {formatTradeTimeCst(trade.exit_epoch, trade.exit_time_et)}
                        </div>
                      </td>

                      {/* 7. Profit / Loss */}
                      <td className="px-4 py-3 text-right">
                        <div
                          className={`font-bold ${isWin ? "text-emerald-400" : "text-rose-400"}`}
                        >
                          {trade.profit_loss >= 0 ? "+" : "-"}$
                          {Math.abs(trade.profit_loss).toFixed(2)}{" "}
                          <span className="text-[11px] font-medium">
                            ({trade.profit_loss_pct >= 0 ? "+" : ""}
                            {trade.profit_loss_pct.toFixed(1)}%)
                          </span>
                        </div>
                        <div className="text-[10px] text-slate-400">
                          {trade.profit_loss_contract >= 0 ? "+" : "-"}$
                          {Math.abs(trade.profit_loss_contract).toFixed(0)} / contract
                        </div>
                        {trade.estimated_net_pnl_contract != null && (
                          <div className="text-[10px] text-slate-500">
                            Est. Net: {trade.estimated_net_pnl_contract >= 0 ? "+" : "-"}$
                            {Math.abs(trade.estimated_net_pnl_contract).toFixed(0)}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </section>
    </div>
  );
}
