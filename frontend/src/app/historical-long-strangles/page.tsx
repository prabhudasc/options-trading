"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  ArrowLeftRight,
  FastForward,
  History,
  Loader2,
  Radio,
  ShieldCheck,
  SlidersHorizontal,
} from "lucide-react";
import type {
  LongStrangleBacktestResponse,
  LongStrangleBonusExitMode,
  LongStranglePrimaryExitMode,
  LongStrangleStructureMode,
  LongStrangleTrancheMode,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtDollar(v: number | null | undefined, showSign = false): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "--";
  const sign = showSign ? (v >= 0 ? "+" : "-") : v < 0 ? "-" : "";
  return `${sign}$${Math.abs(v).toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  })}`;
}

export default function HistoricalLongStranglesPage() {
  const [startDate, setStartDate] = useState("2022-01-01");
  const [endDate, setEndDate] = useState("2026-12-31");
  const [researchMode, setResearchMode] = useState(false);

  const [trancheMode, setTrancheMode] = useState<LongStrangleTrancheMode>("BOTH");
  const [structureMode, setStructureMode] = useState<LongStrangleStructureMode>("STRANGLE_25D");
  const [primaryExit, setPrimaryExit] = useState<LongStranglePrimaryExitMode>("TP_200_BE");
  const [primarySkipFomc, setPrimarySkipFomc] = useState(true);
  const [primarySkipDecYearEnd, setPrimarySkipDecYearEnd] = useState(true);
  const [primaryMaxAmExhaust, setPrimaryMaxAmExhaust] = useState(1.9);
  const [primarySkipPosGexPin, setPrimarySkipPosGexPin] = useState(true);
  const [bonusExit, setBonusExit] = useState<LongStrangleBonusExitMode>("HTC");
  const [bonusSkipQE, setBonusSkipQE] = useState(true);
  const [bonusSkipFomc, setBonusSkipFomc] = useState(true);
  const [bonusMaxSpread, setBonusMaxSpread] = useState(10);
  const [bonusMaxIvVix, setBonusMaxIvVix] = useState(1.8);
  const [bonusSkipNegGexUpMo, setBonusSkipNegGexUpMo] = useState(true);

  const [blotterOutcome, setBlotterOutcome] = useState<"ALL" | "WIN" | "LOSS">("ALL");
  const [blotterTranche, setBlotterTranche] = useState<"ALL" | "PRIMARY_1030" | "BONUS_1445">("ALL");

  const [data, setData] = useState<LongStrangleBacktestResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const runBacktest = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/long-strangles/backtest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: "SPX",
          start_date: startDate || undefined,
          end_date: endDate || undefined,
          tranche_mode: researchMode ? trancheMode : "BOTH",
          structure_mode: researchMode ? structureMode : "STRANGLE_25D",
          primary_exit_mode: researchMode ? primaryExit : "TP_200_BE",
          primary_skip_fomc: researchMode ? primarySkipFomc : true,
          primary_skip_dec_year_end: researchMode ? primarySkipDecYearEnd : true,
          primary_max_am_exhaust_ratio: researchMode ? primaryMaxAmExhaust : 1.9,
          primary_skip_pos_gex_pin: researchMode ? primarySkipPosGexPin : true,
          primary_pos_gex_min_b: 1.0,
          bonus_exit_mode: researchMode ? bonusExit : "HTC",
          bonus_skip_quarter_end: researchMode ? bonusSkipQE : true,
          bonus_skip_fomc: researchMode ? bonusSkipFomc : true,
          bonus_max_spread_pct: researchMode ? bonusMaxSpread : 10.0,
          bonus_max_iv_vix_ratio: researchMode ? bonusMaxIvVix : 1.8,
          bonus_skip_neg_gex_up_month: researchMode ? bonusSkipNegGexUpMo : true,
          bonus_up_month_mtd_pct: 1.5,
        }),
      });
      if (!res.ok) {
        const txt = await res.text();
        throw new Error(txt || `HTTP ${res.status}`);
      }
      const json = (await res.json()) as LongStrangleBacktestResponse;
      setData(json);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Backtest failed");
    } finally {
      setLoading(false);
    }
  }, [
    startDate,
    endDate,
    researchMode,
    trancheMode,
    structureMode,
    primaryExit,
    primarySkipFomc,
    primarySkipDecYearEnd,
    primaryMaxAmExhaust,
    primarySkipPosGexPin,
    bonusExit,
    bonusSkipQE,
    bonusSkipFomc,
    bonusMaxSpread,
    bonusMaxIvVix,
    bonusSkipNegGexUpMo,
  ]);

  useEffect(() => {
    runBacktest();
  }, [runBacktest]);

  const filteredTrades = useMemo(() => {
    if (!data) return [];
    return data.trades.filter((t) => {
      if (blotterOutcome === "WIN" && !t.is_win) return false;
      if (blotterOutcome === "LOSS" && t.is_win) return false;
      if (blotterTranche !== "ALL" && t.tranche !== blotterTranche) return false;
      return true;
    });
  }, [data, blotterOutcome, blotterTranche]);

  const eqSvg = useMemo(() => {
    if (!data || data.equity_curve.length < 2) return null;
    const W = 760;
    const H = 200;
    const padX = 52;
    const padY = 18;
    const nats = data.equity_curve.map((p) => p.cumulative_natural_pnl);
    const mids = data.equity_curve.map((p) => p.cumulative_limit_pnl);
    const minV = Math.min(0, ...nats, ...mids);
    const maxV = Math.max(1000, ...nats, ...mids);
    const span = Math.max(1, maxV - minV);
    const toX = (i: number) => padX + (i / (data.equity_curve.length - 1)) * (W - padX * 2);
    const toY = (v: number) => H - padY - ((v - minV) / span) * (H - padY * 2);
    const natPts = nats.map((v, i) => `${toX(i).toFixed(1)},${toY(v).toFixed(1)}`).join(" ");
    const midPts = mids.map((v, i) => `${toX(i).toFixed(1)},${toY(v).toFixed(1)}`).join(" ");
    return { W, H, padX, zeroY: toY(0), natPts, midPts, minV, maxV };
  }, [data]);

  const s = data?.summary;

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 p-4 sm:p-6 space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <History className="h-5 w-5 text-amber-400" />
            <h1 className="text-xl font-bold tracking-tight">
              Historical Long Strangles (Month-End)
            </h1>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            5-Year 1-Minute Cash-Settled 0DTE SPX Month-End Backtest · Strict Natural Ask→Bid &amp; Mid Fills (Zero Emails)
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Link
            href="/long-strangles"
            className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-1.5 text-xs font-medium text-emerald-300 hover:bg-emerald-500/20"
          >
            <Radio className="h-3.5 w-3.5" /> Live Desk
          </Link>
          <Link
            href="/simulated-long-strangles"
            className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-medium text-sky-300 hover:bg-sky-500/20"
          >
            <FastForward className="h-3.5 w-3.5" /> Simulated
          </Link>
        </div>
      </div>

      {/* Filters & Parity Toggle */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <label className="text-slate-400">From</label>
            <input
              type="date"
              value={startDate}
              onChange={(e) => setStartDate(e.target.value)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-slate-100"
            />
            <label className="text-slate-400">To</label>
            <input
              type="date"
              value={endDate}
              onChange={(e) => setEndDate(e.target.value)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-slate-100"
            />
            <button
              type="button"
              onClick={() => {
                setStartDate("2022-01-01");
                setEndDate("2026-12-31");
              }}
              className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-300 hover:bg-slate-800"
            >
              Full 5Y
            </button>
            <button
              type="button"
              onClick={() => {
                setStartDate("2026-01-01");
                setEndDate("2026-12-31");
              }}
              className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-300 hover:bg-slate-800"
            >
              2026 YTD
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => {
                setResearchMode(false);
                setPrimarySkipDecYearEnd(true);
                setPrimaryMaxAmExhaust(1.9);
              }}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium ${
                !researchMode
                  ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-300"
                  : "border-slate-700 bg-slate-950 text-slate-300 hover:bg-slate-800"
              }`}
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              Plan 2C Lock (Default · Non-Dec NYE + AM &lt;1.9×)
            </button>
            <button
              type="button"
              onClick={() => {
                setResearchMode(true);
                setTrancheMode("BOTH");
                setStructureMode("STRANGLE_25D");
                setPrimaryExit("TP_200_BE");
                setPrimarySkipFomc(true);
                setPrimarySkipDecYearEnd(false);
                setPrimaryMaxAmExhaust(0);
                setPrimarySkipPosGexPin(true);
              }}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium ${
                researchMode && !primarySkipDecYearEnd && primaryMaxAmExhaust === 0
                  ? "border-amber-500/50 bg-amber-500/15 text-amber-200"
                  : "border-slate-700 bg-slate-950 text-slate-300 hover:bg-slate-800"
              }`}
            >
              <SlidersHorizontal className="h-3.5 w-3.5" />
              Compare Legacy Plan 2B
            </button>
            <button
              type="button"
              onClick={() => setResearchMode((v) => !v)}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium ${
                researchMode
                  ? "border-sky-500/50 bg-sky-500/15 text-sky-200"
                  : "border-slate-700 bg-slate-950 text-slate-400 hover:text-slate-200"
              }`}
            >
              <SlidersHorizontal className="h-3.5 w-3.5" />
              Custom Guards
            </button>
          </div>
        </div>

        {researchMode && (
          <div className="grid grid-cols-2 sm:grid-cols-6 gap-2 pt-2 border-t border-slate-800 text-xs">
            <select
              value={trancheMode}
              onChange={(e) => setTrancheMode(e.target.value as LongStrangleTrancheMode)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value="BOTH">Both Tranches</option>
              <option value="PRIMARY_1030">Primary 10:30 Only</option>
              <option value="BONUS_1445">Bonus 14:45 Only</option>
            </select>
            <select
              value={structureMode}
              onChange={(e) => setStructureMode(e.target.value as LongStrangleStructureMode)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value="STRANGLE_25D">25Δ Strangle</option>
              <option value="STRANGLE_15D">15Δ Strangle</option>
              <option value="STRADDLE">ATM Straddle</option>
            </select>
            <select
              value={primaryExit}
              onChange={(e) => setPrimaryExit(e.target.value as LongStranglePrimaryExitMode)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value="TP_200_BE">10:30: +200% TP + BE</option>
              <option value="TP_200">10:30: +200% TP Only</option>
              <option value="HTC">10:30: Hold Close</option>
              <option value="TP_100">10:30: +100% TP</option>
              <option value="TR_50_25">10:30: Trail 50/25</option>
            </select>
            <select
              value={bonusExit}
              onChange={(e) => setBonusExit(e.target.value as LongStrangleBonusExitMode)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value="HTC">14:45: Hold Close</option>
              <option value="TR_50_25">14:45: Trail 50/25</option>
              <option value="TP_100">14:45: +100% TP</option>
            </select>
            <select
              value={bonusMaxSpread}
              onChange={(e) => setBonusMaxSpread(Number(e.target.value))}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value={10}>14:45 Sprd ≤10%</option>
              <option value={12}>14:45 Sprd ≤12%</option>
              <option value={0}>14:45 Sprd OFF</option>
            </select>
            <select
              value={bonusMaxIvVix}
              onChange={(e) => setBonusMaxIvVix(Number(e.target.value))}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value={1.8}>14:45 IV/VIX ≤1.8×</option>
              <option value={1.6}>14:45 IV/VIX ≤1.6×</option>
              <option value={0}>14:45 IV/VIX OFF</option>
            </select>
            <select
              value={primaryMaxAmExhaust}
              onChange={(e) => setPrimaryMaxAmExhaust(Number(e.target.value))}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value={1.9}>10:30 AM &lt;1.9× EM</option>
              <option value={1.75}>10:30 AM &lt;1.75× EM</option>
              <option value={0}>10:30 AM Exhaust OFF</option>
            </select>
            <label className="inline-flex items-center gap-1.5 text-slate-300 px-1">
              <input
                type="checkbox"
                checked={primarySkipDecYearEnd}
                onChange={(e) => setPrimarySkipDecYearEnd(e.target.checked)}
              />
              10:30 Skip Dec NYE
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300 px-1">
              <input
                type="checkbox"
                checked={primarySkipFomc}
                onChange={(e) => setPrimarySkipFomc(e.target.checked)}
              />
              10:30 No-FOMC
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300 px-1">
              <input
                type="checkbox"
                checked={primarySkipPosGexPin}
                onChange={(e) => setPrimarySkipPosGexPin(e.target.checked)}
              />
              10:30 No +GEX Pin
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300 px-1">
              <input
                type="checkbox"
                checked={bonusSkipQE}
                onChange={(e) => setBonusSkipQE(e.target.checked)}
              />
              14:45 Non-QE
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300 px-1">
              <input
                type="checkbox"
                checked={bonusSkipFomc}
                onChange={(e) => setBonusSkipFomc(e.target.checked)}
              />
              14:45 No-FOMC
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300 px-1">
              <input
                type="checkbox"
                checked={bonusSkipNegGexUpMo}
                onChange={(e) => setBonusSkipNegGexUpMo(e.target.checked)}
              />
              14:45 No -GEX Up-Mo
            </label>
          </div>
        )}
      </div>

      {loading && (
        <div className="flex items-center justify-center py-12 text-slate-400 text-sm gap-2">
          <Loader2 className="h-4 w-4 animate-spin" /> Running 5-year Month-End backtest...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-950/30 p-4 text-xs text-rose-200">
          {error}
        </div>
      )}

      {s && data && (
        <>
          {/* Top KPI Strip */}
          <div className="grid grid-cols-2 md:grid-cols-6 gap-3">
            <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-3">
              <div className="text-[10px] uppercase text-slate-400">Natural P&amp;L (Ask→Bid)</div>
              <div className={`mt-1 text-lg font-bold font-mono ${s.total_natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                {fmtDollar(s.total_natural_pnl, true)}
              </div>
              <div className="text-[11px] text-slate-400">Mid: {fmtDollar(s.total_mid_pnl, true)}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-3">
              <div className="text-[10px] uppercase text-slate-400">Win Rate / Trades</div>
              <div className="mt-1 text-lg font-bold font-mono text-slate-100">
                {s.win_rate_pct.toFixed(1)}%
              </div>
              <div className="text-[11px] text-slate-400">
                {s.wins}W / {s.losses}L ({s.total_trades}t)
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-3">
              <div className="text-[10px] uppercase text-slate-400">ROI on Debit</div>
              <div className="mt-1 text-lg font-bold font-mono text-violet-300">
                {s.roi_natural_pct >= 0 ? "+" : ""}
                {s.roi_natural_pct.toFixed(1)}%
              </div>
              <div className="text-[11px] text-slate-400">Avg Debit {fmtDollar(s.avg_debit_natural)}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-3">
              <div className="text-[10px] uppercase text-slate-400">Profit Factor</div>
              <div className="mt-1 text-lg font-bold font-mono text-emerald-300">
                {s.profit_factor_natural.toFixed(2)}
              </div>
              <div className="text-[11px] text-slate-400">Mid PF {s.profit_factor_mid.toFixed(2)}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-3">
              <div className="text-[10px] uppercase text-slate-400">Max Drawdown</div>
              <div className="mt-1 text-lg font-bold font-mono text-amber-300">
                {fmtDollar(s.max_drawdown_natural)}
              </div>
              <div className="text-[11px] text-slate-400">Max Streak: {s.max_consecutive_losses}L</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-3">
              <div className="text-[10px] uppercase text-slate-400">t-Stat / Green Yrs</div>
              <div className="mt-1 text-lg font-bold font-mono text-sky-300">
                t = {s.t_stat_natural >= 0 ? "+" : ""}
                {s.t_stat_natural.toFixed(2)}
              </div>
              <div className="text-[11px] text-slate-400">
                {s.green_years} / {s.total_years} Green Years
              </div>
            </div>
          </div>

          {/* Per-Tranche Breakdown: Primary 10:30 vs Bonus 14:45 */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="rounded-xl border border-violet-500/30 bg-slate-900/75 p-4">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold text-violet-200 flex items-center gap-1.5">
                  <ArrowLeftRight className="h-4 w-4" />
                  Primary Retail Pick — 10:30 CST (Plan 2B: No-FOMC · No +GEX Pin · BE Ratchet)
                </h2>
                <span className="text-xs font-mono text-emerald-300 font-semibold">
                  {fmtDollar(s.primary_1030.total_natural_pnl, true)}
                </span>
              </div>
              <div className="mt-2 grid grid-cols-4 gap-2 text-xs font-mono">
                <div>
                  <span className="text-slate-500 block text-[10px]">Trades / WR</span>
                  {s.primary_1030.trades}t · {s.primary_1030.win_rate_pct.toFixed(1)}%
                </div>
                <div>
                  <span className="text-slate-500 block text-[10px]">Avg Debit / ROI</span>
                  {fmtDollar(s.primary_1030.avg_debit_natural)} · +{s.primary_1030.roi_natural_pct.toFixed(1)}%
                </div>
                <div>
                  <span className="text-slate-500 block text-[10px]">PF / t-Stat</span>
                  {s.primary_1030.profit_factor_natural.toFixed(2)} · t=+{s.primary_1030.t_stat_natural.toFixed(2)}
                </div>
                <div>
                  <span className="text-slate-500 block text-[10px]">Max DD</span>
                  {fmtDollar(s.primary_1030.max_drawdown_natural)}
                </div>
              </div>
            </div>

            <div className="rounded-xl border border-emerald-500/30 bg-slate-900/75 p-4">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold text-emerald-200 flex items-center gap-1.5">
                  <ArrowLeftRight className="h-4 w-4" />
                  Ultra-Low-Cost Bonus — 14:45 CST (Plan 2B: Non-QE · IV/VIX ≤1.8× · No -GEX Up-Mo)
                </h2>
                <span className="text-xs font-mono text-emerald-300 font-semibold">
                  {fmtDollar(s.bonus_1445.total_natural_pnl, true)}
                </span>
              </div>
              <div className="mt-2 grid grid-cols-4 gap-2 text-xs font-mono">
                <div>
                  <span className="text-slate-500 block text-[10px]">Trades / WR</span>
                  {s.bonus_1445.trades}t · {s.bonus_1445.win_rate_pct.toFixed(1)}%
                </div>
                <div>
                  <span className="text-slate-500 block text-[10px]">Avg Debit / ROI</span>
                  {fmtDollar(s.bonus_1445.avg_debit_natural)} · +{s.bonus_1445.roi_natural_pct.toFixed(1)}%
                </div>
                <div>
                  <span className="text-slate-500 block text-[10px]">PF / t-Stat</span>
                  {s.bonus_1445.profit_factor_natural.toFixed(2)} · t=+{s.bonus_1445.t_stat_natural.toFixed(2)}
                </div>
                <div>
                  <span className="text-slate-500 block text-[10px]">Max DD</span>
                  {fmtDollar(s.bonus_1445.max_drawdown_natural)}
                </div>
              </div>
            </div>
          </div>

          {/* Equity Curve + Yearly P&L */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            <div className="lg:col-span-2 rounded-xl border border-slate-800 bg-slate-900/75 p-4">
              <div className="flex items-center justify-between mb-2">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                  Cumulative Equity Curve (Natural Ask→Bid vs Mid)
                </h3>
                <div className="flex items-center gap-3 text-[11px]">
                  <span className="text-emerald-300">● Natural</span>
                  <span className="text-violet-300">● Mid</span>
                </div>
              </div>
              {eqSvg && (
                <svg viewBox={`0 0 ${eqSvg.W} ${eqSvg.H}`} className="w-full h-48">
                  <line
                    x1={eqSvg.padX}
                    x2={eqSvg.W - eqSvg.padX}
                    y1={eqSvg.zeroY}
                    y2={eqSvg.zeroY}
                    stroke="#334155"
                    strokeDasharray="4 4"
                  />
                  <polyline fill="none" stroke="#a78bfa" strokeWidth="1.5" strokeOpacity="0.65" points={eqSvg.midPts} />
                  <polyline fill="none" stroke="#34d399" strokeWidth="2.4" points={eqSvg.natPts} />
                  <text x={4} y={20} fill="#94a3b8" fontSize="10">
                    {fmtDollar(eqSvg.maxV, true)}
                  </text>
                  <text x={4} y={eqSvg.H - 8} fill="#94a3b8" fontSize="10">
                    {fmtDollar(eqSvg.minV, true)}
                  </text>
                </svg>
              )}
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-4">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300 mb-2">
                Yearly Breakdown
              </h3>
              <table className="w-full text-xs font-mono">
                <thead>
                  <tr className="text-slate-500 border-b border-slate-800">
                    <th className="py-1 text-left">Year</th>
                    <th className="py-1 text-right">Trades</th>
                    <th className="py-1 text-right">WR</th>
                    <th className="py-1 text-right">Nat P&amp;L</th>
                  </tr>
                </thead>
                <tbody>
                  {data.yearly.map((y) => (
                    <tr key={y.period} className="border-b border-slate-800/50">
                      <td className="py-1.5 text-slate-200">{y.period}</td>
                      <td className="py-1.5 text-right text-slate-400">{y.trades}</td>
                      <td className="py-1.5 text-right text-slate-300">
                        {y.trades > 0 ? Math.round((100 * y.wins) / y.trades) : 0}%
                      </td>
                      <td
                        className={`py-1.5 text-right font-semibold ${
                          y.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {fmtDollar(y.natural_pnl, true)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {/* Settled Trade Blotter with ALL / WIN / LOSS + Tranche Filters */}
          <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-slate-100">
                Settled Month-End Trade Blotter ({filteredTrades.length} of {data.trades.length})
              </h3>
              <div className="flex flex-wrap items-center gap-2">
                <div className="inline-flex rounded-lg border border-slate-700 bg-slate-950 p-0.5 text-xs">
                  {(["ALL", "WIN", "LOSS"] as const).map((f) => (
                    <button
                      key={f}
                      type="button"
                      onClick={() => setBlotterOutcome(f)}
                      className={`px-2.5 py-1 rounded font-medium ${
                        blotterOutcome === f
                          ? f === "WIN"
                            ? "bg-emerald-500/25 text-emerald-200"
                            : f === "LOSS"
                              ? "bg-rose-500/25 text-rose-200"
                              : "bg-slate-700 text-white"
                          : "text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      {f}
                    </button>
                  ))}
                </div>
                <div className="inline-flex rounded-lg border border-slate-700 bg-slate-950 p-0.5 text-xs">
                  {(
                    [
                      ["ALL", "All Tranches"],
                      ["PRIMARY_1030", "10:30 Primary"],
                      ["BONUS_1445", "14:45 Bonus"],
                    ] as const
                  ).map(([k, lbl]) => (
                    <button
                      key={k}
                      type="button"
                      onClick={() => setBlotterTranche(k)}
                      className={`px-2.5 py-1 rounded font-medium ${
                        blotterTranche === k ? "bg-violet-500/25 text-violet-200" : "text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      {lbl}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-xs font-mono">
                <thead>
                  <tr className="border-b border-slate-800 text-slate-400 text-[11px]">
                    <th className="py-2 text-left">Date</th>
                    <th className="py-2 text-left">Tranche</th>
                    <th className="py-2 text-left">Type</th>
                    <th className="py-2 text-left">Strikes</th>
                    <th className="py-2 text-right">0DTE GEX</th>
                    <th className="py-2 text-right">Debit (Ask)</th>
                    <th className="py-2 text-right">Exit Val</th>
                    <th className="py-2 text-left pl-3">Exit Reason</th>
                    <th className="py-2 text-right">MFE</th>
                    <th className="py-2 text-right">Nat P&amp;L</th>
                    <th className="py-2 text-right">ROI</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredTrades.map((t) => (
                    <tr
                      key={`${t.date}-${t.tranche}`}
                      className="border-b border-slate-800/50 hover:bg-slate-800/30"
                    >
                      <td className="py-1.5 text-slate-200">{t.date}</td>
                      <td className="py-1.5">
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-sans font-semibold ${
                            t.tranche === "PRIMARY_1030"
                              ? "bg-violet-500/20 text-violet-200"
                              : "bg-emerald-500/20 text-emerald-200"
                          }`}
                        >
                          {t.tranche === "PRIMARY_1030" ? "10:30 Primary" : "14:45 Bonus"}
                        </span>
                      </td>
                      <td className="py-1.5 text-slate-400 font-sans text-[11px]">
                        {t.is_quarter_end ? "Quarter-End" : "Non-QE"}
                      </td>
                      <td className="py-1.5 text-slate-200">
                        {t.put_strike}P / {t.call_strike}C
                      </td>
                      <td
                        className={`py-1.5 text-right ${
                          t.net_gex_0dte_b === null || t.net_gex_0dte_b === undefined
                            ? "text-slate-500"
                            : t.net_gex_0dte_b > 0
                              ? "text-emerald-300"
                              : "text-rose-300"
                        }`}
                      >
                        {t.net_gex_0dte_b !== null && t.net_gex_0dte_b !== undefined
                          ? `${t.net_gex_0dte_b >= 0 ? "+" : ""}${t.net_gex_0dte_b.toFixed(1)}B`
                          : "--"}
                      </td>
                      <td className="py-1.5 text-right text-amber-300">{fmtDollar(t.debit_natural)}</td>
                      <td className="py-1.5 text-right text-slate-200">{fmtDollar(t.exit_value_natural)}</td>
                      <td className="py-1.5 pl-3 text-slate-300">
                        {t.exit_reason} ({t.exit_time_cst})
                      </td>
                      <td className="py-1.5 text-right text-slate-400">+{t.mfe_pct.toFixed(0)}%</td>
                      <td
                        className={`py-1.5 text-right font-semibold ${
                          t.is_win ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {fmtDollar(t.natural_pnl, true)}
                      </td>
                      <td
                        className={`py-1.5 text-right ${
                          t.is_win ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {t.roi_natural_pct >= 0 ? "+" : ""}
                        {t.roi_natural_pct.toFixed(1)}%
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
