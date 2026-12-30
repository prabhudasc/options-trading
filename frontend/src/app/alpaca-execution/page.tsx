"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertOctagon,
  AlertTriangle,
  CheckCircle2,
  Clock,
  KeyRound,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sliders,
  Wifi,
  WifiOff,
  XCircle,
  Zap,
} from "lucide-react";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type ExecutionMode = "OFF" | "SHADOW" | "PAPER" | "LIVE";
type ExecutionPreset = "FIVE_K_CHALLENGE" | "THREE_K_CHALLENGE" | "CUSTOM";
type ExecutionInstrument = "SPXW" | "XSP";

interface ExecutionDeskRule {
  source_tag: string;
  label: string;
  enabled: boolean;
  qty: number;
  instrument_override: ExecutionInstrument | null;
  require_approval_override: boolean | null;
}

interface ExecutionConfig {
  mode: ExecutionMode;
  preset: ExecutionPreset;
  default_instrument: ExecutionInstrument;
  default_qty: number;
  require_approval: boolean;
  email_notifications_enabled: boolean;
  approval_ttl_seconds: number;
  max_risk_per_trade_usd: number;
  max_daily_loss_usd: number;
  max_concurrent_positions: number;
  max_spread_pct: number;
  walk_step_seconds: number;
  walk_ttl_seconds: number;
  max_slippage_pct_of_spread: number;
  enabled_desks: string[];
  desk_overrides: Record<string, ExecutionDeskRule>;
  updated_at?: string | null;
}

interface ExecutionLegSpec {
  occ_symbol: string;
  root_symbol: string;
  expiration: string;
  strike: number;
  right: "C" | "P";
  side: "buy" | "sell";
  position_intent: string;
  ratio_qty: number;
  bid: number;
  ask: number;
  mid: number;
  role: string;
}

interface ExecutionIntentRecord {
  intent_id: string;
  session_date: string;
  created_at: string;
  expires_at?: string | null;
  source_tag: string;
  tranche_key: string;
  action: "OPEN" | "CLOSE";
  mode: ExecutionMode;
  instrument: ExecutionInstrument;
  order_class: "simple" | "mleg";
  order_side: "DEBIT" | "CREDIT";
  qty: number;
  legs: ExecutionLegSpec[];
  net_mid: number;
  net_natural: number;
  initial_limit_price: number;
  max_risk_usd: number;
  spread_width_pts: number;
  urgent_marketable: boolean;
  verdict: string;
  verdict_detail: string;
  headline: string;
  structure_id?: string | null;
}

interface ExecutionOrderRecord {
  client_order_id: string;
  alpaca_order_id?: string | null;
  intent_id: string;
  structure_id?: string | null;
  env: "SHADOW" | "PAPER" | "LIVE";
  source_tag: string;
  action: "OPEN" | "CLOSE";
  instrument: ExecutionInstrument;
  order_class: "simple" | "mleg";
  order_side: "DEBIT" | "CREDIT";
  qty: number;
  legs: ExecutionLegSpec[];
  initial_mid: number;
  natural_price: number;
  current_limit_price: number;
  filled_avg_price?: number | null;
  filled_qty: number;
  walk_step: number;
  status: string;
  status_detail: string;
  created_at: string;
  updated_at: string;
}

interface ExecutionStructureRecord {
  structure_id: string;
  session_date: string;
  env: "SHADOW" | "PAPER" | "LIVE";
  source_tag: string;
  tranche_key: string;
  instrument: ExecutionInstrument;
  order_class: "simple" | "mleg";
  order_side: "DEBIT" | "CREDIT";
  qty: number;
  legs: ExecutionLegSpec[];
  entry_order_id: string;
  exit_order_id?: string | null;
  entry_price: number;
  current_mark?: number | null;
  exit_price?: number | null;
  max_risk_usd: number;
  unrealized_pnl_usd: number;
  realized_pnl_usd?: number | null;
  status: "OPEN" | "CLOSING" | "CLOSED" | "CASH_SETTLED";
  exit_reason?: string | null;
  opened_at: string;
  closed_at?: string | null;
}

interface AlpacaAccountSnapshot {
  env: "PAPER" | "LIVE";
  configured: boolean;
  connected: boolean;
  account_number?: string | null;
  status?: string | null;
  equity: number;
  cash: number;
  buying_power: number;
  options_buying_power: number;
  options_approved_level: number;
  open_broker_positions_count: number;
  orphan_broker_symbols: string[];
  ws_connected: boolean;
  error?: string | null;
  fetched_at?: string | null;
}

interface ExecutionStatusResponse {
  config: ExecutionConfig;
  paper_configured: boolean;
  live_configured: boolean;
  active_account?: AlpacaAccountSnapshot | null;
  daily_halt_tripped: boolean;
  daily_halt_reason?: string | null;
  session_date: string;
  today_realized_pnl_usd: number;
  today_unrealized_pnl_usd: number;
  today_total_pnl_usd: number;
  open_structures: ExecutionStructureRecord[];
  pending_approvals: ExecutionIntentRecord[];
  recent_orders: ExecutionOrderRecord[];
  recent_intents: ExecutionIntentRecord[];
  available_desks: ExecutionDeskRule[];
}

