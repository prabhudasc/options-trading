"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { API_BASE, readApiError } from "@/lib/apiClient";
import {
  Activity,
  AlertOctagon,
  AlertTriangle,
  CheckCircle2,
  Clock,
  KeyRound,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Sliders,
  Target,
  Wallet,
  Wifi,
  WifiOff,
  XCircle,
  Zap,
} from "lucide-react";

type AccountLane = "5K" | "3K";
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
  account_lane: AccountLane;
  mode: ExecutionMode;
  preset: ExecutionPreset;
  default_instrument: ExecutionInstrument;
  default_qty: number;
  require_approval: boolean;
  email_notifications_enabled: boolean;
  approval_ttl_seconds: number;
  starting_capital_usd: number;
  max_deployed_pct: number;
  max_risk_per_trade_usd: number;
  max_daily_loss_usd: number;
  max_concurrent_positions: number;
  max_spread_pct: number;
  max_quote_age_seconds: number;
  resting_tp_enabled: boolean;
  urgent_exit_max_retries: number;
  walk_step_seconds: number;
  walk_ttl_seconds: number;
  max_slippage_pct_of_spread: number;
  ledger_reset_at?: string | null;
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
  account_lane: AccountLane;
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
  quote_age_seconds?: number | null;
  urgent_marketable: boolean;
  verdict: string;
  verdict_detail: string;
  headline: string;
  structure_id?: string | null;
}

interface ExecutionOrderRecord {
  client_order_id: string;
  alpaca_order_id?: string | null;
  account_lane: AccountLane;
  session_date: string;
  tranche_key: string;
  order_role: "ENTRY" | "RESTING_TP" | "EXIT";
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
  max_risk_usd: number;
  filled_avg_price?: number | null;
  filled_qty: number;
  walk_step: number;
  retry_round: number;
  status: string;
  status_detail: string;
  created_at: string;
  updated_at: string;
}

interface ExecutionStructureRecord {
  structure_id: string;
  account_lane: AccountLane;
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
  resting_tp_order_id?: string | null;
  resting_tp_alpaca_id?: string | null;
  resting_tp_price?: number | null;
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
  account_lane: AccountLane;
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
  challenge_starting_capital_usd: number;
  challenge_cumulative_pnl_usd: number;
  challenge_equity_usd: number;
  max_deployed_cap_usd: number;
  current_deployed_risk_usd: number;
  remaining_deployed_cap_usd: number;
  last_readiness_check_at?: string | null;
  last_readiness_ok: boolean;
  last_readiness_detail: string;
  open_structures: ExecutionStructureRecord[];
  pending_approvals: ExecutionIntentRecord[];
  recent_orders: ExecutionOrderRecord[];
  recent_intents: ExecutionIntentRecord[];
  available_desks: ExecutionDeskRule[];
}

