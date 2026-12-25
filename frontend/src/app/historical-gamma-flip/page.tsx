"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowLeftRight, FastForward, LineChart, Play } from "lucide-react";
import {
  GammaFlipControlsBar,
  useGammaFlipConfig,
} from "@/components/GammaFlipControlsBar";
import { Last30mEquityChart } from "@/components/Last30mEquityChart";
import type {
  GammaFlipBacktestResponse,
  GammaFlipDeltaTier,
  GammaFlipExitReason,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type RangePreset = "1M" | "3M" | "6M" | "1Y" | "2Y" | "ALL";
type TradeFilter =
  | "ALL"
  | "WINS"
  | "LOSSES"
  | "CALL"
  | "PUT"
  | "TRAILING_STOP"
  | "TAKE_PROFIT"
  | "TIME_STOP"
  | "STOP_LOSS";

const TIER_SHORT: Record<GammaFlipDeltaTier, string> = {
  "45D_OTM": "45Δ OTM",
  "60D_ITM": "60Δ ITM",
  "30D_OTM": "30Δ OTM",
};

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

function exitBadgeClass(reason: GammaFlipExitReason): string {
  if (reason === "TAKE_PROFIT" || reason === "TRAILING_STOP") {
    return "bg-emerald-500/15 text-emerald-300 border border-emerald-500/35";
  }
  if (reason === "STOP_LOSS") {
    return "bg-rose-500/15 text-rose-300 border border-rose-500/35";
  }
  return "bg-amber-500/15 text-amber-300 border border-amber-500/35";
}

function exitShortText(reason: GammaFlipExitReason): string {
  if (reason === "TRAILING_STOP") return "TRAIL";
  if (reason === "TAKE_PROFIT") return "TP +150%";
  if (reason === "STOP_LOSS") return "SL -35%";
  if (reason === "TIME_STOP") return "45m TIME";
  return "EOD";
}

function subtractMonthsIso(endIso: string, months: number): string {
  const [y, m, d] = endIso.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1 - months, d));
  return dt.toISOString().slice(0, 10);
}