function fmtUsd(val: number, signed = false): string {
  const abs = Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  if (!signed) return val < 0 ? `-$${abs}` : `$${abs}`;
  return `${val >= 0 ? "+" : "-"}$${abs}`;
}

function fmtLegsCompact(legs: ExecutionLegSpec[]): string {
  return legs
    .map((l) => {
      const sign = l.side === "buy" ? "+" : "-";
      const r = l.ratio_qty > 1 ? `${l.ratio_qty}x` : "";
      return `${sign}${r}${l.strike}${l.right}`;
    })
    .join(" / ");
}

export default function AlpacaExecutionPage() {
  const [status, setStatus] = useState<ExecutionStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [blotterTab, setBlotterTab] = useState<"ORDERS" | "INTENTS">("ORDERS");
  const [confirmLiveModal, setConfirmLiveModal] = useState(false);
  const [confirmFlattenModal, setConfirmFlattenModal] = useState(false);
  const [nowEpochMs, setNowEpochMs] = useState<number>(() => Date.now());

  // Editable guardrail form state
  const [riskPerTrade, setRiskPerTrade] = useState<number>(1000);
  const [dailyLoss, setDailyLoss] = useState<number>(1200);
  const [maxConcurrent, setMaxConcurrent] = useState<number>(3);
  const [defaultQty, setDefaultQty] = useState<number>(1);
  const [maxSpreadPct, setMaxSpreadPct] = useState<number>(35);
  const [walkStepSec, setWalkStepSec] = useState<number>(4);
  const [walkTtlSec, setWalkTtlSec] = useState<number>(20);
  const [slippagePct, setSlippagePct] = useState<number>(100);
  const [formSyncedAt, setFormSyncedAt] = useState<string | null>(null);

  const fetchStatus = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/execution/status`, { cache: "no-store" });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      const json = (await res.json()) as ExecutionStatusResponse;
      setStatus(json);
      setError(null);
      const updKey = json.config.updated_at || "initial";
      if (updKey !== formSyncedAt) {
        setRiskPerTrade(json.config.max_risk_per_trade_usd);
        setDailyLoss(json.config.max_daily_loss_usd);
        setMaxConcurrent(json.config.max_concurrent_positions);
        setDefaultQty(json.config.default_qty);
        setMaxSpreadPct(json.config.max_spread_pct);
        setWalkStepSec(json.config.walk_step_seconds);
        setWalkTtlSec(json.config.walk_ttl_seconds);
        setSlippagePct(json.config.max_slippage_pct_of_spread);
        setFormSyncedAt(updKey);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to fetch Alpaca execution status");
    } finally {
      setLoading(false);
    }
  }, [formSyncedAt]);

  useEffect(() => {
    void fetchStatus();
    const poll = setInterval(fetchStatus, 3000);
    const tick = setInterval(() => setNowEpochMs(Date.now()), 1000);
    return () => {
      clearInterval(poll);
      clearInterval(tick);
    };
  }, [fetchStatus]);

  const patchConfig = useCallback(
    async (patch: Record<string, unknown>, msg?: string) => {
      setBusy(true);
      setError(null);
      try {
        const res = await fetch(`${API_BASE}/api/execution/config`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(patch),
        });
        if (!res.ok) {
          const body = await res.json().catch(() => ({}));
          throw new Error(body.detail || `HTTP ${res.status}`);
        }
        await fetchStatus();
        if (msg) {
          setToast(msg);
          setTimeout(() => setToast(null), 4000);
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to update execution configuration");
      } finally {
        setBusy(false);
      }
    },
    [fetchStatus]
  );

  const handleModeClick = (nextMode: ExecutionMode) => {
    if (nextMode === "LIVE" && status?.config.mode !== "LIVE") {
      setConfirmLiveModal(true);
      return;
    }
    void patchConfig({ mode: nextMode }, `Execution mode switched to ${nextMode}`);
  };

  const handleApprove = async (intentId: string) => {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/execution/approvals/${encodeURIComponent(intentId)}/approve`,
        { method: "POST" }
      );
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      setToast("Approved & re-priced live off ThetaData OPRA");
      setTimeout(() => setToast(null), 4000);
      await fetchStatus();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Approval failed");
    } finally {
      setBusy(false);
    }
  };

  const handleReject = async (intentId: string) => {
    setBusy(true);
    try {
      await fetch(
        `${API_BASE}/api/execution/approvals/${encodeURIComponent(intentId)}/reject`,
        { method: "POST" }
      );
      await fetchStatus();
    } finally {
      setBusy(false);
    }
  };

  const handleCloseStructure = async (structureId: string) => {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/execution/structures/${encodeURIComponent(structureId)}/close`,
        { method: "POST" }
      );
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      setToast("Closing order submitted");
      setTimeout(() => setToast(null), 4000);
      await fetchStatus();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Close order failed");
    } finally {
      setBusy(false);
    }
  };

  const handleFlattenAll = async () => {
    setConfirmFlattenModal(false);
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/execution/flatten-all`, { method: "POST" });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      const out = await res.json();
      setToast(out.detail || "Emergency Halt & Flatten All executed");
      setTimeout(() => setToast(null), 6000);
      await fetchStatus();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Flatten All failed");
    } finally {
      setBusy(false);
    }
  };

  const handleResetBreaker = async () => {
    setBusy(true);
    try {
      await fetch(`${API_BASE}/api/execution/circuit-breaker/reset`, { method: "POST" });
      await fetchStatus();
    } finally {
      setBusy(false);
    }
  };

  const handleToggleDesk = (desk: ExecutionDeskRule) => {
    if (!status) return;
    const cur = new Set(status.config.enabled_desks);
    if (cur.has(desk.source_tag)) {
      cur.delete(desk.source_tag);
    } else {
      cur.add(desk.source_tag);
    }
    void patchConfig({
      preset: "CUSTOM",
      enabled_desks: Array.from(cur),
    });
  };

  const handleDeskOverride = (
    desk: ExecutionDeskRule,
    qty: number,
    instOverride: ExecutionInstrument | null
  ) => {
    if (!status) return;
    const nextOverrides = {
      ...status.config.desk_overrides,
      [desk.source_tag]: {
        ...desk,
        qty: Math.max(1, qty),
        instrument_override: instOverride,
      },
    };
    void patchConfig({ desk_overrides: nextOverrides }, `Updated ${desk.source_tag} sizing/instrument`);
  };

  const cfg = status?.config;
  const acct = status?.active_account;

  const lossRatioPct = useMemo(() => {
    if (!status || !cfg || status.today_total_pnl_usd >= 0) return 0;
    return Math.min(100, (Math.abs(status.today_total_pnl_usd) / Math.max(1, cfg.max_daily_loss_usd)) * 100);
  }, [status, cfg]);

  return (
    <div className="min-h-screen bg-[#070b11] text-slate-100 p-4 md:p-6 space-y-5">
      {/* Header & Mode Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800/90 pb-4">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <Zap className="h-6 w-6 text-emerald-400" />
            <h1 className="text-xl md:text-2xl font-bold tracking-tight">
              Alpaca Execution Engine
            </h1>
            <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-300">
              ThetaData OPRA Quotes → Alpaca $0/mo Trading API
            </span>
          </div>
          <p className="text-xs md:text-sm text-slate-400 mt-1">
            Atomic Multi-Leg (`mleg`) &amp; Single-Leg Cash-Settled `SPXW` / `XSP` Execution · Smart 4s Mid-to-Natural Walk · Deterministic Strike-Collision &amp; Daily-Loss Circuit Breakers
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          {/* 4-State Mode Bar */}
          <div className="flex rounded-lg border border-slate-800 bg-[#0b111b] p-1">
            {(["OFF", "SHADOW", "PAPER", "LIVE"] as ExecutionMode[]).map((m) => {
              const active = cfg?.mode === m;
              const colorCls = active
                ? m === "LIVE"
                  ? "bg-emerald-500 text-slate-950 font-bold shadow"
                  : m === "PAPER"
                  ? "bg-sky-500 text-slate-950 font-bold shadow"
                  : m === "SHADOW"
                  ? "bg-indigo-500 text-white font-bold shadow"
                  : "bg-slate-700 text-white font-semibold"
                : "text-slate-400 hover:text-slate-200";
              return (
                <button
                  key={m}
                  disabled={busy || !cfg}
                  onClick={() => handleModeClick(m)}
                  className={`rounded-md px-3 py-1.5 text-xs tracking-wide transition-colors ${colorCls}`}
                >
                  {m}
                </button>
              );
            })}
          </div>

          {/* Instrument Selector (SPXW vs XSP 1/10th) */}
          <div className="flex rounded-lg border border-slate-800 bg-[#0b111b] p-1">
            {(["SPXW", "XSP"] as ExecutionInstrument[]).map((inst) => {
              const active = cfg?.default_instrument === inst;
              return (
                <button
                  key={inst}
                  disabled={busy || !cfg}
                  onClick={() =>
                    patchConfig(
                      { default_instrument: inst },
                      `Default execution contract set to ${inst}`
                    )
                  }
                  className={`rounded-md px-2.5 py-1.5 text-xs font-semibold transition-colors ${
                    active ? "bg-slate-800 text-amber-300" : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {inst === "XSP" ? "XSP (1/10)" : "SPXW"}
                </button>
              );
            })}
          </div>

          {/* 1-Click Approval Toggle */}
          <button
            disabled={busy || !cfg}
            onClick={() =>
              patchConfig(
                { require_approval: !cfg?.require_approval },
                `1-Click Approval ${!cfg?.require_approval ? "ENABLED" : "DISABLED"}`
              )
            }
            className={`rounded-lg border px-3 py-2 text-xs font-semibold transition-colors ${
              cfg?.require_approval
                ? "border-amber-500/50 bg-amber-500/15 text-amber-200"
                : "border-slate-800 bg-[#0b111b] text-slate-400 hover:text-slate-200"
            }`}
          >
            {cfg?.require_approval ? "1-Click Approval: ON" : "Auto-Fire: ON"}
          </button>

          {/* Gmail Execution Receipts Toggle */}
          <button
            disabled={busy || !cfg}
            onClick={() =>
              patchConfig(
                { email_notifications_enabled: !cfg?.email_notifications_enabled },
                `Gmail Execution Receipts ${!cfg?.email_notifications_enabled ? "ENABLED" : "MUTED"}`
              )
            }
            className={`rounded-lg border px-3 py-2 text-xs font-semibold transition-colors ${
              cfg?.email_notifications_enabled
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-200"
                : "border-slate-800 bg-[#0b111b] text-slate-400 hover:text-slate-200"
            }`}
          >
            {cfg?.email_notifications_enabled ? "Gmail Receipts: ON" : "Gmail Receipts: OFF"}
          </button>

          {/* Refresh */}
          <button
            onClick={() => void fetchStatus()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-[#0b111b] px-3 py-2 text-xs font-medium hover:bg-slate-800"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>

          {/* Emergency Halt & Flatten All */}
          <button
            disabled={busy}
            onClick={() => setConfirmFlattenModal(true)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/70 bg-rose-600 hover:bg-rose-500 px-3.5 py-2 text-xs font-bold text-white shadow-lg shadow-rose-950/50"
          >
            <AlertOctagon className="h-4 w-4" />
            HALT &amp; FLATTEN ALL
          </button>
        </div>
      </div>

      {/* Banners */}
      {toast && (
        <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-200 flex items-center gap-2">
          <CheckCircle2 className="h-4 w-4 text-emerald-400 shrink-0" />
          <span>{toast}</span>
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/50 bg-rose-950/40 px-4 py-3 text-xs text-rose-200 flex items-center gap-2.5">
          <XCircle className="h-4 w-4 text-rose-400 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {status?.daily_halt_tripped && (
        <div className="rounded-xl border border-rose-500/70 bg-rose-950/60 p-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <ShieldAlert className="h-5 w-5 text-rose-400 animate-pulse shrink-0" />
            <div>
              <div className="text-sm font-bold text-rose-200">
                DAILY LOSS CIRCUIT BREAKER TRIPPED
              </div>
              <div className="text-xs text-rose-300/90">{status.daily_halt_reason}</div>
            </div>
          </div>
          <button
            onClick={() => void handleResetBreaker()}
            className="rounded-lg border border-rose-400/50 bg-rose-900/60 hover:bg-rose-800 px-3 py-1.5 text-xs font-semibold text-rose-100"
          >
            Reset Daily Circuit Breaker
          </button>
        </div>
      )}

      {/* Orphan Broker Positions Warning */}
      {acct && acct.orphan_broker_symbols.length > 0 && (
        <div className="rounded-xl border border-amber-500/50 bg-amber-500/10 p-3.5 text-xs text-amber-200 flex items-center gap-2.5">
          <AlertTriangle className="h-4 w-4 text-amber-400 shrink-0" />
          <span>
            <strong>Unmapped Alpaca Option Legs Detected:</strong>{" "}
            {acct.orphan_broker_symbols.join(", ")} (held in Alpaca outside active `zdte_*` structures; strike-collision guard still protects them).
          </span>
        </div>
      )}

      {/* Pending 1-Click Approvals Queue */}
      {status && status.pending_approvals.length > 0 && (
        <div className="rounded-xl border-2 border-amber-400/70 bg-amber-950/30 p-4 space-y-3">
          <div className="flex items-center gap-2 text-sm font-bold text-amber-200">
            <Clock className="h-4 w-4 text-amber-400 animate-pulse" />
            <span>Pending 1-Click Approvals ({status.pending_approvals.length}) — Re-Prices Live on Click</span>
          </div>
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
            {status.pending_approvals.map((p) => {
              const expMs = p.expires_at ? Date.parse(p.expires_at) : nowEpochMs + 60000;
              const remSec = Math.max(0, Math.round((expMs - nowEpochMs) / 1000));
              return (
                <div
                  key={p.intent_id}
                  className="rounded-lg border border-amber-500/40 bg-[#0b111b] p-3.5 flex flex-wrap items-center justify-between gap-3"
                >
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <span className="text-xs font-bold text-amber-300">{p.source_tag}</span>
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-mono">
                        {p.qty}x {p.instrument} · {p.order_side}
                      </span>
                      <span className="text-xs font-mono text-amber-400 font-bold">
                        {remSec}s left
                      </span>
                    </div>
                    <div className="text-xs text-slate-200 font-mono">
                      {fmtLegsCompact(p.legs)}
                    </div>
                    <div className="text-[11px] text-slate-400">
                      Mid <strong>{fmtUsd(p.net_mid)}</strong> · Nat{" "}
                      <strong>{fmtUsd(p.net_natural)}</strong> · Max Risk{" "}
                      <strong>{fmtUsd(p.max_risk_usd)}</strong>
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      disabled={busy || remSec === 0}
                      onClick={() => void handleApprove(p.intent_id)}
                      className="rounded-lg bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 px-3 py-1.5 text-xs font-bold text-slate-950"
                    >
                      Approve &amp; Execute
                    </button>
                    <button
                      disabled={busy}
                      onClick={() => void handleReject(p.intent_id)}
                      className="rounded-lg border border-slate-700 bg-slate-800 hover:bg-slate-700 px-2.5 py-1.5 text-xs font-semibold text-slate-200"
                    >
                      Dismiss
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Account, Credentials & Daily Circuit Breaker Strip */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3">
        {/* Dual .env Key Status */}
        <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3.5 space-y-1.5">
          <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-slate-400">
            <span>Server `.env` Keys</span>
            <KeyRound className="h-3.5 w-3.5 text-slate-500" />
          </div>
          <div className="flex items-center gap-2 text-xs">
            <span
              className={`rounded px-2 py-0.5 font-semibold ${
                status?.paper_configured
                  ? "bg-sky-500/15 text-sky-300 border border-sky-500/30"
                  : "bg-slate-800 text-slate-500"
              }`}
            >
              PAPER: {status?.paper_configured ? "READY" : "UNSET"}
            </span>
            <span
              className={`rounded px-2 py-0.5 font-semibold ${
                status?.live_configured
                  ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                  : "bg-slate-800 text-slate-500"
              }`}
            >
              LIVE: {status?.live_configured ? "READY" : "UNSET"}
            </span>
          </div>
          <div className="text-[11px] text-slate-500 flex items-center gap-1.5">
            {acct?.ws_connected ? (
              <>
                <Wifi className="h-3 w-3 text-emerald-400" />
                <span>WSS `trade_updates` Live</span>
              </>
            ) : (
              <>
                <WifiOff className="h-3 w-3 text-slate-500" />
                <span>{acct?.connected ? "REST Active (WSS idle)" : "SHADOW / Keys Unset"}</span>
              </>
            )}
          </div>
        </div>

        {/* Alpaca Equity */}
        <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3.5">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">
            Alpaca {acct?.env || "PAPER"} Equity
          </div>
          <div className="text-lg font-bold font-mono mt-1">
            {acct?.connected ? fmtUsd(acct.equity) : "--"}
          </div>
          <div className="text-[11px] text-slate-400">
            {acct?.connected
              ? `Acct #${acct.account_number || "--"} · ${acct.status || "ACTIVE"}`
              : acct?.error || "Configure ALPACA_PAPER_* in backend/.env"}
          </div>
        </div>

        {/* Options Buying Power & Level */}
        <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3.5">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">
            Options Buying Power
          </div>
          <div className="text-lg font-bold font-mono mt-1 text-sky-300">
            {acct?.connected ? fmtUsd(acct.options_buying_power) : "--"}
          </div>
          <div className="text-[11px] text-slate-400">
            {acct?.connected
              ? `Options Level ${acct.options_approved_level} (mleg requires L3)`
              : "Level 3 required for mleg spreads"}
          </div>
        </div>

        {/* Today's P&L vs Daily Loss Stop */}
        <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3.5">
          <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-slate-400">
            <span>Today&apos;s Execution P&amp;L</span>
            <span className="font-mono">Stop -{fmtUsd(cfg?.max_daily_loss_usd || 1200)}</span>
          </div>
          <div
            className={`text-lg font-bold font-mono mt-1 ${
              (status?.today_total_pnl_usd || 0) >= 0 ? "text-emerald-400" : "text-rose-400"
            }`}
          >
            {status ? fmtUsd(status.today_total_pnl_usd, true) : "$0.00"}
          </div>
          <div className="mt-1.5 h-1.5 w-full rounded-full bg-slate-800 overflow-hidden">
            <div
              className="h-full bg-rose-500 transition-all"
              style={{ width: `${lossRatioPct}%` }}
            />
          </div>
        </div>

        {/* Open Structures */}
        <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3.5">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">
            Active Open Structures
          </div>
          <div className="text-lg font-bold font-mono mt-1">
            {status?.open_structures.length || 0} / {cfg?.max_concurrent_positions || 3}
          </div>
          <div className="text-[11px] text-slate-400">
            Realized {fmtUsd(status?.today_realized_pnl_usd || 0, true)} · Open{" "}
            {fmtUsd(status?.today_unrealized_pnl_usd || 0, true)}
          </div>
        </div>
      </div>

      {/* Active Open Structures Table */}
      <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2 text-sm font-bold">
            <ShieldCheck className="h-4 w-4 text-emerald-400" />
            <span>Open Strategy Structures (Live ThetaData Mark-to-Market)</span>
          </div>
          <span className="text-xs text-slate-400">
            Hold-to-expiry SPXW/XSP spreads auto cash-settle at 15:00 CST
          </span>
        </div>

        {!status || status.open_structures.length === 0 ? (
          <div className="rounded-lg border border-slate-800/70 bg-[#070b11] p-6 text-center text-xs text-slate-500">
            No active open execution structures right now.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
                <tr>
                  <th className="py-2 pr-3">Env</th>
                  <th className="py-2 pr-3">Desk / Tranche</th>
                  <th className="py-2 pr-3">Structure &amp; Legs</th>
                  <th className="py-2 pr-3">Entry</th>
                  <th className="py-2 pr-3">Live Mark</th>
                  <th className="py-2 pr-3">Unrealized P&amp;L</th>
                  <th className="py-2 pr-3">Max Risk</th>
                  <th className="py-2 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono">
                {status.open_structures.map((st) => (
                  <tr key={st.structure_id}>
                    <td className="py-2.5 pr-3">
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-bold">
                        {st.env}
                      </span>
                    </td>
                    <td className="py-2.5 pr-3 font-sans">
                      <div className="font-semibold text-slate-100">{st.source_tag}</div>
                      <div className="text-[11px] text-slate-500">{st.tranche_key}</div>
                    </td>
                    <td className="py-2.5 pr-3">
                      <div>
                        {st.qty}x {st.instrument} ({st.order_side})
                      </div>
                      <div className="text-[11px] text-slate-400">{fmtLegsCompact(st.legs)}</div>
                    </td>
                    <td className="py-2.5 pr-3">{fmtUsd(st.entry_price)}</td>
                    <td className="py-2.5 pr-3">
                      {st.current_mark != null ? fmtUsd(st.current_mark) : "--"}
                    </td>
                    <td
                      className={`py-2.5 pr-3 font-bold ${
                        st.unrealized_pnl_usd >= 0 ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {fmtUsd(st.unrealized_pnl_usd, true)}
                    </td>
                    <td className="py-2.5 pr-3">{fmtUsd(st.max_risk_usd)}</td>
                    <td className="py-2.5 text-right font-sans">
                      <button
                        disabled={busy || st.status === "CLOSING"}
                        onClick={() => void handleCloseStructure(st.structure_id)}
                        className="rounded-md border border-rose-500/40 bg-rose-500/15 hover:bg-rose-500/30 disabled:opacity-40 px-2.5 py-1 text-[11px] font-semibold text-rose-200"
                      >
                        {st.status === "CLOSING" ? "Closing..." : "Close Now"}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Two-Column Configuration: Guardrails & Smart Walk + Desk Routing Matrix */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        {/* Left: Risk Circuit Breakers & Smart Mid-Walk */}
        <div className="xl:col-span-5 rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-4">
          <div className="flex items-center gap-2 text-sm font-bold">
            <Sliders className="h-4 w-4 text-sky-400" />
            <span>Hard Circuit Breakers &amp; Smart Mid-Walk</span>
          </div>

          <div className="grid grid-cols-2 gap-3 text-xs">
            <label className="space-y-1">
              <span className="text-slate-400">Max Risk / Trade ($)</span>
              <input
                type="number"
                value={riskPerTrade}
                onChange={(e) => setRiskPerTrade(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-400">Max Daily Loss Stop ($)</span>
              <input
                type="number"
                value={dailyLoss}
                onChange={(e) => setDailyLoss(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-400">Max Open Structures</span>
              <input
                type="number"
                value={maxConcurrent}
                onChange={(e) => setMaxConcurrent(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-400">Default Contracts (Qty)</span>
              <input
                type="number"
                value={defaultQty}
                onChange={(e) => setDefaultQty(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-400">Walk Step Interval (s)</span>
              <input
                type="number"
                value={walkStepSec}
                onChange={(e) => setWalkStepSec(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-400">Walk Order TTL (s)</span>
              <input
                type="number"
                value={walkTtlSec}
                onChange={(e) => setWalkTtlSec(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-400">Max Slippage (% Spread)</span>
              <input
                type="number"
                value={slippagePct}
                onChange={(e) => setSlippagePct(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-400">Max Bid-Ask Width (%)</span>
              <input
                type="number"
                value={maxSpreadPct}
                onChange={(e) => setMaxSpreadPct(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
          </div>

          <button
            disabled={busy}
            onClick={() =>
              void patchConfig(
                {
                  max_risk_per_trade_usd: riskPerTrade,
                  max_daily_loss_usd: dailyLoss,
                  max_concurrent_positions: maxConcurrent,
                  default_qty: defaultQty,
                  walk_step_seconds: walkStepSec,
                  walk_ttl_seconds: walkTtlSec,
                  max_slippage_pct_of_spread: slippagePct,
                  max_spread_pct: maxSpreadPct,
                },
                "Saved risk circuit breakers & Smart Mid-Walk parameters"
              )
            }
            className="w-full rounded-lg bg-sky-500 hover:bg-sky-400 disabled:opacity-50 py-2 text-xs font-bold text-slate-950"
          >
            Save Risk Guardrails &amp; Walk Settings
          </button>
        </div>

        {/* Right: Strategy Routing Matrix */}
        <div className="xl:col-span-7 rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-sm font-bold">Strategy Routing Allowlist</div>
            <div className="flex items-center gap-1.5">
              {(
                [
                  { id: "FIVE_K_CHALLENGE", label: "5K Challenge Top-6" },
                  { id: "THREE_K_CHALLENGE", label: "3K Challenge Top-6" },
                ] as { id: ExecutionPreset; label: string }[]
              ).map((pr) => (
                <button
                  key={pr.id}
                  disabled={busy}
                  onClick={() =>
                    void patchConfig({ preset: pr.id }, `Loaded ${pr.label} allowlist`)
                  }
                  className={`rounded-md border px-2.5 py-1 text-xs font-semibold ${
                    cfg?.preset === pr.id
                      ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-300"
                      : "border-slate-700 bg-slate-900 text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {pr.label}
                </button>
              ))}
            </div>
          </div>

          <div className="max-h-[340px] overflow-y-auto divide-y divide-slate-800/60 pr-1">
            {(status?.available_desks || []).map((d) => (
              <div
                key={d.source_tag}
                className="py-2 flex flex-wrap items-center justify-between gap-2 text-xs"
              >
                <label className="flex items-center gap-2.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={d.enabled}
                    onChange={() => handleToggleDesk(d)}
                    className="h-4 w-4 accent-emerald-500 rounded"
                  />
                  <div>
                    <span className="font-semibold text-slate-100">{d.label}</span>
                    <span className="ml-2 font-mono text-[10px] text-slate-500">
                      {d.source_tag}
                    </span>
                  </div>
                </label>

                <div className="flex items-center gap-2">
                  <select
                    value={d.instrument_override || ""}
                    onChange={(e) =>
                      handleDeskOverride(
                        d,
                        d.qty,
                        e.target.value ? (e.target.value as ExecutionInstrument) : null
                      )
                    }
                    className="rounded border border-slate-700 bg-[#070b11] px-2 py-1 text-[11px] text-slate-200"
                  >
                    <option value="">Default ({cfg?.default_instrument || "SPXW"})</option>
                    <option value="SPXW">SPXW</option>
                    <option value="XSP">XSP (1/10)</option>
                  </select>
                  <input
                    type="number"
                    min={1}
                    max={50}
                    value={d.qty}
                    onChange={(e) =>
                      handleDeskOverride(d, Number(e.target.value), d.instrument_override)
                    }
                    className="w-14 rounded border border-slate-700 bg-[#070b11] px-2 py-1 font-mono text-[11px] text-slate-100"
                  />
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Order Walk & Risk Verdict Audit Blotter */}
      <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
        <div className="flex items-center justify-between border-b border-slate-800 pb-2.5">
          <div className="flex items-center gap-2">
            <button
              onClick={() => setBlotterTab("ORDERS")}
              className={`rounded-md px-3 py-1 text-xs font-bold ${
                blotterTab === "ORDERS"
                  ? "bg-slate-800 text-white"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Order Walk Blotter ({status?.recent_orders.length || 0})
            </button>
            <button
              onClick={() => setBlotterTab("INTENTS")}
              className={`rounded-md px-3 py-1 text-xs font-bold ${
                blotterTab === "INTENTS"
                  ? "bg-slate-800 text-white"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Signal &amp; Risk Gate Audit ({status?.recent_intents.length || 0})
            </button>
          </div>
        </div>

        {blotterTab === "ORDERS" ? (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
                <tr>
                  <th className="py-2 pr-3">Time</th>
                  <th className="py-2 pr-3">Env</th>
                  <th className="py-2 pr-3">Desk</th>
                  <th className="py-2 pr-3">Action / Legs</th>
                  <th className="py-2 pr-3">Mid → Limit → Fill</th>
                  <th className="py-2 pr-3">Walk Step</th>
                  <th className="py-2">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono">
                {(status?.recent_orders || []).map((od) => (
                  <tr key={od.client_order_id}>
                    <td className="py-2 pr-3 text-slate-400">{od.updated_at.slice(11, 19)}Z</td>
                    <td className="py-2 pr-3">{od.env}</td>
                    <td className="py-2 pr-3 font-sans font-semibold">{od.source_tag}</td>
                    <td className="py-2 pr-3">
                      <span
                        className={
                          od.action === "OPEN" ? "text-emerald-300 mr-1.5" : "text-amber-300 mr-1.5"
                        }
                      >
                        {od.action}
                      </span>
                      {od.qty}x {od.instrument} {fmtLegsCompact(od.legs)}
                    </td>
                    <td className="py-2 pr-3">
                      {fmtUsd(od.initial_mid)} → {fmtUsd(od.current_limit_price)} →{" "}
                      <strong>
                        {od.filled_avg_price != null ? fmtUsd(od.filled_avg_price) : "--"}
                      </strong>
                    </td>
                    <td className="py-2 pr-3">#{od.walk_step}</td>
                    <td className="py-2 font-sans">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                          od.status === "FILLED"
                            ? "bg-emerald-500/20 text-emerald-300"
                            : od.status === "REJECTED" || od.status === "CANCELED"
                            ? "bg-rose-500/20 text-rose-300"
                            : "bg-sky-500/20 text-sky-300"
                        }`}
                      >
                        {od.status}
                      </span>
                      <span className="ml-2 text-[11px] text-slate-400">{od.status_detail}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
                <tr>
                  <th className="py-2 pr-3">Time</th>
                  <th className="py-2 pr-3">Mode</th>
                  <th className="py-2 pr-3">Desk</th>
                  <th className="py-2 pr-3">Contract &amp; Legs</th>
                  <th className="py-2 pr-3">Risk</th>
                  <th className="py-2">Verdict</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono">
                {(status?.recent_intents || []).map((it) => (
                  <tr key={it.intent_id}>
                    <td className="py-2 pr-3 text-slate-400">{it.created_at.slice(11, 19)}Z</td>
                    <td className="py-2 pr-3">{it.mode}</td>
                    <td className="py-2 pr-3 font-sans font-semibold">{it.source_tag}</td>
                    <td className="py-2 pr-3">
                      {it.action} {it.qty}x {it.instrument} ({it.order_side}){" "}
                      {fmtLegsCompact(it.legs)}
                    </td>
                    <td className="py-2 pr-3">{fmtUsd(it.max_risk_usd)}</td>
                    <td className="py-2 font-sans">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                          it.verdict.startsWith("BLOCKED") || it.verdict.startsWith("EXPIRED")
                            ? "bg-rose-500/20 text-rose-300"
                            : "bg-emerald-500/20 text-emerald-300"
                        }`}
                      >
                        {it.verdict}
                      </span>
                      <span className="ml-2 text-[11px] text-slate-400">{it.verdict_detail}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Confirmation Modal for LIVE Mode */}
      {confirmLiveModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4">
          <div className="max-w-md w-full rounded-xl border border-emerald-500/50 bg-[#0b111b] p-5 space-y-4">
            <div className="flex items-center gap-2.5 text-base font-bold text-emerald-300">
              <ShieldAlert className="h-5 w-5 text-emerald-400" />
              <span>Arm LIVE Real-Money Alpaca Execution?</span>
            </div>
            <p className="text-xs text-slate-300 leading-relaxed">
              Switching to <strong>LIVE</strong> will route real-money{" "}
              <strong>{cfg?.default_instrument}</strong> orders to{" "}
              <code>api.alpaca.markets</code> whenever enabled desks fire during RTH, subject to
              your <strong>{fmtUsd(cfg?.max_risk_per_trade_usd || 1000)}</strong> per-trade cap and{" "}
              <strong>-{fmtUsd(cfg?.max_daily_loss_usd || 1200)}</strong> daily loss circuit
              breaker.
            </p>
            <div className="flex justify-end gap-2">
              <button
                onClick={() => setConfirmLiveModal(false)}
                className="rounded-lg border border-slate-700 bg-slate-800 px-3.5 py-1.5 text-xs font-semibold"
              >
                Cancel
              </button>
              <button
                onClick={() => {
                  setConfirmLiveModal(false);
                  void patchConfig({ mode: "LIVE" }, "ARMED LIVE ALPACA EXECUTION");
                }}
                className="rounded-lg bg-emerald-500 hover:bg-emerald-400 px-4 py-1.5 text-xs font-bold text-slate-950"
              >
                Confirm &amp; Arm LIVE
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Confirmation Modal for Emergency Flatten All */}
      {confirmFlattenModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4">
          <div className="max-w-md w-full rounded-xl border border-rose-500/70 bg-[#0b111b] p-5 space-y-4">
            <div className="flex items-center gap-2.5 text-base font-bold text-rose-300">
              <AlertOctagon className="h-5 w-5 text-rose-400" />
              <span>Emergency Halt &amp; Flatten All?</span>
            </div>
            <p className="text-xs text-slate-300 leading-relaxed">
              This will immediately disarm execution to <strong>OFF</strong>, cancel all open
              working orders, and submit closing orders for all open positions in the active Alpaca
              environment.
            </p>
            <div className="flex justify-end gap-2">
              <button
                onClick={() => setConfirmFlattenModal(false)}
                className="rounded-lg border border-slate-700 bg-slate-800 px-3.5 py-1.5 text-xs font-semibold"
              >
                Cancel
              </button>
              <button
                onClick={() => void handleFlattenAll()}
                className="rounded-lg bg-rose-600 hover:bg-rose-500 px-4 py-1.5 text-xs font-bold text-white"
              >
                HALT &amp; FLATTEN NOW
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
