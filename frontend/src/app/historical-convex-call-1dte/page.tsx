"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  ArrowDownUp,
  Download,
  FastForward,
  LineChart,
  RefreshCw,
  TrendingUp,
  X,
} from "lucide-react";
import { Last30mEquityChart } from "@/components/Last30mEquityChart";
import type {
  ConvexCallBacktestResponse,
  ConvexCallC1Variant,
  ConvexCallTradeRecord,
  ConvexCallTrancheMode,
  Last30mEquityPoint,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type RangePreset = "1M" | "3M" | "6M" | "1Y" | "ALL";
type TradeFilter = "ALL" | "WINS" | "LOSSES";
type TrancheFilter = "ALL" | "C1_VIX1D_INV" | "C2_DOWN3D_1030";
type SizeMode = "SPX" | "XSP";
type LedgerMode = "CONTINUOUS" | "MONTHLY_RESET";
type SortOrder = "NEWEST" | "OLDEST";

function fmtUsd(v: number, decimals = 0): string {
  const abs = Math.abs(v).toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  return `${v >= 0 ? "+" : "-"}$${abs}`;
}

function fmtBal(v: number): string {
  const abs = Math.abs(v).toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  });
  return `${v < 0 ? "-" : ""}$${abs}`;
}

function shiftDate(isoEnd: string, months: number): string {
  const [y, m, d] = isoEnd.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1 - months, d));
  return dt.toISOString().slice(0, 10);
}

interface AttributionStats {
  trades: number;
  wins: number;
  wr: number;
  natPnl: number;
  grossLoss: number;
  midPnl: number;
  pf: number;
  maxDd: number;
  bestWin: number;
  avgAsk: number;
}

function computeAttribution(trades: ConvexCallTradeRecord[], scale: number): AttributionStats {
  const n = trades.length;
  if (n === 0) {
    return { trades: 0, wins: 0, wr: 0, natPnl: 0, grossLoss: 0, midPnl: 0, pf: 0, maxDd: 0, bestWin: 0, avgAsk: 0 };
  }
  let wins = 0;
  let gp = 0;
  let gl = 0;
  let nat = 0;
  let mid = 0;
  let cum = 0;
  let peak = 0;
  let dd = 0;
  let best = -Infinity;
  let askSum = 0;
  for (const t of trades) {
    const p = t.natural_pnl * scale;
    const pm = t.mid_pnl * scale;
    nat += p;
    mid += pm;
    askSum += t.entry_ask_usd * scale;
    if (p > 0) {
      wins += 1;
      gp += p;
    } else {
      gl += Math.abs(p);
    }
    if (p > best) best = p;
    cum += p;
    if (cum > peak) peak = cum;
    if (cum - peak < dd) dd = cum - peak;
  }
  return {
    trades: n,
    wins,
    wr: (wins / n) * 100,
    natPnl: nat,
    grossLoss: -gl,
    midPnl: mid,
    pf: gl > 1e-6 ? gp / gl : gp > 0 ? 99 : 0,
    maxDd: dd,
    bestWin: best === -Infinity ? 0 : best,
    avgAsk: askSum / n,
  };
}

