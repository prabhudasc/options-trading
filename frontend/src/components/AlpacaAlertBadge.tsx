"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Zap } from "lucide-react";
import type { ConsolidatedAlertItem } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

interface RawExecOrder {
  client_order_id: string;
  alpaca_order_id?: string | null;
  env: "SHADOW" | "PAPER" | "LIVE";
  source_tag: string;
  action: "OPEN" | "CLOSE";
  current_limit_price: number;
  filled_avg_price?: number | null;
  walk_step: number;
  status: string;
  created_at: string;
}

interface RawExecStructure {
  structure_id: string;
  session_date: string;
  env: "SHADOW" | "PAPER" | "LIVE";
  source_tag: string;
  tranche_key: string;
  entry_price: number;
  unrealized_pnl_usd: number;
  status: string;
}

interface RawExecIntent {
  intent_id: string;
  session_date: string;
  source_tag: string;
  tranche_key: string;
  mode: string;
  verdict: string;
  verdict_detail: string;
}

export interface AlpacaExecFeedSnapshot {
  mode: string;
  open_structures: RawExecStructure[];
  pending_approvals: RawExecIntent[];
  recent_orders: RawExecOrder[];
  recent_intents: RawExecIntent[];
}

export function useAlpacaExecSnapshot(pollMs = 6000): AlpacaExecFeedSnapshot | null {
  const [snap, setSnap] = useState<AlpacaExecFeedSnapshot | null>(null);

  useEffect(() => {
    if (typeof fetch !== "function") return;
    let alive = true;
    const load = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/execution/status`, { cache: "no-store" });
        if (!res.ok || !alive) return;
        const json = await res.json();
        if (!alive || !json?.config) return;
        setSnap({
          mode: json.config.mode || "OFF",
          open_structures: Array.isArray(json.open_structures) ? json.open_structures : [],
          pending_approvals: Array.isArray(json.pending_approvals) ? json.pending_approvals : [],
          recent_orders: Array.isArray(json.recent_orders) ? json.recent_orders : [],
          recent_intents: Array.isArray(json.recent_intents) ? json.recent_intents : [],
        });
      } catch {
        // Ignore transient network errors
      }
    };
    void load();
    const id = setInterval(load, pollMs);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [pollMs]);

  return snap;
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
  const uidUpper = (alert.uid || "").toUpperCase();

  // 1. Check pending 1-click approvals
  const pending = execSnap.pending_approvals.find(
    (p) => p.source_tag === tag && p.session_date === sDate
  );
  if (pending) {
    return (
      <Link
        href="/alpaca-execution"
        onClick={(e) => e.stopPropagation()}
        title={pending.verdict_detail}
        className="inline-flex items-center gap-1 rounded border border-amber-400/70 bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-bold text-amber-200 animate-pulse hover:bg-amber-500/30"
      >
        <Zap className="h-2.5 w-2.5" />
        <span>ALPACA {pending.mode}: APPROVE</span>
      </Link>
    );
  }

  // 2. Check active open structures
  const openMatches = execSnap.open_structures.filter(
    (s) => s.source_tag === tag && s.session_date === sDate
  );
  const openSt =
    openMatches.find((s) => uidUpper.includes(s.tranche_key)) || openMatches[0];
  if (openSt) {
    const pnlSign = openSt.unrealized_pnl_usd >= 0 ? "+" : "-";
    const pnlTxt = `${pnlSign}$${Math.abs(Math.round(openSt.unrealized_pnl_usd))}`;
    return (
      <Link
        href="/alpaca-execution"
        onClick={(e) => e.stopPropagation()}
        title={`Open on Alpaca ${openSt.env} (${openSt.structure_id})`}
        className="inline-flex items-center gap-1 rounded border border-emerald-400/60 bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-bold text-emerald-200 hover:bg-emerald-500/30"
      >
        <Zap className="h-2.5 w-2.5 text-emerald-300" />
        <span>
          ALPACA {openSt.env}: FILLED @ ${openSt.entry_price.toFixed(2)} ({pnlTxt})
        </span>
      </Link>
    );
  }

  // 3. Check recent orders for today's date
  const ymd = sDate.replace(/-/g, "");
  const order = execSnap.recent_orders.find(
    (o) => o.source_tag === tag && o.client_order_id.includes(ymd)
  );
  if (order) {
    const st = order.status.toUpperCase();
    const isFilled = st === "FILLED";
    const isBad = st === "REJECTED" || st === "CANCELED" || st === "EXPIRED";
    const cls = isFilled
      ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-300"
      : isBad
      ? "border-rose-500/50 bg-rose-500/15 text-rose-300"
      : "border-sky-400/60 bg-sky-500/20 text-sky-200";
    const label = isFilled
      ? `ALPACA ${order.env}: ${order.action === "CLOSE" ? "CLOSED" : "FILLED"} @ $${(
          order.filled_avg_price ?? order.current_limit_price
        ).toFixed(2)}`
      : isBad
      ? `ALPACA ${order.env}: ${st}`
      : `ALPACA ${order.env}: WORKING #${order.walk_step} @ $${order.current_limit_price.toFixed(2)}`;
    return (
      <Link
        href="/alpaca-execution"
        onClick={(e) => e.stopPropagation()}
        title={`Alpaca Order ${order.alpaca_order_id || order.client_order_id}`}
        className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-bold hover:opacity-90 ${cls}`}
      >
        <Zap className="h-2.5 w-2.5" />
        <span>{label}</span>
      </Link>
    );
  }

  // 4. Check blocked intents
  const intent = execSnap.recent_intents.find(
    (it) => it.source_tag === tag && it.session_date === sDate && it.verdict.startsWith("BLOCKED")
  );
  if (intent) {
    const shortReason = intent.verdict.replace("BLOCKED_", "").replace(/_/g, " ");
    return (
      <Link
        href="/alpaca-execution"
        onClick={(e) => e.stopPropagation()}
        title={intent.verdict_detail}
        className="inline-flex items-center gap-1 rounded border border-rose-500/45 bg-rose-500/15 px-1.5 py-0.5 text-[10px] font-bold text-rose-300 hover:bg-rose-500/25"
      >
        <Zap className="h-2.5 w-2.5" />
        <span>ALPACA: BLOCKED ({shortReason})</span>
      </Link>
    );
  }

  return null;
}
