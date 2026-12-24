"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  Database,
  Download,
  History,
  Layers,
  LineChart,
  Loader2,
  Play,
} from "lucide-react";
import { TradingDatePicker } from "@/components/TradingDatePicker";
import { formatCstClock, formatCstFullDateTime, getTodayCstDate } from "@/lib/timezone";
import type {
  IronCondorBacktestResponse,
  IronCondorExitMode,
  IronCondorRegimeFilter,
  IronCondorTrancheMode,
  LiveAlertRecord,
  LiveAlertsHistoryDatesResponse,
  LiveAlertsHistoryResponse,
  LiveAlertsSummary,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtDollar(v: number): string {
  const sign = v >= 0 ? "+" : "-";
  return `${sign}$${Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 0 })}`;
}

function csvCell(val: string | number): string {
  const s = String(val);
  if (s.includes(",") || s.includes('"') || s.includes("\n")) {
    return `"${s.replaceAll('"', '""')}"`;
  }
  return s;
}

function computeIcSummary(alerts: LiveAlertRecord[]): LiveAlertsSummary {
  const openCount = alerts.filter((a) => a.status === "OPEN").length;
  const closed = alerts.filter((a) => a.status === "CLOSED" && a.profit_loss !== null);
  const wins = closed.filter((a) => (a.profit_loss ?? 0) > 0).length;
  const losses = closed.length - wins;
  const netPnl = Number(closed.reduce((acc, a) => acc + (a.profit_loss ?? 0), 0).toFixed(2));
  const winRate = closed.length > 0 ? Number(((wins / closed.length) * 100).toFixed(1)) : 0;
  return {
    total_alerts: alerts.length,
    open_alerts: openCount,
    closed_alerts: closed.length,
    wins,
    losses,
    win_rate_pct: winRate,
    net_pnl: netPnl,
    net_pnl_contract: Number((netPnl * 100).toFixed(2)),
  };
}

export default function HistoricalIronCondorPage() {
  const [activeTab, setActiveTab] = useState<"BACKTEST" | "ARCHIVE">("BACKTEST");

  // --- Backtest Tab State ---
  const [ticker, setTicker] = useState<string>("SPX");
  const [startDate, setStartDate] = useState<string>("2026-01-01");
  const [endDate, setEndDate] = useState<string>("");
  const [trancheMode, setTrancheMode] = useState<IronCondorTrancheMode>("BOTH");
  const [wingWidth, setWingWidth] = useState<number>(10);
  const [exitMode, setExitMode] = useState<IronCondorExitMode>("HOLD_TO_CLOSE");
  const [regimeFilter, setRegimeFilter] = useState<IronCondorRegimeFilter>("ALL");
  const [skipFomc, setSkipFomc] = useState<boolean>(true);
  const [skipThursday, setSkipThursday] = useState<boolean>(true);
  const [skipMonthEnd, setSkipMonthEnd] = useState<boolean>(true);
  const [skipNfpMorning, setSkipNfpMorning] = useState<boolean>(true);
  const [maxMorningEffRatio, setMaxMorningEffRatio] = useState<number>(0.28);
  const [minShortDistPct, setMinShortDistPct] = useState<number>(0.40);
  const [afternoonSkipMorningBreach, setAfternoonSkipMorningBreach] = useState<boolean>(true);
  const [afternoonMaxVixChg, setAfternoonMaxVixChg] = useState<number>(1.0);
  const [enforceKillSwitch, setEnforceKillSwitch] = useState<boolean>(true);
  const [btLoading, setBtLoading] = useState<boolean>(false);
  const [btError, setBtError] = useState<string | null>(null);
  const [btData, setBtData] = useState<IronCondorBacktestResponse | null>(null);
  const [blotterFilter, setBlotterFilter] = useState<"ALL" | "WIN" | "LOSS">("ALL");

  // --- Archive Tab State ---
  const maxDate = useMemo(() => getTodayCstDate(), []);
  const [archTicker, setArchTicker] = useState<string>("SPX");
  const [archDate, setArchDate] = useState<string>(maxDate);
  const [archAvailDates, setArchAvailDates] = useState<string[]>([]);
  const [archLoading, setArchLoading] = useState<boolean>(false);
  const [archError, setArchError] = useState<string | null>(null);
  const [archAlerts, setArchAlerts] = useState<LiveAlertRecord[]>([]);
  const [archHasRun, setArchHasRun] = useState<boolean>(false);

  const runBacktest = useCallback(
    async (overrides?: {
      regimeFilter?: IronCondorRegimeFilter;
      exitMode?: IronCondorExitMode;
      skipFomc?: boolean;
      skipThursday?: boolean;
      skipMonthEnd?: boolean;
      skipNfpMorning?: boolean;
      maxMorningEffRatio?: number;
      minShortDistPct?: number;
      afternoonSkipMorningBreach?: boolean;
      afternoonMaxVixChg?: number;
    }) => {
      setBtLoading(true);
      setBtError(null);
      try {
        const res = await fetch(`${API_BASE}/api/iron-condor/backtest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ticker,
            start_date: startDate || null,
            end_date: endDate || null,
            tranche_mode: trancheMode,
            wing_width: wingWidth,
            exit_mode: overrides?.exitMode ?? exitMode,
            regime_filter: overrides?.regimeFilter ?? regimeFilter,
            skip_fomc: overrides?.skipFomc ?? skipFomc,
            skip_thursday: overrides?.skipThursday ?? skipThursday,
            skip_month_end: overrides?.skipMonthEnd ?? skipMonthEnd,
            skip_nfp_morning: overrides?.skipNfpMorning ?? skipNfpMorning,
            max_morning_eff_ratio: overrides?.maxMorningEffRatio ?? maxMorningEffRatio,
            min_short_dist_pct: overrides?.minShortDistPct ?? minShortDistPct,
            afternoon_skip_morning_breach:
              overrides?.afternoonSkipMorningBreach ?? afternoonSkipMorningBreach,
            afternoon_max_vix_chg: overrides?.afternoonMaxVixChg ?? afternoonMaxVixChg,
            enforce_kill_switch: enforceKillSwitch,
          }),
        });
        if (!res.ok) {
          const body = await res.json().catch(() => ({}));
          throw new Error(body.detail || `HTTP ${res.status}`);
        }
        const data: IronCondorBacktestResponse = await res.json();
        setBtData(data);
        if (!endDate && data.available_end_date) setEndDate(data.available_end_date);
      } catch (err) {
        setBtError(err instanceof Error ? err.message : "Failed to run Iron Condor backtest");
      } finally {
        setBtLoading(false);
      }
    },
    [
      ticker,
      startDate,
      endDate,
      trancheMode,
      wingWidth,
      exitMode,
      regimeFilter,
      skipFomc,
      skipThursday,
      skipMonthEnd,
      skipNfpMorning,
      maxMorningEffRatio,
      minShortDistPct,
      afternoonSkipMorningBreach,
      afternoonMaxVixChg,
      enforceKillSwitch,
    ]
  );

  const applyPreset = (preset: "G3" | "G4" | "BASELINE") => {
    if (preset === "G3") {
      setRegimeFilter("ALL");
      setExitMode("HOLD_TO_CLOSE");
      setSkipFomc(true);
      setSkipThursday(true);
      setSkipMonthEnd(true);
      setSkipNfpMorning(true);
      setMaxMorningEffRatio(0.28);
      setMinShortDistPct(0.40);
      setAfternoonSkipMorningBreach(true);
      setAfternoonMaxVixChg(1.0);
      void runBacktest({
        regimeFilter: "ALL",
        exitMode: "HOLD_TO_CLOSE",
        skipFomc: true,
        skipThursday: true,
        skipMonthEnd: true,
        skipNfpMorning: true,
        maxMorningEffRatio: 0.28,
        minShortDistPct: 0.40,
        afternoonSkipMorningBreach: true,
        afternoonMaxVixChg: 1.0,
      });
    } else if (preset === "G4") {
      setRegimeFilter("CONTANGO");
      setExitMode("HOLD_TO_CLOSE");
      setSkipFomc(true);
      setSkipThursday(true);
      setSkipMonthEnd(true);
      setSkipNfpMorning(true);
      setMaxMorningEffRatio(0.28);
      setMinShortDistPct(0.40);
      setAfternoonSkipMorningBreach(true);
      setAfternoonMaxVixChg(1.0);
      void runBacktest({
        regimeFilter: "CONTANGO",
        exitMode: "HOLD_TO_CLOSE",
        skipFomc: true,
        skipThursday: true,
        skipMonthEnd: true,
        skipNfpMorning: true,
        maxMorningEffRatio: 0.28,
        minShortDistPct: 0.40,
        afternoonSkipMorningBreach: true,
        afternoonMaxVixChg: 1.0,
      });
    } else {
      setRegimeFilter("ALL");
      setExitMode("HOLD_TO_CLOSE");
      setSkipFomc(true);
      setSkipThursday(false);
      setSkipMonthEnd(false);
      setSkipNfpMorning(false);
      setMaxMorningEffRatio(0.0);
      setMinShortDistPct(0.0);
      setAfternoonSkipMorningBreach(false);
      setAfternoonMaxVixChg(0.0);
      void runBacktest({
        regimeFilter: "ALL",
        exitMode: "HOLD_TO_CLOSE",
        skipFomc: true,
        skipThursday: false,
        skipMonthEnd: false,
        skipNfpMorning: false,
        maxMorningEffRatio: 0.0,
        minShortDistPct: 0.0,
        afternoonSkipMorningBreach: false,
        afternoonMaxVixChg: 0.0,
      });
    }
  };

  useEffect(() => {
    void runBacktest();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    let active = true;
    const loadDates = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/live-alerts/history/dates`, { cache: "no-store" });
        if (!res.ok) return;
        const data: LiveAlertsHistoryDatesResponse = await res.json();
        if (!active) return;
        if (Array.isArray(data.available_dates)) setArchAvailDates(data.available_dates);
        if (data.latest_date) setArchDate(data.latest_date);
      } catch {
        // Ignore
      }
    };
    void loadDates();
    return () => {
      active = false;
    };
  }, []);

  const loadArchive = async () => {
    setArchLoading(true);
    setArchError(null);
    try {
      const params = new URLSearchParams({ date: archDate, ticker: archTicker });
      const res = await fetch(`${API_BASE}/api/live-alerts/history?${params.toString()}`, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data: LiveAlertsHistoryResponse = await res.json();
      setArchAlerts(data.alerts.filter((a) => a.strategy === "IRON_CONDOR"));
      setArchHasRun(true);
    } catch (err) {
      setArchError(err instanceof Error ? err.message : "Failed to load archived Iron Condor alerts");
    } finally {
      setArchLoading(false);
    }
  };

  const archSummary = useMemo(() => computeIcSummary(archAlerts), [archAlerts]);

  const exportBacktestCsv = () => {
    if (!btData || btData.trades.length === 0) return;
    const headers = [
      "Date",
      "Tranche",
      "Entry CST",
      "Exit CST",
      "Exit Reason",
      "Spot Entry",
      "Settle Spot",
      "Put Long",
      "Put Short",
      "Call Short",
      "Call Long",
      "Credit Lim",
      "Credit Nat",
      "Limit P&L",
      "Natural P&L",
    ];
    const rows = btData.trades.map((t) => [
      t.date,
      t.tranche,
      t.entry_time_cst,
      t.exit_time_cst,
      t.exit_reason,
      t.spot_entry.toFixed(2),
      t.settle_spot.toFixed(2),
      t.put_long_strike,
      t.put_short_strike,
      t.call_short_strike,
      t.call_long_strike,
      t.credit_limit.toFixed(2),
      t.credit_natural.toFixed(2),
      t.limit_pnl.toFixed(2),
      t.natural_pnl.toFixed(2),
    ]);
    const csv = [headers.map(csvCell).join(","), ...rows.map((r) => r.map(csvCell).join(","))].join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `iron-condor-backtest-${btData.start_date}-to-${btData.end_date}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  };

  // Equity curve SVG geometry
  const eqSvg = useMemo(() => {
    const pts = btData?.equity_curve ?? [];
    if (pts.length < 2) return null;
    const w = 900;
    const h = 180;
    const pad = 16;
    const vals = pts.flatMap((p) => [p.cumulative_limit_pnl, p.cumulative_natural_pnl, 0]);
    const minV = Math.min(...vals);
    const maxV = Math.max(...vals);
    const span = Math.max(1, maxV - minV);
    const toX = (i: number) => pad + (i / (pts.length - 1)) * (w - pad * 2);
    const toY = (v: number) => h - pad - ((v - minV) / span) * (h - pad * 2);
    const limPath = pts.map((p, i) => `${i === 0 ? "M" : "L"}${toX(i).toFixed(1)},${toY(p.cumulative_limit_pnl).toFixed(1)}`).join(" ");
    const natPath = pts.map((p, i) => `${i === 0 ? "M" : "L"}${toX(i).toFixed(1)},${toY(p.cumulative_natural_pnl).toFixed(1)}`).join(" ");
    const zeroY = toY(0);
    return { w, h, limPath, natPath, zeroY };
  }, [btData]);

  const blotterCounts = useMemo(() => {
    const all = btData?.trades ?? [];
    const wins = all.filter((t) => t.is_win).length;
    return { all: all.length, win: wins, loss: all.length - wins };
  }, [btData]);

  const filteredBlotterTrades = useMemo(() => {
    const all = btData?.trades ?? [];
    if (blotterFilter === "WIN") return all.filter((t) => t.is_win);
    if (blotterFilter === "LOSS") return all.filter((t) => !t.is_win);
    return all.slice(0, 200);
  }, [btData, blotterFilter]);

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 p-4 md:p-6 space-y-5">
      {/* Header + Tabs */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 flex flex-col md:flex-row md:items-center md:justify-between gap-4">
        <div>
          <div className="flex items-center gap-2.5">
            <History className="w-5 h-5 text-indigo-400" />
            <h1 className="text-xl font-bold tracking-tight text-white">Historical Iron Condor</h1>
          </div>
          <p className="text-xs text-slate-400 mt-1">
            Multi-year 0DTE Iron Condor backtest (Morning 09:45 vs Afternoon 12:45 CST) + archived SQLite live Iron Condor blotter.
          </p>
        </div>

        <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-1 self-start">
          <button
            type="button"
            onClick={() => setActiveTab("BACKTEST")}
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-semibold transition ${
              activeTab === "BACKTEST"
                ? "bg-indigo-500/25 text-indigo-200 border border-indigo-500/40"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            <LineChart className="w-3.5 h-3.5" />
            Multi-Year Backtest
          </button>
          <button
            type="button"
            onClick={() => setActiveTab("ARCHIVE")}
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-semibold transition ${
              activeTab === "ARCHIVE"
                ? "bg-indigo-500/25 text-indigo-200 border border-indigo-500/40"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            <Database className="w-3.5 h-3.5" />
            Live SQLite Archive
          </button>
        </div>
      </div>

      {/* $10k+ Capital Requirement Warning Banner */}
      <div className="rounded-xl border border-amber-500/40 bg-amber-950/30 p-3.5 flex items-start gap-3">
        <AlertCircle className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
        <div className="space-y-1 text-xs">
          <div className="font-bold text-amber-200">
            $10,000+ Capital Required — Do Not Trade Live on a $3,000 Account
          </div>
          <p className="text-amber-100/80 leading-relaxed">
            5-year audit: Dual-tranche IC carries <span className="font-mono font-semibold text-amber-200">-2.48</span> negative skew (<span className="font-mono">-$1,820</span> worst day · <span className="font-mono">-$5,802</span> max DD) and <span className="font-mono font-semibold text-rose-300">32.55%</span> 1Y Natural lockout on $3,000 vs <span className="font-mono font-semibold text-emerald-300">0.26%</span> on $10,000+. Protected by Rolling 10-Trade Edge-Decay Kill Switch (&lt; -$2,000 Nat or &lt; 60% WR).
          </p>
        </div>
      </div>

      {activeTab === "BACKTEST" ? (
        <>
          {/* Backtest Controls */}
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-3">
            {/* One-Click Presets */}
            <div className="flex flex-wrap items-center gap-2 pb-2 border-b border-slate-800/80">
              <span className="text-[11px] uppercase tracking-wider text-slate-400 font-semibold mr-1">
                Presets:
              </span>
              <button
                type="button"
                onClick={() => applyPreset("G3")}
                className={`rounded-md border px-2.5 py-1 text-xs font-semibold transition ${
                  skipThursday &&
                  skipMonthEnd &&
                  skipNfpMorning &&
                  maxMorningEffRatio === 0.28 &&
                  minShortDistPct === 0.4 &&
                  afternoonSkipMorningBreach &&
                  afternoonMaxVixChg === 1.0 &&
                  regimeFilter === "ALL"
                    ? "border-indigo-500/50 bg-indigo-500/20 text-indigo-200"
                    : "border-slate-700 bg-slate-950 text-slate-300 hover:text-white"
                }`}
              >
                G3+ Default (7 Guards · 5/5 Lim &amp; Nat)
              </button>
              <button
                type="button"
                onClick={() => applyPreset("G4")}
                className={`rounded-md border px-2.5 py-1 text-xs font-semibold transition ${
                  skipThursday &&
                  skipMonthEnd &&
                  skipNfpMorning &&
                  maxMorningEffRatio === 0.28 &&
                  minShortDistPct === 0.4 &&
                  afternoonSkipMorningBreach &&
                  afternoonMaxVixChg === 1.0 &&
                  regimeFilter === "CONTANGO"
                    ? "border-emerald-500/50 bg-emerald-500/20 text-emerald-200"
                    : "border-slate-700 bg-slate-950 text-slate-300 hover:text-white"
                }`}
              >
                G4+ Contango (Low DD)
              </button>
              <label className="ml-auto inline-flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={enforceKillSwitch}
                  onChange={(e) => setEnforceKillSwitch(e.target.checked)}
                  className="rounded border-slate-600 bg-slate-950 text-emerald-500 focus:ring-emerald-500"
                />
                <span>Enforce 10t Kill Switch (&lt; -$2k Nat / &lt; 60% WR)</span>
                {btData?.kill_switch && (
                  <span
                    className={`ml-1 rounded-full border px-2 py-0.5 text-[10px] font-bold ${
                      btData.kill_switch.status === "STAND_DOWN"
                        ? "border-rose-500/50 bg-rose-500/20 text-rose-200"
                        : "border-emerald-500/40 bg-emerald-500/20 text-emerald-200"
                    }`}
                  >
                    {btData.kill_switch.status}
                    {(btData.summary.kill_switch_skipped ?? 0) > 0
                      ? ` · ${btData.summary.kill_switch_skipped} skipped`
                      : ""}
                  </span>
                )}
              </label>
              <button
                type="button"
                onClick={() => applyPreset("BASELINE")}
                className={`rounded-md border px-2.5 py-1 text-xs font-semibold transition ${
                  !skipThursday &&
                  !skipMonthEnd &&
                  !skipNfpMorning &&
                  maxMorningEffRatio === 0 &&
                  minShortDistPct === 0 &&
                  !afternoonSkipMorningBreach &&
                  afternoonMaxVixChg === 0
                    ? "border-amber-500/50 bg-amber-500/20 text-amber-200"
                    : "border-slate-700 bg-slate-950 text-slate-300 hover:text-white"
                }`}
              >
                Baseline (Unfiltered)
              </button>
            </div>

            <div className="flex flex-wrap items-end gap-3">
            <div>
              <label className="block text-[10px] uppercase text-slate-400 mb-1">Ticker</label>
              <input
                type="text"
                value={ticker}
                onChange={(e) => setTicker(e.target.value.toUpperCase())}
                className="w-20 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-white"
              />
            </div>
            <div>
              <label className="block text-[10px] uppercase text-slate-400 mb-1">Start Date</label>
              <input
                type="date"
                value={startDate}
                onChange={(e) => setStartDate(e.target.value)}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-white"
              />
            </div>
            <div>
              <label className="block text-[10px] uppercase text-slate-400 mb-1">End Date</label>
              <input
                type="date"
                value={endDate}
                onChange={(e) => setEndDate(e.target.value)}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-white"
              />
            </div>
            <div>
              <label className="block text-[10px] uppercase text-slate-400 mb-1">Tranche</label>
              <select
                value={trancheMode}
                onChange={(e) => setTrancheMode(e.target.value as IronCondorTrancheMode)}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
              >
                <option value="BOTH">Both (09:45 + 12:45)</option>
                <option value="MORNING">Morning 09:45 Only</option>
                <option value="AFTERNOON">Afternoon 12:45 Only</option>
              </select>
            </div>
            <div>
              <label className="block text-[10px] uppercase text-slate-400 mb-1">Wing Width</label>
              <select
                value={wingWidth}
                onChange={(e) => setWingWidth(Number(e.target.value))}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-white"
              >
                {[5, 10, 15, 20].map((w) => (
                  <option key={w} value={w}>
                    {w}-Wide
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[10px] uppercase text-slate-400 mb-1">Exit Rule</label>
              <select
                value={exitMode}
                onChange={(e) => setExitMode(e.target.value as IronCondorExitMode)}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
              >
                <option value="HOLD_TO_CLOSE">Hold to 15:00 Cash Settle</option>
                <option value="SPOT_TOUCH_TESTED">Spot-Touch (Tested Side Only)</option>
                <option value="TP50_SL2X">50% TP / 2x Credit SL</option>
              </select>
            </div>
            <div>
              <label className="block text-[10px] uppercase text-slate-400 mb-1">Regime Gate</label>
              <select
                value={regimeFilter}
                onChange={(e) => setRegimeFilter(e.target.value as IronCondorRegimeFilter)}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
              >
                <option value="ALL">All Days</option>
                <option value="POS_GEX">POS_GEX Only</option>
                <option value="CONTANGO">VIX1D &lt; VIX Contango</option>
              </select>
            </div>
            <div>
              <label className="block text-[10px] uppercase text-slate-400 mb-1">Max EffR</label>
              <input
                type="number"
                step="0.02"
                min="0"
                max="1"
                value={maxMorningEffRatio}
                onChange={(e) => setMaxMorningEffRatio(Number(e.target.value))}
                title="Max 08:30-09:45 CST Kaufman Efficiency Ratio (0 = disabled)"
                className="w-20 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs font-mono text-white"
              />
            </div>
            <div>
              <label className="block text-[10px] uppercase text-slate-400 mb-1">Min Cushion %</label>
              <input
                type="number"
                step="0.05"
                min="0"
                max="2"
                value={minShortDistPct}
                onChange={(e) => setMinShortDistPct(Number(e.target.value))}
                title="Minimum % OTM distance to nearest short strike on Morning IC (0 = disabled)"
                className="w-20 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs font-mono text-white"
              />
            </div>
            <div>
              <label className="block text-[10px] uppercase text-slate-400 mb-1">Aft Max ΔVIX</label>
              <input
                type="number"
                step="0.25"
                min="0"
                max="10"
                value={afternoonMaxVixChg}
                onChange={(e) => setAfternoonMaxVixChg(Number(e.target.value))}
                title="Max intraday 30-day VIX increase (12:45 - 08:30 CST) allowed for Afternoon IC (0 = disabled)"
                className="w-20 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs font-mono text-white"
              />
            </div>
            <label className="inline-flex items-center gap-1.5 text-xs text-slate-300 pb-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={skipFomc}
                onChange={(e) => setSkipFomc(e.target.checked)}
                className="rounded border-slate-600 bg-slate-900"
              />
              Skip FOMC
            </label>
            <label className="inline-flex items-center gap-1.5 text-xs text-slate-300 pb-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={skipThursday}
                onChange={(e) => setSkipThursday(e.target.checked)}
                className="rounded border-slate-600 bg-slate-900"
              />
              Skip Thu
            </label>
            <label className="inline-flex items-center gap-1.5 text-xs text-slate-300 pb-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={skipMonthEnd}
                onChange={(e) => setSkipMonthEnd(e.target.checked)}
                className="rounded border-slate-600 bg-slate-900"
              />
              Skip Month-End
            </label>
            <label
              className="inline-flex items-center gap-1.5 text-xs text-slate-300 pb-1.5 cursor-pointer"
              title="Skip Morning 09:45 IC on 1st Friday of month (US NFP employment release)"
            >
              <input
                type="checkbox"
                checked={skipNfpMorning}
                onChange={(e) => setSkipNfpMorning(e.target.checked)}
                className="rounded border-slate-600 bg-slate-900"
              />
              Skip NFP (1st Fri)
            </label>
            <label
              className="inline-flex items-center gap-1.5 text-xs text-slate-300 pb-1.5 cursor-pointer"
              title="Skip Afternoon 12:45 IC if spot has already breached Morning 09:45 10–15Δ short strike"
            >
              <input
                type="checkbox"
                checked={afternoonSkipMorningBreach}
                onChange={(e) => setAfternoonSkipMorningBreach(e.target.checked)}
                className="rounded border-slate-600 bg-slate-900"
              />
              Aft No Morn Breach
            </label>

            <button
              type="button"
              onClick={() => void runBacktest()}
              disabled={btLoading}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-3.5 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
            >
              {btLoading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Play className="w-3.5 h-3.5" />}
              Run Backtest
            </button>

            <button
              type="button"
              onClick={exportBacktestCsv}
              disabled={!btData || btData.trades.length === 0}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-700 disabled:opacity-40"
            >
              <Download className="w-3.5 h-3.5" />
              CSV
            </button>
            </div>
          </div>

          {btError && (
            <div className="flex items-center gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              <AlertCircle className="w-4 h-4 shrink-0" />
              <span>{btError}</span>
            </div>
          )}

          {btData && (
            <>
              {/* KPI Strip */}
              <div className="grid grid-cols-2 md:grid-cols-6 gap-3">
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                  <div className="text-[10px] text-slate-400 uppercase">Trades / Days</div>
                  <div className="text-lg font-bold font-mono text-white mt-0.5">
                    {btData.summary.total_trades}{" "}
                    <span className="text-xs text-slate-500">/ {btData.summary.total_days_scanned}d</span>
                  </div>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                  <div className="text-[10px] text-slate-400 uppercase">Win Rate</div>
                  <div className="text-lg font-bold font-mono text-emerald-300 mt-0.5">
                    {btData.summary.win_rate_pct.toFixed(1)}%
                  </div>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                  <div className="text-[10px] text-slate-400 uppercase">Net P&amp;L (Limit)</div>
                  <div
                    className={`text-lg font-bold font-mono mt-0.5 ${
                      btData.summary.total_limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                    }`}
                  >
                    {fmtDollar(btData.summary.total_limit_pnl)}
                  </div>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                  <div className="text-[10px] text-slate-400 uppercase">Net P&amp;L (Natural)</div>
                  <div
                    className={`text-lg font-bold font-mono mt-0.5 ${
                      btData.summary.total_natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                    }`}
                  >
                    {fmtDollar(btData.summary.total_natural_pnl)}
                  </div>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                  <div className="text-[10px] text-slate-400 uppercase">Profit Factor / t</div>
                  <div className="text-lg font-bold font-mono text-sky-300 mt-0.5">
                    {btData.summary.profit_factor.toFixed(2)}{" "}
                    <span className="text-xs text-slate-400">({btData.summary.t_stat >= 0 ? "+" : ""}{btData.summary.t_stat.toFixed(2)})</span>
                  </div>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                  <div className="text-[10px] text-slate-400 uppercase">Max Drawdown</div>
                  <div className="text-lg font-bold font-mono text-rose-300 mt-0.5">
                    -${btData.summary.max_drawdown.toLocaleString("en-US", { maximumFractionDigits: 0 })}
                  </div>
                </div>
              </div>

              {/* Morning vs Afternoon Comparison */}
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {[
                  { title: "Morning Tranche (09:45 CST · 10–15Δ)", st: btData.summary.morning },
                  { title: "Afternoon Tranche (12:45 CST · 12–18Δ)", st: btData.summary.afternoon },
                ].map((card) => (
                  <div key={card.title} className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
                    <div className="text-xs font-semibold text-indigo-300 mb-2">{card.title}</div>
                    <div className="grid grid-cols-4 gap-2 text-xs font-mono">
                      <div>
                        <span className="text-[10px] text-slate-400 block">Trades / WR</span>
                        <span className="text-white font-semibold">
                          {card.st.trades} ({card.st.win_rate_pct.toFixed(1)}%)
                        </span>
                      </div>
                      <div>
                        <span className="text-[10px] text-slate-400 block">Limit P&amp;L</span>
                        <span className={card.st.limit_pnl >= 0 ? "text-emerald-300 font-semibold" : "text-rose-300 font-semibold"}>
                          {fmtDollar(card.st.limit_pnl)}
                        </span>
                      </div>
                      <div>
                        <span className="text-[10px] text-slate-400 block">Natural P&amp;L</span>
                        <span className={card.st.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}>
                          {fmtDollar(card.st.natural_pnl)}
                        </span>
                      </div>
                      <div>
                        <span className="text-[10px] text-slate-400 block">PF / Avg Cr</span>
                        <span className="text-slate-200">
                          {card.st.profit_factor.toFixed(2)} / ${card.st.avg_credit_limit.toFixed(2)}
                        </span>
                      </div>
                    </div>
                  </div>
                ))}
              </div>

              {/* Equity Curve */}
              {eqSvg && (
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
                  <div className="flex items-center justify-between mb-2">
                    <span className="text-xs font-semibold text-white">Cumulative P&amp;L Curve (1 Contract)</span>
                    <div className="flex items-center gap-4 text-[11px]">
                      <span className="text-indigo-300">● Limit Fill</span>
                      <span className="text-slate-400">● Natural Fill</span>
                    </div>
                  </div>
                  <svg viewBox={`0 0 ${eqSvg.w} ${eqSvg.h}`} className="w-full h-44">
                    <line
                      x1="16"
                      x2={eqSvg.w - 16}
                      y1={eqSvg.zeroY}
                      y2={eqSvg.zeroY}
                      stroke="#334155"
                      strokeDasharray="4 4"
                    />
                    <path d={eqSvg.natPath} fill="none" stroke="#64748b" strokeWidth="1.5" />
                    <path d={eqSvg.limPath} fill="none" stroke="#818cf8" strokeWidth="2.2" />
                  </svg>
                </div>
              )}

              {/* Yearly Breakdown */}
              {btData.yearly.length > 0 && (
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 overflow-hidden">
                  <div className="px-4 py-2.5 border-b border-slate-800 text-xs font-semibold text-white">
                    Yearly Performance ({btData.summary.green_years}/{btData.summary.total_years} Green Years)
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full text-xs text-left font-mono">
                      <thead className="bg-slate-950/70 text-[10px] uppercase text-slate-400">
                        <tr>
                          <th className="px-3 py-2">Year</th>
                          <th className="px-3 py-2 text-right">Trades</th>
                          <th className="px-3 py-2 text-right">Win Rate</th>
                          <th className="px-3 py-2 text-right">Limit P&amp;L</th>
                          <th className="px-3 py-2 text-right">Natural P&amp;L</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-800/70">
                        {btData.yearly.map((y) => (
                          <tr key={y.period}>
                            <td className="px-3 py-2 text-white font-semibold">{y.period}</td>
                            <td className="px-3 py-2 text-right">{y.trades}</td>
                            <td className="px-3 py-2 text-right text-emerald-300">
                              {y.trades > 0 ? ((y.wins / y.trades) * 100).toFixed(1) : "0.0"}%
                            </td>
                            <td className={`px-3 py-2 text-right font-semibold ${y.limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                              {fmtDollar(y.limit_pnl)}
                            </td>
                            <td className={`px-3 py-2 text-right ${y.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                              {fmtDollar(y.natural_pnl)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {/* Settled Trade Blotter */}
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 overflow-hidden">
                <div className="px-4 py-2.5 border-b border-slate-800 flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-3">
                    <span className="text-xs font-semibold text-white">Settled Iron Condor Blotter</span>
                    <div
                      role="group"
                      aria-label="Blotter Result Filter"
                      className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-[11px] font-mono"
                    >
                      {(
                        [
                          {
                            value: "ALL" as const,
                            label: `ALL (${blotterCounts.all})`,
                            activeCls: "bg-indigo-500/25 text-indigo-200 border-indigo-500/40",
                          },
                          {
                            value: "WIN" as const,
                            label: `WIN (${blotterCounts.win})`,
                            activeCls: "bg-emerald-500/20 text-emerald-300 border-emerald-500/40",
                          },
                          {
                            value: "LOSS" as const,
                            label: `LOSS (${blotterCounts.loss})`,
                            activeCls: "bg-rose-500/20 text-rose-300 border-rose-500/40",
                          },
                        ]
                      ).map((opt) => (
                        <button
                          key={opt.value}
                          type="button"
                          aria-pressed={blotterFilter === opt.value}
                          onClick={() => setBlotterFilter(opt.value)}
                          className={`px-2.5 py-0.5 rounded-md border font-semibold transition ${
                            blotterFilter === opt.value
                              ? opt.activeCls
                              : "border-transparent text-slate-400 hover:text-slate-200"
                          }`}
                        >
                          {opt.label}
                        </button>
                      ))}
                    </div>
                  </div>
                  <span className="text-xs text-slate-400">
                    {blotterFilter === "ALL"
                      ? `Showing latest ${filteredBlotterTrades.length} of ${blotterCounts.all}`
                      : `Showing all ${filteredBlotterTrades.length} ${blotterFilter.toLowerCase()} trade(s)`}
                  </span>
                </div>
                <div className="overflow-x-auto max-h-[420px]">
                  <table className="w-full text-xs text-left font-mono">
                    <thead className="bg-slate-950/90 text-[10px] uppercase text-slate-400 sticky top-0">
                      <tr>
                        <th className="px-3 py-2">Date</th>
                        <th className="px-3 py-2">Tranche</th>
                        <th className="px-3 py-2">4-Leg Structure</th>
                        <th className="px-3 py-2 text-right">Spot → Settle</th>
                        <th className="px-3 py-2 text-right">Cr (Lim)</th>
                        <th className="px-3 py-2">Exit</th>
                        <th className="px-3 py-2 text-right">Limit P&amp;L</th>
                        <th className="px-3 py-2 text-right">Nat P&amp;L</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/70">
                      {filteredBlotterTrades.length === 0 ? (
                        <tr>
                          <td colSpan={8} className="px-3 py-6 text-center text-slate-400 font-sans">
                            No {blotterFilter.toLowerCase()} trades in this backtest window.
                          </td>
                        </tr>
                      ) : (
                        filteredBlotterTrades.map((t, idx) => (
                        <tr key={`${t.date}-${t.tranche}-${idx}`} className="hover:bg-slate-800/30">
                          <td className="px-3 py-2 text-slate-300 whitespace-nowrap">{t.date}</td>
                          <td className="px-3 py-2">
                            <span
                              className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                                t.tranche === "MORNING"
                                  ? "border-sky-500/40 bg-sky-500/15 text-sky-300"
                                  : "border-indigo-500/40 bg-indigo-500/15 text-indigo-300"
                              }`}
                            >
                              {t.tranche === "MORNING" ? "09:45 AM" : "12:45 PM"}
                            </span>
                          </td>
                          <td className="px-3 py-2 text-white whitespace-nowrap">
                            {t.put_short_strike}/{t.put_long_strike}P · {t.call_short_strike}/{t.call_long_strike}C
                          </td>
                          <td className="px-3 py-2 text-right text-slate-300 whitespace-nowrap">
                            {t.spot_entry.toFixed(0)} → {t.settle_spot.toFixed(0)}
                          </td>
                          <td className="px-3 py-2 text-right text-indigo-300">${t.credit_limit.toFixed(2)}</td>
                          <td className="px-3 py-2 text-slate-400">{t.exit_reason}</td>
                          <td className={`px-3 py-2 text-right font-semibold ${t.limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                            {fmtDollar(t.limit_pnl)}
                          </td>
                          <td className={`px-3 py-2 text-right ${t.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                            {fmtDollar(t.natural_pnl)}
                          </td>
                        </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </>
          )}
        </>
      ) : (
        /* SQLite Live Archive Tab */
        <div className="space-y-4">
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 flex flex-wrap items-end gap-3">
            <div>
              <label className="block text-[10px] uppercase text-slate-400 mb-1">Ticker</label>
              <input
                type="text"
                value={archTicker}
                onChange={(e) => setArchTicker(e.target.value.toUpperCase())}
                className="w-24 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-white"
              />
            </div>
            <div>
              <label className="block text-[10px] uppercase text-slate-400 mb-1">Archived Date</label>
              <TradingDatePicker
                value={archDate}
                onChange={setArchDate}
                maxDate={maxDate}
              />
            </div>
            <button
              type="button"
              onClick={() => void loadArchive()}
              disabled={archLoading}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-3.5 py-1.5 text-xs font-semibold text-white"
            >
              {archLoading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Play className="w-3.5 h-3.5" />}
              Load Archived IC Alerts
            </button>
          </div>

          {archError && (
            <div className="flex items-center gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              <AlertCircle className="w-4 h-4 shrink-0" />
              <span>{archError}</span>
            </div>
          )}

          {archHasRun && (
            <>
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                  <div className="text-[10px] text-slate-400 uppercase">Archived ICs</div>
                  <div className="text-xl font-bold font-mono text-white mt-0.5">{archSummary.total_alerts}</div>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                  <div className="text-[10px] text-slate-400 uppercase">Win Rate</div>
                  <div className="text-xl font-bold font-mono text-emerald-300 mt-0.5">
                    {archSummary.win_rate_pct.toFixed(1)}%
                  </div>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                  <div className="text-[10px] text-slate-400 uppercase">Wins / Losses</div>
                  <div className="text-xl font-bold font-mono text-white mt-0.5">
                    {archSummary.wins} / {archSummary.losses}
                  </div>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                  <div className="text-[10px] text-slate-400 uppercase">Realized P&amp;L (1 ct)</div>
                  <div
                    className={`text-xl font-bold font-mono mt-0.5 ${
                      archSummary.net_pnl_contract >= 0 ? "text-emerald-300" : "text-rose-300"
                    }`}
                  >
                    {fmtDollar(archSummary.net_pnl_contract)}
                  </div>
                </div>
              </div>

              <div className="rounded-xl border border-slate-800 bg-slate-900/60 overflow-hidden">
                <div className="px-4 py-3 border-b border-slate-800 flex items-center gap-2">
                  <Layers className="w-4 h-4 text-indigo-400" />
                  <h2 className="text-sm font-semibold text-white">SQLite Archived Iron Condor Alerts ({archDate})</h2>
                </div>
                {archAlerts.length === 0 ? (
                  <div className="p-8 text-center text-sm text-slate-400">
                    No archived live Iron Condor alerts found for {archTicker} on {archDate}.
                  </div>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-xs text-left font-mono">
                      <thead className="bg-slate-950/80 text-[10px] uppercase text-slate-400">
                        <tr>
                          <th className="px-3 py-2">Triggered CST</th>
                          <th className="px-3 py-2">Contract</th>
                          <th className="px-3 py-2 text-right">Credit</th>
                          <th className="px-3 py-2 text-right">Exit</th>
                          <th className="px-3 py-2">Status</th>
                          <th className="px-3 py-2 text-right">P&amp;L ($/ct)</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-800/70">
                        {archAlerts.map((a) => (
                          <tr key={a.id}>
                            <td className="px-3 py-2 text-slate-300">{formatCstClock(a.triggered_at)}</td>
                            <td className="px-3 py-2 text-white font-semibold">{a.contract}</td>
                            <td className="px-3 py-2 text-right text-indigo-300">${a.entry_price.toFixed(2)}</td>
                            <td className="px-3 py-2 text-right">
                              {a.exit_price !== null ? `$${a.exit_price.toFixed(2)}` : "—"}
                            </td>
                            <td className="px-3 py-2 text-slate-300">{a.exit_reason ?? a.status}</td>
                            <td
                              className={`px-3 py-2 text-right font-semibold ${
                                (a.profit_loss_contract ?? 0) >= 0 ? "text-emerald-300" : "text-rose-300"
                              }`}
                            >
                              {a.profit_loss_contract !== null ? fmtDollar(a.profit_loss_contract) : "—"}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
