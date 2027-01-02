"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  Download,
  FastForward,
  Layers,
  Loader2,
  Pause,
  Play,
  RotateCcw,
  ShieldCheck,
  Wifi,
  WifiOff,
} from "lucide-react";
import { SessionTimeBar } from "@/components/SessionTimeBar";
import { appendWsTicket, fetchWsTicket } from "@/lib/apiClient";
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
  LiveTickerTelemetry,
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
const RESOLUTIONS: { value: SimLiveAlertResolution; label: string; hint: string }[] = [
  { value: "5s", label: "5s", hint: "5s (Live Parity)" },
  { value: "15s", label: "15s", hint: "15s (Balanced)" },
  { value: "1m", label: "1m", hint: "1m (Fast)" },
];

function resolveSimWsUrl(sessionId: string): string {
  const custom = process.env.NEXT_PUBLIC_WS_URL;
  if (custom) {
    if (custom.includes("/ws/market-state")) {
      return custom.replace("/ws/market-state", `/ws/simulated-live-alerts/${sessionId}`);
    }
    return custom.replace(/\/+$/, "") + `/ws/simulated-live-alerts/${sessionId}`;
  }
  return API_BASE.replace(/^http/, "ws").replace(/\/+$/, "") + `/ws/simulated-live-alerts/${sessionId}`;
}

function parseIcStrikes(contract: string) {
  const m = contract.match(
    /(\d+(?:\.\d+)?)\/(\d+(?:\.\d+)?)P\s*[·|]\s*(\d+(?:\.\d+)?)\/(\d+(?:\.\d+)?)C/i
  );
  if (!m) return null;
  return {
    putShort: Number(m[1]),
    putLong: Number(m[2]),
    callShort: Number(m[3]),
    callLong: Number(m[4]),
  };
}

