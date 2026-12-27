"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Crosshair, Lock, Play, RotateCcw, TrendingUp, Unlock } from "lucide-react";
import { Last30mEquityChart } from "@/components/Last30mEquityChart";
import {
  DEFAULT_MIDDAY_BUTTERFLY_CONFIG,
  MiddayButterflyControlsBar,
  useMiddayButterflyConfig,
} from "@/components/MiddayButterflyControlsBar";
import type { MiddayButterflyBacktestResponse } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type RangePreset = "1M" | "3M" | "6M" | "1Y" | "ALL";
type TradeFilter = "ALL" | "WINS" | "LOSSES";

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

export default function HistoricalMiddayButterflyPage() {
  const { config, updateConfig } = useMiddayButterflyConfig();
  const [researchMode, setResearchMode] = useState<boolean>(false);

  // Strictly match Live & Simulated Midday Butterfly playbook by default (zero localStorage drift)
  const activeConfig = researchMode ? config : DEFAULT_MIDDAY_BUTTERFLY_CONFIG;

  const [rangePreset, setRangePreset] = useState<RangePreset>("ALL");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [enforceKillSwitch, setEnforceKillSwitch] = useState<boolean>(true);
  const [btData, setBtData] = useState<MiddayButterflyBacktestResponse | null>(null);
  const [btLoading, setBtLoading] = useState<boolean>(true);
  const [btError, setBtError] = useState<string | null>(null);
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
        const res = await fetch(`${API_BASE}/api/midday-butterfly/backtest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify({
            ticker: "SPX",
            start_date: sDate || null,
            end_date: eDate || null,
            wing_width: activeConfig.wingWidth,
            entry_time_cst: activeConfig.entryTime,
            require_pos_gex: activeConfig.requirePosGex,
            require_contango: activeConfig.requireContango,
            skip_wednesday: activeConfig.skipWednesday,
            skip_thursday: activeConfig.skipThursday,
            skip_month_end: activeConfig.skipMonthEnd,
            skip_extended_hod_rally: activeConfig.skipExtendedHodRally,
            require_inside_0dte_walls: activeConfig.requireInside0dteWalls,
            skip_steep_wing_smile: activeConfig.skipSteepWingSmile,
            skip_low_vix_hod_creep: activeConfig.skipLowVixHodCreep,
            skip_overbought_low_vix: activeConfig.skipOverboughtLowVix,
            enforce_kill_switch: enforceKillSwitch,
          }),
        });
        if (!res.ok) {
          const text = await res.text();
          throw new Error(`Backtest HTTP ${res.status}: ${text}`);
        }
        const json = (await res.json()) as MiddayButterflyBacktestResponse;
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

  useEffect(() => {
    void runBacktest();
    return () => {
      abortRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeConfig, enforceKillSwitch]);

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
      if (tradeFilter === "WINS") return t.is_win;
      if (tradeFilter === "LOSSES") return !t.is_win;
      return true;
    });
  }, [btData, tradeFilter, selectedMonth]);

  const visibleTrades = showAllTrades ? filteredTrades : filteredTrades.slice(0, 40);

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <TrendingUp className="h-5 w-5 text-sky-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Historical Midday Butterfly ({activeConfig.wingWidth}-Wide ATM •{" "}
              {researchMode ? `${activeConfig.entryTime} CST` : "12:00–12:15 CST"} • Hold 15:00)
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Causal 1-minute ThetaData SPX 4-leg ATM Iron Butterfly backtest mirroring Live &amp; Simulated rules 1:1 (Limit Credit = mid - 25% spread &amp; Natural Bid/Ask after $5.20/butterfly fees).
          </p>
        </div>

        <Link
          href="/midday-butterfly"
          className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
        >
          <Crosshair className="h-3.5 w-3.5" />
          Live Midday Butterfly
        </Link>
      </div>

      {/* Live Rules Parity Strip (Locked Default) + Optional Research Mode Unlock (11:45–12:45 CST) */}
      <section
        aria-label="Historical Midday Butterfly Live rules parity strip"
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
              Research Mode (11:45–12:45 CST Only)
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
                <strong className="text-white">Nearest ATM (Tie ↑)</strong>
              </span>
              <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
                <span className="text-slate-400">Width:</span>{" "}
                <strong className="text-sky-300">20-Wide</strong>
              </span>
              <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
                <span className="text-slate-400">Gates:</span>{" "}
                <strong className="text-emerald-300">
                  POS_GEX (≥ +$1.0B) + Contango + Pack M3+ (No Wed/Thu/ME • 0DTE Walls • Smile ≤ +2.0v • No Ext/Low-VIX HOD • No Ext50&gt;+3%/VIX&lt;15)
                </strong>
              </span>
              <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
                <span className="text-slate-400">Entry:</span>{" "}
                <strong className="text-amber-300">12:00–12:15 CST</strong>{" "}
                <span className="text-rose-300">(Cutoff 12:15)</span>
              </span>
              <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
                <span className="text-slate-400">Exit:</span>{" "}
                <strong className="text-emerald-300">Hold 15:00 CST</strong>
              </span>
            </div>
          )}
        </div>

        {researchMode ? (
          <button
            type="button"
            onClick={() => {
              updateConfig(DEFAULT_MIDDAY_BUTTERFLY_CONFIG);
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
              updateConfig(DEFAULT_MIDDAY_BUTTERFLY_CONFIG);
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
      {researchMode && <MiddayButterflyControlsBar config={config} onChange={updateConfig} />}

      {/* Backtest Panel */}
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
              aria-label="Butterfly backtest start date"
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
              aria-label="Butterfly backtest end date"
              value={endDate}
              onChange={(e) => {
                setRangePreset("ALL");
                setEndDate(e.target.value);
              }}
              className="rounded border border-slate-800 bg-[#070b11] px-2 py-1 font-mono-num text-xs text-slate-200"
            />
            <label className="inline-flex items-center gap-1.5 rounded border border-slate-800 bg-[#070b11] px-2.5 py-1 text-[11px] text-slate-200 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={enforceKillSwitch}
                onChange={(e) => setEnforceKillSwitch(e.target.checked)}
                className="accent-emerald-500"
              />
              <span>Rolling 10t Kill Switch</span>
            </label>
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

        {btData?.kill_switch && (
          <div className="rounded border border-slate-800 bg-[#070b11] px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-[11px]">
            <div className="flex flex-wrap items-center gap-2 font-mono-num text-slate-300">
              <span className="font-semibold text-slate-200">
                Rolling 10t Kill Switch ({btData.enforce_kill_switch ? "ENFORCED" : "OFF · SHADOW"}):
              </span>
              <span
                className={
                  btData.kill_switch.status === "ARMED" ? "text-emerald-400 font-bold" : "text-rose-400 font-bold"
                }
              >
                {btData.kill_switch.status}
              </span>
              <span>
                ({btData.kill_switch.trades_in_window}/10t · {fmtUsd(btData.kill_switch.rolling_limit_pnl)} ·{" "}
                {btData.kill_switch.rolling_win_rate_pct.toFixed(0)}% WR)
              </span>
            </div>
            <span className="font-mono-num text-slate-400">
              Trips: {btData.summary.kill_switch_trips ?? 0} · Blocked: {btData.summary.kill_switch_blocked_trades ?? 0}t
            </span>
          </div>
        )}

        {btError && (
          <div className="rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
            {btError}
          </div>
        )}

        {btLoading && !btData && (
          <div className="rounded-lg border border-slate-800 bg-[#070b11] p-8 text-center text-xs text-slate-400">
            Loading cached SPX 1-minute midday option chains &amp; running 2-year Iron Butterfly backtest...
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
                <div className="text-[10px] text-slate-400">All 4 Legs Crossed</div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Avg Cr / Risk</div>
                <div className="mt-1 text-lg font-bold text-white">
                  ${btData.summary.avg_credit_limit.toFixed(2)}
                </div>
                <div className="text-[10px] text-slate-400">
                  Risk ~${btData.summary.avg_max_risk_contract.toFixed(0)}/ct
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

            {/* Equity Curve */}
            <Last30mEquityChart points={btData.equity_curve} />

            {/* Quarterly P&L Breakdown */}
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

            {/* Monthly P&L Breakdown (Clickable) */}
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

            {/* Historical Trade Log */}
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
                      <th className="px-2 py-2">Butterfly (LP/ATM/LC)</th>
                      <th className="px-2 py-2 text-right">Lim Cr</th>
                      <th className="px-2 py-2 text-right">Nat Cr</th>
                      <th className="px-2 py-2 text-right">Max Risk</th>
                      <th className="px-2 py-2 text-right">0DTE Walls</th>
                      <th className="px-2 py-2 text-right">Smile</th>
                      <th className="px-2 py-2 text-right">Spot Price</th>
                      <th className="px-2 py-2 text-right">Settle</th>
                      <th className="px-2 py-2 text-right">Move</th>
                      <th className="px-2 py-2 text-right">Payout</th>
                      <th className="px-2 py-2 text-right">Lim P&amp;L</th>
                      <th className="px-3 py-2 text-right">Cum P&amp;L</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/60">
                    {visibleTrades.length === 0 ? (
                      <tr>
                        <td colSpan={14} className="px-4 py-6 text-center text-slate-500">
                          No trades match this filter.
                        </td>
                      </tr>
                    ) : (
                      visibleTrades.map((t) => (
                        <tr
                          key={`${t.date}-${t.center_strike}`}
                          className="hover:bg-slate-800/35 transition-colors"
                        >
                          <td className="px-3 py-2 font-semibold text-slate-200">{t.date}</td>
                          <td className="px-2 py-2 text-slate-400">{t.entry_time_cst}</td>
                          <td className="px-2 py-2 text-white">
                            Buy {fmtStrike(t.long_put_strike)}P / Sell{" "}
                            <strong className="text-sky-300">{fmtStrike(t.center_strike)}P+C</strong> / Buy{" "}
                            {fmtStrike(t.long_call_strike)}C ({t.wing_width}w)
                          </td>
                          <td className="px-2 py-2 text-right text-emerald-300">
                            ${t.credit_limit.toFixed(2)}
                          </td>
                          <td className="px-2 py-2 text-right text-sky-300">
                            ${t.credit_natural.toFixed(2)}
                          </td>
                          <td className="px-2 py-2 text-right text-slate-400">
                            ${t.max_risk_contract.toFixed(0)}
                          </td>
                          <td className="px-2 py-2 text-right text-slate-400">
                            {t.put_wall_0dte != null && t.call_wall_0dte != null
                              ? `${fmtStrike(t.put_wall_0dte)}–${fmtStrike(t.call_wall_0dte)}`
                              : "—"}
                          </td>
                          <td
                            className={`px-2 py-2 text-right ${
                              t.wing_smile_iv_pts != null && t.wing_smile_iv_pts > 2.0
                                ? "text-rose-300"
                                : "text-slate-300"
                            }`}
                          >
                            {t.wing_smile_iv_pts != null
                              ? `${t.wing_smile_iv_pts >= 0 ? "+" : ""}${t.wing_smile_iv_pts.toFixed(2)}v`
                              : "—"}
                          </td>
                          <td className="px-2 py-2 text-right text-slate-200">
                            {t.spot_entry.toFixed(2)}
                          </td>
                          <td className="px-2 py-2 text-right text-slate-300">
                            {t.settle_spot.toFixed(2)}
                          </td>
                          <td
                            className={`px-2 py-2 text-right ${
                              Math.abs(t.move_pts) <= t.credit_limit
                                ? "text-emerald-300"
                                : "text-rose-300"
                            }`}
                          >
                            {t.move_pts >= 0 ? "+" : ""}
                            {t.move_pts.toFixed(1)}p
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
