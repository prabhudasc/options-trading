"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Calendar,
  FileSpreadsheet,
  Flame,
  LineChart,
  Loader2,
  RefreshCw,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import { exportOpeningBellScalpToExcel } from "@/lib/exportExcel";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type Instrument = "SPX" | "XSP";
type BracketView = "OPTION_A" | "OPTION_B" | "COMPARE";
type DeltaTier = 50 | 45 | 35;
type SideFilter = "ALL" | "CALL" | "PUT";
type DatePreset = "1M" | "3M" | "6M" | "1Y" | "ALL" | "CUSTOM";
type ResultFilter = "ALL" | "WINS" | "LOSS";

interface SideStats {
  trades: number;
  wins: number;
  win_rate_pct: number;
  net_pnl: number;
  profit_factor: number;
}

interface Summary {
  bracket: "OPTION_A" | "OPTION_B";
  instrument: Instrument;
  total_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  net_pnl: number;
  delay1m_net_pnl: number;
  profit_factor: number;
  max_dd: number;
  avg_outlay_usd: number;
  avg_max_stop_risk_usd: number;
  median_hold_mins: number;
  green_years: number;
  total_years: number;
  t_stat: number;
  calls: SideStats;
  puts: SideStats;
}

interface EquityPt {
  date: string;
  option_a_cum_pnl: number;
  option_b_cum_pnl: number;
  selected_cum_pnl: number;
}

interface YearRow {
  year: string;
  trades: number;
  calls: number;
  puts: number;
  option_a_wr_pct: number;
  option_a_pnl: number;
  option_b_wr_pct: number;
  option_b_pnl: number;
}

export interface OpeningScalpHistTrade {
  date: string;
  side: "CALL" | "PUT";
  instrument: Instrument;
  strike: number;
  delta: number;
  entry_time_cst: string;
  exit_time_cst: string;
  hold_mins: number;
  spot_entry: number;
  vix: number;
  ker: number;
  entry_ask: number;
  entry_outlay_usd: number;
  exit_bid: number;
  exit_reason: string;
  net_pnl: number;
  delay1m_pnl: number;
  won: boolean;
  option_a_pnl: number;
  option_a_exit_reason: string;
  option_b_pnl: number;
  option_b_exit_reason: string;
  contract: string;
}

interface BacktestResponse {
  instrument: Instrument;
  bracket_view: BracketView;
  delta_tier: DeltaTier;
  side_filter: SideFilter;
  start_date: string;
  end_date: string;
  fee_round_trip_usd: number;
  summary_selected: Summary;
  summary_option_a: Summary;
  summary_option_b: Summary;
  equity_curve: EquityPt[];
  yearly: YearRow[];
  trades: OpeningScalpHistTrade[];
}

const SCALP_FULL_CACHE = new Map<string, BacktestResponse>();

function readScalpCache(key: string): BacktestResponse | null {
  if (SCALP_FULL_CACHE.has(key)) return SCALP_FULL_CACHE.get(key)!;
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as BacktestResponse;
    if (parsed && Array.isArray(parsed.trades)) {
      SCALP_FULL_CACHE.set(key, parsed);
      return parsed;
    }
  } catch {
    // ignore
  }
  return null;
}

