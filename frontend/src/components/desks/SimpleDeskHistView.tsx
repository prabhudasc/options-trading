"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Calendar, FileSpreadsheet, LineChart, Loader2, RefreshCw } from "lucide-react";
import * as XLSX from "xlsx-js-style";
import type { SimpleDeskKind } from "./SimpleDeskLiveView";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type DatePreset = "1M" | "3M" | "6M" | "1Y" | "ALL" | "CUSTOM";
type ResultFilter = "ALL" | "WINS" | "LOSS";

interface EquityPt {
  date: string;
  daily_limit_pnl: number;
  cumulative_limit_pnl: number;
  cumulative_natural_pnl: number;
}

interface PeriodPnl {
  period: string;
  trades: number;
  wins: number;
  limit_pnl: number;
  natural_pnl: number;
}

interface HistTrade {
  date: string;
  expiration?: string;
  entry_time_cst: string;
  exit_time_cst: string;
  spot_entry: number;
  spot_settle: number;
  gap_pct?: number;
  day_ret_pct?: number;
  credit_nat: number;
  credit_cob: number;
  max_risk_nat_usd: number;
  natural_pnl: number;
  limit_pnl: number;
  delay1m_pnl: number;
  won: boolean;
  contract: string;
}

interface HistSummary {
  total_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  net_nat_pnl: number;
  net_cob_pnl: number;
  net_delay1m_pnl: number;
  profit_factor_nat: number;
  profit_factor_cob: number;
  max_dd_nat: number;
  avg_risk_nat: number;
  green_years: number;
  total_years: number;
  t_stat: number;
}

interface HistResponse {
  ticker: string;
  start_date: string;
  end_date: string;
  summary: HistSummary;
  equity_curve: EquityPt[];
  yearly: PeriodPnl[];
  monthly: PeriodPnl[];
  trades: HistTrade[];
}

const FULL_CACHE = new Map<string, HistResponse>();

function readSessionCache(key: string): HistResponse | null {
  if (FULL_CACHE.has(key)) return FULL_CACHE.get(key)!;
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as HistResponse;
    if (parsed && Array.isArray(parsed.trades)) {
      FULL_CACHE.set(key, parsed);
      return parsed;
    }
  } catch {
    // ignore storage errors
  }
  return null;
}

function writeSessionCache(key: string, val: HistResponse): void {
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
  const s = Math.abs(v).toLocaleString("en-US", { maximumFractionDigits: 0 });
  if (!signed) return v < 0 ? `-$${s}` : `$${s}`;
  return `${v >= 0 ? "+" : "-"}$${s}`;
}

function computeClientView(
  trades: HistTrade[],
  rangeStart: string,
  rangeEnd: string
): {
  summary: HistSummary;
  equity_curve: EquityPt[];
  yearly: PeriodPnl[];
  start_date: string;
  end_date: string;
} {
  const equity_curve: EquityPt[] = [];
  const byY = new Map<string, HistTrade[]>();
  let cum = 0;
  let cumCob = 0;
  let peak = 0;
  let maxDd = 0;
  let gpN = 0;
  let glN = 0;
  let gpC = 0;
  let glC = 0;
  let wins = 0;
  let sumDelay = 0;
  let sumRisk = 0;

  for (const t of trades) {
    cum += t.natural_pnl;
    cumCob += t.limit_pnl;
    sumDelay += t.delay1m_pnl;
    sumRisk += t.max_risk_nat_usd;
    if (cum > peak) peak = cum;
    const dd = cum - peak;
    if (dd < maxDd) maxDd = dd;
    if (t.won) wins += 1;
    if (t.natural_pnl > 0) gpN += t.natural_pnl;
    else glN += Math.abs(t.natural_pnl);
    if (t.limit_pnl > 0) gpC += t.limit_pnl;
    else glC += Math.abs(t.limit_pnl);

    equity_curve.push({
      date: t.date,
      daily_limit_pnl: Number(t.limit_pnl.toFixed(2)),
      cumulative_limit_pnl: Number(cumCob.toFixed(2)),
      cumulative_natural_pnl: Number(cum.toFixed(2)),
    });
    const yr = t.date.slice(0, 4);
    const arr = byY.get(yr);
    if (arr) arr.push(t);
    else byY.set(yr, [t]);
  }

  const yearly: PeriodPnl[] = Array.from(byY.entries())
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([yr, arr]) => ({
      period: yr,
      trades: arr.length,
      wins: arr.filter((x) => x.won).length,
      limit_pnl: Number(arr.reduce((acc, x) => acc + x.limit_pnl, 0).toFixed(2)),
      natural_pnl: Number(arr.reduce((acc, x) => acc + x.natural_pnl, 0).toFixed(2)),
    }));

  const n = trades.length;
  let tStat = 0;
  if (n > 1) {
    const mean = cum / n;
    const variance =
      trades.reduce((acc, x) => acc + (x.natural_pnl - mean) ** 2, 0) / (n - 1);
    const sd = Math.sqrt(variance);
    if (sd > 1e-6) tStat = mean / (sd / Math.sqrt(n));
  }

  return {
    start_date: rangeStart || (trades[0]?.date ?? ""),
    end_date: rangeEnd || (trades[n - 1]?.date ?? ""),
    equity_curve,
    yearly,
    summary: {
      total_trades: n,
      wins,
      losses: n - wins,
      win_rate_pct: n > 0 ? Number(((wins / n) * 100).toFixed(1)) : 0,
      net_nat_pnl: Number(cum.toFixed(2)),
      net_cob_pnl: Number(cumCob.toFixed(2)),
      net_delay1m_pnl: Number(sumDelay.toFixed(2)),
      profit_factor_nat: glN > 1e-6 ? Number((gpN / glN).toFixed(2)) : gpN > 0 ? 99 : 0,
      profit_factor_cob: glC > 1e-6 ? Number((gpC / glC).toFixed(2)) : gpC > 0 ? 99 : 0,
      max_dd_nat: Number(maxDd.toFixed(2)),
      avg_risk_nat: n > 0 ? Number((sumRisk / n).toFixed(2)) : 0,
      green_years: yearly.filter((y) => y.natural_pnl > 0).length,
      total_years: yearly.length,
      t_stat: Number(tStat.toFixed(2)),
    },
  };
}

