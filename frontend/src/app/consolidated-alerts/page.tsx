"use client";

import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  ArrowLeftRight,
  Bell,
  BellOff,
  BellRing,
  Check,
  ChevronDown,
  ChevronUp,
  Clock,
  Copy,
  Crosshair,
  ExternalLink,
  Flame,
  Layers,
  ListChecks,
  Radio,
  RefreshCw,
  ShieldAlert,
  Target,
  Timer,
  TrendingUp,
  Volume2,
  VolumeX,
  Waves,
  Wifi,
  WifiOff,
  Zap,
} from "lucide-react";
import { SessionTimeBar } from "@/components/SessionTimeBar";
import { GmailRoutingToggle } from "@/components/GmailRoutingToggle";
import { AlpacaAlertBadge, useAlpacaExecSnapshot } from "@/components/AlpacaAlertBadge";
import { appendWsTicket, fetchWsTicket } from "@/lib/apiClient";
import type {
  ConsolidatedAlertItem,
  ConsolidatedDeskState,
  ConsolidatedDeskStatus,
  ConsolidatedLiveAlertsResponse,
  ConsolidatedStrategyId,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const SOUND_PREF_KEY = "consolidated_alerts_sound_v1";
const PUSH_PREF_KEY = "consolidated_alerts_push_v1";
const NEW_BADGE_MS = 60_000;

function resolveLiveAlertsWsUrl(): string {
  const custom = process.env.NEXT_PUBLIC_WS_URL;
  if (custom) {
    if (custom.includes("/ws/market-state")) {
      return custom.replace("/ws/market-state", "/ws/live-alerts");
    }
    return custom;
  }
  const base = API_BASE.replace(/^http/i, "ws").replace(/\/+$/, "");
  return `${base}/ws/live-alerts`;
}

function fmtStrike(val: number): string {
  return Number.isInteger(val) ? String(val) : val.toFixed(1);
}

function fmtGex(val: number): string {
  if (!Number.isFinite(val) || val === 0) return "$0";
  const sign = val > 0 ? "+" : "-";
  const abs = Math.abs(val);
  if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(1)}M`;
  return `${sign}$${abs.toFixed(0)}`;
}

function fmtPnl(val: number | null): string {
  if (val === null || !Number.isFinite(val)) return "—";
  const sign = val >= 0 ? "+" : "-";
  return `${sign}$${Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

function playAlertChime(): void {
  if (typeof window === "undefined") return;
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    const notes = [880, 1174.66]; // Crisp A5 -> D6 two-note chime
    notes.forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, now + idx * 0.13);
      gain.gain.setValueAtTime(0.0001, now + idx * 0.13);
      gain.gain.exponentialRampToValueAtTime(0.14, now + idx * 0.13 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.13 + 0.24);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + idx * 0.13);
      osc.stop(now + idx * 0.13 + 0.25);
    });
    window.setTimeout(() => {
      void ctx.close().catch(() => {});
    }, 650);
  } catch {
    // Ignore autoplay / audio context restrictions
  }
}

const STRATEGY_META: Record<
  ConsolidatedStrategyId,
  {
    shortLabel: string;
    badgeCls: string;
    accentBorder: string;
    Icon: typeof Radio;
  }
