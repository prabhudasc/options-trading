"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  FastForward,
  FileSpreadsheet,
  Loader2,
  Lock,
  Play,
  ShieldCheck,
  TrendingUp,
  Trophy,
} from "lucide-react";
import { Last30mEquityChart } from "@/components/Last30mEquityChart";
import { exportTradesToExcel } from "@/lib/exportExcel";
import {
  CHALLENGE_PROFILES,
  isProfileHistoricalTrade,
  isProfileStrategy,
  type ChallengeProfileId,
} from "@/lib/challengeProfiles";
import type {
  ConsolidatedBacktestResponse,
  ConsolidatedHistoricalTrade,
  ConsolidatedStrategyId,
  Last30mEquityPoint,
  Last30mPeriodPnl,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

// 0ms Instant-Paint Stale-While-Revalidate Cache (in-memory across Next.js navigations + sessionStorage across reloads)
const _MEM_CHALLENGE_HIST_CACHE = new Map<string, ConsolidatedBacktestResponse>();
const _HIST_STORAGE_PREFIX = "zdte_challenge_hist_v2:";

function _histCacheKey(profileId: ChallengeProfileId, startIso: string, endIso: string): string {
  return `${profileId}:${startIso || "ALL"}:${endIso || "ALL"}`;
}

function readCachedChallengeBacktest(
  profileId: ChallengeProfileId,
  startIso: string,
  endIso: string
): ConsolidatedBacktestResponse | null {
  const key = _histCacheKey(profileId, startIso, endIso);
  const mem = _MEM_CHALLENGE_HIST_CACHE.get(key);
  if (mem) return mem;
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(_HIST_STORAGE_PREFIX + key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as ConsolidatedBacktestResponse;
    if (parsed && Array.isArray(parsed.trades) && parsed.summary) {
      _MEM_CHALLENGE_HIST_CACHE.set(key, parsed);
      return parsed;
    }
  } catch {
    // Ignore storage parse/quota issues
  }
  return null;
}

function writeCachedChallengeBacktest(
  profileId: ChallengeProfileId,
  startIso: string,
  endIso: string,
  data: ConsolidatedBacktestResponse
): void {
  const exactKey = _histCacheKey(profileId, startIso, endIso);
  _MEM_CHALLENGE_HIST_CACHE.set(exactKey, data);
  const isFullRange =
    (!startIso || startIso === data.available_start_date) &&
    (!endIso || endIso === data.available_end_date);
  if (isFullRange) {
    _MEM_CHALLENGE_HIST_CACHE.set(_histCacheKey(profileId, "", ""), data);
  }
  if (typeof window === "undefined") return;
  try {
    const serialized = JSON.stringify(data);
    window.sessionStorage.setItem(_HIST_STORAGE_PREFIX + exactKey, serialized);
    if (isFullRange) {
      window.sessionStorage.setItem(
        _HIST_STORAGE_PREFIX + _histCacheKey(profileId, "", ""),
        serialized
      );
    }
  } catch {
    // Ignore sessionStorage quota overflow on constrained browsers
  }
}

type RangePreset = "1M" | "3M" | "6M" | "1Y" | "ALL";
type TradeFilter = "ALL" | "WINS" | "LOSSES";
type LedgerMode = "MONTHLY_RESET" | "CUMULATIVE";
type SortOrder = "NEWEST" | "OLDEST";

interface LedgerTrade extends ConsolidatedHistoricalTrade {
  monthly_balance_nat: number;
  cumulative_balance_nat: number;
  is_month_first_trade: boolean;
}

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

interface RankAttributionRow {
  strategy_id: ConsolidatedStrategyId;
  trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  limit_pnl: number;
  natural_pnl: number;
  pf_nat: number;
  max_dd_nat: number;
  avg_risk: number;
  share_nat_pct: number;
}

export function ChallengeHistoricalView({ profileId }: { profileId: ChallengeProfileId }) {
  const profile = CHALLENGE_PROFILES[profileId];
  const isEmerald = profile.accentTone === "emerald";

  const [rangePreset, setRangePreset] = useState<RangePreset>("ALL");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [btData, setBtData] = useState<ConsolidatedBacktestResponse | null>(() =>
    readCachedChallengeBacktest(profileId, "", "")
  );
  const [btLoading, setBtLoading] = useState<boolean>(
    () => readCachedChallengeBacktest(profileId, "", "") === null
  );
  const [btSyncing, setBtSyncing] = useState<boolean>(false);
  const [btError, setBtError] = useState<string | null>(null);

  const [enabledRanks, setEnabledRanks] = useState<Set<ConsolidatedStrategyId>>(
    () => new Set(profile.rankedStrategies)
  );
  const [tradeFilter, setTradeFilter] = useState<TradeFilter>("ALL");
  const [ledgerMode, setLedgerMode] = useState<LedgerMode>("MONTHLY_RESET");
  const [sortOrder, setSortOrder] = useState<SortOrder>("NEWEST");
  const [selectedMonth, setSelectedMonth] = useState<string | null>(null);
  const [showAllTrades, setShowAllTrades] = useState<boolean>(false);
  const abortRef = useRef<AbortController | null>(null);

  const runBacktest = useCallback(
    async (overrideStart?: string, overrideEnd?: string) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      const sDate = overrideStart !== undefined ? overrideStart : startDate;
      const eDate = overrideEnd !== undefined ? overrideEnd : endDate;
      const cachedHit = readCachedChallengeBacktest(profileId, sDate, eDate);
      if (cachedHit) {
        setBtData(cachedHit);
        if (!sDate && cachedHit.available_start_date) setStartDate(cachedHit.available_start_date);
        if (!eDate && cachedHit.available_end_date) setEndDate(cachedHit.available_end_date);
        setBtLoading(false);
        setBtSyncing(true);
      } else {
        setBtLoading(true);
        setBtSyncing(false);
      }
      setBtError(null);

      try {
        const res = await fetch(`${API_BASE}/api/consolidated-alerts/backtest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify({
            ticker: "SPX",
            start_date: sDate || null,
            end_date: eDate || null,
            strategies: profile.rankedStrategies,
          }),
        });
        if (!res.ok) {
          const text = await res.text();
          throw new Error(`${profile.name} backtest HTTP ${res.status}: ${text}`);
        }
        const json = (await res.json()) as ConsolidatedBacktestResponse;
        if (controller.signal.aborted) return;
        writeCachedChallengeBacktest(profileId, sDate, eDate, json);
        setBtData(json);
        setSelectedMonth((prev) =>
          prev && json.monthly.some((m) => m.period === prev) ? prev : null
        );
        if (!sDate && json.available_start_date) setStartDate(json.available_start_date);
        if (!eDate && json.available_end_date) setEndDate(json.available_end_date);
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") return;
        setBtError(
          err instanceof Error
            ? err.message
            : `Failed to run historical ${profile.name} backtest.`
        );
      } finally {
        if (abortRef.current === controller) {
          setBtLoading(false);
          setBtSyncing(false);
        }
      }
    },
    [startDate, endDate, profile, profileId]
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

  const toggleRank = (sid: ConsolidatedStrategyId) => {
    setEnabledRanks((prev) => {
      const next = new Set(prev);
      if (next.has(sid)) {
        if (next.size > 1) next.delete(sid);
      } else {
        next.add(sid);
      }
      return next;
    });
  };

  const derived = useMemo(() => {
    if (!btData) return null;

    const chrono = [...btData.trades]
      .filter(
        (t) =>
          isProfileHistoricalTrade(profile, t) &&
          isProfileStrategy(profile, t.strategy_id) &&
          enabledRanks.has(t.strategy_id)
      )
      .sort(
        (a, b) =>
          a.date.localeCompare(b.date) ||
          a.exit_mins_cst - b.exit_mins_cst ||
          a.entry_mins_cst - b.entry_mins_cst
      );

    let cumLim = 0;
    let cumNat = 0;
    let peakLim = 0;
    let maxDdLim = 0;
    let peakNat = 0;
    let maxDdNat = 0;
    let curCl = 0;
    let maxCl = 0;
    let ledgerMonth: string | null = null;
    let monthBalNat = profile.startingCapital;
    let cumBalNat = profile.startingCapital;

    const byDay = new Map<string, ConsolidatedHistoricalTrade[]>();
    const byStrat = new Map<ConsolidatedStrategyId, ConsolidatedHistoricalTrade[]>();
    const mMap = new Map<string, { trades: number; wins: number; lim: number; nat: number }>();
    const yMap = new Map<string, { trades: number; wins: number; lim: number; nat: number }>();

    const renumbered: LedgerTrade[] = chrono.map((t) => {
      cumLim = Math.round((cumLim + t.limit_pnl) * 100) / 100;
      cumNat = Math.round((cumNat + t.natural_pnl) * 100) / 100;
      peakLim = Math.max(peakLim, cumLim);
      maxDdLim = Math.min(maxDdLim, cumLim - peakLim);
      peakNat = Math.max(peakNat, cumNat);
      maxDdNat = Math.min(maxDdNat, cumNat - peakNat);

      if (t.natural_pnl > 0) curCl = 0;
      else {
        curCl += 1;
        maxCl = Math.max(maxCl, curCl);
      }

      const dArr = byDay.get(t.date);
      if (dArr) dArr.push(t);
      else byDay.set(t.date, [t]);

      if (isProfileStrategy(profile, t.strategy_id)) {
        const sArr = byStrat.get(t.strategy_id);
        if (sArr) sArr.push(t);
        else byStrat.set(t.strategy_id, [t]);
      }

      const mo = t.date.slice(0, 7);
      const yr = t.date.slice(0, 4);
      const isMonthFirst = mo !== ledgerMonth;
      if (isMonthFirst) {
        ledgerMonth = mo;
        monthBalNat = profile.startingCapital;
      }
      monthBalNat = Math.round((monthBalNat + t.natural_pnl) * 100) / 100;
      cumBalNat = Math.round((cumBalNat + t.natural_pnl) * 100) / 100;

      const mb = mMap.get(mo) ?? { trades: 0, wins: 0, lim: 0, nat: 0 };
      mb.trades += 1;
      mb.wins += t.natural_pnl > 0 ? 1 : 0;
      mb.lim += t.limit_pnl;
      mb.nat += t.natural_pnl;
      mMap.set(mo, mb);

      const yb = yMap.get(yr) ?? { trades: 0, wins: 0, lim: 0, nat: 0 };
      yb.trades += 1;
      yb.wins += t.natural_pnl > 0 ? 1 : 0;
      yb.lim += t.limit_pnl;
      yb.nat += t.natural_pnl;
      yMap.set(yr, yb);

      return {
        ...t,
        cumulative_limit_pnl: cumLim,
        monthly_balance_nat: monthBalNat,
        cumulative_balance_nat: cumBalNat,
        is_month_first_trade: isMonthFirst,
      };
    });

    const eqCurve: Last30mEquityPoint[] = [];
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
      eqCurve.push({
        date: pt.date,
        daily_limit_pnl: dLim,
        cumulative_limit_pnl: runLim,
        cumulative_natural_pnl: runNat,
        strategy: null,
        is_win: dTrs.length > 0 ? dNat > 0 : null,
      });
    }

    const n = renumbered.length;
    const winsNat = renumbered.filter((t) => t.natural_pnl > 0).length;
    const gpNat = renumbered
      .filter((t) => t.natural_pnl > 0)
      .reduce((s, t) => s + t.natural_pnl, 0);
    const glNat = Math.abs(
      renumbered.filter((t) => t.natural_pnl < 0).reduce((s, t) => s + t.natural_pnl, 0)
    );
    const pfNat = glNat > 0 ? Math.round((gpNat / glNat) * 100) / 100 : gpNat > 0 ? 99 : 0;

    const meanNat = n > 0 ? cumNat / n : 0;
    const sdNat =
      n > 1
        ? Math.sqrt(
            renumbered.reduce((s, t) => s + (t.natural_pnl - meanNat) ** 2, 0) / (n - 1)
          )
        : 0;
    const tStatNat = sdNat > 0 ? Math.round((meanNat / (sdNat / Math.sqrt(n))) * 100) / 100 : 0;

    const greenMonthsNat = Array.from(mMap.values()).filter((v) => v.nat > 0).length;
    const peak = computePeakConcurrentClient(renumbered);

    const yearly: Last30mPeriodPnl[] = Array.from(yMap.entries())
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

    const attribution: RankAttributionRow[] = profile.rankedStrategies.map((sid) => {
      const list = byStrat.get(sid) ?? [];
      const stN = list.length;
      const stWins = list.filter((x) => x.natural_pnl > 0).length;
      const stLim = Math.round(list.reduce((s, x) => s + x.limit_pnl, 0) * 100) / 100;
      const stNat = Math.round(list.reduce((s, x) => s + x.natural_pnl, 0) * 100) / 100;
      const stGp = list.filter((x) => x.natural_pnl > 0).reduce((s, x) => s + x.natural_pnl, 0);
      const stGl = Math.abs(
        list.filter((x) => x.natural_pnl < 0).reduce((s, x) => s + x.natural_pnl, 0)
      );
      let sEq = 0;
      let sPeak = 0;
      let sDd = 0;
      for (const x of list) {
        sEq += x.natural_pnl;
        sPeak = Math.max(sPeak, sEq);
        sDd = Math.min(sDd, sEq - sPeak);
      }
      const avgRisk =
        stN > 0 ? Math.round(list.reduce((s, x) => s + x.max_risk_contract, 0) / stN) : 0;
      return {
        strategy_id: sid,
        trades: stN,
        wins: stWins,
        losses: stN - stWins,
        win_rate_pct: stN > 0 ? Math.round((1000 * stWins) / stN) / 10 : 0,
        limit_pnl: stLim,
        natural_pnl: stNat,
        pf_nat: stGl > 0 ? Math.round((stGp / stGl) * 100) / 100 : stGp > 0 ? 99 : 0,
        max_dd_nat: Math.round(sDd),
        avg_risk: avgRisk,
        share_nat_pct:
          Math.abs(cumNat) > 1e-6 ? Math.round((1000 * stNat) / cumNat) / 10 : 0,
      };
    });

    return {
      totalTrades: n,
      activeDays: byDay.size,
      totalDaysScanned: btData.summary.total_days_scanned,
      winsNat,
      lossesNat: n - winsNat,
      winRateNat: n > 0 ? Math.round((1000 * winsNat) / n) / 10 : 0,
      cumLim,
      cumNat,
      endingBalanceNat: profile.startingCapital + cumNat,
      pfNat,
      tStatNat,
      maxDdLim: Math.round(maxDdLim),
      maxDdNat: Math.round(maxDdNat),
      maxConsecLosses: maxCl,
      greenMonthsNat,
      totalMonths: mMap.size,
      peak,
      attribution,
      yearly,
      monthly,
      equityCurve: eqCurve,
      tradesChrono: renumbered,
    };
  }, [btData, enabledRanks, profile]);

  const filteredTrades = useMemo(() => {
    if (!derived) return [];
    const ordered =
      sortOrder === "OLDEST" ? derived.tradesChrono : [...derived.tradesChrono].reverse();
    return ordered.filter((t) => {
      if (selectedMonth && !t.date.startsWith(selectedMonth)) return false;
      if (tradeFilter === "WINS") return t.natural_pnl > 0;
      if (tradeFilter === "LOSSES") return t.natural_pnl <= 0;
      return true;
    });
  }, [derived, tradeFilter, selectedMonth, sortOrder]);

  const visibleTrades = showAllTrades ? filteredTrades : filteredTrades.slice(0, 60);

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Trophy className={`h-5 w-5 ${isEmerald ? "text-emerald-400" : "text-amber-400"}`} />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Historical {profile.name} — Rank 1–5 Multi-Year Portfolio (1 Contract)
            </h1>
            <span
              className={`rounded border px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider ${
                isEmerald
                  ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-200"
                  : "border-amber-500/45 bg-amber-500/15 text-amber-200"
              }`}
            >
              {fmtRisk(profile.startingCapital)} Starting Capital · All KS-Protected
            </span>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">{profile.subtitleHistorical}</p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href={profile.routes.live}
            className={`inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:text-white transition-colors ${
              isEmerald ? "hover:border-emerald-500/50" : "hover:border-amber-500/50"
            }`}
          >
            <Trophy className={`h-3.5 w-3.5 ${isEmerald ? "text-emerald-400" : "text-amber-400"}`} />
            Live {profile.name}
          </Link>
          <Link
            href={profile.routes.simulated}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-500/50 hover:text-white transition-colors"
          >
            <FastForward className="h-3.5 w-3.5 text-sky-400" />
            Simulated Replay
          </Link>
        </div>
      </div>

      {/* Controls & Rank 1-5 Toggle Strip */}
      <section
        className={`rounded-lg border bg-[#0b111b] p-3.5 space-y-3 ${
          isEmerald ? "border-emerald-500/30" : "border-amber-500/30"
        }`}
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <span
              className={`inline-flex items-center gap-1.5 rounded border px-2 py-1 text-[10px] font-bold uppercase tracking-wider ${
                isEmerald
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-200"
                  : "border-amber-500/40 bg-amber-500/15 text-amber-200"
              }`}
            >
              <Lock className="h-3 w-3" />
              {profile.lockedBadgeLabel}
            </span>

            <div className="flex items-center gap-1">
              {(["1M", "3M", "6M", "1Y", "ALL"] as RangePreset[]).map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => handleSelectRangePreset(p)}
                  className={`rounded border px-2 py-1 text-[11px] font-bold transition-colors ${
                    rangePreset === p
                      ? isEmerald
                        ? "border-emerald-500/50 bg-emerald-500/20 text-emerald-200"
                        : "border-amber-500/50 bg-amber-500/20 text-amber-200"
                      : "border-slate-800 bg-[#060a10] text-slate-400 hover:text-white"
                  }`}
                >
                  {p}
                </button>
              ))}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <input
              type="date"
              value={startDate}
              onChange={(e) => setStartDate(e.target.value)}
              className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-xs font-mono-num text-white"
            />
            <span className="text-slate-500">to</span>
            <input
              type="date"
              value={endDate}
              onChange={(e) => setEndDate(e.target.value)}
              className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-xs font-mono-num text-white"
            />
            <button
              type="button"
              disabled={btLoading || btSyncing}
              onClick={() => void runBacktest(startDate, endDate)}
              className={`inline-flex items-center gap-1 rounded border px-2.5 py-1 text-xs font-bold disabled:opacity-50 ${
                isEmerald
                  ? "border-emerald-500/50 bg-emerald-500/20 text-emerald-100 hover:bg-emerald-500/30"
                  : "border-amber-500/50 bg-amber-500/20 text-amber-100 hover:bg-amber-500/30"
              }`}
            >
              {btLoading || btSyncing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Play className="h-3.5 w-3.5" />
              )}
              {btSyncing ? "Syncing" : "Run"}
            </button>
          </div>
        </div>

        {/* Interactive Rank 1-5 Toggle Pills */}
        <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-800/80 pt-2.5">
          <span className="text-[10px] font-bold uppercase tracking-wider text-slate-500 mr-1">
            Toggle Desks:
          </span>
          {profile.rankedStrategies.map((sid) => {
            const meta = profile.deskMeta[sid];
            const active = enabledRanks.has(sid);
            return (
              <button
                key={sid}
                type="button"
                onClick={() => toggleRank(sid)}
                className={`rounded border px-2 py-1 text-[11px] font-semibold transition-all ${
                  active
                    ? meta.badgeCls
                    : "border-slate-800 bg-[#060a10] text-slate-500 line-through"
                }`}
              >
                #{meta.rank} {meta.shortLabel}
              </button>
            );
          })}
          {enabledRanks.size < profile.rankedStrategies.length && (
            <button
              type="button"
              onClick={() => setEnabledRanks(new Set(profile.rankedStrategies))}
              className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-[10px] font-semibold text-slate-300 hover:text-white"
            >
              Select All 5
            </button>
          )}
        </div>
      </section>

      {btError && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
          {btError}
        </div>
      )}

      {btLoading && !derived && (
        <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-10 text-center space-y-2">
          <Loader2
            className={`mx-auto h-6 w-6 animate-spin ${
              isEmerald ? "text-emerald-400" : "text-amber-400"
            }`}
          />
          <p className="text-xs text-slate-400">
            Computing Rank 1–5 {profile.name} multi-year backtest...
          </p>
        </div>
      )}

      {derived && (
        <>
          {/* Headline KPI Cards */}
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
            <div
              className={`rounded-lg border bg-[#0b111b] p-3 ${
                isEmerald ? "border-emerald-500/35" : "border-amber-500/35"
              }`}
            >
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                {profile.capitalShort} → Ending (Nat)
              </div>
              <div
                className={`mt-1 font-mono-num text-base font-extrabold ${
                  derived.endingBalanceNat >= profile.startingCapital
                    ? "text-emerald-300"
                    : "text-rose-300"
                }`}
              >
                {fmtRisk(derived.endingBalanceNat)}
              </div>
              <div className="text-[10px] font-mono-num text-slate-400">
                Net Nat: {fmtUsd(derived.cumNat)}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                Total Limit P&amp;L
              </div>
              <div
                className={`mt-1 font-mono-num text-base font-bold ${
                  derived.cumLim >= 0 ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {fmtUsd(derived.cumLim)}
              </div>
              <div className="text-[10px] text-slate-400">
                {derived.totalTrades} trades · {derived.activeDays} active days
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                Win Rate / PF (Nat)
              </div>
              <div className="mt-1 font-mono-num text-base font-bold text-white">
                {derived.winRateNat.toFixed(1)}%{" "}
                <span className={isEmerald ? "text-emerald-300" : "text-amber-300"}>
                  · {derived.pfNat.toFixed(2)}
                </span>
              </div>
              <div className="text-[10px] text-slate-400">
                {derived.winsNat}W / {derived.lossesNat}L · t={derived.tStatNat.toFixed(2)}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                Max Drawdown (Nat)
              </div>
              <div className="mt-1 font-mono-num text-base font-bold text-rose-300">
                {fmtUsd(derived.maxDdNat)}
              </div>
              <div className="text-[10px] text-slate-400 font-mono-num">
                Lim DD: {fmtUsd(derived.maxDdLim)} · Max {derived.maxConsecLosses}L streak
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                Green Months (Nat)
              </div>
              <div className="mt-1 font-mono-num text-base font-bold text-emerald-300">
                {derived.greenMonthsNat} / {derived.totalMonths}
              </div>
              <div className="text-[10px] text-slate-400">
                {derived.totalMonths > 0
                  ? `${((100 * derived.greenMonthsNat) / derived.totalMonths).toFixed(0)}% positive months`
                  : "—"}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                Peak Concurrent Risk
              </div>
              <div
                className={`mt-1 font-mono-num text-base font-bold ${
                  isEmerald ? "text-emerald-200" : "text-amber-200"
                }`}
              >
                {fmtRisk(derived.peak.peakRisk)}
              </div>
              <div className="text-[10px] text-slate-400">
                Avg day peak {fmtRisk(derived.peak.avgDayPeak)} · max {derived.peak.peakPos} open
              </div>
            </div>
          </div>

          {/* 5 Rank Attribution Cards (#1 -> #5) */}
          <section className="space-y-2">
            <div className="flex items-center gap-2">
              <ShieldCheck
                className={`h-4 w-4 ${isEmerald ? "text-emerald-400" : "text-amber-400"}`}
              />
              <h2 className="text-xs font-bold uppercase tracking-wider text-slate-300">
                Rank 1–5 Attribution Breakdown (Natural Fills)
              </h2>
            </div>

            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-5">
              {derived.attribution.map((row) => {
                const meta = profile.deskMeta[row.strategy_id];
                const enabled = enabledRanks.has(row.strategy_id);
                return (
                  <div
                    key={row.strategy_id}
                    className={`rounded-lg border p-3 text-xs space-y-1.5 ${
                      enabled
                        ? "border-slate-800/90 bg-[#0b111b]"
                        : "border-slate-800/40 bg-[#060a10] opacity-50"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-extrabold uppercase ${meta.rankBadgeCls}`}
                      >
                        Rank #{meta.rank}
                      </span>
                      <span className="font-mono-num text-[10px] text-slate-400">
                        {row.share_nat_pct.toFixed(1)}% share
                      </span>
                    </div>

                    <div className="font-bold text-white">{meta.shortLabel}</div>
                    <div
                      className={`text-[10px] font-mono-num ${
                        isEmerald ? "text-emerald-300/90" : "text-amber-300/90"
                      }`}
                    >
                      {meta.windowCst}
                    </div>

                    <div className="grid grid-cols-2 gap-1.5 border-t border-slate-800/80 pt-2 text-[11px] font-mono-num">
                      <div>
                        <span className="block text-[9px] uppercase text-slate-500">Nat P&amp;L</span>
                        <span
                          className={`font-bold ${
                            row.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                          }`}
                        >
                          {fmtUsd(row.natural_pnl)}
                        </span>
                      </div>
                      <div>
                        <span className="block text-[9px] uppercase text-slate-500">Lim P&amp;L</span>
                        <span
                          className={`font-semibold ${
                            row.limit_pnl >= 0 ? "text-emerald-400/90" : "text-rose-400/90"
                          }`}
                        >
                          {fmtUsd(row.limit_pnl)}
                        </span>
                      </div>
                      <div>
                        <span className="block text-[9px] uppercase text-slate-500">WR / PF</span>
                        <span className="text-slate-200">
                          {row.win_rate_pct.toFixed(0)}% · {row.pf_nat.toFixed(2)}
                        </span>
                      </div>
                      <div>
                        <span className="block text-[9px] uppercase text-slate-500">Max DD</span>
                        <span className="text-rose-300">{fmtUsd(row.max_dd_nat)}</span>
                      </div>
                    </div>

                    <div className="flex items-center justify-between text-[10px] text-slate-500 pt-1">
                      <span>{row.trades} trades</span>
                      <span>Avg risk {fmtRisk(row.avg_risk)}</span>
                    </div>
                  </div>
                );
              })}
            </div>
          </section>

          {/* Cumulative Equity Curve */}
          {derived.equityCurve.length > 0 && (
            <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4">
              <div className="flex items-center justify-between mb-2">
                <div className="flex items-center gap-2">
                  <TrendingUp
                    className={`h-4 w-4 ${isEmerald ? "text-emerald-400" : "text-amber-400"}`}
                  />
                  <h2 className="text-xs font-bold uppercase tracking-wider text-white">
                    Rank 1–5 Cumulative Portfolio Equity Curve (Limit vs Natural)
                  </h2>
                </div>
                <span className="text-[11px] font-mono-num text-slate-400">
                  {btData?.start_date} → {btData?.end_date}
                </span>
              </div>
              <Last30mEquityChart points={derived.equityCurve} />
            </section>
          )}

          {/* Yearly & Clickable Monthly P&L Grid */}
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-12">
            <section className="lg:col-span-4 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-2.5">
              <h2 className="text-xs font-bold uppercase tracking-wider text-slate-300">
                Yearly Breakdown (Natural vs Limit)
              </h2>
              <div className="space-y-1.5">
                {derived.yearly.map((y) => (
                  <div
                    key={y.period}
                    className="flex items-center justify-between rounded border border-slate-800/80 bg-[#060a10] px-3 py-2 text-xs font-mono-num"
                  >
                    <div>
                      <span className="font-bold text-white">{y.period}</span>
                      <span className="ml-2 text-[10px] text-slate-400">
                        {y.trades}t ({y.trades > 0 ? ((100 * y.wins) / y.trades).toFixed(0) : 0}% WR)
                      </span>
                    </div>
                    <div className="text-right">
                      <div
                        className={`font-bold ${
                          y.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {fmtUsd(y.natural_pnl)} Nat
                      </div>
                      <div className="text-[10px] text-slate-400">{fmtUsd(y.limit_pnl)} Lim</div>
                    </div>
                  </div>
                ))}
              </div>
            </section>

            <section className="lg:col-span-8 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-2.5">
              <div className="flex items-center justify-between">
                <h2 className="text-xs font-bold uppercase tracking-wider text-slate-300">
                  Monthly P&amp;L Grid (Click any month to filter blotter)
                </h2>
                {selectedMonth && (
                  <button
                    type="button"
                    onClick={() => setSelectedMonth(null)}
                    className={`rounded border px-2 py-0.5 text-[10px] font-bold ${
                      isEmerald
                        ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-200"
                        : "border-amber-500/40 bg-amber-500/15 text-amber-200"
                    }`}
                  >
                    Clear {selectedMonth}
                  </button>
                )}
              </div>
              <div className="grid grid-cols-3 gap-1.5 sm:grid-cols-4 md:grid-cols-6">
                {derived.monthly.map((m) => {
                  const isSel = selectedMonth === m.period;
                  return (
                    <button
                      key={m.period}
                      type="button"
                      onClick={() => setSelectedMonth((prev) => (prev === m.period ? null : m.period))}
                      className={`rounded border p-2 text-left transition-all ${
                        isSel
                          ? isEmerald
                            ? "border-emerald-400 bg-emerald-500/20"
                            : "border-amber-400 bg-amber-500/20"
                          : m.trades === 0
                          ? "border-slate-800/50 bg-[#060a10] text-slate-500"
                          : m.natural_pnl >= 0
                          ? "border-emerald-500/30 bg-emerald-500/10 hover:border-emerald-400/60"
                          : "border-rose-500/30 bg-rose-500/10 hover:border-rose-400/60"
                      }`}
                    >
                      <div className="font-mono-num text-[10px] font-bold text-slate-300">
                        {m.period}
                      </div>
                      <div
                        className={`font-mono-num text-xs font-bold ${
                          m.trades === 0
                            ? "text-slate-500"
                            : m.natural_pnl >= 0
                            ? "text-emerald-300"
                            : "text-rose-300"
                        }`}
                      >
                        {m.trades === 0 ? "$0" : fmtUsd(m.natural_pnl)}
                      </div>
                      <div className="text-[9px] text-slate-400">{m.trades}t</div>
                    </button>
                  );
                })}
              </div>
            </section>
          </div>

          {/* Settled Trade Blotter */}
          <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <h2 className="text-xs font-bold uppercase tracking-wider text-white">
                  Rank 1–5 Settled Trade Blotter ({filteredTrades.length})
                </h2>
                {selectedMonth && (
                  <span
                    className={`rounded border px-2 py-0.5 text-[10px] font-bold ${
                      isEmerald
                        ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-200"
                        : "border-amber-500/40 bg-amber-500/15 text-amber-200"
                    }`}
                  >
                    Month: {selectedMonth}
                  </span>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-2 text-[11px]">
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    onClick={() => setLedgerMode("MONTHLY_RESET")}
                    className={`rounded border px-2 py-0.5 font-semibold ${
                      ledgerMode === "MONTHLY_RESET"
                        ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-200"
                        : "border-slate-800 bg-[#060a10] text-slate-400 hover:text-white"
                    }`}
                  >
                    Monthly {profile.capitalShort} Reset
                  </button>
                  <button
                    type="button"
                    onClick={() => setLedgerMode("CUMULATIVE")}
                    className={`rounded border px-2 py-0.5 font-semibold ${
                      ledgerMode === "CUMULATIVE"
                        ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-200"
                        : "border-slate-800 bg-[#060a10] text-slate-400 hover:text-white"
                    }`}
                  >
                    Cumulative
                  </button>
                </div>

                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    onClick={() => setSortOrder("NEWEST")}
                    className={`rounded border px-2 py-0.5 font-semibold ${
                      sortOrder === "NEWEST"
                        ? "border-sky-500/50 bg-sky-500/15 text-sky-200"
                        : "border-slate-800 bg-[#060a10] text-slate-400 hover:text-white"
                    }`}
                  >
                    Newest ↓
                  </button>
                  <button
                    type="button"
                    onClick={() => setSortOrder("OLDEST")}
                    className={`rounded border px-2 py-0.5 font-semibold ${
                      sortOrder === "OLDEST"
                        ? "border-sky-500/50 bg-sky-500/15 text-sky-200"
                        : "border-slate-800 bg-[#060a10] text-slate-400 hover:text-white"
                    }`}
                  >
                    Oldest ↑
                  </button>
                </div>

                <button
                  type="button"
                  disabled={filteredTrades.length === 0}
                  onClick={() =>
                    exportTradesToExcel({
                      filenamePrefix: profile.csvPrefix,
                      startDate: btData?.start_date || startDate,
                      endDate: btData?.end_date || endDate,
                      trades: filteredTrades,
                      includeBalanceColumns: true,
                    })
                  }
                  className="inline-flex items-center gap-1.5 rounded border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-0.5 font-semibold text-emerald-300 transition-colors hover:bg-emerald-500/25 disabled:cursor-not-allowed disabled:opacity-40"
                  title="Export all filtered trades + Strategy Summary + Monthly tabs to Excel (.xlsx)"
                >
                  <FileSpreadsheet className="h-3.5 w-3.5" />
                  Export to Excel
                </button>

                <div className="flex items-center gap-1">
                  {(["ALL", "WINS", "LOSSES"] as TradeFilter[]).map((f) => (
                    <button
                      key={f}
                      type="button"
                      onClick={() => setTradeFilter(f)}
                      className={`rounded border px-2 py-0.5 font-semibold ${
                        tradeFilter === f
                          ? isEmerald
                            ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-200"
                            : "border-amber-500/50 bg-amber-500/15 text-amber-200"
                          : "border-slate-800 bg-[#060a10] text-slate-400 hover:text-white"
                      }`}
                    >
                      {f}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse text-xs">
                <thead>
                  <tr className="border-b border-slate-800 text-[10px] uppercase tracking-wider text-slate-500">
                    <th className="py-2 pr-3">Date</th>
                    <th className="py-2 pr-3">Rank / Desk</th>
                    <th className="py-2 pr-3">Contract</th>
                    <th className="py-2 pr-3">Window (CST)</th>
                    <th className="py-2 pr-3 text-right">Max Risk</th>
                    <th className="py-2 pr-3 text-right">Natural P&amp;L</th>
                    <th className="py-2 pr-3 text-right">Limit P&amp;L</th>
                    <th className="py-2 pr-3">Exit</th>
                    <th className="py-2 pr-3 text-right">Account Balance</th>
                    <th className="py-2 text-right">Replay</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleTrades.map((t) => {
                    const meta = profile.deskMeta[t.strategy_id] ?? null;
                    const acctBal =
                      ledgerMode === "MONTHLY_RESET"
                        ? t.monthly_balance_nat
                        : t.cumulative_balance_nat;
                    return (
                      <tr
                        key={t.id}
                        className="border-b border-slate-800/50 hover:bg-slate-800/30 transition-colors"
                      >
                        <td className="py-2 pr-3 font-mono-num text-slate-300 whitespace-nowrap">
                          {t.date}
                        </td>
                        <td className="py-2 pr-3 whitespace-nowrap">
                          {meta && (
                            <div className="flex items-center gap-1">
                              <span
                                className={`rounded border px-1 py-0.5 text-[9px] font-extrabold ${meta.rankBadgeCls}`}
                              >
                                #{meta.rank}
                              </span>
                              <span
                                className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${meta.badgeCls}`}
                              >
                                {meta.shortLabel}
                              </span>
                            </div>
                          )}
                        </td>
                        <td className="py-2 pr-3 font-mono-num text-slate-200 max-w-[260px] truncate">
                          {t.contract}
                        </td>
                        <td className="py-2 pr-3 font-mono-num text-slate-400 whitespace-nowrap">
                          {t.entry_time_cst}→{t.exit_time_cst}
                        </td>
                        <td className="py-2 pr-3 text-right font-mono-num text-slate-300">
                          {fmtRisk(t.max_risk_contract)}
                        </td>
                        <td
                          className={`py-2 pr-3 text-right font-mono-num font-bold ${
                            t.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                          }`}
                        >
                          {fmtUsd(t.natural_pnl)}
                        </td>
                        <td
                          className={`py-2 pr-3 text-right font-mono-num ${
                            t.limit_pnl >= 0 ? "text-emerald-400/90" : "text-rose-400/90"
                          }`}
                        >
                          {fmtUsd(t.limit_pnl)}
                        </td>
                        <td className="py-2 pr-3 text-[11px] text-slate-400 whitespace-nowrap">
                          {t.exit_reason}
                        </td>
                        <td className="py-2 pr-3 text-right font-mono-num whitespace-nowrap">
                          <div
                            className={`font-bold ${
                              acctBal >= profile.startingCapital
                                ? "text-emerald-300"
                                : "text-rose-300"
                            }`}
                          >
                            {fmtBalance(acctBal)}
                          </div>
                          {ledgerMode === "MONTHLY_RESET" && t.is_month_first_trade && (
                            <div
                              className={`text-[9px] font-semibold ${
                                isEmerald ? "text-emerald-300/80" : "text-amber-300/80"
                              }`}
                            >
                              from {profile.capitalShort}
                            </div>
                          )}
                        </td>
                        <td className="py-2 text-right whitespace-nowrap">
                          <Link
                            href={`${profile.routes.simulated}?date=${encodeURIComponent(t.date)}`}
                            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#060a10] px-2 py-0.5 text-[10px] font-semibold text-sky-300 hover:border-sky-500/50 hover:text-white"
                          >
                            <FastForward className="h-2.5 w-2.5" />
                            Replay
                          </Link>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {filteredTrades.length > 60 && (
              <div className="pt-2 text-center">
                <button
                  type="button"
                  onClick={() => setShowAllTrades((prev) => !prev)}
                  className="rounded border border-slate-700 bg-[#060a10] px-3 py-1 text-xs font-semibold text-slate-300 hover:text-white"
                >
                  {showAllTrades
                    ? sortOrder === "OLDEST"
                      ? "Show First 60 Trades"
                      : "Show Latest 60 Trades"
                    : `Show All ${filteredTrades.length} Trades`}
                </button>
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
