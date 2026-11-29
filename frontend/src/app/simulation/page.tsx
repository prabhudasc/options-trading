"use client";

import { useMemo, useState } from "react";
import {
  AlertCircle,
  FastForward,
  History,
  Loader2,
  Pause,
  Play,
  PlayCircle,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { GexProfilePanel } from "@/components/GexProfilePanel";
import { MainCandlestickChart } from "@/components/MainCandlestickChart";
import { TradeTicketAndAlerts } from "@/components/TradeTicketAndAlerts";
import { TradingDatePicker } from "@/components/TradingDatePicker";
import { useMarketStreamContext } from "@/context/MarketStreamContext";
import { useSimulation } from "@/hooks/useSimulation";
import { formatCstClock } from "@/lib/timezone";
import type { CandleInterval, SimSpeed, TickerSymbol } from "@/types/market";

const SPEEDS: SimSpeed[] = ["1x", "5x", "15x", "60x", "INSTANT"];

function getLastWeekdayISO(): string {
  const d = new Date();
  d.setDate(d.getDate() - 1);
  while (d.getDay() === 0 || d.getDay() === 6) {
    d.setDate(d.getDate() - 1);
  }
  return d.toISOString().slice(0, 10);
}

export default function SimulationPage() {
  const { engineConfig } = useMarketStreamContext();
  const [selectedTicker, setSelectedTicker] = useState<TickerSymbol>("SPX");
  const [selectedDate, setSelectedDate] = useState<string>(() => getLastWeekdayISO());
  const [selectedInterval, setSelectedInterval] = useState<CandleInterval>("1m");
  const [selectedSpeed, setSelectedSpeed] = useState<SimSpeed>("5x");

  const {
    runId,
    status,
    speed,
    barIndex,
    totalBars,
    progressPct,
    error,
    marketState,
    candles,
    positions,
    alerts,
    activeSummary,
    savedRuns,
    startSimulation,
    controlSimulation,
    loadSavedRun,
  } = useSimulation();

  const maxDate = useMemo(() => new Date().toISOString().slice(0, 10), []);
  const isBusy = status === "LOADING";
  const isRunning = status === "RUNNING";
  const isPaused = status === "PAUSED";
  const hasActiveSession = runId !== null && (isRunning || isPaused || status === "COMPLETED");

  const simClockCst = marketState?.timestamp
    ? formatCstClock(marketState.timestamp, true)
    : "08:30:00 CST";

  const handleStart = () => {
    startSimulation({
      ticker: selectedTicker,
      date: selectedDate,
      interval: selectedInterval,
      speed: selectedSpeed,
    });
  };

  const handleSpeedClick = (nextSpeed: SimSpeed) => {
    setSelectedSpeed(nextSpeed);
    if (isRunning || isPaused) {
      controlSimulation(nextSpeed === "INSTANT" ? "instant" : isPaused ? "pause" : "play", nextSpeed);
    }
  };

  const fmt = (val: number | null | undefined, digits = 2): string =>
    typeof val === "number" && Number.isFinite(val) ? val.toFixed(digits) : "--";

  const volSpread =
    marketState !== null &&
    typeof marketState.vix === "number" &&
    Number.isFinite(marketState.vix) &&
    typeof marketState.vix1d === "number" &&
    Number.isFinite(marketState.vix1d)
      ? marketState.vix - marketState.vix1d
      : null;
  const cbActive = marketState?.circuit_breaker.active ?? false;

  return (
    <div className="space-y-4">
      {/* Page Header */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="flex items-center gap-2 text-base font-bold tracking-wider text-white uppercase">
            <PlayCircle className="h-4 w-4 text-sky-400" />
            Historical Market Replay &amp; Simulation
          </h1>
          <p className="text-xs text-slate-400">
            Replays real ThetaData v3 historical intraday chains (08:30–15:00 CST) through the exact live GEX, regime, circuit breaker, and mechanical exit engine — saved to isolated SQLite history with webhooks muted.
          </p>
        </div>

        <div className="flex items-center gap-2 font-mono-num text-[11px]">
          <span
            className={`rounded border px-2 py-0.5 font-semibold ${
              engineConfig?.thetadata_configured
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                : "border-amber-500/40 bg-amber-500/15 text-amber-300"
            }`}
          >
            {engineConfig?.thetadata_configured
              ? "THETADATA KEY: CONFIGURED"
              : "THETADATA KEY: NOT SET IN .env"}
          </span>
          <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-slate-400">
            WEBHOOKS: MUTED
          </span>
        </div>
      </div>

      {/* Setup & Interactive Replay Control Bar */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-3">
          {/* Inputs: Ticker, Date Picker, Interval, Speed */}
          <div className="flex flex-wrap items-end gap-3">
            <div>
              <label className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1">
                Ticker
              </label>
              <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
                {(["SPX", "SPY"] as TickerSymbol[]).map((sym) => (
                  <button
                    key={sym}
                    type="button"
                    onClick={() => setSelectedTicker(sym)}
                    className={`rounded px-3 py-1.5 font-mono-num text-xs font-semibold transition-colors ${
                      selectedTicker === sym
                        ? "bg-slate-800 text-white"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {sym}
                  </button>
                ))}
              </div>
            </div>

            <div>
              <label
                htmlFor="sim-date-picker"
                className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1"
              >
                Trading Date
              </label>
              <TradingDatePicker
                id="sim-date-picker"
                value={selectedDate}
                maxDate={maxDate}
                onChange={setSelectedDate}
                disabled={isBusy}
              />
            </div>

            <div>
              <label className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1">
                Bar Step
              </label>
              <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
                {(["1m", "5m"] as CandleInterval[]).map((iv) => (
                  <button
                    key={iv}
                    type="button"
                    onClick={() => setSelectedInterval(iv)}
                    className={`rounded px-2.5 py-1.5 font-mono-num text-xs font-semibold transition-colors ${
                      selectedInterval === iv
                        ? "bg-sky-500/20 text-sky-300"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {iv}
                  </button>
                ))}
              </div>
            </div>

            <div>
              <label className="block text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1">
                Replay Speed
              </label>
              <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
                {SPEEDS.map((sp) => {
                  const active = (isRunning || isPaused ? speed : selectedSpeed) === sp;
                  return (
                    <button
                      key={sp}
                      type="button"
                      onClick={() => handleSpeedClick(sp)}
                      className={`rounded px-2 py-1.5 font-mono-num text-[11px] font-semibold transition-colors ${
                        active
                          ? "bg-sky-500/20 text-sky-300"
                          : "text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      {sp}
                    </button>
                  );
                })}
              </div>
            </div>
          </div>

          {/* Action Buttons */}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleStart}
              disabled={isBusy}
              className="inline-flex items-center gap-1.5 rounded-md bg-emerald-600 px-4 py-2 text-xs font-bold tracking-wide text-white hover:bg-emerald-500 disabled:opacity-50 transition-colors"
            >
              {isBusy ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  Loading ThetaData...
                </>
              ) : (
                <>
                  <Play className="h-3.5 w-3.5" />
                  Run Simulation
                </>
              )}
            </button>

            {hasActiveSession && (
              <>
                <button
                  type="button"
                  onClick={() => controlSimulation(isRunning ? "pause" : "play")}
                  disabled={status === "COMPLETED"}
                  className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-800 px-3 py-2 text-xs font-semibold text-slate-100 hover:bg-slate-700 disabled:opacity-40 transition-colors"
                >
                  {isRunning ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                  {isRunning ? "Pause" : "Resume"}
                </button>

                <button
                  type="button"
                  onClick={() => controlSimulation("instant", "INSTANT")}
                  disabled={status === "COMPLETED"}
                  className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/15 px-3 py-2 text-xs font-semibold text-sky-300 hover:bg-sky-500/25 disabled:opacity-40 transition-colors"
                >
                  <FastForward className="h-3.5 w-3.5" />
                  Fast-Forward
                </button>

                <button
                  type="button"
                  onClick={() => controlSimulation("reset", selectedSpeed)}
                  className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#070b11] px-3 py-2 text-xs font-semibold text-slate-300 hover:bg-slate-800 transition-colors"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  Reset
                </button>
              </>
            )}
          </div>
        </div>

        {/* Progress Bar & Replay Clock */}
        <div className="space-y-1.5 pt-1">
          <div className="flex flex-wrap items-center justify-between gap-2 font-mono-num text-[11px]">
            <div className="flex items-center gap-3">
              <span className="text-slate-400">
                Status:{" "}
                <strong
                  className={
                    status === "RUNNING"
                      ? "text-emerald-400"
                      : status === "COMPLETED"
                      ? "text-sky-400"
                      : status === "ERROR"
                      ? "text-rose-400"
                      : "text-amber-300"
                  }
                >
                  {status}
                </strong>
              </span>
              {activeSummary && (
                <span className="text-slate-400">
                  Run #{activeSummary.id} • {activeSummary.ticker} • {activeSummary.sim_date} (
                  {activeSummary.interval})
                </span>
              )}
            </div>
            <div className="flex items-center gap-3 text-slate-300">
              <span>Sim Clock: {simClockCst}</span>
              <span>
                Bar {barIndex} / {totalBars} ({progressPct.toFixed(0)}%)
              </span>
            </div>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className={`h-full rounded-full transition-all duration-200 ${
                status === "COMPLETED"
                  ? "bg-emerald-400"
                  : status === "ERROR"
                  ? "bg-rose-500"
                  : "bg-sky-400"
              }`}
              style={{ width: `${Math.min(100, progressPct)}%` }}
            />
          </div>
        </div>

        {/* Strict ThetaData Error Callout */}
        {error && (
          <div className="flex items-start gap-2.5 rounded-md border border-rose-500/50 bg-rose-950/35 px-3.5 py-2.5 text-xs text-rose-200">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
            <div>
              <div className="font-bold text-rose-300 uppercase tracking-wide text-[11px]">
                ThetaData Historical Data Error
              </div>
              <p className="mt-0.5 leading-relaxed">{error}</p>
            </div>
          </div>
        )}
      </section>

      {/* Simulated Session Telemetry & KPI Summary Strip */}
      {marketState && activeSummary && (
        <section className="grid grid-cols-2 gap-3 lg:grid-cols-6">
          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold text-slate-500 uppercase">Sim Spot</div>
            <div className="font-mono-num mt-1 text-lg font-bold text-white">
              {fmt(marketState.spot, 2)}
            </div>
          </div>
          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold text-slate-500 uppercase">VIX / VIX1D</div>
            <div className="font-mono-num mt-1 text-sm font-bold text-slate-100">
              {fmt(marketState.vix, 2)} / {fmt(marketState.vix1d, 2)}
            </div>
            <div
              className={`font-mono-num text-[10px] font-semibold ${
                volSpread !== null && volSpread > 0 ? "text-emerald-400" : "text-rose-400"
              }`}
            >
              {volSpread !== null ? `${volSpread >= 0 ? "+" : ""}${volSpread.toFixed(2)}` : "--"}
            </div>
          </div>
          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold text-slate-500 uppercase">Sim Regime</div>
            <div
              className={`font-mono-num mt-1 text-xs font-bold ${
                marketState.regime === "MEAN_REVERSION" ? "text-emerald-400" : "text-rose-400"
              }`}
            >
              {marketState.regime}
            </div>
          </div>
          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold text-slate-500 uppercase">Breaker Gate</div>
            <div
              className={`mt-1 inline-flex items-center gap-1 font-mono-num text-xs font-bold ${
                cbActive ? "text-rose-400" : "text-emerald-400"
              }`}
            >
              {cbActive ? (
                <>
                  <ShieldAlert className="h-3.5 w-3.5" /> LOCKED
                </>
              ) : (
                <>
                  <ShieldCheck className="h-3.5 w-3.5" /> CLEAR
                </>
              )}
            </div>
          </div>
          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold text-slate-500 uppercase">TP / SL Hits</div>
            <div className="font-mono-num mt-1 text-base font-bold">
              <span className="text-emerald-400">{activeSummary.tp_hits} TP</span>
              <span className="text-slate-600"> / </span>
              <span className="text-rose-400">{activeSummary.sl_hits} SL</span>
            </div>
          </div>
          <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold text-slate-500 uppercase">Sim Net P&amp;L</div>
            <div
              className={`font-mono-num mt-1 text-lg font-bold ${
                activeSummary.net_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
              }`}
            >
              {activeSummary.net_pnl >= 0 ? "+" : ""}${activeSummary.net_pnl.toFixed(2)}
            </div>
          </div>
        </section>
      )}

      {/* Primary Replay Workspace: Candlesticks + Side-by-Side Horizontal GEX Profile */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="lg:col-span-8">
          <MainCandlestickChart
            ticker={(activeSummary?.ticker as TickerSymbol) || selectedTicker}
            interval={activeSummary?.interval || selectedInterval}
            onSelectInterval={setSelectedInterval}
            candles={candles}
            marketState={marketState}
          />
        </div>
        <div className="lg:col-span-4">
          <GexProfilePanel marketState={marketState} />
        </div>
      </div>

      {/* Simulated Trade Ticket + Fired Alerts & Positions */}
      <TradeTicketAndAlerts
        marketState={marketState}
        positions={positions}
        alerts={alerts}
        onClosePosition={() => {}}
      />

      {/* Saved Simulation Runs History (Isolated SQLite Table) */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-2.5">
          <div className="flex items-center gap-2">
            <History className="h-4 w-4 text-sky-400" />
            <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
              Saved Simulation Runs (SQLite History)
            </h2>
          </div>
          <span className="text-[11px] text-slate-500">Click any past run to inspect its alerts &amp; positions</span>
        </div>

        <div className="overflow-x-auto">
          {savedRuns.length === 0 ? (
            <div className="flex h-32 items-center justify-center text-xs text-slate-500">
              No historical simulation runs saved yet. Pick a ticker and trading date above to launch your first replay.
            </div>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="bg-[#080d15] text-[10px] uppercase tracking-wider text-slate-500">
                <tr>
                  <th className="px-4 py-2">Run</th>
                  <th className="px-3 py-2">Ticker / Date</th>
                  <th className="px-3 py-2">Step</th>
                  <th className="px-3 py-2">Progress</th>
                  <th className="px-3 py-2">Alerts</th>
                  <th className="px-3 py-2">TP / SL</th>
                  <th className="px-3 py-2">Net P&amp;L</th>
                  <th className="px-4 py-2 text-right">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono-num">
                {savedRuns.map((run) => {
                  const selected = run.id === runId;
                  return (
                    <tr
                      key={run.id}
                      onClick={() => loadSavedRun(run.id)}
                      className={`cursor-pointer transition-colors ${
                        selected ? "bg-sky-500/10" : "hover:bg-slate-800/35"
                      }`}
                    >
                      <td className="px-4 py-2.5 text-slate-400">#{run.id}</td>
                      <td className="px-3 py-2.5 font-semibold text-slate-100">
                        {run.ticker} • {run.sim_date}
                      </td>
                      <td className="px-3 py-2.5 text-slate-400">{run.interval}</td>
                      <td className="px-3 py-2.5 text-slate-300">
                        {run.completed_bars}/{run.total_bars}
                      </td>
                      <td className="px-3 py-2.5 text-sky-300">{run.total_alerts}</td>
                      <td className="px-3 py-2.5">
                        <span className="text-emerald-400">{run.tp_hits}</span>
                        <span className="text-slate-600"> / </span>
                        <span className="text-rose-400">{run.sl_hits}</span>
                      </td>
                      <td
                        className={`px-3 py-2.5 font-semibold ${
                          run.net_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {run.net_pnl >= 0 ? "+" : ""}${run.net_pnl.toFixed(2)}
                      </td>
                      <td className="px-4 py-2.5 text-right">
                        <span
                          className={`rounded px-2 py-0.5 text-[10px] font-bold ${
                            run.status === "COMPLETED"
                              ? "bg-emerald-500/15 text-emerald-300"
                              : run.status === "RUNNING"
                              ? "bg-sky-500/15 text-sky-300"
                              : run.status === "ERROR"
                              ? "bg-rose-500/15 text-rose-300"
                              : "bg-slate-800 text-slate-300"
                          }`}
                        >
                          {run.status}
                        </span>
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