> = {
  LIVE_ALERTS: {
    shortLabel: "Live Alerts",
    badgeCls: "border-sky-500/40 bg-sky-500/15 text-sky-300",
    accentBorder: "border-l-sky-400",
    Icon: Radio,
  },
  IRON_CONDOR: {
    shortLabel: "Iron Condor",
    badgeCls: "border-indigo-500/40 bg-indigo-500/15 text-indigo-300",
    accentBorder: "border-l-indigo-400",
    Icon: Layers,
  },
  GAMMA_FLIP: {
    shortLabel: "Gamma-Flip",
    badgeCls: "border-violet-500/40 bg-violet-500/15 text-violet-300",
    accentBorder: "border-l-violet-400",
    Icon: ArrowLeftRight,
  },
  MIDDAY_BUTTERFLY: {
    shortLabel: "Midday Fly",
    badgeCls: "border-cyan-500/40 bg-cyan-500/15 text-cyan-300",
    accentBorder: "border-l-cyan-400",
    Icon: Crosshair,
  },
  MIDDAY_DIAGONAL: {
    shortLabel: "Midday Diag",
    badgeCls: "border-orange-500/40 bg-orange-500/15 text-orange-300",
    accentBorder: "border-l-orange-400",
    Icon: Layers,
  },
  BWB_DESK: {
    shortLabel: "BWB Desk",
    badgeCls: "border-rose-500/40 bg-rose-500/15 text-rose-300",
    accentBorder: "border-l-rose-400",
    Icon: Crosshair,
  },
  NON_ME_STRANGLE: {
    shortLabel: "Strangle Non-ME",
    badgeCls: "border-fuchsia-500/40 bg-fuchsia-500/15 text-fuchsia-300",
    accentBorder: "border-l-fuchsia-400",
    Icon: Zap,
  },
  CALL_CONDOR_PIN: {
    shortLabel: "Call Condor",
    badgeCls: "border-lime-500/40 bg-lime-500/15 text-lime-300",
    accentBorder: "border-l-lime-400",
    Icon: Target,
  },
  CALENDAR_DESK: {
    shortLabel: "Calendar",
    badgeCls: "border-cyan-500/40 bg-cyan-500/15 text-cyan-300",
    accentBorder: "border-l-cyan-400",
    Icon: Clock,
  },
  VERTICAL_DESK: {
    shortLabel: "Vertical Desk",
    badgeCls: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
    accentBorder: "border-l-emerald-400",
    Icon: Layers,
  },
  OPENING_DIP_FADE: {
    shortLabel: "Opening Dip",
    badgeCls: "border-emerald-400/45 bg-emerald-500/15 text-emerald-200",
    accentBorder: "border-l-emerald-300",
    Icon: Zap,
  },
  MID_MORNING_GEX: {
    shortLabel: "Mid-Morning GEX",
    badgeCls: "border-cyan-400/45 bg-cyan-500/15 text-cyan-200",
    accentBorder: "border-l-cyan-400",
    Icon: Target,
  },
  CONVEX_CALL_1DTE: {
    shortLabel: "1DTE Convex",
    badgeCls: "border-sky-400/45 bg-sky-500/15 text-sky-200",
    accentBorder: "border-l-sky-400",
    Icon: TrendingUp,
  },
  GAP_UP_TRAP: {
    shortLabel: "Gap-Up Trap",
    badgeCls: "border-rose-400/45 bg-rose-500/15 text-rose-200",
    accentBorder: "border-l-rose-400",
    Icon: ShieldAlert,
  },
  OVERNIGHT_FEAR_DIP: {
    shortLabel: "Overnight 1DTE",
    badgeCls: "border-teal-400/45 bg-teal-500/15 text-teal-200",
    accentBorder: "border-l-teal-400",
    Icon: TrendingUp,
  },
  OPENING_BELL_SCALP: {
    shortLabel: "08:30 Scalp",
    badgeCls: "border-amber-400/45 bg-amber-500/15 text-amber-200",
    accentBorder: "border-l-amber-400",
    Icon: Flame,
  },
  VWAP_THETA: {
    shortLabel: "VWAP Theta",
    badgeCls: "border-indigo-400/45 bg-indigo-500/15 text-indigo-200",
    accentBorder: "border-l-indigo-400",
    Icon: TrendingUp,
  },
  WALL_BREAK: {
    shortLabel: "Wall-Break",
    badgeCls: "border-amber-500/40 bg-amber-500/15 text-amber-300",
    accentBorder: "border-l-amber-400",
    Icon: Zap,
  },
  LAST_30_MINS: {
    shortLabel: "Last 30m",
    badgeCls: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
    accentBorder: "border-l-emerald-400",
    Icon: Timer,
  },
  POST_MOC: {
    shortLabel: "Post-MOC",
    badgeCls: "border-fuchsia-500/40 bg-fuchsia-500/15 text-fuchsia-300",
    accentBorder: "border-l-fuchsia-400",
    Icon: Flame,
  },
  CROWDED_FLOW: {
    shortLabel: "Crowded-Flow",
    badgeCls: "border-teal-500/40 bg-teal-500/15 text-teal-300",
    accentBorder: "border-l-teal-400",
    Icon: Waves,
  },
  LAST_5_MINS: {
    shortLabel: "Last 5m",
    badgeCls: "border-orange-500/40 bg-orange-500/15 text-orange-300",
    accentBorder: "border-l-orange-400",
    Icon: Clock,
  },
  LONG_STRANGLE_ME: {
    shortLabel: "Strangle ME",
    badgeCls: "border-violet-500/40 bg-violet-500/15 text-violet-300",
    accentBorder: "border-l-violet-400",
    Icon: Zap,
  },
};

function deskStatePillClass(state: ConsolidatedDeskState): string {
  switch (state) {
    case "FIRED":
    case "ACTIONABLE":
      return "border-emerald-500/45 bg-emerald-500/15 text-emerald-300";
    case "PRE_ARMED":
      return "border-amber-500/50 bg-amber-500/20 text-amber-200 animate-pulse";
    case "WAIT":
      return "border-sky-500/35 bg-sky-500/10 text-sky-300";
    case "STAND_DOWN":
      return "border-rose-500/35 bg-rose-500/10 text-rose-300";
    case "CLOSED":
    case "OFFLINE":
    default:
      return "border-slate-700 bg-slate-800/70 text-slate-400";
  }
}

function directionBadgeClass(direction: ConsolidatedAlertItem["direction"]): string {
  if (direction === "BULLISH") return "border-emerald-500/35 bg-emerald-500/10 text-emerald-300";
  if (direction === "BEARISH") return "border-rose-500/35 bg-rose-500/10 text-rose-300";
  return "border-indigo-500/35 bg-indigo-500/10 text-indigo-300";
}

function statusBadgeClass(status: ConsolidatedAlertItem["status"]): string {
  if (status === "OPEN" || status === "ACTIVE") {
    return "border-emerald-500/45 bg-emerald-500/15 text-emerald-300";
  }
  return "border-slate-700 bg-slate-800/80 text-slate-300";
}

