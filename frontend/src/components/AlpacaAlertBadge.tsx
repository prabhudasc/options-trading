"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Zap } from "lucide-react";
import type { ConsolidatedAlertItem } from "@/types/market";
import { API_BASE } from "@/lib/apiClient";

export type AlpacaAccountLane = "5K" | "3K";

interface RawExecOrder {
  client_order_id: string;
  alpaca_order_id?: string | null;
  account_lane?: AlpacaAccountLane;
  session_date?: string;
  tranche_key?: string;
  order_role?: "ENTRY" | "RESTING_TP" | "EXIT";
  env: "SHADOW" | "PAPER" | "LIVE";
  source_tag: string;
  action: "OPEN" | "CLOSE";
  current_limit_price: number;
  filled_avg_price?: number | null;
  walk_step: number;
  retry_round?: number;
  status: string;
  created_at: string;
}

interface RawExecStructure {
  structure_id: string;
  account_lane?: AlpacaAccountLane;
  session_date: string;
  env: "SHADOW" | "PAPER" | "LIVE";
  source_tag: string;
  tranche_key: string;
  resting_tp_price?: number | null;
  entry_price: number;
  unrealized_pnl_usd: number;
  status: string;
}

interface RawExecIntent {
  intent_id: string;
  account_lane?: AlpacaAccountLane;
  session_date: string;
  source_tag: string;
  tranche_key: string;
  mode: string;
  verdict: string;
  verdict_detail: string;
}

export interface AlpacaExecFeedSnapshot {
  lane: AlpacaAccountLane | "ALL";
  mode: string;
  open_structures: RawExecStructure[];
  pending_approvals: RawExecIntent[];
  recent_orders: RawExecOrder[];
  recent_intents: RawExecIntent[];
}

export function useAlpacaExecSnapshot(
  pollMs = 6000,
  lane: AlpacaAccountLane | "ALL" = "ALL"
): AlpacaExecFeedSnapshot | null {
  const [snap, setSnap] = useState<AlpacaExecFeedSnapshot | null>(null);

  useEffect(() => {
    if (typeof fetch !== "function") return;
    let alive = true;
    const controller = new AbortController();
    setSnap(null);

    const load = async () => {
      try {
        if (lane === "ALL") {
          const res = await fetch(`${API_BASE}/api/execution/multi-status`, {
            cache: "no-store",
            signal: controller.signal,
          });
          if (!res.ok || !alive) return;
          const json = await res.json();
          const l5 = json?.lanes?.["5K"];
          const l3 = json?.lanes?.["3K"];
          if (!alive || (!l5 && !l3)) return;
          const m5 = l5?.config?.mode || "OFF";
          const m3 = l3?.config?.mode || "OFF";
          setSnap({
            lane: "ALL",
            mode: m5 !== "OFF" ? m5 : m3,
            open_structures: [
              ...(Array.isArray(l5?.open_structures) ? l5.open_structures : []),
              ...(Array.isArray(l3?.open_structures) ? l3.open_structures : []),
            ],
            pending_approvals: [
              ...(Array.isArray(l5?.pending_approvals) ? l5.pending_approvals : []),
              ...(Array.isArray(l3?.pending_approvals) ? l3.pending_approvals : []),
            ],
            recent_orders: [
              ...(Array.isArray(l5?.recent_orders) ? l5.recent_orders : []),
              ...(Array.isArray(l3?.recent_orders) ? l3.recent_orders : []),
            ],
            recent_intents: [
              ...(Array.isArray(l5?.recent_intents) ? l5.recent_intents : []),
              ...(Array.isArray(l3?.recent_intents) ? l3.recent_intents : []),
            ],
          });
          return;
        }

        const res = await fetch(`${API_BASE}/api/execution/status?lane=${lane}`, {
          cache: "no-store",
          signal: controller.signal,
        });
        if (!res.ok || !alive) return;
        const json = await res.json();
        if (!alive || !json?.config) return;
        setSnap({
          lane,
          mode: json.config.mode || "OFF",
          open_structures: Array.isArray(json.open_structures) ? json.open_structures : [],
          pending_approvals: Array.isArray(json.pending_approvals) ? json.pending_approvals : [],
          recent_orders: Array.isArray(json.recent_orders) ? json.recent_orders : [],
          recent_intents: Array.isArray(json.recent_intents) ? json.recent_intents : [],
        });
      } catch {
        // Ignore transient or aborted network errors
      }
    };
    void load();
    const id = setInterval(load, pollMs);
    return () => {
      alive = false;
      controller.abort();
      clearInterval(id);
    };
  }, [pollMs, lane]);

  return snap;
}

const MULTI_TRANCHE_TAGS = new Set(["VERTICAL_DESK", "LONG_STRANGLE_ME", "MID_MORNING_GEX", "CONVEX_CALL_1DTE"]);

function matchesTranche(
  tag: string,
  alertTextUpper: string,
  trancheKey?: string | null
): boolean {
  const tk = (trancheKey || "").trim().toUpperCase();
  if (!MULTI_TRANCHE_TAGS.has(tag)) return true;
  if (!tk) return false;
  if (alertTextUpper.includes(tk)) return true;
  // Normalize short tranche prefixes (e.g. V1, V3, V4, M1, M2, C1, C2, PRIMARY, BONUS)
  const prefix = tk.split("_")[0];
  if (prefix && prefix.length >= 2) {
    const re = new RegExp(`\\b${prefix}\\b`, "i");
    if (re.test(alertTextUpper)) return true;
  }
  return false;
}

function resolveAlertSourceTag(alert: ConsolidatedAlertItem): string {
  if (alert.strategy_id === "LIVE_ALERTS" && alert.strategy_href === "/long-otm") {
    return "LONG_OTM";
  }
  return String(alert.strategy_id || "").toUpperCase();
}

