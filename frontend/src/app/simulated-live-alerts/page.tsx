"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  Download,
  FastForward,
  Loader2,
  Pause,
  Play,
  RotateCcw,
  Wifi,
  WifiOff,
} from "lucide-react";
import { SessionTimeBar } from "@/components/SessionTimeBar";
import { TradingDatePicker, getLastTradingDayBefore } from "@/components/TradingDatePicker";
import {
  formatCstClock,
  formatCstFullDateTime,
  formatDurationHeld,
  getTodayCstDate,
} from "@/lib/timezone";
import type {
  BacktestExitReason,
  LiveAlertRecord,
  LiveAlertsSummary,
  LiveStrategyMode,
  LiveTickerTelemetry,
  RegimeType,
  SimLiveAlertControlAction,
  SimLiveAlertDataSource,
  SimLiveAlertFramePayload,
  SimLiveAlertResolution,
  SimLiveAlertSessionInfo,
  SimLiveAlertSpeed,
  SimStatus,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const SPEEDS: SimLiveAlertSpeed[] = ["1x", "5x", "15x", "60x"];
const SIM_STRATEGY_MODES: { value: LiveStrategyMode; label: string; activeCls: string }[] = [
  { value: "BOTH", label: "Both", activeCls: "bg-sky-500/25 text-sky-200" },
  { value: "IRON_CONDOR", label: "Iron Condor", activeCls: "bg-indigo-500/25 text-indigo-200" },
  { value: "LONG_OTM", label: "Long OTM", activeCls: "bg-emerald-500/20 text-emerald-300" },
];
const RESOLUTIONS: { value: SimLiveAlertResolution; label: string; hint: string }[] = [
  { value: "5s", label: "5s", hint: "5s (Live Parity)" },
  { value: "15s", label: "15s", hint: "15s (Balanced)" },
  { value: "1m", label: "1m", hint: "1m (Fast)" },
];

function resolveSimLiveAlertsWsUrl(sessionId: string): string {
  const custom = process.env.NEXT_PUBLIC_WS_URL;
  if (custom) {
    if (custom.includes("/ws/market-state")) {
      return custom.replace("/ws/market-state", `/ws/simulated-live-alerts/${sessionId}`);
    }
    return custom.replace(/\/+$/, "") + `/ws/simulated-live-alerts/${sessionId}`;
  }
  return (
    API_BASE.replace(/^http/, "ws").replace(/\/+$/, "") +
    `/ws/simulated-live-alerts/${sessionId}`
  );
}

function formatMacroRegimeBadge(regime: RegimeType) {
  if (regime === "MEAN_REVERSION") {
    return {
      label: "MEAN_REVERSION",
      cls: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
    };
  }
  return {
    label: "TREND_VOLATILE",
    cls: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  };
}

function formatSubRegimeBadge(subRegime: string) {
  const upper = subRegime.toUpperCase();
  if (upper.includes("PANIC")) {
    return "border-rose-500/40 bg-rose-500/15 text-rose-300";
  }
  if (upper.includes("NEG_GEX")) {
    return "border-sky-500/40 bg-sky-500/15 text-sky-300";
  }
  return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
}

function formatExitBadge(reason: BacktestExitReason | null) {
  if (reason === "TAKE_PROFIT") {
    return { label: "TP", cls: "bg-emerald-500/20 text-emerald-300 border-emerald-500/40" };
  }
  if (reason === "TRAILING_STOP") {
    return { label: "TRAIL", cls: "bg-sky-500/20 text-sky-300 border-sky-500/40" };
  }
  if (reason === "TIME_STOP") {
    return { label: "TIME", cls: "bg-amber-500/20 text-amber-300 border-amber-500/40" };
  }
  if (reason === "STOP_LOSS") {
    return { label: "SL", cls: "bg-rose-500/20 text-rose-300 border-rose-500/40" };
  }
  if (reason === "EXPIRATION") {
    return { label: "EXP", cls: "bg-indigo-500/20 text-indigo-300 border-indigo-500/40" };
  }
  return { label: "EOD", cls: "bg-slate-700/60 text-slate-300 border-slate-600" };
}

function csvCell(val: string | number): string {
  const s = String(val);
  if (s.includes(",") || s.includes('"') || s.includes("\n")) {
    return `"${s.replaceAll('"', '""')}"`;
  }
  return s;
}

const EMPTY_SUMMARY: LiveAlertsSummary = {
  total_alerts: 0,
  open_alerts: 0,
  closed_alerts: 0,
  wins: 0,
  losses: 0,
  win_rate_pct: 0,
  net_pnl: 0,
  net_pnl_contract: 0,
};

export default function SimulatedLiveAlertsPage() {
  const maxDate = useMemo(() => getTodayCstDate(), []);
  const [tickerInput, setTickerInput] = useState<string>("SPX");
  const [selectedDate, setSelectedDate] = useState<string>(() =>
    getLastTradingDayBefore(getTodayCstDate())
  );
  const [selectedResolution, setSelectedResolution] = useState<SimLiveAlertResolution>("5s");
  const [selectedStrategyMode, setSelectedStrategyMode] = useState<LiveStrategyMode>("BOTH");
  const [dataSource, setDataSource] = useState<SimLiveAlertDataSource>("HISTORICAL");
  const [selectedSpeed, setSelectedSpeed] = useState<SimLiveAlertSpeed>("5x");

  const [sessionId, setSessionId] = useState<string | null>(null);
  const [status, setStatus] = useState<SimStatus>("IDLE");
  const [barIndex, setBarIndex] = useState<number>(0);
  const [totalBars, setTotalBars] = useState<number>(0);
  const [progressPct, setProgressPct] = useState<number>(0);
  const [currentTimeCst, setCurrentTimeCst] = useState<string>("08:30:00 CST");
  const [currentTimestamp, setCurrentTimestamp] = useState<string | null>(null);
  const [telemetry, setTelemetry] = useState<LiveTickerTelemetry | null>(null);
  const [summary, setSummary] = useState<LiveAlertsSummary>(EMPTY_SUMMARY);
  const [alerts, setAlerts] = useState<LiveAlertRecord[]>([]);
  const [wsConnected, setWsConnected] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [flashAlert, setFlashAlert] = useState<{ id: number; kind: "created" | "win" | "loss" } | null>(
    null
  );

  const wsRef = useRef<WebSocket | null>(null);
  const flashTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const closeSocket = () => {
    if (wsRef.current) {
      if (
        wsRef.current.readyState === WebSocket.OPEN ||
        wsRef.current.readyState === WebSocket.CONNECTING
      ) {
        wsRef.current.close();
      }
      wsRef.current = null;
    }
    setWsConnected(false);
  };

  useEffect(() => {
    return () => {
      closeSocket();
      if (flashTimerRef.current) clearTimeout(flashTimerRef.current);
    };
  }, []);

  const connectWebSocket = (sid: string) => {
    closeSocket();
    try {
      const ws = new WebSocket(resolveSimLiveAlertsWsUrl(sid));
      wsRef.current = ws;

      ws.onopen = () => {
        setWsConnected(true);
      };

      ws.onmessage = (event) => {
        try {
          const frame: SimLiveAlertFramePayload = JSON.parse(event.data);
          setStatus(frame.status);
          setSelectedSpeed(frame.speed);
          if (frame.resolution) {
            setSelectedResolution(frame.resolution);
          }
          if (frame.strategy_mode) {
            setSelectedStrategyMode(frame.strategy_mode);
          }
          if (frame.data_source) {
            setDataSource(frame.data_source);
          }
          setBarIndex(frame.bar_index);
          setTotalBars(frame.total_bars);
          setProgressPct(frame.progress_pct);
          setCurrentTimeCst(frame.current_time_cst);
          setCurrentTimestamp(frame.current_timestamp);
          setTelemetry(frame.telemetry);
          setSummary(frame.summary);
          setAlerts(frame.alerts);

          if (frame.error_message) {
            setError(frame.error_message);
          }

          if (
            (frame.event_type === "alert_created" || frame.event_type === "alert_updated") &&
            frame.changed_alert_id !== null
          ) {
            const changed = frame.alerts.find((a) => a.id === frame.changed_alert_id);
            const kind: "created" | "win" | "loss" =
              frame.event_type === "alert_created"
                ? "created"
                : (changed?.profit_loss ?? 0) >= 0
                  ? "win"
                  : "loss";
            setFlashAlert({ id: frame.changed_alert_id, kind });
            if (flashTimerRef.current) clearTimeout(flashTimerRef.current);
            flashTimerRef.current = setTimeout(() => setFlashAlert(null), 1800);
          }
        } catch {
          // Ignore malformed frame
        }
      };

      ws.onclose = () => {
        setWsConnected(false);
      };

      ws.onerror = () => {
        setWsConnected(false);
      };
    } catch {
      setWsConnected(false);
    }
  };

  const handleStartSimulation = async (e?: React.FormEvent) => {
    e?.preventDefault();
    const cleanedTicker = tickerInput.trim().toUpperCase();
    if (!cleanedTicker) {
      setError("Please enter a valid ticker symbol (e.g. SPX or SPY).");
      return;
    }

    setError(null);
    setStatus("LOADING");
    setDataSource("HISTORICAL");
    setAlerts([]);
    setSummary(EMPTY_SUMMARY);
    setTelemetry(null);
    setBarIndex(0);
    setTotalBars(0);
    setProgressPct(0);
    setCurrentTimeCst("08:30:00 CST");
    setCurrentTimestamp(null);
    setFlashAlert(null);

    try {
      const res = await fetch(`${API_BASE}/api/simulated-live-alerts/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: cleanedTicker,
          date: selectedDate,
          speed: selectedSpeed,
          resolution: selectedResolution,
          strategy_mode: selectedStrategyMode,
        }),
      });

      if (!res.ok) {
        let msg = `Simulation failed to start (HTTP ${res.status})`;
        try {
          const body = await res.json();
          if (body?.detail) msg = String(body.detail);
        } catch {
          // Ignore JSON parse errors
        }
        throw new Error(msg);
      }

      const info: SimLiveAlertSessionInfo = await res.json();
      setSessionId(info.session_id);
      setStatus(info.status);
      setSelectedSpeed(info.speed);
      if (info.resolution) {
        setSelectedResolution(info.resolution);
      }
      if (info.data_source) {
        setDataSource(info.data_source);
      }
      setBarIndex(info.bar_index);
      setTotalBars(info.total_bars);
      setProgressPct(info.progress_pct);
      setCurrentTimeCst(info.current_time_cst);
      connectWebSocket(info.session_id);
    } catch (err) {
      setStatus("ERROR");
      setError(err instanceof Error ? err.message : "Failed to start simulated live alerts.");
    }
  };

  const sendControl = async (
    action: SimLiveAlertControlAction,
    nextSpeed?: SimLiveAlertSpeed
  ) => {
    if (!sessionId) return;
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/simulated-live-alerts/${sessionId}/control`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action,
          ...(nextSpeed ? { speed: nextSpeed } : {}),
        }),
      });
      if (!res.ok) {
        let msg = `Control request failed (HTTP ${res.status})`;
        try {
          const body = await res.json();
          if (body?.detail) msg = String(body.detail);
        } catch {
          // Ignore
        }
        throw new Error(msg);
      }
      const info: SimLiveAlertSessionInfo = await res.json();
      setStatus(info.status);
      setSelectedSpeed(info.speed);
      setBarIndex(info.bar_index);
      setTotalBars(info.total_bars);
      setProgressPct(info.progress_pct);
      setCurrentTimeCst(info.current_time_cst);
      if (action === "reset") {
        setCurrentTimestamp(null);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to control simulation replay.");
    }
  };

  const handleSpeedClick = (nextSpeed: SimLiveAlertSpeed) => {
    setSelectedSpeed(nextSpeed);
    if (sessionId && (status === "RUNNING" || status === "PAUSED")) {
      sendControl(status === "PAUSED" ? "pause" : "play", nextSpeed);
    }
  };

  const handleExportCsv = () => {
    if (alerts.length === 0) return;
    const headers = [
      "Date",
      "Ticker",
      "Sub Regime",
      "Macro Regime",
      "Ticker Price at Alert",
      "Entry Price",
      "Entry Time",
      "Exit Price",
      "Exit Time",
      "Ticker Price at Exit",
      "Time Held",
      "Profit / Loss",
    ];
    const rows = alerts.map((a) => {
      const isClosed = a.status === "CLOSED" && a.exit_price !== null;
      return [
        csvCell(formatCstFullDateTime(a.triggered_at)),
        csvCell(`${a.ticker} (${a.contract})`),
        csvCell(a.sub_regime),
        csvCell(a.macro_regime),
        csvCell(a.ticker_price_at_alert.toFixed(2)),
        csvCell(a.entry_price.toFixed(2)),
        csvCell(formatCstClock(a.triggered_at, true)),
        csvCell(isClosed ? (a.exit_price ?? 0).toFixed(2) : ""),
        csvCell(isClosed && a.closed_at ? formatCstClock(a.closed_at, true) : ""),
        csvCell(isClosed && a.exit_spot !== null ? a.exit_spot.toFixed(2) : ""),
        csvCell(
          formatDurationHeld(
            a.triggered_at,
            isClosed ? a.closed_at : currentTimestamp || a.triggered_at
          )
        ),
        csvCell(
          isClosed && a.profit_loss !== null && a.profit_loss_pct !== null
            ? `${a.profit_loss >= 0 ? "+" : "-"}$${Math.abs(a.profit_loss).toFixed(2)} (${a.profit_loss_pct >= 0 ? "+" : ""}${a.profit_loss_pct.toFixed(1)}%)`
            : ""
        ),
      ];
    });
    const csv = [headers.join(","), ...rows.map((r) => r.join(","))].join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.setAttribute("download", `simulated-live-alerts-${tickerInput.trim().toUpperCase()}-${selectedDate}.csv`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  const isLoading = status === "LOADING";
  const isRunning = status === "RUNNING";
  const isPaused = status === "PAUSED";
  const hasSession = sessionId !== null && status !== "IDLE" && status !== "LOADING";

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <FastForward className="h-4 w-4 text-sky-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Simulated Live Alerts
            </h1>
            <span
              className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono-num text-[10px] font-bold uppercase ${
                isRunning
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  : isPaused
                    ? "border-amber-500/40 bg-amber-500/15 text-amber-300"
                    : status === "COMPLETED"
                      ? "border-sky-500/40 bg-sky-500/15 text-sky-300"
                      : "border-slate-700 bg-slate-800/70 text-slate-300"
              }`}
            >
              {isRunning && <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse" />}
              {status}
            </span>
            <span
              title={
                dataSource === "RECORDED_LIVE"
                  ? "Replaying exact recorded Live Alerts ticks"
                  : undefined
              }
              className={`rounded-full border px-2 py-0.5 font-mono-num text-[10px] font-bold uppercase ${
                dataSource === "RECORDED_LIVE"
                  ? "border-amber-500/40 bg-amber-500/15 text-amber-300"
                  : selectedResolution === "5s"
                    ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                    : "border-slate-700 bg-slate-800/70 text-slate-300"
              }`}
            >
              {dataSource === "RECORDED_LIVE"
                ? "5s · RECORDED LIVE"
                : selectedResolution === "5s"
                  ? "5s · LIVE PARITY"
                  : selectedResolution}
            </span>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Historical replay version of Live Alerts (08:30–15:00 CST) · Watches OTM alerts trigger with blank Exit Price &amp; P/L and auto-fill when exited (isolated in memory)
          </p>
        </div>

        <div className="flex items-center gap-2 font-mono-num text-[11px]">
          <div className="rounded border border-slate-800 bg-[#0b111b] px-2.5 py-1 text-slate-200">
            {currentTimeCst}
          </div>
          <span
            className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1 font-semibold ${
              wsConnected
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                : "border-slate-800 bg-[#0b111b] text-slate-400"
            }`}
          >
            {wsConnected ? <Wifi className="h-3 w-3" /> : <WifiOff className="h-3 w-3" />}
            {wsConnected ? "REPLAY STREAM" : "STREAM IDLE"}
          </span>
        </div>
      </div>

      {/* Controls Card */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-3">
        <form
          onSubmit={handleStartSimulation}
          className="flex flex-wrap items-end justify-between gap-3"
        >
          <div className="flex flex-wrap items-end gap-3">
            {/* Ticker Selector */}
            <div>
              <label
                htmlFor="sim-live-ticker-input"
                className="mb-1 block text-[10px] font-bold tracking-wider text-slate-400 uppercase"
              >
                Ticker
              </label>
              <div className="flex items-center gap-1.5">
                <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
                  {(["SPX", "SPY"] as const).map((sym) => (
                    <button
                      key={sym}
                      type="button"
                      disabled={isLoading}
                      onClick={() => setTickerInput(sym)}
                      className={`rounded px-2.5 py-1 font-mono-num text-xs font-bold transition-colors ${
                        tickerInput.trim().toUpperCase() === sym
                          ? "bg-sky-500/20 text-sky-300"
                          : "text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      {sym}
                    </button>
                  ))}
                </div>
                <input
                  id="sim-live-ticker-input"
                  aria-label="Ticker symbol"
                  type="text"
                  value={tickerInput}
                  onChange={(e) => setTickerInput(e.target.value.toUpperCase())}
                  maxLength={10}
                  disabled={isLoading}
                  placeholder="SPX"
                  className="font-mono-num w-24 rounded-md border border-slate-800 bg-[#070b11] px-2.5 py-1.5 text-xs font-bold uppercase text-white placeholder-slate-500 focus:border-sky-500 focus:outline-none disabled:opacity-60"
                />
              </div>
            </div>

            {/* Strategy Mode Selector */}
            <div>
              <label className="mb-1 block text-[10px] font-bold tracking-wider text-slate-400 uppercase">
                Strategy
              </label>
              <div
                role="group"
                aria-label="Replay Strategy Mode"
                className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5"
              >
                {SIM_STRATEGY_MODES.map((opt) => (
                  <button
                    key={opt.value}
                    type="button"
                    disabled={isLoading}
                    onClick={() => setSelectedStrategyMode(opt.value)}
                    className={`rounded px-2.5 py-1 font-mono-num text-xs font-bold transition-colors ${
                      selectedStrategyMode === opt.value
                        ? opt.activeCls
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            {/* Trading Date Picker */}
            <div>
              <label
                htmlFor="sim-live-date-picker"
                className="mb-1 block text-[10px] font-bold tracking-wider text-slate-400 uppercase"
              >
                Trading Date
              </label>
              <TradingDatePicker
                id="sim-live-date-picker"
                value={selectedDate}
                maxDate={maxDate}
                onChange={setSelectedDate}
                disabled={isLoading}
              />
            </div>

            {/* Tick Resolution Selector */}
            <div>
              <span className="mb-1 block text-[10px] font-bold tracking-wider text-slate-400 uppercase">
                Resolution
              </span>
              <div
                role="group"
                aria-label="Resolution"
                className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5"
              >
                {RESOLUTIONS.map((opt) => (
                  <button
                    key={opt.value}
                    type="button"
                    title={opt.hint}
                    disabled={isLoading}
                    onClick={() => setSelectedResolution(opt.value)}
                    className={`rounded px-2.5 py-1.5 font-mono-num text-xs font-bold transition-colors disabled:opacity-60 ${
                      selectedResolution === opt.value
                        ? "bg-sky-500/20 text-sky-300"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            {/* Replay Speed Selector */}
            <div>
              <span className="mb-1 block text-[10px] font-bold tracking-wider text-slate-400 uppercase">
                Replay Speed
              </span>
              <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
                {SPEEDS.map((spd) => (
                  <button
                    key={spd}
                    type="button"
                    onClick={() => handleSpeedClick(spd)}
                    className={`rounded px-2.5 py-1.5 font-mono-num text-xs font-bold transition-colors ${
                      selectedSpeed === spd
                        ? "bg-emerald-500/20 text-emerald-300"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {spd}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {/* Action Buttons */}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="submit"
              disabled={isLoading}
              className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/50 bg-emerald-500/20 px-4 py-1.5 font-mono-num text-xs font-bold text-emerald-200 transition-colors hover:bg-emerald-500/30 disabled:opacity-60"
            >
              {isLoading ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Play className="h-3.5 w-3.5" />
              )}
              {isLoading ? "Loading ThetaData..." : "Start Simulation"}
            </button>

            {hasSession && (isRunning || isPaused) && (
              <button
                type="button"
                onClick={() => sendControl(isRunning ? "pause" : "play")}
                className="inline-flex items-center gap-1.5 rounded-md border border-amber-500/40 bg-amber-500/15 px-3 py-1.5 font-mono-num text-xs font-bold text-amber-200 hover:bg-amber-500/25"
              >
                {isRunning ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                {isRunning ? "Pause" : "Resume"}
              </button>
            )}

            {hasSession && (
              <button
                type="button"
                onClick={() => sendControl("reset")}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#070b11] px-3 py-1.5 font-mono-num text-xs font-semibold text-slate-300 hover:border-slate-500 hover:text-white"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                Reset
              </button>
            )}

            <button
              type="button"
              onClick={handleExportCsv}
              disabled={alerts.length === 0}
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#070b11] px-3 py-1.5 font-mono-num text-xs font-semibold text-slate-300 hover:border-slate-500 hover:text-white disabled:opacity-40"
            >
              <Download className="h-3.5 w-3.5" />
              Export CSV
            </button>
          </div>
        </form>

        {/* Replay Progress Bar & Live Simulated Telemetry */}
        <div className="space-y-2 border-t border-slate-800/70 pt-3">
          <div className="flex flex-wrap items-center justify-between gap-2 font-mono-num text-[11px]">
            <div className="flex flex-wrap items-center gap-2">
              {telemetry ? (
                <>
                  <span className="font-bold text-white">{telemetry.ticker}</span>
                  <span className="text-slate-200">${telemetry.spot.toFixed(2)}</span>
                  <span className="text-slate-500">|</span>
                  <span className="text-sky-300">{telemetry.macro_regime}</span>
                  <span className="text-slate-500">·</span>
                  <span className="text-slate-300">{telemetry.sub_regime}</span>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                      telemetry.warmup_ready
                        ? "bg-emerald-500/15 text-emerald-300"
                        : "bg-amber-500/15 text-amber-300"
                    }`}
                  >
                    {telemetry.warmup_bars} bars {telemetry.warmup_ready ? "READY" : "WARMING"}
                  </span>
                </>
              ) : (
                <span className="text-slate-500">
                  Select a ticker, historical date, and replay speed (1x–60x), then click Start Simulation.
                </span>
              )}
            </div>
            <span className="text-slate-400">
              {barIndex} / {totalBars} bars ({progressPct.toFixed(1)}%)
            </span>
          </div>

          <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800/90">
            <div
              className="h-full rounded-full bg-sky-400 transition-all duration-150"
              style={{ width: `${Math.min(100, Math.max(0, progressPct))}%` }}
            />
          </div>

          <SessionTimeBar
            currentTimestamp={currentTimestamp}
            currentTimeCst={currentTimeCst}
            alerts={alerts}
            overrideProgressPct={status === "COMPLETED" ? 100 : null}
          />
        </div>
      </section>

      {error && (
        <div className="flex items-start gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-200">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
          <span>{error}</span>
        </div>
      )}

      {/* 6 Summary KPI Cards */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Total Alerts
          </div>
          <div className="mt-1 font-mono-num text-lg font-bold text-white">
            {summary.total_alerts}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Open Trades
          </div>
          <div className="mt-1 font-mono-num text-lg font-bold text-sky-300">
            {summary.open_alerts}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Closed (W / L)
          </div>
          <div className="mt-1 font-mono-num text-lg font-bold text-slate-100">
            {summary.wins}W / {summary.losses}L
          </div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Win Rate
          </div>
          <div className="mt-1 font-mono-num text-lg font-bold text-slate-100">
            {summary.win_rate_pct.toFixed(1)}%
          </div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Net P&amp;L ($/sh)
          </div>
          <div
            className={`mt-1 font-mono-num text-lg font-bold ${
              summary.net_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
            }`}
          >
            {summary.net_pnl >= 0 ? "+" : "-"}${Math.abs(summary.net_pnl).toFixed(2)}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Net P&amp;L ($/ct)
          </div>
          <div
            className={`mt-1 font-mono-num text-lg font-bold ${
              summary.net_pnl_contract >= 0 ? "text-emerald-400" : "text-rose-400"
            }`}
          >
            {summary.net_pnl_contract >= 0 ? "+" : "-"}$
            {Math.abs(summary.net_pnl_contract).toFixed(0)}
          </div>
        </div>
      </div>

      {/* Exact 8-Column Alert Blotter */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-2.5">
          <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
            Simulated Alert Stream ({tickerInput.trim().toUpperCase()} · {selectedDate})
          </h2>
          <span className="font-mono-num text-[11px] text-slate-400">
            {alerts.length} alert{alerts.length === 1 ? "" : "s"}
          </span>
        </div>

        <div className="overflow-x-auto">
          {alerts.length === 0 ? (
            <div className="flex h-48 flex-col items-center justify-center gap-1.5 px-4 text-center text-xs text-slate-400">
              <div className="font-semibold text-slate-200">
                {isLoading
                  ? `Loading ThetaData historical options chain for ${tickerInput.trim().toUpperCase()} on ${selectedDate}...`
                  : isRunning
                    ? "Replaying session bars — alerts will populate here as high-conviction OTM signals fire."
                    : status === "COMPLETED"
                      ? `No OTM Buy Call / Buy Put alerts triggered for ${tickerInput.trim().toUpperCase()} on ${selectedDate}.`
                      : "Click Start Simulation to replay how alerts arrive and update during the trading session."}
              </div>
              <p className="max-w-lg text-slate-500">
                Triggered alerts initially appear with Exit Price &amp; Profit / Loss blank (—), then update in place as soon as TP, SL, Trailing Stop, Time Stop, or EOD close triggers.
              </p>
            </div>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="bg-[#080d15] text-[10px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="px-4 py-2.5">Date</th>
                  <th className="px-4 py-2.5">Ticker</th>
                  <th className="px-4 py-2.5">Sub Regime</th>
                  <th className="px-4 py-2.5">Macro Regime</th>
                  <th className="px-4 py-2.5">Ticker Price at Alert</th>
                  <th className="px-4 py-2.5">Entry Price</th>
                  <th className="px-4 py-2.5">Entry Time</th>
                  <th className="px-4 py-2.5">Exit Price</th>
                  <th className="px-4 py-2.5">Exit Time</th>
                  <th className="px-4 py-2.5">Ticker Price at Exit</th>
                  <th className="px-4 py-2.5">Time Held</th>
                  <th className="px-4 py-2.5 text-right">Profit / Loss</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono-num">
                {alerts.map((row) => {
                  const isOpen = row.status === "OPEN" || row.exit_price === null;
                  const isCall = row.strategy === "LONG_CALL";
                  const macroBadge = formatMacroRegimeBadge(row.macro_regime);
                  const subCls = formatSubRegimeBadge(row.sub_regime);
                  const exitBadge = formatExitBadge(row.exit_reason);
                  const pnlVal = row.profit_loss ?? 0;
                  const pnlPctVal = row.profit_loss_pct ?? 0;
                  const pnlCtVal = row.profit_loss_contract ?? 0;
                  const isWin = pnlVal >= 0;

                  const isFlashing = flashAlert?.id === row.id;
                  const flashClass = isFlashing
                    ? flashAlert.kind === "created"
                      ? "bg-sky-500/15 ring-1 ring-inset ring-sky-500/40"
                      : flashAlert.kind === "win"
                        ? "bg-emerald-500/15 ring-1 ring-inset ring-emerald-500/40"
                        : "bg-rose-500/15 ring-1 ring-inset ring-rose-500/40"
                    : "hover:bg-slate-800/25";

                  return (
                    <tr key={row.id} className={`transition-colors duration-300 ${flashClass}`}>
                      {/* 1. Date */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        <div className="font-semibold text-slate-100">
                          {formatCstFullDateTime(row.triggered_at)}
                        </div>
                        {isOpen ? (
                          <div className="mt-0.5 inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/15 px-1.5 py-0.2 text-[9px] font-bold uppercase text-sky-300">
                            <span className="h-1.5 w-1.5 rounded-full bg-sky-400 animate-pulse" />
                            OPEN
                          </div>
                        ) : (
                          row.closed_at && (
                            <div className="mt-0.5 text-[10px] text-slate-500">
                              Exit {formatCstClock(row.closed_at, true)}
                            </div>
                          )
                        )}
                      </td>

                      {/* 2. Ticker */}
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-bold text-white">{row.ticker}</span>
                          <span
                            className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${
                              isCall
                                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                                : "border-rose-500/40 bg-rose-500/15 text-rose-300"
                            }`}
                          >
                            {isCall ? "LONG CALL" : "LONG PUT"} · {row.strike} {isCall ? "C" : "P"}
                          </span>
                        </div>
                        {row.signal_reasons.length > 0 && (
                          <div className="mt-0.5 text-[10px] text-slate-400">
                            {row.signal_reasons.join(" · ")}
                          </div>
                        )}
                      </td>

                      {/* 3. Sub Regime */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        <span
                          className={`inline-block rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase ${subCls}`}
                        >
                          {row.sub_regime}
                        </span>
                      </td>

                      {/* 4. Macro Regime */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        <span
                          className={`inline-block rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase ${macroBadge.cls}`}
                        >
                          {macroBadge.label}
                        </span>
                      </td>

                      {/* 5. Ticker Price at Alert */}
                      <td className="px-4 py-3 font-semibold text-slate-100 whitespace-nowrap">
                        ${row.ticker_price_at_alert.toLocaleString("en-US", {
                          minimumFractionDigits: 2,
                          maximumFractionDigits: 2,
                        })}
                      </td>

                      {/* 6. Entry Price */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        <div className="font-semibold text-slate-100">
                          ${row.entry_price.toFixed(2)}
                        </div>
                        <div className="text-[10px] text-slate-500">
                          {row.take_profit > 0
                            ? `TP $${row.take_profit.toFixed(2)} · SL $${row.stop_loss.toFixed(2)}`
                            : `Trail +45% · SL $${row.stop_loss.toFixed(2)}`}
                        </div>
                      </td>

                      {/* 7. Entry Time */}
                      <td className="px-4 py-3 whitespace-nowrap text-slate-200">
                        {formatCstClock(row.triggered_at, true)}
                      </td>

                      {/* 8. Exit Price */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        {isOpen ? (
                          <span className="text-slate-500">—</span>
                        ) : (
                          <div className="flex items-center gap-1.5">
                            <span className="font-semibold text-white">
                              ${(row.exit_price ?? 0).toFixed(2)}
                            </span>
                            <span
                              className={`rounded border px-1.5 py-0.2 text-[9px] font-bold uppercase ${exitBadge.cls}`}
                            >
                              {exitBadge.label}
                            </span>
                          </div>
                        )}
                      </td>

                      {/* 9. Exit Time */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        {isOpen || !row.closed_at ? (
                          <span className="text-slate-500">—</span>
                        ) : (
                          <span className="text-slate-200">
                            {formatCstClock(row.closed_at, true)}
                          </span>
                        )}
                      </td>

                      {/* 10. Ticker Price at Exit */}
                      <td className="px-4 py-3 font-semibold text-slate-100 whitespace-nowrap">
                        {isOpen || row.exit_spot === null ? (
                          <span className="font-normal text-slate-500">—</span>
                        ) : (
                          `$${row.exit_spot.toLocaleString("en-US", {
                            minimumFractionDigits: 2,
                            maximumFractionDigits: 2,
                          })}`
                        )}
                      </td>

                      {/* 11. Time Held */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        <span
                          className={`font-semibold ${
                            isOpen ? "text-sky-300" : "text-slate-200"
                          }`}
                        >
                          {formatDurationHeld(
                            row.triggered_at,
                            isOpen ? currentTimestamp || row.triggered_at : row.closed_at
                          )}
                        </span>
                      </td>

                      {/* 12. Profit / Loss */}
                      <td className="px-4 py-3 text-right whitespace-nowrap">
                        {isOpen || row.profit_loss === null ? (
                          <span className="text-slate-500">—</span>
                        ) : (
                          <>
                            <div
                              className={`font-bold ${isWin ? "text-emerald-400" : "text-rose-400"}`}
                            >
                              {pnlVal >= 0 ? "+" : "-"}${Math.abs(pnlVal).toFixed(2)}{" "}
                              <span className="text-[11px] font-medium">
                                ({pnlPctVal >= 0 ? "+" : ""}
                                {pnlPctVal.toFixed(1)}%)
                              </span>
                            </div>
                            <div className="text-[10px] text-slate-400">
                              {pnlCtVal >= 0 ? "+" : "-"}${Math.abs(pnlCtVal).toFixed(0)} / contract
                            </div>
                          </>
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
