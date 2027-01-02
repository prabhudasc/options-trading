"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Download,
  Layers,
  Loader2,
  Play,
  ShieldCheck,
  Square,
  Wifi,
  WifiOff,
  XCircle,
} from "lucide-react";
import { SessionTimeBar } from "@/components/SessionTimeBar";
import { appendWsTicket, fetchWsTicket } from "@/lib/apiClient";
import {
  formatCstClock,
  formatCstFullDateTime,
  formatDurationHeld,
  getTodayCstDate,
} from "@/lib/timezone";
import type {
  BacktestExitReason,
  IronCondorLiveReadiness,
  LiveAlertExecutionMode,
  LiveAlertRecord,
  LiveAlertsSnapshotResponse,
  LiveAlertsSummary,
  LiveAlertsWsMessage,
  LiveSessionStatus,
  RegimeType,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

const EXECUTION_MODES: {
  value: LiveAlertExecutionMode;
  label: string;
  title: string;
  activeCls: string;
}[] = [
  {
    value: "HYBRID",
    label: "Hybrid 1m/5s",
    title: "Completed 1m entries · 5s exit monitoring (Recommended)",
    activeCls: "bg-emerald-500/20 text-emerald-300 border-emerald-500/40",
  },
  {
    value: "PURE_1M",
    label: "Pure 1m",
    title: "Completed 1m entries · 1m exit monitoring",
    activeCls: "bg-sky-500/20 text-sky-300 border-sky-500/40",
  },
  {
    value: "LIVE_5S",
    label: "Live 5s",
    title: "5s entries · 5s exit monitoring (Legacy)",
    activeCls: "bg-amber-500/20 text-amber-300 border-amber-500/40",
  },
];

function resolveLiveAlertsWsUrl(): string {
  const custom = process.env.NEXT_PUBLIC_WS_URL;
  if (custom) {
    if (custom.includes("/ws/market-state")) {
      return custom.replace("/ws/market-state", "/ws/live-alerts");
    }
    return custom.replace(/\/+$/, "") + "/ws/live-alerts";
  }
  return API_BASE.replace(/^http/, "ws").replace(/\/+$/, "") + "/ws/live-alerts";
}

function parseIcStrikes(contract: string): {
  putShort: number;
  putLong: number;
  callShort: number;
  callLong: number;
} | null {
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

function computeIcSummary(alerts: LiveAlertRecord[]): LiveAlertsSummary {
  const openCount = alerts.filter((a) => a.status === "OPEN").length;
  const closed = alerts.filter((a) => a.status === "CLOSED" && a.profit_loss !== null);
  const wins = closed.filter((a) => (a.profit_loss ?? 0) > 0).length;
  const losses = closed.length - wins;
  const netPnl = Number(closed.reduce((acc, a) => acc + (a.profit_loss ?? 0), 0).toFixed(2));
  const winRate = closed.length > 0 ? Number(((wins / closed.length) * 100).toFixed(1)) : 0;
  return {
    total_alerts: alerts.length,
    open_alerts: openCount,
    closed_alerts: closed.length,
    wins,
    losses,
    win_rate_pct: winRate,
    net_pnl: netPnl,
    net_pnl_contract: Number((netPnl * 100).toFixed(2)),
  };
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

function getCstNowMinutes(): number {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/Chicago",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(new Date());
  const h = Number(parts.find((p) => p.type === "hour")?.value ?? 0);
  const m = Number(parts.find((p) => p.type === "minute")?.value ?? 0);
  return h * 60 + m;
}

export default function LiveIronCondorPage() {
  const [status, setStatus] = useState<LiveSessionStatus | null>(null);
  const [sessionDate, setSessionDate] = useState<string>(() => getTodayCstDate());
  const [allAlerts, setAllAlerts] = useState<LiveAlertRecord[]>([]);
  const [wsConnected, setWsConnected] = useState<boolean>(false);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [isTogglingFeed, setIsTogglingFeed] = useState<boolean>(false);
  const [isChangingExecMode, setIsChangingExecMode] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [readiness, setReadiness] = useState<IronCondorLiveReadiness | null>(null);
  const [ksBusy, setKsBusy] = useState<boolean>(false);
  const [cstMins, setCstMins] = useState<number>(() => getCstNowMinutes());

  const handleKillSwitchAction = async (action: "rearm" | "stand-down" | "rehydrate") => {
    setKsBusy(true);
    try {
      const res = await fetch(`${API_BASE}/api/iron-condor/kill-switch/${action}`, {
        method: "POST",
      });
      if (res.ok) {
        const ks = await res.json();
        setReadiness((prev) => (prev ? { ...prev, kill_switch: ks } : prev));
      }
    } finally {
      setKsBusy(false);
    }
  };

  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    const t = setInterval(() => setCstMins(getCstNowMinutes()), 15_000);
    return () => clearInterval(t);
  }, []);

  const icAlerts = useMemo(
    () => allAlerts.filter((a) => a.strategy === "IRON_CONDOR"),
    [allAlerts]
  );
  const summary = useMemo(() => computeIcSummary(icAlerts), [icAlerts]);

  const applySnapshot = useCallback((data: LiveAlertsSnapshotResponse) => {
    setStatus(data.status);
    setSessionDate(data.session_date);
    setAllAlerts(data.alerts);
    setIsLoading(false);
    setError(null);
  }, []);

  const fetchSnapshot = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/live-alerts`, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data: LiveAlertsSnapshotResponse = await res.json();
      applySnapshot(data);
    } catch (err) {
      setIsLoading(false);
      setError(err instanceof Error ? err.message : "Failed to load Iron Condor live alerts");
    }
  }, [applySnapshot]);

  const fetchReadiness = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/iron-condor/readiness?ticker=SPX`, { cache: "no-store" });
      if (!res.ok) return;
      const data: IronCondorLiveReadiness = await res.json();
      setReadiness(data);
    } catch {
      // Ignore transient readiness errors
    }
  }, []);

  useEffect(() => {
    void fetchSnapshot();
    void fetchReadiness();
    const t = setInterval(() => void fetchReadiness(), 15_000);
    return () => clearInterval(t);
  }, [fetchSnapshot, fetchReadiness]);

  useEffect(() => {
    let disposed = false;
    const connect = async () => {
      if (disposed) return;
      const ticket = await fetchWsTicket();
      if (disposed) return;
      const ws = new WebSocket(appendWsTicket(resolveLiveAlertsWsUrl(), ticket));
      wsRef.current = ws;

      ws.onopen = () => {
        if (!disposed) setWsConnected(true);
      };
      ws.onmessage = (ev) => {
        if (disposed) return;
        try {
          const msg: LiveAlertsWsMessage = JSON.parse(ev.data);
          setStatus(msg.status);
          if (msg.type === "snapshot") {
            setSessionDate(msg.session_date);
            setAllAlerts(msg.alerts);
            setIsLoading(false);
          } else if (msg.type === "alert_created") {
            setAllAlerts((prev) => {
              const filtered = prev.filter((a) => a.id !== msg.alert.id);
              return [msg.alert, ...filtered];
            });
          } else if (msg.type === "alert_updated") {
            setAllAlerts((prev) => {
              const exists = prev.some((a) => a.id === msg.alert.id);
              if (!exists) return [msg.alert, ...prev];
              return prev.map((a) => (a.id === msg.alert.id ? msg.alert : a));
            });
          }
        } catch {
          // Ignore malformed frames
        }
      };
      ws.onclose = () => {
        if (!disposed) {
          setWsConnected(false);
          reconnectTimerRef.current = setTimeout(connect, 3000);
        }
      };
      ws.onerror = () => ws.close();
    };
    connect();
    return () => {
      disposed = true;
      if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
      if (wsRef.current) wsRef.current.close();
    };
  }, []);

  const handleToggleFeed = async () => {
    if (!status || isTogglingFeed) return;
    setIsTogglingFeed(true);
    setError(null);
    try {
      const endpoint = status.feed_active ? "/api/live-alerts/stop" : "/api/live-alerts/start";
      const res = await fetch(`${API_BASE}${endpoint}`, { method: "POST" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      await fetchSnapshot();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to toggle live feed");
    } finally {
      setIsTogglingFeed(false);
    }
  };

  const handleChangeExecMode = async (mode: LiveAlertExecutionMode) => {
    if (isChangingExecMode || status?.execution_mode === mode) return;
    setIsChangingExecMode(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/live-alerts/execution-mode`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      await fetchSnapshot();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to switch execution mode");
    } finally {
      setIsChangingExecMode(false);
    }
  };

  const handleExportCsv = () => {
    if (icAlerts.length === 0) return;
    const headers = [
      "Trade Date",
      "Ticker",
      "Contract",
      "Expiration",
      "Status",
      "Triggered CST",
      "Closed CST",
      "Spot at Alert",
      "Credit",
      "Exit Mark",
      "Exit Reason",
      "P&L ($/sh)",
      "P&L ($/ct)",
      "Regime",
    ];
    const rows = icAlerts.map((a) => [
      a.trade_date,
      a.ticker,
      a.contract,
      a.expiration,
      a.status,
      formatCstFullDateTime(a.triggered_at),
      a.closed_at ? formatCstFullDateTime(a.closed_at) : "",
      a.ticker_price_at_alert.toFixed(2),
      a.entry_price.toFixed(2),
      a.exit_price !== null ? a.exit_price.toFixed(2) : "",
      a.exit_reason ?? "",
      a.profit_loss !== null ? a.profit_loss.toFixed(2) : "",
      a.profit_loss_contract !== null ? a.profit_loss_contract.toFixed(2) : "",
      `${a.macro_regime} / ${a.sub_regime}`,
    ]);
    const csv = [headers.map(csvCell).join(","), ...rows.map((r) => r.map(csvCell).join(","))].join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `iron-condor-live-${sessionDate}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  };

  const spxTelemetry = useMemo(() => {
    const entries = Object.values(status?.tickers ?? {});
    return entries.find((t) => t.ticker === "SPX") ?? entries[0] ?? null;
  }, [status]);

  const morningFilled = useMemo(
    () =>
      icAlerts.some((a) => {
        const t = formatCstClock(a.triggered_at);
        return t.startsWith("09:");
      }),
    [icAlerts]
  );
  const afternoonFilled = useMemo(
    () =>
      icAlerts.some((a) => {
        const t = formatCstClock(a.triggered_at);
        return t.startsWith("12:") || t.startsWith("13:");
      }),
    [icAlerts]
  );

  const openIcs = useMemo(() => icAlerts.filter((a) => a.status === "OPEN"), [icAlerts]);

  const morningStatus = morningFilled
    ? { label: "FILLED", cls: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300" }
    : cstMins >= 9 * 60 + 45 && cstMins <= 9 * 60 + 49
      ? { label: "WINDOW OPEN", cls: "border-indigo-500/40 bg-indigo-500/20 text-indigo-200 animate-pulse" }
      : cstMins < 9 * 60 + 45
        ? { label: `T-${9 * 60 + 45 - cstMins}m`, cls: "border-slate-700 bg-slate-800/80 text-slate-300" }
        : { label: "WINDOW PASSED", cls: "border-slate-700/80 bg-slate-900 text-slate-500" };

  const afternoonStatus = afternoonFilled
    ? { label: "FILLED", cls: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300" }
    : cstMins >= 12 * 60 + 45 && cstMins <= 12 * 60 + 49
      ? { label: "WINDOW OPEN", cls: "border-indigo-500/40 bg-indigo-500/20 text-indigo-200 animate-pulse" }
      : cstMins < 12 * 60 + 45
        ? { label: `T-${12 * 60 + 45 - cstMins}m`, cls: "border-slate-700 bg-slate-800/80 text-slate-300" }
        : { label: "WINDOW PASSED", cls: "border-slate-700/80 bg-slate-900 text-slate-500" };

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 p-4 md:p-6 space-y-5">
      <SessionTimeBar
        currentTimestamp={new Date().toISOString()}
        currentTimeCst={status?.current_time_cst ?? ""}
        alerts={icAlerts}
      />

      {/* Header */}
      <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4 rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2.5 flex-wrap">
            <Layers className="w-5 h-5 text-indigo-400" />
            <h1 className="text-xl font-bold tracking-tight text-white">Live Iron Condor</h1>
            <span className="inline-flex items-center gap-1 rounded-full border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-0.5 text-xs font-semibold text-indigo-300">
              2-Tranche · 10w Cash-Settled
            </span>
            <span
              className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium ${
                wsConnected
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  : "border-amber-500/40 bg-amber-500/15 text-amber-300"
              }`}
            >
              {wsConnected ? <Wifi className="w-3 h-3" /> : <WifiOff className="w-3 h-3" />}
              {wsConnected ? "WS Live" : "Reconnecting"}
            </span>
          </div>
          <p className="text-xs text-slate-400">
            <span className="text-indigo-300 font-semibold">G3+ Guarded Preset</span> · Morning{" "}
            <span className="text-slate-200 font-medium">09:45 CST (10–15Δ)</span> &amp; Afternoon{" "}
            <span className="text-slate-200 font-medium">12:45 CST (12–18Δ)</span> · Skip FOMC / Thu / Month-End / NFP (1st Fri) · EffR ≤ 0.28 · Cushion ≥ 0.40% · Aft No-Breach &amp; ΔVIX ≤ +1.00
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950/70 p-0.5">
            {EXECUTION_MODES.map((m) => (
              <button
                key={m.value}
                type="button"
                title={m.title}
                disabled={isChangingExecMode}
                onClick={() => handleChangeExecMode(m.value)}
                className={`px-2.5 py-1 text-xs font-medium rounded-md border transition ${
                  status?.execution_mode === m.value
                    ? m.activeCls
                    : "border-transparent text-slate-400 hover:text-slate-200"
                }`}
              >
                {m.label}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={handleToggleFeed}
            disabled={isTogglingFeed || !status}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold transition ${
              status?.feed_active
                ? "border-rose-500/40 bg-rose-500/15 text-rose-300 hover:bg-rose-500/25"
                : "border-emerald-500/40 bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25"
            }`}
          >
            {isTogglingFeed ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : status?.feed_active ? (
              <Square className="w-3.5 h-3.5" />
            ) : (
              <Play className="w-3.5 h-3.5" />
            )}
            {status?.feed_active ? "Stop Feed" : "Start Feed"}
          </button>

          <button
            type="button"
            onClick={handleExportCsv}
            disabled={icAlerts.length === 0}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700/80 disabled:opacity-40"
          >
            <Download className="w-3.5 h-3.5" />
            Export CSV
          </button>
        </div>
      </div>

      {error && (
        <div className="flex items-center gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* $10k+ Capital Requirement Warning Banner */}
      <div className="rounded-xl border border-amber-500/40 bg-amber-950/30 p-3.5 flex items-start gap-3">
        <AlertCircle className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
        <div className="space-y-1 text-xs">
          <div className="font-bold text-amber-200">
            $10,000+ Capital Required — Do Not Trade Live on a $3,000 Account
          </div>
          <p className="text-amber-100/80 leading-relaxed">
            5-year Monte Carlo audit (2022–2026): Dual-tranche collateral peaks at <span className="font-mono font-semibold text-amber-200">$1,801/day</span> with <span className="font-mono font-semibold text-amber-200">-2.48</span> negative skew (<span className="font-mono">-$1,820</span> worst day · <span className="font-mono">-$5,802</span> max DD). Year-1 Natural lockout is <span className="font-mono font-semibold text-rose-300">32.55%</span> on $3,000 and <span className="font-mono font-semibold text-amber-200">9.06%</span> on $5,000 vs <span className="font-mono font-semibold text-emerald-300">0.26%</span> on $10,000+. Zero-guard raw edge is PF 1.01 (t = +0.17).
          </p>
        </div>
      </div>

      {/* Rolling 10-Trade Edge-Decay Kill Switch Strip */}
      {readiness?.kill_switch && (
        <div
          className={`rounded-xl border p-3.5 flex flex-wrap items-center justify-between gap-3 ${
            readiness.kill_switch.status === "STAND_DOWN"
              ? "border-rose-500/50 bg-rose-950/35"
              : "border-emerald-500/35 bg-emerald-950/20"
          }`}
        >
          <div className="space-y-0.5 text-xs">
            <div className="flex items-center gap-2 flex-wrap">
              <span className="font-bold text-white">Rolling 10-Trade Edge-Decay Kill Switch</span>
              <span
                className={`rounded-full border px-2 py-0.5 text-[10px] font-bold ${
                  readiness.kill_switch.status === "STAND_DOWN"
                    ? "border-rose-500/50 bg-rose-500/20 text-rose-200"
                    : "border-emerald-500/40 bg-emerald-500/20 text-emerald-200"
                }`}
              >
                {readiness.kill_switch.status}
              </span>
              <span className="font-mono text-slate-300">
                {readiness.kill_switch.trades_in_window}/{readiness.kill_switch.window_size}t · Nat{" "}
                {readiness.kill_switch.rolling_natural_pnl >= 0 ? "+" : "-"}$
                {Math.abs(readiness.kill_switch.rolling_natural_pnl).toLocaleString("en-US", { maximumFractionDigits: 0 })} ·{" "}
                {readiness.kill_switch.rolling_win_rate_pct.toFixed(1)}% WR
              </span>
            </div>
            <div className="text-[11px] text-slate-400">
              {readiness.kill_switch.status === "STAND_DOWN"
                ? `HALTED: ${readiness.kill_switch.tripped_reason || "Threshold breached"}`
                : `Auto-halts live alerts if rolling ${readiness.kill_switch.window_size}t Natural P&L < -$2,000 OR WR < 60% (min ${readiness.kill_switch.min_trades_to_trip} trades).`}
            </div>
          </div>
          <div className="flex items-center gap-1.5">
            {readiness.kill_switch.status === "STAND_DOWN" ? (
              <button
                type="button"
                disabled={ksBusy}
                onClick={() => void handleKillSwitchAction("rearm")}
                className="rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-40"
              >
                Re-Arm
              </button>
            ) : (
              <button
                type="button"
                disabled={ksBusy}
                onClick={() => void handleKillSwitchAction("stand-down")}
                className="rounded-md border border-rose-500/40 bg-rose-500/15 px-2.5 py-1 text-[11px] font-semibold text-rose-200 hover:bg-rose-500/25 disabled:opacity-40"
              >
                Manual Stand-Down
              </button>
            )}
            <button
              type="button"
              disabled={ksBusy}
              onClick={() => void handleKillSwitchAction("rehydrate")}
              className="rounded-md border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-40"
            >
              Rehydrate 10t
            </button>
          </div>
        </div>
      )}

      {/* 2-Tranche Readiness Strip + Live Telemetry */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 flex items-center justify-between">
          <div>
            <div className="text-[11px] uppercase tracking-wider text-slate-400">Tranche 1 · Morning</div>
            <div className="text-sm font-semibold text-white mt-0.5">09:45–09:49 CST · 10–15Δ</div>
            <div className="text-[11px] text-slate-400 mt-0.5">10-wide SPX · Min $0.25/side credit</div>
          </div>
          <span className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold ${morningStatus.cls}`}>
            {morningStatus.label}
          </span>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 flex items-center justify-between">
          <div>
            <div className="text-[11px] uppercase tracking-wider text-slate-400">Tranche 2 · Afternoon</div>
            <div className="text-sm font-semibold text-white mt-0.5">12:45–12:49 CST · 12–18Δ</div>
            <div className="text-[11px] text-slate-400 mt-0.5">10-wide SPX · Hold to 15:00 CST settle</div>
          </div>
          <span className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold ${afternoonStatus.cls}`}>
            {afternoonStatus.label}
          </span>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">Live SPX Regime Telemetry</div>
          {spxTelemetry ? (
            <div className="mt-1 flex flex-wrap items-center gap-2 text-xs">
              <span className="font-mono font-bold text-white">SPX {spxTelemetry.spot.toFixed(2)}</span>
              <span
                className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                  formatMacroRegimeBadge(spxTelemetry.macro_regime).cls
                }`}
              >
                {spxTelemetry.sub_regime}
              </span>
              <span className="text-slate-400 font-mono">
                VIX1D {spxTelemetry.vix1d.toFixed(1)} / VIX {spxTelemetry.vix.toFixed(1)}
              </span>
            </div>
          ) : (
            <div className="mt-1 text-xs text-slate-500">Awaiting live session telemetry…</div>
          )}
        </div>
      </div>

      {/* G3+ 8-Gate Pre-Entry Readiness Checklist */}
      {readiness && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-xs font-semibold text-white">
              <ShieldCheck className="w-4 h-4 text-indigo-400" />
              <span>G3+ Pre-Entry Guard Checklist (8 Gates · 5/5 Green Years Limit &amp; Natural)</span>
            </div>
            <span
              className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${
                readiness.g3_all_clear
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  : "border-rose-500/40 bg-rose-500/15 text-rose-300"
              }`}
            >
              {readiness.g3_all_clear ? "G3+ ALL CLEAR" : "G3+ STAND DOWN"}
            </span>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2">
            {readiness.gates.map((g) => {
              const passed = g.status === "PASS";
              return (
                <div
                  key={g.key}
                  className={`rounded-lg border px-2.5 py-2 text-xs ${
                    passed
                      ? "border-emerald-500/30 bg-emerald-950/20"
                      : "border-rose-500/40 bg-rose-950/30"
                  }`}
                >
                  <div className="flex items-center gap-1.5 font-semibold text-slate-100">
                    {passed ? (
                      <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
                    ) : (
                      <XCircle className="w-3.5 h-3.5 text-rose-400 shrink-0" />
                    )}
                    <span className="truncate">{g.label}</span>
                  </div>
                  <div className="text-[10px] text-slate-400 mt-0.5 truncate">{g.detail}</div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Live Open IC Cushion & Breakeven Bar */}
      {openIcs.length > 0 && spxTelemetry && (
        <div className="rounded-xl border border-indigo-500/30 bg-indigo-950/20 p-4 space-y-3">
          <div className="flex items-center gap-2 text-xs font-semibold text-indigo-300 uppercase tracking-wider">
            <ShieldCheck className="w-4 h-4" />
            Active Iron Condor Cushion Monitor (Live SPX {spxTelemetry.spot.toFixed(2)})
          </div>
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
            {openIcs.map((ic) => {
              const s = parseIcStrikes(ic.contract);
              if (!s) return null;
              const putCushion = Number((spxTelemetry.spot - s.putShort).toFixed(1));
              const callCushion = Number((s.callShort - spxTelemetry.spot).toFixed(1));
              const inZone = putCushion > 0 && callCushion > 0;
              return (
                <div
                  key={ic.id}
                  className="rounded-lg border border-slate-800 bg-slate-900/80 p-3 flex flex-col gap-2"
                >
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-mono font-semibold text-white">{ic.contract}</span>
                    <span
                      className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                        inZone
                          ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                          : "border-rose-500/40 bg-rose-500/15 text-rose-300"
                      }`}
                    >
                      {inZone
                        ? "INSIDE PROFIT ZONE"
                        : putCushion <= 0
                          ? "PUT TOUCHED · CONSIDER CLOSING PUT SPREAD"
                          : "CALL TOUCHED · CONSIDER CLOSING CALL SPREAD"}
                    </span>
                  </div>
                  <div className="grid grid-cols-3 gap-2 text-xs font-mono">
                    <div className="rounded bg-slate-950/70 p-2">
                      <div className="text-[10px] text-slate-400">Put Cushion ({s.putShort}P)</div>
                      <div className={putCushion >= 0 ? "text-emerald-300 font-semibold" : "text-rose-400 font-semibold"}>
                        {putCushion >= 0 ? `+${putCushion}` : putCushion} pts
                      </div>
                    </div>
                    <div className="rounded bg-slate-950/70 p-2">
                      <div className="text-[10px] text-slate-400">Credit Collected</div>
                      <div className="text-indigo-300 font-semibold">${ic.entry_price.toFixed(2)}</div>
                    </div>
                    <div className="rounded bg-slate-950/70 p-2">
                      <div className="text-[10px] text-slate-400">Call Cushion ({s.callShort}C)</div>
                      <div className={callCushion >= 0 ? "text-emerald-300 font-semibold" : "text-rose-400 font-semibold"}>
                        {callCushion >= 0 ? `+${callCushion}` : callCushion} pts
                      </div>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* KPI Summary Cards */}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
          <div className="text-[11px] text-slate-400 uppercase">IC Alerts Today</div>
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
          <div className="text-2xl font-bold font-mono text-emerald-300 mt-1">
            {summary.win_rate_pct.toFixed(1)}%
          </div>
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
          <div className="text-[11px] text-slate-400 uppercase">Realized P&amp;L (1 ct)</div>
          <div
            className={`text-2xl font-bold font-mono mt-1 ${
              summary.net_pnl_contract >= 0 ? "text-emerald-300" : "text-rose-300"
            }`}
          >
            {summary.net_pnl_contract >= 0 ? "+" : "-"}${Math.abs(summary.net_pnl_contract).toFixed(2)}
          </div>
        </div>
      </div>

      {/* Live Iron Condor Alerts Table */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 overflow-hidden">
        <div className="px-4 py-3 border-b border-slate-800 flex items-center justify-between">
          <h2 className="text-sm font-semibold text-white">Today&apos;s Live Iron Condor Trades</h2>
          <span className="text-xs text-slate-400">{icAlerts.length} record(s)</span>
        </div>

        {isLoading ? (
          <div className="p-8 flex items-center justify-center gap-2 text-sm text-slate-400">
            <Loader2 className="w-4 h-4 animate-spin" />
            Loading live Iron Condor feed…
          </div>
        ) : icAlerts.length === 0 ? (
          <div className="p-8 text-center text-sm text-slate-400">
            No live Iron Condor alerts triggered yet for {sessionDate}.
            Tranches automatically scan at <span className="text-slate-200 font-medium">09:45 CST</span> and{" "}
            <span className="text-slate-200 font-medium">12:45 CST</span>.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="bg-slate-950/80 text-slate-400 uppercase text-[10px]">
                <tr>
                  <th className="px-3 py-2.5">Triggered (CST)</th>
                  <th className="px-3 py-2.5">Contract (4 Legs)</th>
                  <th className="px-3 py-2.5">Status</th>
                  <th className="px-3 py-2.5 text-right">Spot</th>
                  <th className="px-3 py-2.5 text-right">Credit</th>
                  <th className="px-3 py-2.5 text-right">Exit / Settle</th>
                  <th className="px-3 py-2.5">Held</th>
                  <th className="px-3 py-2.5 text-right">P&amp;L ($/ct)</th>
                  <th className="px-3 py-2.5">Regime</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {icAlerts.map((a) => {
                  const exitB = formatExitBadge(a.exit_reason);
                  const regB = formatMacroRegimeBadge(a.macro_regime);
                  return (
                    <tr key={a.id} className="hover:bg-slate-800/30">
                      <td className="px-3 py-2.5 font-mono text-slate-300 whitespace-nowrap">
                        {formatCstClock(a.triggered_at)}
                      </td>
                      <td className="px-3 py-2.5 font-mono font-semibold text-white whitespace-nowrap">
                        {a.contract}
                      </td>
                      <td className="px-3 py-2.5 whitespace-nowrap">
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
                      <td className="px-3 py-2.5 font-mono text-right text-slate-200">
                        {a.ticker_price_at_alert.toFixed(2)}
                      </td>
                      <td className="px-3 py-2.5 font-mono text-right text-indigo-300 font-semibold">
                        ${a.entry_price.toFixed(2)}
                      </td>
                      <td className="px-3 py-2.5 font-mono text-right text-slate-300">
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
                      <td className="px-3 py-2.5 whitespace-nowrap">
                        <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${regB.cls}`}>
                          {a.sub_regime}
                        </span>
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
