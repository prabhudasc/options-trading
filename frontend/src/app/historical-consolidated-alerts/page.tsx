"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  BellRing,
  FastForward,
  FileSpreadsheet,
  Layers,
  Lock,
  Play,
  ShieldAlert,
  TrendingUp,
} from "lucide-react";
import { Last30mEquityChart } from "@/components/Last30mEquityChart";
import { exportTradesToExcel } from "@/lib/exportExcel";
import type {
  ConsolidatedBacktestResponse,
  ConsolidatedHistoricalTrade,
  ConsolidatedStrategyId,
  Last30mEquityPoint,
  Last30mPeriodPnl,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type RangePreset = "1M" | "3M" | "6M" | "1Y" | "ALL";
type TradeFilter = "ALL" | "WINS" | "LOSSES";

const ALL_STRATEGIES: ConsolidatedStrategyId[] = [
  "OPENING_BELL_SCALP",
  "VWAP_THETA",
  "OPENING_DIP_FADE",
  "GAMMA_FLIP",
  "LIVE_ALERTS",
  "GAP_UP_TRAP",
  "IRON_CONDOR",
  "MID_MORNING_GEX",
  "CONVEX_CALL_1DTE",
  "LONG_STRANGLE_ME",
  "MIDDAY_BUTTERFLY",
  "MIDDAY_DIAGONAL",
  "BWB_DESK",
  "NON_ME_STRANGLE",
  "CALL_CONDOR_PIN",
  "CALENDAR_DESK",
  "VERTICAL_DESK",
  "WALL_BREAK",
  "CROWDED_FLOW",
  "LAST_30_MINS",
  "OVERNIGHT_FEAR_DIP",
  "POST_MOC",
  "LAST_5_MINS",
];

const STRATEGY_STYLE: Record<
  ConsolidatedStrategyId,
  { short: string; badge: string }
> = {
  OPENING_DIP_FADE: {
    short: "Opening Dip",
    badge: "border-emerald-400/45 bg-emerald-500/15 text-emerald-200",
  },
  GAMMA_FLIP: {
    short: "Gamma-Flip",
    badge: "border-violet-500/40 bg-violet-500/15 text-violet-300",
  },
  LIVE_ALERTS: {
    short: "Long OTM",
    badge: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  },
  IRON_CONDOR: {
    short: "Iron Condor",
    badge: "border-indigo-500/40 bg-indigo-500/15 text-indigo-300",
  },
  MID_MORNING_GEX: {
    short: "Mid-Morning GEX",
    badge: "border-cyan-400/45 bg-cyan-500/15 text-cyan-200",
  },
  CONVEX_CALL_1DTE: {
    short: "1DTE Convex",
    badge: "border-sky-400/45 bg-sky-500/15 text-sky-200",
  },
  GAP_UP_TRAP: {
    short: "Gap-Up Trap",
    badge: "border-rose-400/45 bg-rose-500/15 text-rose-200",
  },
  OVERNIGHT_FEAR_DIP: {
    short: "Overnight 1DTE",
    badge: "border-teal-400/45 bg-teal-500/15 text-teal-200",
  },
  OPENING_BELL_SCALP: {
    short: "08:30 Scalp",
    badge: "border-amber-400/45 bg-amber-500/15 text-amber-200",
  },
  VWAP_THETA: {
    short: "VWAP Theta",
    badge: "border-indigo-400/45 bg-indigo-500/15 text-indigo-200",
  },
  LONG_STRANGLE_ME: {
    short: "Strangle ME",
    badge: "border-purple-500/40 bg-purple-500/15 text-purple-300",
  },
  MIDDAY_BUTTERFLY: {
    short: "Midday Fly",
    badge: "border-cyan-500/40 bg-cyan-500/15 text-cyan-300",
  },
  MIDDAY_DIAGONAL: {
    short: "Midday Diag",
    badge: "border-orange-500/40 bg-orange-500/15 text-orange-300",
  },
  BWB_DESK: {
    short: "BWB Desk",
    badge: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  },
  NON_ME_STRANGLE: {
    short: "Strangle Non-ME",
    badge: "border-fuchsia-500/40 bg-fuchsia-500/15 text-fuchsia-300",
  },
  CALL_CONDOR_PIN: {
    short: "Call Condor",
    badge: "border-lime-500/40 bg-lime-500/15 text-lime-300",
  },
  CALENDAR_DESK: {
    short: "Calendar",
    badge: "border-cyan-500/40 bg-cyan-500/15 text-cyan-300",
  },
  VERTICAL_DESK: {
    short: "Vertical Desk",
    badge: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  },
  WALL_BREAK: {
    short: "Wall-Break",
    badge: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  },
  CROWDED_FLOW: {
    short: "Crowded-Flow",
    badge: "border-teal-500/40 bg-teal-500/15 text-teal-300",
  },
  LAST_30_MINS: {
    short: "Last 30m",
    badge: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  },
  POST_MOC: {
    short: "Last 10m",
    badge: "border-fuchsia-500/40 bg-fuchsia-500/15 text-fuchsia-300",
  },
  LAST_5_MINS: {
    short: "Last 5m",
    badge: "border-orange-500/40 bg-orange-500/15 text-orange-300",
  },
};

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

function fmtMinsCst(mins: number): string {
  const h = Math.max(0, Math.min(23, Math.floor(mins / 60)));
  const m = Math.max(0, Math.min(59, mins % 60));
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")} CST`;
}

function subtractMonthsIso(endIso: string, months: number): string {
  const [y, m, d] = endIso.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1 - months, d));
  return dt.toISOString().slice(0, 10);
}

