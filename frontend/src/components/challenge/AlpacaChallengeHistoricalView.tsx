"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  FileSpreadsheet,
  Filter,
  Loader2,
  Play,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  SlidersHorizontal,
  TrendingUp,
  Zap,
} from "lucide-react";
import { Last30mEquityChart } from "@/components/Last30mEquityChart";
import { exportTradesToExcel } from "@/lib/exportExcel";
import {
  CHALLENGE_PROFILES,
  isProfileHistoricalTrade,
  type ChallengeProfileId,
} from "@/lib/challengeProfiles";
import {
  defaultGuardrailsForProfile,
  runAlpacaGuardrailReplay,
  type AlpacaGuardrailsParams,
  type AlpacaInstrument,
} from "@/lib/alpacaHistoricalReplay";
import type {
  ConsolidatedBacktestResponse,
  ConsolidatedStrategyId,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type RangePreset = "1M" | "3M" | "6M" | "1Y" | "ALL";
type TradeFilter = "ALL" | "WINS" | "LOSSES";
type ExecStatusFilter = "EXECUTED" | "BLOCKED" | "ALL";
type LedgerMode = "MONTHLY_RESET" | "CUMULATIVE";
type SortOrder = "NEWEST" | "OLDEST";

function fmtUsd(val: number, decimals = 0): string {
  const abs = Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  return `${val >= 0 ? "+" : "-"}$${abs}`;
}

function fmtRisk(val: number): string {
  return `$${Math.round(val).toLocaleString("en-US")}`;
}

function fmtBalance(val: number): string {
  const rounded = Math.round(val);
  const abs = Math.abs(rounded).toLocaleString("en-US");
  return rounded < 0 ? `-$${abs}` : `$${abs}`;
}

function subtractMonthsIso(endIso: string, months: number): string {
  const [y, m, d] = endIso.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1 - months, d));
  return dt.toISOString().slice(0, 10);
}

interface AlpacaStatusConfigSlice {
  config?: Partial<AlpacaGuardrailsParams> & { mode?: string; preset?: string };
}