function RobinhoodLegChecklist({ alert }: { alert: ConsolidatedAlertItem }) {
  const isMultiLeg = alert.legs.length > 1;
  return (
    <div
      data-testid={`leg-checklist-${alert.uid}`}
      className="mt-3 rounded-md border border-slate-700/80 bg-[#060a10] p-3 text-xs"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-800/80">
        <div className="flex items-center gap-2 font-semibold text-slate-200">
          <ListChecks className="h-3.5 w-3.5 text-sky-400" />
          <span>Robinhood Leg Checklist ({alert.legs.length}-Leg)</span>
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span className="rounded border border-slate-700 bg-[#0b111b] px-2 py-0.5 text-slate-200">
            Verify: <strong className="text-white">{alert.robinhood_strategy_name}</strong>
          </span>
          <span
            className={`rounded border px-2 py-0.5 font-bold ${
              alert.order_side === "CREDIT"
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                : "border-sky-500/40 bg-sky-500/15 text-sky-300"
            }`}
          >
            {alert.order_side === "CREDIT" ? "NET CREDIT" : "NET DEBIT"}
          </span>
        </div>
      </div>

      {alert.legs.length > 0 ? (
        <div className="mt-2 overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="text-[10px] uppercase tracking-wider text-slate-500 border-b border-slate-800/80">
                <th className="py-1 pr-3">#</th>
                <th className="py-1 pr-3">Action</th>
                <th className="py-1 pr-3">Type</th>
                <th className="py-1 pr-3">Strike</th>
                <th className="py-1">Role</th>
              </tr>
            </thead>
            <tbody>
              {alert.legs.map((leg, idx) => (
                <tr key={`${alert.uid}-leg-${idx}`} className="border-b border-slate-800/40 last:border-b-0">
                  <td className="py-1.5 pr-3 font-mono-num text-slate-500">{idx + 1}</td>
                  <td className="py-1.5 pr-3">
                    <span
                      className={`inline-block rounded px-1.5 py-0.5 text-[10px] font-bold tracking-wider ${
                        leg.action === "BUY"
                          ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                          : "bg-rose-500/15 text-rose-300 border border-rose-500/30"
                      }`}
                    >
                      {leg.action}
                    </span>
                  </td>
                  <td className="py-1.5 pr-3 font-semibold text-slate-200">{leg.option_type}</td>
                  <td className="py-1.5 pr-3 font-mono-num font-bold text-white">
                    {fmtStrike(leg.strike)}
                  </td>
                  <td className="py-1.5 text-slate-400">{leg.role}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="mt-2 text-slate-400">{alert.order_ticket_text}</p>
      )}

      <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400 border-t border-slate-800/70 pt-2">
        <span>
          {isMultiLeg
            ? `Tap Select (top-right) in Robinhood ${alert.ticker} 0DTE chain to submit all ${alert.legs.length} legs as ONE combined ${alert.order_side} order.`
            : `Single-leg ${alert.ticker} 0DTE order — submit as a Limit ${alert.order_side} order.`}
        </span>
        {alert.ticker === "SPX" && (
          <span className="text-emerald-400/90">
            SPX cash-settled: exempt from Robinhood 3:30 PM ET auto-closeout
          </span>
        )}
      </div>
    </div>
  );
}

export default function ConsolidatedLiveAlertsPage() {
  const [data, setData] = useState<ConsolidatedLiveAlertsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [tickerFilter, setTickerFilter] = useState<"ALL" | "SPX" | "SPY">("ALL");
  const [strategyFilter, setStrategyFilter] = useState<ConsolidatedStrategyId | "ALL">("ALL");
  const [statusFilter, setStatusFilter] = useState<"ALL" | "ACTIVE" | "CLOSED">("ALL");
  const [soundEnabled, setSoundEnabled] = useState(true);
  const [pushEnabled, setPushEnabled] = useState(false);
  const [wsConnected, setWsConnected] = useState(false);
  const [copiedUid, setCopiedUid] = useState<string | null>(null);
  const alpacaExecSnap = useAlpacaExecSnapshot(6000);
  const [expandedLegs, setExpandedLegs] = useState<Record<string, boolean>>({});
  const [freshUids, setFreshUids] = useState<Record<string, number>>({});

  const hydratedRef = useRef(false);
  const seenUidsRef = useRef<Set<string>>(new Set());
  const soundRef = useRef(soundEnabled);
  const pushRef = useRef(pushEnabled);

  useEffect(() => {
    soundRef.current = soundEnabled;
  }, [soundEnabled]);

  useEffect(() => {
    pushRef.current = pushEnabled;
  }, [pushEnabled]);

  // Restore sound & push preferences from localStorage
  useEffect(() => {
    try {
      const savedSound = window.localStorage.getItem(SOUND_PREF_KEY);
      if (savedSound === "false") setSoundEnabled(false);
      const savedPush = window.localStorage.getItem(PUSH_PREF_KEY);
      if (
        savedPush === "true" &&
        typeof Notification !== "undefined" &&
        Notification.permission === "granted"
      ) {
        setPushEnabled(true);
      }
    } catch {
      // Ignore storage errors
    }
  }, []);

  const fetchConsolidated = useCallback(async () => {
    try {
      const res = await fetch(
        `${API_BASE}/api/consolidated-live-alerts?ticker=${encodeURIComponent(tickerFilter)}`
      );
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      const payload = (await res.json()) as ConsolidatedLiveAlertsResponse;
      setData(payload);
      setError(null);

      // Detect newly fired gate-passed alerts after initial hydration
      const incomingUids = payload.alerts.map((a) => a.uid);
      if (!hydratedRef.current) {
        seenUidsRef.current = new Set(incomingUids);
        hydratedRef.current = true;
      } else {
        const brandNew = payload.alerts.filter((a) => !seenUidsRef.current.has(a.uid));
        if (brandNew.length > 0) {
          const nowMs = Date.now();
          brandNew.forEach((a) => seenUidsRef.current.add(a.uid));
          setFreshUids((prev) => {
            const next = { ...prev };
            brandNew.forEach((a) => {
              next[a.uid] = nowMs + NEW_BADGE_MS;
            });
            return next;
          });
          if (soundRef.current) {
            playAlertChime();
          }
          if (
            pushRef.current &&
            typeof Notification !== "undefined" &&
            Notification.permission === "granted"
          ) {
            brandNew.forEach((a) => {
              try {
                new Notification(`${a.strategy_label} — ${a.ticker}`, {
                  body: `${a.headline} • ${a.entry_price_label}`,
                  tag: a.uid,
                });
              } catch {
                // Ignore notification errors
              }
            });
          }
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load consolidated alerts");
    } finally {
      setLoading(false);
    }
  }, [tickerFilter]);

  // Initial load + fast 3s sync
  useEffect(() => {
    void fetchConsolidated();
    const timer = window.setInterval(() => void fetchConsolidated(), 3000);
    return () => window.clearInterval(timer);
  }, [fetchConsolidated]);

  // Real-time WebSocket trigger from /ws/live-alerts to immediately refresh on any Live Alert event
  useEffect(() => {
    if (typeof WebSocket === "undefined") return;
    let ws: WebSocket | null = null;
    let closed = false;
    let reconnectTimer: number | null = null;

    const connect = async () => {
      if (closed) return;
      try {
        const ticket = await fetchWsTicket();
        if (closed) return;
        ws = new WebSocket(appendWsTicket(resolveLiveAlertsWsUrl(), ticket));
        ws.onopen = () => {
          if (!closed) setWsConnected(true);
        };
        ws.onmessage = (ev) => {
          try {
            const msg = JSON.parse(String(ev.data)) as { type?: string };
            if (
              msg.type === "alert_opened" ||
              msg.type === "alert_closed" ||
              msg.type === "desk_alert_fired" ||
              msg.type === "desk_alert_settled"
            ) {
              void fetchConsolidated();
            }
          } catch {
            // Ignore malformed WS payloads
          }
        };
        ws.onclose = () => {
          if (!closed) {
            setWsConnected(false);
            reconnectTimer = window.setTimeout(connect, 5000);
          }
        };
        ws.onerror = () => {
          ws?.close();
        };
      } catch {
        setWsConnected(false);
      }
    };

    connect();
    return () => {
      closed = true;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      ws?.close();
    };
  }, [fetchConsolidated]);

  // Expire 60s NEW badges cleanly
  useEffect(() => {
    const keys = Object.keys(freshUids);
    if (keys.length === 0) return;
    const timer = window.setInterval(() => {
      const now = Date.now();
      setFreshUids((prev) => {
        const next: Record<string, number> = {};
        let changed = false;
        for (const [uid, exp] of Object.entries(prev)) {
          if (exp > now) next[uid] = exp;
          else changed = true;
        }
        return changed ? next : prev;
      });
    }, 5000);
    return () => window.clearInterval(timer);
  }, [freshUids]);

  const toggleSound = () => {
    setSoundEnabled((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem(SOUND_PREF_KEY, String(next));
      } catch {
        // ignore
      }
      if (next) playAlertChime();
      return next;
    });
  };

  const togglePush = async () => {
    if (pushEnabled) {
      setPushEnabled(false);
      try {
        window.localStorage.setItem(PUSH_PREF_KEY, "false");
      } catch {
        // ignore
      }
      return;
    }
    if (typeof Notification === "undefined") return;
    let perm = Notification.permission;
    if (perm === "default") {
      try {
        perm = await Notification.requestPermission();
      } catch {
        perm = "denied";
      }
    }
    if (perm === "granted") {
      setPushEnabled(true);
      try {
        window.localStorage.setItem(PUSH_PREF_KEY, "true");
      } catch {
        // ignore
      }
    }
  };

  const copyTicket = async (alert: ConsolidatedAlertItem) => {
    try {
      await navigator.clipboard?.writeText(alert.order_ticket_text);
      setCopiedUid(alert.uid);
      window.setTimeout(() => {
        setCopiedUid((cur) => (cur === alert.uid ? null : cur));
      }, 2000);
    } catch {
      // Clipboard unavailable
    }
  };

  const toggleLegs = (uid: string) => {
    setExpandedLegs((prev) => ({ ...prev, [uid]: !prev[uid] }));
  };

  const allAlerts = useMemo(() => data?.alerts ?? [], [data]);

  const filteredAlerts = useMemo(() => {
    return allAlerts.filter((a) => {
      if (strategyFilter !== "ALL" && a.strategy_id !== strategyFilter) return false;
      if (statusFilter === "ACTIVE" && !(a.status === "OPEN" || a.status === "ACTIVE")) return false;
      if (statusFilter === "CLOSED" && !(a.status === "CLOSED" || a.status === "SETTLED")) return false;
      return true;
    });
  }, [allAlerts, strategyFilter, statusFilter]);

  const activeAlerts = useMemo(
    () => filteredAlerts.filter((a) => a.status === "OPEN" || a.status === "ACTIVE"),
    [filteredAlerts]
  );

  const handleDeskPillClick = (desk: ConsolidatedDeskStatus) => {
    setStrategyFilter((prev) => (prev === desk.strategy_id ? "ALL" : desk.strategy_id));
  };

  const summary = data?.summary;

  return (
    <div className="space-y-4">
      <SessionTimeBar
        currentTimestamp={data?.timestamp ?? null}
        currentTimeCst={data?.time_cst ?? "--:-- CST"}
        alerts={[]}
      />

      {/* Top Header & Control Bar */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center gap-2">
            <BellRing className="h-5 w-5 text-emerald-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Consolidated Live Alerts
            </h1>
            <GmailRoutingToggle variant="compact" />
            {data && (
              <span
                className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10px] font-bold tracking-wider ${
                  data.is_live_feed
                    ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                    : "border-slate-700 bg-slate-800/70 text-slate-400"
                }`}
              >
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    data.is_live_feed ? "bg-emerald-400 animate-pulse" : "bg-slate-500"
                  }`}
                />
                {data.is_live_feed ? "LIVE FEED" : "STANDBY"}
              </span>
            )}
            <span
              className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                wsConnected
                  ? "border-sky-500/35 bg-sky-500/10 text-sky-300"
                  : "border-slate-800 bg-[#0b111b] text-slate-500"
              }`}
              title="Real-time WebSocket + 3-second multi-desk sync"
            >
              {wsConnected ? <Wifi className="h-3 w-3" /> : <WifiOff className="h-3 w-3" />}
              {wsConnected ? "WS Sync" : "3s Poll"}
            </span>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Unified real-time feed of gate-passed alerts across all 8 live desks (Live Alerts, Gamma-Flip, Midday Butterfly, Wall-Break, Last 30 Mins, Post-MOC 14:51, Crowded-Flow Fade, Last 5 Mins d-Quote).
            {data && data.spot > 0 && (
              <span className="ml-2 font-mono-num text-slate-300">
                SPX {data.spot.toFixed(2)} · GEX {fmtGex(data.net_gex)} · VIX {data.vix.toFixed(1)}/{data.vix1d.toFixed(1)}
              </span>
            )}
          </p>
        </div>

        {/* Right Controls: Ticker + Sound + Push + Refresh */}
        <div className="flex flex-wrap items-center gap-2">
          <div
            role="group"
            aria-label="Ticker Filter"
            className="inline-flex rounded-md border border-slate-700/80 bg-[#0b111b] p-0.5 text-[11px]"
          >
            {(["ALL", "SPX", "SPY"] as const).map((tk) => (
              <button
                key={tk}
                type="button"
                onClick={() => setTickerFilter(tk)}
                className={`rounded px-2.5 py-1 font-semibold transition-colors ${
                  tickerFilter === tk
                    ? "bg-sky-500/20 text-sky-300"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {tk}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={toggleSound}
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-[11px] font-semibold transition-colors ${
              soundEnabled
                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                : "border-slate-700 bg-[#0b111b] text-slate-400 hover:text-slate-200"
            }`}
            title="Play chime whenever a new gate-passed alert fires"
          >
            {soundEnabled ? <Volume2 className="h-3.5 w-3.5" /> : <VolumeX className="h-3.5 w-3.5" />}
            {soundEnabled ? "Chime ON" : "Muted"}
          </button>

          <button
            type="button"
            onClick={() => void togglePush()}
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-[11px] font-semibold transition-colors ${
              pushEnabled
                ? "border-sky-500/40 bg-sky-500/10 text-sky-300"
                : "border-slate-700 bg-[#0b111b] text-slate-400 hover:text-slate-200"
            }`}
            title="Enable browser desktop notifications for new alerts"
          >
            {pushEnabled ? <Bell className="h-3.5 w-3.5" /> : <BellOff className="h-3.5 w-3.5" />}
            {pushEnabled ? "Push ON" : "Push OFF"}
          </button>

          <button
            type="button"
            onClick={() => void fetchConsolidated()}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-slate-300 hover:border-sky-500/40 hover:text-white transition-colors"
            title="Refresh consolidated feed"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          Unable to sync consolidated alerts ({error}). Retrying automatically…
        </div>
      )}

      {/* 8-Desk Readiness Strip */}
      <section aria-label="8-Desk Readiness Strip">
        <div className="mb-1.5 flex items-center justify-between">
          <h2 className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
            8-Desk Readiness Radar{" "}
            <span className="font-normal normal-case text-slate-500">
              (click a desk to filter feed · ↗ opens full desk)
            </span>
          </h2>
          {strategyFilter !== "ALL" && (
            <button
              type="button"
              onClick={() => setStrategyFilter("ALL")}
              className="text-[11px] font-semibold text-sky-400 hover:text-sky-300"
            >
              Clear Filter ×
            </button>
          )}
        </div>

        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4 2xl:grid-cols-8">
          {(data?.desks ?? []).map((desk) => {
            const meta = STRATEGY_META[desk.strategy_id];
            const Icon = meta.Icon;
            const isSelected = strategyFilter === desk.strategy_id;
            return (
              <div
                key={desk.strategy_id}
                data-testid={`desk-card-${desk.strategy_id}`}
                onClick={() => handleDeskPillClick(desk)}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    handleDeskPillClick(desk);
                  }
                }}
                className={`group cursor-pointer rounded-lg border p-2.5 transition-all ${
                  isSelected
                    ? "border-sky-500/70 bg-sky-500/10 ring-1 ring-sky-500/30"
                    : "border-slate-800 bg-[#0b111b] hover:border-slate-700"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <Icon className="h-3.5 w-3.5 shrink-0 text-slate-300" />
                    <span className="truncate text-xs font-bold text-white">{desk.label}</span>
                  </div>
                  <Link
                    href={desk.href}
                    target="_blank"
                    rel="noopener noreferrer"
                    onClick={(e) => e.stopPropagation()}
                    className="shrink-0 rounded p-0.5 text-slate-500 hover:bg-slate-800 hover:text-sky-300 transition-colors"
                    title={`Open ${desk.label} desk in new tab`}
                    aria-label={`Open ${desk.label} desk`}
                  >
                    <ExternalLink className="h-3.5 w-3.5" />
                  </Link>
                </div>

                <div className="mt-1.5 flex items-center justify-between gap-1.5">
                  <span
                    className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-bold tracking-wide ${deskStatePillClass(
                      desk.status
                    )}`}
                  >
                    {desk.status_text}
                  </span>
                  <span className="font-mono-num text-[10px] text-slate-500">{desk.window_label}</span>
                </div>

                <div className="mt-1.5 flex items-center justify-between gap-2 text-[11px] text-slate-400">
                  <span className="truncate">{desk.detail}</span>
                  {desk.fired_count > 0 && (
                    <span className="shrink-0 font-mono-num rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300">
                      {desk.fired_count}
                    </span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {/* Daily Summary KPI Strip */}
      <section className="grid grid-cols-2 gap-2.5 md:grid-cols-4">
        <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
            Fired Today ({data?.session_date ?? "--"})
          </div>
          <div className="mt-1 font-mono-num text-xl font-bold text-white">
            {summary?.total_fired ?? 0}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
            Active / Open
          </div>
          <div
            className={`mt-1 font-mono-num text-xl font-bold ${
              (summary?.active_count ?? 0) > 0 ? "text-emerald-400" : "text-slate-300"
            }`}
          >
            {summary?.active_count ?? 0}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
            Closed / Settled
          </div>
          <div className="mt-1 font-mono-num text-xl font-bold text-slate-200">
            {summary?.closed_count ?? 0}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
            Realized / Settled P&amp;L
          </div>
          <div
            className={`mt-1 font-mono-num text-xl font-bold ${
              (summary?.realized_or_settled_pnl ?? 0) > 0
                ? "text-emerald-400"
                : (summary?.realized_or_settled_pnl ?? 0) < 0
                  ? "text-rose-400"
                  : "text-slate-300"
            }`}
          >
            {fmtPnl(summary?.realized_or_settled_pnl ?? 0)}
          </div>
        </div>
      </section>

      {/* Active / Open Action Cards (Pinned Top) */}
      {activeAlerts.length > 0 && (
        <section aria-label="Active Execution Cards" className="space-y-2.5">
          <div className="flex items-center justify-between">
            <h2 className="text-xs font-bold uppercase tracking-wider text-emerald-300 flex items-center gap-1.5">
              <span className="h-2 w-2 rounded-full bg-emerald-400 animate-pulse" />
              Active / Open Gate-Passed Alerts ({activeAlerts.length})
            </h2>
          </div>

          <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
            {activeAlerts.map((alert) => {
              const meta = STRATEGY_META[alert.strategy_id];
              const isNew = Boolean(freshUids[alert.uid]);
              const legsOpen = Boolean(expandedLegs[alert.uid]);
              return (
                <div
                  key={alert.uid}
                  data-testid={`active-card-${alert.uid}`}
                  className={`rounded-lg border border-slate-800 border-l-4 ${meta.accentBorder} bg-[#0b111b] p-4 shadow-sm ${
                    isNew ? "ring-1 ring-emerald-400/60" : ""
                  }`}
                >
                  {/* Card Top Metadata Row */}
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span
                        className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider ${meta.badgeCls}`}
                      >
                        {alert.strategy_label}
                      </span>
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono-num text-[10px] font-bold text-white">
                        {alert.ticker}
                      </span>
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${directionBadgeClass(
                          alert.direction
                        )}`}
                      >
                        {alert.direction}
                      </span>
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${statusBadgeClass(
                          alert.status
                        )}`}
                      >
                        {alert.status}
                      </span>
                      <AlpacaAlertBadge alert={alert} execSnap={alpacaExecSnap} />
                      {isNew && (
                        <span className="rounded-full bg-emerald-500 px-1.5 py-0.5 text-[9px] font-extrabold text-slate-950 animate-pulse">
                          NEW
                        </span>
                      )}
                    </div>
                    <span className="font-mono-num text-xs text-slate-400">
                      {alert.triggered_time_cst}
                    </span>
                  </div>

                  {/* Card Headline */}
                  <div className="mt-2.5">
                    <div className="text-sm font-bold text-white">{alert.headline}</div>
                    <div className="text-xs text-slate-400">{alert.structure_label}</div>
                  </div>

                  {/* 4 Key Execution Metrics */}
                  <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[10px] uppercase text-slate-500">Entry / Limit</div>
                      <div className="mt-0.5 font-mono-num text-xs font-bold text-white">
                        {alert.entry_price_label}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[10px] uppercase text-slate-500">Max Risk</div>
                      <div className="mt-0.5 font-mono-num text-xs font-bold text-amber-300">
                        {alert.max_risk_label}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[10px] uppercase text-slate-500">Exit / Monitor</div>
                      <div className="mt-0.5 text-[11px] font-semibold text-slate-200">
                        {alert.status_detail}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[10px] uppercase text-slate-500">Live MTM / Mark</div>
                      <div
                        className={`mt-0.5 font-mono-num text-xs font-bold ${
                          alert.live_pnl === null
                            ? "text-slate-400"
                            : alert.live_pnl >= 0
                              ? "text-emerald-400"
                              : "text-rose-400"
                        }`}
                      >
                        {alert.live_pnl !== null
                          ? `${fmtPnl(alert.live_pnl)}${
                              alert.live_pnl_pct !== null ? ` (${alert.live_pnl_pct > 0 ? "+" : ""}${alert.live_pnl_pct.toFixed(1)}%)` : ""
                            }`
                          : alert.exit_price_label ?? "Hold to Settle"}
                      </div>
                    </div>
                  </div>

                  {/* Context Tags */}
                  {alert.context_tags.length > 0 && (
                    <div className="mt-2.5 flex flex-wrap gap-1.5">
                      {alert.context_tags.map((tag, i) => (
                        <span
                          key={`${alert.uid}-tag-${i}`}
                          className="rounded border border-slate-800 bg-[#070b11] px-2 py-0.5 font-mono-num text-[10px] text-slate-400"
                        >
                          {tag}
                        </span>
                      ))}
                    </div>
                  )}

                  {/* Card Action Buttons */}
                  <div className="mt-3 flex flex-wrap items-center gap-2 pt-2.5 border-t border-slate-800/80">
                    <button
                      type="button"
                      onClick={() => void copyTicket(alert)}
                      className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/15 px-2.5 py-1.5 text-xs font-semibold text-sky-200 hover:bg-sky-500/25 transition-colors"
                    >
                      {copiedUid === alert.uid ? (
                        <>
                          <Check className="h-3.5 w-3.5 text-emerald-400" />
                          Copied
                        </>
                      ) : (
                        <>
                          <Copy className="h-3.5 w-3.5" />
                          Copy Ticket
                        </>
                      )}
                    </button>

                    <button
                      type="button"
                      onClick={() => toggleLegs(alert.uid)}
                      className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 text-xs font-semibold text-slate-200 hover:border-slate-600 transition-colors"
                    >
                      <ListChecks className="h-3.5 w-3.5 text-emerald-400" />
                      Robinhood Legs ({alert.legs.length})
                      {legsOpen ? (
                        <ChevronUp className="h-3.5 w-3.5 text-slate-400" />
                      ) : (
                        <ChevronDown className="h-3.5 w-3.5 text-slate-400" />
                      )}
                    </button>

                    <Link
                      href={alert.strategy_href}
                      target="_blank"
                      rel="noopener noreferrer"
                      title={`Open ${alert.strategy_label} desk in new tab`}
                      className="ml-auto inline-flex items-center gap-1 text-xs font-semibold text-slate-400 hover:text-sky-300 transition-colors"
                    >
                      Open Desk
                      <ExternalLink className="h-3.5 w-3.5" />
                    </Link>
                  </div>

                  {legsOpen && <RobinhoodLegChecklist alert={alert} />}
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* Unified Compact Blotter Table */}
      <section className="rounded-lg border border-slate-800 bg-[#0b111b] overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-3">
          <div className="flex flex-wrap items-center gap-1.5">
            <h2 className="mr-2 text-xs font-bold uppercase tracking-wider text-white">
              Unified Alert Blotter
            </h2>
            <button
              type="button"
              onClick={() => setStrategyFilter("ALL")}
              className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
                strategyFilter === "ALL"
                  ? "border-sky-500/50 bg-sky-500/20 text-sky-200"
                  : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
              }`}
            >
              All ({allAlerts.length})
            </button>
            {(Object.keys(STRATEGY_META) as ConsolidatedStrategyId[]).map((sid) => {
              const cnt = summary?.by_strategy?.[sid] ?? 0;
              return (
                <button
                  key={sid}
                  type="button"
                  onClick={() => setStrategyFilter((cur) => (cur === sid ? "ALL" : sid))}
                  className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
                    strategyFilter === sid
                      ? STRATEGY_META[sid].badgeCls
                      : "border-slate-800 bg-[#070b11] text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {STRATEGY_META[sid].shortLabel} ({cnt})
                </button>
              );
            })}
          </div>

          <div className="inline-flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
            {(["ALL", "ACTIVE", "CLOSED"] as const).map((st) => (
              <button
                key={st}
                type="button"
                onClick={() => setStatusFilter(st)}
                className={`rounded px-2 py-0.5 font-semibold transition-colors ${
                  statusFilter === st
                    ? "bg-slate-700/80 text-white"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {st === "ALL" ? "All Status" : st === "ACTIVE" ? "Active" : "Closed"}
              </button>
            ))}
          </div>
        </div>

        {loading && !data ? (
          <div className="p-8 text-center text-xs text-slate-400">
            Loading consolidated live alerts…
          </div>
        ) : filteredAlerts.length === 0 ? (
          <div className="p-10 text-center">
            <BellRing className="mx-auto h-7 w-7 text-slate-600" />
            <p className="mt-2 text-sm font-semibold text-slate-300">
              No gate-passed alerts fired yet
              {strategyFilter !== "ALL" ? ` for ${STRATEGY_META[strategyFilter].shortLabel}` : " today"}
            </p>
            <p className="mt-1 text-xs text-slate-500 max-w-md mx-auto">
              Only alerts that pass every structural gate at their own strategy desk appear here. Keep this tab open to receive instant visual &amp; audio notifications across all 5 desks.
            </p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="border-b border-slate-800 bg-[#070b11] text-[10px] font-bold uppercase tracking-wider text-slate-500">
                  <th className="px-3 py-2.5">Time CST</th>
                  <th className="px-3 py-2.5">Strategy</th>
                  <th className="px-3 py-2.5">Ticker</th>
                  <th className="px-3 py-2.5">Structure &amp; Ticket</th>
                  <th className="px-3 py-2.5">Entry / Side</th>
                  <th className="px-3 py-2.5">Risk / Exit</th>
                  <th className="px-3 py-2.5">Status</th>
                  <th className="px-3 py-2.5 text-right">P&amp;L</th>
                  <th className="px-3 py-2.5 text-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                {filteredAlerts.map((alert) => {
                  const meta = STRATEGY_META[alert.strategy_id];
                  const legsOpen = Boolean(expandedLegs[`row:${alert.uid}`]);
                  return (
                    <Fragment key={alert.uid}>
                      <tr className="border-b border-slate-800/70 hover:bg-slate-800/30 transition-colors">
                        <td className="px-3 py-2.5 font-mono-num whitespace-nowrap text-slate-300">
                          {alert.triggered_time_cst}
                        </td>
                        <td className="px-3 py-2.5 whitespace-nowrap">
                          <span
                            className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-bold ${meta.badgeCls}`}
                          >
                            {meta.shortLabel}
                          </span>
                        </td>
                        <td className="px-3 py-2.5 font-mono-num font-bold text-white whitespace-nowrap">
                          {alert.ticker}
                        </td>
                        <td className="px-3 py-2.5">
                          <div className="font-semibold text-white">{alert.headline}</div>
                          <div className="text-[11px] text-slate-400">{alert.structure_label}</div>
                        </td>
                        <td className="px-3 py-2.5 font-mono-num whitespace-nowrap text-slate-200">
                          <div>{alert.entry_price_label}</div>
                          <span className="text-[10px] text-slate-500">{alert.order_side}</span>
                        </td>
                        <td className="px-3 py-2.5">
                          <div className="font-mono-num text-amber-300/90">{alert.max_risk_label}</div>
                          <div className="text-[11px] text-slate-400">{alert.exit_rule_label}</div>
                        </td>
                        <td className="px-3 py-2.5 whitespace-nowrap">
                          <div className="flex flex-wrap items-center gap-1">
                            <span
                              className={`inline-flex rounded border px-1.5 py-0.5 text-[10px] font-bold ${statusBadgeClass(
                                alert.status
                              )}`}
                            >
                              {alert.status}
                            </span>
                            <AlpacaAlertBadge alert={alert} execSnap={alpacaExecSnap} />
                          </div>
                          <div className="mt-0.5 text-[10px] text-slate-400">{alert.status_detail}</div>
                        </td>
                        <td
                          className={`px-3 py-2.5 text-right font-mono-num font-bold whitespace-nowrap ${
                            alert.live_pnl === null
                              ? "text-slate-500"
                              : alert.live_pnl >= 0
                                ? "text-emerald-400"
                                : "text-rose-400"
                          }`}
                        >
                          {fmtPnl(alert.live_pnl)}
                          {alert.live_pnl_pct !== null && (
                            <div className="text-[10px] font-normal">
                              {alert.live_pnl_pct > 0 ? "+" : ""}
                              {alert.live_pnl_pct.toFixed(1)}%
                            </div>
                          )}
                        </td>
                        <td className="px-3 py-2.5 text-right whitespace-nowrap">
                          <div className="inline-flex items-center gap-1">
                            <button
                              type="button"
                              onClick={() => void copyTicket(alert)}
                              className="rounded border border-slate-700 bg-[#070b11] p-1 text-slate-300 hover:border-sky-500/40 hover:text-sky-300"
                              title="Copy order ticket"
                              aria-label={`Copy ticket for ${alert.headline}`}
                            >
                              {copiedUid === alert.uid ? (
                                <Check className="h-3.5 w-3.5 text-emerald-400" />
                              ) : (
                                <Copy className="h-3.5 w-3.5" />
                              )}
                            </button>
                            <button
                              type="button"
                              onClick={() => toggleLegs(`row:${alert.uid}`)}
                              className="rounded border border-slate-700 bg-[#070b11] px-1.5 py-1 text-[10px] font-semibold text-slate-300 hover:border-emerald-500/40 hover:text-emerald-300"
                              title="Toggle Robinhood leg checklist"
                            >
                              Legs ({alert.legs.length})
                            </button>
                            <Link
                              href={alert.strategy_href}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="rounded border border-slate-700 bg-[#070b11] p-1 text-slate-400 hover:border-sky-500/40 hover:text-sky-300"
                              title={`Open ${alert.strategy_label} in new tab`}
                              aria-label={`Open ${alert.strategy_label}`}
                            >
                              <ExternalLink className="h-3.5 w-3.5" />
                            </Link>
                          </div>
                        </td>
                      </tr>
                      {legsOpen && (
                        <tr className="bg-[#070b11]">
                          <td colSpan={9} className="px-4 pb-3 pt-1">
                            <RobinhoodLegChecklist alert={alert} />
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