export function AlpacaAlertBadge({
  alert,
  execSnap,
}: {
  alert: ConsolidatedAlertItem;
  execSnap: AlpacaExecFeedSnapshot | null;
}) {
  if (!execSnap) return null;
  const tag = resolveAlertSourceTag(alert);
  const sDate = alert.session_date;
  const alertTextUpper = `${alert.uid || ""} ${alert.headline || ""} ${alert.structure_label || ""}`.toUpperCase();

  // 1. Check pending 1-click approvals (tranche-aware for multi-tranche desks)
  const pending = execSnap.pending_approvals.find(
    (p) => p.source_tag === tag && p.session_date === sDate && matchesTranche(tag, alertTextUpper, p.tranche_key)
  );
  if (pending) {
    const ln = pending.account_lane || (execSnap.lane !== "ALL" ? execSnap.lane : "5K");
    return (
      <Link
        href={`/alpaca-execution?lane=${ln}`}
        onClick={(e) => e.stopPropagation()}
        title={pending.verdict_detail}
        className="inline-flex items-center gap-1 rounded border border-amber-400/70 bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-bold text-amber-200 animate-pulse hover:bg-amber-500/30"
      >
        <Zap className="h-2.5 w-2.5" />
        <span>ALPACA {ln} {pending.mode}: APPROVE</span>
      </Link>
    );
  }

  // 2. Check active open structures (strict tranche match for multi-tranche desks)
  const openMatches = execSnap.open_structures.filter(
    (s) => s.source_tag === tag && s.session_date === sDate && matchesTranche(tag, alertTextUpper, s.tranche_key)
  );
  const openSt = openMatches[0];
  if (openSt) {
    const ln = openSt.account_lane || (execSnap.lane !== "ALL" ? execSnap.lane : "5K");
    const pnlSign = openSt.unrealized_pnl_usd >= 0 ? "+" : "-";
    const pnlTxt = `${pnlSign}$${Math.abs(Math.round(openSt.unrealized_pnl_usd))}`;
    const tpTxt = openSt.resting_tp_price ? ` · TP $${openSt.resting_tp_price.toFixed(2)}` : "";
    return (
      <Link
        href={`/alpaca-execution?lane=${ln}`}
        onClick={(e) => e.stopPropagation()}
        title={`Open on Alpaca ${ln} ${openSt.env} (${openSt.structure_id})`}
        className="inline-flex items-center gap-1 rounded border border-emerald-400/60 bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-bold text-emerald-200 hover:bg-emerald-500/30"
      >
        <Zap className="h-2.5 w-2.5 text-emerald-300" />
        <span>
          ALPACA {ln} {openSt.env}: FILLED @ ${openSt.entry_price.toFixed(2)} ({pnlTxt}){tpTxt}
        </span>
      </Link>
    );
  }

  // 3. Check recent non-resting orders for today's date (tranche-aware)
  const ymd = sDate.replace(/-/g, "");
  const order = execSnap.recent_orders.find(
    (o) =>
      o.source_tag === tag &&
      o.order_role !== "RESTING_TP" &&
      (o.session_date === sDate || o.client_order_id.includes(ymd)) &&
      matchesTranche(tag, alertTextUpper, o.tranche_key)
  );
  if (order) {
    const ln = order.account_lane || (execSnap.lane !== "ALL" ? execSnap.lane : "5K");
    const st = order.status.toUpperCase();
    const isFilled = st === "FILLED";
    const isBad = st === "REJECTED" || st === "CANCELED" || st === "EXPIRED";
    const cls = isFilled
      ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-300"
      : isBad
      ? "border-rose-500/50 bg-rose-500/15 text-rose-300"
      : "border-sky-400/60 bg-sky-500/20 text-sky-200";
    const label = isFilled
      ? `ALPACA ${ln} ${order.env}: ${order.action === "CLOSE" ? "CLOSED" : "FILLED"} @ $${(
          order.filled_avg_price ?? order.current_limit_price
        ).toFixed(2)}`
      : isBad
      ? `ALPACA ${ln} ${order.env}: ${st}`
      : `ALPACA ${ln} ${order.env}: WORKING #${order.walk_step} @ $${order.current_limit_price.toFixed(2)}`;
    return (
      <Link
        href={`/alpaca-execution?lane=${ln}`}
        onClick={(e) => e.stopPropagation()}
        title={`Alpaca Order ${order.alpaca_order_id || order.client_order_id}`}
        className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-bold hover:opacity-90 ${cls}`}
      >
        <Zap className="h-2.5 w-2.5" />
        <span>{label}</span>
      </Link>
    );
  }

  // 4. Check blocked intents (tranche-aware)
  const intent = execSnap.recent_intents.find(
    (it) =>
      it.source_tag === tag &&
      it.session_date === sDate &&
      it.verdict.startsWith("BLOCKED") &&
      matchesTranche(tag, alertTextUpper, it.tranche_key)
  );
  if (intent) {
    const ln = intent.account_lane || (execSnap.lane !== "ALL" ? execSnap.lane : "5K");
    const shortReason = intent.verdict.replace("BLOCKED_", "").replace(/_/g, " ");
    return (
      <Link
        href={`/alpaca-execution?lane=${ln}`}
        onClick={(e) => e.stopPropagation()}
        title={intent.verdict_detail}
        className="inline-flex items-center gap-1 rounded border border-rose-500/45 bg-rose-500/15 px-1.5 py-0.5 text-[10px] font-bold text-rose-300 hover:bg-rose-500/25"
      >
        <Zap className="h-2.5 w-2.5" />
        <span>ALPACA {ln}: BLOCKED ({shortReason})</span>
      </Link>
    );
  }

  return null;
}