function computePeakConcurrentClient(trades: ConsolidatedHistoricalTrade[]) {
  const byDay = new Map<string, ConsolidatedHistoricalTrade[]>();
  for (const t of trades) {
    const arr = byDay.get(t.date);
    if (arr) arr.push(t);
    else byDay.set(t.date, [t]);
  }
  let peakRisk = 0;
  let peakPos = 0;
  let peakDate: string | null = null;
  let peakTime: string | null = null;
  const dayPeaks: number[] = [];

  for (const [dStr, dTrades] of Array.from(byDay.entries()).sort((a, b) =>
    a[0].localeCompare(b[0])
  )) {
    const events: Array<[number, number, number, number]> = [];
    for (const t of dTrades) {
      events.push([t.entry_mins_cst, 0, t.max_risk_contract, 1]);
      events.push([
        Math.max(t.entry_mins_cst, t.exit_mins_cst) + 0.1,
        1,
        -t.max_risk_contract,
        -1,
      ]);
    }
    events.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    let curRisk = 0;
    let curPos = 0;
    let dPeak = 0;
    for (const [tm, , dr, dp] of events) {
      curRisk = Math.max(0, curRisk + dr);
      curPos = Math.max(0, curPos + dp);
      if (curRisk > dPeak) dPeak = curRisk;
      if (curRisk > peakRisk || (Math.abs(curRisk - peakRisk) < 1e-6 && curPos > peakPos)) {
        peakRisk = curRisk;
        peakPos = curPos;
        peakDate = dStr;
        peakTime = fmtMinsCst(Math.floor(tm));
      }
    }
    if (dPeak > 0) dayPeaks.push(dPeak);
  }
  const avgDayPeak =
    dayPeaks.length > 0 ? dayPeaks.reduce((a, b) => a + b, 0) / dayPeaks.length : 0;
  return {
    peakRisk: Math.round(peakRisk * 100) / 100,
    peakPos,
    peakDate,
    peakTime,
    avgDayPeak: Math.round(avgDayPeak * 100) / 100,
  };
}

