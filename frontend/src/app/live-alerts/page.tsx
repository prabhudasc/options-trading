"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  Calendar,
  Download,
  Loader2,
  Play,
  Radio,
  Square,
  Wifi,
  WifiOff,
} from "lucide-react";
import { SessionTimeBar } from "@/components/SessionTimeBar";
import {
  formatCstClock,
  formatCstFullDateTime,
  formatDurationHeld,
  getTodayCstDate,
} from "@/lib/timezone";
import type {
  BacktestExitReason,
  LiveAlertExecutionMode,
  LiveAlertRecord,
  LiveAlertsSnapshotResponse,
  LiveAlertsWsMessage,
  LiveSessionStatus,
  LiveStrategyMode,
  RegimeType,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

const STRATEGY_MODES: {
  value: LiveStrategyMode;
  label: string;
  title: string;
  activeCls: string;
}[] = [
  {
    value: "BOTH",
    label: "Both",
    title: "Run 0DTE Iron Condor (09:45 + 12:45 CST) and Long OTM C6-SL30 (09:05–11:00 CST) simultaneously",
    activeCls: "bg-sky-500/25 text-sky-200 border-sky-500/40",
  },
  {
    value: "IRON_CONDOR",
    label: "Iron Condor",
    title: "2-Tranche 10w 0DTE Cash-Settled Iron Condor (09:45 + 12:45 CST, Hold to 15:00 CST)",
    activeCls: "bg-indigo-500/25 text-indigo-200 border-indigo-500/40",
  },
  {
    value: "LONG_OTM",
    label: "Long OTM",
    title: "C6-SL30 25–35Δ OTM Long Call / Long Put (09:05–11:00 CST · POS_GEX · Uncapped Trail +45% / -30% SL)",
    activeCls: "bg-emerald-500/20 text-emerald-300 border-emerald-500/40",
  },
];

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

export default function LiveAlertsPage() {
  const initialToday = useMemo(() => getTodayCstDate(), []);
  const [selectedDate, setSelectedDate] = useState<string>(initialToday);
  const [availableDates, setAvailableDates] = useState<string[]>([initialToday]);
  const [tickerFilter, setTickerFilter] = useState<string>("ALL");
  const [alerts, setAlerts] = useState<LiveAlertRecord[]>([]);
  const [status, setStatus] = useState<LiveSessionStatus | null>(null);
  const [wsState, setWsState] = useState<"connecting" | "connected" | "reconnecting">("connecting");
  const [loading, setLoading] = useState<boolean>(true);
  const [togglingFeed, setTogglingFeed] = useState<boolean>(false);
  const [togglingMode, setTogglingMode] = useState<boolean>(false);
  const [togglingStrategy, setTogglingStrategy] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [clockIso, setClockIso] = useState<string>(() => new Date().toISOString());

  const selectedDateRef = useRef<string>(selectedDate);
  selectedDateRef.current = selectedDate;

  const todayDate = status?.session_date || initialToday;
  const todayDateRef = useRef<string>(todayDate);
  todayDateRef.current = todayDate;

  const hydrateDate = useCallback(async (dateToFetch: string) => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/live-alerts?date=${encodeURIComponent(dateToFetch)}`
      );
      if (!res.ok) {
        throw new Error(`Failed to load live alerts (HTTP ${res.status})`);
      }
      const data: LiveAlertsSnapshotResponse = await res.json();
      setAlerts(data.alerts);
      setStatus(data.status);
      setAvailableDates((prev) => {
        const merged = new Set<string>([...data.available_dates, ...prev, data.session_date]);
        return Array.from(merged).sort((a, b) => b.localeCompare(a));
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load live alerts.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    hydrateDate(selectedDate);
  }, [selectedDate, hydrateDate]);

  useEffect(() => {
    const timer = setInterval(() => setClockIso(new Date().toISOString()), 1000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let attempt = 0;
    let disposed = false;

    const connect = () => {
      if (disposed) return;
      setWsState(attempt === 0 ? "connecting" : "reconnecting");
      try {
        ws = new WebSocket(resolveLiveAlertsWsUrl());
      } catch {
        scheduleReconnect();
        return;
      }

      ws.onopen = () => {
        attempt = 0;
        setWsState("connected");
      };

      ws.onmessage = (event) => {
        try {
          const msg: LiveAlertsWsMessage = JSON.parse(event.data);
          setStatus(msg.status);

          if (msg.type === "snapshot") {
            setAvailableDates((prev) => {
              const merged = new Set<string>([...msg.available_dates, ...prev, msg.session_date]);
              return Array.from(merged).sort((a, b) => b.localeCompare(a));
            });
            if (selectedDateRef.current === msg.session_date) {
              setAlerts(msg.alerts);
              setLoading(false);
            }
            return;
          }

          if (msg.type === "alert_created") {
            const created = msg.alert;
            setAvailableDates((prev) =>
              prev.includes(created.trade_date)
                ? prev
                : [created.trade_date, ...prev].sort((a, b) => b.localeCompare(a))
            );
            if (selectedDateRef.current === created.trade_date) {
              setAlerts((prev) => {
                const withoutDup = prev.filter((item) => item.id !== created.id);
                return [created, ...withoutDup];
              });
            }
            return;
          }

          if (msg.type === "alert_updated") {
            const updated = msg.alert;
            if (selectedDateRef.current === updated.trade_date) {
              setAlerts((prev) => {
                const exists = prev.some((item) => item.id === updated.id);
                if (!exists) return [updated, ...prev];
                return prev.map((item) => (item.id === updated.id ? updated : item));
              });
            }
          }
        } catch {
          // Ignore malformed WS frame
        }
      };

      ws.onclose = () => {
        if (!disposed) scheduleReconnect();
      };

      ws.onerror = () => {
        ws?.close();
      };
    };

    const scheduleReconnect = () => {
      if (disposed) return;
      setWsState("reconnecting");
      const delay = Math.min(10000, 1000 * Math.pow(1.6, attempt));
      attempt += 1;
      reconnectTimer = setTimeout(connect, delay);
    };

    connect();

    return () => {
      disposed = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
        ws.close();
      }
    };
  }, []);

  const handleToggleOnDemandFeed = async () => {
    if (!status || status.feed_mode === "THETADATA_AUTO") return;
    setTogglingFeed(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/live-alerts/feed`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !status.feed_active }),
      });
      if (!res.ok) {
        throw new Error(`Failed to toggle ThetaData feed (HTTP ${res.status})`);
      }
      const nextStatus: LiveSessionStatus = await res.json();
      setStatus(nextStatus);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to toggle live ThetaData feed.");
    } finally {
      setTogglingFeed(false);
    }
  };

  const handleChangeExecutionMode = async (mode: LiveAlertExecutionMode) => {
    const activeMode: LiveAlertExecutionMode = status?.execution_mode ?? "HYBRID";
    if (activeMode === mode || togglingMode) return;
    setTogglingMode(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/live-alerts/execution-mode`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });
      if (!res.ok) {
        throw new Error(`Failed to change execution mode (HTTP ${res.status})`);
      }
      const nextStatus: LiveSessionStatus = await res.json();
      setStatus(nextStatus);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to switch execution mode.");
    } finally {
      setTogglingMode(false);
    }
  };

  const handleChangeStrategyMode = async (mode: LiveStrategyMode) => {
    const activeStrat: LiveStrategyMode = status?.strategy_mode ?? "BOTH";
    if (activeStrat === mode || togglingStrategy) return;
    setTogglingStrategy(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/live-alerts/strategy-mode`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });
      if (!res.ok) {
        throw new Error(`Failed to change strategy mode (HTTP ${res.status})`);
      }
      const nextStatus: LiveSessionStatus = await res.json();
      setStatus(nextStatus);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to switch strategy mode.");
    } finally {
      setTogglingStrategy(false);
    }
  };

  const tickerButtons = useMemo(() => {
    const base = new Set<string>(status?.monitored_tickers ?? ["SPX"]);
    for (const a of alerts) base.add(a.ticker);
    return ["ALL", ...Array.from(base)];
  }, [status?.monitored_tickers, alerts]);

  const filteredAlerts = useMemo(() => {
    if (tickerFilter === "ALL") return alerts;
    return alerts.filter((a) => a.ticker === tickerFilter);
  }, [alerts, tickerFilter]);

  const summary = useMemo(() => {
    const openCount = filteredAlerts.filter((a) => a.status === "OPEN").length;
    const closed = filteredAlerts.filter((a) => a.status === "CLOSED" && a.profit_loss !== null);
    const wins = closed.filter((a) => (a.profit_loss ?? 0) > 0).length;
    const losses = closed.filter((a) => (a.profit_loss ?? 0) <= 0).length;
    const netPnl = closed.reduce((acc, a) => acc + (a.profit_loss ?? 0), 0);
    const winRate = closed.length > 0 ? (wins / closed.length) * 100 : 0;
    return {
      total: filteredAlerts.length,
      openCount,
      wins,
      losses,
      winRate,
      netPnl,
      netPnlContract: netPnl * 100,
    };
  }, [filteredAlerts]);

  const handleExportCsv = () => {
    if (filteredAlerts.length === 0) return;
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
    const rows = filteredAlerts.map((a) => {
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
        csvCell(formatDurationHeld(a.triggered_at, isClosed ? a.closed_at : clockIso)),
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
    link.setAttribute("download", `live-alerts-${selectedDate}.csv`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  const telemetryEntries = Object.values(status?.tickers ?? {});
  const isViewingToday = selectedDate === todayDate;
  const activeStrategyMode: LiveStrategyMode = status?.strategy_mode ?? "BOTH";

  return (
    <div className="space-y-4">
      {/* Page Header & Session Status Bar */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <Radio className="h-4 w-4 text-emerald-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Live Alerts
            </h1>
            <span
              className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono-num text-[10px] font-bold uppercase ${
                status?.active
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  : "border-slate-700 bg-slate-800/70 text-slate-300"
              }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  status?.active ? "bg-emerald-400 animate-pulse" : "bg-slate-400"
                }`}
              />
              {status?.active ? "ACTIVE SESSION · 08:30–15:00 CST" : "MARKET CLOSED · 08:30–15:00 CST"}
            </span>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            {activeStrategyMode === "BOTH"
              ? "Simultaneous 0DTE Iron Condor (09:45 + 12:45 CST · Hold 15:00 CST) + Long OTM C6-SL30 (09:05–11:00 CST · POS_GEX · Trail +45%)"
              : activeStrategyMode === "IRON_CONDOR"
                ? "Real-time 0DTE 2-Tranche 10-Wide Cash-Settled Iron Condor (09:45 + 12:45 CST · Hold to 15:00 CST · FOMC Blackout)"
                : "Real-time ThetaData Greeks OTM Buy Call & Put engine · Triggered entries populate immediately and auto-fill Exit Price & P/L upon exit"}
          </p>
        </div>

        {/* Live Feed & WebSocket Pills */}
        <div className="flex flex-wrap items-center gap-2">
          <div
            role="group"
            aria-label="Strategy Mode"
            className="flex items-center rounded border border-slate-800 bg-[#0b111b] p-0.5 font-mono-num text-[11px]"
          >
            {STRATEGY_MODES.map((opt) => {
              const isSelected = activeStrategyMode === opt.value;
              return (
                <button
                  key={opt.value}
                  type="button"
                  title={opt.title}
                  disabled={togglingStrategy}
                  aria-pressed={isSelected}
                  onClick={() => handleChangeStrategyMode(opt.value)}
                  className={`rounded border px-2 py-0.5 font-semibold transition-colors disabled:opacity-60 ${
                    isSelected ? opt.activeCls : "border-transparent text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {opt.label}
                </button>
              );
            })}
          </div>

          {activeStrategyMode === "IRON_CONDOR" ? (
            <span
              title="Iron Condor holds until 15:00 CST European cash settlement"
              className="rounded border border-indigo-500/30 bg-indigo-500/10 px-2 py-1 font-mono-num text-[11px] font-semibold text-indigo-200"
            >
              Hold 15:00 CST · 10w
            </span>
          ) : (
            <div
              role="group"
              aria-label="Execution Mode"
              className="flex items-center rounded border border-slate-800 bg-[#0b111b] p-0.5 font-mono-num text-[11px]"
            >
              {EXECUTION_MODES.map((opt) => {
                const currentMode: LiveAlertExecutionMode = status?.execution_mode ?? "HYBRID";
                const isSelected = currentMode === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    title={opt.title}
                    disabled={togglingMode}
                    aria-pressed={isSelected}
                    onClick={() => handleChangeExecutionMode(opt.value)}
                    className={`rounded border px-2 py-0.5 font-semibold transition-colors disabled:opacity-60 ${
                      isSelected ? opt.activeCls : "border-transparent text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>
          )}

          <div className="rounded border border-slate-800 bg-[#0b111b] px-2.5 py-1 font-mono-num text-[11px] text-slate-300">
            {status?.current_time_cst || formatCstClock(clockIso, true)}
          </div>

          <span
            className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1 font-mono-num text-[11px] font-semibold ${
              wsState === "connected"
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                : "border-amber-500/40 bg-amber-500/15 text-amber-300"
            }`}
          >
            {wsState === "connected" ? <Wifi className="h-3 w-3" /> : <WifiOff className="h-3 w-3" />}
            {wsState === "connected" ? "WS LIVE" : wsState.toUpperCase()}
          </span>

          <span
            className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1 font-mono-num text-[11px] font-semibold ${
              status?.feed_active
                ? "border-sky-500/40 bg-sky-500/15 text-sky-300"
                : "border-amber-500/40 bg-amber-500/15 text-amber-300"
            }`}
          >
            {status?.feed_mode === "THETADATA_AUTO"
              ? "ThetaData Auto"
              : status?.feed_mode === "THETADATA_ON_DEMAND"
                ? "ThetaData Live"
                : "Mock Standby"}
          </span>

          {status && status.feed_mode !== "THETADATA_AUTO" && (
            <button
              type="button"
              onClick={handleToggleOnDemandFeed}
              disabled={togglingFeed}
              className={`inline-flex items-center gap-1.5 rounded border px-3 py-1 font-mono-num text-[11px] font-bold transition-colors disabled:opacity-60 ${
                status.feed_active
                  ? "border-rose-500/40 bg-rose-500/15 text-rose-200 hover:bg-rose-500/25"
                  : "border-emerald-500/40 bg-emerald-500/20 text-emerald-200 hover:bg-emerald-500/30"
              }`}
            >
              {togglingFeed ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : status.feed_active ? (
                <Square className="h-3.5 w-3.5" />
              ) : (
                <Play className="h-3.5 w-3.5" />
              )}
              {status.feed_active ? "Stop Live ThetaData" : "Connect Live ThetaData"}
            </button>
          )}
        </div>
      </div>

      {/* Live ThetaData Greeks Telemetry Strip */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-4 py-2.5 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[10px] font-bold tracking-wider text-slate-400 uppercase">
              ThetaData Live Greeks Feed:
            </span>
            {telemetryEntries.length === 0 ? (
              <span className="font-mono-num text-xs text-slate-500">
                {status?.feed_active
                  ? status.active
                    ? "Waiting for live ThetaData snapshot..."
                    : "Paused outside 08:30 AM – 03:00 PM CST trading session."
                  : "Engine is in MOCK_MODE. Click 'Connect Live ThetaData' to stream real ThetaData Greeks during 08:30–15:00 CST."}
              </span>
            ) : (
              telemetryEntries.map((item) => (
                <div
                  key={item.ticker}
                  className="flex flex-wrap items-center gap-2 rounded border border-slate-800 bg-[#070b11] px-2.5 py-1 font-mono-num text-[11px]"
                >
                  <span className="font-bold text-white">{item.ticker}</span>
                  <span className="text-slate-200">${item.spot.toFixed(2)}</span>
                  <span className="text-slate-400">|</span>
                  <span className="text-sky-300">{item.macro_regime}</span>
                  <span className="text-slate-400">·</span>
                  <span className="text-slate-300">{item.sub_regime}</span>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                      item.warmup_ready
                        ? "bg-emerald-500/15 text-emerald-300"
                        : "bg-amber-500/15 text-amber-300"
                    }`}
                  >
                    {item.warmup_bars} bars {item.warmup_ready ? "READY" : "WARMING"}
                  </span>
                  {item.greeks_tier && (
                    <span className="text-[10px] text-slate-500">[{item.greeks_tier}]</span>
                  )}
                </div>
              ))
            )}
          </div>

          {status?.last_poll_at && (
            <span className="font-mono-num text-[11px] text-slate-500">
              Last poll: {formatCstClock(status.last_poll_at, true)}
            </span>
          )}
        </div>

        <div className="border-t border-slate-800/70 pt-2">
          <SessionTimeBar
            currentTimestamp={isViewingToday ? clockIso : null}
            currentTimeCst={
              isViewingToday
                ? status?.current_time_cst || formatCstClock(clockIso, true)
                : "15:00:00 CST"
            }
            alerts={filteredAlerts}
            overrideProgressPct={isViewingToday ? null : 100}
          />
        </div>
      </section>

      {(error || status?.last_error) && (
        <div className="flex items-start gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-200">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
          <span>{error || status?.last_error}</span>
        </div>
      )}

      {/* Session Date Switcher, Ticker Filter & Summary KPI Strip */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800/90 bg-[#0b111b] px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2.5">
          <label
            htmlFor="live-session-date-select"
            className="inline-flex items-center gap-1.5 text-[11px] font-semibold text-slate-400 uppercase"
          >
            <Calendar className="h-3.5 w-3.5 text-sky-400" />
            Session Date
          </label>
          <select
            id="live-session-date-select"
            aria-label="Session Date"
            value={selectedDate}
            onChange={(e) => setSelectedDate(e.target.value)}
            className="rounded border border-slate-700 bg-[#070b11] px-2.5 py-1 font-mono-num text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
          >
            {availableDates.map((d) => (
              <option key={d} value={d}>
                {d === todayDate ? `${d} (Today · Live)` : d}
              </option>
            ))}
          </select>

          {!isViewingToday && (
            <button
              type="button"
              onClick={() => setSelectedDate(todayDate)}
              className="rounded border border-sky-500/40 bg-sky-500/15 px-2.5 py-1 font-mono-num text-[11px] font-semibold text-sky-300 hover:bg-sky-500/25"
            >
              Jump to Today
            </button>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-1 rounded border border-slate-800 bg-[#070b11] p-0.5">
            {tickerButtons.map((sym) => (
              <button
                key={sym}
                type="button"
                onClick={() => setTickerFilter(sym)}
                className={`rounded px-2.5 py-0.5 font-mono-num text-[11px] font-semibold transition-colors ${
                  tickerFilter === sym
                    ? "bg-slate-800 text-white"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {sym}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={handleExportCsv}
            disabled={filteredAlerts.length === 0}
            className="inline-flex items-center gap-1.5 rounded border border-slate-700 bg-[#070b11] px-2.5 py-1 font-mono-num text-[11px] font-semibold text-slate-300 hover:border-slate-500 hover:text-white disabled:opacity-40"
          >
            <Download className="h-3.5 w-3.5" />
            Export CSV
          </button>
        </div>
      </div>

      {/* 6 Summary KPI Cards */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Total Alerts
          </div>
          <div className="mt-1 font-mono-num text-lg font-bold text-white">{summary.total}</div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Open Trades
          </div>
          <div className="mt-1 font-mono-num text-lg font-bold text-sky-300">
            {summary.openCount}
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
            {summary.winRate.toFixed(1)}%
          </div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Net P&amp;L ($/sh)
          </div>
          <div
            className={`mt-1 font-mono-num text-lg font-bold ${
              summary.netPnl >= 0 ? "text-emerald-400" : "text-rose-400"
            }`}
          >
            {summary.netPnl >= 0 ? "+" : "-"}${Math.abs(summary.netPnl).toFixed(2)}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Net P&amp;L ($/ct)
          </div>
          <div
            className={`mt-1 font-mono-num text-lg font-bold ${
              summary.netPnlContract >= 0 ? "text-emerald-400" : "text-rose-400"
            }`}
          >
            {summary.netPnlContract >= 0 ? "+" : "-"}${Math.abs(summary.netPnlContract).toFixed(0)}
          </div>
        </div>
      </div>

      {/* Exact 8-Column Live Alerts Table */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-2.5">
          <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
            Real-Time Session Alert Blotter ({selectedDate})
          </h2>
          <span className="font-mono-num text-[11px] text-slate-400">
            {filteredAlerts.length} alert{filteredAlerts.length === 1 ? "" : "s"}
          </span>
        </div>

        <div className="overflow-x-auto">
          {loading ? (
            <div className="flex h-48 items-center justify-center gap-2 text-xs text-slate-400">
              <Loader2 className="h-4 w-4 animate-spin text-sky-400" />
              Loading live alerts...
            </div>
          ) : filteredAlerts.length === 0 ? (
            <div className="flex h-48 flex-col items-center justify-center gap-1.5 px-4 text-center text-xs text-slate-400">
              <div className="font-semibold text-slate-200">
                No live OTM alerts recorded for {selectedDate}.
              </div>
              <p className="max-w-lg text-slate-500">
                {status?.active
                  ? status.feed_active
                    ? "Monitoring live ThetaData option Greeks. Alerts will appear here immediately as triggers fire."
                    : "Live ThetaData feed is paused. Click 'Connect Live ThetaData' to begin streaming live Greeks."
                  : "Active trading session runs Monday–Friday from 08:30 AM to 03:00 PM CST."}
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
                {filteredAlerts.map((row) => {
                  const isOpen = row.status === "OPEN" || row.exit_price === null;
                  const isIc = row.strategy === "IRON_CONDOR";
                  const isCall = row.strategy === "LONG_CALL";
                  const macroBadge = formatMacroRegimeBadge(row.macro_regime);
                  const subCls = formatSubRegimeBadge(row.sub_regime);
                  const exitBadge = formatExitBadge(row.exit_reason);
                  const pnlVal = row.profit_loss ?? 0;
                  const pnlPctVal = row.profit_loss_pct ?? 0;
                  const pnlCtVal = row.profit_loss_contract ?? 0;
                  const isWin = pnlVal >= 0;

                  return (
                    <tr key={row.id} className="hover:bg-slate-800/25 transition-colors">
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
                              isIc
                                ? "border-indigo-500/40 bg-indigo-500/15 text-indigo-300"
                                : isCall
                                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                                  : "border-rose-500/40 bg-rose-500/15 text-rose-300"
                            }`}
                          >
                            {isIc
                              ? `IRON CONDOR · ${row.contract.replace(/^[A-Z]+\s+/, "")}`
                              : `${isCall ? "LONG CALL" : "LONG PUT"} · ${row.strike} ${isCall ? "C" : "P"}`}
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
                          {isIc
                            ? `Credit · Max Risk $${Math.max(0, row.stop_loss - row.entry_price).toFixed(2)}`
                            : row.take_profit > 0
                              ? `TP $${row.take_profit.toFixed(2)} · SL $${row.stop_loss.toFixed(2)}`
                              : `Trail +45% · SL $${row.stop_loss.toFixed(2)}`}
                        </div>
                      </td>

                      {/* 7. Entry Time */}
                      <td className="px-4 py-3 whitespace-nowrap text-slate-200">
                        {formatCstClock(row.triggered_at, true)}
                      </td>

                      {/* 8. Exit Price (blank '—' until closed) */}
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

                      {/* 9. Exit Time (blank '—' until closed) */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        {isOpen || !row.closed_at ? (
                          <span className="text-slate-500">—</span>
                        ) : (
                          <span className="text-slate-200">
                            {formatCstClock(row.closed_at, true)}
                          </span>
                        )}
                      </td>

                      {/* 10. Ticker Price at Exit (blank '—' until closed) */}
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

                      {/* 11. Time Held (live-counting while OPEN) */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        <span
                          className={`font-semibold ${
                            isOpen ? "text-sky-300" : "text-slate-200"
                          }`}
                        >
                          {formatDurationHeld(
                            row.triggered_at,
                            isOpen ? clockIso : row.closed_at
                          )}
                        </span>
                      </td>

                      {/* 12. Profit / Loss (blank '—' until closed) */}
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
