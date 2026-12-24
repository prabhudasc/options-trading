"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  Calendar,
  CloudDownload,
  FastForward,
  LineChart,
  Play,
  ShieldCheck,
  Waves,
  X,
} from "lucide-react";
import type {
  CrowdedFlowBacktestResponse,
  CrowdedFlowSideMode,
  CrowdedFlowSyncResponse,
  CrowdedFlowTradeRecord,
  Last30mEquityPoint,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type RangePreset = "1M" | "3M" | "6M" | "YTD" | "ALL" | "CUSTOM";
type BlotterFilter = "ALL" | "WIN" | "LOSS";

function fmtUsd(v: number): string {
  const s = v >= 0 ? "+" : "-";
  return `${s}$${Math.abs(v).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
}

function fmtStrike(v: number): string {
  return Number.isInteger(v) ? String(v) : v.toFixed(1);
}

function subtractMonthsIso(endIso: string, months: number): string {
  const [y, m, d] = endIso.split("-").map(Number);
  if (!y || !m || !d) return endIso;
  const dt = new Date(Date.UTC(y, m - 1 - months, d));
  return dt.toISOString().slice(0, 10);
}

function parseEntryMins(entryTimeCst: string): number {
  const clean = entryTimeCst.replace(/\s*CST$/i, "").trim();
  const [hStr, mStr] = clean.split(":");
  const h = Number(hStr);
  const m = Number(mStr);
  if (Number.isNaN(h) || Number.isNaN(m)) return -1;
  return h * 60 + m;
}

interface BucketMetric {
  key: string;
  label: string;
  sublabel: string;
  trades: number;
  wins: number;
  losses: number;
  winRatePct: number;
  limitPnl: number;
  naturalPnl: number;
  avgLambda: number;
}

function summarizeBucket(
  key: string,
  label: string,
  sublabel: string,
  rows: CrowdedFlowTradeRecord[]
): BucketMetric {
  const trades = rows.length;
  const wins = rows.filter((t) => t.is_win).length;
  const losses = trades - wins;
  const winRatePct = trades > 0 ? (100 * wins) / trades : 0;
  const limitPnl = rows.reduce((acc, t) => acc + t.limit_pnl, 0);
  const naturalPnl = rows.reduce((acc, t) => acc + t.natural_pnl, 0);
  const avgLambda = trades > 0 ? rows.reduce((acc, t) => acc + t.kyles_lambda, 0) / trades : 0;
  return {
    key,
    label,
    sublabel,
    trades,
    wins,
    losses,
    winRatePct,
    limitPnl,
    naturalPnl,
    avgLambda,
  };
}

function EquityCurveSvg({ points }: { points: Last30mEquityPoint[] }) {
  if (points.length === 0) {
    return (
      <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-4 text-center text-xs text-slate-500">
        No settled trades in the selected date range to plot an equity curve.
      </div>
    );
  }
  const w = 900;
  const h = 190;
  const padL = 58;
  const padR = 16;
  const padT = 14;
  const padB = 24;
  const innerW = w - padL - padR;
  const innerH = h - padT - padB;
  const ys = [0, ...points.flatMap((p) => [p.cumulative_limit_pnl, p.cumulative_natural_pnl])];
  const minY = Math.min(...ys);
  const maxY = Math.max(...ys);
  const span = Math.max(100, maxY - minY);
  const xAt = (i: number) =>
    points.length === 1 ? padL + innerW / 2 : padL + (i / (points.length - 1)) * innerW;
  const yAt = (v: number) => padT + ((maxY - v) / span) * innerH;

  const limPath = points
    .map((p, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(p.cumulative_limit_pnl).toFixed(1)}`)
    .join(" ");
  const natPath = points
    .map((p, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(p.cumulative_natural_pnl).toFixed(1)}`)
    .join(" ");

  return (
    <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
      <div className="mb-2 flex items-center justify-between text-xs">
        <span className="font-bold uppercase tracking-wider text-white">
          Cumulative Equity Curve (1 Contract, $1.30/leg Fees)
        </span>
        <div className="flex items-center gap-3 text-[10px] text-slate-400">
          <span className="inline-flex items-center gap-1">
            <span className="h-0.5 w-3 bg-emerald-400 inline-block" /> Limit Fill
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="h-0.5 w-3 bg-sky-400 inline-block" /> Natural Fill
          </span>
        </div>
      </div>
      <svg viewBox={`0 0 ${w} ${h}`} className="w-full h-44 overflow-visible">
        <line x1={padL} x2={w - padR} y1={yAt(0)} y2={yAt(0)} stroke="#334155" strokeDasharray="3 3" />
        <text x={padL - 5} y={yAt(maxY) + 4} textAnchor="end" fill="#64748b" fontSize="9" fontFamily="monospace">
          {fmtUsd(maxY)}
        </text>
        <text x={padL - 5} y={yAt(0) + 3} textAnchor="end" fill="#64748b" fontSize="9" fontFamily="monospace">
          $0
        </text>
        <path d={natPath} fill="none" stroke="#38bdf8" strokeWidth="1.5" strokeDasharray="4 2" />
        <path d={limPath} fill="none" stroke="#34d399" strokeWidth="2.2" />
        {points.map((p, i) =>
          i === 0 || i === points.length - 1 || i % Math.max(1, Math.floor(points.length / 6)) === 0 ? (
            <text
              key={`${p.date}-${i}`}
              x={xAt(i)}
              y={h - 6}
              textAnchor="middle"
              fill="#64748b"
              fontSize="8.5"
              fontFamily="monospace"
            >
              {p.date.slice(5)}
            </text>
          ) : null
        )}
      </svg>
    </div>
  );
}

export default function HistoricalCrowdedFlowPage() {
  const [ofiThreshold, setOfiThreshold] = useState<number>(2500);
  const [otmPts, setOtmPts] = useState<number>(15);
  const [maxLambda, setMaxLambda] = useState<string>("");
  const [sideMode, setSideMode] = useState<CrowdedFlowSideMode>("BOTH");

  const [rangePreset, setRangePreset] = useState<RangePreset>("ALL");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [selectedMonth, setSelectedMonth] = useState<string | null>(null);
  const [blotterFilter, setBlotterFilter] = useState<BlotterFilter>("ALL");

  const [data, setData] = useState<CrowdedFlowBacktestResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [syncing, setSyncing] = useState<boolean>(false);
  const [syncMsg, setSyncMsg] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const startDateRef = useRef<string>("");
  const endDateRef = useRef<string>("");
  startDateRef.current = startDate;
  endDateRef.current = endDate;

  const runBacktest = useCallback(
    async (overrideStart?: string, overrideEnd?: string) => {
      abortRef.current?.abort();
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      setLoading(true);
      setError(null);
      const sDate = overrideStart !== undefined ? overrideStart : startDateRef.current;
      const eDate = overrideEnd !== undefined ? overrideEnd : endDateRef.current;
      try {
        const res = await fetch(`${API_BASE}/api/crowded-flow/backtest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: ctrl.signal,
          body: JSON.stringify({
            ticker: "SPX",
            start_date: sDate || null,
            end_date: eDate || null,
            ofi_threshold: ofiThreshold,
            otm_distance_pts: otmPts,
            wing_width: 10.0,
            max_kyles_lambda: maxLambda.trim() ? Number(maxLambda) : null,
            side_mode: sideMode,
          }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = (await res.json()) as CrowdedFlowBacktestResponse;
        if (!ctrl.signal.aborted) {
          setData(json);
          setSelectedMonth((prev) =>
            prev && json.monthly.some((m) => m.period === prev) ? prev : null
          );
          if (!sDate && json.available_start_date) setStartDate(json.available_start_date);
          if (!eDate && json.available_end_date) setEndDate(json.available_end_date);
        }
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") return;
        setError(err instanceof Error ? err.message : "Backtest failed");
      } finally {
        if (abortRef.current === ctrl) setLoading(false);
      }
    },
    [ofiThreshold, otmPts, maxLambda, sideMode]
  );

  useEffect(() => {
    void runBacktest();
    return () => abortRef.current?.abort();
  }, [runBacktest]);

  const handleSelectRangePreset = (preset: Exclude<RangePreset, "CUSTOM">) => {
    setRangePreset(preset);
    const availEnd = data?.available_end_date || endDate;
    const availStart = data?.available_start_date || "";
    if (!availEnd) {
      setStartDate("");
      setEndDate("");
      void runBacktest("", "");
      return;
    }
    if (preset === "ALL") {
      setStartDate(availStart);
      setEndDate(availEnd);
      void runBacktest("", "");
      return;
    }
    if (preset === "YTD") {
      const ytdStart = `${availEnd.slice(0, 4)}-01-01`;
      setStartDate(ytdStart);
      setEndDate(availEnd);
      void runBacktest(ytdStart, availEnd);
      return;
    }
    const months = preset === "1M" ? 1 : preset === "3M" ? 3 : 6;
    const computedStart = subtractMonthsIso(availEnd, months);
    setStartDate(computedStart);
    setEndDate(availEnd);
    void runBacktest(computedStart, availEnd);
  };

  const handleSyncMore = async () => {
    setSyncing(true);
    setSyncMsg(null);
    const syncStart = startDate || data?.available_start_date || "2026-01-01";
    const syncEnd = endDate || null;
    try {
      const res = await fetch(`${API_BASE}/api/crowded-flow/sync`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: "SPX",
          start_date: syncStart,
          end_date: syncEnd,
          max_days: 5,
        }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as CrowdedFlowSyncResponse;
      const rangeLabel = syncEnd ? `${syncStart} → ${syncEnd}` : `from ${syncStart}`;
      setSyncMsg(
        json.synced_dates.length > 0
          ? `Synced ${json.synced_dates.length} new session(s) in ${rangeLabel} (${json.total_cached_count} total cached).`
          : `No additional uncached SPX sessions synced in ${rangeLabel} (${json.total_cached_count} total cached).`
      );
      await runBacktest(startDate, endDate);
    } catch (err) {
      setSyncMsg(err instanceof Error ? `Sync failed: ${err.message}` : "Sync failed");
    } finally {
      setSyncing(false);
    }
  };

  // Microstructure Diagnostics: Entry-Time Buckets & Kyle's Lambda Regime Split
  const timeBuckets = useMemo<BucketMetric[]>(() => {
    const trades = data?.trades ?? [];
    const b1 = trades.filter((t) => {
      const m = parseEntryMins(t.entry_time_cst);
      return m >= 690 && m < 750;
    });
    const b2 = trades.filter((t) => {
      const m = parseEntryMins(t.entry_time_cst);
      return m >= 750 && m < 810;
    });
    const b3 = trades.filter((t) => {
      const m = parseEntryMins(t.entry_time_cst);
      return m >= 810;
    });
    return [
      summarizeBucket("11:30-12:30", "11:30–12:30 CST", "Midday Open Sweep", b1),
      summarizeBucket("12:30-13:30", "12:30–13:30 CST", "Early Afternoon", b2),
      summarizeBucket("13:30-14:15", "13:30–14:15 CST", "Late Window Fade", b3),
    ];
  }, [data]);

  const lambdaRegimes = useMemo<BucketMetric[]>(() => {
    const trades = data?.trades ?? [];
    const lowLam = trades.filter((t) => t.kyles_lambda <= 8.0);
    const highLam = trades.filter((t) => t.kyles_lambda > 8.0);
    return [
      summarizeBucket("LOW_LAMBDA", "Pinning Regime (λ ≤ 8.0)", "Low price impact · Mean-reverting", lowLam),
      summarizeBucket("HIGH_LAMBDA", "Impact Regime (λ > 8.0)", "Elevated price impact · Trend risk", highLam),
    ];
  }, [data]);

  // Month-scoped trades & WIN/LOSS blotter filtering
  const monthScopedTrades = useMemo(() => {
    const all = data?.trades ?? [];
    if (!selectedMonth) return all;
    return all.filter((t) => t.date.startsWith(selectedMonth));
  }, [data, selectedMonth]);

  const blotterCounts = useMemo(() => {
    const wins = monthScopedTrades.filter((t) => t.is_win).length;
    return {
      all: monthScopedTrades.length,
      win: wins,
      loss: monthScopedTrades.length - wins,
    };
  }, [monthScopedTrades]);

  const filteredTrades = useMemo(() => {
    if (blotterFilter === "WIN") return monthScopedTrades.filter((t) => t.is_win);
    if (blotterFilter === "LOSS") return monthScopedTrades.filter((t) => !t.is_win);
    return monthScopedTrades;
  }, [monthScopedTrades, blotterFilter]);

  const s = data?.summary;
  const spxInRange = data?.spx_sessions_in_range ?? 0;
  const missingInRange = data?.missing_dates_in_range ?? 0;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 flex-wrap">
            <LineChart className="h-5 w-5 text-amber-400" />
            <h1 className="text-base font-bold uppercase tracking-wider text-white">
              Historical Crowded-Flow Fade — OPRA Microstructure Backtest
            </h1>
            <span className="rounded-full border border-amber-500/45 bg-amber-500/15 px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider text-amber-200">
              PAPER / INCUBATION ONLY
            </span>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Audits 10-Wide OTM Credit Spreads fading extreme 15m single-leg aggressive sweeps across{" "}
            <strong className="text-slate-200">{data?.cached_days_count ?? "—"}</strong> cached OPRA tick sessions (with live FADE vs. Placebo FOLLOW verification).
          </p>
          <div className="mt-2 rounded-lg border border-amber-500/40 bg-amber-950/30 px-3 py-2 text-xs text-amber-100/90">
            <strong className="text-amber-200">Paper / Incubation Warning:</strong> Only 76 OPRA sessions (46 trades, t = +1.83, 6.3% of 5Y history, zero 2022–2025 data) with -3.01 negative skew and an OFI 2,000→2,500 cliff. Promotion gate: 150+ sessions across multi-year regimes with t ≥ +2.5.
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/crowded-flow"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-teal-300 hover:border-teal-500/40"
          >
            <Waves className="h-3.5 w-3.5" />
            Live Desk
          </Link>
          <Link
            href="/simulated-crowded-flow"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-sky-300 hover:border-sky-500/40"
          >
            <FastForward className="h-3.5 w-3.5" />
            Simulated
          </Link>
          <button
            type="button"
            data-testid="cf-sync-range-btn"
            onClick={() => void handleSyncMore()}
            disabled={syncing || (data != null && spxInRange > 0 && missingInRange === 0)}
            title={
              startDate || endDate
                ? `Sync up to 5 uncached SPX dates in ${startDate || "start"} → ${endDate || "latest"}`
                : "Sync up to 5 uncached SPX dates"
            }
            className="inline-flex items-center gap-1.5 rounded-md border border-teal-500/40 bg-teal-500/15 px-2.5 py-1.5 text-[11px] font-semibold text-teal-200 hover:bg-teal-500/25 disabled:opacity-50"
          >
            <CloudDownload className="h-3.5 w-3.5" />
            {syncing ? "Syncing 5 Days…" : "Sync +5 Dates"}
          </button>
        </div>
      </div>

      {syncMsg && (
        <div className="rounded-md border border-teal-500/35 bg-teal-500/10 px-3 py-2 text-xs text-teal-200">
          {syncMsg}
        </div>
      )}

      {/* Date Range & Strategy Filter Bar */}
      <section className="rounded-lg border border-slate-800 bg-[#0b111b] p-3 space-y-3 text-xs">
        {/* Row 1: Date Selection + Quick Presets + OPRA Cache Coverage */}
        <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-slate-800/80 pb-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1 text-[10px] font-bold uppercase tracking-wider text-slate-400">
              <Calendar className="h-3.5 w-3.5 text-amber-400" />
              Date Range
            </span>
            <div className="inline-flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
              {(["1M", "3M", "6M", "YTD", "ALL"] as const).map((p) => (
                <button
                  key={p}
                  type="button"
                  data-testid={`cf-range-${p}`}
                  onClick={() => handleSelectRangePreset(p)}
                  className={`rounded px-2 py-1 text-[11px] font-semibold transition-colors ${
                    rangePreset === p
                      ? "bg-amber-500/20 text-amber-300"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {p}
                </button>
              ))}
            </div>
            <input
              type="date"
              aria-label="Backtest start date"
              data-testid="cf-start-date"
              value={startDate}
              onChange={(e) => {
                setRangePreset("CUSTOM");
                setStartDate(e.target.value);
              }}
              className="rounded-md border border-slate-700 bg-[#070b11] px-2 py-1 font-mono-num text-xs text-slate-200"
            />
            <span className="text-xs text-slate-500">to</span>
            <input
              type="date"
              aria-label="Backtest end date"
              data-testid="cf-end-date"
              value={endDate}
              onChange={(e) => {
                setRangePreset("CUSTOM");
                setEndDate(e.target.value);
              }}
              className="rounded-md border border-slate-700 bg-[#070b11] px-2 py-1 font-mono-num text-xs text-slate-200"
            />
            <button
              type="button"
              data-testid="cf-run-btn"
              disabled={loading}
              onClick={() => void runBacktest(startDate, endDate)}
              className="inline-flex items-center gap-1 rounded-md border border-emerald-500/45 bg-emerald-500/15 px-3 py-1 text-xs font-bold text-emerald-300 hover:bg-emerald-500/25 disabled:opacity-50"
            >
              <Play className="h-3 w-3 fill-current" />
              {loading ? "Running…" : "Run"}
            </button>
          </div>

          {data && (
            <div
              data-testid="cf-cache-coverage-badge"
              className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 font-mono-num text-[11px] ${
                missingInRange > 0
                  ? "border-amber-500/35 bg-amber-500/10 text-amber-200"
                  : "border-emerald-500/35 bg-emerald-500/10 text-emerald-200"
              }`}
            >
              <span>
                OPRA Cache:{" "}
                <strong>
                  {s?.total_days_scanned ?? 0}/{spxInRange > 0 ? spxInRange : (s?.total_days_scanned ?? 0)}
                </strong>{" "}
                SPX sessions
              </span>
              {missingInRange > 0 ? (
                <span className="text-amber-300/90">· {missingInRange} uncached in range</span>
              ) : (
                spxInRange > 0 && <span className="text-emerald-300/90">· Full coverage</span>
              )}
            </div>
          )}
        </div>

        {/* Row 2: Strategy Parameters & Presets */}
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <label className="block text-[10px] uppercase text-slate-500 mb-1">|15m Aggr OFI| ≥</label>
            <input
              type="number"
              step={250}
              value={ofiThreshold}
              onChange={(e) => setOfiThreshold(Number(e.target.value) || 2500)}
              className="w-24 rounded border border-slate-700 bg-[#070b11] px-2 py-1.5 font-mono-num text-xs text-white"
            />
          </div>
          <div>
            <label className="block text-[10px] uppercase text-slate-500 mb-1">OTM Distance</label>
            <select
              value={otmPts}
              onChange={(e) => setOtmPts(Number(e.target.value))}
              className="rounded border border-slate-700 bg-[#070b11] px-2 py-1.5 font-mono-num text-xs text-white"
            >
              <option value={15}>15 pts OTM (Standard)</option>
              <option value={20}>20 pts OTM (Conservative)</option>
            </select>
          </div>
          <div>
            <label className="block text-[10px] uppercase text-slate-500 mb-1">Max Kyle&apos;s λ</label>
            <select
              value={maxLambda}
              onChange={(e) => setMaxLambda(e.target.value)}
              className="rounded border border-slate-700 bg-[#070b11] px-2 py-1.5 font-mono-num text-xs text-white"
            >
              <option value="">No cap</option>
              <option value="8">λ ≤ 8.0 (Pinning)</option>
            </select>
          </div>
          <div>
            <label className="block text-[10px] uppercase text-slate-500 mb-1">Side</label>
            <select
              value={sideMode}
              onChange={(e) => setSideMode(e.target.value as CrowdedFlowSideMode)}
              className="rounded border border-slate-700 bg-[#070b11] px-2 py-1.5 text-xs text-white"
            >
              <option value="BOTH">Both Sides</option>
              <option value="BEAR_CALL_ONLY">Bear Call Only</option>
              <option value="BULL_PUT_ONLY">Bull Put Only</option>
            </select>
          </div>
          <button
            type="button"
            onClick={() => {
              setOfiThreshold(2500);
              setOtmPts(15);
              setMaxLambda("");
              setSideMode("BOTH");
            }}
            className="rounded border border-teal-500/40 bg-teal-500/10 px-2.5 py-1.5 text-[11px] font-semibold text-teal-300 hover:bg-teal-500/20"
          >
            Preset: Standard 15pt
          </button>
          <button
            type="button"
            onClick={() => {
              setOfiThreshold(2500);
              setOtmPts(20);
              setMaxLambda("8");
              setSideMode("BOTH");
            }}
            className="rounded border border-sky-500/40 bg-sky-500/10 px-2.5 py-1.5 text-[11px] font-semibold text-sky-300 hover:bg-sky-500/20"
          >
            Preset: Conservative 20pt + λ≤8
          </button>
        </div>
      </section>

      {error && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">{error}</div>
      )}

      {s && (
        <>
          {/* KPI Strip */}
          <section className="grid grid-cols-2 gap-2.5 md:grid-cols-3 xl:grid-cols-6">
            <div className="rounded-lg border border-emerald-500/35 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Total Limit P&amp;L</div>
              <div
                data-testid="cf-bt-total-pnl"
                className={`mt-1 font-mono-num text-xl font-bold ${
                  s.total_limit_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {fmtUsd(s.total_limit_pnl)}
              </div>
              <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
                Nat: {fmtUsd(s.total_natural_pnl)}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Win Rate</div>
              <div data-testid="cf-bt-win-rate" className="mt-1 font-mono-num text-xl font-bold text-white">
                {s.win_rate_pct.toFixed(1)}%
              </div>
              <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
                {s.wins}W / {s.losses}L ({s.total_trades}/{s.total_days_scanned} days)
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Profit Factor</div>
              <div className="mt-1 font-mono-num text-xl font-bold text-teal-300">
                {s.profit_factor.toFixed(2)}
              </div>
              <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
                Nat PF: {s.profit_factor_natural.toFixed(2)} · t {s.t_stat >= 0 ? "+" : ""}
                {s.t_stat.toFixed(2)}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Max Drawdown</div>
              <div className="mt-1 font-mono-num text-xl font-bold text-amber-300">
                ${s.max_drawdown.toLocaleString("en-US", { maximumFractionDigits: 0 })}
              </div>
              <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
                Avg Cr ${s.avg_credit_limit.toFixed(2)} · Max L streak {s.max_consecutive_losses}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Bear Call / Bull Put</div>
              <div className="mt-1 font-mono-num text-sm font-bold text-white">
                BC {s.bear_call.win_rate_pct.toFixed(0)}% ({fmtUsd(s.bear_call.limit_pnl)})
              </div>
              <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
                BP {s.bull_put.win_rate_pct.toFixed(0)}% ({fmtUsd(s.bull_put.limit_pnl)})
              </div>
            </div>

            <div className="rounded-lg border border-teal-500/35 bg-teal-950/15 p-3">
              <div className="flex items-center gap-1 text-[10px] uppercase text-teal-300">
                <ShieldCheck className="h-3 w-3" /> Placebo FOLLOW
              </div>
              <div className="mt-1 font-mono-num text-base font-bold text-rose-300">
                {fmtUsd(s.placebo_follow_limit_pnl)} ({s.placebo_follow_win_rate_pct.toFixed(1)}%)
              </div>
              <div className="mt-0.5 font-mono-num text-[10px] text-emerald-300">
                Fade Alpha: {fmtUsd(s.total_limit_pnl - s.placebo_follow_limit_pnl)}
              </div>
            </div>
          </section>

          {/* Microstructure Diagnostics Strip: Entry-Time Buckets + Kyle's Lambda Regime Split */}
          <section
            data-testid="cf-microstructure-diagnostics"
            className="grid grid-cols-1 gap-3 lg:grid-cols-2"
          >
            {/* Entry-Time Buckets */}
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3 space-y-2.5">
              <div className="flex items-center justify-between">
                <h2 className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
                  Entry-Time Bucket Performance (CST)
                </h2>
                <span className="text-[10px] text-slate-500">11:30–14:15 Window</span>
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-3 font-mono-num">
                {timeBuckets.map((b) => (
                  <div
                    key={b.key}
                    data-testid={`cf-time-bucket-${b.key}`}
                    className={`rounded-md border p-2.5 ${
                      b.trades === 0
                        ? "border-slate-800 bg-[#070b11]"
                        : b.limitPnl >= 0
                          ? "border-emerald-500/25 bg-emerald-500/5"
                          : "border-rose-500/25 bg-rose-500/5"
                    }`}
                  >
                    <div className="text-[11px] font-bold text-white">{b.label}</div>
                    <div className="text-[10px] text-slate-500">{b.sublabel}</div>
                    <div
                      className={`mt-1.5 text-sm font-bold ${
                        b.trades === 0
                          ? "text-slate-500"
                          : b.limitPnl >= 0
                            ? "text-emerald-300"
                            : "text-rose-300"
                      }`}
                    >
                      {b.trades > 0 ? fmtUsd(b.limitPnl) : "—"}
                    </div>
                    <div className="mt-0.5 text-[10px] text-slate-400">
                      {b.trades > 0
                        ? `${b.wins}W/${b.losses}L · ${b.winRatePct.toFixed(0)}% WR`
                        : "0 trades"}
                    </div>
                    {b.trades > 0 && (
                      <div className="text-[10px] text-slate-500">Nat {fmtUsd(b.naturalPnl)}</div>
                    )}
                  </div>
                ))}
              </div>
            </div>

            {/* Kyle's Lambda Regime Split */}
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3 space-y-2.5">
              <div className="flex items-center justify-between">
                <h2 className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
                  Kyle&apos;s λ Regime Split (Pinning vs. Impact)
                </h2>
                <span className="text-[10px] text-slate-500">Threshold λ = 8.0</span>
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 font-mono-num">
                {lambdaRegimes.map((r) => (
                  <div
                    key={r.key}
                    data-testid={`cf-lambda-regime-${r.key}`}
                    className={`rounded-md border p-2.5 ${
                      r.trades === 0
                        ? "border-slate-800 bg-[#070b11]"
                        : r.limitPnl >= 0
                          ? "border-teal-500/30 bg-teal-500/6"
                          : "border-rose-500/30 bg-rose-500/6"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11px] font-bold text-white">{r.label}</span>
                      <span className="text-[10px] text-slate-400">{r.trades} tr</span>
                    </div>
                    <div className="text-[10px] text-slate-500">{r.sublabel}</div>
                    <div className="mt-1.5 flex items-baseline justify-between">
                      <span
                        className={`text-sm font-bold ${
                          r.trades === 0
                            ? "text-slate-500"
                            : r.limitPnl >= 0
                              ? "text-emerald-300"
                              : "text-rose-300"
                        }`}
                      >
                        {r.trades > 0 ? fmtUsd(r.limitPnl) : "—"}
                      </span>
                      <span className="text-[11px] font-semibold text-slate-200">
                        {r.trades > 0 ? `${r.winRatePct.toFixed(1)}% WR` : "0%"}
                      </span>
                    </div>
                    <div className="mt-0.5 flex items-center justify-between text-[10px] text-slate-400">
                      <span>{r.trades > 0 ? `${r.wins}W / ${r.losses}L` : "0 trades"}</span>
                      <span>
                        {r.trades > 0
                          ? `Nat ${fmtUsd(r.naturalPnl)} · Avg λ ${r.avgLambda.toFixed(1)}`
                          : "—"}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </section>

          {/* Full-Width Equity Curve */}
          <EquityCurveSvg points={data.equity_curve} />

          {/* Clickable Month-Wise Profit Cards Grid (Matching Historical Gamma-Flip) */}
          <section className="rounded-lg border border-slate-800 bg-[#0b111b] p-3 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-xs font-bold uppercase tracking-wider text-white">
                Month-Wise Profit Breakdown ({s.green_months}/{s.total_months} Green — Click Month to Filter)
              </h2>
              {selectedMonth && (
                <button
                  type="button"
                  data-testid="cf-clear-month-filter"
                  onClick={() => setSelectedMonth(null)}
                  className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 text-[11px] font-semibold text-sky-300 hover:bg-sky-500/25"
                >
                  <X className="h-3 w-3" />
                  Clear Month Filter ({selectedMonth})
                </button>
              )}
            </div>

            {data.monthly.length === 0 ? (
              <div className="rounded border border-slate-800/80 bg-[#070b11] p-4 text-center text-xs text-slate-500">
                No cached OPRA sessions in this date range. Click <strong>Sync +5 Dates</strong> above to backfill.
              </div>
            ) : (
              <div
                data-testid="cf-monthly-cards-grid"
                className="grid grid-cols-2 gap-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-6 font-mono-num"
              >
                {data.monthly.map((m) => {
                  const active = selectedMonth === m.period;
                  const losses = Math.max(0, m.trades - m.wins);
                  const wr = m.trades > 0 ? ((100 * m.wins) / m.trades).toFixed(0) : "0";
                  return (
                    <button
                      key={m.period}
                      type="button"
                      data-testid={`cf-month-card-${m.period}`}
                      onClick={() => setSelectedMonth(active ? null : m.period)}
                      className={`rounded-md border p-2.5 text-left transition-colors ${
                        active
                          ? "border-sky-400 bg-sky-500/20 ring-1 ring-sky-400/50"
                          : m.trades === 0
                            ? "border-slate-800 bg-[#070b11] hover:border-slate-600"
                            : m.limit_pnl >= 0
                              ? "border-emerald-500/30 bg-emerald-500/8 hover:border-emerald-400/60"
                              : "border-rose-500/30 bg-rose-500/8 hover:border-rose-400/60"
                      }`}
                    >
                      <div className="flex items-center justify-between text-[11px] text-slate-300">
                        <span className="font-bold text-white">{m.period}</span>
                        <span>
                          {m.trades} tr · {wr}%
                        </span>
                      </div>
                      <div
                        className={`mt-1 text-sm font-bold ${
                          m.trades === 0
                            ? "text-slate-500"
                            : m.limit_pnl >= 0
                              ? "text-emerald-300"
                              : "text-rose-300"
                        }`}
                      >
                        {m.trades > 0 ? fmtUsd(m.limit_pnl) : "$0"}
                      </div>
                      <div className="mt-0.5 flex items-center justify-between text-[10px] text-slate-400">
                        <span>Nat {fmtUsd(m.natural_pnl)}</span>
                        <span>
                          {m.wins}W/{losses}L
                        </span>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </section>

          {/* Settled Trade Blotter with ALL / WIN / LOSS Filter */}
          <section className="rounded-lg border border-slate-800 bg-[#0b111b] overflow-hidden">
            <div className="border-b border-slate-800 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-xs font-bold uppercase tracking-wider text-white">
                  Settled Trade Blotter ({filteredTrades.length} Trade{filteredTrades.length === 1 ? "" : "s"}
                  {selectedMonth ? ` in ${selectedMonth}` : ""} — click date to replay in Simulated)
                </h2>
                {selectedMonth && (
                  <span className="rounded border border-sky-500/40 bg-sky-500/15 px-1.5 py-0.5 font-mono-num text-[10px] font-semibold text-sky-300">
                    Month: {selectedMonth}
                  </span>
                )}
              </div>

              <div
                role="group"
                aria-label="Filter settled trades by outcome"
                className="inline-flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 font-mono-num"
              >
                {(
                  [
                    { key: "ALL" as BlotterFilter, label: `ALL (${blotterCounts.all})`, activeCls: "bg-sky-500/20 text-sky-300" },
                    { key: "WIN" as BlotterFilter, label: `WIN (${blotterCounts.win})`, activeCls: "bg-emerald-500/20 text-emerald-300" },
                    { key: "LOSS" as BlotterFilter, label: `LOSS (${blotterCounts.loss})`, activeCls: "bg-rose-500/20 text-rose-300" },
                  ] as const
                ).map((item) => (
                  <button
                    key={item.key}
                    type="button"
                    data-testid={`cf-blotter-filter-${item.key}`}
                    onClick={() => setBlotterFilter(item.key)}
                    className={`rounded px-2.5 py-1 text-[10px] font-bold uppercase transition-colors ${
                      blotterFilter === item.key
                        ? item.activeCls
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="overflow-x-auto">
              <table data-testid="cf-bt-trades-table" className="w-full text-left text-xs border-collapse">
                <thead>
                  <tr className="border-b border-slate-800 bg-[#070b11] text-[10px] uppercase text-slate-500">
                    <th className="px-3 py-2">Date</th>
                    <th className="px-3 py-2">Entry</th>
                    <th className="px-3 py-2">Spread</th>
                    <th className="px-3 py-2 text-center">Result</th>
                    <th className="px-3 py-2 text-right">15m OFI</th>
                    <th className="px-3 py-2 text-right">λ</th>
                    <th className="px-3 py-2 text-right">Spot → Settle</th>
                    <th className="px-3 py-2 text-right">Credit</th>
                    <th className="px-3 py-2 text-right">Limit P&amp;L</th>
                    <th className="px-3 py-2 text-right">Nat P&amp;L</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredTrades.length === 0 ? (
                    <tr>
                      <td colSpan={10} className="px-3 py-6 text-center text-xs text-slate-500">
                        No {blotterFilter === "ALL" ? "" : `${blotterFilter.toLowerCase()} `}trades found
                        {selectedMonth ? ` in ${selectedMonth}` : " for the selected filters"}.
                      </td>
                    </tr>
                  ) : (
                    filteredTrades.map((t) => (
                      <tr key={t.date} className="border-b border-slate-800/50 hover:bg-slate-800/30 font-mono-num">
                        <td className="px-3 py-2">
                          <Link href={`/simulated-crowded-flow?date=${t.date}`} className="text-sky-300 hover:underline">
                            {t.date}
                          </Link>
                        </td>
                        <td className="px-3 py-2 text-slate-300">{t.entry_time_cst}</td>
                        <td className="px-3 py-2 font-semibold text-white">
                          {t.direction === "BEAR_CALL_SPREAD" ? "BC" : "BP"} {fmtStrike(t.short_strike)}/{fmtStrike(t.long_strike)}
                          {t.right}
                        </td>
                        <td className="px-3 py-2 text-center">
                          <span
                            className={`inline-block rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase ${
                              t.is_win
                                ? "border-emerald-500/35 bg-emerald-500/15 text-emerald-300"
                                : "border-rose-500/35 bg-rose-500/15 text-rose-300"
                            }`}
                          >
                            {t.is_win ? "WIN" : "LOSS"}
                          </span>
                        </td>
                        <td className={`px-3 py-2 text-right ${t.aggr_ofi_15m > 0 ? "text-rose-300" : "text-emerald-300"}`}>
                          {t.aggr_ofi_15m >= 0 ? "+" : ""}
                          {t.aggr_ofi_15m.toLocaleString()}
                        </td>
                        <td className="px-3 py-2 text-right text-slate-300">{t.kyles_lambda.toFixed(1)}</td>
                        <td className="px-3 py-2 text-right text-slate-300">
                          {t.spot_entry.toFixed(1)} → {t.settle_spot.toFixed(1)}
                        </td>
                        <td className="px-3 py-2 text-right text-slate-200">${t.credit_limit.toFixed(2)}</td>
                        <td className={`px-3 py-2 text-right font-bold ${t.is_win ? "text-emerald-300" : "text-rose-300"}`}>
                          {fmtUsd(t.limit_pnl)}
                        </td>
                        <td className={`px-3 py-2 text-right ${t.natural_pnl >= 0 ? "text-emerald-400/80" : "text-rose-400/80"}`}>
                          {fmtUsd(t.natural_pnl)}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}

      {loading && !data && (
        <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-8 text-center text-xs text-slate-400">
          Running Crowded-Flow Fade backtest across cached OPRA tick sessions…
        </div>
      )}
    </div>
  );
}