interface ExecutionMultiStatusResponse {
  lanes: Record<AccountLane, ExecutionStatusResponse>;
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

function modeBadgeCls(m: ExecutionMode): string {
  if (m === "LIVE") return "border-emerald-400/60 bg-emerald-500/20 text-emerald-200";
  if (m === "PAPER") return "border-sky-400/60 bg-sky-500/20 text-sky-200";
  if (m === "SHADOW") return "border-indigo-400/60 bg-indigo-500/20 text-indigo-200";
  return "border-slate-700 bg-slate-800/80 text-slate-400";
}

export default function AlpacaExecutionPage() {
  const [activeLane, setActiveLane] = useState<AccountLane>("5K");
  const [multi, setMulti] = useState<ExecutionMultiStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [blotterTab, setBlotterTab] = useState<"ORDERS" | "INTENTS">("ORDERS");
  const [confirmLiveModal, setConfirmLiveModal] = useState(false);
  const [confirmFlattenModal, setConfirmFlattenModal] = useState(false);
  const [nowEpochMs, setNowEpochMs] = useState<number>(() => Date.now());

  // Editable guardrail form state synced per activeLane
  const [startingCap, setStartingCap] = useState<number>(5000);
  const [maxDeployedPct, setMaxDeployedPct] = useState<number>(60);
  const [riskPerTrade, setRiskPerTrade] = useState<number>(1600);
  const [dailyLoss, setDailyLoss] = useState<number>(1200);
  const [maxConcurrent, setMaxConcurrent] = useState<number>(3);
  const [defaultQty, setDefaultQty] = useState<number>(1);
  const [maxSpreadPct, setMaxSpreadPct] = useState<number>(35);
  const [maxQuoteAgeSec, setMaxQuoteAgeSec] = useState<number>(15);
  const [restingTpEnabled, setRestingTpEnabled] = useState<boolean>(true);
  const [urgentRetries, setUrgentRetries] = useState<number>(3);
  const [walkStepSec, setWalkStepSec] = useState<number>(4);
  const [walkTtlSec, setWalkTtlSec] = useState<number>(20);
  const [slippagePct, setSlippagePct] = useState<number>(100);
  const [formSyncedKey, setFormSyncedKey] = useState<string | null>(null);
  const [qtyDrafts, setQtyDrafts] = useState<Record<string, string>>({});
  const fetchSeqRef = useRef(0);
  const toastTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const showToast = useCallback((message: string, durationMs = 4000) => {
    if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
    setToast(message);
    toastTimerRef.current = setTimeout(() => {
      setToast(null);
      toastTimerRef.current = null;
    }, durationMs);
  }, []);

  useEffect(() => {
    return () => {
      if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const q = new URLSearchParams(window.location.search).get("lane");
    if (q && q.toUpperCase() === "3K") {
      setActiveLane("3K");
    } else if (q && q.toUpperCase() === "5K") {
      setActiveLane("5K");
    }
  }, []);

  const fetchStatus = useCallback(async () => {
    const seq = ++fetchSeqRef.current;
    try {
      const res = await fetch(`${API_BASE}/api/execution/multi-status`, { cache: "no-store" });
      if (!res.ok) {
        throw new Error(await readApiError(res, `HTTP ${res.status}`));
      }
      const json = (await res.json()) as ExecutionMultiStatusResponse;
      if (seq !== fetchSeqRef.current) return;
      setMulti(json);
      setError(null);
    } catch (err) {
      if (seq !== fetchSeqRef.current) return;
      setError(err instanceof Error ? err.message : "Failed to fetch Alpaca execution status");
    } finally {
      if (seq === fetchSeqRef.current) setLoading(false);
    }
  }, []);

  const status: ExecutionStatusResponse | null = multi?.lanes?.[activeLane] ?? null;

  useEffect(() => {
    if (!status) return;
    const syncKey = `${activeLane}:${status.config.updated_at || "initial"}`;
    if (syncKey !== formSyncedKey) {
      setStartingCap(status.config.starting_capital_usd);
      setMaxDeployedPct(status.config.max_deployed_pct);
      setRiskPerTrade(status.config.max_risk_per_trade_usd);
      setDailyLoss(status.config.max_daily_loss_usd);
      setMaxConcurrent(status.config.max_concurrent_positions);
      setDefaultQty(status.config.default_qty);
      setMaxSpreadPct(status.config.max_spread_pct);
      setMaxQuoteAgeSec(status.config.max_quote_age_seconds);
      setRestingTpEnabled(status.config.resting_tp_enabled);
      setUrgentRetries(status.config.urgent_exit_max_retries);
      setWalkStepSec(status.config.walk_step_seconds);
      setWalkTtlSec(status.config.walk_ttl_seconds);
      setSlippagePct(status.config.max_slippage_pct_of_spread);
      setFormSyncedKey(syncKey);
    }
  }, [activeLane, status, formSyncedKey]);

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
        const res = await fetch(`${API_BASE}/api/execution/config?lane=${activeLane}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(patch),
        });
        if (!res.ok) {
          throw new Error(await readApiError(res, `HTTP ${res.status}`));
        }
        await fetchStatus();
        if (msg) {
          showToast(`[${activeLane} Lane] ${msg}`, 4000);
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to update execution configuration");
      } finally {
        setBusy(false);
      }
    },
    [activeLane, fetchStatus, showToast]
  );

  const handleModeClick = (nextMode: ExecutionMode) => {
    if (nextMode === "LIVE" && status?.config.mode !== "LIVE") {
      setConfirmLiveModal(true);
      return;
    }
    void patchConfig({ mode: nextMode }, `Execution mode switched to ${nextMode}`);
  };

  const handleApprove = async (intentId: string, laneOverride?: AccountLane) => {
    const ln = laneOverride || activeLane;
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/execution/approvals/${encodeURIComponent(intentId)}/approve?lane=${ln}`,
        { method: "POST" }
      );
      if (!res.ok) {
        throw new Error(await readApiError(res, `HTTP ${res.status}`));
      }
      showToast(`[${ln} Lane] Approved & re-priced live off ThetaData OPRA`, 4000);
      await fetchStatus();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Approval failed");
    } finally {
      setBusy(false);
    }
  };

