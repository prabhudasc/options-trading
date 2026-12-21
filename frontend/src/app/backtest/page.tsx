"use client";

import { useMemo, useState } from "react";
import {
  AlertCircle,
  Download,
  Loader2,
  Play,
  TrendingDown,
  TrendingUp,
  Zap,
} from "lucide-react";
import { BacktestChart } from "@/components/BacktestChart";
import { TradingDatePicker, getLastTradingDayBefore } from "@/components/TradingDatePicker";
import { formatTradeTimeCst } from "@/lib/timezone";
import type {
  AlertStrategyMode,
  BacktestExecutionMode,
  BacktestExitReason,
  BacktestRegimeMode,
  LongOtmBacktestResponse,
  RegimeType,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function formatRegimeBadge(regime?: RegimeType | null, subRegime?: string | null) {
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

export default function OtmBacktestPage() {
  const maxDate = useMemo(() => new Date().toISOString().slice(0, 10), []);
  const [tickerInput, setTickerInput] = useState<string>("SPX");
  const [selectedDate, setSelectedDate] = useState<string>(() =>
    getLastTradingDayBefore(new Date().toISOString().slice(0, 10))
  );
  const [strategyMode, setStrategyMode] = useState<AlertStrategyMode>("IRON_CONDOR");
  const [regimeMode, setRegimeMode] = useState<BacktestRegimeMode>("CALM_CONTANGO_ONLY");
  const [executionMode, setExecutionMode] = useState<BacktestExecutionMode>("HYBRID");

  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<LongOtmBacktestResponse | null>(null);
  const [selectedTradeIndex, setSelectedTradeIndex] = useState<number | null>(null);

  const handleRunSimulation = async (e?: React.FormEvent) => {
    e?.preventDefault();
    const cleanedTicker = tickerInput.trim().toUpperCase();
    if (!cleanedTicker) {
      setError("Please enter a ticker symbol (e.g. SPX or SPY).");
      return;
    }

    setLoading(true);
    setError(null);
    setSelectedTradeIndex(null);

    try {
      const res = await fetch(`${API_BASE}/api/backtest/long-otm`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: cleanedTicker,
          date: selectedDate,
          interval: "1m",
          regime_mode: regimeMode,
          execution_mode: executionMode,
          strategy_mode: strategyMode,
        }),
      });

      if (!res.ok) {
        let msg = `Backtest failed (HTTP ${res.status})`;
        try {
          const body = await res.json();
          if (body?.detail) msg = String(body.detail);
        } catch {
          // keep default
        }
        setError(msg);
        setResult(null);
        return;
      }

      const data: LongOtmBacktestResponse = await res.json();
      setResult(data);
    } catch (err) {
      setError(
        err instanceof Error
          ? `Cannot reach backend API: ${err.message}`
          : "Failed to run OTM backtest."
      );
      setResult(null);
    } finally {
      setLoading(false);
    }
  };

  const handleExportCsv = () => {
    if (!result) return;
    const headers = [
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
    const rows = result.trades.map((t) => [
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
    link.download = `${result.ticker}_${result.sim_date}_otm_backtest.csv`;
    link.click();
    URL.revokeObjectURL(url);
  };

  const summary = result?.summary ?? null;

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="flex items-center gap-2 text-base font-bold tracking-wider text-white uppercase">
            <Zap className="h-4 w-4 text-emerald-400" />
            {strategyMode === "IRON_CONDOR"
              ? "0DTE Iron Condor Backtest"
              : "OTM Buy Call & Buy Put Backtest"}
          </h1>
          <p className="text-xs text-slate-400">
            {strategyMode === "IRON_CONDOR"
              ? "2-Tranche 10-Wide Cash-Settled Iron Condor (Morning 09:45 CST · 10–15Δ + Afternoon 12:45 CST · 12–18Δ · Hold to 15:00 CST · FOMC Blackout)"
              : "Pack L-Balanced 25–35Δ Long OTM Level-Conquest (09:00–11:00 CST · Calm Contango · PDH/PDL, Wall, or Coiled ORB30 · 2-Stage Trail +30%/+75% · -48% SL)"}
          </p>
        </div>
      </div>

      {/* Compact Trader Control Bar */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-3">
        <form
          onSubmit={handleRunSimulation}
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

            {/* Ticker Text Box */}
            <div>
              <label
                htmlFor="backtest-ticker-input"
                className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1"
              >
                Ticker
              </label>
              <input
                id="backtest-ticker-input"
                type="text"
                aria-label="Ticker symbol"
                value={tickerInput}
                onChange={(e) => setTickerInput(e.target.value.toUpperCase())}
                placeholder="SPX"
                maxLength={10}
                className="font-mono-num w-28 rounded-md border border-slate-800 bg-[#070b11] px-3 py-1.5 text-xs font-bold uppercase text-white placeholder-slate-500 focus:border-sky-500 focus:outline-none"
              />
            </div>

            {/* Trading Date Picker */}
            <div>
              <label
                htmlFor="backtest-date-picker"
                className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1"
              >
                Trading Date
              </label>
              <TradingDatePicker
                id="backtest-date-picker"
                value={selectedDate}
                maxDate={maxDate}
                onChange={setSelectedDate}
                disabled={loading}
              />
            </div>

            {/* Regime Mode Toggle */}
            <div>
              <label className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1">
                Regime Filter
              </label>
              <div className="flex flex-wrap rounded-md border border-slate-800 bg-[#070b11] p-0.5">
                <button
                  type="button"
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
            <button
              type="submit"
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded-md bg-emerald-600 px-4 py-2 text-xs font-bold tracking-wide text-white hover:bg-emerald-500 disabled:opacity-50 transition-colors"
            >
              {loading ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  Running Backtest...
                </>
              ) : (
                <>
                  <Play className="h-3.5 w-3.5" />
                  Run Simulation
                </>
              )}
            </button>
          </div>
        </form>

        {error && (
          <div className="flex items-start gap-2.5 rounded-md border border-rose-500/50 bg-rose-950/35 px-3.5 py-2.5 text-xs text-rose-200">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
            <div>
              <div className="font-bold text-rose-300 uppercase tracking-wide text-[11px]">
                ThetaData Backtest Error
              </div>
              <p className="mt-0.5 leading-relaxed">{error}</p>
            </div>
          </div>
        )}
      </section>

      {/* 1-Row Session Scorecard + CSV Export */}
      {result && summary && (
        <section className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5">
            <div className="text-[10px] font-semibold text-slate-500 uppercase">Total Trades</div>
            <div className="font-mono-num mt-1 text-2xl font-bold text-white">
              {summary.total_trades}
            </div>
            <div className="font-mono-num text-[11px] text-slate-400">
              {result.ticker} • {result.sim_date} ({result.total_bars} bars)
            </div>
          </div>

          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5">
            <div className="text-[10px] font-semibold text-slate-500 uppercase">Win Rate</div>
            <div className="font-mono-num mt-1 text-2xl font-bold text-sky-400">
              {summary.win_rate_pct.toFixed(1)}%
            </div>
            <div className="font-mono-num text-[11px] text-slate-400">
              {summary.wins}W / {summary.losses}L
            </div>
          </div>

          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5">
            <div className="flex items-center justify-between text-[10px] font-semibold text-slate-500 uppercase">
              <span>Net P&amp;L (1 Contract)</span>
              {summary.net_pnl >= 0 ? (
                <TrendingUp className="h-3.5 w-3.5 text-emerald-400" />
              ) : (
                <TrendingDown className="h-3.5 w-3.5 text-rose-400" />
              )}
            </div>
            <div
              className={`font-mono-num mt-1 text-2xl font-bold ${
                summary.net_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
              }`}
            >
              {summary.net_pnl_contract >= 0 ? "+" : "-"}$
              {Math.abs(summary.net_pnl_contract).toFixed(2)}
            </div>
            <div className="font-mono-num text-[11px] text-slate-400">
              {summary.net_pnl >= 0 ? "+" : "-"}${Math.abs(summary.net_pnl).toFixed(2)} / option
            </div>
            {summary.estimated_net_pnl_contract != null && (
              <div
                className={`font-mono-num text-[11px] font-semibold ${
                  summary.estimated_net_pnl_contract >= 0 ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                Est. Net: {summary.estimated_net_pnl_contract >= 0 ? "+" : "-"}$
                {Math.abs(summary.estimated_net_pnl_contract).toFixed(2)}
              </div>
            )}
          </div>

          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5 flex flex-col justify-between">
            <div>
              <div className="text-[10px] font-semibold text-slate-500 uppercase">
                {result.strategy_mode === "IRON_CONDOR"
                  ? "Cash Settlement (15:00 CST)"
                  : "Exits (TP / Trail / SL / Time)"}
              </div>
              {result.strategy_mode === "IRON_CONDOR" ? (
                <div className="font-mono-num mt-1 text-lg font-bold text-indigo-300">
                  {summary.eod_closes} EXP
                </div>
              ) : (
                <div className="font-mono-num mt-1 text-lg font-bold">
                  <span className="text-emerald-400">{summary.tp_hits} TP</span>
                  {(summary.trailing_stops ?? 0) > 0 && (
                    <>
                      <span className="text-slate-600"> / </span>
                      <span className="text-sky-400">{summary.trailing_stops} TR</span>
                    </>
                  )}
                  <span className="text-slate-600"> / </span>
                  <span className="text-rose-400">{summary.sl_hits} SL</span>
                  {(summary.time_stops ?? 0) > 0 && (
                    <>
                      <span className="text-slate-600"> / </span>
                      <span className="text-amber-400">{summary.time_stops} TM</span>
                    </>
                  )}
                  <span className="text-slate-600"> / </span>
                  <span className="text-slate-300">{summary.eod_closes} EOD</span>
                </div>
              )}
            </div>
            {result.trades.length > 0 && (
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

      {/* Simulated Underlying Chart with Entry/Exit Signals */}
      {result && (result.candles?.length ?? 0) > 0 && (
        <BacktestChart
          ticker={result.ticker}
          simDate={result.sim_date}
          candles={result.candles ?? []}
          indicators={result.indicators ?? []}
          sessionLevels={result.session_levels ?? null}
          trades={result.trades}
          selectedTradeIndex={selectedTradeIndex}
          onClearSelection={() => setSelectedTradeIndex(null)}
        />
      )}

      {/* Focused 5-Column Trade Output Table */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-2.5">
          <div className="flex items-center gap-3">
            <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
              Simulated OTM Call / Put Alerts
            </h2>
            {result && result.trades.length > 0 && (
              <span className="hidden sm:inline text-[11px] text-slate-500">
                Click any row to zoom chart
              </span>
            )}
          </div>
          <span className="font-mono-num text-[11px] text-slate-400">
            {result ? `${result.trades.length} trade${result.trades.length === 1 ? "" : "s"}` : "Ready"}
          </span>
        </div>

        <div className="overflow-x-auto">
          {!result ? (
            <div className="flex h-52 items-center justify-center text-xs text-slate-500">
              Enter a ticker, pick a trading date, and click Run Simulation to backtest OTM Buy Calls &amp; Buy Puts.
            </div>
          ) : result.trades.length === 0 ? (
            <div className="flex h-52 flex-col items-center justify-center gap-1.5 px-4 text-center text-xs text-slate-400">
              <div className="font-semibold text-slate-200">
                No OTM Buy Call or Buy Put triggers fired on {result.sim_date}.
              </div>
              <p className="max-w-md text-slate-500">
                {result.regime_mode === "POS_GEX_ONLY"
                  ? "This session had no Positive Net GEX (Net GEX > 0) C6-SL30 launch setups during 09:05–11:00 CST. Switch to 'All Regimes' to inspect NEG_GEX sessions."
                  : result.regime_mode === "CALM_CONTANGO_ONLY"
                    ? "This session had no Calm Contango (VIX1D < VIX & VIX1D < 30) high-conviction setups during 09:05–11:00 CST. Switch to 'All Regimes' to test panic-volatility sessions."
                    : result.regime_mode === "SWEET_SPOT_ONLY"
                      ? "This session had no Negative Net GEX + Calm Contango setups during 09:05–11:00 CST. Switch to 'POS_GEX' or 'All Regimes' to inspect all trades."
                      : result.regime_mode === "TREND_VOLATILE_ONLY"
                        ? "This session stayed in MEAN_REVERSION (positive Net GEX & VIX contango) or lacked momentum breakouts. Switch Regime Filter to 'POS_GEX' or 'All Regimes' to test directional triggers."
                        : "No liquid 25–35Δ high-conviction contracts aligned with TWAP ≤ 0.25 EM & Mom ≤ 2.2 ATR during the 09:05–11:00 CST window."}
              </p>
            </div>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="bg-[#080d15] text-[10px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="px-4 py-2.5">Ticker</th>
                  <th className="px-4 py-2.5">Regime</th>
                  <th className="px-4 py-2.5">Ticker Price at Alert</th>
                  <th className="px-4 py-2.5">Entry Price</th>
                  <th className="px-4 py-2.5">Exit Price</th>
                  <th className="px-4 py-2.5 text-right">Profit / Loss</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono-num">
                {result.trades.map((trade, idx) => {
                  const isWin = trade.profit_loss >= 0;
                  const badge = formatExitBadge(trade.exit_reason);
                  const regimeBadge = formatRegimeBadge(trade.regime, trade.sub_regime);
                  const isIc = trade.strategy === "IRON_CONDOR";
                  const isCall = trade.strategy === "LONG_CALL";
                  const isSelected = selectedTradeIndex === idx;

                  return (
                    <tr
                      key={`${trade.contract}-${trade.entry_time_et}-${idx}`}
                      onClick={() =>
                        setSelectedTradeIndex((prev) => (prev === idx ? null : idx))
                      }
                      className={`cursor-pointer transition-colors ${
                        isSelected
                          ? "bg-sky-500/10 ring-1 ring-inset ring-sky-500/40"
                          : "hover:bg-slate-800/30"
                      }`}
                    >
                      {/* 1. Ticker */}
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

                      {/* 2. Engine-Selected Regime */}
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

                      {/* 3. Ticker Price at Alert */}
                      <td className="px-4 py-3 font-semibold text-slate-100">
                        ${trade.ticker_price_at_alert.toLocaleString("en-US", {
                          minimumFractionDigits: 2,
                          maximumFractionDigits: 2,
                        })}
                      </td>

                      {/* 4. Entry Price */}
                      <td className="px-4 py-3">
                        <div className="font-semibold text-slate-100">
                          ${trade.entry_price.toFixed(2)}
                        </div>
                        <div className="text-[10px] text-slate-500">
                          {formatTradeTimeCst(trade.entry_epoch, trade.entry_time_et)}
                        </div>
                      </td>

                      {/* 5. Exit Price */}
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

                      {/* 5. Profit / Loss */}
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