export default function HistoricalGammaFlipPage() {
  const { config, updateConfig } = useGammaFlipConfig();

  const [rangePreset, setRangePreset] = useState<RangePreset>("ALL");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [enforceKillSwitch, setEnforceKillSwitch] = useState<boolean>(true);
  const [btData, setBtData] = useState<GammaFlipBacktestResponse | null>(null);
  const [btLoading, setBtLoading] = useState<boolean>(true);
  const [btError, setBtError] = useState<string | null>(null);
  const [tradeFilter, setTradeFilter] = useState<TradeFilter>("ALL");
  const [selectedPeriod, setSelectedPeriod] = useState<string | null>(null);
  const [showAllTrades, setShowAllTrades] = useState<boolean>(false);

  const runBacktest = useCallback(
    async (overrideStart?: string, overrideEnd?: string) => {
      setBtLoading(true);
      setBtError(null);
      const sDate = overrideStart !== undefined ? overrideStart : startDate;
      const eDate = overrideEnd !== undefined ? overrideEnd : endDate;
      try {
        const res = await fetch(`${API_BASE}/api/gamma-flip/backtest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ticker: "SPX",
            start_date: sDate || null,
            end_date: eDate || null,
            window_start_cst: config.windowStart,
            window_end_cst: config.windowEnd,
            min_vix: config.minVix,
            delta_tier: config.deltaTier,
            max_entry_ask: config.maxEntryAsk,
            side_mode: config.sideMode,
            max_spread_pct: config.maxSpreadPct,
            require_vix_gate: config.requireVixGate,
            require_liquidity_guard: config.requireLiquidityGuard,
            require_fresh_flip: config.requireFreshFlip,
            require_strong_close: config.requireStrongClose,
            require_wall_room: config.requireWallRoom,
            skip_fomc: config.skipFomc,
            require_active_open: config.requireActiveOpen,
            require_pos_gex_iv_guard: config.requirePosGexIvGuard,
            require_range_extreme: config.requireRangeExtreme,
            require_below_50dma: config.requireBelow50Dma,
            fill_delay_minutes: config.fillDelayMinutes,
            enforce_kill_switch: enforceKillSwitch,
          }),
        });
        if (!res.ok) {
          const text = await res.text();
          throw new Error(`Backtest HTTP ${res.status}: ${text}`);
        }
        const json = (await res.json()) as GammaFlipBacktestResponse;
        setBtData(json);
        setSelectedPeriod((prev) =>
          prev &&
          (json.monthly.some((m) => m.period === prev) ||
            json.yearly.some((y) => y.period === prev))
            ? prev
            : null
        );
        if (!sDate && json.available_start_date) setStartDate(json.available_start_date);
        if (!eDate && json.available_end_date) setEndDate(json.available_end_date);
      } catch (err) {
        setBtError(err instanceof Error ? err.message : "Failed to run historical backtest.");
      } finally {
        setBtLoading(false);
      }
    },
    [startDate, endDate, config, enforceKillSwitch]
  );

  useEffect(() => {
    void runBacktest();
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
      if (selectedPeriod && !t.date.startsWith(selectedPeriod)) return false;
      if (tradeFilter === "WINS") return t.is_win;
      if (tradeFilter === "LOSSES") return !t.is_win;
      if (tradeFilter === "CALL") return t.right === "C";
      if (tradeFilter === "PUT") return t.right === "P";
      if (
        tradeFilter === "TRAILING_STOP" ||
        tradeFilter === "TAKE_PROFIT" ||
        tradeFilter === "TIME_STOP" ||
        tradeFilter === "STOP_LOSS"
      ) {
        return t.exit_reason === tradeFilter;
      }
      return true;
    });
  }, [btData, tradeFilter, selectedPeriod]);

  const visibleTrades = showAllTrades ? filteredTrades : filteredTrades.slice(0, 40);

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <LineChart className="h-5 w-5 text-sky-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Historical Dealer Gamma-Flip Core Scalp ({TIER_SHORT[config.deltaTier]} •{" "}
              {config.windowStart}–{config.windowEnd} CST •{" "}
              {config.maxEntryAsk != null ? `Cap ≤$${config.maxEntryAsk}` : "Uncapped"})
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            5-Year (2022–2026) causal 1-minute ThetaData SPX Core Scalp backtest: exact Ask entry →
            exact Bid exit with locked <strong>-35% SL</strong>,{" "}
            <strong>Trail +40% arm / 20% pullback / +15% floor</strong>,{" "}
            <strong>+150% Hard TP</strong>, and <strong>45m Time Stop</strong> ($2.60 round-trip
            commission).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/gamma-flip"
            className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
          >
            <ArrowLeftRight className="h-3.5 w-3.5" />
            Live Scalp Desk
          </Link>
          <Link
            href="/simulated-gamma-flip"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-500/50 hover:text-white transition-colors"
          >
            <FastForward className="h-3.5 w-3.5 text-sky-400" />
            Simulated Scalp
          </Link>
        </div>
      </div>

      {/* Synced Controls Bar */}
      <GammaFlipControlsBar config={config} onChange={updateConfig} showExecutionTuning />

      {/* Backtest Main Container */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="text-xs font-bold tracking-wider text-slate-200 uppercase">
            Built-In 5-Year Core Scalp Backtest (1x/Day • -35% SL • Trail +40%/20% • +150% TP • 45m)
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
                  {p === "ALL" ? "5Y (ALL)" : p}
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
            {/* Top 8 Institutional Core Scalp KPI Cards */}
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 lg:grid-cols-8 font-mono-num">
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Natural P&amp;L</div>
                <div
                  className={`mt-0.5 text-sm font-bold ${
                    btData.summary.total_natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {fmtUsd(btData.summary.total_natural_pnl)}
                </div>
                <div className="text-[10px] text-slate-500">
                  Avg {fmtUsd(btData.summary.avg_trade_natural_pnl)}/tr
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Limit Entry P&amp;L</div>
                <div
                  className={`mt-0.5 text-sm font-bold ${
                    btData.summary.total_limit_pnl >= 0 ? "text-emerald-300" : "text-rose-400"
                  }`}
                >
                  {fmtUsd(btData.summary.total_limit_pnl)}
                </div>
                <div className="text-[10px] text-slate-500">Mid + 25% sprd</div>
              </div>

              <div className="rounded border border-sky-500/30 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-sky-400 uppercase">Equal-$1k Risk</div>
                <div
                  className={`mt-0.5 text-sm font-bold ${
                    btData.summary.total_equal_1k_pnl >= 0 ? "text-sky-300" : "text-rose-400"
                  }`}
                >
                  {fmtUsd(btData.summary.total_equal_1k_pnl)}
                </div>
                <div className="text-[10px] text-slate-500">
                  Avg ROI {btData.summary.avg_roi_pct >= 0 ? "+" : ""}
                  {btData.summary.avg_roi_pct.toFixed(1)}%
                </div>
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
                <div className="text-[10px] text-slate-500 uppercase">Max DD / SL Risk</div>
                <div className="mt-0.5 text-sm font-bold text-rose-400">
                  -{fmtUsd(btData.summary.max_drawdown).replace("+", "")}
                </div>
                <div className="text-[10px] text-slate-500">
                  Avg SL Risk ${btData.summary.avg_sl_risk_contract.toFixed(0)}
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Avg Hold / Yrs+</div>
                <div className="mt-0.5 text-sm font-bold text-emerald-300">
                  {btData.summary.avg_hold_minutes.toFixed(1)}m • {btData.summary.profitable_years}/
                  {btData.summary.total_years} Yrs
                </div>
                <div className="text-[10px] text-slate-500">
                  {btData.summary.green_months}/{btData.summary.total_months} Green Mos
                </div>
              </div>
            </div>

            {/* Exit Reason Breakdown Strip (Clickable Filters!) */}
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-5 font-mono-num text-xs">
              {(
                [
                  {
                    key: "TRAILING_STOP" as TradeFilter,
                    label: "Trailing Stops (+40%/20%)",
                    count: btData.summary.trailing_stops,
                    cls: "border-emerald-500/35 bg-emerald-500/8 text-emerald-300",
                  },
                  {
                    key: "TAKE_PROFIT" as TradeFilter,
                    label: "Hard Take Profits (+150%)",
                    count: btData.summary.take_profits,
                    cls: "border-emerald-400/40 bg-emerald-500/12 text-emerald-200",
                  },
                  {
                    key: "TIME_STOP" as TradeFilter,
                    label: "45m Time Stops",
                    count: btData.summary.time_stops,
                    cls: "border-amber-500/35 bg-amber-500/8 text-amber-300",
                  },
                  {
                    key: "STOP_LOSS" as TradeFilter,
                    label: "Strict Stop Losses (-35%)",
                    count: btData.summary.stop_losses,
                    cls: "border-rose-500/35 bg-rose-500/8 text-rose-300",
                  },
                  {
                    key: "ALL" as TradeFilter,
                    label: "EOD Flattens (14:45 CST)",
                    count: btData.summary.eod_flattens,
                    cls: "border-slate-700 bg-[#070b11] text-slate-300",
                  },
                ] as const
              ).map((item) => {
                const pct =
                  btData.summary.total_trades > 0
                    ? ((100 * item.count) / btData.summary.total_trades).toFixed(1)
                    : "0.0";
                const active = item.key !== "ALL" && tradeFilter === item.key;
                return (
                  <button
                    key={item.label}
                    type="button"
                    onClick={() =>
                      setTradeFilter(active ? "ALL" : item.key)
                    }
                    className={`rounded border p-2 text-left transition-colors ${
                      active ? "ring-1 ring-sky-400 border-sky-400 bg-sky-500/15 text-sky-200" : item.cls
                    }`}
                  >
                    <div className="text-[10px] uppercase opacity-80">{item.label}</div>
                    <div className="mt-0.5 text-sm font-bold">
                      {item.count}{" "}
                      <span className="text-[11px] font-normal opacity-80">({pct}%)</span>
                    </div>
                  </button>
                );
              })}
            </div>

            {/* Side Breakdown (Long Call vs Long Put) */}
            <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2 font-mono-num text-xs">
              <div className="rounded border border-emerald-500/30 bg-[#070b11] p-3 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-[10px] font-bold uppercase text-emerald-300">
                    Long Call Scalps (Upward Gamma-Flip Reclaim)
                  </div>
                  <div className="mt-0.5 text-slate-200">
                    {btData.summary.long_call.trades} trades •{" "}
                    {btData.summary.long_call.win_rate_pct.toFixed(1)}% WR • Avg Ask $
                    {btData.summary.long_call.avg_entry_ask.toFixed(2)} • ROI{" "}
                    {btData.summary.long_call.avg_roi_pct >= 0 ? "+" : ""}
                    {btData.summary.long_call.avg_roi_pct.toFixed(1)}% • PF{" "}
                    {btData.summary.long_call.profit_factor.toFixed(2)} • t{" "}
                    {btData.summary.long_call.t_stat >= 0 ? "+" : ""}
                    {btData.summary.long_call.t_stat.toFixed(2)}
                  </div>
                </div>
                <div
                  className={`text-sm font-bold ${
                    btData.summary.long_call.natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {fmtUsd(btData.summary.long_call.natural_pnl)}
                </div>
              </div>

              <div className="rounded border border-rose-500/30 bg-[#070b11] p-3 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-[10px] font-bold uppercase text-rose-300">
                    Long Put Scalps (Downward Gamma-Flip Break)
                  </div>
                  <div className="mt-0.5 text-slate-200">
                    {btData.summary.long_put.trades} trades •{" "}
                    {btData.summary.long_put.win_rate_pct.toFixed(1)}% WR • Avg Ask $
                    {btData.summary.long_put.avg_entry_ask.toFixed(2)} • ROI{" "}
                    {btData.summary.long_put.avg_roi_pct >= 0 ? "+" : ""}
                    {btData.summary.long_put.avg_roi_pct.toFixed(1)}% • PF{" "}
                    {btData.summary.long_put.profit_factor.toFixed(2)} • t{" "}
                    {btData.summary.long_put.t_stat >= 0 ? "+" : ""}
                    {btData.summary.long_put.t_stat.toFixed(2)}
                  </div>
                </div>
                <div
                  className={`text-sm font-bold ${
                    btData.summary.long_put.natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {fmtUsd(btData.summary.long_put.natural_pnl)}
                </div>
              </div>
            </div>

            {/* Equity Curve */}
            <Last30mEquityChart
              points={btData.equity_curve}
              fallbackStrategyLabel="Gamma-Flip Scalp"
              limitSeriesLabel="Limit Entry (Mid+25%)"
              naturalSeriesLabel="Natural Ask→Bid Fill"
              dailyTitle="Daily Scalp Net P&L (Natural Ask→Bid, 1 Contract)"
            />

            {/* Yearly Breakdown (Clickable to Filter) */}
            {btData.yearly.length > 0 && (
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <h3 className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
                    Calendar-Year Scalp P&amp;L Breakdown (Click Year to Filter)
                  </h3>
                  {selectedPeriod && (
                    <button
                      type="button"
                      onClick={() => setSelectedPeriod(null)}
                      className="text-[11px] font-semibold text-sky-300 hover:underline"
                    >
                      Clear Filter ({selectedPeriod})
                    </button>
                  )}
                </div>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5 font-mono-num">
                  {btData.yearly.map((y) => {
                    const active = selectedPeriod === y.period;
                    const wr = y.trades > 0 ? ((100 * y.wins) / y.trades).toFixed(0) : "0";
                    return (
                      <button
                        key={y.period}
                        type="button"
                        onClick={() => setSelectedPeriod(active ? null : y.period)}
                        className={`rounded border p-2.5 text-left transition-colors ${
                          active
                            ? "border-sky-400 bg-sky-500/20"
                            : y.natural_pnl >= 0
                              ? "border-emerald-500/35 bg-emerald-500/8 hover:border-emerald-400/60"
                              : "border-rose-500/35 bg-rose-500/8 hover:border-rose-400/60"
                        }`}
                      >
                        <div className="flex items-center justify-between text-[11px] text-slate-300">
                          <span className="font-bold text-white">{y.period}</span>
                          <span>
                            {y.trades} tr • {wr}% WR
                          </span>
                        </div>
                        <div
                          className={`mt-1 text-sm font-bold ${
                            y.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                          }`}
                        >
                          {fmtUsd(y.natural_pnl)}
                        </div>
                        <div className="text-[10px] text-slate-400">
                          Lim {fmtUsd(y.limit_pnl)}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Clickable Monthly Breakdown */}
            {btData.monthly.length > 0 && (
              <div className="space-y-2">
                <h3 className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
                  Monthly Scalp P&amp;L Breakdown (Click Month to Filter)
                </h3>
                <div className="grid grid-cols-3 gap-1.5 sm:grid-cols-6 lg:grid-cols-10 font-mono-num">
                  {btData.monthly.map((m) => {
                    const active = selectedPeriod === m.period;
                    return (
                      <button
                        key={m.period}
                        type="button"
                        onClick={() => setSelectedPeriod(active ? null : m.period)}
                        className={`rounded border p-1.5 text-left transition-colors ${
                          active
                            ? "border-sky-400 bg-sky-500/20"
                            : m.natural_pnl >= 0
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
                            m.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                          }`}
                        >
                          {fmtUsd(m.natural_pnl)}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Historical Scalp Trade Log */}
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
                  Historical Scalp Trade Log ({filteredTrades.length} trades)
                </h3>
                <div className="inline-flex flex-wrap rounded-md border border-slate-800 bg-[#070b11] p-0.5">
                  {(
                    [
                      ["ALL", "All"],
                      ["WINS", "Wins"],
                      ["LOSSES", "Losses"],
                      ["CALL", "Call"],
                      ["PUT", "Put"],
                      ["TRAILING_STOP", "Trail"],
                      ["TAKE_PROFIT", "TP"],
                      ["TIME_STOP", "45m"],
                      ["STOP_LOSS", "SL"],
                    ] as Array<[TradeFilter, string]>
                  ).map(([key, lbl]) => (
                    <button
                      key={key}
                      type="button"
                      onClick={() => setTradeFilter(key)}
                      className={`rounded px-2 py-0.5 text-[10px] font-bold uppercase ${
                        tradeFilter === key
                          ? "bg-sky-500/20 text-sky-300"
                          : "text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      {lbl}
                    </button>
                  ))}
                </div>
              </div>

              <div className="overflow-x-auto rounded-md border border-slate-800">
                <table className="w-full text-left font-mono-num text-[11px]">
                  <thead className="bg-[#070b11] text-[10px] uppercase text-slate-400 border-b border-slate-800">
                    <tr>
                      <th className="px-2.5 py-2">Date</th>
                      <th className="px-2.5 py-2">Fill → Exit CST</th>
                      <th className="px-2.5 py-2 text-right">Hold</th>
                      <th className="px-2.5 py-2">Side</th>
                      <th className="px-2.5 py-2">Contract</th>
                      <th className="px-2.5 py-2 text-right">Ask → Bid</th>
                      <th className="px-2.5 py-2 text-right">Peak</th>
                      <th className="px-2.5 py-2">Exit Reason</th>
                      <th className="px-2.5 py-2 text-right">Nat P&amp;L</th>
                      <th className="px-2.5 py-2 text-right">ROI%</th>
                      <th className="px-2.5 py-2 text-right">Cum P&amp;L</th>
                      <th className="px-2.5 py-2 text-center">Sim</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70">
                    {visibleTrades.map((t) => (
                      <tr key={`${t.date}-${t.fill_time_cst}`} className="hover:bg-slate-800/35">
                        <td className="px-2.5 py-1.5 text-slate-200 font-semibold">{t.date}</td>
                        <td className="px-2.5 py-1.5 text-slate-400">
                          {t.fill_time_cst.replace(" CST", "")} →{" "}
                          {t.exit_time_cst.replace(" CST", "")}
                        </td>
                        <td className="px-2.5 py-1.5 text-right text-slate-300">
                          {t.hold_minutes}m
                        </td>
                        <td className="px-2.5 py-1.5">
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                              t.right === "C"
                                ? "bg-emerald-500/15 text-emerald-300"
                                : "bg-rose-500/15 text-rose-300"
                            }`}
                          >
                            {t.right === "C" ? "CALL" : "PUT"}
                          </span>
                        </td>
                        <td className="px-2.5 py-1.5 text-white">
                          {fmtStrike(t.strike)}
                          {t.right}{" "}
                          <span className="text-slate-400">
                            ({Math.round(Math.abs(t.delta) * 100)}Δ)
                          </span>
                        </td>
                        <td className="px-2.5 py-1.5 text-right text-sky-300">
                          ${t.entry_ask.toFixed(2)} → ${t.exit_bid.toFixed(2)}
                        </td>
                        <td className="px-2.5 py-1.5 text-right text-slate-400">
                          ${t.peak_bid.toFixed(2)}
                        </td>
                        <td className="px-2.5 py-1.5">
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${exitBadgeClass(
                              t.exit_reason
                            )}`}
                          >
                            {exitShortText(t.exit_reason)}
                          </span>
                        </td>
                        <td
                          className={`px-2.5 py-1.5 text-right font-bold ${
                            t.natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                          }`}
                        >
                          {fmtUsd(t.natural_pnl)}
                        </td>
                        <td
                          className={`px-2.5 py-1.5 text-right ${
                            t.roi_pct >= 0 ? "text-emerald-300" : "text-rose-300"
                          }`}
                        >
                          {t.roi_pct >= 0 ? "+" : ""}
                          {t.roi_pct.toFixed(0)}%
                        </td>
                        <td
                          className={`px-2.5 py-1.5 text-right ${
                            t.cumulative_natural_pnl >= 0 ? "text-slate-200" : "text-rose-300"
                          }`}
                        >
                          {fmtUsd(t.cumulative_natural_pnl)}
                        </td>
                        <td className="px-2.5 py-1.5 text-center">
                          <Link
                            href={`/simulated-gamma-flip?date=${t.date}`}
                            className="inline-flex items-center gap-0.5 rounded border border-slate-700 bg-[#070b11] px-1.5 py-0.5 text-[10px] font-semibold text-sky-300 hover:border-sky-500/50 hover:text-white"
                          >
                            Replay
                          </Link>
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
