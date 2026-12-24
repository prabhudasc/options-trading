"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { FastForward, Play, TrendingUp, Zap } from "lucide-react";
import { Last30mEquityChart } from "@/components/Last30mEquityChart";
import {
  WallBreakControlsBar,
  useWallBreakConfig,
} from "@/components/WallBreakControlsBar";
import type { WallBreakBacktestResponse } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type RangePreset = "1M" | "3M" | "6M" | "1Y" | "2Y" | "ALL";
type TradeFilter = "ALL" | "WINS" | "LOSSES" | "PUT" | "CALL";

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

export default function HistoricalWallBreakPage() {
  const { config, updateConfig } = useWallBreakConfig();

  const [rangePreset, setRangePreset] = useState<RangePreset>("ALL");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [enforceKillSwitch, setEnforceKillSwitch] = useState<boolean>(true);
  const [btData, setBtData] = useState<WallBreakBacktestResponse | null>(null);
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
        const res = await fetch(`${API_BASE}/api/wall-break/backtest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify({
            ticker: "SPX",
            start_date: sDate || null,
            end_date: eDate || null,
            wing_width: config.wingWidth,
            window_start_cst: config.windowStart,
            window_end_cst: config.windowEnd,
            side_mode: config.sideMode,
            require_neg_gex: config.requireNegGex,
            require_contango: config.requireContango,
            require_liquidity_guard: config.requireLiquidityGuard,
            require_sniper_pack: config.requireSniperPack,
            require_fresh_break: config.requireFreshBreak,
            confirm_bars: config.confirmBars,
            fill_delay_minutes: config.fillDelayMinutes,
            enforce_kill_switch: enforceKillSwitch,
          }),
        });
        if (!res.ok) {
          const text = await res.text();
          throw new Error(`Backtest HTTP ${res.status}: ${text}`);
        }
        const json = (await res.json()) as WallBreakBacktestResponse;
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
    [startDate, endDate, config, enforceKillSwitch]
  );

  useEffect(() => {
    void runBacktest();
    return () => {
      abortRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [config, enforceKillSwitch]);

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
    const months =
      preset === "1M" ? 1 : preset === "3M" ? 3 : preset === "6M" ? 6 : preset === "1Y" ? 12 : 24;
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
      if (tradeFilter === "PUT") return t.right === "P";
      if (tradeFilter === "CALL") return t.right === "C";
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
            <TrendingUp className="h-5 w-5 text-amber-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Historical NEG_GEX Wall-Break ({config.wingWidth}-Wide ATM • {config.windowStart}–
              {config.windowEnd} CST • +{config.fillDelayMinutes}m Fill)
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Causal 1-minute ThetaData SPX dynamic Wall-Break Debit Vertical backtest with realistic +{config.fillDelayMinutes}m fill latency, Limit Debit (mid + 25% spread) &amp; Brutal Natural Ask−Bid after $2.60/spread commissions.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/wall-break"
            className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
          >
            <Zap className="h-3.5 w-3.5" />
            Live Wall-Break
          </Link>
          <Link
            href="/simulated-wall-break"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-500/50 hover:text-white transition-colors"
          >
            <FastForward className="h-3.5 w-3.5 text-sky-400" />
            Simulated Wall-Break
          </Link>
        </div>
      </div>

      {/* Synced Controls Bar (with Fill Delay & Confirm Bars tuning) */}
      <WallBreakControlsBar config={config} onChange={updateConfig} showExecutionTuning />

      {/* Backtest Section */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="text-xs font-bold tracking-wider text-slate-200 uppercase">
            Built-In Multi-Year Historical Backtest ({config.wingWidth}-Wide • 1x/Day First Break)
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
              {(["1M", "3M", "6M", "1Y", "2Y", "ALL"] as RangePreset[]).map((p) => (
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
                  {p}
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
              className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 font-mono-num text-xs text-slate-200"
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
              className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 font-mono-num text-xs text-slate-200"
            />
            <label className="inline-flex items-center gap-1.5 rounded-md border border-slate-800 bg-[#070b11] px-2.5 py-1 text-[11px] text-slate-200 cursor-pointer select-none">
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
              disabled={btLoading}
              onClick={() => void runBacktest()}
              className="inline-flex items-center gap-1 rounded-md border border-emerald-500/45 bg-emerald-500/15 px-3 py-1 text-xs font-bold text-emerald-300 hover:bg-emerald-500/25 disabled:opacity-50"
            >
              <Play className="h-3 w-3 fill-current" />
              {btLoading ? "Running..." : "Re-Run"}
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
                ({btData.kill_switch.trades_in_window}/10t · {fmtUsd(btData.kill_switch.rolling_natural_pnl)} ·{" "}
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

        {btData && (
          <>
            {/* Top KPI Cards */}
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 lg:grid-cols-8 font-mono-num">
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Limit P&amp;L</div>
                <div
                  className={`mt-0.5 text-sm font-bold ${
                    btData.summary.total_limit_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {fmtUsd(btData.summary.total_limit_pnl)}
                </div>
                <div className="text-[10px] text-slate-500">
                  Avg {fmtUsd(btData.summary.avg_trade_limit_pnl)}/tr
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Brutal Natural</div>
                <div
                  className={`mt-0.5 text-sm font-bold ${
                    btData.summary.total_natural_pnl >= 0 ? "text-emerald-300" : "text-rose-400"
                  }`}
                >
                  {fmtUsd(btData.summary.total_natural_pnl)}
                </div>
                <div className="text-[10px] text-slate-500">Ask − Bid + fee</div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Trades / WR</div>
                <div className="mt-0.5 text-sm font-bold text-white">
                  {btData.summary.total_trades} • {btData.summary.win_rate_pct.toFixed(1)}%
                </div>
                <div className="text-[10px] text-slate-500">
                  {btData.summary.wins}W / {btData.summary.losses}L ({btData.summary.total_days_scanned}d)
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Profit Factor</div>
                <div className="mt-0.5 text-sm font-bold text-sky-300">
                  {btData.summary.profit_factor.toFixed(2)}
                </div>
                <div className="text-[10px] text-slate-500">
                  Max CL: {btData.summary.max_consecutive_losses}
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">t-Stat / Sharpe</div>
                <div
                  className={`mt-0.5 text-sm font-bold ${
                    btData.summary.t_stat >= 2 ? "text-emerald-400" : "text-amber-300"
                  }`}
                >
                  {btData.summary.t_stat >= 0 ? "+" : ""}
                  {btData.summary.t_stat.toFixed(2)} / {btData.summary.sharpe_ratio.toFixed(2)}
                </div>
                <div className="text-[10px] text-slate-500">Annualized</div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Max Drawdown</div>
                <div className="mt-0.5 text-sm font-bold text-rose-400">
                  {fmtUsd(btData.summary.max_drawdown)}
                </div>
                <div className="text-[10px] text-slate-500">1 contract</div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Avg Debit / Risk</div>
                <div className="mt-0.5 text-sm font-bold text-white">
                  ${btData.summary.avg_debit_limit.toFixed(2)} / $
                  {btData.summary.avg_max_risk_contract.toFixed(0)}
                </div>
                <div className="text-[10px] text-slate-500">
                  Nat ${btData.summary.avg_debit_natural.toFixed(2)}
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Green Months</div>
                <div className="mt-0.5 text-sm font-bold text-emerald-300">
                  {btData.summary.green_months} / {btData.summary.total_months}
                </div>
                <div className="text-[10px] text-slate-500">
                  {btData.start_date} → {btData.end_date}
                </div>
              </div>
            </div>

            {/* Side Breakdown (Bear Put vs Bull Call) */}
            <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2 font-mono-num text-xs">
              <div className="rounded border border-rose-500/30 bg-[#070b11] p-3 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-[10px] font-bold uppercase text-rose-300">
                    Bear Put Wall-Breaks (SPX ≤ Put Wall)
                  </div>
                  <div className="mt-0.5 text-slate-200">
                    {btData.summary.bear_put.trades} trades •{" "}
                    {btData.summary.bear_put.win_rate_pct.toFixed(1)}% WR • Avg Debit $
                    {btData.summary.bear_put.avg_debit_limit.toFixed(2)} • PF{" "}
                    {btData.summary.bear_put.profit_factor.toFixed(2)} • t{" "}
                    {btData.summary.bear_put.t_stat >= 0 ? "+" : ""}
                    {btData.summary.bear_put.t_stat.toFixed(2)}
                  </div>
                </div>
                <div
                  className={`text-sm font-bold ${
                    btData.summary.bear_put.limit_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {fmtUsd(btData.summary.bear_put.limit_pnl)}
                </div>
              </div>

              <div className="rounded border border-emerald-500/30 bg-[#070b11] p-3 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-[10px] font-bold uppercase text-emerald-300">
                    Bull Call Wall-Breaks (SPX ≥ Call Wall)
                  </div>
                  <div className="mt-0.5 text-slate-200">
                    {btData.summary.bull_call.trades} trades •{" "}
                    {btData.summary.bull_call.win_rate_pct.toFixed(1)}% WR • Avg Debit $
                    {btData.summary.bull_call.avg_debit_limit.toFixed(2)} • PF{" "}
                    {btData.summary.bull_call.profit_factor.toFixed(2)} • t{" "}
                    {btData.summary.bull_call.t_stat >= 0 ? "+" : ""}
                    {btData.summary.bull_call.t_stat.toFixed(2)}
                  </div>
                </div>
                <div
                  className={`text-sm font-bold ${
                    btData.summary.bull_call.limit_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {fmtUsd(btData.summary.bull_call.limit_pnl)}
                </div>
              </div>
            </div>

            {/* Equity Curve */}
            <Last30mEquityChart points={btData.equity_curve} />

            {/* Quarterly P&L Breakdown */}
            {btData.quarterly.length > 0 && (
              <div className="space-y-2">
                <h3 className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
                  Quarterly P&amp;L Breakdown (Limit Debit, 1 Contract)
                </h3>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-6 font-mono-num">
                  {btData.quarterly.map((q) => (
                    <div
                      key={q.period}
                      className={`rounded border p-2 ${
                        q.limit_pnl >= 0
                          ? "border-emerald-500/30 bg-emerald-500/8"
                          : "border-rose-500/30 bg-rose-500/8"
                      }`}
                    >
                      <div className="flex items-center justify-between text-[10px] text-slate-400">
                        <span className="font-bold text-slate-200">{q.period}</span>
                        <span>
                          {q.wins}/{q.trades}
                        </span>
                      </div>
                      <div
                        className={`mt-1 text-xs font-bold ${
                          q.limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {fmtUsd(q.limit_pnl)}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Clickable Monthly P&L Breakdown */}
            {btData.monthly.length > 0 && (
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <h3 className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
                    Monthly P&amp;L Breakdown (Click Month to Filter Trade Log)
                  </h3>
                  {selectedMonth && (
                    <button
                      type="button"
                      onClick={() => setSelectedMonth(null)}
                      className="text-[11px] font-semibold text-sky-300 hover:underline"
                    >
                      Clear Month Filter ({selectedMonth})
                    </button>
                  )}
                </div>
                <div className="grid grid-cols-3 gap-1.5 sm:grid-cols-6 lg:grid-cols-9 font-mono-num">
                  {btData.monthly.map((m) => {
                    const active = selectedMonth === m.period;
                    return (
                      <button
                        key={m.period}
                        type="button"
                        onClick={() => setSelectedMonth(active ? null : m.period)}
                        className={`rounded border p-1.5 text-left transition-colors ${
                          active
                            ? "border-sky-400 bg-sky-500/20"
                            : m.limit_pnl >= 0
                              ? "border-emerald-500/25 bg-emerald-500/6 hover:border-emerald-400/50"
                              : "border-rose-500/25 bg-rose-500/6 hover:border-rose-400/50"
                        }`}
                      >
                        <div className="flex items-center justify-between text-[10px] text-slate-400">
                          <span>{m.period}</span>
                          <span>{m.trades}</span>
                        </div>
                        <div
                          className={`text-[11px] font-bold ${
                            m.limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                          }`}
                        >
                          {fmtUsd(m.limit_pnl)}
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
                <h3 className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
                  Historical Trade Log ({filteredTrades.length} trades)
                </h3>
                <div className="inline-flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
                  {(["ALL", "WINS", "LOSSES", "PUT", "CALL"] as TradeFilter[]).map((f) => (
                    <button
                      key={f}
                      type="button"
                      onClick={() => setTradeFilter(f)}
                      className={`rounded px-2 py-0.5 text-[10px] font-bold uppercase ${
                        tradeFilter === f
                          ? "bg-sky-500/20 text-sky-300"
                          : "text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      {f}
                    </button>
                  ))}
                </div>
              </div>

              <div className="overflow-x-auto rounded-md border border-slate-800">
                <table className="w-full text-left font-mono-num text-[11px]">
                  <thead className="bg-[#070b11] text-[10px] uppercase text-slate-400 border-b border-slate-800">
                    <tr>
                      <th className="px-2.5 py-2">Date</th>
                      <th className="px-2.5 py-2">Fill CST</th>
                      <th className="px-2.5 py-2">Side</th>
                      <th className="px-2.5 py-2">Strikes</th>
                      <th className="px-2.5 py-2 text-right">Wall</th>
                      <th className="px-2.5 py-2 text-right">Spot</th>
                      <th className="px-2.5 py-2 text-right">Settle</th>
                      <th className="px-2.5 py-2 text-right">Debit Lim</th>
                      <th className="px-2.5 py-2 text-right">Payout</th>
                      <th className="px-2.5 py-2 text-right">Limit P&amp;L</th>
                      <th className="px-2.5 py-2 text-right">Nat P&amp;L</th>
                      <th className="px-2.5 py-2 text-right">Cum P&amp;L</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70">
                    {visibleTrades.map((t) => (
                      <tr key={`${t.date}-${t.fill_time_cst}`} className="hover:bg-slate-800/35">
                        <td className="px-2.5 py-1.5 text-slate-200 font-semibold">{t.date}</td>
                        <td className="px-2.5 py-1.5 text-slate-400">{t.fill_time_cst}</td>
                        <td className="px-2.5 py-1.5">
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                              t.right === "P"
                                ? "bg-rose-500/15 text-rose-300"
                                : "bg-emerald-500/15 text-emerald-300"
                            }`}
                          >
                            {t.right === "P" ? "BEAR PUT" : "BULL CALL"}
                          </span>
                        </td>
                        <td className="px-2.5 py-1.5 text-white">
                          {fmtStrike(t.long_strike)}
                          {t.right}/{fmtStrike(t.short_strike)}
                          {t.right}
                        </td>
                        <td className="px-2.5 py-1.5 text-right text-amber-300">
                          {t.wall_level.toFixed(0)}
                        </td>
                        <td className="px-2.5 py-1.5 text-right text-slate-200">
                          {t.spot_entry.toFixed(2)}
                        </td>
                        <td className="px-2.5 py-1.5 text-right text-slate-200">
                          {t.settle_spot.toFixed(2)}
                        </td>
                        <td className="px-2.5 py-1.5 text-right text-sky-300">
                          ${t.debit_limit.toFixed(2)}
                        </td>
                        <td className="px-2.5 py-1.5 text-right text-slate-200">
                          ${t.payout.toFixed(2)}
                        </td>
                        <td
                          className={`px-2.5 py-1.5 text-right font-bold ${
                            t.limit_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                          }`}
                        >
                          {fmtUsd(t.limit_pnl)}
                        </td>
                        <td
                          className={`px-2.5 py-1.5 text-right ${
                            t.natural_pnl >= 0 ? "text-emerald-300/90" : "text-rose-300/90"
                          }`}
                        >
                          {fmtUsd(t.natural_pnl)}
                        </td>
                        <td
                          className={`px-2.5 py-1.5 text-right ${
                            t.cumulative_limit_pnl >= 0 ? "text-slate-200" : "text-rose-300"
                          }`}
                        >
                          {fmtUsd(t.cumulative_limit_pnl)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {filteredTrades.length > 40 && (
                <button
                  type="button"
                  onClick={() => setShowAllTrades((v) => !v)}
                  className="text-xs font-semibold text-sky-300 hover:underline"
                >
                  {showAllTrades
                    ? "Show Recent 40 Trades"
                    : `Show All ${filteredTrades.length} Trades`}
                </button>
              )}
            </div>
          </>
        )}
      </section>
    </div>
  );
}
