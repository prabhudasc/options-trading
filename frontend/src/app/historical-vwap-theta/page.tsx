"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Calendar,
  FileSpreadsheet,
  LineChart,
  Loader2,
  RefreshCw,
  Shield,
  Waves,
} from "lucide-react";
import { exportVwapThetaToExcel } from "@/lib/exportExcel";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type Instrument = "SPX" | "XSP";
type WidthPts = 10 | 15 | 20;
type DeltaTier = 12 | 15;
type GuardrailMode = "CORE" | "STRICT_SNIPER" | "UNFILTERED";
type ExitMode = "CASH_SETTLE" | "DEEP_BREACH_8PT" | "THESIS_DEATH_STOP";
type TrancheFilter = "ALL" | "T1_0935" | "T2_1300";
type SideFilter = "ALL" | "BULL_PUT" | "BEAR_CALL";
type DatePreset = "1M" | "3M" | "6M" | "1Y" | "ALL" | "CUSTOM";
type ResultFilter = "ALL" | "WINS" | "LOSS";

interface TradeRec {
  date: string;
  tranche: "T1_0935" | "T2_1300";
  tranche_label: string;
  side: "BULL_PUT" | "BEAR_CALL";
  right: "P" | "C";
  instrument: Instrument;
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason?: string;
  spot_entry: number;
  vwap_entry: number;
  spot_settle: number;
  vix: number;
  dvix_open?: number;
  vwap_slope_15m?: number;
  short_strike: number;
  long_strike: number;
  width_pts: number;
  short_delta: number;
  credit_nat: number;
  credit_cob: number;
  max_risk_usd: number;
  natural_pnl: number;
  limit_pnl: number;
  delay1m_pnl: number;
  won: boolean;
  contract: string;
}

interface BacktestResponse {
  instrument: Instrument;
  width_pts: WidthPts;
  delta_tier: DeltaTier;
  guardrail_mode: GuardrailMode;
  exit_mode: ExitMode;
  start_date: string;
  end_date: string;
  fee_round_trip_usd: number;
  trades: TradeRec[];
}

const FULL_CACHE = new Map<string, BacktestResponse>();

function readCache(key: string): BacktestResponse | null {
  if (FULL_CACHE.has(key)) return FULL_CACHE.get(key)!;
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as BacktestResponse;
    if (parsed && Array.isArray(parsed.trades)) {
      FULL_CACHE.set(key, parsed);
      return parsed;
    }
  } catch {
    // ignore
  }
  return null;
}

function writeCache(key: string, val: BacktestResponse): void {
  FULL_CACHE.set(key, val);
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(key, JSON.stringify(val));
  } catch {
    // ignore quota errors
  }
}

function shiftMonthsIso(anchorIso: string, months: number): string {
  const [y, m, d] = anchorIso.split("-").map(Number);
  if (!y || !m || !d) return "";
  const dt = new Date(Date.UTC(y, m - 1 - months, d));
  return dt.toISOString().slice(0, 10);
}

function fmtUsd(v: number, signed = true): string {
  const abs = Math.abs(v).toLocaleString("en-US", {
    minimumFractionDigits: Math.abs(v) < 100 ? 2 : 0,
    maximumFractionDigits: Math.abs(v) < 100 ? 2 : 0,
  });
  if (!signed) return v < 0 ? `-$${abs}` : `$${abs}`;
  return `${v >= 0 ? "+" : "-"}$${abs}`;
}

const GUARDRAIL_DESC: Record<GuardrailMode, string> = {
  CORE: "Core Pareto: 15m VWAP Slope Agreement (±0.30p) + Intraday ΔVIX <= +0.80 vs 08:30 Open",
  STRICT_SNIPER: "Strict Sniper v2: Core Pareto + 15m Mom (±4p) + Straddle/VIX Vol-Spring & Gap-Shock + VWAP/Open Cushions + Macro/Cross-Tranche Guards",
  UNFILTERED: "Unfiltered Baseline: All Intraday VWAP signals enabled",
};