  const handleReject = async (intentId: string, laneOverride?: AccountLane) => {
    const ln = laneOverride || activeLane;
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/execution/approvals/${encodeURIComponent(intentId)}/reject?lane=${ln}`,
        { method: "POST" }
      );
      if (!res.ok) {
        throw new Error(await readApiError(res, `HTTP ${res.status}`));
      }
      showToast(`[${ln} Lane] Approval ticket dismissed`, 3000);
      await fetchStatus();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to reject approval ticket");
    } finally {
      setBusy(false);
    }
  };

  const handleCloseStructure = async (structureId: string) => {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/execution/structures/${encodeURIComponent(structureId)}/close?lane=${activeLane}`,
        { method: "POST" }
      );
      if (!res.ok) {
        throw new Error(await readApiError(res, `HTTP ${res.status}`));
      }
      showToast(`[${activeLane} Lane] Closing order submitted (resting TP auto-cleared if present)`, 4000);
      await fetchStatus();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Close order failed");
    } finally {
      setBusy(false);
    }
  };

  const handleFlatten = async (scope: AccountLane | "ALL") => {
    setConfirmFlattenModal(false);
    setBusy(true);
    setError(null);
    try {
      const q = scope === "ALL" ? "" : `?lane=${scope}`;
      const res = await fetch(`${API_BASE}/api/execution/flatten-all${q}`, { method: "POST" });
      if (!res.ok) {
        throw new Error(await readApiError(res, `HTTP ${res.status}`));
      }
      const out = await res.json();
      if (out.ok === false) {
        setError(out.detail || "Emergency Flatten encountered broker errors");
      } else {
        showToast(out.detail || "Emergency Halt & Flatten executed", 6000);
      }
      await fetchStatus();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Flatten failed");
    } finally {
      setBusy(false);
    }
  };

  const handleResetBreaker = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/execution/circuit-breaker/reset?lane=${activeLane}`, {
        method: "POST",
      });
      if (!res.ok) {
        throw new Error(await readApiError(res, `HTTP ${res.status}`));
      }
      showToast(`[${activeLane} Lane] Daily loss circuit breaker reset`, 4000);
      await fetchStatus();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to reset circuit breaker");
    } finally {
      setBusy(false);
    }
  };

  const handleResetLedger = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/execution/ledger/reset?lane=${activeLane}`, {
        method: "POST",
      });
      if (!res.ok) {
        throw new Error(await readApiError(res, `HTTP ${res.status}`));
      }
      showToast(
        `[${activeLane} Lane] Challenge Ledger baseline reset to ${fmtUsd(
          status?.config.starting_capital_usd || (activeLane === "5K" ? 5000 : 3000)
        )}`,
        4000
      );
      await fetchStatus();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to reset Challenge Ledger");
    } finally {
      setBusy(false);
    }
  };

  const handleReadinessCheck = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/execution/readiness/check?lane=${activeLane}`, {
        method: "POST",
      });
      if (!res.ok) {
        throw new Error(await readApiError(res, `HTTP ${res.status}`));
      }
      const st = (await res.json()) as ExecutionStatusResponse;
      showToast(
        `[${activeLane} Readiness] ${st.last_readiness_ok ? "PASS" : "WARNING"}: ${st.last_readiness_detail}`,
        6000
      );
      await fetchStatus();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Readiness check failed");
    } finally {
      setBusy(false);
    }
  };

  const handleToggleDesk = (desk: ExecutionDeskRule) => {
    if (!status || busy) return;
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
    if (!status || busy || !Number.isFinite(qty)) return;
    const clampedQty = Math.min(50, Math.max(1, Math.round(qty)));
    const nextOverrides = {
      ...status.config.desk_overrides,
      [desk.source_tag]: {
        ...desk,
        qty: clampedQty,
        instrument_override: instOverride,
      },
    };
    void patchConfig({ desk_overrides: nextOverrides }, `Updated ${desk.source_tag} sizing/instrument`);
  };

  const commitDeskQtyDraft = (desk: ExecutionDeskRule) => {
    const key = `${activeLane}:${desk.source_tag}`;
    const raw = qtyDrafts[key];
    setQtyDrafts((prev) => {
      const next = { ...prev };
      delete next[key];
      return next;
    });
    if (raw === undefined) return;
    const parsed = Number(raw.trim());
    if (!Number.isFinite(parsed) || parsed < 1) return;
    const clamped = Math.min(50, Math.max(1, Math.round(parsed)));
    if (clamped !== desk.qty) {
      handleDeskOverride(desk, clamped, desk.instrument_override);
    }
  };

  const cfg = status?.config;
  const acct = status?.active_account;

  const lossRatioPct = useMemo(() => {
    if (!status || !cfg || status.today_total_pnl_usd >= 0) return 0;
    return Math.min(
      100,
      (Math.abs(status.today_total_pnl_usd) / Math.max(1, cfg.max_daily_loss_usd)) * 100
    );
  }, [status, cfg]);

  const deployedRatioPct = useMemo(() => {
    if (!status || status.max_deployed_cap_usd <= 0) return 0;
    return Math.min(
      100,
      (status.current_deployed_risk_usd / Math.max(1, status.max_deployed_cap_usd)) * 100
    );
  }, [status]);

  return (
    <div className="min-h-screen bg-[#070b11] text-slate-100 p-4 md:p-6 space-y-5">
      {/* Header & Global Controls */}
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800/90 pb-4">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <Zap className="h-6 w-6 text-emerald-400" />
            <h1 className="text-xl md:text-2xl font-bold tracking-tight">
              Alpaca Dual-Account Execution Cockpit
            </h1>
            <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-300">
              1 ThetaData OPRA Feed → Parallel 5K &amp; 3K Alpaca Accounts
            </span>
          </div>
          <p className="text-xs md:text-sm text-slate-400 mt-1">
            Race-Proof `mleg` Execution · 60% Challenge Ledger Cap · 15s OPRA Freshness Gate · Resting +200% TP &amp; 3-Round Urgent Exit Escalation · 08:25 CST Pre-Market Self-Check
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            disabled={busy}
            onClick={() => void handleReadinessCheck()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/10 hover:bg-sky-500/20 px-3 py-2 text-xs font-semibold text-sky-200"
          >
            <Activity className="h-3.5 w-3.5" />
            Check {activeLane} Readiness
          </button>

          <button
            onClick={() => void fetchStatus()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-[#0b111b] px-3 py-2 text-xs font-medium hover:bg-slate-800"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>

          <button
            disabled={busy}
            onClick={() => setConfirmFlattenModal(true)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/70 bg-rose-600 hover:bg-rose-500 px-3.5 py-2 text-xs font-bold text-white shadow-lg shadow-rose-950/50"
          >
            <AlertOctagon className="h-4 w-4" />
            HALT &amp; FLATTEN
          </button>
        </div>
      </div>

      {/* Dual-Lane Account Selector Cards (5K & 3K Side-by-Side Live Overview) */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
        {(["5K", "3K"] as AccountLane[]).map((ln) => {
          const st = multi?.lanes?.[ln];
          const isSelected = activeLane === ln;
          const ac = st?.active_account;
          const m = st?.config.mode || "OFF";
          const accentBorder = isSelected
            ? ln === "5K"
              ? "border-emerald-500/70 bg-emerald-950/20 shadow-lg shadow-emerald-950/30"
              : "border-amber-500/70 bg-amber-950/20 shadow-lg shadow-amber-950/30"
            : "border-slate-800 bg-[#0b111b] hover:border-slate-700";

          return (
            <button
              key={ln}
              type="button"
              onClick={() => setActiveLane(ln)}
              className={`w-full text-left rounded-xl border-2 p-4 transition-all space-y-2.5 ${accentBorder}`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    className={`rounded-md px-2 py-0.5 text-xs font-extrabold ${
                      ln === "5K"
                        ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
                        : "bg-amber-500/20 text-amber-300 border border-amber-500/40"
                    }`}
                  >
                    {ln} CHALLENGE ACCOUNT
                  </span>
                  <span className="text-xs text-slate-400 font-mono">
                    {st?.config.default_qty || 1}x {st?.config.default_instrument || "SPXW"}
                  </span>
                  {st?.daily_halt_tripped && (
                    <span className="rounded bg-rose-500/25 border border-rose-500/50 px-1.5 py-0.5 text-[10px] font-bold text-rose-200">
                      BREAKER HALT
                    </span>
                  )}
                  {(st?.pending_approvals.length || 0) > 0 && (
                    <span className="rounded bg-amber-500/25 border border-amber-400/60 px-1.5 py-0.5 text-[10px] font-bold text-amber-200 animate-pulse">
                      {st?.pending_approvals.length} APPROVAL
                    </span>
                  )}
                </div>

                <span className={`rounded-md border px-2.5 py-0.5 text-xs font-bold ${modeBadgeCls(m)}`}>
                  MODE: {m}
                </span>
              </div>

              <div className="grid grid-cols-3 gap-2 text-xs pt-1">
                <div>
                  <div className="text-[10px] uppercase text-slate-400">Challenge Ledger</div>
                  <div className="font-mono font-bold text-slate-100">
                    {st ? fmtUsd(st.challenge_equity_usd) : ln === "5K" ? "$5,000.00" : "$3,000.00"}
                  </div>
                  <div className="text-[10px] text-slate-500 font-mono">
                    Cum {st ? fmtUsd(st.challenge_cumulative_pnl_usd, true) : "+$0.00"}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] uppercase text-slate-400">Deployed (60% Cap)</div>
                  <div className="font-mono font-bold text-sky-300">
                    {st
                      ? `${fmtUsd(st.current_deployed_risk_usd)} / ${fmtUsd(st.max_deployed_cap_usd)}`
                      : "--"}
                  </div>
                  <div className="text-[10px] text-slate-500">
                    {st?.open_structures.length || 0}/{st?.config.max_concurrent_positions || (ln === "5K" ? 3 : 2)} open pos
                  </div>
                </div>
                <div>
                  <div className="text-[10px] uppercase text-slate-400">Today P&amp;L / Broker</div>
                  <div
                    className={`font-mono font-bold ${
                      (st?.today_total_pnl_usd || 0) >= 0 ? "text-emerald-400" : "text-rose-400"
                    }`}
                  >
                    {st ? fmtUsd(st.today_total_pnl_usd, true) : "$0.00"}
                  </div>
                  <div className="text-[10px] text-slate-500 truncate">
                    {ac?.connected
                      ? `Acct #${ac.account_number} · L${ac.options_approved_level}${ac.ws_connected ? " · WSS" : ""}`
                      : st?.paper_configured
                      ? "Keys Ready"
                      : `Set ALPACA_${ln}_PAPER_*`}
                  </div>
                </div>
              </div>
            </button>
          );
        })}
      </div>

      {/* Active Lane Control Toolbar */}
      <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3.5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2 text-xs font-bold">
          <span
            className={`h-2.5 w-2.5 rounded-full ${
              activeLane === "5K" ? "bg-emerald-400" : "bg-amber-400"
            }`}
          />
          <span>Configuring Active Lane: {activeLane} Challenge Account</span>
          {status?.last_readiness_detail && (
            <span
              className={`ml-2 rounded px-2 py-0.5 text-[11px] font-normal border ${
                status.last_readiness_ok
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                  : "border-rose-500/40 bg-rose-500/15 text-rose-200"
              }`}
            >
              {status.last_readiness_detail}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* 4-State Mode Bar */}
          <div className="flex rounded-lg border border-slate-800 bg-[#070b11] p-1">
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

          {/* Instrument Selector */}
          <div className="flex rounded-lg border border-slate-800 bg-[#070b11] p-1">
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
            className={`rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${
              cfg?.require_approval
                ? "border-amber-500/50 bg-amber-500/15 text-amber-200"
                : "border-slate-800 bg-[#070b11] text-slate-400 hover:text-slate-200"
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
            className={`rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${
              cfg?.email_notifications_enabled
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-200"
                : "border-slate-800 bg-[#070b11] text-slate-400 hover:text-slate-200"
            }`}
          >
            {cfg?.email_notifications_enabled ? "Gmail Receipts: ON" : "Gmail Receipts: OFF"}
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
                {activeLane} DAILY LOSS CIRCUIT BREAKER TRIPPED
              </div>
              <div className="text-xs text-rose-300/90">{status.daily_halt_reason}</div>
            </div>
          </div>
          <button
            disabled={busy}
            onClick={() => void handleResetBreaker()}
            className="rounded-lg border border-rose-400/50 bg-rose-900/60 hover:bg-rose-800 disabled:opacity-50 px-3 py-1.5 text-xs font-semibold text-rose-100"
          >
            Reset {activeLane} Circuit Breaker
          </button>
        </div>
      )}

      {/* Orphan Broker Positions Warning */}
      {acct && acct.orphan_broker_symbols.length > 0 && (
        <div className="rounded-xl border border-amber-500/50 bg-amber-500/10 p-3.5 text-xs text-amber-200 flex items-center gap-2.5">
          <AlertTriangle className="h-4 w-4 text-amber-400 shrink-0" />
          <span>
            <strong>Unmapped {activeLane} Alpaca Option Legs Detected:</strong>{" "}
            {acct.orphan_broker_symbols.join(", ")} (held in Alpaca outside active `zdte_*` structures; strike-collision guard still protects them).
          </span>
        </div>
      )}

      {/* Pending 1-Click Approvals Queue */}
      {status && status.pending_approvals.length > 0 && (
        <div className="rounded-xl border-2 border-amber-400/70 bg-amber-950/30 p-4 space-y-3">
          <div className="flex items-center gap-2 text-sm font-bold text-amber-200">
            <Clock className="h-4 w-4 text-amber-400 animate-pulse" />
            <span>
              {activeLane} Pending 1-Click Approvals ({status.pending_approvals.length}) — Re-Prices Live on Click
            </span>
          </div>
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
            {status.pending_approvals.map((p) => {
              const expMs = p.expires_at ? Date.parse(p.expires_at) : nowEpochMs + 60000;
              const remSec = Number.isFinite(expMs)
                ? Math.max(0, Math.round((expMs - nowEpochMs) / 1000))
                : 0;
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
                    <div className="text-xs text-slate-200 font-mono">{fmtLegsCompact(p.legs)}</div>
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

      {/* 6-Card Account, Challenge Ledger & Circuit Breaker Strip */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3">
        {/* Server .env Key Status */}
        <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3.5 space-y-1.5">
          <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-slate-400">
            <span>{activeLane} `.env` Keys</span>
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

        {/* Challenge Ledger Equity */}
        <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3.5">
          <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-slate-400">
            <span>{activeLane} Challenge Ledger</span>
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleResetLedger()}
              title="Reset cumulative Challenge Ledger baseline to Starting Capital"
              className="text-slate-400 hover:text-emerald-300"
            >
              <RotateCcw className="h-3.5 w-3.5" />
            </button>
          </div>
          <div className="text-lg font-bold font-mono mt-1 text-emerald-300">
            {status ? fmtUsd(status.challenge_equity_usd) : "--"}
          </div>
          <div className="text-[11px] text-slate-400 font-mono">
            Base {fmtUsd(status?.challenge_starting_capital_usd || 5000)} · Cum{" "}
            {fmtUsd(status?.challenge_cumulative_pnl_usd || 0, true)}
          </div>
        </div>

        {/* 60% Deployed Capital Cap */}
        <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3.5">
          <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-slate-400">
            <span>Deployed ({cfg?.max_deployed_pct || 60}% Cap)</span>
            <Wallet className="h-3.5 w-3.5 text-sky-400" />
          </div>
          <div className="text-sm font-bold font-mono mt-1.5 text-sky-300">
            {status
              ? `${fmtUsd(status.current_deployed_risk_usd)} / ${fmtUsd(status.max_deployed_cap_usd)}`
              : "--"}
          </div>
          <div className="mt-1.5 h-1.5 w-full rounded-full bg-slate-800 overflow-hidden">
            <div
              className="h-full bg-sky-400 transition-all"
              style={{ width: `${deployedRatioPct}%` }}
            />
          </div>
        </div>

        {/* Alpaca Broker Equity & Buying Power */}
        <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3.5">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">
            Broker {acct?.env || "PAPER"} Buying Power
          </div>
          <div className="text-lg font-bold font-mono mt-1">
            {acct?.connected ? fmtUsd(acct.options_buying_power) : "--"}
          </div>
          <div className="text-[11px] text-slate-400 truncate">
            {acct?.connected
              ? `Acct #${acct.account_number || "--"} · L${acct.options_approved_level}`
              : acct?.error || `Set ALPACA_${activeLane}_PAPER_*`}
          </div>
        </div>

        {/* Today's P&L vs Daily Loss Stop */}
        <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3.5">
          <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-slate-400">
            <span>Today&apos;s P&amp;L</span>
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
            Open Structures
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
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-sm font-bold">
            <ShieldCheck className="h-4 w-4 text-emerald-400" />
            <span>{activeLane} Open Strategy Structures (Live ThetaData Mark-to-Market)</span>
          </div>
          <span className="text-xs text-slate-400">
            Primary 10:30 Strangle auto-places resting +200% TP on Alpaca · Hold-to-close spreads settle at 15:00 CST
          </span>
        </div>

        {!status || status.open_structures.length === 0 ? (
          <div className="rounded-lg border border-slate-800/70 bg-[#070b11] p-6 text-center text-xs text-slate-500">
            No active open execution structures on {activeLane} lane right now.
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
                  <th className="py-2 pr-3">Resting TP</th>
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
                    <td className="py-2.5 pr-3 font-sans">
                      {st.resting_tp_price ? (
                        <span className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300">
                          <Target className="h-2.5 w-2.5" />
                          +200% @ {fmtUsd(st.resting_tp_price)}
                        </span>
                      ) : (
                        <span className="text-[11px] text-slate-500">15:00 Cash</span>
                      )}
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
        {/* Left: Risk Circuit Breakers, Challenge Ledger & Smart Mid-Walk */}
        <div className="xl:col-span-5 rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-4">
          <div className="flex items-center gap-2 text-sm font-bold">
            <Sliders className="h-4 w-4 text-sky-400" />
            <span>{activeLane} Guardrails, 60% Ledger &amp; Exit Resilience</span>
          </div>

          <div className="grid grid-cols-2 gap-3 text-xs">
            <label className="space-y-1">
              <span className="text-slate-400">Challenge Base Capital ($)</span>
              <input
                type="number"
                value={startingCap}
                onChange={(e) => setStartingCap(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-400">Max Total Deployed (%)</span>
              <input
                type="number"
                value={maxDeployedPct}
                onChange={(e) => setMaxDeployedPct(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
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
              <span className="text-slate-400">Locked Contracts (Qty)</span>
              <input
                type="number"
                value={defaultQty}
                onChange={(e) => setDefaultQty(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-400">OPRA Freshness Gate (s)</span>
              <input
                type="number"
                value={maxQuoteAgeSec}
                onChange={(e) => setMaxQuoteAgeSec(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-400">Urgent Exit Retry Rounds</span>
              <input
                type="number"
                min={0}
                max={5}
                value={urgentRetries}
                onChange={(e) => setUrgentRetries(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-400">Walk Step / TTL (s)</span>
              <div className="grid grid-cols-2 gap-1.5">
                <input
                  type="number"
                  value={walkStepSec}
                  onChange={(e) => setWalkStepSec(Number(e.target.value))}
                  className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2 py-1.5 font-mono text-slate-100"
                />
                <input
                  type="number"
                  value={walkTtlSec}
                  onChange={(e) => setWalkTtlSec(Number(e.target.value))}
                  className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2 py-1.5 font-mono text-slate-100"
                />
              </div>
            </label>
            <label className="space-y-1">
              <span className="text-slate-400">Max Spread (%) / Slip (%)</span>
              <div className="grid grid-cols-2 gap-1.5">
                <input
                  type="number"
                  value={maxSpreadPct}
                  onChange={(e) => setMaxSpreadPct(Number(e.target.value))}
                  className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2 py-1.5 font-mono text-slate-100"
                />
                <input
                  type="number"
                  value={slippagePct}
                  onChange={(e) => setSlippagePct(Number(e.target.value))}
                  className="w-full rounded-lg border border-slate-700 bg-[#070b11] px-2 py-1.5 font-mono text-slate-100"
                />
              </div>
            </label>
          </div>

          <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer pt-1">
            <input
              type="checkbox"
              checked={restingTpEnabled}
              onChange={(e) => setRestingTpEnabled(e.target.checked)}
              className="h-4 w-4 accent-emerald-500 rounded"
            />
            <span>
              Auto-place Resting <strong>+200% TP Limit Order</strong> on Alpaca for Primary 10:30 Strangle (auto-cancels before `BE_LOCK`)
            </span>
          </label>

          <button
            disabled={busy}
            onClick={() =>
              void patchConfig(
                {
                  starting_capital_usd: startingCap,
                  max_deployed_pct: maxDeployedPct,
                  max_risk_per_trade_usd: riskPerTrade,
                  max_daily_loss_usd: dailyLoss,
                  max_concurrent_positions: maxConcurrent,
                  default_qty: defaultQty,
                  max_quote_age_seconds: maxQuoteAgeSec,
                  resting_tp_enabled: restingTpEnabled,
                  urgent_exit_max_retries: urgentRetries,
                  walk_step_seconds: walkStepSec,
                  walk_ttl_seconds: walkTtlSec,
                  max_slippage_pct_of_spread: slippagePct,
                  max_spread_pct: maxSpreadPct,
                },
                "Saved guardrails, 60% Challenge Ledger & exit resilience settings"
              )
            }
            className="w-full rounded-lg bg-sky-500 hover:bg-sky-400 disabled:opacity-50 py-2 text-xs font-bold text-slate-950"
          >
            Save {activeLane} Risk Guardrails &amp; Exit Settings
          </button>
        </div>

        {/* Right: Strategy Routing Matrix */}
        <div className="xl:col-span-7 rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-bold">{activeLane} Strategy Routing Allowlist</div>
              <div className="text-[11px] text-slate-400">
                1:1 Challenge Tranche Parity Active: `VERTICAL_DESK V1` excluded; `3K` preset trades `ME Strangle 14:45 Bonus` only
              </div>
            </div>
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

          <div className="max-h-[380px] overflow-y-auto divide-y divide-slate-800/60 pr-1">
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
                    disabled={busy}
                    value={d.instrument_override || ""}
                    onChange={(e) =>
                      handleDeskOverride(
                        d,
                        d.qty,
                        e.target.value ? (e.target.value as ExecutionInstrument) : null
                      )
                    }
                    className="rounded border border-slate-700 bg-[#070b11] px-2 py-1 text-[11px] text-slate-200 disabled:opacity-50"
                  >
                    <option value="">Default ({cfg?.default_instrument || "SPXW"})</option>
                    <option value="SPXW">SPXW</option>
                    <option value="XSP">XSP (1/10)</option>
                  </select>
                  <input
                    type="number"
                    min={1}
                    max={50}
                    disabled={busy}
                    value={qtyDrafts[`${activeLane}:${d.source_tag}`] ?? String(d.qty)}
                    onChange={(e) =>
                      setQtyDrafts((prev) => ({
                        ...prev,
                        [`${activeLane}:${d.source_tag}`]: e.target.value,
                      }))
                    }
                    onBlur={() => commitDeskQtyDraft(d)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.currentTarget.blur();
                      } else if (e.key === "Escape") {
                        setQtyDrafts((prev) => {
                          const next = { ...prev };
                          delete next[`${activeLane}:${d.source_tag}`];
                          return next;
                        });
                      }
                    }}
                    title="Press Enter or blur to commit contract quantity"
                    className="w-14 rounded border border-slate-700 bg-[#070b11] px-2 py-1 font-mono text-[11px] text-slate-100 disabled:opacity-50"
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
              {activeLane} Order Walk Blotter ({status?.recent_orders.length || 0})
            </button>
            <button
              onClick={() => setBlotterTab("INTENTS")}
              className={`rounded-md px-3 py-1 text-xs font-bold ${
                blotterTab === "INTENTS"
                  ? "bg-slate-800 text-white"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              {activeLane} Signal &amp; Risk Gate Audit ({status?.recent_intents.length || 0})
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
                  <th className="py-2 pr-3">Role / Legs</th>
                  <th className="py-2 pr-3">Mid → Limit → Fill</th>
                  <th className="py-2 pr-3">Walk</th>
                  <th className="py-2">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono">
                {(status?.recent_orders || []).map((od) => (
                  <tr key={od.client_order_id}>
                    <td className="py-2 pr-3 text-slate-400">{od.updated_at.slice(11, 19)}Z</td>
                    <td className="py-2 pr-3">{od.env}</td>
                    <td className="py-2 pr-3 font-sans font-semibold">
                      {od.source_tag}
                      {od.tranche_key && od.tranche_key !== "PRIMARY" && (
                        <span className="ml-1 text-[10px] text-slate-500">({od.tranche_key})</span>
                      )}
                    </td>
                    <td className="py-2 pr-3">
                      <span
                        className={
                          od.order_role === "RESTING_TP"
                            ? "text-cyan-300 mr-1.5"
                            : od.action === "OPEN"
                            ? "text-emerald-300 mr-1.5"
                            : "text-amber-300 mr-1.5"
                        }
                      >
                        {od.order_role === "RESTING_TP"
                          ? "RESTING_TP"
                          : od.retry_round > 0
                          ? `EXIT_R${od.retry_round}`
                          : od.action}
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
              <span>Arm LIVE Real-Money Execution on {activeLane} Account?</span>
            </div>
            <p className="text-xs text-slate-300 leading-relaxed">
              Switching <strong>{activeLane}</strong> to <strong>LIVE</strong> will route real-money{" "}
              <strong>{cfg?.default_instrument}</strong> orders to{" "}
              <code>api.alpaca.markets</code> whenever enabled {activeLane} desks fire during RTH,
              subject to your <strong>{fmtUsd(status?.max_deployed_cap_usd || 3000)}</strong> (60%
              Challenge Ledger) deployed cap and{" "}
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
                Confirm &amp; Arm {activeLane} LIVE
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Confirmation Modal for Emergency Flatten */}
      {confirmFlattenModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4">
          <div className="max-w-lg w-full rounded-xl border border-rose-500/70 bg-[#0b111b] p-5 space-y-4">
            <div className="flex items-center gap-2.5 text-base font-bold text-rose-300">
              <AlertOctagon className="h-5 w-5 text-rose-400" />
              <span>Emergency Halt &amp; Flatten</span>
            </div>
            <p className="text-xs text-slate-300 leading-relaxed">
              Choose whether to disarm and flatten only the currently selected{" "}
              <strong>{activeLane} Challenge Account</strong>, or halt and flatten{" "}
              <strong>BOTH (5K + 3K)</strong> accounts simultaneously.
            </p>
            <div className="flex flex-wrap justify-end gap-2">
              <button
                onClick={() => setConfirmFlattenModal(false)}
                className="rounded-lg border border-slate-700 bg-slate-800 px-3.5 py-1.5 text-xs font-semibold"
              >
                Cancel
              </button>
              <button
                onClick={() => void handleFlatten(activeLane)}
                className="rounded-lg border border-amber-500/60 bg-amber-600 hover:bg-amber-500 px-3.5 py-1.5 text-xs font-bold text-slate-950"
              >
                Flatten {activeLane} Only
              </button>
              <button
                onClick={() => void handleFlatten("ALL")}
                className="rounded-lg bg-rose-600 hover:bg-rose-500 px-4 py-1.5 text-xs font-bold text-white"
              >
                HALT &amp; FLATTEN BOTH (5K + 3K)
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
