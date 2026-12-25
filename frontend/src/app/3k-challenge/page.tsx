"use client";

import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Bell,
  BellOff,
  BellRing,
  Check,
  Copy,
  ExternalLink,
  FastForward,
  ListChecks,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  TrendingUp,
  Trophy,
  Volume2,
  VolumeX,
  Wifi,
  WifiOff,
} from "lucide-react";
import { SessionTimeBar } from "@/components/SessionTimeBar";
import { GmailRoutingToggle } from "@/components/GmailRoutingToggle";
import {
  THREE_K_BALANCE_STORAGE_KEY,
  THREE_K_CHIME_STORAGE_KEY,
  THREE_K_CHRONO_STRATEGIES,
  THREE_K_DESK_META,
  THREE_K_MAX_CONCURRENT,
  THREE_K_MAX_DEPLOYED_USD,
  THREE_K_RANKED_STRATEGIES,
  THREE_K_STARTING_CAPITAL,
  isThreeKLiveAlert,
  isThreeKStrategyId,
  parseMaxRiskUsd,
  playThreeKChime,
  type ThreeKStrategyId,
} from "@/lib/threeKChallenge";
import type {
  ConsolidatedAlertItem,
  ConsolidatedDeskState,
  ConsolidatedDeskStatus,
  ConsolidatedLiveAlertsResponse,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const PUSH_PREF_KEY = "zero_dte_3k_challenge_push_v1";
const NEW_BADGE_MS = 60_000;

interface ChallengeMilestone {
  amount: number;
  label: string;
  unlock: string;
}

const CHALLENGE_MILESTONES: ChallengeMilestone[] = [
  { amount: 3000, label: "$3k Start", unlock: "1 ct · Rank 1–5 Only" },
  { amount: 5000, label: "$5k Buffer", unlock: "Midday Fly lockout drops 3.46% → 0.07%" },
  { amount: 6000, label: "$6k Scale", unlock: "2-ct scaling unlocked on Rank #1–#3" },
  { amount: 10000, label: "$10k Unlock", unlock: "Iron Condor & Midday Diagonal SF-2b unlocked" },
];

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

function fmtUsdWhole(val: number): string {
  return `$${Math.round(val).toLocaleString("en-US")}`;
}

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
      return "border-rose-500/45 bg-rose-500/15 text-rose-300";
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
    <div className="mt-3 rounded-md border border-slate-700/80 bg-[#060a10] p-3 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-800/80">
        <div className="flex items-center gap-2 font-semibold text-slate-200">
          <ListChecks className="h-3.5 w-3.5 text-amber-400" />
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
                <tr
                  key={`${alert.uid}-leg-${idx}`}
                  className="border-b border-slate-800/40 last:border-b-0"
                >
                  <td className="py-1.5 pr-3 font-mono-num text-slate-500">{idx + 1}</td>
                  <td className="py-1.5 pr-3">
                    <span
                      className={`inline-block rounded px-1.5 py-0.5 text-[10px] font-bold tracking-wider ${
                        leg.action === "BUY"
                          ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                          : "bg-rose-500/15 text-rose-300 border border-rose-500/30"
                      }`}
                    >
                      {leg.action === "BUY" ? "Buy" : "Sell"}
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
            ? `Tap Select in Robinhood ${alert.ticker} 0DTE chain to submit all ${alert.legs.length} legs as ONE combined ${alert.order_side} order (1 ct).`
            : `Single-leg ${alert.ticker} 0DTE order — submit as a Limit ${alert.order_side} order (1 ct).`}
        </span>
        {alert.ticker === "SPX" && (
          <span className="text-emerald-400/90">
            SPX cash-settled · exempt from Robinhood 3:30 PM ET auto-closeout
          </span>
        )}
      </div>
    </div>
  );
}