export default function HistoricalConsolidatedAlertsPage() {
  const [rangePreset, setRangePreset] = useState<RangePreset>("ALL");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [btData, setBtData] = useState<ConsolidatedBacktestResponse | null>(null);
  const [btLoading, setBtLoading] = useState<boolean>(true);
  const [btError, setBtError] = useState<string | null>(null);

  const [enabledStrategies, setEnabledStrategies] = useState<Set<ConsolidatedStrategyId>>(
    () => new Set(ALL_STRATEGIES)
  );
  const [tradeFilter, setTradeFilter] = useState<TradeFilter>("ALL");
  const [selectedMonth, setSelectedMonth] = useState<string | null>(null);
  const [showAllTrades, setShowAllTrades] = useState<boolean>(false);
  const abortRef = useRef<AbortController | null>(null);

  const runBacktest = useCallback(
    async (overrideStart?: string, overrideEnd?: string) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      setBtLoading(true);
      setBtError(null);
      const sDate = overrideStart !== undefined ? overrideStart : startDate;
      const eDate = overrideEnd !== undefined ? overrideEnd : endDate;

      try {
        const res = await fetch(`${API_BASE}/api/consolidated-alerts/backtest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify({
            ticker: "SPX",
            start_date: sDate || null,
            end_date: eDate || null,
          }),
        });
        if (!res.ok) {
          const text = await res.text();
          throw new Error(`Consolidated backtest HTTP ${res.status}: ${text}`);
        }
        const json = (await res.json()) as ConsolidatedBacktestResponse;
        if (controller.signal.aborted) return;
        setBtData(json);
        setSelectedMonth((prev) =>
          prev && json.monthly.some((m) => m.period === prev) ? prev : null
        );
        if (!sDate && json.available_start_date) setStartDate(json.available_start_date);
        if (!eDate && json.available_end_date) setEndDate(json.available_end_date);
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") return;
        setBtError(
          err instanceof Error ? err.message : "Failed to run historical consolidated alerts."
        );
      } finally {
        if (abortRef.current === controller) {
          setBtLoading(false);
        }
      }
    },
    [startDate, endDate]
  );

  useEffect(() => {
    void runBacktest();
    return () => {
      abortRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleSelectRangePreset = (preset: RangePreset) => {
    setRangePreset(preset);
    const availEnd = btData?.available_end_date || endDate;
    const availStart = btData?.available_start_date || "";
    if (!availEnd) {
      void runBacktest("", "");
      return;
    }
    if (preset === "ALL") {
      setStartDate(availStart);
      setEndDate(availEnd);
      void runBacktest(availStart, availEnd);
      return;
    }
    const months = preset === "1M" ? 1 : preset === "3M" ? 3 : preset === "6M" ? 6 : 12;
    const computedStart = subtractMonthsIso(availEnd, months);
    const clampedStart = availStart && computedStart < availStart ? availStart : computedStart;
    setStartDate(clampedStart);
    setEndDate(availEnd);
    void runBacktest(clampedStart, availEnd);
  };

  const toggleStrategy = (sid: ConsolidatedStrategyId) => {
    setEnabledStrategies((prev) => {
      const next = new Set(prev);
      if (next.has(sid)) {
        if (next.size > 1) next.delete(sid);
      } else {
        next.add(sid);
      }
      return next;
    });
  };

  const allSelected = enabledStrategies.size === ALL_STRATEGIES.length;

  // Live client-side portfolio recomputation when toggling strategy pills (instant, 0 network calls!)
  const derived = useMemo(() => {
    if (!btData) return null;
    if (allSelected) {
      return {
        summary: btData.summary,
        attribution: btData.strategy_attribution,
        quarterly: btData.quarterly,
        monthly: btData.monthly,
        equityCurve: btData.equity_curve,
        trades: btData.trades,
      };
    }

    // Recompute from chronological trades filtered by enabledStrategies
    const chrono = [...btData.trades]
      .reverse()
      .filter((t) => enabledStrategies.has(t.strategy_id));

    let cumLim = 0;
    let cumNat = 0;
    let peakEq = 0;
    let maxDd = 0;
    let curCl = 0;
    let maxCl = 0;
    const byDay = new Map<string, ConsolidatedHistoricalTrade[]>();
    const byStrat = new Map<ConsolidatedStrategyId, ConsolidatedHistoricalTrade[]>();
    const mMap = new Map<string, { trades: number; wins: number; lim: number; nat: number }>();
    const qMap = new Map<string, { trades: number; wins: number; lim: number; nat: number }>();

    const renumbered: ConsolidatedHistoricalTrade[] = chrono.map((t) => {
      cumLim = Math.round((cumLim + t.limit_pnl) * 100) / 100;
      cumNat = Math.round((cumNat + t.natural_pnl) * 100) / 100;
      peakEq = Math.max(peakEq, cumLim);
      maxDd = Math.min(maxDd, cumLim - peakEq);
      if (t.is_win) curCl = 0;
      else {
        curCl += 1;
        maxCl = Math.max(maxCl, curCl);
      }

      const dArr = byDay.get(t.date);
      if (dArr) dArr.push(t);
      else byDay.set(t.date, [t]);

      const sArr = byStrat.get(t.strategy_id);
      if (sArr) sArr.push(t);
      else byStrat.set(t.strategy_id, [t]);

      const mo = t.date.slice(0, 7);
      const qk = `${t.date.slice(0, 4)}Q${Math.floor((Number(t.date.slice(5, 7)) - 1) / 3) + 1}`;
      const mb = mMap.get(mo) ?? { trades: 0, wins: 0, lim: 0, nat: 0 };
      mb.trades += 1;
      mb.wins += t.is_win ? 1 : 0;
      mb.lim += t.limit_pnl;
      mb.nat += t.natural_pnl;
      mMap.set(mo, mb);

      const qb = qMap.get(qk) ?? { trades: 0, wins: 0, lim: 0, nat: 0 };
      qb.trades += 1;
      qb.wins += t.is_win ? 1 : 0;
      qb.lim += t.limit_pnl;
      qb.nat += t.natural_pnl;
      qMap.set(qk, qb);

      return { ...t, cumulative_limit_pnl: cumLim };
    });

    const eqCurve: Last30mEquityPoint[] = [];
    const dailyVals: number[] = [];
    let runLim = 0;
    let runNat = 0;
    for (const pt of btData.equity_curve) {
      const mo = pt.date.slice(0, 7);
      if (!mMap.has(mo)) mMap.set(mo, { trades: 0, wins: 0, lim: 0, nat: 0 });
      const dTrs = byDay.get(pt.date) ?? [];
      const dLim = Math.round(dTrs.reduce((s, x) => s + x.limit_pnl, 0) * 100) / 100;
      const dNat = Math.round(dTrs.reduce((s, x) => s + x.natural_pnl, 0) * 100) / 100;
      runLim = Math.round((runLim + dLim) * 100) / 100;
      runNat = Math.round((runNat + dNat) * 100) / 100;
      dailyVals.push(dLim);
      eqCurve.push({
        date: pt.date,
        daily_limit_pnl: dLim,
        cumulative_limit_pnl: runLim,
        cumulative_natural_pnl: runNat,
        strategy: null,
        is_win: dTrs.length > 0 ? dLim > 0 : null,
      });
    }

    const n = renumbered.length;
    const wins = renumbered.filter((t) => t.is_win).length;
    const losses = n - wins;
    const gp = renumbered.filter((t) => t.limit_pnl > 0).reduce((s, t) => s + t.limit_pnl, 0);
    const gl = Math.abs(
      renumbered.filter((t) => t.limit_pnl < 0).reduce((s, t) => s + t.limit_pnl, 0)
    );
    const pf = gl > 0 ? Math.round((gp / gl) * 100) / 100 : gp > 0 ? 99 : 0;
    const meanTr = n > 0 ? cumLim / n : 0;
    const sdTr =
      n > 1
        ? Math.sqrt(
            renumbered.reduce((s, t) => s + (t.limit_pnl - meanTr) ** 2, 0) / (n - 1)
          )
        : 0;
    const tStat = sdTr > 0 ? Math.round((meanTr / (sdTr / Math.sqrt(n))) * 100) / 100 : 0;

    const nd = dailyVals.length;
    const md = nd > 0 ? dailyVals.reduce((a, b) => a + b, 0) / nd : 0;
    const sdd =
      nd > 1
        ? Math.sqrt(dailyVals.reduce((s, x) => s + (x - md) ** 2, 0) / (nd - 1))
        : 0;
    const sharpe = sdd > 0 ? Math.round(((md / sdd) * Math.sqrt(252)) * 100) / 100 : 0;
    const greenMonths = Array.from(mMap.values()).filter((v) => v.lim > 0).length;
    const peak = computePeakConcurrentClient(renumbered);

    const quarterly: Last30mPeriodPnl[] = Array.from(qMap.entries())
      .sort((a, b) => a[0].localeCompare(b[0]))
      .map(([period, v]) => ({
        period,
        trades: v.trades,
        wins: v.wins,
        limit_pnl: Math.round(v.lim * 100) / 100,
        natural_pnl: Math.round(v.nat * 100) / 100,
      }));
    const monthly: Last30mPeriodPnl[] = Array.from(mMap.entries())
      .sort((a, b) => a[0].localeCompare(b[0]))
      .map(([period, v]) => ({
        period,
        trades: v.trades,
        wins: v.wins,
        limit_pnl: Math.round(v.lim * 100) / 100,
        natural_pnl: Math.round(v.nat * 100) / 100,
      }));

    const attribution = btData.strategy_attribution
      .filter((a) => enabledStrategies.has(a.strategy_id))
      .map((a) => ({
        ...a,
        share_of_pnl_pct:
          Math.abs(cumLim) > 1e-6 ? Math.round((1000 * a.limit_pnl) / cumLim) / 10 : 0,
      }));

    return {
      summary: {
        total_days_scanned: btData.summary.total_days_scanned,
        active_days: byDay.size,
        total_trades: n,
        wins,
        losses,
        win_rate_pct: n > 0 ? Math.round((1000 * wins) / n) / 10 : 0,
        total_limit_pnl: cumLim,
        total_natural_pnl: cumNat,
        avg_trade_limit_pnl: Math.round(meanTr * 100) / 100,
        profit_factor: pf,
        max_drawdown: Math.round(maxDd * 100) / 100,
        t_stat: tStat,
        sharpe_ratio: sharpe,
        green_months: greenMonths,
        total_months: mMap.size,
        max_consecutive_losses: maxCl,
        peak_concurrent_risk: peak.peakRisk,
        peak_concurrent_positions: peak.peakPos,
        peak_concurrent_date: peak.peakDate,
        peak_concurrent_time_cst: peak.peakTime,
        avg_daily_peak_risk: peak.avgDayPeak,
      },
      attribution,
      quarterly,
      monthly,
      equityCurve: eqCurve,
      trades: renumbered.reverse(),
    };
  }, [btData, enabledStrategies, allSelected]);

  const filteredTrades = useMemo(() => {
    if (!derived) return [];
    return derived.trades.filter((t) => {
      if (selectedMonth && !t.date.startsWith(selectedMonth)) return false;
      if (tradeFilter === "WINS") return t.is_win;
      if (tradeFilter === "LOSSES") return !t.is_win;
      return true;
    });
  }, [derived, tradeFilter, selectedMonth]);

  const visibleTrades = showAllTrades ? filteredTrades : filteredTrades.slice(0, 60);

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <TrendingUp className="h-5 w-5 text-sky-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Historical Consolidated Alerts — All 10 Live Desks (1 Contract)
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Unified historical replay of every alert that would have fired under Consolidated Live
            Alerts using each desk&apos;s locked Live production rules (1:1 parity, zero emails).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/consolidated-alerts"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-500/50 hover:text-white transition-colors"
          >
            <BellRing className="h-3.5 w-3.5 text-emerald-400" />
            Consolidated Live Alerts
          </Link>
          <Link
            href="/simulated-consolidated-alerts"
            className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
          >
            <FastForward className="h-3.5 w-3.5" />
            Simulated Consolidated
          </Link>
        </div>
      </div>

      {/* Locked Live Parity Strip + Interactive Strategy Filter Pills */}
      <section className="rounded-lg border border-emerald-500/30 bg-[#0b111b] p-3 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1.5 rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-1 text-[10px] font-bold uppercase tracking-wider text-emerald-300">
              <Lock className="h-3 w-3" />
              Live Production Rules Locked (1:1)
            </span>
            <span className="text-[11px] text-slate-400">
              Toggle desks below to isolate any portfolio combination instantaneously:
            </span>
          </div>
          <button
            type="button"
            onClick={() => setEnabledStrategies(new Set(ALL_STRATEGIES))}
            disabled={allSelected}
            className="rounded border border-slate-700 bg-[#070b11] px-2 py-0.5 text-[11px] font-semibold text-slate-300 hover:border-sky-500/50 hover:text-white disabled:opacity-40"
          >
            Select All 10
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {ALL_STRATEGIES.map((sid) => {
            const active = enabledStrategies.has(sid);
            const meta = STRATEGY_STYLE[sid];
            return (
              <button
                key={sid}
                type="button"
                aria-pressed={active}
                onClick={() => toggleStrategy(sid)}
                className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-all ${
                  active
                    ? meta.badge
                    : "border-slate-800 bg-[#070b11] text-slate-500 hover:text-slate-300"
                }`}
              >
                {meta.short}
              </button>
            );
          })}
        </div>
      </section>

      {/* Date Picker + Run Controls + Main Portfolio Report */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="text-xs font-bold tracking-wider text-slate-200 uppercase">
            Date Range Selector
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
              {(["1M", "3M", "6M", "1Y", "ALL"] as RangePreset[]).map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => handleSelectRangePreset(p)}
                  className={`rounded px-2 py-1 text-[11px] font-semibold transition-colors ${
                    rangePreset === p
                      ? "bg-sky-500/20 text-sky-300"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {p === "ALL" ? "5Y (ALL)" : p}
                </button>
              ))}
            </div>

            <input
              type="date"
              aria-label="Consolidated backtest start date"
              value={startDate}
              onChange={(e) => {
                setRangePreset("ALL");
                setStartDate(e.target.value);
              }}
              className="rounded border border-slate-800 bg-[#070b11] px-2 py-1 font-mono-num text-xs text-slate-200"
            />
            <span className="text-xs text-slate-500">to</span>
            <input
              type="date"
              aria-label="Consolidated backtest end date"
              value={endDate}
              onChange={(e) => {
                setRangePreset("ALL");
                setEndDate(e.target.value);
              }}
              className="rounded border border-slate-800 bg-[#070b11] px-2 py-1 font-mono-num text-xs text-slate-200"
            />
            <button
              type="button"
              onClick={() => void runBacktest()}
              disabled={btLoading}
              className="inline-flex items-center gap-1.5 rounded-md bg-sky-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-sky-500 disabled:opacity-50 transition-colors"
            >
              <Play className="h-3.5 w-3.5" />
              {btLoading ? "Running..." : "Run"}
            </button>
          </div>
        </div>

        {btError && (
          <div className="rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
            {btError}
          </div>
        )}

        {btLoading && !btData && (
          <div className="rounded-lg border border-slate-800 bg-[#070b11] p-8 text-center text-xs text-slate-400">
            Aggregating all 10 live SPX 0DTE desks across the cached archive...
          </div>
        )}

        {derived && btData && (
          <>
            {/* 8-Card Portfolio KPI Strip */}
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 xl:grid-cols-8 font-mono-num">
              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Win Rate</div>
                <div className="mt-1 text-lg font-bold text-emerald-400">
                  {derived.summary.win_rate_pct.toFixed(1)}%
                </div>
                <div className="text-[10px] text-slate-400">
                  {derived.summary.wins}W / {derived.summary.losses}L ({derived.summary.total_trades}t)
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Limit Net P&amp;L</div>
                <div
                  className={`mt-1 text-lg font-bold ${
                    derived.summary.total_limit_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {fmtUsd(derived.summary.total_limit_pnl)}
                </div>
                <div className="text-[10px] text-slate-400">
                  Avg {fmtUsd(derived.summary.avg_trade_limit_pnl, 1)}/tr
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Natural Net</div>
                <div
                  className={`mt-1 text-lg font-bold ${
                    derived.summary.total_natural_pnl >= 0 ? "text-sky-300" : "text-rose-400"
                  }`}
                >
                  {fmtUsd(derived.summary.total_natural_pnl)}
                </div>
                <div className="text-[10px] text-slate-400">Bid/Ask Crossed</div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Profit Factor</div>
                <div className="mt-1 text-lg font-bold text-emerald-300">
                  {derived.summary.profit_factor.toFixed(2)}
                </div>
                <div className="text-[10px] text-slate-400">
                  Max CL: {derived.summary.max_consecutive_losses}
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Max Drawdown</div>
                <div className="mt-1 text-lg font-bold text-rose-400">
                  {fmtUsd(derived.summary.max_drawdown)}
                </div>
                <div className="text-[10px] text-slate-400">1 Contract Basis</div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">t-Stat / Sharpe</div>
                <div className="mt-1 text-lg font-bold text-sky-300">
                  {derived.summary.t_stat >= 0 ? "+" : ""}
                  {derived.summary.t_stat.toFixed(2)}
                </div>
                <div className="text-[10px] text-slate-400">
                  Sharpe {derived.summary.sharpe_ratio >= 0 ? "+" : ""}
                  {derived.summary.sharpe_ratio.toFixed(2)}
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Green Months</div>
                <div className="mt-1 text-lg font-bold text-emerald-300">
                  {derived.summary.green_months}/{derived.summary.total_months}
                </div>
                <div className="text-[10px] text-slate-400">
                  {btData.start_date.slice(0, 7)}..{btData.end_date.slice(0, 7)}
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Active Days</div>
                <div className="mt-1 text-lg font-bold text-white">
                  {derived.summary.active_days}
                </div>
                <div className="text-[10px] text-slate-400">
                  of {derived.summary.total_days_scanned} scanned
                </div>
              </div>
            </div>

            {/* Peak Concurrent Capital / Overlap Risk Card */}
            <div className="rounded-lg border border-amber-500/35 bg-amber-500/8 p-3 flex flex-wrap items-center justify-between gap-3 font-mono-num">
              <div className="flex items-center gap-2">
                <ShieldAlert className="h-4 w-4 text-amber-300 shrink-0" />
                <div>
                  <div className="text-[11px] font-bold uppercase tracking-wider text-amber-200">
                    Peak Concurrent Capital / Overlap Risk (1 Contract per Desk)
                  </div>
                  <div className="text-[11px] text-slate-300">
                    Exact intraday sweep-line maximum simultaneous defined risk when multiple desks
                    overlap
                  </div>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-4 text-xs">
                <div>
                  <span className="text-[10px] text-slate-400 uppercase block">Peak Open Risk</span>
                  <strong className="text-amber-300 text-sm">
                    {fmtRisk(derived.summary.peak_concurrent_risk)}
                  </strong>
                </div>
                <div>
                  <span className="text-[10px] text-slate-400 uppercase block">Max Concurrent</span>
                  <strong className="text-white text-sm">
                    {derived.summary.peak_concurrent_positions} open
                  </strong>
                </div>
                <div>
                  <span className="text-[10px] text-slate-400 uppercase block">Avg Daily Peak</span>
                  <strong className="text-sky-300 text-sm">
                    {fmtRisk(derived.summary.avg_daily_peak_risk)}
                  </strong>
                </div>
                {derived.summary.peak_concurrent_date && (
                  <div>
                    <span className="text-[10px] text-slate-400 uppercase block">Peak Moment</span>
                    <Link
                      href={`/simulated-consolidated-alerts?date=${derived.summary.peak_concurrent_date}`}
                      className="text-sky-300 hover:underline font-semibold"
                    >
                      {derived.summary.peak_concurrent_date} ·{" "}
                      {derived.summary.peak_concurrent_time_cst}
                    </Link>
                  </div>
                )}
              </div>
            </div>

            {/* Combined Portfolio Equity Curve */}
            <Last30mEquityChart points={derived.equityCurve} />

            {/* Strategy Attribution Leaderboard */}
            {derived.attribution.length > 0 && (
              <div className="space-y-2">
                <div className="flex items-center gap-2 text-[11px] font-bold uppercase tracking-wider text-slate-400">
                  <Layers className="h-3.5 w-3.5 text-sky-400" />
                  <span>Strategy Attribution Leaderboard (1 Contract)</span>
                </div>
                <div className="overflow-x-auto rounded-lg border border-slate-800/90">
                  <table className="w-full text-left font-mono-num text-xs">
                    <thead className="bg-[#070b11] text-[10px] uppercase tracking-wider text-slate-400 border-b border-slate-800">
                      <tr>
                        <th className="px-3 py-2">Strategy Desk</th>
                        <th className="px-2 py-2 text-right">Trades</th>
                        <th className="px-2 py-2 text-right">Win Rate</th>
                        <th className="px-2 py-2 text-right">Limit P&amp;L</th>
                        <th className="px-2 py-2 text-right">Natural P&amp;L</th>
                        <th className="px-2 py-2 text-right">PF</th>
                        <th className="px-2 py-2 text-right">Max DD</th>
                        <th className="px-2 py-2 text-right">Avg Risk</th>
                        <th className="px-3 py-2 text-right">P&amp;L Share</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/60">
                      {derived.attribution.map((row) => (
                        <tr
                          key={row.strategy_id}
                          onClick={() => setEnabledStrategies(new Set([row.strategy_id]))}
                          title="Click to isolate this strategy"
                          className="hover:bg-slate-800/35 cursor-pointer transition-colors"
                        >
                          <td className="px-3 py-2">
                            <span
                              className={`inline-block rounded border px-2 py-0.5 text-[10px] font-bold ${STRATEGY_STYLE[row.strategy_id].badge}`}
                            >
                              {row.strategy_label}
                            </span>
                          </td>
                          <td className="px-2 py-2 text-right text-slate-200">
                            {row.trades} ({row.wins}W/{row.losses}L)
                          </td>
                          <td className="px-2 py-2 text-right text-emerald-300">
                            {row.win_rate_pct.toFixed(1)}%
                          </td>
                          <td
                            className={`px-2 py-2 text-right font-bold ${
                              row.limit_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                            }`}
                          >
                            {fmtUsd(row.limit_pnl)}
                          </td>
                          <td
                            className={`px-2 py-2 text-right ${
                              row.natural_pnl >= 0 ? "text-sky-300" : "text-rose-300"
                            }`}
                          >
                            {fmtUsd(row.natural_pnl)}
                          </td>
                          <td className="px-2 py-2 text-right text-slate-200">
                            {row.profit_factor.toFixed(2)}
                          </td>
                          <td className="px-2 py-2 text-right text-rose-300">
                            {fmtUsd(row.max_drawdown)}
                          </td>
                          <td className="px-2 py-2 text-right text-slate-400">
                            {fmtRisk(row.avg_max_risk)}
                          </td>
                          <td className="px-3 py-2 text-right text-slate-300">
                            {row.share_of_pnl_pct.toFixed(1)}%
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {/* Quarterly P&L Breakdown (1 Contract) */}
            {derived.quarterly.length > 0 && (
              <div className="space-y-2">
                <div className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
                  Quarterly P&amp;L Breakdown (1 Contract)
                </div>
                <div className="grid grid-cols-3 gap-2 sm:grid-cols-5 lg:grid-cols-9 font-mono-num">
                  {derived.quarterly.map((q) => (
                    <div
                      key={q.period}
                      className={`rounded border p-2 text-center ${
                        q.limit_pnl >= 0
                          ? "border-emerald-500/30 bg-emerald-500/8"
                          : "border-rose-500/30 bg-rose-500/8"
                      }`}
                    >
                      <div className="text-[10px] text-slate-400">{q.period}</div>
                      <div
                        className={`text-xs font-bold ${
                          q.limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {fmtUsd(q.limit_pnl)}
                      </div>
                      <div className="text-[9px] text-slate-500">
                        {q.wins}/{q.trades}W
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Monthly P&L Breakdown (Click Month to Filter Trade Log) */}
            {derived.monthly.length > 0 && (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
                    Monthly P&amp;L Breakdown (Click Month to Filter Trade Log)
                  </div>
                  {selectedMonth && (
                    <button
                      type="button"
                      onClick={() => setSelectedMonth(null)}
                      className="font-mono-num text-[11px] font-semibold text-sky-400 hover:text-sky-300"
                    >
                      Clear month filter ({selectedMonth})
                    </button>
                  )}
                </div>
                <div className="grid grid-cols-3 gap-2 sm:grid-cols-5 md:grid-cols-7 lg:grid-cols-9 font-mono-num">
                  {derived.monthly.map((m) => {
                    const isSelected = selectedMonth === m.period;
                    const colorClass =
                      m.trades === 0
                        ? "border-slate-800 bg-[#070b11]"
                        : m.limit_pnl >= 0
                          ? "border-emerald-500/30 bg-emerald-500/8 hover:border-emerald-400/60"
                          : "border-rose-500/30 bg-rose-500/8 hover:border-rose-400/60";
                    return (
                      <button
                        key={m.period}
                        type="button"
                        onClick={() =>
                          setSelectedMonth((prev) => (prev === m.period ? null : m.period))
                        }
                        aria-pressed={isSelected}
                        className={`rounded border p-2 text-center transition-all cursor-pointer ${colorClass} ${
                          isSelected ? "ring-2 ring-sky-400 border-sky-400/80" : ""
                        }`}
                      >
                        <div className="text-[10px] text-slate-400">{m.period}</div>
                        <div
                          className={`text-xs font-bold ${
                            m.trades === 0
                              ? "text-slate-500"
                              : m.limit_pnl >= 0
                                ? "text-emerald-300"
                                : "text-rose-300"
                          }`}
                        >
                          {m.trades === 0 ? "$0" : fmtUsd(m.limit_pnl)}
                        </div>
                        <div className="text-[9px] text-slate-500">
                          {m.wins}/{m.trades}W
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Unified Settled Trade Log */}
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
                  <span>Unified Settled Trade Log ({filteredTrades.length} alerts)</span>
                  {selectedMonth && (
                    <button
                      type="button"
                      onClick={() => setSelectedMonth(null)}
                      className="font-mono-num rounded border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 text-[10px] font-semibold text-sky-300 hover:bg-sky-500/25"
                    >
                      {selectedMonth} ✕
                    </button>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={filteredTrades.length === 0}
                    onClick={() =>
                      exportTradesToExcel({
                        filenamePrefix: "consolidated_alerts",
                        startDate: btData?.start_date || startDate,
                        endDate: btData?.end_date || endDate,
                        trades: filteredTrades,
                      })
                    }
                    className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 transition-colors hover:bg-emerald-500/25 disabled:cursor-not-allowed disabled:opacity-40"
                    title="Export all filtered trades + Strategy Summary + Monthly tabs to Excel (.xlsx)"
                  >
                    <FileSpreadsheet className="h-3.5 w-3.5" />
                    Export to Excel
                  </button>
                  <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
                    {(
                      [
                        { k: "ALL", label: "All" },
                        { k: "WINS", label: "Wins" },
                        { k: "LOSSES", label: "Losses" },
                      ] as Array<{ k: TradeFilter; label: string }>
                    ).map((f) => (
                      <button
                        key={f.k}
                        type="button"
                        onClick={() => setTradeFilter(f.k)}
                        className={`rounded px-2 py-1 text-[11px] font-semibold transition-colors ${
                          tradeFilter === f.k
                            ? "bg-sky-500/20 text-sky-300"
                            : "text-slate-400 hover:text-slate-200"
                        }`}
                      >
                        {f.label}
                      </button>
                    ))}
                  </div>
                </div>
              </div>

              <div className="overflow-x-auto rounded-lg border border-slate-800/90">
                <table className="w-full text-left font-mono-num text-xs">
                  <thead className="bg-[#070b11] text-[10px] uppercase tracking-wider text-slate-400 border-b border-slate-800">
                    <tr>
                      <th className="px-3 py-2">Date</th>
                      <th className="px-2 py-2">Strategy</th>
                      <th className="px-2 py-2">Entry → Exit</th>
                      <th className="px-2 py-2">Contract</th>
                      <th className="px-2 py-2 text-right">Max Risk</th>
                      <th className="px-2 py-2 text-right">Lim P&amp;L</th>
                      <th className="px-2 py-2 text-right">Nat P&amp;L</th>
                      <th className="px-2 py-2">Exit</th>
                      <th className="px-3 py-2 text-right">Replay</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/60">
                    {visibleTrades.length === 0 ? (
                      <tr>
                        <td colSpan={9} className="px-4 py-6 text-center text-slate-500">
                          No alerts match this filter.
                        </td>
                      </tr>
                    ) : (
                      visibleTrades.map((t) => (
                        <tr key={t.id} className="hover:bg-slate-800/35 transition-colors">
                          <td className="px-3 py-2 font-semibold text-slate-200">{t.date}</td>
                          <td className="px-2 py-2">
                            <span
                              className={`inline-block rounded border px-1.5 py-0.5 text-[10px] font-bold ${STRATEGY_STYLE[t.strategy_id].badge}`}
                            >
                              {STRATEGY_STYLE[t.strategy_id].short}
                            </span>
                          </td>
                          <td className="px-2 py-2 text-slate-300">
                            {t.entry_time_cst.replace(" CST", "")} →{" "}
                            {t.exit_time_cst.replace(" CST", "")}
                          </td>
                          <td className="px-2 py-2 text-white">
                            {t.contract}
                            {t.detail_note && (
                              <span className="ml-1.5 text-[10px] text-slate-500">
                                ({t.detail_note})
                              </span>
                            )}
                          </td>
                          <td className="px-2 py-2 text-right text-slate-400">
                            {fmtRisk(t.max_risk_contract)}
                          </td>
                          <td
                            className={`px-2 py-2 text-right font-bold ${
                              t.limit_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                            }`}
                          >
                            {fmtUsd(t.limit_pnl)}
                          </td>
                          <td
                            className={`px-2 py-2 text-right ${
                              t.natural_pnl >= 0 ? "text-sky-300" : "text-rose-300"
                            }`}
                          >
                            {fmtUsd(t.natural_pnl)}
                          </td>
                          <td className="px-2 py-2 text-[10px] text-slate-400">
                            {t.exit_reason.replace(/_/g, " ")}
                          </td>
                          <td className="px-3 py-2 text-right">
                            <Link
                              href={`/simulated-consolidated-alerts?date=${t.date}`}
                              className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/10 px-2 py-0.5 text-[10px] font-semibold text-sky-300 hover:bg-sky-500/20"
                            >
                              <FastForward className="h-2.5 w-2.5" />
                              Replay Day
                            </Link>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>

              {filteredTrades.length > 60 && (
                <div className="flex justify-center">
                  <button
                    type="button"
                    onClick={() => setShowAllTrades((v) => !v)}
                    className="rounded border border-slate-700 bg-[#070b11] px-3 py-1 text-xs font-semibold text-slate-300 hover:border-sky-500/40 hover:text-white transition-colors"
                  >
                    {showAllTrades
                      ? "Show Most Recent 60 Alerts"
                      : `Show All ${filteredTrades.length} Alerts`}
                  </button>
                </div>
              )}
            </div>
          </>
        )}
      </section>
    </div>
  );
}
