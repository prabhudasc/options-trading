"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { LineChart, Lock, Play, RotateCcw, Timer, Unlock } from "lucide-react";
import {
  DEFAULT_LAST30M_CONFIG,
  Last30mControlsBar,
  useLast30mConfig,
} from "@/components/Last30mControlsBar";
import { Last30mEquityChart } from "@/components/Last30mEquityChart";
import type { Last30mBacktestResponse } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type RangePreset = "1M" | "3M" | "6M" | "1Y" | "ALL";
type TradeFilter = "ALL" | "BEAR_CALL" | "BULL_PUT" | "WINS" | "LOSSES";

function fmtUsd(val: number, decimals = 0): string {
  const abs = Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  return `${val >= 0 ? "+" : "-"}$${abs}`;
}

function fmtStrike(k: number): string {
  return Number.isInteger(k) ? `${k}` : k.toFixed(1);
}

function subtractMonthsIso(endIso: string, months: number): string {
  const [y, m, d] = endIso.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1 - months, d));
  return dt.toISOString().slice(0, 10);
}

export default function HistoricalLast30MinsPage() {
  const { config, updateConfig } = useLast30mConfig();
  const [researchMode, setResearchMode] = useState<boolean>(false);

  // Strictly match Live Last 30 Mins production rules by default (zero localStorage drift)
  const activeConfig = researchMode ? config : DEFAULT_LAST30M_CONFIG;

  const [rangePreset, setRangePreset] = useState<RangePreset>("ALL");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [btData, setBtData] = useState<Last30mBacktestResponse | null>(null);
  const [btLoading, setBtLoading] = useState<boolean>(true);
  const [btError, setBtError] = useState<string | null>(null);
  const [tradeFilter, setTradeFilter] = useState<TradeFilter>("ALL");
  const [selectedMonth, setSelectedMonth] = useState<string | null>(null);
  const [showAllTrades, setShowAllTrades] = useState<boolean>(false);
  const [enforceKillSwitch, setEnforceKillSwitch] = useState<boolean>(true);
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
        const res = await fetch(`${API_BASE}/api/last30m/backtest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify({
            ticker: "SPX",
            start_date: sDate || null,
            end_date: eDate || null,
            wing_width: activeConfig.wingWidth,
            delta_min: activeConfig.deltaMin,
            delta_max: activeConfig.deltaMax,
            entry_time_cst: activeConfig.entryTime,
            require_gex_alignment: activeConfig.requireGex,
            require_day_direction: activeConfig.requireDayDir,
            require_wall_intact: activeConfig.requireWallIntact,
            require_contango: activeConfig.requireContango,
            anchor_to_wall: activeConfig.anchorToWall,
            skip_month_end: activeConfig.skipMonthEnd,
            require_rush_guard: activeConfig.requireRushGuard,
            require_min_credit: activeConfig.requireMinCredit,
            require_vix_surge_guard: activeConfig.requireVixSurgeGuard,
            require_bc_midday_trend: activeConfig.requireBcMiddayTrend,
            require_bc_vol_guard: activeConfig.requireBcVolGuard,
            enforce_kill_switch: enforceKillSwitch,
          }),
        });
        if (!res.ok) {
          const text = await res.text();
          throw new Error(`Backtest HTTP ${res.status}: ${text}`);
        }
        const json = (await res.json()) as Last30mBacktestResponse;
        if (controller.signal.aborted) return;
        setBtData(json);
        setSelectedMonth((prev) =>
          prev && json.monthly.some((m) => m.period === prev) ? prev : null
        );
        if (!sDate && json.available_start_date) setStartDate(json.available_start_date);
        if (!eDate && json.available_end_date) setEndDate(json.available_end_date);
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") return;
        setBtError(err instanceof Error ? err.message : "Failed to run historical backtest.");
      } finally {
        if (abortRef.current === controller) {
          setBtLoading(false);
        }
      }
    },
    [startDate, endDate, activeConfig, enforceKillSwitch]
  );

  // Auto-run on page open (strict Live Parity) and whenever mode or Research config changes
  useEffect(() => {
    void runBacktest();
    return () => {
      abortRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeConfig]);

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

  const filteredTrades = useMemo(() => {
    if (!btData) return [];
    return btData.trades.filter((t) => {
      if (selectedMonth && !t.date.startsWith(selectedMonth)) return false;
      if (tradeFilter === "BEAR_CALL") return t.strategy === "BEAR_CALL_SPREAD";
      if (tradeFilter === "BULL_PUT") return t.strategy === "BULL_PUT_SPREAD";
      if (tradeFilter === "WINS") return t.is_win;
      if (tradeFilter === "LOSSES") return !t.is_win;
      return true;
    });
  }, [btData, tradeFilter, selectedMonth]);

  const visibleTrades = showAllTrades ? filteredTrades : filteredTrades.slice(0, 40);

  return (
    <div className="space-y-4">
      {/* Page Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <LineChart className="h-5 w-5 text-sky-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Historical Last 30 Mins — Built-In Historical Backtest ({activeConfig.wingWidth}-Wide •{" "}
              {Math.round(activeConfig.deltaMin * 100)}–{Math.round(activeConfig.deltaMax * 100)}Δ •{" "}
              {researchMode ? `${activeConfig.entryTime} CST` : "14:30–14:32 CST"})
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Causal 1-minute ThetaData SPX options backtest mirroring exact Live Last 30 Mins Strategy H rules (Limit Credit = mid - 25% spread &amp; Natural Bid/Ask after $2.60/spread fees).
          </p>
        </div>

        <Link
          href="/last-30-mins"
          className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
        >
          <Timer className="h-3.5 w-3.5" />
          Live Last 30 Mins
        </Link>
      </div>

      {/* Live Rules Parity Strip (Locked Default) + Optional Research Mode Unlock */}
      <section
        aria-label="Historical Last 30 Mins Live rules parity strip"
        className={`rounded-lg border p-3 flex flex-wrap items-center justify-between gap-2.5 ${
          researchMode
            ? "border-amber-500/40 bg-amber-500/5"
            : "border-emerald-500/30 bg-[#0b111b]"
        }`}
      >
        <div className="flex flex-wrap items-center gap-2">
          {researchMode ? (
            <span className="inline-flex items-center gap-1.5 rounded border border-amber-500/45 bg-amber-500/15 px-2 py-1 text-[10px] font-bold uppercase tracking-wider text-amber-300">
              <Unlock className="h-3 w-3" />
              Research Mode (Custom What-If)
            </span>
          ) : (
            <span className="inline-flex items-center gap-1.5 rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-1 text-[10px] font-bold uppercase tracking-wider text-emerald-300">
              <Lock className="h-3 w-3" />
              Live Rules Parity Locked
            </span>
          )}

          {!researchMode && (
            <div className="flex flex-wrap items-center gap-2 font-mono-num text-[11px]">
              <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
                <span className="text-slate-400">Strike:</span>{" "}
                <strong className="text-white">25–35Δ Strategy H</strong>{" "}
                <span className="text-emerald-300">(GEX + Day-Dir + Wall Intact)</span>
              </span>
              <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
                <span className="text-slate-400">Width:</span>{" "}
                <strong className="text-sky-300">10-Wide</strong>
              </span>
              <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
                <span className="text-slate-400">Entry:</span>{" "}
                <strong className="text-amber-300">14:30–14:32 CST</strong>{" "}
                <span className="text-rose-300">(Hard Cutoff 14:33:00 CST)</span>
              </span>
              <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
                <span className="text-slate-400">Pack H Guards:</span>{" "}
                <strong className="text-emerald-300">No Month-End • 15m Rush ≤ +10p • Cr ≥ $1.00 BC / $1.10 BP • 30m ΔVIX ≤ +0.30 • BC Midday &gt; -0.10% • BC VIX1D/VIX &lt; 1.05</strong>
              </span>
              <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
                <span className="text-slate-400">Exit:</span>{" "}
                <strong className="text-emerald-300">Hold to 15:00 CST Cash Settle</strong>
              </span>
              <label className="inline-flex items-center gap-1.5 rounded border border-emerald-500/35 bg-emerald-950/20 px-2.5 py-1 text-slate-200 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={enforceKillSwitch}
                  onChange={(e) => setEnforceKillSwitch(e.target.checked)}
                  className="rounded border-slate-600 bg-slate-950 text-emerald-500"
                />
                <span>10t Kill Switch (&lt; -$1k / &lt; 50% WR)</span>
                {btData?.kill_switch && (
                  <span
                    className={`rounded-full border px-1.5 py-0.5 text-[10px] font-bold ${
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
            </div>
          )}
        </div>

        {researchMode ? (
          <button
            type="button"
            onClick={() => {
              updateConfig(DEFAULT_LAST30M_CONFIG);
              setResearchMode(false);
            }}
            className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/25 transition-colors"
          >
            <RotateCcw className="h-3 w-3" />
            Lock to Live Rules
          </button>
        ) : (
          <button
            type="button"
            onClick={() => {
              updateConfig(DEFAULT_LAST30M_CONFIG);
              setResearchMode(true);
            }}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1 text-[11px] font-semibold text-slate-300 hover:border-amber-500/50 hover:text-amber-200 transition-colors"
          >
            <Unlock className="h-3 w-3" />
            Unlock Research Mode
          </button>
        )}
      </section>

      {/* Optional Research Controls Bar (Only Visible When Explicitly Unlocked) */}
      {researchMode && <Last30mControlsBar config={config} onChange={updateConfig} />}

      {/* Historical Backtest Panel */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="text-xs font-bold tracking-wider text-slate-200 uppercase">
            Date Range &amp; Execution Window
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
                  {p === "ALL" ? "2Y (ALL)" : p}
                </button>
              ))}
            </div>

            <input
              type="date"
              aria-label="Backtest start date"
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
              aria-label="Backtest end date"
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
              {btLoading ? "Running..." : "Run Backtest"}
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
            Loading cached SPX 1-minute option chains &amp; running 2-year Strategy H backtest...
          </div>
        )}

        {btData && (
          <>
            {/* 8-Card KPI Strip */}
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 xl:grid-cols-8 font-mono-num">
              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Win Rate</div>
                <div className="mt-1 text-lg font-bold text-emerald-400">
                  {btData.summary.win_rate_pct.toFixed(1)}%
                </div>
                <div className="text-[10px] text-slate-400">
                  {btData.summary.wins}W / {btData.summary.losses}L ({btData.summary.total_trades}/
                  {btData.summary.total_days_scanned}d)
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Limit Net P&amp;L</div>
                <div
                  className={`mt-1 text-lg font-bold ${
                    btData.summary.total_limit_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {fmtUsd(btData.summary.total_limit_pnl)}
                </div>
                <div className="text-[10px] text-slate-400">
                  Avg {fmtUsd(btData.summary.avg_trade_limit_pnl, 1)}/tr
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Brutal Nat Net</div>
                <div
                  className={`mt-1 text-lg font-bold ${
                    btData.summary.total_natural_pnl >= 0 ? "text-sky-300" : "text-rose-400"
                  }`}
                >
                  {fmtUsd(btData.summary.total_natural_pnl)}
                </div>
                <div className="text-[10px] text-slate-400">Full Bid/Ask Cross</div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Avg Credit</div>
                <div className="mt-1 text-lg font-bold text-white">
                  ${btData.summary.avg_credit_limit.toFixed(2)}
                </div>
                <div className="text-[10px] text-slate-400">
                  Nat ${btData.summary.avg_credit_natural.toFixed(2)}
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Profit Factor</div>
                <div className="mt-1 text-lg font-bold text-emerald-300">
                  {btData.summary.profit_factor.toFixed(2)}
                </div>
                <div className="text-[10px] text-slate-400">
                  Max CL: {btData.summary.max_consecutive_losses}
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Max Drawdown</div>
                <div className="mt-1 text-lg font-bold text-rose-400">
                  {fmtUsd(btData.summary.max_drawdown)}
                </div>
                <div className="text-[10px] text-slate-400">1 Contract Basis</div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">t-Stat / Sharpe</div>
                <div className="mt-1 text-lg font-bold text-sky-300">
                  {btData.summary.t_stat >= 0 ? "+" : ""}
                  {btData.summary.t_stat.toFixed(2)}
                </div>
                <div className="text-[10px] text-slate-400">
                  Sharpe {btData.summary.sharpe_ratio >= 0 ? "+" : ""}
                  {btData.summary.sharpe_ratio.toFixed(2)}
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Green Months</div>
                <div className="mt-1 text-lg font-bold text-emerald-300">
                  {btData.summary.green_months}/{btData.summary.total_months}
                </div>
                <div className="text-[10px] text-slate-400">
                  {btData.start_date.slice(0, 7)}..{btData.end_date.slice(0, 7)}
                </div>
              </div>
            </div>

            {/* Bear Call vs Bull Put Side Breakdown */}
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2 font-mono-num">
              <div className="rounded-lg border border-slate-800 bg-[#070b11] p-3.5 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-[11px] font-bold uppercase tracking-wider text-rose-300">
                    Bear Call Side (POS_GEX + Up Day + Spot ≤ Call Wall)
                  </div>
                  <div className="mt-1 text-xs text-slate-400">
                    {btData.summary.bear_call.trades} trades •{" "}
                    <strong className="text-white">
                      {btData.summary.bear_call.win_rate_pct.toFixed(1)}% WR
                    </strong>{" "}
                    • Avg Cr ${btData.summary.bear_call.avg_credit_limit.toFixed(2)} • PF{" "}
                    {btData.summary.bear_call.profit_factor.toFixed(2)} • t{" "}
                    {btData.summary.bear_call.t_stat >= 0 ? "+" : ""}
                    {btData.summary.bear_call.t_stat.toFixed(2)}
                  </div>
                </div>
                <div className="text-right">
                  <div
                    className={`text-base font-bold ${
                      btData.summary.bear_call.limit_pnl >= 0
                        ? "text-emerald-400"
                        : "text-rose-400"
                    }`}
                  >
                    {fmtUsd(btData.summary.bear_call.limit_pnl)}
                  </div>
                  <div className="text-[10px] text-sky-300">
                    Nat {fmtUsd(btData.summary.bear_call.natural_pnl)}
                  </div>
                </div>
              </div>

              <div className="rounded-lg border border-slate-800 bg-[#070b11] p-3.5 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-[11px] font-bold uppercase tracking-wider text-emerald-300">
                    Bull Put Side (NEG_GEX + Down Day + Spot ≥ Put Wall)
                  </div>
                  <div className="mt-1 text-xs text-slate-400">
                    {btData.summary.bull_put.trades} trades •{" "}
                    <strong className="text-white">
                      {btData.summary.bull_put.win_rate_pct.toFixed(1)}% WR
                    </strong>{" "}
                    • Avg Cr ${btData.summary.bull_put.avg_credit_limit.toFixed(2)} • PF{" "}
                    {btData.summary.bull_put.profit_factor.toFixed(2)} • t{" "}
                    {btData.summary.bull_put.t_stat >= 0 ? "+" : ""}
                    {btData.summary.bull_put.t_stat.toFixed(2)}
                  </div>
                </div>
                <div className="text-right">
                  <div
                    className={`text-base font-bold ${
                      btData.summary.bull_put.limit_pnl >= 0
                        ? "text-emerald-400"
                        : "text-rose-400"
                    }`}
                  >
                    {fmtUsd(btData.summary.bull_put.limit_pnl)}
                  </div>
                  <div className="text-[10px] text-sky-300">
                    Nat {fmtUsd(btData.summary.bull_put.natural_pnl)}
                  </div>
                </div>
              </div>
            </div>

            {/* Equity Curve Chart */}
            <Last30mEquityChart points={btData.equity_curve} />

            {/* Quarterly P&L Strip */}
            {btData.quarterly.length > 0 && (
              <div className="space-y-2">
                <div className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
                  Quarterly P&amp;L Breakdown (Limit Credit, 1 Contract)
                </div>
                <div className="grid grid-cols-3 gap-2 sm:grid-cols-5 lg:grid-cols-9 font-mono-num">
                  {btData.quarterly.map((q) => (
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

            {/* Monthly P&L Strip */}
            {btData.monthly.length > 0 && (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
                    Monthly P&amp;L Breakdown (Limit Credit, 1 Contract)
                    <span className="ml-2 font-normal normal-case text-slate-500">
                      Click any month to filter trades below
                    </span>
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
                  {btData.monthly.map((m) => {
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

            {/* Trade Log Table */}
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
                  <span>Historical Trade Log ({filteredTrades.length} trades)</span>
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
                <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
                  {(
                    [
                      { k: "ALL", label: "All" },
                      { k: "BEAR_CALL", label: "Bear Calls" },
                      { k: "BULL_PUT", label: "Bull Puts" },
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

              <div className="overflow-x-auto rounded-lg border border-slate-800/90">
                <table className="w-full text-left font-mono-num text-xs">
                  <thead className="bg-[#070b11] text-[10px] uppercase tracking-wider text-slate-400 border-b border-slate-800">
                    <tr>
                      <th className="px-3 py-2">Date</th>
                      <th className="px-2 py-2">Entry</th>
                      <th className="px-2 py-2">Spread</th>
                      <th className="px-2 py-2">Strikes</th>
                      <th className="px-2 py-2 text-right">|Δ|</th>
                      <th className="px-2 py-2 text-right">Wall Buf</th>
                      <th className="px-2 py-2 text-right">Lim Cr</th>
                      <th className="px-2 py-2 text-right">Nat Cr</th>
                      <th className="px-2 py-2 text-right">Spot Price</th>
                      <th className="px-2 py-2 text-right">Settle</th>
                      <th className="px-2 py-2 text-right">Payout</th>
                      <th className="px-2 py-2 text-right">Lim P&amp;L</th>
                      <th className="px-3 py-2 text-right">Cum P&amp;L</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/60">
                    {visibleTrades.length === 0 ? (
                      <tr>
                        <td colSpan={13} className="px-4 py-6 text-center text-slate-500">
                          No trades match this filter.
                        </td>
                      </tr>
                    ) : (
                      visibleTrades.map((t) => (
                        <tr
                          key={`${t.date}-${t.short_strike}${t.right}`}
                          className="hover:bg-slate-800/35 transition-colors"
                        >
                          <td className="px-3 py-2 font-semibold text-slate-200">{t.date}</td>
                          <td className="px-2 py-2 text-slate-400">{t.entry_time_cst}</td>
                          <td className="px-2 py-2">
                            <span
                              className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                                t.strategy === "BEAR_CALL_SPREAD"
                                  ? "bg-rose-500/15 text-rose-300"
                                  : "bg-emerald-500/15 text-emerald-300"
                              }`}
                            >
                              {t.strategy === "BEAR_CALL_SPREAD" ? "Bear Call" : "Bull Put"}
                            </span>
                          </td>
                          <td className="px-2 py-2 text-white">
                            {fmtStrike(t.short_strike)}/{fmtStrike(t.long_strike)}
                            {t.right}
                          </td>
                          <td className="px-2 py-2 text-right text-slate-300">
                            {Math.abs(t.short_delta).toFixed(2)}
                          </td>
                          <td className="px-2 py-2 text-right text-slate-400">
                            +{t.wall_distance_pts.toFixed(1)}p
                          </td>
                          <td className="px-2 py-2 text-right text-emerald-300">
                            ${t.credit_limit.toFixed(2)}
                          </td>
                          <td className="px-2 py-2 text-right text-sky-300">
                            ${t.credit_natural.toFixed(2)}
                          </td>
                          <td className="px-2 py-2 text-right text-slate-200">
                            {t.spot_entry.toFixed(2)}
                          </td>
                          <td className="px-2 py-2 text-right text-slate-300">
                            {t.settle_spot.toFixed(2)}
                          </td>
                          <td className="px-2 py-2 text-right text-slate-400">
                            ${t.payout.toFixed(2)}
                          </td>
                          <td
                            className={`px-2 py-2 text-right font-bold ${
                              t.limit_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                            }`}
                          >
                            {fmtUsd(t.limit_pnl)}
                          </td>
                          <td
                            className={`px-3 py-2 text-right font-semibold ${
                              t.cumulative_limit_pnl >= 0 ? "text-slate-200" : "text-rose-300"
                            }`}
                          >
                            {fmtUsd(t.cumulative_limit_pnl)}
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>

              {filteredTrades.length > 40 && (
                <div className="flex justify-center">
                  <button
                    type="button"
                    onClick={() => setShowAllTrades((v) => !v)}
                    className="rounded border border-slate-700 bg-[#070b11] px-3 py-1 text-xs font-semibold text-slate-300 hover:border-sky-500/40 hover:text-white transition-colors"
                  >
                    {showAllTrades
                      ? "Show Most Recent 40 Trades"
                      : `Show All ${filteredTrades.length} Trades`}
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