export default function ThreeKChallengeLivePage() {
  const [data, setData] = useState<ConsolidatedLiveAlertsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [wsConnected, setWsConnected] = useState(false);

  // Editable $3,000 challenge balance persisted in localStorage
  const [balance, setBalance] = useState<number>(THREE_K_STARTING_CAPITAL);
  const [balanceInput, setBalanceInput] = useState<string>(String(THREE_K_STARTING_CAPITAL));

  // Rank 1-5 exclusive chime & browser push prefs
  const [chimeEnabled, setChimeEnabled] = useState<boolean>(true);
  const [pushEnabled, setPushEnabled] = useState<boolean>(false);

  // UI filters & row state
  const [rankFilter, setRankFilter] = useState<ThreeKStrategyId | "ALL">("ALL");
  const [statusFilter, setStatusFilter] = useState<"ALL" | "ACTIVE" | "CLOSED">("ALL");
  const [copiedUid, setCopiedUid] = useState<string | null>(null);
  const [expandedLegs, setExpandedLegs] = useState<Record<string, boolean>>({});
  const [freshUids, setFreshUids] = useState<Record<string, number>>({});

  const hydratedRef = useRef(false);
  const seenUidsRef = useRef<Set<string>>(new Set());
  const chimeRef = useRef(chimeEnabled);
  const pushRef = useRef(pushEnabled);

  useEffect(() => {
    chimeRef.current = chimeEnabled;
  }, [chimeEnabled]);

  useEffect(() => {
    pushRef.current = pushEnabled;
  }, [pushEnabled]);

  // Restore persisted balance & audio/push prefs
  useEffect(() => {
    try {
      const savedBal = window.localStorage.getItem(THREE_K_BALANCE_STORAGE_KEY);
      if (savedBal) {
        const parsed = Number(savedBal);
        if (Number.isFinite(parsed) && parsed >= 0) {
          setBalance(parsed);
          setBalanceInput(String(parsed));
        }
      }
      const savedChime = window.localStorage.getItem(THREE_K_CHIME_STORAGE_KEY);
      if (savedChime === "false") setChimeEnabled(false);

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

  const commitBalance = useCallback((nextVal: number) => {
    const safe = Number.isFinite(nextVal) ? Math.max(0, Math.round(nextVal)) : THREE_K_STARTING_CAPITAL;
    setBalance(safe);
    setBalanceInput(String(safe));
    try {
      window.localStorage.setItem(THREE_K_BALANCE_STORAGE_KEY, String(safe));
    } catch {
      // Ignore storage errors
    }
  }, []);

  const handleToggleChime = () => {
    const next = !chimeEnabled;
    setChimeEnabled(next);
    try {
      window.localStorage.setItem(THREE_K_CHIME_STORAGE_KEY, String(next));
    } catch {
      // Ignore storage errors
    }
    if (next) playThreeKChime();
  };

  const handleTogglePush = async () => {
    if (typeof Notification === "undefined") return;
    if (pushEnabled) {
      setPushEnabled(false);
      try {
        window.localStorage.setItem(PUSH_PREF_KEY, "false");
      } catch {
        // Ignore
      }
      return;
    }
    const perm =
      Notification.permission === "granted"
        ? "granted"
        : await Notification.requestPermission();
    if (perm === "granted") {
      setPushEnabled(true);
      try {
        window.localStorage.setItem(PUSH_PREF_KEY, "true");
      } catch {
        // Ignore
      }
    }
  };

  const fetchChallenge = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/consolidated-live-alerts?ticker=SPX`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const payload = (await res.json()) as ConsolidatedLiveAlertsResponse;
      setData(payload);
      setError(null);

      // Strictly track ONLY Rank 1-5 alerts (and BONUS 14:45 ONLY for LONG_STRANGLE_ME)
      const rankAlerts = payload.alerts.filter(isThreeKLiveAlert);
      const incomingUids = rankAlerts.map((a) => a.uid);

      if (!hydratedRef.current) {
        seenUidsRef.current = new Set(incomingUids);
        hydratedRef.current = true;
      } else {
        const brandNew = rankAlerts.filter((a) => !seenUidsRef.current.has(a.uid));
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
          if (chimeRef.current) {
            playThreeKChime();
          }
          if (
            pushRef.current &&
            typeof Notification !== "undefined" &&
            Notification.permission === "granted"
          ) {
            brandNew.forEach((a) => {
              if (!isThreeKStrategyId(a.strategy_id)) return;
              const meta = THREE_K_DESK_META[a.strategy_id];
              try {
                new Notification(`3K Challenge #${meta.rank} ${meta.shortLabel} — ${a.ticker}`, {
                  body: `${a.headline} · ${a.entry_price_label} · Risk ${a.max_risk_label}`,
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
      setError(err instanceof Error ? err.message : "Failed to load 3K Challenge live feed");
    } finally {
      setLoading(false);
    }
  }, []);

  // Poll every 3s + WebSocket instant trigger
  useEffect(() => {
    void fetchChallenge();
    const timer = window.setInterval(() => void fetchChallenge(), 3000);
    return () => window.clearInterval(timer);
  }, [fetchChallenge]);

  useEffect(() => {
    if (typeof WebSocket === "undefined") return;
    let ws: WebSocket | null = null;
    let closed = false;
    let reconnectTimer: number | null = null;

    const connect = () => {
      if (closed) return;
      try {
        ws = new WebSocket(resolveLiveAlertsWsUrl());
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
              void fetchChallenge();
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
        ws.onerror = () => ws?.close();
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
  }, [fetchChallenge]);

  // Expire 60s NEW badges
  useEffect(() => {
    if (Object.keys(freshUids).length === 0) return;
    const timer = window.setInterval(() => {
      const now = Date.now();
      setFreshUids((prev) => {
        const next: Record<string, number> = {};
        let changed = false;
        for (const [k, exp] of Object.entries(prev)) {
          if (exp > now) next[k] = exp;
          else changed = true;
        }
        return changed ? next : prev;
      });
    }, 3000);
    return () => window.clearInterval(timer);
  }, [freshUids]);

  // Strict Rank 1-5 alerts & desks
  const rankAlerts = useMemo(
    () => (data?.alerts ?? []).filter(isThreeKLiveAlert),
    [data]
  );

  const deskById = useMemo(() => {
    const map = new Map<ThreeKStrategyId, ConsolidatedDeskStatus>();
    for (const d of data?.desks ?? []) {
      if (isThreeKStrategyId(d.strategy_id)) {
        map.set(d.strategy_id, d);
      }
    }
    return map;
  }, [data]);

  const activeAlerts = useMemo(
    () => rankAlerts.filter((a) => a.status === "OPEN" || a.status === "ACTIVE"),
    [rankAlerts]
  );
  const closedAlerts = useMemo(
    () => rankAlerts.filter((a) => a.status === "CLOSED" || a.status === "SETTLED"),
    [rankAlerts]
  );

  const deployedUsd = useMemo(
    () => activeAlerts.reduce((sum, a) => sum + parseMaxRiskUsd(a.max_risk_label), 0),
    [activeAlerts]
  );
  const remainingUsd = Math.max(0, balance - deployedUsd);
  const deployedPct = balance > 0 ? Math.min(100, (deployedUsd / balance) * 100) : 0;
  const maxAllowedPct = balance > 0 ? Math.min(100, (THREE_K_MAX_DEPLOYED_USD / balance) * 100) : 60;

  const isOverRiskCap = deployedUsd > THREE_K_MAX_DEPLOYED_USD;
  const isOverConcurrentCap = activeAlerts.length > THREE_K_MAX_CONCURRENT;
  const isGuardrailTripped = isOverRiskCap || isOverConcurrentCap;

  const sessionRealizedPnl = useMemo(
    () =>
      closedAlerts.reduce((sum, a) => sum + (a.live_pnl ?? 0), 0),
    [closedAlerts]
  );
  const sessionUnrealizedPnl = useMemo(
    () =>
      activeAlerts.reduce((sum, a) => sum + (a.live_pnl ?? 0), 0),
    [activeAlerts]
  );

  // Filtered alerts for the feed
  const filteredAlerts = useMemo(() => {
    return rankAlerts.filter((a) => {
      if (rankFilter !== "ALL" && a.strategy_id !== rankFilter) return false;
      if (statusFilter === "ACTIVE" && a.status !== "OPEN" && a.status !== "ACTIVE") return false;
      if (statusFilter === "CLOSED" && a.status !== "CLOSED" && a.status !== "SETTLED") return false;
      return true;
    });
  }, [rankAlerts, rankFilter, statusFilter]);

  // Scaling Milestone progress ($3,000 -> $10,000)
  const challengeProgressPct = useMemo(() => {
    const min = 3000;
    const max = 10000;
    return Math.max(0, Math.min(100, ((balance - min) / (max - min)) * 100));
  }, [balance]);

  const nextMilestone = useMemo(
    () => CHALLENGE_MILESTONES.find((m) => balance < m.amount) ?? null,
    [balance]
  );

  const handleCopyTicket = async (alert: ConsolidatedAlertItem) => {
    try {
      await navigator.clipboard.writeText(alert.order_ticket_text);
      setCopiedUid(alert.uid);
      window.setTimeout(() => {
        setCopiedUid((prev) => (prev === alert.uid ? null : prev));
      }, 2200);
    } catch {
      // Ignore clipboard restrictions
    }
  };

  return (
    <div className="space-y-4">
      <SessionTimeBar
        currentTimestamp={data?.timestamp ?? null}
        currentTimeCst={data?.time_cst ?? "—"}
        alerts={[]}
      />

      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Trophy className="h-5 w-5 text-amber-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              3K Challenge — Top 5 Live Command Desk
            </h1>
            <span className="rounded border border-amber-500/45 bg-amber-500/15 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-amber-200">
              Rank #1–#5 Only · 1 ct · All KS-Protected
            </span>
            <span
              className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                wsConnected
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                  : "border-slate-700 bg-slate-800/70 text-slate-400"
              }`}
            >
              {wsConnected ? <Wifi className="h-3 w-3" /> : <WifiOff className="h-3 w-3" />}
              {wsConnected ? "WS Live" : "3s Poll"}
            </span>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Strictly filtered to your 5 audited $3,000 desks (Vertical Desk, Midday Butterfly,
            Wall-Break Debit, Month-End Strangle 14:45 Bonus ONLY, and Gamma-Flip Cross). All other
            11 desks &amp; 10:30 ME Primary are muted here.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={handleToggleChime}
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-semibold transition-colors ${
              chimeEnabled
                ? "border-amber-500/45 bg-amber-500/15 text-amber-200 hover:bg-amber-500/25"
                : "border-slate-700 bg-[#0b111b] text-slate-400 hover:text-slate-200"
            }`}
            title="Play exclusive 3-note chime ONLY when a Rank 1–5 alert fires"
          >
            {chimeEnabled ? <Volume2 className="h-3.5 w-3.5" /> : <VolumeX className="h-3.5 w-3.5" />}
            Top-5 Chime {chimeEnabled ? "ON" : "OFF"}
          </button>

          <button
            type="button"
            onClick={() => void handleTogglePush()}
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-semibold transition-colors ${
              pushEnabled
                ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                : "border-slate-700 bg-[#0b111b] text-slate-400 hover:text-slate-200"
            }`}
            title="Desktop browser notifications for Rank 1–5 alerts only"
          >
            {pushEnabled ? <Bell className="h-3.5 w-3.5" /> : <BellOff className="h-3.5 w-3.5" />}
            Push
          </button>

          <button
            type="button"
            onClick={() => void fetchChallenge()}
            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-xs font-semibold text-slate-200 hover:border-amber-500/40 hover:text-white transition-colors"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Sync
          </button>

          <Link
            href="/simulated-3k-challenge"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-xs font-semibold text-slate-200 hover:border-amber-500/50 hover:text-white transition-colors"
          >
            <FastForward className="h-3.5 w-3.5 text-sky-400" />
            Simulated
          </Link>

          <Link
            href="/historical-3k-challenge"
            className="inline-flex items-center gap-1.5 rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-1.5 text-xs font-semibold text-amber-200 hover:bg-amber-500/20 transition-colors"
          >
            <TrendingUp className="h-3.5 w-3.5" />
            Historical
          </Link>
        </div>
      </div>

      {/* Live Gmail Alert Routing Bar (3K Challenge Only / All Desks / Off + Test Email) */}
      <GmailRoutingToggle variant="full" />

      {/* Live Tape Strip */}
      {data && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2 text-xs">
          <div className="flex flex-wrap items-center gap-4">
            <span className="text-slate-400">
              Session <strong className="font-mono-num text-white">{data.session_date}</strong>
            </span>
            <span className="text-slate-400">
              CST <strong className="font-mono-num text-white">{data.time_cst}</strong>
            </span>
            <span className="text-slate-400">
              SPX{" "}
              <strong className="font-mono-num text-white">
                {data.spot > 0 ? data.spot.toFixed(2) : "—"}
              </strong>
            </span>
            <span className="text-slate-400">
              Net GEX{" "}
              <strong
                className={`font-mono-num ${
                  data.net_gex >= 0 ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {fmtGex(data.net_gex)}
              </strong>
            </span>
            <span className="text-slate-400">
              VIX <strong className="font-mono-num text-amber-200">{data.vix.toFixed(2)}</strong>
            </span>
            <span className="text-slate-400">
              VIX1D{" "}
              <strong className="font-mono-num text-sky-300">{data.vix1d.toFixed(2)}</strong>
            </span>
          </div>
          <div className="flex items-center gap-3 text-[11px]">
            <span className="text-slate-400">
              Top-5 Fired:{" "}
              <strong className="font-mono-num text-white">{rankAlerts.length}</strong>
            </span>
            <span className="text-slate-400">
              Open P&amp;L:{" "}
              <strong
                className={`font-mono-num ${
                  sessionUnrealizedPnl >= 0 ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {activeAlerts.length > 0 ? fmtPnl(sessionUnrealizedPnl) : "—"}
              </strong>
            </span>
            <span className="text-slate-400">
              Settled P&amp;L:{" "}
              <strong
                className={`font-mono-num ${
                  sessionRealizedPnl >= 0 ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {closedAlerts.length > 0 ? fmtPnl(sessionRealizedPnl) : "—"}
              </strong>
            </span>
          </div>
        </div>
      )}

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200">
          Failed to reach live alerts endpoint: {error}
        </div>
      )}

      {/* Cockpit Upgrade 1 & 3: Live $3,000 Capital Guardrail + $3k -> $5k -> $10k Scaling Milestones */}
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-12">
        {/* Live Capital & Exposure Guardrail */}
        <section
          className={`lg:col-span-7 rounded-lg border p-4 space-y-3 ${
            isGuardrailTripped
              ? "border-rose-500/60 bg-rose-950/20"
              : "border-amber-500/30 bg-[#0b111b]"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              {isGuardrailTripped ? (
                <ShieldAlert className="h-4 w-4 text-rose-400 animate-pulse" />
              ) : (
                <ShieldCheck className="h-4 w-4 text-emerald-400" />
              )}
              <h2 className="text-xs font-bold uppercase tracking-wider text-white">
                Live $3,000 Capital &amp; Exposure Guardrail
              </h2>
            </div>

            {/* Editable Account Balance */}
            <div className="flex items-center gap-1.5 text-xs">
              <label htmlFor="three-k-balance" className="text-slate-400 text-[11px]">
                Account Balance:
              </label>
              <div className="relative flex items-center">
                <span className="pointer-events-none absolute left-2 text-slate-400 font-mono-num">
                  $
                </span>
                <input
                  id="three-k-balance"
                  type="number"
                  min={0}
                  step={100}
                  value={balanceInput}
                  onChange={(e) => setBalanceInput(e.target.value)}
                  onBlur={() => commitBalance(Number(balanceInput))}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") commitBalance(Number(balanceInput));
                  }}
                  className="w-24 rounded border border-slate-700 bg-[#060a10] pl-5 pr-2 py-1 text-right font-mono-num text-xs font-bold text-white focus:border-amber-500/60 focus:outline-none"
                />
              </div>
              {balance !== THREE_K_STARTING_CAPITAL && (
                <button
                  type="button"
                  onClick={() => commitBalance(THREE_K_STARTING_CAPITAL)}
                  className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#060a10] px-1.5 py-1 text-[10px] text-slate-400 hover:text-white"
                  title="Reset balance to $3,000"
                >
                  <RotateCcw className="h-3 w-3" />
                  $3k
                </button>
              )}
            </div>
          </div>

          {/* KPI Trio */}
          <div className="grid grid-cols-3 gap-2.5 text-xs">
            <div className="rounded-md border border-slate-800 bg-[#060a10] p-2.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                Deployed Risk (Active)
              </div>
              <div
                className={`mt-1 font-mono-num text-base font-bold ${
                  isOverRiskCap
                    ? "text-rose-300"
                    : deployedUsd > 0
                    ? "text-amber-300"
                    : "text-emerald-300"
                }`}
              >
                {fmtUsdWhole(deployedUsd)}
              </div>
              <div className="text-[10px] text-slate-400">
                Cap {fmtUsdWhole(THREE_K_MAX_DEPLOYED_USD)} ({deployedPct.toFixed(0)}% of bal)
              </div>
            </div>

            <div className="rounded-md border border-slate-800 bg-[#060a10] p-2.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                Available Buying Power
              </div>
              <div className="mt-1 font-mono-num text-base font-bold text-white">
                {fmtUsdWhole(remainingUsd)}
              </div>
              <div className="text-[10px] text-slate-400">
                {balance >= THREE_K_STARTING_CAPITAL
                  ? `+${fmtUsdWhole(balance - THREE_K_STARTING_CAPITAL)} vs $3k start`
                  : `-${fmtUsdWhole(THREE_K_STARTING_CAPITAL - balance)} vs $3k start`}
              </div>
            </div>

            <div className="rounded-md border border-slate-800 bg-[#060a10] p-2.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                Concurrent Open Trades
              </div>
              <div
                className={`mt-1 font-mono-num text-base font-bold ${
                  isOverConcurrentCap ? "text-rose-300" : "text-white"
                }`}
              >
                {activeAlerts.length} / {THREE_K_MAX_CONCURRENT}
              </div>
              <div className="text-[10px] text-slate-400">
                Max {THREE_K_MAX_CONCURRENT} simultaneous slots
              </div>
            </div>
          </div>

          {/* Exposure Progress Bar with $1,800 safety cap tick */}
          <div className="space-y-1">
            <div className="relative h-2.5 w-full overflow-hidden rounded-full bg-slate-800/90">
              <div
                className={`h-full transition-all duration-300 ${
                  isOverRiskCap
                    ? "bg-rose-500"
                    : deployedUsd >= THREE_K_MAX_DEPLOYED_USD * 0.75
                    ? "bg-amber-400"
                    : "bg-emerald-500"
                }`}
                style={{ width: `${Math.min(100, deployedPct)}%` }}
              />
              {/* $1,800 safety cap line */}
              <div
                className="absolute top-0 bottom-0 w-0.5 bg-amber-200/80"
                style={{ left: `${maxAllowedPct}%` }}
                title={`$1,800 Safety Cap`}
              />
            </div>
            <div className="flex items-center justify-between text-[10px] text-slate-500">
              <span>$0 Deployed</span>
              <span className="text-amber-300/90">
                Guardrail Cap: {fmtUsdWhole(THREE_K_MAX_DEPLOYED_USD)} &amp; ≤{" "}
                {THREE_K_MAX_CONCURRENT} concurrent trades
              </span>
              <span>{fmtUsdWhole(balance)} Bal</span>
            </div>
          </div>

          {isGuardrailTripped && (
            <div className="flex items-start gap-2 rounded-md border border-rose-500/50 bg-rose-500/15 px-3 py-2 text-xs text-rose-200">
              <AlertTriangle className="h-4 w-4 shrink-0 text-rose-400 mt-0.5" />
              <div>
                <strong className="font-bold uppercase">Guardrail Warning — Pause New Entries:</strong>{" "}
                {isOverRiskCap &&
                  `Deployed risk (${fmtUsdWhole(deployedUsd)}) exceeds the ${fmtUsdWhole(
                    THREE_K_MAX_DEPLOYED_USD
                  )} safety cap. `}
                {isOverConcurrentCap &&
                  `Concurrent open trades (${activeAlerts.length}) exceed the ${THREE_K_MAX_CONCURRENT}-trade limit. `}
                Wait for an open position to close before taking another Rank 1–5 alert.
              </div>
            </div>
          )}
        </section>

        {/* Scaling Milestone Tracker ($3k -> $5k -> $6k -> $10k) */}
        <section className="lg:col-span-5 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 flex flex-col justify-between space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Trophy className="h-4 w-4 text-amber-400" />
              <h2 className="text-xs font-bold uppercase tracking-wider text-white">
                $3k → $5k → $10k Scaling Milestones
              </h2>
            </div>
            <span className="font-mono-num text-[11px] font-bold text-amber-300">
              {challengeProgressPct.toFixed(0)}% to $10k
            </span>
          </div>

          {/* Progress Bar */}
          <div className="space-y-2">
            <div className="h-2.5 w-full overflow-hidden rounded-full bg-slate-800/90">
              <div
                className="h-full bg-gradient-to-r from-amber-500 via-emerald-400 to-cyan-400 transition-all duration-300"
                style={{ width: `${challengeProgressPct}%` }}
              />
            </div>

            <div className="grid grid-cols-2 gap-2">
              {CHALLENGE_MILESTONES.map((m) => {
                const reached = balance >= m.amount;
                return (
                  <div
                    key={m.amount}
                    className={`rounded border px-2.5 py-1.5 text-[11px] ${
                      reached
                        ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
                        : "border-slate-800 bg-[#060a10] text-slate-400"
                    }`}
                  >
                    <div className="flex items-center justify-between font-bold">
                      <span>{m.label}</span>
                      <span className="text-[10px]">{reached ? "UNLOCKED" : "LOCKED"}</span>
                    </div>
                    <div className="mt-0.5 text-[10px] text-slate-400 leading-snug">
                      {m.unlock}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          <div className="rounded border border-slate-800/80 bg-[#060a10] px-2.5 py-1.5 text-[11px] text-slate-300">
            {nextMilestone ? (
              <>
                Next unlock:{" "}
                <strong className="text-amber-300">{nextMilestone.label}</strong> (
                <span className="font-mono-num text-white">
                  {fmtUsdWhole(nextMilestone.amount - balance)}
                </span>{" "}
                away) — {nextMilestone.unlock}
              </>
            ) : (
              <span className="text-emerald-300 font-semibold">
                All $10k Challenge milestones unlocked — full multi-contract &amp; high-margin desk
                suite available!
              </span>
            )}
          </div>
        </section>
      </div>

      {/* Cockpit Upgrade 2: 5-Desk Chronological Readiness & Kill-Switch Strip (08:55 -> 14:45 CST) */}
      <section className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h2 className="text-xs font-bold uppercase tracking-wider text-slate-300">
              Top-5 Desk Live Readiness &amp; Kill-Switch Strip (Chronological 08:55 → 14:45 CST)
            </h2>
          </div>
          <div className="flex items-center gap-1.5 text-[11px]">
            <button
              type="button"
              onClick={() => setRankFilter("ALL")}
              className={`rounded border px-2 py-0.5 font-semibold transition-colors ${
                rankFilter === "ALL"
                  ? "border-amber-500/50 bg-amber-500/20 text-amber-200"
                  : "border-slate-700 bg-[#0b111b] text-slate-400 hover:text-white"
              }`}
            >
              All Top 5 ({rankAlerts.length})
            </button>
            {THREE_K_RANKED_STRATEGIES.map((sid) => {
              const meta = THREE_K_DESK_META[sid];
              const cnt = rankAlerts.filter((a) => a.strategy_id === sid).length;
              return (
                <button
                  key={sid}
                  type="button"
                  onClick={() => setRankFilter((prev) => (prev === sid ? "ALL" : sid))}
                  className={`rounded border px-2 py-0.5 font-semibold transition-colors ${
                    rankFilter === sid
                      ? "border-amber-500/50 bg-amber-500/20 text-amber-200"
                      : "border-slate-800 bg-[#0b111b] text-slate-400 hover:text-slate-200"
                  }`}
                >
                  #{meta.rank} {meta.shortLabel}
                  {cnt > 0 ? ` (${cnt})` : ""}
                </button>
              );
            })}
          </div>
        </div>

        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-5">
          {THREE_K_CHRONO_STRATEGIES.map((sid) => {
            const meta = THREE_K_DESK_META[sid];
            const desk = deskById.get(sid);
            const state: ConsolidatedDeskState = desk?.status ?? "OFFLINE";
            const statusText = desk?.status_text ?? "OFFLINE";
            const isKillSwitch =
              state === "STAND_DOWN" &&
              (statusText.toUpperCase().includes("KILL") ||
                (desk?.detail ?? "").toUpperCase().includes("KILL SWITCH"));
            const deskRankAlerts = rankAlerts.filter((a) => a.strategy_id === sid);
            const isSelected = rankFilter === sid;

            return (
              <div
                key={sid}
                onClick={() => setRankFilter((prev) => (prev === sid ? "ALL" : sid))}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    setRankFilter((prev) => (prev === sid ? "ALL" : sid));
                  }
                }}
                className={`cursor-pointer rounded-lg border p-3 transition-all ${
                  isKillSwitch
                    ? "border-rose-500/60 bg-rose-950/20"
                    : isSelected
                    ? "border-amber-400/70 bg-amber-500/10"
                    : "border-slate-800/90 bg-[#0b111b] hover:border-slate-700"
                }`}
              >
                <div className="flex items-center justify-between gap-1.5">
                  <span
                    className={`inline-flex items-center rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wider ${meta.rankBadgeCls}`}
                  >
                    Rank #{meta.rank}
                  </span>
                  <span
                    className={`rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase ${deskStatePillClass(
                      state
                    )}`}
                  >
                    {isKillSwitch ? "KILL SWITCH" : statusText}
                  </span>
                </div>

                <div className="mt-2 flex items-center justify-between gap-1">
                  <span className="text-xs font-bold text-white truncate">{meta.shortLabel}</span>
                  <Link
                    href={meta.href}
                    onClick={(e) => e.stopPropagation()}
                    className="text-slate-500 hover:text-sky-300"
                    title={`Open ${meta.fullLabel}`}
                  >
                    <ExternalLink className="h-3 w-3" />
                  </Link>
                </div>

                <div className="mt-0.5 font-mono-num text-[10px] text-amber-300/90">
                  {meta.windowCst}
                </div>
                <div className="mt-1 text-[10px] text-slate-400 line-clamp-2 min-h-[28px]">
                  {sid === "LONG_STRANGLE_ME"
                    ? "BONUS 14:45 ONLY (10:30 Primary excluded). " + (desk?.detail ?? "")
                    : desk?.detail ?? meta.regimeRole}
                </div>

                <div className="mt-2 flex items-center justify-between border-t border-slate-800/80 pt-1.5 text-[10px]">
                  <span className="text-slate-500">1Y Lockout: {meta.lockout1Y}</span>
                  <span className="font-mono-num font-semibold text-slate-300">
                    {deskRankAlerts.length} fired
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {/* Unified Alert Blotter (1:1 parity with /consolidated-alerts, scoped strictly to Rank 1–5) */}
      <section className="rounded-lg border border-slate-800 bg-[#0b111b] overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-3">
          <div className="flex flex-wrap items-center gap-1.5">
            <h2 className="mr-2 text-xs font-bold uppercase tracking-wider text-white">
              Unified Alert Blotter
            </h2>
            <button
              type="button"
              onClick={() => setRankFilter("ALL")}
              className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
                rankFilter === "ALL"
                  ? "border-sky-500/50 bg-sky-500/20 text-sky-200"
                  : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
              }`}
            >
              All ({rankAlerts.length})
            </button>
            {THREE_K_RANKED_STRATEGIES.map((sid) => {
              const meta = THREE_K_DESK_META[sid];
              const cnt = rankAlerts.filter((a) => a.strategy_id === sid).length;
              return (
                <button
                  key={sid}
                  type="button"
                  onClick={() => setRankFilter((cur) => (cur === sid ? "ALL" : sid))}
                  className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
                    rankFilter === sid
                      ? meta.badgeCls
                      : "border-slate-800 bg-[#070b11] text-slate-400 hover:text-slate-200"
                  }`}
                >
                  #{meta.rank} {meta.shortLabel} ({cnt})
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
            Loading Rank 1–5 live alerts…
          </div>
        ) : filteredAlerts.length === 0 ? (
          <div className="p-10 text-center">
            <BellRing className="mx-auto h-7 w-7 text-slate-600" />
            <p className="mt-2 text-sm font-semibold text-slate-300">
              No gate-passed Rank 1–5 alerts fired yet
              {rankFilter !== "ALL" ? ` for #${THREE_K_DESK_META[rankFilter].rank} ${THREE_K_DESK_META[rankFilter].shortLabel}` : " today"}
            </p>
            <p className="mt-1 text-xs text-slate-500 max-w-lg mx-auto">
              Only alerts that pass every structural gate &amp; kill switch across your 5 audited $3,000 desks appear here (08:55 Gamma-Flip → 09:30/13:30 Vertical Desk → 12:00 Midday Butterfly → 12:30–14:30 Wall-Break → 14:45 Month-End Bonus).
            </p>
            <div className="pt-4 flex flex-wrap justify-center gap-2">
              <Link
                href="/simulated-3k-challenge"
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#060a10] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-amber-500/50"
              >
                <FastForward className="h-3.5 w-3.5 text-sky-400" />
                Replay a Past 3K Challenge Day
              </Link>
              <Link
                href="/historical-3k-challenge"
                className="inline-flex items-center gap-1.5 rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-semibold text-amber-200 hover:bg-amber-500/20"
              >
                <TrendingUp className="h-3.5 w-3.5" />
                Inspect 5-Year 3K Portfolio Backtest
              </Link>
            </div>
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
                  if (!isThreeKStrategyId(alert.strategy_id)) return null;
                  const meta = THREE_K_DESK_META[alert.strategy_id];
                  const isNew = Boolean(freshUids[alert.uid]);
                  const legsOpen = Boolean(expandedLegs[`row:${alert.uid}`]);
                  const riskUsd = parseMaxRiskUsd(alert.max_risk_label);
                  return (
                    <Fragment key={alert.uid}>
                      <tr
                        className={`border-b border-slate-800/70 hover:bg-slate-800/30 transition-colors ${
                          isNew ? "bg-amber-500/5" : ""
                        }`}
                      >
                        <td className="px-3 py-2.5 font-mono-num whitespace-nowrap text-slate-300">
                          <div>{alert.triggered_time_cst}</div>
                          {isNew && (
                            <span className="mt-0.5 inline-block rounded border border-amber-400/60 bg-amber-500/25 px-1 py-0.2 text-[9px] font-extrabold uppercase text-amber-200 animate-pulse">
                              NEW
                            </span>
                          )}
                        </td>
                        <td className="px-3 py-2.5 whitespace-nowrap">
                          <div className="inline-flex items-center gap-1">
                            <span
                              className={`inline-flex items-center rounded border px-1.5 py-0.5 text-[10px] font-extrabold ${meta.rankBadgeCls}`}
                            >
                              #{meta.rank}
                            </span>
                            <span
                              className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-bold ${meta.badgeCls}`}
                            >
                              {meta.shortLabel}
                            </span>
                          </div>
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
                          <div className="font-mono-num text-amber-300/90">
                            {alert.max_risk_label}
                            {riskUsd > 0 && balance > 0
                              ? ` (${((riskUsd / balance) * 100).toFixed(0)}%)`
                              : ""}
                          </div>
                          <div className="text-[11px] text-slate-400">{alert.exit_rule_label}</div>
                        </td>
                        <td className="px-3 py-2.5 whitespace-nowrap">
                          <span
                            className={`inline-flex rounded border px-1.5 py-0.5 text-[10px] font-bold ${statusBadgeClass(
                              alert.status
                            )}`}
                          >
                            {alert.status}
                          </span>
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
                              onClick={() => void handleCopyTicket(alert)}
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
                              onClick={() =>
                                setExpandedLegs((prev) => ({
                                  ...prev,
                                  [`row:${alert.uid}`]: !prev[`row:${alert.uid}`],
                                }))
                              }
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