export function AlpacaChallengeHistoricalView({
  profileId,
}: {
  profileId: ChallengeProfileId;
}) {
  const profile = CHALLENGE_PROFILES[profileId];
  const isFiveK = profileId === "5K";

  // Date & Backtest Controls (identical to Historical screen)
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [preset, setPreset] = useState<RangePreset>("ALL");
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [rawData, setRawData] = useState<ConsolidatedBacktestResponse | null>(null);

  // Saved vs. What-If Alpaca Guardrails
  const [savedGuardrails, setSavedGuardrails] = useState<AlpacaGuardrailsParams>(() =>
    defaultGuardrailsForProfile(profileId)
  );
  const [guardrails, setGuardrails] = useState<AlpacaGuardrailsParams>(() =>
    defaultGuardrailsForProfile(profileId)
  );
  const [alpacaMode, setAlpacaMode] = useState<string>("OFF");
  const [guardrailsSynced, setGuardrailsSynced] = useState<boolean>(false);
  const [showWhatIf, setShowWhatIf] = useState<boolean>(true);

  // View & Filter Controls
  const [ledgerMode, setLedgerMode] = useState<LedgerMode>("CUMULATIVE");
  const [selectedStrategy, setSelectedStrategy] = useState<ConsolidatedStrategyId | "ALL">("ALL");
  const [tradeFilter, setTradeFilter] = useState<TradeFilter>("ALL");
  const [execFilter, setExecFilter] = useState<ExecStatusFilter>("EXECUTED");
  const [sortOrder, setSortOrder] = useState<SortOrder>("NEWEST");

  const didInitRef = useRef(false);

  const isWhatIfDirty = useMemo(
    () => JSON.stringify(guardrails) !== JSON.stringify(savedGuardrails),
    [guardrails, savedGuardrails]
  );

  // 1. Hydrate live saved Guardrails from /api/execution/status?lane={3K|5K}
  const loadSavedGuardrails = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/execution/status?lane=${profileId}`, {
        cache: "no-store",
      });
      if (!res.ok) return;
      const json = (await res.json()) as AlpacaStatusConfigSlice;
      const c = json?.config;
      if (!c) return;
      const def = defaultGuardrailsForProfile(profileId);
      const merged: AlpacaGuardrailsParams = {
        starting_capital_usd: Number(c.starting_capital_usd ?? def.starting_capital_usd),
        max_deployed_pct: Number(c.max_deployed_pct ?? def.max_deployed_pct),
        max_risk_per_trade_usd: Number(c.max_risk_per_trade_usd ?? def.max_risk_per_trade_usd),
        max_daily_loss_usd: Number(c.max_daily_loss_usd ?? def.max_daily_loss_usd),
        max_concurrent_positions: Number(c.max_concurrent_positions ?? def.max_concurrent_positions),
        max_spread_pct: Number(c.max_spread_pct ?? def.max_spread_pct),
        max_slippage_pct_of_spread: Number(
          c.max_slippage_pct_of_spread ?? def.max_slippage_pct_of_spread
        ),
        walk_step_seconds: Number(c.walk_step_seconds ?? def.walk_step_seconds),
        walk_ttl_seconds: Number(c.walk_ttl_seconds ?? def.walk_ttl_seconds),
        urgent_exit_max_retries: Number(c.urgent_exit_max_retries ?? def.urgent_exit_max_retries),
        resting_tp_enabled: Boolean(c.resting_tp_enabled ?? def.resting_tp_enabled),
        default_instrument: (c.default_instrument === "XSP" ? "XSP" : "SPXW") as AlpacaInstrument,
        default_qty: Math.max(1, Number(c.default_qty ?? def.default_qty)),
        enabled_desks:
          Array.isArray(c.enabled_desks) && c.enabled_desks.length > 0
            ? c.enabled_desks
            : def.enabled_desks,
        desk_overrides: c.desk_overrides ?? {},
      };
      setSavedGuardrails(merged);
      setGuardrails(merged);
      setAlpacaMode(String(c.mode || "OFF"));
      setGuardrailsSynced(true);
    } catch {
      // Fallback to profile defaults if backend unreachable
    }
  }, [profileId]);

  // 2. Fetch Consolidated Historical Backtest Trades
  const runBacktest = useCallback(async (sIso?: string, eIso?: string) => {
    setLoading(true);
    setError(null);
    try {
      const payload: Record<string, unknown> = { ticker: "SPX" };
      if (sIso) payload.start_date = sIso;
      if (eIso) payload.end_date = eIso;
      const res = await fetch(`${API_BASE}/api/consolidated-alerts/backtest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const txt = await res.text();
        throw new Error(txt || `HTTP ${res.status}`);
      }
      const data = (await res.json()) as ConsolidatedBacktestResponse;
      setRawData(data);
      if (!sIso && data.available_start_date) setStartDate(data.available_start_date);
      if (!eIso && data.available_end_date) setEndDate(data.available_end_date);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load historical backtest.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (didInitRef.current) return;
    didInitRef.current = true;
    void loadSavedGuardrails();
    void runBacktest();
  }, [loadSavedGuardrails, runBacktest]);

  const applyPreset = (p: RangePreset) => {
    setPreset(p);
    if (!rawData?.available_end_date) return;
    const end = rawData.available_end_date;
    let start = rawData.available_start_date || "";
    if (p === "1M") start = subtractMonthsIso(end, 1);
    else if (p === "3M") start = subtractMonthsIso(end, 3);
    else if (p === "6M") start = subtractMonthsIso(end, 6);
    else if (p === "1Y") start = subtractMonthsIso(end, 12);
    if (rawData.available_start_date && start < rawData.available_start_date) {
      start = rawData.available_start_date;
    }
    setStartDate(start);
    setEndDate(end);
    void runBacktest(start, end);
  };

  // 3. Filter Consolidated Trades strictly to this Challenge Profile (exact 1:1 tranche parity)
  const profileTrades = useMemo(() => {
    if (!rawData?.trades) return [];
    return rawData.trades.filter((t) => isProfileHistoricalTrade(profile, t));
  }, [rawData, profile]);

  // 4. Replay Chronologically under Alpaca Guardrails, 60% Ledger & Slippage
  const replay = useMemo(
    () => runAlpacaGuardrailReplay(profileTrades, guardrails, ledgerMode),
    [profileTrades, guardrails, ledgerMode]
  );

  // 5. Filtered Blotter Rows
  const visibleTrades = useMemo(() => {
    let list =
      execFilter === "EXECUTED"
        ? replay.executedTrades
        : execFilter === "BLOCKED"
        ? replay.blockedTrades
        : replay.allEvaluated;

    if (selectedStrategy !== "ALL") {
      list = list.filter((t) => t.strategy_id === selectedStrategy);
    }
    if (tradeFilter === "WINS") {
      list = list.filter((t) => t.alpaca_pnl > 0);
    } else if (tradeFilter === "LOSSES") {
      list = list.filter((t) => t.alpaca_pnl <= 0);
    }
    return sortOrder === "NEWEST" ? [...list].reverse() : list;
  }, [replay, execFilter, selectedStrategy, tradeFilter, sortOrder]);

  const handleExportExcel = () => {
    const excelTrades = visibleTrades.map((t) => ({
      ...t,
      max_risk_contract: t.scaled_risk_usd,
      limit_pnl: t.scaled_limit_pnl,
      natural_pnl: t.alpaca_pnl,
      detail_note:
        t.execution_status === "BLOCKED"
          ? `[${t.block_code}] ${t.block_detail || ""}`
          : `[EXECUTED ${t.applied_qty}x ${t.applied_instrument}] ${t.detail_note || ""}`,
      monthly_balance_nat: t.monthly_balance_alpaca,
      cumulative_balance_nat: t.cumulative_balance_alpaca,
    }));
    exportTradesToExcel({
      filenamePrefix: `${profile.csvPrefix}_alpaca_guardrails`,
      startDate: startDate || undefined,
      endDate: endDate || undefined,
      trades: excelTrades,
      includeBalanceColumns: true,
    });
  };

  const g = replay.guardrailed;
  const u = replay.unconstrained;
  const pnlDelta = g.total_pnl - u.total_pnl;
  const ddDelta = g.max_drawdown - u.max_drawdown;

  return (
    <div className="mx-auto max-w-[1600px] space-y-5 p-4 md:p-6">
      {/* Header */}
      <div className="flex flex-col gap-3 rounded-xl border border-slate-800/80 bg-slate-900/70 p-4 md:flex-row md:items-center md:justify-between">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <span
              className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wider ${
                isFiveK
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                  : "border-amber-500/40 bg-amber-500/10 text-amber-300"
              }`}
            >
              <Zap className="h-3.5 w-3.5" />
              {profile.shortTag} Alpaca Historical
            </span>
            <span className="rounded-md border border-slate-700/80 bg-slate-800/70 px-2 py-0.5 text-[11px] font-mono text-slate-300">
              Lane Mode: {alpacaMode}
            </span>
            {guardrailsSynced && (
              <span className="inline-flex items-center gap-1 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[11px] text-emerald-300">
                <ShieldCheck className="h-3 w-3" />
                Synced with {profile.shortTag} Guardrails
              </span>
            )}
            {isWhatIfDirty && (
              <span className="inline-flex items-center gap-1 rounded-md border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 text-[11px] font-semibold text-sky-300">
                What-If Override Active (Non-Destructive)
              </span>
            )}
          </div>
          <h1 className="mt-1.5 text-xl font-bold text-slate-100">
            {profile.name} — Alpaca Guardrails Historical Backtest
          </h1>
          <p className="mt-0.5 text-xs text-slate-400">
            Replays your {profile.shortTag} Challenge desks chronologically through your{" "}
            <strong className="text-slate-200">
              {profile.shortTag} Guardrails, {guardrails.max_deployed_pct}% Ledger &amp; Exit Resilience
            </strong>{" "}
            rules (Per-Trade Cap, Daily Loss Stop, Max Concurrent, {guardrails.max_deployed_pct}%
            Dynamic Equity Cap, Spread Sanity &amp; Smart Walk Slippage).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/alpaca-execution"
            className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-medium text-sky-300 hover:bg-sky-500/20"
          >
            <Zap className="h-3.5 w-3.5" />
            Edit Live {profile.shortTag} Guardrails
          </Link>
          <button
            type="button"
            onClick={() => setShowWhatIf((v) => !v)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
          >
            <SlidersHorizontal className="h-3.5 w-3.5" />
            {showWhatIf ? "Hide What-If Controls" : "Show What-If Controls"}
          </button>
        </div>
      </div>

      {/* Date Range & Backtest Controls (1:1 parity with Historical screen) */}
      <div className="flex flex-wrap items-end justify-between gap-3 rounded-xl border border-slate-800/80 bg-slate-900/60 p-3.5">
        <div className="flex flex-wrap items-end gap-2.5">
          <div>
            <label className="mb-1 block text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Range Preset
            </label>
            <div className="flex rounded-lg border border-slate-700/80 bg-slate-950/60 p-0.5">
              {(["1M", "3M", "6M", "1Y", "ALL"] as RangePreset[]).map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => applyPreset(p)}
                  className={`rounded-md px-2.5 py-1 text-xs font-semibold transition ${
                    preset === p
                      ? "bg-amber-500/20 text-amber-300"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {p}
                </button>
              ))}
            </div>
          </div>

          <div>
            <label className="mb-1 block text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Start Date
            </label>
            <input
              type="date"
              value={startDate}
              onChange={(e) => setStartDate(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-slate-200"
            />
          </div>
          <div>
            <label className="mb-1 block text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              End Date
            </label>
            <input
              type="date"
              value={endDate}
              onChange={(e) => setEndDate(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-slate-200"
            />
          </div>

          <button
            type="button"
            disabled={loading}
            onClick={() => void runBacktest(startDate, endDate)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
          >
            {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
            Run Backtest
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Monthly Reset vs Cumulative Ledger Toggle */}
          <div className="flex rounded-lg border border-slate-700/80 bg-slate-950/60 p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setLedgerMode("CUMULATIVE")}
              className={`rounded-md px-2.5 py-1 font-medium ${
                ledgerMode === "CUMULATIVE"
                  ? "bg-emerald-500/20 text-emerald-300"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Cumulative Equity
            </button>
            <button
              type="button"
              onClick={() => setLedgerMode("MONTHLY_RESET")}
              className={`rounded-md px-2.5 py-1 font-medium ${
                ledgerMode === "MONTHLY_RESET"
                  ? "bg-amber-500/20 text-amber-300"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Monthly Reset
            </button>
          </div>

          <button
            type="button"
            onClick={handleExportExcel}
            disabled={visibleTrades.length === 0}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-40"
          >
            <FileSpreadsheet className="h-3.5 w-3.5 text-emerald-400" />
            Export Excel
          </button>
        </div>
      </div>

      {/* Interactive Non-Destructive What-If Guardrails Bar */}
      {showWhatIf && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-4">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-200">
              <ShieldCheck className="h-4 w-4 text-emerald-400" />
              {profile.shortTag} Guardrails, {guardrails.max_deployed_pct}% Ledger &amp; Exit Resilience Parameters
            </div>
            <div className="flex items-center gap-2 text-[11px] text-slate-400">
              <span>
                Walk: {guardrails.walk_step_seconds}s / {guardrails.walk_ttl_seconds}s TTL · Urgent
                Retries: {guardrails.urgent_exit_max_retries}x · Resting +200% TP:{" "}
                {guardrails.resting_tp_enabled ? "ON" : "OFF"}
              </span>
              {isWhatIfDirty && (
                <button
                  type="button"
                  onClick={() => setGuardrails(savedGuardrails)}
                  className="inline-flex items-center gap-1 rounded-md border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 text-[11px] font-semibold text-sky-300 hover:bg-sky-500/25"
                >
                  <RotateCcw className="h-3 w-3" />
                  Reset to Saved {profile.shortTag} Config
                </button>
              )}
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-8">
            <div>
              <label className="mb-1 block text-[10px] font-medium uppercase text-slate-400">
                Starting Capital ($)
              </label>
              <input
                type="number"
                min={500}
                step={500}
                value={guardrails.starting_capital_usd}
                onChange={(e) =>
                  setGuardrails((prev) => ({
                    ...prev,
                    starting_capital_usd: Math.max(500, Number(e.target.value) || 0),
                  }))
                }
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs font-mono text-slate-100"
              />
            </div>

            <div>
              <label className="mb-1 block text-[10px] font-medium uppercase text-slate-400">
                Max Deployed (%)
              </label>
              <input
                type="number"
                min={10}
                max={100}
                step={5}
                value={guardrails.max_deployed_pct}
                onChange={(e) =>
                  setGuardrails((prev) => ({
                    ...prev,
                    max_deployed_pct: Math.min(100, Math.max(10, Number(e.target.value) || 60)),
                  }))
                }
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs font-mono text-slate-100"
              />
            </div>

            <div>
              <label className="mb-1 block text-[10px] font-medium uppercase text-slate-400">
                Max Risk / Trade ($)
              </label>
              <input
                type="number"
                min={100}
                step={50}
                value={guardrails.max_risk_per_trade_usd}
                onChange={(e) =>
                  setGuardrails((prev) => ({
                    ...prev,
                    max_risk_per_trade_usd: Math.max(50, Number(e.target.value) || 0),
                  }))
                }
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs font-mono text-slate-100"
              />
            </div>

            <div>
              <label className="mb-1 block text-[10px] font-medium uppercase text-slate-400">
                Daily Loss Stop ($)
              </label>
              <input
                type="number"
                min={100}
                step={50}
                value={guardrails.max_daily_loss_usd}
                onChange={(e) =>
                  setGuardrails((prev) => ({
                    ...prev,
                    max_daily_loss_usd: Math.max(50, Number(e.target.value) || 0),
                  }))
                }
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs font-mono text-slate-100"
              />
            </div>

            <div>
              <label className="mb-1 block text-[10px] font-medium uppercase text-slate-400">
                Max Concurrent Pos
              </label>
              <input
                type="number"
                min={1}
                max={10}
                value={guardrails.max_concurrent_positions}
                onChange={(e) =>
                  setGuardrails((prev) => ({
                    ...prev,
                    max_concurrent_positions: Math.max(1, Number(e.target.value) || 1),
                  }))
                }
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs font-mono text-slate-100"
              />
            </div>

            <div>
              <label className="mb-1 block text-[10px] font-medium uppercase text-slate-400">
                Slippage Cap (%)
              </label>
              <input
                type="number"
                min={0}
                max={100}
                step={10}
                value={guardrails.max_slippage_pct_of_spread}
                onChange={(e) =>
                  setGuardrails((prev) => ({
                    ...prev,
                    max_slippage_pct_of_spread: Math.min(
                      100,
                      Math.max(0, Number(e.target.value) || 0)
                    ),
                  }))
                }
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs font-mono text-slate-100"
              />
            </div>

            <div>
              <label className="mb-1 block text-[10px] font-medium uppercase text-slate-400">
                Max Spread (%)
              </label>
              <input
                type="number"
                min={5}
                max={100}
                step={5}
                value={guardrails.max_spread_pct}
                onChange={(e) =>
                  setGuardrails((prev) => ({
                    ...prev,
                    max_spread_pct: Math.min(100, Math.max(5, Number(e.target.value) || 35)),
                  }))
                }
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs font-mono text-slate-100"
              />
            </div>

            <div>
              <label className="mb-1 block text-[10px] font-medium uppercase text-slate-400">
                Instrument / Qty
              </label>
              <div className="flex gap-1">
                <select
                  value={guardrails.default_instrument}
                  onChange={(e) =>
                    setGuardrails((prev) => ({
                      ...prev,
                      default_instrument: (e.target.value === "XSP"
                        ? "XSP"
                        : "SPXW") as AlpacaInstrument,
                    }))
                  }
                  className="w-full rounded-md border border-slate-700 bg-slate-950 px-1.5 py-1 text-xs font-mono text-slate-100"
                >
                  <option value="SPXW">SPXW</option>
                  <option value="XSP">XSP</option>
                </select>
                <input
                  type="number"
                  min={1}
                  max={10}
                  value={guardrails.default_qty}
                  onChange={(e) =>
                    setGuardrails((prev) => ({
                      ...prev,
                      default_qty: Math.max(1, Number(e.target.value) || 1),
                    }))
                  }
                  className="w-12 rounded-md border border-slate-700 bg-slate-950 px-1.5 py-1 text-xs font-mono text-slate-100"
                />
              </div>
            </div>
          </div>
        </div>
      )}

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-300">
          {error}
        </div>
      )}

      {/* Unconstrained vs. Alpaca-Guardrailed Comparison KPI Strip */}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-6">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Alpaca Net P&amp;L ({guardrails.max_slippage_pct_of_spread}% Slip)
          </div>
          <div
            className={`mt-1 text-xl font-bold font-mono ${
              g.total_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
            }`}
          >
            {fmtUsd(g.total_pnl)}
          </div>
          <div className="mt-1 text-[11px] text-slate-400">
            Unconstrained: <span className="font-mono text-slate-300">{fmtUsd(u.total_pnl)}</span> (
            <span className={pnlDelta >= 0 ? "text-emerald-400" : "text-amber-300"}>
              {fmtUsd(pnlDelta)}
            </span>
            )
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Executed / Blocked Trades
          </div>
          <div className="mt-1 text-xl font-bold font-mono text-slate-100">
            {g.trades}{" "}
            <span className="text-sm font-normal text-amber-400">
              / {replay.blockedTrades.length} blocked
            </span>
          </div>
          <div className="mt-1 text-[11px] text-slate-400">
            Pass Rate:{" "}
            <span className="font-mono text-slate-200">
              {replay.allEvaluated.length > 0
                ? `${((g.trades / replay.allEvaluated.length) * 100).toFixed(1)}%`
                : "0%"}
            </span>
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Win Rate vs. BE %
          </div>
          <div className="mt-1 text-xl font-bold font-mono text-emerald-300">
            {g.win_rate_pct.toFixed(1)}%
          </div>
          <div className="mt-1 text-[11px] text-slate-400">
            BE: <span className="font-mono text-slate-200">{g.breakeven_wr_pct.toFixed(1)}%</span> ·
            PF: <span className="font-mono text-emerald-300">{g.profit_factor.toFixed(2)}</span>
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Max Drawdown
          </div>
          <div className="mt-1 text-xl font-bold font-mono text-rose-400">
            -{fmtRisk(g.max_drawdown)}
          </div>
          <div className="mt-1 text-[11px] text-slate-400">
            Unconstrained: -{fmtRisk(u.max_drawdown)} (
            <span className={ddDelta <= 0 ? "text-emerald-400" : "text-rose-400"}>
              {ddDelta <= 0 ? `saved ${fmtRisk(Math.abs(ddDelta))}` : `+${fmtRisk(ddDelta)}`}
            </span>
            )
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Peak Deployed Risk
          </div>
          <div className="mt-1 text-xl font-bold font-mono text-sky-300">
            {fmtRisk(g.peak_concurrent_risk)}
          </div>
          <div className="mt-1 text-[11px] text-slate-400">
            Max {g.peak_concurrent_pos} pos · Unc: {fmtRisk(u.peak_concurrent_risk)} (
            {u.peak_concurrent_pos} pos)
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Ending Equity / ROI
          </div>
          <div className="mt-1 text-xl font-bold font-mono text-emerald-300">
            {fmtBalance(g.final_equity)}
          </div>
          <div className="mt-1 text-[11px] text-slate-400">
            ROI: <span className="font-mono text-emerald-300">{g.final_roi_pct >= 0 ? "+" : ""}{g.final_roi_pct.toFixed(1)}%</span> · Exp:{" "}
            <span className="font-mono text-slate-200">{fmtUsd(g.expectancy)}</span>
          </div>
        </div>
      </div>

      {/* Blocked-Trade Audit Funnel */}
      <div className="rounded-xl border border-slate-800/80 bg-slate-900/70 p-4">
        <div className="mb-3 flex items-center justify-between">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-200">
            <ShieldAlert className="h-4 w-4 text-amber-400" />
            Guardrail Blocked-Trade Audit Funnel
          </div>
          <span className="text-[11px] text-slate-400">
            Negative blocked P&amp;L = Guardrail <strong className="text-emerald-300">saved money</strong>{" "}
            · Positive = missed profit
          </span>
        </div>
        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
          {replay.funnel.map((f) => (
            <div
              key={f.code}
              className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5"
            >
              <div className="text-[11px] font-semibold text-slate-300">{f.label}</div>
              <div className="mt-1 flex items-baseline justify-between">
                <span className="text-lg font-bold font-mono text-amber-300">
                  {f.blocked_count}
                </span>
                <span className="text-[10px] font-mono text-slate-400">
                  {f.blocked_wins}W / {f.blocked_losses}L
                </span>
              </div>
              <div className="mt-0.5 text-[11px] font-mono">
                {f.blocked_count === 0 ? (
                  <span className="text-slate-500">No blocks</span>
                ) : f.blocked_net_pnl <= 0 ? (
                  <span className="text-emerald-400">
                    Saved {fmtRisk(Math.abs(f.blocked_net_pnl))}
                  </span>
                ) : (
                  <span className="text-amber-300">
                    Missed {fmtUsd(f.blocked_net_pnl)}
                  </span>
                )}
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Equity Curve */}
      <div className="rounded-xl border border-slate-800/80 bg-slate-900/70 p-4">
        <div className="mb-2 flex items-center justify-between">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-200">
            <TrendingUp className="h-4 w-4 text-emerald-400" />
            Alpaca-Guardrailed Equity Curve (Limit vs. {guardrails.max_slippage_pct_of_spread}% Slippage Fill)
          </div>
          <span className="text-[11px] text-slate-400">
            {replay.equityCurve.length} active trading days
          </span>
        </div>
        <Last30mEquityChart points={replay.equityCurve} />
      </div>

      {/* Strategy Attribution Table */}
      <div className="rounded-xl border border-slate-800/80 bg-slate-900/70 p-4">
        <div className="mb-3 text-xs font-semibold uppercase tracking-wider text-slate-200">
          Desk Attribution Under {profile.shortTag} Alpaca Guardrails
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-slate-800 text-[10px] uppercase tracking-wider text-slate-400">
                <th className="py-2 pr-3">Strategy</th>
                <th className="px-2 py-2 text-right">Executed</th>
                <th className="px-2 py-2 text-right">Blocked</th>
                <th className="px-2 py-2 text-right">Win %</th>
                <th className="px-2 py-2 text-right">Alpaca P&amp;L</th>
                <th className="px-2 py-2 text-right">Limit P&amp;L</th>
                <th className="px-2 py-2 text-right">PF</th>
                <th className="px-2 py-2 text-right">Max DD</th>
                <th className="pl-2 py-2 text-right">Avg Risk</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60 font-mono">
              {replay.attribution.map((row) => (
                <tr key={row.strategy_id} className="hover:bg-slate-800/40">
                  <td className="py-2 pr-3 font-sans font-semibold text-slate-200">
                    {row.strategy_id}
                  </td>
                  <td className="px-2 py-2 text-right text-slate-200">{row.executed}</td>
                  <td className="px-2 py-2 text-right text-amber-300">{row.blocked}</td>
                  <td className="px-2 py-2 text-right text-slate-200">
                    {row.win_rate_pct.toFixed(1)}%
                  </td>
                  <td
                    className={`px-2 py-2 text-right font-semibold ${
                      row.alpaca_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                    }`}
                  >
                    {fmtUsd(row.alpaca_pnl)}
                  </td>
                  <td className="px-2 py-2 text-right text-slate-400">
                    {fmtUsd(row.limit_pnl)}
                  </td>
                  <td className="px-2 py-2 text-right text-emerald-300">{row.pf.toFixed(2)}</td>
                  <td className="px-2 py-2 text-right text-rose-400">-{fmtRisk(row.max_dd)}</td>
                  <td className="pl-2 py-2 text-right text-slate-300">{fmtRisk(row.avg_risk)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Trade Ledger with EXECUTED / BLOCKED / ALL + Strategy + Win/Loss Filters */}
      <div className="rounded-xl border border-slate-800/80 bg-slate-900/70 p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-200">
            <Filter className="h-4 w-4 text-sky-400" />
            Alpaca Guardrailed Trade Blotter ({visibleTrades.length} rows)
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            {/* Execution Status Filter */}
            <div className="flex rounded-lg border border-slate-700 bg-slate-950/60 p-0.5">
              {(["EXECUTED", "BLOCKED", "ALL"] as ExecStatusFilter[]).map((ef) => (
                <button
                  key={ef}
                  type="button"
                  onClick={() => setExecFilter(ef)}
                  className={`rounded-md px-2.5 py-1 text-[11px] font-semibold ${
                    execFilter === ef
                      ? ef === "BLOCKED"
                        ? "bg-amber-500/20 text-amber-300"
                        : "bg-emerald-500/20 text-emerald-300"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {ef}
                </button>
              ))}
            </div>

            {/* Strategy Filter */}
            <select
              value={selectedStrategy}
              onChange={(e) =>
                setSelectedStrategy(e.target.value as ConsolidatedStrategyId | "ALL")
              }
              className="rounded-lg border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-200"
            >
              <option value="ALL">All Desks</option>
              {profile.rankedStrategies.map((sid) => (
                <option key={sid} value={sid}>
                  {sid}
                </option>
              ))}
            </select>

            {/* Win / Loss Filter */}
            <div className="flex rounded-lg border border-slate-700 bg-slate-950/60 p-0.5">
              {(["ALL", "WINS", "LOSSES"] as TradeFilter[]).map((tf) => (
                <button
                  key={tf}
                  type="button"
                  onClick={() => setTradeFilter(tf)}
                  className={`rounded-md px-2 py-1 text-[11px] font-medium ${
                    tradeFilter === tf
                      ? "bg-slate-700 text-slate-100"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {tf}
                </button>
              ))}
            </div>

            {/* Sort Order */}
            <button
              type="button"
              onClick={() => setSortOrder((s) => (s === "NEWEST" ? "OLDEST" : "NEWEST"))}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
            >
              Sort: {sortOrder}
            </button>
          </div>
        </div>

        <div className="max-h-[540px] overflow-auto">
          <table className="w-full text-left text-xs">
            <thead className="sticky top-0 bg-slate-900">
              <tr className="border-b border-slate-800 text-[10px] uppercase tracking-wider text-slate-400">
                <th className="py-2 pr-2">Date</th>
                <th className="px-2 py-2">Status / Guardrail</th>
                <th className="px-2 py-2">Desk</th>
                <th className="px-2 py-2">Contract</th>
                <th className="px-2 py-2">Window</th>
                <th className="px-2 py-2 text-right">Risk</th>
                <th className="px-2 py-2 text-right">Deployed / Cap</th>
                <th className="px-2 py-2 text-right">Alpaca P&amp;L</th>
                <th className="pl-2 py-2 text-right">Balance</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/50 font-mono">
              {visibleTrades.slice(0, 300).map((t) => {
                const isBlocked = t.execution_status === "BLOCKED";
                const bal =
                  ledgerMode === "MONTHLY_RESET"
                    ? t.monthly_balance_alpaca
                    : t.cumulative_balance_alpaca;
                return (
                  <tr
                    key={`${t.id}-${t.execution_status}`}
                    className={isBlocked ? "bg-amber-950/15 hover:bg-amber-950/25" : "hover:bg-slate-800/40"}
                  >
                    <td className="py-2 pr-2 text-slate-300">{t.date}</td>
                    <td className="px-2 py-2 font-sans">
                      {isBlocked ? (
                        <div>
                          <span className="inline-block rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300">
                            {t.block_code}
                          </span>
                          <div className="mt-0.5 text-[10px] text-slate-400">{t.block_detail}</div>
                        </div>
                      ) : (
                        <span className="inline-block rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-300">
                          EXECUTED · {t.applied_qty}x {t.applied_instrument}
                        </span>
                      )}
                    </td>
                    <td className="px-2 py-2 font-sans font-medium text-slate-200">
                      {t.strategy_id}
                    </td>
                    <td className="px-2 py-2 text-slate-300">{t.contract}</td>
                    <td className="px-2 py-2 text-slate-400">
                      {t.entry_time_cst} → {t.exit_time_cst}
                    </td>
                    <td className="px-2 py-2 text-right text-slate-300">
                      {fmtRisk(t.scaled_risk_usd)}
                    </td>
                    <td className="px-2 py-2 text-right text-slate-400">
                      {fmtRisk(t.deployed_risk_at_entry)} / {fmtRisk(t.deployed_cap_at_entry)}
                    </td>
                    <td
                      className={`px-2 py-2 text-right font-semibold ${
                        t.alpaca_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {fmtUsd(t.alpaca_pnl)}
                    </td>
                    <td className="pl-2 py-2 text-right text-slate-200">{fmtBalance(bal)}</td>
                  </tr>
                );
              })}
              {visibleTrades.length === 0 && (
                <tr>
                  <td colSpan={9} className="py-8 text-center font-sans text-slate-400">
                    {loading ? "Running Alpaca Guardrails backtest..." : "No trades match the current filters."}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
