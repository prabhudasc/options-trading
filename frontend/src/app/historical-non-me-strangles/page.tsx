"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { FastForward, LineChart, Zap } from "lucide-react";
import type {
  NonMeStrangleBacktestResponse,
  NonMeStrangleE2Structure,
  NonMeStranglePreset,
  NonMeStrangleTrancheMode,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  return `${v >= 0 ? "+" : "-"}$${Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
}

export default function HistoricalNonMeStranglePage() {
  const [startDate, setStartDate] = useState("2024-01-01");
  const [endDate, setEndDate] = useState("2026-12-31");
  const [preset, setPreset] = useState<NonMeStranglePreset>("RETAIL_CAP");
  const [trancheMode, setTrancheMode] = useState<NonMeStrangleTrancheMode>("ALL");
  const [e2Override, setE2Override] = useState<"DEFAULT" | NonMeStrangleE2Structure>("DEFAULT");
  const [enforceKillSwitch, setEnforceKillSwitch] = useState(true);
  const [outcomeFilter, setOutcomeFilter] = useState<"ALL" | "WIN" | "LOSS">("ALL");
  const [selectedMonth, setSelectedMonth] = useState<string | null>(null);

  const [data, setData] = useState<NonMeStrangleBacktestResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runBacktest = useCallback(async () => {
    setLoading(true);
    setError(null);
    setSelectedMonth(null);
    try {
      const res = await fetch(`${API_BASE}/api/non-me-strangle/backtest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: "SPX",
          start_date: startDate,
          end_date: endDate,
          preset,
          tranche_mode: trancheMode,
          e2_structure_override: e2Override === "DEFAULT" ? null : e2Override,
          enforce_kill_switch: enforceKillSwitch,
        }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      const json: NonMeStrangleBacktestResponse = await res.json();
      setData(json);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Backtest failed");
    } finally {
      setLoading(false);
    }
  }, [startDate, endDate, preset, trancheMode, e2Override, enforceKillSwitch]);

  useEffect(() => {
    runBacktest();
  }, [runBacktest]);

  const filteredTrades = useMemo(() => {
    if (!data) return [];
    return data.trades.filter((t) => {
      if (selectedMonth && !t.date.startsWith(selectedMonth)) return false;
      if (outcomeFilter === "WIN" && !t.win) return false;
      if (outcomeFilter === "LOSS" && t.win) return false;
      return true;
    });
  }, [data, selectedMonth, outcomeFilter]);

  const eqPath = useMemo(() => {
    if (!data || data.equity_curve.length < 2) return "";
    const vals = data.equity_curve.map((p) => p.cumulative_natural_pnl);
    const minV = Math.min(0, ...vals);
    const maxV = Math.max(100, ...vals);
    const span = Math.max(1, maxV - minV);
    return data.equity_curve
      .map((p, i) => {
        const x = (i / (data.equity_curve.length - 1)) * 800;
        const y = 170 - ((p.cumulative_natural_pnl - minV) / span) * 150;
        return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");
  }, [data]);

  return (
    <div className="min-h-screen bg-[#0a0c10] text-zinc-100 p-4 md:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800/80 pb-4">
        <div>
          <div className="flex items-center gap-2.5">
            <LineChart className="h-6 w-6 text-emerald-400" />
            <h1 className="text-xl md:text-2xl font-bold tracking-tight">
              Historical Long Strangles (Non-ME)
            </h1>
          </div>
          <p className="text-xs md:text-sm text-zinc-400 mt-1">
            3-Year Forensic Backtest · Strict Natural Ask→Bid Fills &amp; COB Limit · Both Sniper Retail-Cap (≤$1,200) &amp; Sniper Apex
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/non-me-strangles" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <Zap className="h-3.5 w-3.5 text-fuchsia-400" />
            Live
          </Link>
          <Link href="/simulated-non-me-strangles" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <FastForward className="h-3.5 w-3.5 text-amber-400" />
            Simulated
          </Link>
        </div>
      </div>

      {/* Filter Bar */}
      <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 flex flex-wrap items-end gap-3">
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">Preset</label>
          <div className="flex items-center rounded-lg border border-zinc-700 bg-zinc-950 p-0.5">
            <button
              onClick={() => setPreset("RETAIL_CAP")}
              className={`px-3 py-1 text-xs font-semibold rounded-md ${
                preset === "RETAIL_CAP" ? "bg-fuchsia-600 text-white" : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              Sniper Retail-Cap (≤$1,200)
            </button>
            <button
              onClick={() => setPreset("APEX")}
              className={`px-3 py-1 text-xs font-semibold rounded-md ${
                preset === "APEX" ? "bg-amber-600 text-white" : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              Sniper Apex (75% WR)
            </button>
          </div>
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">Start Date</label>
          <input
            type="date"
            value={startDate}
            onChange={(e) => setStartDate(e.target.value)}
            className="rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs font-mono"
          />
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">End Date</label>
          <input
            type="date"
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
            className="rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs font-mono"
          />
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">Tranche</label>
          <select
            value={trancheMode}
            onChange={(e) => setTrancheMode(e.target.value as NonMeStrangleTrancheMode)}
            className="rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs"
          >
            <option value="ALL">All (E1 + E2)</option>
            <option value="E1_0900_PW_BREAK">E1 · 09:00 Put-Wall</option>
            <option value="E2_1430_TERM_DISC">E2 · 14:30 Term-Disc</option>
          </select>
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">E2 Structure</label>
          <select
            value={e2Override}
            onChange={(e) => setE2Override(e.target.value as "DEFAULT" | NonMeStrangleE2Structure)}
            className="rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs"
          >
            <option value="DEFAULT">Preset Default</option>
            <option value="STRANGLE_30D">30Δ Strangle</option>
            <option value="STRANGLE_35D">35Δ Strangle</option>
            <option value="STRADDLE_ATM">ATM Straddle</option>
          </select>
        </div>
        <label className="inline-flex items-center gap-2 rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs cursor-pointer select-none">
          <input
            type="checkbox"
            checked={enforceKillSwitch}
            onChange={(e) => setEnforceKillSwitch(e.target.checked)}
            className="accent-emerald-500"
          />
          <span>Enforce Rolling 10t Kill Switch</span>
        </label>
        <button
          onClick={runBacktest}
          disabled={loading}
          className="rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 px-4 py-1.5 text-xs font-semibold text-white"
        >
          {loading ? "Running..." : "Run Backtest"}
        </button>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-300">{error}</div>
      )}

      {data && (
        <>
          {/* Rolling 10t Kill Switch Status Strip */}
          {data.kill_switch && (
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex flex-wrap items-center gap-3">
                <span className="font-semibold text-zinc-200">
                  Rolling 10t Kill Switch ({data.enforce_kill_switch ? "ENFORCED" : "OFF · SHADOW ONLY"}):
                </span>
                {data.kill_switch.tranches.map((kt) => (
                  <span key={kt.tranche} className="font-mono text-zinc-300">
                    {kt.tranche === "E1_0900_PW_BREAK" ? "E1" : "E2"}{" "}
                    <span className={kt.status === "ARMED" ? "text-emerald-400" : "text-rose-400"}>
                      {kt.status}
                    </span>{" "}
                    ({kt.trades_in_window}/10t · {fmtUsd(kt.rolling_nat_pnl)} · {kt.rolling_win_rate_pct.toFixed(0)}%)
                  </span>
                ))}
              </div>
              <span className="font-mono text-zinc-400">
                Trips: {data.summary.kill_switch_trips ?? 0} · Blocked: {data.summary.kill_switch_blocked_trades ?? 0}t
              </span>
            </div>
          )}

          {/* KPI Strip */}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Total Natural P&amp;L</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.summary.total_nat_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {fmtUsd(data.summary.total_nat_pnl)}
              </div>
              <div className="text-xs text-zinc-400 font-mono">
                ROI {data.summary.roi_nat_pct >= 0 ? "+" : ""}{data.summary.roi_nat_pct.toFixed(1)}% · COB {fmtUsd(data.summary.total_cob_pnl)}
              </div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Win Rate / Trades</div>
              <div className="text-lg font-bold font-mono mt-1 text-emerald-400">
                {data.summary.win_rate_pct.toFixed(1)}%
              </div>
              <div className="text-xs text-zinc-400 font-mono">
                {data.summary.wins}W / {data.summary.losses}L ({data.summary.total_trades}t)
              </div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Profit Factor / t-stat</div>
              <div className="text-lg font-bold font-mono mt-1 text-fuchsia-300">
                PF {data.summary.profit_factor_nat.toFixed(2)}
              </div>
              <div className="text-xs text-zinc-400 font-mono">
                t = {data.summary.t_stat_nat >= 0 ? "+" : ""}{data.summary.t_stat_nat.toFixed(2)}
              </div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Max DD / Max LS</div>
              <div className="text-lg font-bold font-mono mt-1 text-rose-400">
                {fmtUsd(data.summary.max_drawdown_nat)}
              </div>
              <div className="text-xs text-zinc-400 font-mono">
                Max Streak: {data.summary.max_losing_streak}L · {data.summary.green_months}/{data.summary.total_months} Green Mo
              </div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Avg / Max Debit</div>
              <div className="text-lg font-bold font-mono mt-1">
                ${data.summary.avg_debit_nat.toFixed(0)}
              </div>
              <div className="text-xs text-zinc-400 font-mono">
                Max ${data.summary.max_debit_nat.toFixed(0)} / ct
              </div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Per-Tranche Split</div>
              <div className="text-xs font-mono mt-1 text-zinc-200">
                E1: {data.summary.e1_trades}t · {data.summary.e1_win_rate_pct.toFixed(0)}% · {fmtUsd(data.summary.e1_nat_pnl)}
              </div>
              <div className="text-xs font-mono text-zinc-400">
                E2: {data.summary.e2_trades}t · {data.summary.e2_win_rate_pct.toFixed(0)}% · {fmtUsd(data.summary.e2_nat_pnl)}
              </div>
            </div>
          </div>

          {/* Equity Curve + Yearly Breakdown */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            <div className="lg:col-span-2 rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-2">
              <div className="text-sm font-bold">Cumulative Natural P&amp;L Equity Curve (1 Contract)</div>
              <svg viewBox="0 0 800 180" className="w-full h-44 bg-zinc-950/80 rounded-lg border border-zinc-800">
                <path d={eqPath} fill="none" stroke="#34d399" strokeWidth="2.2" />
              </svg>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-2">
              <div className="text-sm font-bold">Yearly P&amp;L Breakdown</div>
              <div className="space-y-2">
                {data.yearly_pnl.map((y) => (
                  <div key={y.period} className="flex items-center justify-between rounded-lg bg-zinc-950/70 border border-zinc-800 px-3 py-2 text-xs font-mono">
                    <span className="font-bold text-zinc-200">{y.period}</span>
                    <span className="text-zinc-400">{y.wins}/{y.trades} ({y.trades ? ((y.wins / y.trades) * 100).toFixed(0) : 0}%)</span>
                    <span className={y.natural_pnl >= 0 ? "text-emerald-400 font-bold" : "text-rose-400 font-bold"}>
                      {fmtUsd(y.natural_pnl)}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* Clickable Monthly Breakdown */}
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-3">
            <div className="flex items-center justify-between">
              <div className="text-sm font-bold">Monthly P&amp;L Breakdown (Click Month to Filter Blotter)</div>
              {selectedMonth && (
                <button
                  onClick={() => setSelectedMonth(null)}
                  className="text-xs text-fuchsia-400 hover:underline"
                >
                  Clear Month Filter ({selectedMonth})
                </button>
              )}
            </div>
            <div className="grid grid-cols-3 sm:grid-cols-6 lg:grid-cols-9 gap-2">
              {data.monthly_pnl.map((m) => (
                <button
                  key={m.period}
                  onClick={() => setSelectedMonth((prev) => (prev === m.period ? null : m.period))}
                  className={`rounded-lg border p-2 text-left text-xs font-mono transition ${
                    selectedMonth === m.period
                      ? "border-fuchsia-400 bg-fuchsia-500/20"
                      : m.natural_pnl >= 0
                      ? "border-emerald-500/30 bg-emerald-500/10 hover:bg-emerald-500/15"
                      : "border-rose-500/30 bg-rose-500/10 hover:bg-rose-500/15"
                  }`}
                >
                  <div className="text-[10px] text-zinc-400">{m.period}</div>
                  <div className={`font-bold ${m.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                    {fmtUsd(m.natural_pnl)}
                  </div>
                  <div className="text-[10px] text-zinc-500">{m.wins}/{m.trades}W</div>
                </button>
              ))}
            </div>
          </div>

          {/* Settled Trade Blotter */}
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-sm font-bold">
                Settled Non-ME Long Strangle Blotter ({filteredTrades.length} trades)
              </div>
              <div className="flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-950 p-0.5 text-xs">
                {(["ALL", "WIN", "LOSS"] as const).map((f) => (
                  <button
                    key={f}
                    onClick={() => setOutcomeFilter(f)}
                    className={`px-2.5 py-1 rounded-md font-semibold ${
                      outcomeFilter === f ? "bg-zinc-700 text-white" : "text-zinc-400 hover:text-zinc-200"
                    }`}
                  >
                    {f}
                  </button>
                ))}
              </div>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-xs font-mono border-collapse">
                <thead>
                  <tr className="border-b border-zinc-800 text-zinc-400 text-left">
                    <th className="py-2 pr-3">Date</th>
                    <th className="py-2 pr-3">Tranche</th>
                    <th className="py-2 pr-3">Structure &amp; Legs</th>
                    <th className="py-2 pr-3">Entry / Exit</th>
                    <th className="py-2 pr-3">Debit (Nat)</th>
                    <th className="py-2 pr-3">Exit Reason</th>
                    <th className="py-2 pr-3">MFE%</th>
                    <th className="py-2 pr-3 text-right">Natural P&amp;L</th>
                    <th className="py-2 text-right">COB P&amp;L</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredTrades.map((t, idx) => (
                    <tr key={`${t.date}-${t.tranche}-${idx}`} className="border-b border-zinc-800/60 hover:bg-zinc-800/30">
                      <td className="py-2 pr-3 text-zinc-200">{t.date}</td>
                      <td className="py-2 pr-3 text-zinc-300">{t.tranche === "E1_0900_PW_BREAK" ? "E1 · 09:00" : "E2 · 14:30"}</td>
                      <td className="py-2 pr-3 text-zinc-200">
                        Buy {t.put_strike}P / Buy {t.call_strike}C{" "}
                        <span className="text-zinc-500">({t.structure_label})</span>
                      </td>
                      <td className="py-2 pr-3 text-zinc-400">{t.entry_time_cst} → {t.exit_time_cst}</td>
                      <td className="py-2 pr-3 text-zinc-300">${t.debit_nat_usd.toFixed(0)}</td>
                      <td className="py-2 pr-3 text-zinc-400">{t.exit_reason}</td>
                      <td className="py-2 pr-3 text-zinc-400">+{t.mfe_nat_pct.toFixed(0)}%</td>
                      <td className={`py-2 pr-3 text-right font-bold ${t.nat_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                        {fmtUsd(t.nat_pnl)}
                      </td>
                      <td className={`py-2 text-right ${t.cob_pnl >= 0 ? "text-emerald-300/80" : "text-rose-300/80"}`}>
                        {fmtUsd(t.cob_pnl)}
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