export default function HistoricalVwapThetaPage() {
  const [instrument, setInstrument] = useState<Instrument>("SPX");
  const [widthPts, setWidthPts] = useState<WidthPts>(20);
  const [deltaTier, setDeltaTier] = useState<DeltaTier>(15);
  const [guardrailMode, setGuardrailMode] = useState<GuardrailMode>("STRICT_SNIPER");
  const [exitMode, setExitMode] = useState<ExitMode>("THESIS_DEATH_STOP");
  const [trancheFilter, setTrancheFilter] = useState<TrancheFilter>("ALL");
  const [sideFilter, setSideFilter] = useState<SideFilter>("ALL");
  const [preset, setPreset] = useState<DatePreset>("ALL");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [resultFilter, setResultFilter] = useState<ResultFilter>("ALL");

  const [fullData, setFullData] = useState<BacktestResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const cacheKey = `vwap_theta_hist_v5:${instrument}:${widthPts}:${deltaTier}:${guardrailMode}:${exitMode}`;

  const fetchFull = useCallback(
    async (force = false) => {
      if (!force) {
        const hit = readCache(cacheKey);
        if (hit) {
          setFullData(hit);
          setLoading(false);
          setError(null);
          return;
        }
      }
      setLoading(true);
      setError(null);
      try {
        const res = await fetch(`${API_BASE}/api/vwap-theta/backtest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            instrument,
            width_pts: widthPts,
            delta_tier: deltaTier,
            guardrail_mode: guardrailMode,
            exit_mode: exitMode,
            tranche_filter: "ALL",
            side_filter: "ALL",
            start_date: null,
            end_date: null,
          }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = (await res.json()) as BacktestResponse;
        writeCache(cacheKey, json);
        setFullData(json);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load VWAP Theta backtest");
      } finally {
        setLoading(false);
      }
    },
    [cacheKey, instrument, widthPts, deltaTier, guardrailMode, exitMode]
  );

  useEffect(() => {
    void fetchFull(false);
  }, [fetchFull]);

  const anchorEnd = useMemo(() => {
    if (!fullData) return "";
    return fullData.end_date || fullData.trades[fullData.trades.length - 1]?.date || "";
  }, [fullData]);

  const applyPreset = (p: Exclude<DatePreset, "CUSTOM">) => {
    setPreset(p);
    if (p === "ALL" || !anchorEnd) {
      setStartDate("");
      setEndDate("");
      return;
    }
    const mm: Record<"1M" | "3M" | "6M" | "1Y", number> = {
      "1M": 1,
      "3M": 3,
      "6M": 6,
      "1Y": 12,
    };
    setStartDate(shiftMonthsIso(anchorEnd, mm[p]));
    setEndDate(anchorEnd);
  };

  // Instant 0ms client-side slicing
  const scopedTrades = useMemo(() => {
    if (!fullData) return [];
    return fullData.trades.filter((t) => {
      if (startDate && t.date < startDate) return false;
      if (endDate && t.date > endDate) return false;
      if (trancheFilter !== "ALL" && t.tranche !== trancheFilter) return false;
      if (sideFilter !== "ALL" && t.side !== sideFilter) return false;
      return true;
    });
  }, [fullData, startDate, endDate, trancheFilter, sideFilter]);

  const stats = useMemo(() => {
    const byDay = new Map<string, TradeRec[]>();
    const byYear = new Map<string, TradeRec[]>();
    for (const t of scopedTrades) {
      const da = byDay.get(t.date);
      if (da) da.push(t);
      else byDay.set(t.date, [t]);
      const yr = t.date.slice(0, 4);
      const ya = byYear.get(yr);
      if (ya) ya.push(t);
      else byYear.set(yr, [t]);
    }

    const eq: Array<{ date: string; cumNat: number; cumCob: number }> = [];
    let cumNat = 0;
    let cumCob = 0;
    let peak = 0;
    let maxDd = 0;
    const dailyPnls: number[] = [];
    for (const d of Array.from(byDay.keys()).sort()) {
      const arr = byDay.get(d)!;
      const dn = arr.reduce((a, x) => a + x.natural_pnl, 0);
      const dc = arr.reduce((a, x) => a + x.limit_pnl, 0);
      dailyPnls.push(dn);
      cumNat += dn;
      cumCob += dc;
      if (cumNat > peak) peak = cumNat;
      const dd = cumNat - peak;
      if (dd < maxDd) maxDd = dd;
      eq.push({ date: d, cumNat, cumCob });
    }

    const yearly = Array.from(byYear.entries())
      .sort((a, b) => a[0].localeCompare(b[0]))
      .map(([yr, arr]) => {
        const w = arr.filter((x) => x.won).length;
        return {
          year: yr,
          trades: arr.length,
          wr: arr.length > 0 ? (w / arr.length) * 100 : 0,
          nat: arr.reduce((a, x) => a + x.natural_pnl, 0),
          cob: arr.reduce((a, x) => a + x.limit_pnl, 0),
          t1: arr.filter((x) => x.tranche === "T1_0935").length,
          t2: arr.filter((x) => x.tranche === "T2_1300").length,
        };
      });

    const n = scopedTrades.length;
    const wins = scopedTrades.filter((x) => x.won).length;
    const gpN = scopedTrades.filter((x) => x.natural_pnl > 0).reduce((a, x) => a + x.natural_pnl, 0);
    const glN = scopedTrades.filter((x) => x.natural_pnl <= 0).reduce((a, x) => a + Math.abs(x.natural_pnl), 0);
    const d1 = scopedTrades.reduce((a, x) => a + x.delay1m_pnl, 0);
    const avgRisk = n > 0 ? scopedTrades.reduce((a, x) => a + x.max_risk_usd, 0) / n : 0;

    let tStat = 0;
    if (dailyPnls.length > 1) {
      const mean = cumNat / dailyPnls.length;
      const variance =
        dailyPnls.reduce((a, v) => a + (v - mean) ** 2, 0) / (dailyPnls.length - 1);
      const sd = Math.sqrt(variance);
      if (sd > 1e-6) tStat = mean / (sd / Math.sqrt(dailyPnls.length));
    }

    const sub = (pred: (t: TradeRec) => boolean) => {
      const arr = scopedTrades.filter(pred);
      const sw = arr.filter((x) => x.won).length;
      return {
        n: arr.length,
        wr: arr.length > 0 ? (sw / arr.length) * 100 : 0,
        nat: arr.reduce((a, x) => a + x.natural_pnl, 0),
      };
    };

    return {
      n,
      wins,
      losses: n - wins,
      wr: n > 0 ? (wins / n) * 100 : 0,
      cumNat,
      cumCob,
      d1,
      pf: glN > 1e-6 ? gpN / glN : gpN > 0 ? 99 : 0,
      maxDd,
      calmar: cumNat > 0 ? cumNat / Math.max(1, Math.abs(maxDd)) : 0,
      avgRisk,
      tStat,
      greenYears: yearly.filter((y) => y.nat > 0).length,
      totalYears: yearly.length,
      t1: sub((t) => t.tranche === "T1_0935"),
      t2: sub((t) => t.tranche === "T2_1300"),
      eq,
      yearly,
    };
  }, [scopedTrades]);

  const blotterCounts = useMemo(() => {
    let w = 0;
    let l = 0;
    for (const t of scopedTrades) {
      if (t.won) w += 1;
      else l += 1;
    }
    return { all: scopedTrades.length, wins: w, loss: l };
  }, [scopedTrades]);

  const filteredChrono = useMemo(() => {
    if (resultFilter === "WINS") return scopedTrades.filter((t) => t.won);
    if (resultFilter === "LOSS") return scopedTrades.filter((t) => !t.won);
    return scopedTrades;
  }, [scopedTrades, resultFilter]);

  const revTrades = useMemo(() => [...filteredChrono].reverse(), [filteredChrono]);

  return (
    <div className="space-y-4">
      {/* Header & SPX/XSP, 10w/15w/20w, 12Δ/15Δ, Guardrail & Exit Toggles */}
      <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <Waves className="h-5 w-5 text-indigo-400" />
              <h1 className="text-lg font-bold text-white">
                VWAP Theta Desk — 5-Year OPRA Backtest ({instrument})
              </h1>
              <span className="rounded-full border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-0.5 text-[10px] font-bold uppercase text-indigo-200">
                100% Real OPRA · $2.60 RT Fee
              </span>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              09:35 CST Post-IB VWAP + 13:00 CST Afternoon Bull Put →{" "}
              {exitMode === "THESIS_DEATH_STOP"
                ? "15:00 Settle / Neg-GEX Thesis-Death Stop (+1m Honest OPRA Fill)"
                : exitMode === "DEEP_BREACH_8PT"
                ? "15:00 Settle / -8pt Short-Strike Breach Stop (+1m Honest OPRA Fill)"
                : "15:00 CST Cash Settle"}
              . Cached locally for instant filtering.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <div className="flex rounded-md border border-indigo-500/40 bg-[#070b11] p-0.5">
              {(["SPX", "XSP"] as Instrument[]).map((ins) => (
                <button
                  key={ins}
                  type="button"
                  onClick={() => setInstrument(ins)}
                  className={`rounded px-2.5 py-1 font-extrabold ${
                    instrument === ins ? "bg-indigo-500 text-white" : "text-slate-300 hover:text-white"
                  }`}
                >
                  {ins} {ins === "XSP" ? "(1/10th)" : ""}
                </button>
              ))}
            </div>

            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {([10, 15, 20] as WidthPts[]).map((w) => (
                <button
                  key={w}
                  type="button"
                  onClick={() => setWidthPts(w)}
                  className={`rounded px-2.5 py-1 font-mono-num font-bold ${
                    widthPts === w ? "bg-emerald-500/25 text-emerald-200" : "text-slate-400 hover:text-white"
                  }`}
                >
                  {instrument === "XSP" ? `$${w / 10}w` : `${w}w`}
                </button>
              ))}
            </div>

            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {([12, 15] as DeltaTier[]).map((d) => (
                <button
                  key={d}
                  type="button"
                  onClick={() => setDeltaTier(d)}
                  className={`rounded px-2.5 py-1 font-mono-num font-bold ${
                    deltaTier === d ? "bg-violet-500/25 text-violet-200" : "text-slate-400 hover:text-white"
                  }`}
                >
                  {d}Δ
                </button>
              ))}
            </div>

            <button
              type="button"
              onClick={() => void fetchFull(true)}
              disabled={loading}
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white disabled:opacity-40"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              Refresh
            </button>

            <Link
              href="/vwap-theta"
              className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
            >
              Live
            </Link>
            <Link
              href="/simulated-vwap-theta"
              className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
            >
              Simulated
            </Link>
          </div>
        </div>

        {/* Pareto Guardrails & Exit Mode Bar */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1 text-[11px] font-bold uppercase text-slate-400">
              <Shield className="h-3.5 w-3.5 text-emerald-400" />
              Pareto Guardrails:
            </span>
            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {(
                [
                  { k: "CORE", lbl: "Core Pareto" },
                  { k: "STRICT_SNIPER", lbl: "Strict Sniper (Default)" },
                  { k: "UNFILTERED", lbl: "Unfiltered" },
                ] as Array<{ k: GuardrailMode; lbl: string }>
              ).map((gm) => (
                <button
                  key={gm.k}
                  type="button"
                  onClick={() => setGuardrailMode(gm.k)}
                  className={`rounded px-2.5 py-1 font-bold ${
                    guardrailMode === gm.k
                      ? "bg-emerald-500/25 text-emerald-200"
                      : "text-slate-400 hover:text-white"
                  }`}
                >
                  {gm.lbl}
                </button>
              ))}
            </div>
            <span className="text-[11px] text-slate-400">{GUARDRAIL_DESC[guardrailMode]}</span>
          </div>

          <div className="flex items-center gap-2">
            <span className="text-[11px] font-bold uppercase text-slate-400">Exit Rule:</span>
            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() => setExitMode("CASH_SETTLE")}
                className={`rounded px-2.5 py-1 font-bold ${
                  exitMode === "CASH_SETTLE"
                    ? "bg-sky-500/25 text-sky-200"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                15:00 Cash Settle
              </button>
              <button
                type="button"
                onClick={() => setExitMode("DEEP_BREACH_8PT")}
                className={`rounded px-2.5 py-1 font-bold ${
                  exitMode === "DEEP_BREACH_8PT"
                    ? "bg-amber-500/25 text-amber-200"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                -8pt Breach Stop
              </button>
              <button
                type="button"
                onClick={() => setExitMode("THESIS_DEATH_STOP")}
                className={`rounded px-2.5 py-1 font-bold ${
                  exitMode === "THESIS_DEATH_STOP"
                    ? "bg-rose-500/25 text-rose-200"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                Neg-GEX Stop (Default)
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* Presets, Date Range, Tranche Filter & Side Filter Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0b111b] p-3">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
            {(["1M", "3M", "6M", "1Y", "ALL"] as const).map((p) => (
              <button
                key={p}
                type="button"
                onClick={() => applyPreset(p)}
                className={`rounded px-2.5 py-1 font-bold ${
                  preset === p ? "bg-indigo-500/25 text-indigo-200" : "text-slate-400 hover:text-white"
                }`}
              >
                {p}
              </button>
            ))}
          </div>

          <div className="flex items-center gap-1.5 rounded-md border border-slate-800 bg-[#070b11] px-2.5 py-1 text-[11px]">
            <Calendar className="h-3.5 w-3.5 text-slate-500" />
            <input
              type="date"
              value={startDate}
              onChange={(e) => {
                setPreset("CUSTOM");
                setStartDate(e.target.value);
              }}
              className="bg-transparent font-mono-num text-white outline-none [color-scheme:dark]"
            />
            <span className="text-slate-600">→</span>
            <input
              type="date"
              value={endDate}
              onChange={(e) => {
                setPreset("CUSTOM");
                setEndDate(e.target.value);
              }}
              className="bg-transparent font-mono-num text-white outline-none [color-scheme:dark]"
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
            {(
              [
                { k: "ALL", lbl: "Combined (09:35 + 13:00)" },
                { k: "T1_0935", lbl: "09:35 Only" },
                { k: "T2_1300", lbl: "13:00 Only" },
              ] as Array<{ k: TrancheFilter; lbl: string }>
            ).map((tf) => (
              <button
                key={tf.k}
                type="button"
                onClick={() => setTrancheFilter(tf.k)}
                className={`rounded px-2.5 py-1 font-bold ${
                  trancheFilter === tf.k ? "bg-emerald-500/25 text-emerald-200" : "text-slate-400 hover:text-white"
                }`}
              >
                {tf.lbl}
              </button>
            ))}
          </div>

          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
            {(
              [
                { k: "ALL", lbl: "All Sides" },
                { k: "BULL_PUT", lbl: "Bull Put" },
                { k: "BEAR_CALL", lbl: "Bear Call" },
              ] as Array<{ k: SideFilter; lbl: string }>
            ).map((sf) => (
              <button
                key={sf.k}
                type="button"
                onClick={() => setSideFilter(sf.k)}
                className={`rounded px-2.5 py-1 font-bold ${
                  sideFilter === sf.k ? "bg-sky-500/25 text-sky-200" : "text-slate-400 hover:text-white"
                }`}
              >
                {sf.lbl}
              </button>
            ))}
          </div>
        </div>
      </div>

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-slate-800 bg-[#0b111b] py-12 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-indigo-400" />
          Loading 5-year {instrument} OPRA VWAP Theta cache ({guardrailMode})...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          {error}
        </div>
      )}

      {!loading && fullData && (
        <>
          {/* KPI Strip */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">
                {instrument} Strict Nat P&amp;L
              </div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-emerald-400">
                {fmtUsd(stats.cumNat)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                +1m Delay: {fmtUsd(stats.d1)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">COB Limit P&amp;L</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-sky-300">
                {fmtUsd(stats.cumCob)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                Avg Risk {fmtUsd(stats.avgRisk, false)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Win Rate</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-white">
                {stats.wr.toFixed(1)}%
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                {stats.wins}W / {stats.losses}L ({stats.n})
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">PF / Daily t</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-amber-300">
                {stats.pf.toFixed(2)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                t {stats.tStat >= 0 ? "+" : ""}
                {stats.tStat.toFixed(2)} · Calmar {stats.calmar.toFixed(2)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Max Drawdown</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-rose-400">
                {fmtUsd(stats.maxDd)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                {stats.greenYears}/{stats.totalYears} Green Years
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Tranche Split</div>
              <div className="mt-1 font-mono-num text-xs text-emerald-300">
                09:35: <strong>{fmtUsd(stats.t1.nat)}</strong> ({stats.t1.n})
              </div>
              <div className="font-mono-num text-xs text-indigo-300">
                13:00: <strong>{fmtUsd(stats.t2.nat)}</strong> ({stats.t2.n})
              </div>
            </div>
          </div>

          {/* Equity Curve */}
          {stats.eq.length >= 2 && (
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="flex items-center gap-4">
                  <span className="inline-flex items-center gap-1.5 font-bold text-slate-200">
                    <LineChart className="h-4 w-4 text-emerald-400" />
                    Cumulative 1-ct {instrument} Equity ({guardrailMode})
                  </span>
                  <span className="font-mono-num text-[11px] text-emerald-300">
                    ━ Strict Natural ({fmtUsd(stats.cumNat)})
                  </span>
                  <span className="font-mono-num text-[11px] text-sky-300">
                    ┄ COB Limit ({fmtUsd(stats.cumCob)})
                  </span>
                </div>
                <span className="font-mono-num text-[11px] text-slate-400">
                  {stats.eq[0].date} → {stats.eq[stats.eq.length - 1].date}
                </span>
              </div>
              <svg viewBox="0 0 920 200" className="h-48 w-full rounded-lg border border-slate-800 bg-[#070b11]">
                {(() => {
                  const vals = stats.eq.flatMap((p) => [p.cumNat, p.cumCob, 0]);
                  const lo = Math.min(...vals);
                  const hi = Math.max(...vals);
                  const span = Math.max(hi - lo, instrument === "XSP" ? 100 : 1000);
                  const xF = (i: number) => 44 + (i / (stats.eq.length - 1)) * 856;
                  const yF = (v: number) => 16 + ((hi - v) / span) * 164;
                  const ptsNat = stats.eq.map((p, i) => `${xF(i).toFixed(1)},${yF(p.cumNat).toFixed(1)}`).join(" ");
                  const ptsCob = stats.eq.map((p, i) => `${xF(i).toFixed(1)},${yF(p.cumCob).toFixed(1)}`).join(" ");
                  return (
                    <>
                      <line x1={44} y1={yF(0)} x2={900} y2={yF(0)} stroke="#334155" strokeDasharray="4,4" />
                      <polyline points={ptsCob} fill="none" stroke="#38bdf8" strokeWidth="1.6" strokeDasharray="4,3" />
                      <polyline points={ptsNat} fill="none" stroke="#10b981" strokeWidth="2.4" />
                    </>
                  );
                })()}
              </svg>
            </div>
          )}

          {/* Annual Attribution */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-2">
            <div className="text-xs font-bold uppercase tracking-wider text-slate-200">
              Annual Attribution ({instrument} · {deltaTier}Δ /{" "}
              {instrument === "XSP" ? `$${widthPts / 10}w` : `${widthPts}w`} · {guardrailMode} ·{" "}
              {exitMode === "THESIS_DEATH_STOP"
                ? "Neg-GEX Stop"
                : exitMode === "DEEP_BREACH_8PT"
                ? "-8pt Stop"
                : "15:00 Settle"})
            </div>
            <div className="overflow-x-auto rounded-lg border border-slate-800/90">
              <table className="w-full text-left font-mono-num text-xs">
                <thead className="border-b border-slate-800 bg-[#070b11] text-[10px] uppercase text-slate-400">
                  <tr>
                    <th className="px-3 py-2">Year</th>
                    <th className="px-3 py-2 text-right">Trades (09:35 / 13:00)</th>
                    <th className="px-3 py-2 text-right">Win Rate</th>
                    <th className="px-3 py-2 text-right">Strict Nat P&amp;L</th>
                    <th className="px-3 py-2 text-right">COB Limit P&amp;L</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {stats.yearly.map((y) => (
                    <tr key={y.year} className="hover:bg-slate-800/30">
                      <td className="px-3 py-2 font-bold text-white">{y.year}</td>
                      <td className="px-3 py-2 text-right text-slate-300">
                        {y.trades} ({y.t1} / {y.t2})
                      </td>
                      <td className="px-3 py-2 text-right text-slate-200">{y.wr.toFixed(1)}%</td>
                      <td className={`px-3 py-2 text-right font-bold ${y.nat >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                        {fmtUsd(y.nat)}
                      </td>
                      <td className={`px-3 py-2 text-right font-bold ${y.cob >= 0 ? "text-sky-300" : "text-rose-400"}`}>
                        {fmtUsd(y.cob)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {/* Settled Trade Blotter */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-3">
                <span className="text-xs font-bold uppercase tracking-wider text-slate-200">
                  VWAP Theta Trade Blotter ({revTrades.length} {instrument} trades)
                </span>
                <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
                  {(
                    [
                      { k: "ALL", lbl: `ALL (${blotterCounts.all})`, activeCls: "bg-slate-700 text-white" },
                      { k: "WINS", lbl: `WINS (${blotterCounts.wins})`, activeCls: "bg-emerald-500/25 text-emerald-200" },
                      { k: "LOSS", lbl: `LOSS (${blotterCounts.loss})`, activeCls: "bg-rose-500/25 text-rose-200" },
                    ] as Array<{ k: ResultFilter; lbl: string; activeCls: string }>
                  ).map((rf) => (
                    <button
                      key={rf.k}
                      type="button"
                      onClick={() => setResultFilter(rf.k)}
                      className={`rounded px-2.5 py-0.5 font-mono-num font-bold ${
                        resultFilter === rf.k ? rf.activeCls : "text-slate-400 hover:text-white"
                      }`}
                    >
                      {rf.lbl}
                    </button>
                  ))}
                </div>
              </div>
              <button
                type="button"
                disabled={filteredChrono.length === 0}
                onClick={() =>
                  exportVwapThetaToExcel({
                    instrument,
                    widthPts,
                    deltaTier,
                    guardrailMode,
                    exitMode,
                    trades: filteredChrono,
                  })
                }
                className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/25 disabled:opacity-40"
              >
                <FileSpreadsheet className="h-3.5 w-3.5" />
                Export to Excel ({instrument})
              </button>
            </div>

            <div className="overflow-x-auto rounded-lg border border-slate-800/90">
              <table className="w-full text-left font-mono-num text-xs">
                <thead className="border-b border-slate-800 bg-[#070b11] text-[10px] uppercase text-slate-400">
                  <tr>
                    <th className="px-2.5 py-2">Date</th>
                    <th className="px-2.5 py-2">Tranche</th>
                    <th className="px-2.5 py-2">Side</th>
                    <th className="px-2.5 py-2">Contract</th>
                    <th className="px-2.5 py-2 text-right">Spot / VWAP</th>
                    <th className="px-2.5 py-2 text-right">Slope / ΔVIX</th>
                    <th className="px-2.5 py-2">Exit</th>
                    <th className="px-2.5 py-2 text-right">Nat Cr</th>
                    <th className="px-2.5 py-2 text-right">Strict Nat P&amp;L</th>
                    <th className="px-2.5 py-2 text-right">COB P&amp;L</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {revTrades.slice(0, 250).map((t, idx) => (
                    <tr key={`${t.date}-${t.tranche}-${idx}`} className="hover:bg-slate-800/30">
                      <td className="px-2.5 py-2 whitespace-nowrap text-slate-200">{t.date}</td>
                      <td className="px-2.5 py-2 whitespace-nowrap text-slate-300">
                        {t.tranche === "T1_0935" ? "09:35" : "13:00"}
                      </td>
                      <td className="px-2.5 py-2">
                        <span
                          className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${
                            t.side === "BULL_PUT"
                              ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                              : "border-rose-500/40 bg-rose-500/15 text-rose-300"
                          }`}
                        >
                          {t.side === "BULL_PUT" ? "PUT" : "CALL"}
                        </span>
                      </td>
                      <td className="px-2.5 py-2 text-white">{t.contract}</td>
                      <td className="px-2.5 py-2 text-right text-slate-300">
                        {t.spot_entry.toFixed(1)} / {t.vwap_entry.toFixed(1)}
                      </td>
                      <td className="px-2.5 py-2 text-right text-slate-400">
                        {(t.vwap_slope_15m ?? 0) >= 0 ? "+" : ""}
                        {(t.vwap_slope_15m ?? 0).toFixed(2)} / {(t.dvix_open ?? 0) >= 0 ? "+" : ""}
                        {(t.dvix_open ?? 0).toFixed(2)}
                      </td>
                      <td className="px-2.5 py-2 whitespace-nowrap">
                        <span
                          className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                            t.exit_reason === "-8pt Breach Stop"
                              ? "border-amber-500/40 bg-amber-500/15 text-amber-200"
                              : "border-slate-700 bg-slate-800/80 text-slate-300"
                          }`}
                        >
                          {t.exit_reason === "-8pt Breach Stop"
                            ? `-8pt Stop (${t.exit_time_cst.replace(" CST", "")})`
                            : "15:00 Settle"}
                        </span>
                      </td>
                      <td className="px-2.5 py-2 text-right text-slate-200">${t.credit_nat.toFixed(2)}</td>
                      <td className={`px-2.5 py-2 text-right font-bold ${t.natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                        {fmtUsd(t.natural_pnl)}
                      </td>
                      <td className={`px-2.5 py-2 text-right font-semibold ${t.limit_pnl >= 0 ? "text-sky-300" : "text-rose-400"}`}>
                        {fmtUsd(t.limit_pnl)}
                      </td>
                    </tr>
                  ))}
                  {revTrades.length === 0 && (
                    <tr>
                      <td colSpan={10} className="px-3 py-6 text-center text-slate-500">
                        No settled trades match the selected filters.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
              {revTrades.length > 250 && (
                <div className="border-t border-slate-800 bg-[#070b11] px-3 py-2 text-center text-[11px] text-slate-400">
                  Showing latest 250 of {revTrades.length} filtered trades (Export to Excel includes all {revTrades.length}).
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