export default function HistoricalConvexCall1dtePage() {
  const [rangePreset, setRangePreset] = useState<RangePreset>("ALL");
  const [startDate, setStartDate] = useState("2022-01-03");
  const [endDate, setEndDate] = useState("2026-12-24");
  const [trancheMode, setTrancheMode] = useState<ConvexCallTrancheMode>("BOTH");
  const [c1Variant, setC1Variant] = useState<ConvexCallC1Variant>("CORE_25D_0930");
  // CRO V3 Hardened Gates (all ON by default; toggleable to audit against legacy baseline)
  const [c1RatioGate, setC1RatioGate] = useState<boolean>(true);
  const [c1OpenVeto, setC1OpenVeto] = useState<boolean>(true);
  const [c1AskCap, setC1AskCap] = useState<boolean>(true);
  const [c2Sma50Gate, setC2Sma50Gate] = useState<boolean>(true);
  const [noConcurrent, setNoConcurrent] = useState<boolean>(true);
  const [enableKs, setEnableKs] = useState<boolean>(false);

  // Interactive UI controls (client-side, zero extra API calls)
  const [sizeMode, setSizeMode] = useState<SizeMode>("SPX");
  const [ledgerMode, setLedgerMode] = useState<LedgerMode>("CONTINUOUS");
  const [tradeFilter, setTradeFilter] = useState<TradeFilter>("ALL");
  const [trancheFilter, setTrancheFilter] = useState<TrancheFilter>("ALL");
  const [selectedYear, setSelectedYear] = useState<string | null>(null);
  const [selectedMonth, setSelectedMonth] = useState<string | null>(null);
  const [sortOrder, setSortOrder] = useState<SortOrder>("NEWEST");

  const [data, setData] = useState<ConvexCallBacktestResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const scale = sizeMode === "XSP" ? 0.1 : 1.0;
  const startingCapital = sizeMode === "XSP" ? 3000 : 25000;

  const handleSelectRangePreset = (p: RangePreset) => {
    setRangePreset(p);
    setSelectedYear(null);
    setSelectedMonth(null);
    const anchorEnd = "2026-12-24";
    setEndDate(anchorEnd);
    if (p === "ALL") {
      setStartDate("2022-01-03");
    } else if (p === "1Y") {
      setStartDate(shiftDate(anchorEnd, 12));
    } else if (p === "6M") {
      setStartDate(shiftDate(anchorEnd, 6));
    } else if (p === "3M") {
      setStartDate(shiftDate(anchorEnd, 3));
    } else {
      setStartDate(shiftDate(anchorEnd, 1));
    }
  };

  const isCroV3Preset = c1RatioGate && c1OpenVeto && c1AskCap && c2Sma50Gate && noConcurrent;
  const isLegacyBaseline = !c1RatioGate && !c1OpenVeto && !c1AskCap && !c2Sma50Gate && !noConcurrent;

  const applyGatePreset = (mode: "CRO_V3" | "LEGACY") => {
    const on = mode === "CRO_V3";
    setC1RatioGate(on);
    setC1OpenVeto(on);
    setC1AskCap(on);
    setC2Sma50Gate(on);
    setNoConcurrent(on);
  };

  const runBacktest = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/convex-call-1dte/backtest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: "SPX",
          start_date: startDate,
          end_date: endDate,
          tranche_mode: trancheMode,
          c1_variant: c1Variant,
          c1_min_vix_ratio: c1RatioGate ? 1.08 : 1.0,
          c1_min_open_ret_pct: c1OpenVeto ? -1.0 : -20.0,
          c1_max_ask_usd: c1AskCap ? 2500.0 : 15000.0,
          c2_require_neg_gex: true,
          c2_require_above_sma50: c2Sma50Gate,
          c2_max_ask_usd: 3500.0,
          enforce_no_concurrent: noConcurrent,
          enable_kill_switch: enableKs,
        }),
      });
      if (!res.ok) {
        setError(`Backtest failed (${res.status})`);
        return;
      }
      setData((await res.json()) as ConvexCallBacktestResponse);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Backtest error");
    } finally {
      setLoading(false);
    }
  }, [startDate, endDate, trancheMode, c1Variant, c1RatioGate, c1OpenVeto, c1AskCap, c2Sma50Gate, noConcurrent, enableKs]);

  useEffect(() => {
    runBacktest();
  }, [runBacktest]);

  // Scale equity curve for SPX / XSP
  const scaledEquityCurve: Last30mEquityPoint[] = useMemo(() => {
    if (!data) return [];
    return data.equity_curve.map((pt) => ({
      ...pt,
      daily_limit_pnl: Number((pt.daily_limit_pnl * scale).toFixed(2)),
      cumulative_limit_pnl: Number((pt.cumulative_limit_pnl * scale).toFixed(2)),
      cumulative_natural_pnl: Number((pt.cumulative_natural_pnl * scale).toFixed(2)),
    }));
  }, [data, scale]);

  // C1 vs C2 Attribution
  const attribution = useMemo(() => {
    const all = data?.trades ?? [];
    const c1 = all.filter((t) => t.tranche === "C1_VIX1D_INV");
    const c2 = all.filter((t) => t.tranche === "C2_DOWN3D_1030");
    return {
      c1: computeAttribution(c1, scale),
      c2: computeAttribution(c2, scale),
    };
  }, [data, scale]);

  // Pre-compute chronological running Account Balance on ALL trades first,
  // so balance stays 100% accurate under any sort order or filter.
  const tradesWithBalance = useMemo(() => {
    const raw = data?.trades ?? [];
    let running = startingCapital;
    let prevMonth = "";
    return raw.map((tr) => {
      const mo = tr.date.slice(0, 7);
      if (ledgerMode === "MONTHLY_RESET" && mo !== prevMonth) {
        running = startingCapital;
        prevMonth = mo;
      }
      const natScaled = tr.natural_pnl * scale;
      const midScaled = tr.mid_pnl * scale;
      const d1Scaled = tr.delay1m_natural_pnl != null ? tr.delay1m_natural_pnl * scale : null;
      running = Number((running + natScaled).toFixed(2));
      return {
        ...tr,
        natScaled,
        midScaled,
        d1Scaled,
        askScaled: tr.entry_ask_usd * scale,
        exitValScaled: tr.exit_val_usd * scale,
        accountBalance: running,
      };
    });
  }, [data, scale, startingCapital, ledgerMode]);

  // Filtered & sorted blotter trades
  const filteredTrades = useMemo(() => {
    const base = tradesWithBalance.filter((t) => {
      if (selectedMonth && !t.date.startsWith(selectedMonth)) return false;
      if (selectedYear && !t.date.startsWith(selectedYear)) return false;
      if (trancheFilter !== "ALL" && t.tranche !== trancheFilter) return false;
      if (tradeFilter === "WINS") return t.natural_pnl > 0;
      if (tradeFilter === "LOSSES") return t.natural_pnl <= 0;
      return true;
    });
    return sortOrder === "NEWEST" ? [...base].reverse() : base;
  }, [tradesWithBalance, selectedMonth, selectedYear, trancheFilter, tradeFilter, sortOrder]);

  const filteredSummary = useMemo(() => {
    const n = filteredTrades.length;
    const wins = filteredTrades.filter((t) => t.natural_pnl > 0).length;
    const nat = filteredTrades.reduce((acc, t) => acc + t.natScaled, 0);
    const mid = filteredTrades.reduce((acc, t) => acc + t.midScaled, 0);
    return { n, wins, wr: n > 0 ? (wins / n) * 100 : 0, nat, mid };
  }, [filteredTrades]);

  const handleExportCsv = () => {
    if (filteredTrades.length === 0) return;
    const headers = [
      "Date",
      "Expiration",
      "Tranche",
      "SizeMode",
      "Strike",
      "Delta",
      "EntryAskUSD",
      "ExitTimeCST",
      "ExitReason",
      "PeakMult",
      "NaturalPnL",
      "MidLimitPnL",
      "Delay1mNatPnL",
      "AccountBalance",
    ];
    const lines = [
      headers.join(","),
      ...filteredTrades.map((t) =>
        [
          t.date,
          t.expiration,
          t.tranche,
          sizeMode,
          t.strike,
          t.delta,
          t.askScaled.toFixed(2),
          `"${t.exit_time_cst}"`,
          t.exit_reason,
          t.peak_mult.toFixed(2),
          t.natScaled.toFixed(2),
          t.midScaled.toFixed(2),
          t.d1Scaled != null ? t.d1Scaled.toFixed(2) : "",
          t.accountBalance.toFixed(2),
        ].join(",")
      ),
    ];
    const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `convex_call_1dte_${sizeMode.toLowerCase()}_${startDate}_${endDate}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const s = data?.summary;
  const totalGrossLossScaled = useMemo(
    () => (data?.trades ?? []).filter((t) => t.natural_pnl <= 0).reduce((acc, t) => acc + t.natural_pnl * scale, 0),
    [data, scale]
  );
  const greenMonthsCount = useMemo(
    () => (data?.monthly ?? []).filter((m) => m.natural_pnl > 0).length,
    [data]
  );

  return (
    <div className="mx-auto max-w-7xl space-y-5 p-4 md:p-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-zinc-800 bg-zinc-900/70 p-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <LineChart className="h-5 w-5 text-sky-400" />
            <h1 className="text-lg font-bold text-zinc-100">Historical 1DTE Convex Call Backtest</h1>
            <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-0.5 text-[10px] font-semibold text-emerald-300">
              V3 CRO-Hardened
            </span>
            <span className="rounded-full border border-rose-500/40 bg-rose-500/15 px-2.5 py-0.5 text-[10px] font-semibold text-rose-300">
              $25K+ SPX / $3K+ XSP
            </span>
          </div>
          <p className="mt-0.5 text-xs text-zinc-400">
            5-Year Strict Natural (Buy Ask, Sell Real T+1 Bid) audit across C1 (VIX1D/VIX&ge;1.08 · Open&gt;-1% · Ask&le;$2.5K) &amp; C2 (3-Red-Days · &ge;SMA50 · GEX&le;0 · T+1-only Trail).
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {/* SPX vs XSP Live Switcher */}
          <div className="inline-flex rounded-lg border border-zinc-700 bg-zinc-950 p-0.5 text-xs">
            <button
              onClick={() => setSizeMode("SPX")}
              className={`rounded-md px-2.5 py-1 font-semibold transition ${
                sizeMode === "SPX" ? "bg-sky-500/20 text-sky-300" : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              SPX (1ct · $25K)
            </button>
            <button
              onClick={() => setSizeMode("XSP")}
              className={`rounded-md px-2.5 py-1 font-semibold transition ${
                sizeMode === "XSP" ? "bg-emerald-500/20 text-emerald-300" : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              XSP (1/10 · $3K)
            </button>
          </div>
          <Link
            href="/convex-call-1dte"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
          >
            <TrendingUp className="h-3.5 w-3.5" /> Live Desk
          </Link>
          <Link
            href="/simulated-convex-call-1dte"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
          >
            <FastForward className="h-3.5 w-3.5" /> Simulate
          </Link>
        </div>
      </div>

      {/* Capital Guardrail */}
      <div className="flex items-start gap-2.5 rounded-lg border border-rose-500/30 bg-rose-950/20 px-3.5 py-2 text-xs text-rose-200">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
        <div>
          <strong>Active Sizing View: {sizeMode === "SPX" ? "SPX (1 Contract · $25,000 Base)" : "XSP (1/10th SPX · $3,000 Base)"}.</strong>{" "}
          {sizeMode === "SPX"
            ? "Full SPX contracts require a $25K+ account to absorb normal 5–9 loss streaks. Switch to XSP (1/10) above for $3K-account native sizing."
            : "Showing 1/10th XSP-scaled P&L, drawdowns, and $3,000 starting ledger balance (<0.6% 1Y MC ruin)."}
        </div>
      </div>

      {/* Filters & Quick Range Presets */}
      <div className="flex flex-wrap items-end justify-between gap-3 rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <label className="block text-[11px] text-zinc-400">Range Preset</label>
            <div className="mt-1 inline-flex rounded-lg border border-zinc-700 bg-zinc-950 p-0.5 text-xs">
              {(["1M", "3M", "6M", "1Y", "ALL"] as RangePreset[]).map((p) => (
                <button
                  key={p}
                  onClick={() => handleSelectRangePreset(p)}
                  className={`rounded-md px-2.5 py-1 font-mono font-medium transition ${
                    rangePreset === p ? "bg-sky-500/20 text-sky-300" : "text-zinc-400 hover:text-zinc-200"
                  }`}
                >
                  {p}
                </button>
              ))}
            </div>
          </div>
          <div>
            <label className="block text-[11px] text-zinc-400">Start</label>
            <input
              type="date"
              value={startDate}
              onChange={(e) => {
                setRangePreset("ALL");
                setStartDate(e.target.value);
              }}
              className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 font-mono text-xs text-zinc-100"
            />
          </div>
          <div>
            <label className="block text-[11px] text-zinc-400">End</label>
            <input
              type="date"
              value={endDate}
              onChange={(e) => {
                setRangePreset("ALL");
                setEndDate(e.target.value);
              }}
              className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 font-mono text-xs text-zinc-100"
            />
          </div>
          <div>
            <label className="block text-[11px] text-zinc-400">Tranches</label>
            <select
              value={trancheMode}
              onChange={(e) => setTrancheMode(e.target.value as ConvexCallTrancheMode)}
              className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-100"
            >
              <option value="BOTH">Both (C1 + C2)</option>
              <option value="C1_ONLY">C1 Only (14:45 VIX1D&gt;VIX)</option>
              <option value="C2_ONLY">C2 Only (10:30 3-Red-Days)</option>
            </select>
          </div>
          <div>
            <label className="block text-[11px] text-zinc-400">C1 Exit Mode</label>
            <select
              value={c1Variant}
              onChange={(e) => setC1Variant(e.target.value as ConvexCallC1Variant)}
              className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-100"
            >
              <option value="CORE_25D_0930">25Δ Core (T+1 09:30)</option>
              <option value="FREEROLL_35D">35Δ Free-Roll (+100%)</option>
            </select>
          </div>
          <label className="flex items-center gap-2 pb-1.5 text-xs text-zinc-400" title="Advisory only — off by default because rolling 10-trade KS destroys -$49.3K on baseline right-tail payouts">
            <input
              type="checkbox"
              checked={enableKs}
              onChange={(e) => setEnableKs(e.target.checked)}
              className="accent-sky-500"
            />
            Enforce 10t KS (Advisory / Off)
          </label>
        </div>

        <button
          onClick={runBacktest}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-sky-500 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} /> Run
        </button>

        {/* CRO V3 Gate Audit Controls */}
        <div className="w-full border-t border-zinc-800 pt-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3 text-xs text-zinc-300">
            <span className="text-[11px] font-semibold uppercase tracking-wide text-zinc-400">CRO V3 Gates:</span>
            <label className="flex items-center gap-1.5 cursor-pointer">
              <input type="checkbox" checked={c1RatioGate} onChange={(e) => setC1RatioGate(e.target.checked)} className="accent-emerald-500" />
              C1 VIX1D/VIX &ge; 1.08
            </label>
            <label className="flex items-center gap-1.5 cursor-pointer">
              <input type="checkbox" checked={c1OpenVeto} onChange={(e) => setC1OpenVeto(e.target.checked)} className="accent-emerald-500" />
              C1 Open&rarr;14:45 &gt; -1%
            </label>
            <label className="flex items-center gap-1.5 cursor-pointer">
              <input type="checkbox" checked={c1AskCap} onChange={(e) => setC1AskCap(e.target.checked)} className="accent-emerald-500" />
              C1 Ask &le; $2.5K
            </label>
            <label className="flex items-center gap-1.5 cursor-pointer">
              <input type="checkbox" checked={c2Sma50Gate} onChange={(e) => setC2Sma50Gate(e.target.checked)} className="accent-emerald-500" />
              C2 Spot &ge; SMA50
            </label>
            <label className="flex items-center gap-1.5 cursor-pointer">
              <input type="checkbox" checked={noConcurrent} onChange={(e) => setNoConcurrent(e.target.checked)} className="accent-emerald-500" />
              No Overlap / Cooldown
            </label>
          </div>
          <div className="inline-flex rounded-lg border border-zinc-700 bg-zinc-950 p-0.5 text-[11px]">
            <button
              onClick={() => applyGatePreset("CRO_V3")}
              className={`rounded-md px-2.5 py-1 font-semibold transition ${
                isCroV3Preset ? "bg-emerald-500/20 text-emerald-300" : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              CRO V3 (Default)
            </button>
            <button
              onClick={() => applyGatePreset("LEGACY")}
              className={`rounded-md px-2.5 py-1 font-semibold transition ${
                isLegacyBaseline ? "bg-amber-500/20 text-amber-300" : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              Legacy Baseline
            </button>
          </div>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-4 py-3 text-xs text-rose-200">
          {error}
        </div>
      )}

      {/* KPI Strip */}
      {s && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-8">
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Trades (C1/C2)</div>
            <div className="font-mono text-sm font-bold text-zinc-100">
              {s.total_trades} <span className="text-[11px] text-zinc-400">({s.c1_trades}/{s.c2_trades})</span>
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Strict Nat P&amp;L</div>
            <div className={`font-mono text-sm font-bold ${s.total_natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
              {fmtUsd(s.total_natural_pnl * scale)}
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Gross Losses (Nat)</div>
            <div className="font-mono text-sm font-bold text-rose-300">{fmtUsd(totalGrossLossScaled)}</div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Win Rate (Nat)</div>
            <div className="font-mono text-sm font-bold text-zinc-100">{s.win_rate_nat.toFixed(1)}%</div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">PF (Nat)</div>
            <div className="font-mono text-sm font-bold text-sky-300">{s.profit_factor_nat.toFixed(2)}</div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Max DD (Nat)</div>
            <div className="font-mono text-sm font-bold text-rose-300">{fmtUsd(s.max_drawdown_nat * scale)}</div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Best Win</div>
            <div className="font-mono text-sm font-bold text-emerald-300">{fmtUsd(s.best_trade_nat * scale)}</div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Avg Ticket ({sizeMode})</div>
            <div className="font-mono text-sm font-bold text-zinc-100">
              ${(s.avg_entry_ask_usd * scale).toFixed(0)}
            </div>
          </div>
        </div>
      )}

      {/* C1 vs C2 Side-by-Side Attribution Cards */}
      {data && (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {[
            {
              id: "C1_VIX1D_INV" as TrancheFilter,
              title: c1Variant === "CORE_25D_0930"
                ? "C1 · 14:45 VIX1D/VIX≥1.08 V3 (25Δ · Open>-1% · ≤$2.5K)"
                : "C1 · 14:45 VIX1D/VIX≥1.08 V3 (35Δ Free-Roll · ≤$2.5K)",
              accent: "text-sky-300",
              border: "border-sky-500/30",
              st: attribution.c1,
            },
            {
              id: "C2_DOWN3D_1030" as TrancheFilter,
              title: "C2 · 10:30 3-Red-Days V3 (50Δ · ≥SMA50 · GEX≤0 · T+1 Trail)",
              accent: "text-emerald-300",
              border: "border-emerald-500/30",
              st: attribution.c2,
            },
          ].map((card) => (
            <div key={card.id} className={`rounded-xl border ${card.border} bg-zinc-900/60 p-4`}>
              <div className="flex items-center justify-between">
                <span className={`text-xs font-bold ${card.accent}`}>{card.title}</span>
                <span className="font-mono text-[11px] text-zinc-400">
                  {card.st.trades} trades · {card.st.wr.toFixed(1)}% WR
                </span>
              </div>
              <div className="mt-3 grid grid-cols-3 gap-2 sm:grid-cols-6 font-mono text-xs">
                <div>
                  <div className="text-[10px] text-zinc-500">Natural</div>
                  <div className={`font-bold ${card.st.natPnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                    {fmtUsd(card.st.natPnl)}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-zinc-500">Gross Loss</div>
                  <div className="text-rose-300">{fmtUsd(card.st.grossLoss)}</div>
                </div>
                <div>
                  <div className="text-[10px] text-zinc-500">PF</div>
                  <div className="text-zinc-100">{card.st.pf.toFixed(2)}</div>
                </div>
                <div>
                  <div className="text-[10px] text-zinc-500">Max DD</div>
                  <div className="text-rose-300">{fmtUsd(card.st.maxDd)}</div>
                </div>
                <div>
                  <div className="text-[10px] text-zinc-500">Best Win</div>
                  <div className="text-emerald-300">{fmtUsd(card.st.bestWin)}</div>
                </div>
                <div>
                  <div className="text-[10px] text-zinc-500">Avg Ask</div>
                  <div className="text-zinc-200">${card.st.avgAsk.toFixed(0)}</div>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Equity Curve */}
      {scaledEquityCurve.length > 0 && (
        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <div className="mb-2 flex items-center justify-between text-xs">
            <span className="font-semibold text-zinc-300">
              Cumulative Equity Curve ({sizeMode} · Mid/Limit vs Strict Natural)
            </span>
            <span className="font-mono text-[11px] text-zinc-400">
              Green Months: {greenMonthsCount}/{data?.monthly.length ?? 0}
            </span>
          </div>
          <Last30mEquityChart points={scaledEquityCurve} />
        </div>
      )}

      {/* Yearly Breakdown (Natural vs Limit) & Clickable Monthly P&L Grid — 1:1 Parity with /historical-3k-challenge */}
      {data && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          {/* Yearly Breakdown */}
          <div className="lg:col-span-5 rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
            <div className="mb-3 flex items-center justify-between">
              <div>
                <h2 className="text-sm font-semibold text-zinc-100">Yearly Breakdown (Natural vs Limit)</h2>
                <p className="text-[11px] text-zinc-500">Click any year to filter the blotter</p>
              </div>
              {selectedYear && (
                <button
                  onClick={() => setSelectedYear(null)}
                  className="inline-flex items-center gap-1 rounded-full border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 text-[10px] font-medium text-sky-300 hover:bg-sky-500/25"
                >
                  {selectedYear} <X className="h-3 w-3" />
                </button>
              )}
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-zinc-800 text-[11px] text-zinc-400">
                  <tr>
                    <th className="py-2 pr-2">Year</th>
                    <th className="py-2 px-2 text-right">Trades</th>
                    <th className="py-2 px-2 text-right">WR%</th>
                    <th className="py-2 px-2 text-right">Natural</th>
                    <th className="py-2 pl-2 text-right">Mid/Limit</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-800/60 font-mono">
                  {data.yearly.map((y) => {
                    const wr = y.trades > 0 ? (y.wins / y.trades) * 100 : 0;
                    const active = selectedYear === y.period;
                    const natV = y.natural_pnl * scale;
                    const limV = y.limit_pnl * scale;
                    return (
                      <tr
                        key={y.period}
                        onClick={() => {
                          setSelectedMonth(null);
                          setSelectedYear(active ? null : y.period);
                        }}
                        className={`cursor-pointer transition ${
                          active ? "bg-sky-500/15" : "hover:bg-zinc-800/40"
                        }`}
                      >
                        <td className="py-2 pr-2 font-semibold text-zinc-200">{y.period}</td>
                        <td className="py-2 px-2 text-right text-zinc-400">{y.trades}</td>
                        <td className="py-2 px-2 text-right text-zinc-300">{wr.toFixed(1)}%</td>
                        <td
                          className={`py-2 px-2 text-right font-semibold ${
                            natV >= 0 ? "text-emerald-300" : "text-rose-300"
                          }`}
                        >
                          {fmtUsd(natV)}
                        </td>
                        <td
                          className={`py-2 pl-2 text-right ${
                            limV >= 0 ? "text-sky-300/90" : "text-rose-300/80"
                          }`}
                        >
                          {fmtUsd(limV)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>

          {/* Clickable Monthly P&L Grid */}
          <div className="lg:col-span-7 rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
            <div className="mb-3 flex items-center justify-between">
              <div>
                <h2 className="text-sm font-semibold text-zinc-100">
                  Monthly P&amp;L Grid <span className="text-xs font-normal text-zinc-400">(Click any month to filter blotter)</span>
                </h2>
                <p className="text-[11px] text-zinc-500">
                  {greenMonthsCount}/{data.monthly.length} green months ({sizeMode} Strict Natural)
                </p>
              </div>
              {selectedMonth && (
                <button
                  onClick={() => setSelectedMonth(null)}
                  className="inline-flex items-center gap-1 rounded-full border border-sky-500/40 bg-sky-500/15 px-2.5 py-0.5 text-[11px] font-medium text-sky-300 hover:bg-sky-500/25"
                >
                  Filter: {selectedMonth} <X className="h-3 w-3" />
                </button>
              )}
            </div>
            <div className="grid max-h-72 grid-cols-2 gap-2 overflow-y-auto pr-1 sm:grid-cols-3 md:grid-cols-4">
              {data.monthly
                .slice()
                .reverse()
                .map((m) => {
                  const natV = m.natural_pnl * scale;
                  const limV = m.limit_pnl * scale;
                  const isWin = natV >= 0;
                  const isSel = selectedMonth === m.period;
                  return (
                    <button
                      key={m.period}
                      onClick={() => {
                        setSelectedYear(null);
                        setSelectedMonth(isSel ? null : m.period);
                      }}
                      className={`rounded-lg border p-2.5 text-left transition ${
                        isSel
                          ? "border-sky-400 bg-sky-500/20 ring-1 ring-sky-400/50"
                          : isWin
                            ? "border-emerald-500/25 bg-emerald-950/20 hover:border-emerald-400/50"
                            : "border-rose-500/25 bg-rose-950/20 hover:border-rose-400/50"
                      }`}
                    >
                      <div className="flex items-center justify-between text-[11px]">
                        <span className="font-mono font-semibold text-zinc-200">{m.period}</span>
                        <span className="font-mono text-[10px] text-zinc-400">{m.trades}t</span>
                      </div>
                      <div
                        className={`mt-1 font-mono text-xs font-bold ${
                          isWin ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {fmtUsd(natV)}
                      </div>
                      <div className="font-mono text-[10px] text-zinc-400">Mid {fmtUsd(limV)}</div>
                    </button>
                  );
                })}
            </div>
          </div>
        </div>
      )}

      {/* Settled Trade Blotter */}
      {data && (
        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-800 p-4">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-sm font-semibold text-zinc-100">
                  1DTE Convex Call Settled Trade Blotter ({filteredTrades.length})
                </h2>
                {(selectedMonth || selectedYear || trancheFilter !== "ALL" || tradeFilter !== "ALL") && (
                  <button
                    onClick={() => {
                      setSelectedMonth(null);
                      setSelectedYear(null);
                      setTrancheFilter("ALL");
                      setTradeFilter("ALL");
                    }}
                    className="inline-flex items-center gap-1 rounded-full border border-zinc-700 bg-zinc-800 px-2 py-0.5 text-[10px] text-zinc-300 hover:bg-zinc-700"
                  >
                    Clear All <X className="h-3 w-3" />
                  </button>
                )}
              </div>
              <p className="mt-0.5 font-mono text-[11px] text-zinc-400">
                Filtered: {filteredSummary.n} trades · {filteredSummary.wr.toFixed(1)}% WR · Nat{" "}
                <span className={filteredSummary.nat >= 0 ? "text-emerald-300" : "text-rose-300"}>
                  {fmtUsd(filteredSummary.nat)}
                </span>{" "}
                · Mid {fmtUsd(filteredSummary.mid)}
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {/* ALL / WINS / LOSSES Filter */}
              <div className="inline-flex rounded-lg border border-zinc-700 bg-zinc-950 p-0.5 text-xs">
                {(["ALL", "WINS", "LOSSES"] as TradeFilter[]).map((f) => (
                  <button
                    key={f}
                    onClick={() => setTradeFilter(f)}
                    className={`rounded-md px-2.5 py-1 font-semibold transition ${
                      tradeFilter === f
                        ? f === "WINS"
                          ? "bg-emerald-500/20 text-emerald-300"
                          : f === "LOSSES"
                            ? "bg-rose-500/20 text-rose-300"
                            : "bg-sky-500/20 text-sky-300"
                        : "text-zinc-400 hover:text-zinc-200"
                    }`}
                  >
                    {f}
                  </button>
                ))}
              </div>

              {/* Tranche Filter */}
              <div className="inline-flex rounded-lg border border-zinc-700 bg-zinc-950 p-0.5 text-xs">
                {(
                  [
                    ["ALL", "All"],
                    ["C1_VIX1D_INV", "C1"],
                    ["C2_DOWN3D_1030", "C2"],
                  ] as [TrancheFilter, string][]
                ).map(([val, lbl]) => (
                  <button
                    key={val}
                    onClick={() => setTrancheFilter(val)}
                    className={`rounded-md px-2 py-1 font-medium transition ${
                      trancheFilter === val ? "bg-zinc-700 text-zinc-100" : "text-zinc-400 hover:text-zinc-200"
                    }`}
                  >
                    {lbl}
                  </button>
                ))}
              </div>

              {/* Ledger Mode Toggle */}
              <div className="inline-flex rounded-lg border border-zinc-700 bg-zinc-950 p-0.5 text-xs">
                <button
                  onClick={() => setLedgerMode("CONTINUOUS")}
                  className={`rounded-md px-2 py-1 font-medium ${
                    ledgerMode === "CONTINUOUS" ? "bg-sky-500/20 text-sky-300" : "text-zinc-400 hover:text-zinc-200"
                  }`}
                >
                  Continuous
                </button>
                <button
                  onClick={() => setLedgerMode("MONTHLY_RESET")}
                  className={`rounded-md px-2 py-1 font-medium ${
                    ledgerMode === "MONTHLY_RESET" ? "bg-sky-500/20 text-sky-300" : "text-zinc-400 hover:text-zinc-200"
                  }`}
                >
                  Monthly Reset
                </button>
              </div>

              {/* Sort Toggle */}
              <button
                onClick={() => setSortOrder((s) => (s === "NEWEST" ? "OLDEST" : "NEWEST"))}
                className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-800 px-2.5 py-1.5 text-xs text-zinc-200 hover:bg-zinc-700"
              >
                <ArrowDownUp className="h-3.5 w-3.5" />
                {sortOrder === "NEWEST" ? "Newest" : "Oldest"}
              </button>

              {/* CSV Export */}
              <button
                onClick={handleExportCsv}
                disabled={filteredTrades.length === 0}
                className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-800 px-2.5 py-1.5 text-xs text-zinc-200 hover:bg-zinc-700 disabled:opacity-40"
              >
                <Download className="h-3.5 w-3.5" /> CSV
              </button>
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-zinc-800 bg-zinc-950/70 text-[11px] text-zinc-400">
                <tr>
                  <th className="px-3 py-2">Date</th>
                  <th className="px-3 py-2">Tranche</th>
                  <th className="px-3 py-2">Contract (1DTE)</th>
                  <th className="px-3 py-2 text-right">Ask$ ({sizeMode})</th>
                  <th className="px-3 py-2">Exit</th>
                  <th className="px-3 py-2 text-right">Account Balance</th>
                  <th className="px-3 py-2 text-right">Peak</th>
                  <th className="px-3 py-2 text-right">Nat P&amp;L</th>
                  <th className="px-3 py-2 text-right">Mid P&amp;L</th>
                  <th className="px-3 py-2 text-right">Replay</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-800/70 font-mono">
                {filteredTrades.length === 0 ? (
                  <tr>
                    <td colSpan={10} className="px-4 py-8 text-center font-sans text-xs text-zinc-500">
                      No trades match the active filters.
                    </td>
                  </tr>
                ) : (
                  filteredTrades.map((tr, idx) => (
                    <tr key={`${tr.date}-${tr.tranche}-${idx}`} className="hover:bg-zinc-800/30">
                      <td className="px-3 py-2 text-zinc-200">{tr.date}</td>
                      <td className="px-3 py-2">
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                            tr.tranche === "C1_VIX1D_INV"
                              ? "bg-sky-500/15 text-sky-300"
                              : "bg-emerald-500/15 text-emerald-300"
                          }`}
                        >
                          {tr.tranche === "C1_VIX1D_INV" ? "C1 14:45 VIX1D" : "C2 10:30 3-Red"}
                        </span>
                      </td>
                      <td className="px-3 py-2 text-zinc-200">
                        Buy {tr.expiration} {sizeMode === "XSP" ? Math.round(tr.strike / 10) : tr.strike}C (
                        {(tr.delta * 100).toFixed(0)}Δ)
                      </td>
                      <td className="px-3 py-2 text-right text-zinc-300">${tr.askScaled.toFixed(0)}</td>
                      <td className="px-3 py-2 text-zinc-400">
                        {tr.exit_time_cst} · {tr.exit_reason}
                      </td>
                      <td
                        className={`px-3 py-2 text-right font-semibold ${
                          tr.accountBalance >= startingCapital ? "text-emerald-300" : "text-amber-300"
                        }`}
                      >
                        {fmtBal(tr.accountBalance)}
                      </td>
                      <td className="px-3 py-2 text-right text-amber-300">{tr.peak_mult.toFixed(1)}x</td>
                      <td
                        className={`px-3 py-2 text-right font-semibold ${
                          tr.natScaled >= 0 ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {fmtUsd(tr.natScaled)}
                      </td>
                      <td
                        className={`px-3 py-2 text-right ${
                          tr.midScaled >= 0 ? "text-sky-300/90" : "text-rose-300/80"
                        }`}
                      >
                        {fmtUsd(tr.midScaled)}
                      </td>
                      <td className="px-3 py-2 text-right">
                        <Link
                          href={`/simulated-convex-call-1dte?date=${tr.date}`}
                          className="text-sky-400 hover:underline"
                        >
                          Replay
                        </Link>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