export function SimpleDeskHistView({ kind }: { kind: SimpleDeskKind }) {
  const isGap = kind === "GAP_UP_TRAP";
  const endpointBase = isGap ? "/api/gap-up-trap" : "/api/overnight-fear-dip";
  const title = isGap
    ? "Gap-Up Trap — 5-Year Historical Backtest"
    : "Overnight Fear-Dip 1DTE — 5-Year Historical Backtest";
  const liveHref = isGap ? "/gap-up-trap" : "/overnight-fear-dip";
  const simHref = isGap ? "/simulated-gap-up-trap" : "/simulated-overnight-fear-dip";

  const [widthPts, setWidthPts] = useState<number>(10);
  const [preset, setPreset] = useState<DatePreset>("ALL");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [resultFilter, setResultFilter] = useState<ResultFilter>("ALL");

  const [fullData, setFullData] = useState<HistResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const cacheKey = `simple_desk_hist_v1:${kind}:${widthPts}`;

  const fetchFullHistory = useCallback(
    async (forceRefresh = false) => {
      if (!forceRefresh) {
        const hit = readSessionCache(cacheKey);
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
        const res = await fetch(`${API_BASE}${endpointBase}/backtest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ticker: "SPX",
            start_date: null,
            end_date: null,
            width_pts: widthPts,
          }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = (await res.json()) as HistResponse;
        writeSessionCache(cacheKey, json);
        setFullData(json);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load backtest");
      } finally {
        setLoading(false);
      }
    },
    [cacheKey, endpointBase, widthPts]
  );

  useEffect(() => {
    void fetchFullHistory(false);
  }, [fetchFullHistory]);

  const anchorEndDate = useMemo(() => {
    if (!fullData) return "";
    return fullData.end_date || fullData.trades[fullData.trades.length - 1]?.date || "";
  }, [fullData]);

  const applyPreset = (p: Exclude<DatePreset, "CUSTOM">) => {
    setPreset(p);
    if (p === "ALL" || !anchorEndDate) {
      setStartDate("");
      setEndDate("");
      return;
    }
    const monthsMap: Record<"1M" | "3M" | "6M" | "1Y", number> = {
      "1M": 1,
      "3M": 3,
      "6M": 6,
      "1Y": 12,
    };
    setStartDate(shiftMonthsIso(anchorEndDate, monthsMap[p]));
    setEndDate(anchorEndDate);
  };

  // Instantaneous 0ms client-side date slicing
  const dateFilteredTrades = useMemo(() => {
    if (!fullData) return [];
    return fullData.trades.filter((t) => {
      if (startDate && t.date < startDate) return false;
      if (endDate && t.date > endDate) return false;
      return true;
    });
  }, [fullData, startDate, endDate]);

  const view = useMemo(
    () =>
      fullData
        ? computeClientView(
            dateFilteredTrades,
            startDate || fullData.start_date,
            endDate || fullData.end_date
          )
        : null,
    [fullData, dateFilteredTrades, startDate, endDate]
  );

  const blotterCounts = useMemo(() => {
    let w = 0;
    let l = 0;
    for (const t of dateFilteredTrades) {
      if (t.won) w += 1;
      else l += 1;
    }
    return { all: dateFilteredTrades.length, wins: w, loss: l };
  }, [dateFilteredTrades]);

  const filteredBlotterTrades = useMemo(() => {
    const base =
      resultFilter === "WINS"
        ? dateFilteredTrades.filter((t) => t.won)
        : resultFilter === "LOSS"
        ? dateFilteredTrades.filter((t) => !t.won)
        : dateFilteredTrades;
    return [...base].reverse();
  }, [dateFilteredTrades, resultFilter]);

  const exportExcel = () => {
    if (filteredBlotterTrades.length === 0) return;
    const chrono = [...filteredBlotterTrades].reverse();
    const rows = chrono.map((t) => ({
      Date: t.date,
      ...(t.expiration ? { Expiration: t.expiration } : {}),
      Entry: t.entry_time_cst,
      Exit: t.exit_time_cst,
      Contract: t.contract,
      "Spot Entry": t.spot_entry,
      "Spot Settle": t.spot_settle,
      "Nat Credit": t.credit_nat,
      "COB Credit": t.credit_cob,
      "Max Risk ($)": t.max_risk_nat_usd,
      "Strict Nat P&L ($)": t.natural_pnl,
      "COB Limit P&L ($)": t.limit_pnl,
      "+1m Delay P&L ($)": t.delay1m_pnl,
      Result: t.won ? "WIN" : "LOSS",
    }));
    const wb = XLSX.utils.book_new();
    const ws = XLSX.utils.json_to_sheet(rows);
    XLSX.utils.book_append_sheet(wb, ws, "Trades");
    const slug = isGap ? `gap_up_trap_${widthPts}w` : "overnight_fear_dip_1dte";
    const filterTag = resultFilter !== "ALL" ? `_${resultFilter.toLowerCase()}` : "";
    const rangeTag =
      chrono.length > 0 ? `_${chrono[0].date}_to_${chrono[chrono.length - 1].date}` : "";
    XLSX.writeFile(wb, `${slug}${filterTag}${rangeTag}.xlsx`);
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0b111b] p-4">
        <div>
          <div className="flex items-center gap-2">
            <LineChart className={`h-5 w-5 ${isGap ? "text-rose-400" : "text-teal-400"}`} />
            <h1 className="text-lg font-bold text-white">{title}</h1>
            <span className="rounded-full border border-slate-700 bg-slate-800/80 px-2.5 py-0.5 text-[10px] font-bold uppercase text-slate-300">
              1-ct Strict Natural + COB + +1m Delay
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Strictly causal 5-year OPRA backtest ($1.30/leg fees, $0 exit slippage via 15:00 CST cash settlement). Cached locally for instant date filtering.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          {isGap && (
            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {[10, 5].map((w) => (
                <button
                  key={w}
                  type="button"
                  onClick={() => setWidthPts(w)}
                  className={`rounded px-2.5 py-1 font-bold ${
                    widthPts === w ? "bg-rose-500/20 text-rose-200" : "text-slate-400"
                  }`}
                >
                  {w}w
                </button>
              ))}
            </div>
          )}

          <button
            type="button"
            onClick={() => void fetchFullHistory(true)}
            disabled={loading}
            title="Refresh cached 5-year history from backend"
            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white disabled:opacity-40"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>

          <Link
            href={liveHref}
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
          >
            Live
          </Link>
          <Link
            href={simHref}
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
          >
            Simulated
          </Link>
        </div>
      </div>

      {/* Instant Preset & Custom Date Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0b111b] p-3">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
            {(["1M", "3M", "6M", "1Y", "ALL"] as const).map((p) => (
              <button
                key={p}
                type="button"
                onClick={() => applyPreset(p)}
                className={`rounded px-2.5 py-1 font-bold transition-colors ${
                  preset === p
                    ? isGap
                      ? "bg-rose-500/25 text-rose-200"
                      : "bg-teal-500/25 text-teal-200"
                    : "text-slate-400 hover:text-white"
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

        {view && (
          <div className="font-mono-num text-[11px] text-slate-400">
            Showing <strong className="text-slate-200">{view.summary.total_trades}</strong> trades
            {view.start_date && view.end_date ? ` (${view.start_date} → ${view.end_date})` : ""}
          </div>
        )}
      </div>

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-slate-800 bg-[#0b111b] py-12 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
          Loading 5-year OPRA backtest cache...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          {error}
        </div>
      )}

      {!loading && view && (
        <>
          {/* KPI Strip */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Strict Natural P&amp;L</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-emerald-400">
                {fmtUsd(view.summary.net_nat_pnl)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                +1m Delay: {fmtUsd(view.summary.net_delay1m_pnl)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">COB Limit P&amp;L</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-sky-300">
                {fmtUsd(view.summary.net_cob_pnl)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                PF {view.summary.profit_factor_cob.toFixed(2)} COB
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Win Rate</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-white">
                {view.summary.win_rate_pct.toFixed(1)}%
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                {view.summary.wins}W / {view.summary.losses}L ({view.summary.total_trades})
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Profit Factor / t</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-emerald-300">
                {view.summary.profit_factor_nat.toFixed(2)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                t-stat {view.summary.t_stat >= 0 ? "+" : ""}
                {view.summary.t_stat.toFixed(2)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Max Drawdown</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-rose-400">
                {fmtUsd(view.summary.max_dd_nat)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                Avg Risk {fmtUsd(view.summary.avg_risk_nat, false)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Green Years</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-white">
                {view.summary.green_years} / {view.summary.total_years}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                {view.start_date} → {view.end_date}
              </div>
            </div>
          </div>

          {/* Equity Curve */}
          {view.equity_curve.length >= 2 && (
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4">
              <div className="mb-2 flex items-center justify-between text-xs">
                <span className="font-bold text-slate-200">
                  Cumulative 1-Contract Equity (Strict Natural vs COB Limit)
                </span>
                <span className="font-mono-num text-[11px] text-slate-400">
                  {view.equity_curve[0].date} → {view.equity_curve[view.equity_curve.length - 1].date}
                </span>
              </div>
              <svg viewBox="0 0 920 200" className="h-48 w-full rounded-lg border border-slate-800 bg-[#070b11]">
                {(() => {
                  const vals = view.equity_curve.flatMap((p) => [
                    p.cumulative_natural_pnl,
                    p.cumulative_limit_pnl,
                    0,
                  ]);
                  const lo = Math.min(...vals);
                  const hi = Math.max(...vals);
                  const span = Math.max(hi - lo, 500);
                  const xF = (i: number) => 48 + (i / (view.equity_curve.length - 1)) * 852;
                  const yF = (v: number) => 16 + ((hi - v) / span) * 164;
                  const natP = view.equity_curve
                    .map((p, i) => `${xF(i).toFixed(1)},${yF(p.cumulative_natural_pnl).toFixed(1)}`)
                    .join(" ");
                  const cobP = view.equity_curve
                    .map((p, i) => `${xF(i).toFixed(1)},${yF(p.cumulative_limit_pnl).toFixed(1)}`)
                    .join(" ");
                  return (
                    <>
                      <line x1={48} y1={yF(0)} x2={900} y2={yF(0)} stroke="#334155" strokeDasharray="4,4" />
                      <polyline points={cobP} fill="none" stroke="#38bdf8" strokeWidth="1.6" strokeDasharray="4,3" />
                      <polyline points={natP} fill="none" stroke="#10b981" strokeWidth="2.4" />
                    </>
                  );
                })()}
              </svg>
            </div>
          )}

          {/* Yearly Breakdown */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-2">
            <div className="text-xs font-bold uppercase tracking-wider text-slate-200">
              Annual Performance Attribution
            </div>
            <div className="overflow-x-auto rounded-lg border border-slate-800/90">
              <table className="w-full text-left font-mono-num text-xs">
                <thead className="border-b border-slate-800 bg-[#070b11] text-[10px] uppercase text-slate-400">
                  <tr>
                    <th className="px-3 py-2">Year</th>
                    <th className="px-3 py-2 text-right">Trades</th>
                    <th className="px-3 py-2 text-right">Win Rate</th>
                    <th className="px-3 py-2 text-right">Strict Nat P&amp;L</th>
                    <th className="px-3 py-2 text-right">COB Limit P&amp;L</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {view.yearly.map((y) => {
                    const wr = y.trades > 0 ? (y.wins / y.trades) * 100 : 0;
                    return (
                      <tr key={y.period} className="hover:bg-slate-800/30">
                        <td className="px-3 py-2 font-bold text-white">{y.period}</td>
                        <td className="px-3 py-2 text-right text-slate-300">{y.trades}</td>
                        <td className="px-3 py-2 text-right text-slate-200">{wr.toFixed(1)}%</td>
                        <td
                          className={`px-3 py-2 text-right font-bold ${
                            y.natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                          }`}
                        >
                          {fmtUsd(y.natural_pnl)}
                        </td>
                        <td
                          className={`px-3 py-2 text-right font-bold ${
                            y.limit_pnl >= 0 ? "text-sky-300" : "text-rose-400"
                          }`}
                        >
                          {fmtUsd(y.limit_pnl)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>

          {/* Trade Blotter */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-3">
                <span className="text-xs font-bold uppercase tracking-wider text-slate-200">
                  Settled Trade Blotter ({filteredBlotterTrades.length} trades)
                </span>
                <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
                  {(
                    [
                      { k: "ALL", lbl: `ALL (${blotterCounts.all})`, activeCls: "bg-slate-700 text-white" },
                      {
                        k: "WINS",
                        lbl: `WINS (${blotterCounts.wins})`,
                        activeCls: "bg-emerald-500/25 text-emerald-200",
                      },
                      {
                        k: "LOSS",
                        lbl: `LOSS (${blotterCounts.loss})`,
                        activeCls: "bg-rose-500/25 text-rose-200",
                      },
                    ] as Array<{ k: ResultFilter; lbl: string; activeCls: string }>
                  ).map((rf) => (
                    <button
                      key={rf.k}
                      type="button"
                      onClick={() => setResultFilter(rf.k)}
                      className={`rounded px-2.5 py-0.5 font-mono-num font-bold transition-colors ${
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
                disabled={filteredBlotterTrades.length === 0}
                onClick={exportExcel}
                className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/25 disabled:opacity-40"
              >
                <FileSpreadsheet className="h-3.5 w-3.5" />
                Export to Excel
              </button>
            </div>
            <div className="overflow-x-auto rounded-lg border border-slate-800/90">
              <table className="w-full text-left font-mono-num text-xs">
                <thead className="border-b border-slate-800 bg-[#070b11] text-[10px] uppercase text-slate-400">
                  <tr>
                    <th className="px-2.5 py-2">Date</th>
                    <th className="px-2.5 py-2">Contract</th>
                    <th className="px-2.5 py-2 text-right">Entry Spot</th>
                    <th className="px-2.5 py-2 text-right">Settle Spot</th>
                    <th className="px-2.5 py-2 text-right">Nat Cr</th>
                    <th className="px-2.5 py-2 text-right">Max Risk</th>
                    <th className="px-2.5 py-2 text-right">Strict Nat P&amp;L</th>
                    <th className="px-2.5 py-2 text-right">COB P&amp;L</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {filteredBlotterTrades.map((t, idx) => (
                    <tr key={`${t.date}-${idx}`} className="hover:bg-slate-800/30">
                      <td className="px-2.5 py-2 whitespace-nowrap text-slate-200">{t.date}</td>
                      <td className="px-2.5 py-2 text-white">{t.contract}</td>
                      <td className="px-2.5 py-2 text-right text-slate-300">{t.spot_entry.toFixed(1)}</td>
                      <td className="px-2.5 py-2 text-right text-slate-300">{t.spot_settle.toFixed(1)}</td>
                      <td className="px-2.5 py-2 text-right text-slate-200">${t.credit_nat.toFixed(2)}</td>
                      <td className="px-2.5 py-2 text-right text-slate-300">
                        {fmtUsd(t.max_risk_nat_usd, false)}
                      </td>
                      <td
                        className={`px-2.5 py-2 text-right font-bold ${
                          t.natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {fmtUsd(t.natural_pnl)}
                      </td>
                      <td
                        className={`px-2.5 py-2 text-right font-semibold ${
                          t.limit_pnl >= 0 ? "text-sky-300" : "text-rose-400"
                        }`}
                      >
                        {fmtUsd(t.limit_pnl)}
                      </td>
                    </tr>
                  ))}
                  {filteredBlotterTrades.length === 0 && (
                    <tr>
                      <td colSpan={8} className="px-3 py-6 text-center text-slate-500">
                        No settled trades match the selected date range and filter.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