function writeScalpCache(key: string, val: BacktestResponse): void {
  SCALP_FULL_CACHE.set(key, val);
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(key, JSON.stringify(val));
  } catch {
    // ignore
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

function buildBracketSummary(
  trades: OpeningScalpHistTrade[],
  bracket: "OPTION_A" | "OPTION_B",
  instrument: Instrument
): Summary {
  const getPnl = (t: OpeningScalpHistTrade) =>
    bracket === "OPTION_A" ? t.option_a_pnl : t.option_b_pnl;
  const slFrac = bracket === "OPTION_A" ? 0.25 : 0.28;
  const n = trades.length;
  if (n === 0) {
    const emptySide: SideStats = { trades: 0, wins: 0, win_rate_pct: 0, net_pnl: 0, profit_factor: 0 };
    return {
      bracket,
      instrument,
      total_trades: 0,
      wins: 0,
      losses: 0,
      win_rate_pct: 0,
      net_pnl: 0,
      delay1m_net_pnl: 0,
      profit_factor: 0,
      max_dd: 0,
      avg_outlay_usd: 0,
      avg_max_stop_risk_usd: 0,
      median_hold_mins: 0,
      green_years: 0,
      total_years: 0,
      t_stat: 0,
      calls: emptySide,
      puts: emptySide,
    };
  }

  let cum = 0;
  let peak = 0;
  let maxDd = 0;
  let gp = 0;
  let gl = 0;
  let wins = 0;
  let sumDelay = 0;
  let sumOutlay = 0;
  const holds: number[] = [];
  const byY = new Map<string, number>();

  for (const t of trades) {
    const p = getPnl(t);
    cum += p;
    sumDelay += t.delay1m_pnl;
    sumOutlay += t.entry_outlay_usd;
    holds.push(t.hold_mins);
    if (cum > peak) peak = cum;
    const dd = cum - peak;
    if (dd < maxDd) maxDd = dd;
    if (p > 0) {
      wins += 1;
      gp += p;
    } else {
      gl += Math.abs(p);
    }
    const yr = t.date.slice(0, 4);
    byY.set(yr, (byY.get(yr) ?? 0) + p);
  }

  holds.sort((a, b) => a - b);
  const mid = Math.floor(holds.length / 2);
  const medHold = holds.length % 2 === 1 ? holds[mid] : (holds[mid - 1] + holds[mid]) / 2;

  let tStat = 0;
  if (n > 1) {
    const mean = cum / n;
    const variance = trades.reduce((acc, t) => acc + (getPnl(t) - mean) ** 2, 0) / (n - 1);
    const sd = Math.sqrt(variance);
    if (sd > 1e-6) tStat = mean / (sd / Math.sqrt(n));
  }

  const sideStats = (side: "CALL" | "PUT"): SideStats => {
    const sub = trades.filter((t) => t.side === side);
    if (sub.length === 0) return { trades: 0, wins: 0, win_rate_pct: 0, net_pnl: 0, profit_factor: 0 };
    let sw = 0;
    let sgp = 0;
    let sgl = 0;
    let snet = 0;
    for (const t of sub) {
      const p = getPnl(t);
      snet += p;
      if (p > 0) {
        sw += 1;
        sgp += p;
      } else {
        sgl += Math.abs(p);
      }
    }
    return {
      trades: sub.length,
      wins: sw,
      win_rate_pct: Number(((sw / sub.length) * 100).toFixed(1)),
      net_pnl: Number(snet.toFixed(2)),
      profit_factor: sgl > 1e-6 ? Number((sgp / sgl).toFixed(2)) : sgp > 0 ? 99 : 0,
    };
  };

  const avgOutlay = sumOutlay / n;
  return {
    bracket,
    instrument,
    total_trades: n,
    wins,
    losses: n - wins,
    win_rate_pct: Number(((wins / n) * 100).toFixed(1)),
    net_pnl: Number(cum.toFixed(2)),
    delay1m_net_pnl: Number(sumDelay.toFixed(2)),
    profit_factor: gl > 1e-6 ? Number((gp / gl).toFixed(2)) : gp > 0 ? 99 : 0,
    max_dd: Number(maxDd.toFixed(2)),
    avg_outlay_usd: Number(avgOutlay.toFixed(2)),
    avg_max_stop_risk_usd: Number((avgOutlay * slFrac).toFixed(2)),
    median_hold_mins: Number(medHold.toFixed(1)),
    green_years: Array.from(byY.values()).filter((v) => v > 0).length,
    total_years: byY.size,
    t_stat: Number(tStat.toFixed(2)),
    calls: sideStats("CALL"),
    puts: sideStats("PUT"),
  };
}

export default function HistoricalOpeningBellScalpPage() {
  const [instrument, setInstrument] = useState<Instrument>("SPX");
  const [bracketView, setBracketView] = useState<BracketView>("OPTION_B");
  const [deltaTier, setDeltaTier] = useState<DeltaTier>(50);
  const [sideFilter, setSideFilter] = useState<SideFilter>("ALL");
  const [preset, setPreset] = useState<DatePreset>("ALL");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [resultFilter, setResultFilter] = useState<ResultFilter>("ALL");

  const [fullData, setFullData] = useState<BacktestResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const cacheKey = `opening_bell_scalp_hist_v2:${instrument}:${deltaTier}`;

  const fetchFullHistory = useCallback(
    async (forceRefresh = false) => {
      if (!forceRefresh) {
        const hit = readScalpCache(cacheKey);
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
        const res = await fetch(`${API_BASE}/api/opening-bell-scalp/backtest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            instrument,
            bracket_view: "OPTION_B",
            delta_tier: deltaTier,
            side_filter: "ALL",
            start_date: null,
            end_date: null,
          }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = (await res.json()) as BacktestResponse;
        writeScalpCache(cacheKey, json);
        setFullData(json);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load Opening Scalp backtest");
      } finally {
        setLoading(false);
      }
    },
    [cacheKey, instrument, deltaTier]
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

  // Instantaneous 0ms client-side slicing by date + side
  const scopedTrades = useMemo(() => {
    if (!fullData) return [];
    return fullData.trades.filter((t) => {
      if (startDate && t.date < startDate) return false;
      if (endDate && t.date > endDate) return false;
      if (sideFilter !== "ALL" && t.side !== sideFilter) return false;
      return true;
    });
  }, [fullData, startDate, endDate, sideFilter]);

  const activeBracket: "OPTION_A" | "OPTION_B" =
    bracketView === "OPTION_A" ? "OPTION_A" : "OPTION_B";

  const summaryOptionA = useMemo(
    () => buildBracketSummary(scopedTrades, "OPTION_A", instrument),
    [scopedTrades, instrument]
  );
  const summaryOptionB = useMemo(
    () => buildBracketSummary(scopedTrades, "OPTION_B", instrument),
    [scopedTrades, instrument]
  );
  const s = activeBracket === "OPTION_A" ? summaryOptionA : summaryOptionB;

  const equityCurve = useMemo<EquityPt[]>(() => {
    let cumA = 0;
    let cumB = 0;
    return scopedTrades.map((t) => {
      cumA += t.option_a_pnl;
      cumB += t.option_b_pnl;
      return {
        date: t.date,
        option_a_cum_pnl: Number(cumA.toFixed(2)),
        option_b_cum_pnl: Number(cumB.toFixed(2)),
        selected_cum_pnl: Number((activeBracket === "OPTION_A" ? cumA : cumB).toFixed(2)),
      };
    });
  }, [scopedTrades, activeBracket]);

  const yearly = useMemo<YearRow[]>(() => {
    const byY = new Map<string, OpeningScalpHistTrade[]>();
    for (const t of scopedTrades) {
      const yr = t.date.slice(0, 4);
      const arr = byY.get(yr);
      if (arr) arr.push(t);
      else byY.set(yr, [t]);
    }
    return Array.from(byY.entries())
      .sort((a, b) => a[0].localeCompare(b[0]))
      .map(([yr, arr]) => {
        const n = arr.length;
        const wa = arr.filter((x) => x.option_a_pnl > 0).length;
        const wb = arr.filter((x) => x.option_b_pnl > 0).length;
        return {
          year: yr,
          trades: n,
          calls: arr.filter((x) => x.side === "CALL").length,
          puts: arr.filter((x) => x.side === "PUT").length,
          option_a_wr_pct: n > 0 ? Number(((wa / n) * 100).toFixed(1)) : 0,
          option_a_pnl: Number(arr.reduce((acc, x) => acc + x.option_a_pnl, 0).toFixed(2)),
          option_b_wr_pct: n > 0 ? Number(((wb / n) * 100).toFixed(1)) : 0,
          option_b_pnl: Number(arr.reduce((acc, x) => acc + x.option_b_pnl, 0).toFixed(2)),
        };
      });
  }, [scopedTrades]);

  const isTradeWin = useCallback(
    (t: OpeningScalpHistTrade) =>
      activeBracket === "OPTION_A" ? t.option_a_pnl > 0 : t.option_b_pnl > 0,
    [activeBracket]
  );

  const blotterCounts = useMemo(() => {
    let w = 0;
    let l = 0;
    for (const t of scopedTrades) {
      if (isTradeWin(t)) w += 1;
      else l += 1;
    }
    return { all: scopedTrades.length, wins: w, loss: l };
  }, [scopedTrades, isTradeWin]);

  const filteredBlotterChrono = useMemo(() => {
    if (resultFilter === "WINS") return scopedTrades.filter((t) => isTradeWin(t));
    if (resultFilter === "LOSS") return scopedTrades.filter((t) => !isTradeWin(t));
    return scopedTrades;
  }, [scopedTrades, resultFilter, isTradeWin]);

  const revTrades = useMemo(() => [...filteredBlotterChrono].reverse(), [filteredBlotterChrono]);

  return (
    <div className="space-y-4">
      {/* Header + Prominent SPX/XSP & Option A/B/Compare Toggles */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0b111b] p-4">
        <div>
          <div className="flex items-center gap-2">
            <Flame className="h-5 w-5 text-amber-400" />
            <h1 className="text-lg font-bold text-white">
              08:30 Opening Scalp — 5-Year OPRA Backtest ({instrument})
            </h1>
            <span className="rounded-full border border-amber-500/40 bg-amber-500/15 px-2.5 py-0.5 text-[10px] font-bold uppercase text-amber-200">
              Strict Natural Ask→Bid · ${fullData ? fullData.fee_round_trip_usd.toFixed(2) : "2.60"} RT Fee
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            08:32–08:50 CST PDH Velocity Long Calls &amp; Coiled Air-Pocket PDL Long Puts (100% flat by 08:59 CST ahead of the 09:00 macro spread spike). Cached locally for instant filtering.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          {/* SPX / XSP Toggle Button */}
          <div className="flex rounded-md border border-amber-500/40 bg-[#070b11] p-0.5 text-xs">
            {(["SPX", "XSP"] as Instrument[]).map((ins) => (
              <button
                key={ins}
                type="button"
                onClick={() => setInstrument(ins)}
                className={`rounded px-3 py-1 font-extrabold transition-colors ${
                  instrument === ins
                    ? "bg-amber-500 text-slate-950"
                    : "text-slate-300 hover:text-white"
                }`}
              >
                {ins} {ins === "XSP" ? "(1/10th)" : ""}
              </button>
            ))}
          </div>

          {/* Option A / Option B / Compare Toggle */}
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
            {(
              [
                { k: "OPTION_A", lbl: "Option A (+35%/-25%)" },
                { k: "OPTION_B", lbl: "Option B (Pro Trail)" },
                { k: "COMPARE", lbl: "Compare A vs B" },
              ] as Array<{ k: BracketView; lbl: string }>
            ).map((b) => (
              <button
                key={b.k}
                type="button"
                onClick={() => setBracketView(b.k)}
                className={`rounded px-2.5 py-1 font-bold ${
                  bracketView === b.k
                    ? "bg-emerald-500/25 text-emerald-200"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                {b.lbl}
              </button>
            ))}
          </div>

          {/* Delta Tier */}
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
            {([50, 45, 35] as DeltaTier[]).map((dt) => (
              <button
                key={dt}
                type="button"
                onClick={() => setDeltaTier(dt)}
                className={`rounded px-2 py-1 font-mono-num font-bold ${
                  deltaTier === dt ? "bg-violet-500/25 text-violet-200" : "text-slate-400"
                }`}
              >
                {dt}Δ
              </button>
            ))}
          </div>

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
            href="/opening-bell-scalp"
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
          >
            Live
          </Link>
          <Link
            href="/simulated-opening-bell-scalp"
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
          >
            Simulated
          </Link>
        </div>
      </div>

      {/* Instant Preset, Date Picker & Call/Put Side Filter Bar */}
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
                    ? "bg-amber-500/25 text-amber-200"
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

        <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
          {(
            [
              { k: "ALL", lbl: "All Sides" },
              { k: "CALL", lbl: "Long Calls Only" },
              { k: "PUT", lbl: "Long Puts Only" },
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

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-slate-800 bg-[#0b111b] py-12 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-amber-400" />
          Loading 5-year {instrument} OPRA scalp cache...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          {error}
        </div>
      )}

      {!loading && fullData && (
        <>
          {/* Side-by-Side Compare Banner when COMPARE is selected */}
          {bracketView === "COMPARE" && (
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              {[
                {
                  title: "Option A — Fixed (+35% TP / -25% SL / 15m)",
                  sum: summaryOptionA,
                  tone: "border-sky-500/40 bg-sky-500/10 text-sky-300",
                },
                {
                  title: "Option B — Pro Trail (+50% TP / -28% SL / Arm +28% → +15% Floor)",
                  sum: summaryOptionB,
                  tone: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
                },
              ].map((card) => (
                <div key={card.title} className={`rounded-xl border p-3.5 ${card.tone}`}>
                  <div className="text-xs font-bold text-white">{card.title}</div>
                  <div className="mt-2 flex flex-wrap gap-4 font-mono-num text-xs">
                    <span>
                      Net: <strong className="text-white">{fmtUsd(card.sum.net_pnl)}</strong>
                    </span>
                    <span>
                      WR: <strong>{card.sum.win_rate_pct.toFixed(1)}%</strong>
                    </span>
                    <span>
                      PF: <strong>{card.sum.profit_factor.toFixed(2)}</strong>
                    </span>
                    <span>
                      MaxDD: <strong>{fmtUsd(card.sum.max_dd)}</strong>
                    </span>
                    <span>
                      t: <strong>{card.sum.t_stat.toFixed(2)}</strong>
                    </span>
                    <span>
                      Green Yrs:{" "}
                      <strong>
                        {card.sum.green_years}/{card.sum.total_years}
                      </strong>
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Primary KPI Strip */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">
                {instrument} Strict Nat P&amp;L
              </div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-emerald-400">
                {fmtUsd(s.net_pnl)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                +1m Delay: {fmtUsd(s.delay1m_net_pnl)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Win Rate</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-white">
                {s.win_rate_pct.toFixed(1)}%
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                {s.wins}W / {s.losses}L ({s.total_trades} trades)
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">
                Profit Factor / t
              </div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-amber-300">
                {s.profit_factor.toFixed(2)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                t-stat {s.t_stat >= 0 ? "+" : ""}
                {s.t_stat.toFixed(2)} · Hold {s.median_hold_mins.toFixed(0)}m
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">
                1-ct Max Drawdown
              </div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-rose-400">
                {fmtUsd(s.max_dd)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                Avg Outlay {fmtUsd(s.avg_outlay_usd, false)} (Stop ~{fmtUsd(s.avg_max_stop_risk_usd, false)})
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="flex items-center gap-1 text-[10px] font-semibold uppercase text-emerald-300">
                <TrendingUp className="h-3 w-3" />
                Long Calls ({s.calls.trades})
              </div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-emerald-400">
                {fmtUsd(s.calls.net_pnl)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                WR {s.calls.win_rate_pct.toFixed(1)}% · PF {s.calls.profit_factor.toFixed(2)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="flex items-center gap-1 text-[10px] font-semibold uppercase text-rose-300">
                <TrendingDown className="h-3 w-3" />
                Long Puts ({s.puts.trades})
              </div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-emerald-400">
                {fmtUsd(s.puts.net_pnl)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                WR {s.puts.win_rate_pct.toFixed(1)}% · PF {s.puts.profit_factor.toFixed(2)} ·{" "}
                {s.green_years}/{s.total_years} Green Yrs
              </div>
            </div>
          </div>

          {/* Dual Option B vs Option A Equity Curve */}
          {equityCurve.length >= 2 && (
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="flex items-center gap-4">
                  <span className="inline-flex items-center gap-1.5 font-bold text-slate-200">
                    <LineChart className="h-4 w-4 text-emerald-400" />
                    Cumulative 1-ct {instrument} Equity
                  </span>
                  <span className="font-mono-num text-[11px] text-emerald-300">
                    ━ Option B Pro Trail ({fmtUsd(summaryOptionB.net_pnl)})
                  </span>
                  <span className="font-mono-num text-[11px] text-sky-300">
                    ┄ Option A Fixed ({fmtUsd(summaryOptionA.net_pnl)})
                  </span>
                </div>
                <span className="font-mono-num text-[11px] text-slate-400">
                  {equityCurve[0].date} → {equityCurve[equityCurve.length - 1].date}
                </span>
              </div>
              <svg viewBox="0 0 920 200" className="h-48 w-full rounded-lg border border-slate-800 bg-[#070b11]">
                {(() => {
                  const vals = equityCurve.flatMap((p) => [
                    p.option_a_cum_pnl,
                    p.option_b_cum_pnl,
                    0,
                  ]);
                  const lo = Math.min(...vals);
                  const hi = Math.max(...vals);
                  const span = Math.max(hi - lo, instrument === "XSP" ? 100 : 1000);
                  const xF = (i: number) => 44 + (i / (equityCurve.length - 1)) * 856;
                  const yF = (v: number) => 16 + ((hi - v) / span) * 164;
                  const ptsA = equityCurve
                    .map((p, i) => `${xF(i).toFixed(1)},${yF(p.option_a_cum_pnl).toFixed(1)}`)
                    .join(" ");
                  const ptsB = equityCurve
                    .map((p, i) => `${xF(i).toFixed(1)},${yF(p.option_b_cum_pnl).toFixed(1)}`)
                    .join(" ");
                  return (
                    <>
                      <line x1={44} y1={yF(0)} x2={900} y2={yF(0)} stroke="#334155" strokeDasharray="4,4" />
                      <polyline
                        points={ptsA}
                        fill="none"
                        stroke="#38bdf8"
                        strokeWidth={bracketView === "OPTION_A" ? "2.5" : "1.6"}
                        strokeDasharray={bracketView === "OPTION_A" ? undefined : "5,3"}
                      />
                      <polyline
                        points={ptsB}
                        fill="none"
                        stroke="#10b981"
                        strokeWidth={bracketView === "OPTION_A" ? "1.6" : "2.5"}
                        strokeDasharray={bracketView === "OPTION_A" ? "5,3" : undefined}
                      />
                    </>
                  );
                })()}
              </svg>
            </div>
          )}

          {/* Annual Attribution Table */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-2">
            <div className="text-xs font-bold uppercase tracking-wider text-slate-200">
              Annual Attribution ({instrument} · Option A vs Option B)
            </div>
            <div className="overflow-x-auto rounded-lg border border-slate-800/90">
              <table className="w-full text-left font-mono-num text-xs">
                <thead className="border-b border-slate-800 bg-[#070b11] text-[10px] uppercase text-slate-400">
                  <tr>
                    <th className="px-3 py-2">Year</th>
                    <th className="px-3 py-2 text-right">Trades (C / P)</th>
                    <th className="px-3 py-2 text-right">Option A WR</th>
                    <th className="px-3 py-2 text-right">Option A P&amp;L</th>
                    <th className="px-3 py-2 text-right">Option B WR</th>
                    <th className="px-3 py-2 text-right">Option B P&amp;L</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {yearly.map((y) => (
                    <tr key={y.year} className="hover:bg-slate-800/30">
                      <td className="px-3 py-2 font-bold text-white">{y.year}</td>
                      <td className="px-3 py-2 text-right text-slate-300">
                        {y.trades} ({y.calls}C / {y.puts}P)
                      </td>
                      <td className="px-3 py-2 text-right text-slate-300">
                        {y.option_a_wr_pct.toFixed(1)}%
                      </td>
                      <td
                        className={`px-3 py-2 text-right font-bold ${
                          y.option_a_pnl >= 0 ? "text-sky-300" : "text-rose-400"
                        }`}
                      >
                        {fmtUsd(y.option_a_pnl)}
                      </td>
                      <td className="px-3 py-2 text-right text-slate-300">
                        {y.option_b_wr_pct.toFixed(1)}%
                      </td>
                      <td
                        className={`px-3 py-2 text-right font-bold ${
                          y.option_b_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {fmtUsd(y.option_b_pnl)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {/* Settled Scalp Blotter */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-3">
                <span className="text-xs font-bold uppercase tracking-wider text-slate-200">
                  08:30 Opening Scalp Trade Blotter ({revTrades.length} {instrument} trades)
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
                <span className="text-[10px] text-slate-500">
                  by {activeBracket === "OPTION_A" ? "Option A" : "Option B"} P&amp;L
                </span>
              </div>
              <button
                type="button"
                disabled={filteredBlotterChrono.length === 0}
                onClick={() =>
                  exportOpeningBellScalpToExcel({
                    instrument,
                    deltaTier,
                    trades: filteredBlotterChrono,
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
                    <th className="px-2.5 py-2">Side</th>
                    <th className="px-2.5 py-2">Contract</th>
                    <th className="px-2.5 py-2">Entry → Exit</th>
                    <th className="px-2.5 py-2 text-right">Ask → Bid</th>
                    <th className="px-2.5 py-2 text-right">VIX / KER</th>
                    <th className="px-2.5 py-2 text-right">Option A P&amp;L</th>
                    <th className="px-2.5 py-2 text-right">Option B P&amp;L</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {revTrades.map((t, idx) => (
                    <tr key={`${t.date}-${idx}`} className="hover:bg-slate-800/30">
                      <td className="px-2.5 py-2 whitespace-nowrap text-slate-200">{t.date}</td>
                      <td className="px-2.5 py-2">
                        <span
                          className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${
                            t.side === "CALL"
                              ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                              : "border-rose-500/40 bg-rose-500/15 text-rose-300"
                          }`}
                        >
                          {t.side}
                        </span>
                      </td>
                      <td className="px-2.5 py-2 font-semibold text-white">{t.contract}</td>
                      <td className="px-2.5 py-2 whitespace-nowrap text-slate-300">
                        {t.entry_time_cst.replace(" CST", "")} → {t.exit_time_cst} ({t.hold_mins}m)
                      </td>
                      <td className="px-2.5 py-2 text-right text-slate-200">
                        ${t.entry_ask.toFixed(2)} → ${t.exit_bid.toFixed(2)}
                      </td>
                      <td className="px-2.5 py-2 text-right text-slate-400">
                        {t.vix.toFixed(1)} / {t.ker.toFixed(2)}
                      </td>
                      <td
                        className={`px-2.5 py-2 text-right font-semibold ${
                          t.option_a_pnl >= 0 ? "text-sky-300" : "text-rose-400"
                        }`}
                      >
                        {fmtUsd(t.option_a_pnl)}{" "}
                        <span className="text-[10px] text-slate-500">
                          ({t.option_a_exit_reason})
                        </span>
                      </td>
                      <td
                        className={`px-2.5 py-2 text-right font-bold ${
                          t.option_b_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {fmtUsd(t.option_b_pnl)}{" "}
                        <span className="text-[10px] text-slate-500">
                          ({t.option_b_exit_reason})
                        </span>
                      </td>
                    </tr>
                  ))}
                  {revTrades.length === 0 && (
                    <tr>
                      <td colSpan={8} className="px-3 py-6 text-center text-slate-500">
                        No settled scalps match the selected date range and filter.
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