function formatExitBadge(reason: BacktestExitReason | null) {
  if (reason === "TAKE_PROFIT") {
    return { label: "TP", cls: "bg-emerald-500/20 text-emerald-300 border-emerald-500/40" };
  }
  if (reason === "STOP_LOSS") {
    return { label: "SL", cls: "bg-rose-500/20 text-rose-300 border-rose-500/40" };
  }
  if (reason === "EXPIRATION") {
    return { label: "CASH SETTLE", cls: "bg-indigo-500/20 text-indigo-300 border-indigo-500/40" };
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

export default function SimulatedIronCondorPage() {
  const maxDate = useMemo(() => getTodayCstDate(), []);
  const [tickerInput, setTickerInput] = useState<string>("SPX");
  const [selectedDate, setSelectedDate] = useState<string>(() => getLastTradingDayBefore(maxDate));
  const [resolution, setResolution] = useState<SimLiveAlertResolution>("1m");
  const [speed, setSpeed] = useState<SimLiveAlertSpeed>("15x");

  const [sessionId, setSessionId] = useState<string | null>(null);
  const [status, setStatus] = useState<SimStatus>("IDLE");
  const [dataSource, setDataSource] = useState<SimLiveAlertDataSource | null>(null);
  const [wsConnected, setWsConnected] = useState<boolean>(false);
  const [isStarting, setIsStarting] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [barIndex, setBarIndex] = useState<number>(0);
  const [totalBars, setTotalBars] = useState<number>(0);
  const [simTimeCst, setSimTimeCst] = useState<string>("--:--:-- CST");
  const [telemetry, setTelemetry] = useState<LiveTickerTelemetry | null>(null);
  const [alerts, setAlerts] = useState<LiveAlertRecord[]>([]);
  const [summary, setSummary] = useState<LiveAlertsSummary>(EMPTY_SUMMARY);

  const wsRef = useRef<WebSocket | null>(null);

  const cleanupWs = () => {
    if (wsRef.current) {
      wsRef.current.close();
      wsRef.current = null;
    }
    setWsConnected(false);
  };

  useEffect(() => () => cleanupWs(), []);

  const connectWs = async (sid: string) => {
    cleanupWs();
    const ticket = await fetchWsTicket();
    const ws = new WebSocket(appendWsTicket(resolveSimWsUrl(sid), ticket));
    wsRef.current = ws;

    ws.onopen = () => setWsConnected(true);
    ws.onmessage = (ev) => {
      try {
        const frame: SimLiveAlertFramePayload = JSON.parse(ev.data);
        setStatus(frame.status);
        setBarIndex(frame.bar_index);
        setTotalBars(frame.total_bars);
        setSimTimeCst(frame.current_time_cst || "--:--:-- CST");
        setTelemetry(frame.telemetry ?? null);
        setAlerts(frame.alerts.filter((a) => a.strategy === "IRON_CONDOR"));
        setSummary(frame.summary);
        if (frame.data_source) setDataSource(frame.data_source);
      } catch {
        // Ignore malformed frame
      }
    };
    ws.onclose = () => setWsConnected(false);
    ws.onerror = () => ws.close();
  };

  const handleStart = async () => {
    if (isStarting) return;
    setIsStarting(true);
    setError(null);
    cleanupWs();
    setAlerts([]);
    setSummary(EMPTY_SUMMARY);
    setTelemetry(null);
    setBarIndex(0);
    setTotalBars(0);
    try {
      const cleanedTicker = tickerInput.trim().toUpperCase() || "SPX";
      const res = await fetch(`${API_BASE}/api/simulated-live-alerts/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: cleanedTicker,
          date: selectedDate,
          speed,
          resolution,
          strategy_mode: "IRON_CONDOR",
        }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      const info: SimLiveAlertSessionInfo = await res.json();
      setSessionId(info.session_id);
      setStatus(info.status);
      setTotalBars(info.total_bars);
      setDataSource(info.data_source ?? null);
      connectWs(info.session_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start Iron Condor simulation");
    } finally {
      setIsStarting(false);
    }
  };

  const sendControl = async (action: SimLiveAlertControlAction, newSpeed?: SimLiveAlertSpeed) => {
    if (!sessionId) return;
    try {
      const res = await fetch(`${API_BASE}/api/simulated-live-alerts/${sessionId}/control`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, speed: newSpeed }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      if (action === "reset") {
        setAlerts([]);
        setSummary(EMPTY_SUMMARY);
        setBarIndex(0);
      }
      if (newSpeed) setSpeed(newSpeed);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to control replay");
    }
  };

  const handleExportCsv = () => {
    if (alerts.length === 0) return;
    const headers = [
      "Trade Date",
      "Ticker",
      "Contract",
      "Status",
      "Triggered CST",
      "Closed CST",
      "Spot",
      "Credit",
      "Exit",
      "Exit Reason",
      "P&L ($/ct)",
    ];
    const rows = alerts.map((a) => [
      a.trade_date,
      a.ticker,
      a.contract,
      a.status,
      formatCstFullDateTime(a.triggered_at),
      a.closed_at ? formatCstFullDateTime(a.closed_at) : "",
      a.ticker_price_at_alert.toFixed(2),
      a.entry_price.toFixed(2),
      a.exit_price !== null ? a.exit_price.toFixed(2) : "",
      a.exit_reason ?? "",
      a.profit_loss_contract !== null ? a.profit_loss_contract.toFixed(2) : "",
    ]);
    const csv = [headers.map(csvCell).join(","), ...rows.map((r) => r.map(csvCell).join(","))].join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `simulated-iron-condor-${selectedDate}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  };

  const primaryTel = telemetry;
  const openIcs = useMemo(() => alerts.filter((a) => a.status === "OPEN"), [alerts]);
  const progressPct = totalBars > 0 ? Math.min(100, Math.round((barIndex / totalBars) * 100)) : 0;

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 p-4 md:p-6 space-y-5">
      <SessionTimeBar
        currentTimestamp={null}
        currentTimeCst={simTimeCst}
        alerts={alerts}
      />

      {/* Header & Controls */}
      <div className="rounded-xl border border-amber-500/40 bg-amber-950/30 p-3.5 flex items-start gap-3">
        <AlertCircle className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
        <div className="space-y-1 text-xs">
          <div className="font-bold text-amber-200">
            $10,000+ Capital Required — Paper / Simulation Recommended Below $10k
          </div>
          <p className="text-amber-100/80 leading-relaxed">
            5-year audit: <span className="font-mono font-semibold text-rose-300">32.55%</span> 1Y Natural lockout on $3,000 (<span className="font-mono">-2.48</span> skew · <span className="font-mono">-$1,820</span> worst dual-tranche day · <span className="font-mono">-$5,802</span> max DD) vs <span className="font-mono font-semibold text-emerald-300">0.26%</span> on $10,000+. Live execution is gated by the Rolling 10-Trade Kill Switch (&lt; -$2,000 Nat or &lt; 60% WR).
          </p>
        </div>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 space-y-4">
        <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-3">
          <div>
            <div className="flex items-center gap-2.5 flex-wrap">
              <FastForward className="w-5 h-5 text-indigo-400" />
              <h1 className="text-xl font-bold tracking-tight text-white">Simulated Iron Condor</h1>
              <span className="rounded-full border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-0.5 text-xs font-semibold text-indigo-300">
                2-Tranche IC Replay
              </span>
              <span
                className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium ${
                  wsConnected
                    ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                    : "border-slate-700 bg-slate-800 text-slate-400"
                }`}
              >
                {wsConnected ? <Wifi className="w-3 h-3" /> : <WifiOff className="w-3 h-3" />}
                {status}
              </span>
              {dataSource && (
                <span className="rounded-full border border-slate-700 bg-slate-800 px-2 py-0.5 text-[10px] font-mono text-slate-300">
                  {dataSource}
                </span>
              )}
            </div>
            <p className="text-xs text-slate-400 mt-1">
              Replay any historical session with full G3+ parity (Skip FOMC/Thu/Month-End/NFP 1st Fri · EffR ≤ 0.28 · Cushion ≥ 0.40% · Aft No-Breach &amp; ΔVIX ≤ +1.00) to watch 09:45 &amp; 12:45 IC tranches open, track cushions, and settle at 15:00 CST.
            </p>
          </div>

          <button
            type="button"
            onClick={handleExportCsv}
            disabled={alerts.length === 0}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-40 self-start"
          >
            <Download className="w-3.5 h-3.5" />
            Export CSV
          </button>
        </div>

        <div className="flex flex-wrap items-end gap-3">
          <div>
            <label className="block text-[10px] uppercase text-slate-400 mb-1">Ticker</label>
            <input
              type="text"
              value={tickerInput}
              onChange={(e) => setTickerInput(e.target.value.toUpperCase())}
              className="w-24 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-white"
            />
          </div>

          <div>
            <label className="block text-[10px] uppercase text-slate-400 mb-1">Trading Date</label>
            <TradingDatePicker value={selectedDate} onChange={setSelectedDate} maxDate={maxDate} />
          </div>

          <div>
            <label className="block text-[10px] uppercase text-slate-400 mb-1">Resolution</label>
            <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5">
              {RESOLUTIONS.map((r) => (
                <button
                  key={r.value}
                  type="button"
                  title={r.hint}
                  onClick={() => setResolution(r.value)}
                  className={`px-2.5 py-1 text-xs font-medium rounded-md ${
                    resolution === r.value ? "bg-indigo-500/25 text-indigo-200" : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {r.label}
                </button>
              ))}
            </div>
          </div>

          <div>
            <label className="block text-[10px] uppercase text-slate-400 mb-1">Speed</label>
            <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5">
              {SPEEDS.map((s) => (
                <button
                  key={s}
                  type="button"
                  onClick={() => {
                    setSpeed(s);
                    if (sessionId) void sendControl(status === "PAUSED" ? "pause" : "play", s);
                  }}
                  className={`px-2.5 py-1 text-xs font-mono font-medium rounded-md ${
                    speed === s ? "bg-sky-500/25 text-sky-200" : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {s}
                </button>
              ))}
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleStart}
              disabled={isStarting}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-3.5 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
            >
              {isStarting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Play className="w-3.5 h-3.5" />}
              Run IC Replay
            </button>
            {sessionId && status === "RUNNING" && (
              <button
                type="button"
                onClick={() => void sendControl("pause")}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs text-slate-200"
              >
                <Pause className="w-3.5 h-3.5" />
                Pause
              </button>
            )}
            {sessionId && status === "PAUSED" && (
              <button
                type="button"
                onClick={() => void sendControl("play")}
                className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-3 py-1.5 text-xs text-emerald-300"
              >
                <Play className="w-3.5 h-3.5" />
                Resume
              </button>
            )}
            {sessionId && (
              <button
                type="button"
                onClick={() => void sendControl("reset")}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs text-slate-300"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                Reset
              </button>
            )}
          </div>
        </div>

        {/* Replay Progress Bar */}
        {totalBars > 0 && (
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-xs font-mono text-slate-300">
              <span>Sim Clock: {simTimeCst}</span>
              {primaryTel && (
                <span>
                  {primaryTel.ticker} {primaryTel.spot.toFixed(2)} · {primaryTel.sub_regime} · VIX1D{" "}
                  {primaryTel.vix1d.toFixed(1)}
                </span>
              )}
              <span>
                Bar {barIndex}/{totalBars} ({progressPct}%)
              </span>
            </div>
            <div className="h-1.5 w-full rounded-full bg-slate-800 overflow-hidden">
              <div className="h-full bg-indigo-500 transition-all" style={{ width: `${progressPct}%` }} />
            </div>
          </div>
        )}
      </div>

      {error && (
        <div className="flex items-center gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* Open IC Cushion Monitor during replay */}
      {openIcs.length > 0 && primaryTel && (
        <div className="rounded-xl border border-indigo-500/30 bg-indigo-950/20 p-4 space-y-2.5">
          <div className="flex items-center gap-2 text-xs font-semibold text-indigo-300 uppercase">
            <ShieldCheck className="w-4 h-4" />
            Simulated Open Iron Condor Cushion ({primaryTel.ticker} {primaryTel.spot.toFixed(2)})
          </div>
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
            {openIcs.map((ic) => {
              const s = parseIcStrikes(ic.contract);
              if (!s) return null;
              const putC = Number((primaryTel.spot - s.putShort).toFixed(1));
              const callC = Number((s.callShort - primaryTel.spot).toFixed(1));
              return (
                <div key={ic.id} className="rounded-lg border border-slate-800 bg-slate-900/80 p-3 text-xs font-mono">
                  <div className="text-white font-semibold mb-2">{ic.contract}</div>
                  <div className="grid grid-cols-3 gap-2">
                    <div>
                      <span className="text-slate-400 block text-[10px]">Put Cushion</span>
                      <span className={putC >= 0 ? "text-emerald-300" : "text-rose-400"}>
                        {putC >= 0 ? `+${putC}` : putC} pts
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block text-[10px]">Credit</span>
                      <span className="text-indigo-300">${ic.entry_price.toFixed(2)}</span>
                    </div>
                    <div>
                      <span className="text-slate-400 block text-[10px]">Call Cushion</span>
                      <span className={callC >= 0 ? "text-emerald-300" : "text-rose-400"}>
                        {callC >= 0 ? `+${callC}` : callC} pts
                      </span>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Summary Cards */}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
          <div className="text-[11px] text-slate-400 uppercase">IC Trades</div>
          <div className="text-2xl font-bold font-mono text-white mt-1">{summary.total_alerts}</div>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
          <div className="text-[11px] text-slate-400 uppercase">Open / Settled</div>
          <div className="text-2xl font-bold font-mono text-indigo-300 mt-1">
            {summary.open_alerts} <span className="text-slate-500 text-base">/ {summary.closed_alerts}</span>
          </div>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
          <div className="text-[11px] text-slate-400 uppercase">Win Rate</div>
          <div className="text-2xl font-bold font-mono text-emerald-300 mt-1">{summary.win_rate_pct.toFixed(1)}%</div>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
          <div className="text-[11px] text-slate-400 uppercase">Wins / Losses</div>
          <div className="text-2xl font-bold font-mono text-white mt-1">
            <span className="text-emerald-300">{summary.wins}</span>
            <span className="text-slate-500 mx-1">/</span>
            <span className="text-rose-300">{summary.losses}</span>
          </div>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
          <div className="text-[11px] text-slate-400 uppercase">Net P&amp;L (1 ct)</div>
          <div
            className={`text-2xl font-bold font-mono mt-1 ${
              summary.net_pnl_contract >= 0 ? "text-emerald-300" : "text-rose-300"
            }`}
          >
            {summary.net_pnl_contract >= 0 ? "+" : "-"}${Math.abs(summary.net_pnl_contract).toFixed(2)}
          </div>
        </div>
      </div>

      {/* Simulated IC Table */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 overflow-hidden">
        <div className="px-4 py-3 border-b border-slate-800 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Layers className="w-4 h-4 text-indigo-400" />
            <h2 className="text-sm font-semibold text-white">Simulated Iron Condor Blotter</h2>
          </div>
          <span className="text-xs text-slate-400">{alerts.length} trade(s)</span>
        </div>
        {alerts.length === 0 ? (
          <div className="p-8 text-center text-sm text-slate-400">
            Select a trading date and click <span className="text-indigo-300 font-semibold">Run IC Replay</span> to simulate the 09:45 &amp; 12:45 CST Iron Condor tranches.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="bg-slate-950/80 text-slate-400 uppercase text-[10px]">
                <tr>
                  <th className="px-3 py-2.5">Triggered (CST)</th>
                  <th className="px-3 py-2.5">Contract</th>
                  <th className="px-3 py-2.5">Status</th>
                  <th className="px-3 py-2.5 text-right">Spot</th>
                  <th className="px-3 py-2.5 text-right">Credit</th>
                  <th className="px-3 py-2.5 text-right">Exit / Settle</th>
                  <th className="px-3 py-2.5">Held</th>
                  <th className="px-3 py-2.5 text-right">P&amp;L ($/ct)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {alerts.map((a) => {
                  const exitB = formatExitBadge(a.exit_reason);
                  return (
                    <tr key={a.id} className="hover:bg-slate-800/30">
                      <td className="px-3 py-2.5 font-mono text-slate-300">{formatCstClock(a.triggered_at)}</td>
                      <td className="px-3 py-2.5 font-mono font-semibold text-white">{a.contract}</td>
                      <td className="px-3 py-2.5">
                        {a.status === "OPEN" ? (
                          <span className="rounded-full border border-indigo-500/40 bg-indigo-500/15 px-2 py-0.5 text-[10px] font-semibold text-indigo-300">
                            OPEN
                          </span>
                        ) : (
                          <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${exitB.cls}`}>
                            {exitB.label}
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-2.5 font-mono text-right">{a.ticker_price_at_alert.toFixed(2)}</td>
                      <td className="px-3 py-2.5 font-mono text-right text-indigo-300">${a.entry_price.toFixed(2)}</td>
                      <td className="px-3 py-2.5 font-mono text-right">
                        {a.exit_price !== null ? `$${a.exit_price.toFixed(2)}` : "—"}
                      </td>
                      <td className="px-3 py-2.5 font-mono text-slate-400">
                        {formatDurationHeld(a.triggered_at, a.closed_at)}
                      </td>
                      <td
                        className={`px-3 py-2.5 font-mono text-right font-semibold ${
                          a.profit_loss_contract === null
                            ? "text-slate-500"
                            : a.profit_loss_contract >= 0
                              ? "text-emerald-300"
                              : "text-rose-300"
                        }`}
                      >
                        {a.profit_loss_contract === null
                          ? "—"
                          : `${a.profit_loss_contract >= 0 ? "+" : "-"}$${Math.abs(a.profit_loss_contract).toFixed(2)}`}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
