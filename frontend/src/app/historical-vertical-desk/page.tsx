"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { FastForward, Layers, LineChart } from "lucide-react";
import type { VerticalDeskBacktestResponse, VerticalDeskTrancheMode } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  return `${v >= 0 ? "+" : "-"}$${Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
}

export default function HistoricalVerticalDeskPage() {
  const [startDate, setStartDate] = useState("2024-01-01");
  const [endDate, setEndDate] = useState("2026-12-31");
  const [trancheMode, setTrancheMode] = useState<VerticalDeskTrancheMode>("ALL");
  const [outcomeFilter, setOutcomeFilter] = useState<"ALL" | "WIN" | "LOSS">("ALL");
  const [selectedMonth, setSelectedMonth] = useState<string | null>(null);
  const [data, setData] = useState<VerticalDeskBacktestResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runBacktest = useCallback(async () => {
    setLoading(true);
    setError(null);
    setSelectedMonth(null);
    try {
      const res = await fetch(`${API_BASE}/api/vertical-desk/backtest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ticker: "SPX", start_date: startDate, end_date: endDate, tranche_mode: trancheMode }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      setData(await res.json());
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Backtest failed");
    } finally {
      setLoading(false);
    }
  }, [startDate, endDate, trancheMode]);

  useEffect(() => { runBacktest(); }, [runBacktest]);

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
    const span = Math.max(1, Math.max(100, ...vals) - minV);
    return data.equity_curve
      .map((p, i) => `${i === 0 ? "M" : "L"}${((i / (data.equity_curve.length - 1)) * 800).toFixed(1)},${(170 - ((p.cumulative_natural_pnl - minV) / span) * 150).toFixed(1)}`)
      .join(" ");
  }, [data]);

  return (
    <div className="min-h-screen bg-[#0a0c10] text-zinc-100 p-4 md:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800/80 pb-4">
        <div>
          <div className="flex items-center gap-2.5">
            <LineChart className="h-6 w-6 text-emerald-400" />
            <h1 className="text-xl md:text-2xl font-bold tracking-tight">Historical Vertical Spread Desk (Clean All-4)</h1>
          </div>
          <p className="text-xs md:text-sm text-zinc-400 mt-1">
            3-Year Forensic Backtest · V1 Bull Call (09:30) + V2 Bear Call (12:00) + V3 Bear Put &amp; V4 Bull Put (13:30) · COB Limit &amp; Strict Natural Ask→Bid
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/vertical-desk" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <Layers className="h-3.5 w-3.5 text-emerald-400" /> Live
          </Link>
          <Link href="/simulated-vertical-desk" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <FastForward className="h-3.5 w-3.5 text-amber-400" /> Simulated
          </Link>
        </div>
      </div>

      <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 flex flex-wrap items-end gap-3">
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">Start Date</label>
          <input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} className="rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs font-mono" />
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">End Date</label>
          <input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} className="rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs font-mono" />
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">Tranche</label>
          <select value={trancheMode} onChange={(e) => setTrancheMode(e.target.value as VerticalDeskTrancheMode)} className="rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs">
            <option value="ALL">All (V1 + V2 + V3 + V4)</option>
            <option value="V1_0930_CALL_DEBIT">V1 · 09:30 Bull Call Debit</option>
            <option value="V2_1200_CALL_CREDIT">V2 · 12:00 Bear Call Credit</option>
            <option value="V3_1330_PUT_DEBIT">V3 · 13:30 Bear Put Debit</option>
            <option value="V4_1330_PUT_CREDIT">V4 · 13:30 Bull Put Credit</option>
          </select>
        </div>
        <button onClick={runBacktest} disabled={loading} className="rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 px-4 py-1.5 text-xs font-semibold text-white">
          {loading ? "Running..." : "Run Backtest"}
        </button>
      </div>

      {error && <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-300">{error}</div>}

      {data && (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Natural / COB P&amp;L</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.summary.total_nat_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {fmtUsd(data.summary.total_nat_pnl)}
              </div>
              <div className="text-xs text-zinc-400 font-mono">COB {fmtUsd(data.summary.total_cob_pnl)} · ROI +{data.summary.roi_nat_pct.toFixed(1)}%</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Win Rate / Trades</div>
              <div className="text-lg font-bold font-mono mt-1 text-emerald-400">{data.summary.win_rate_pct.toFixed(1)}%</div>
              <div className="text-xs text-zinc-400 font-mono">{data.summary.wins}W / {data.summary.losses}L ({data.summary.total_trades}t)</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Profit Factor / t-stat</div>
              <div className="text-lg font-bold font-mono mt-1 text-cyan-300">PF {data.summary.profit_factor_nat.toFixed(2)}</div>
              <div className="text-xs text-zinc-400 font-mono">COB PF {data.summary.profit_factor_cob.toFixed(2)} · t={data.summary.t_stat_nat >= 0 ? "+" : ""}{data.summary.t_stat_nat.toFixed(2)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Max DD / Green Mo</div>
              <div className="text-lg font-bold font-mono mt-1 text-rose-400">{fmtUsd(data.summary.max_drawdown_nat)}</div>
              <div className="text-xs text-zinc-400 font-mono">{data.summary.green_months}/{data.summary.total_months} Green Mo · LS {data.summary.max_losing_streak}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Avg Risk / Trade</div>
              <div className="text-lg font-bold font-mono mt-1">${data.summary.avg_risk_nat_usd.toFixed(0)}</div>
              <div className="text-xs text-zinc-400 font-mono">Avg Nat {fmtUsd(data.summary.avg_nat_pnl)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Per-Tranche Natural</div>
              <div className="text-[10px] font-mono text-zinc-200 mt-0.5">V1 CD: {data.summary.v1_trades}t · {data.summary.v1_win_rate_pct.toFixed(0)}% · {fmtUsd(data.summary.v1_nat_pnl)}</div>
              <div className="text-[10px] font-mono text-zinc-300">V2 CC: {data.summary.v2_trades}t · {data.summary.v2_win_rate_pct.toFixed(0)}% · {fmtUsd(data.summary.v2_nat_pnl)}</div>
              <div className="text-[10px] font-mono text-emerald-300">V3 PD: {data.summary.v3_trades}t · {data.summary.v3_win_rate_pct.toFixed(0)}% · {fmtUsd(data.summary.v3_nat_pnl)}</div>
              <div className="text-[10px] font-mono text-cyan-300">V4 PC: {data.summary.v4_trades}t · {data.summary.v4_win_rate_pct.toFixed(0)}% · {fmtUsd(data.summary.v4_nat_pnl)}</div>
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            <div className="lg:col-span-2 rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-2">
              <div className="text-sm font-bold">Cumulative Natural Ask→Bid Equity Curve (1 Contract)</div>
              <svg viewBox="0 0 800 180" className="w-full h-44 bg-zinc-950/80 rounded-lg border border-zinc-800">
                <path d={eqPath} fill="none" stroke="#10b981" strokeWidth="2.2" />
              </svg>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-2">
              <div className="text-sm font-bold">Yearly P&amp;L Breakdown (Natural)</div>
              <div className="space-y-2">
                {data.yearly_pnl.map((y) => (
                  <div key={y.period} className="flex items-center justify-between rounded-lg bg-zinc-950/70 border border-zinc-800 px-3 py-2 text-xs font-mono">
                    <span className="font-bold text-zinc-200">{y.period}</span>
                    <span className="text-zinc-400">{y.wins}/{y.trades} ({y.trades ? ((y.wins / y.trades) * 100).toFixed(0) : 0}%)</span>
                    <span className={y.natural_pnl >= 0 ? "text-emerald-400 font-bold" : "text-rose-400 font-bold"}>{fmtUsd(y.natural_pnl)}</span>
                  </div>
                ))}
              </div>
            </div>
          </div>

          <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-3">
            <div className="flex items-center justify-between">
              <div className="text-sm font-bold">Monthly P&amp;L Breakdown (Click Month to Filter Blotter)</div>
              {selectedMonth && <button onClick={() => setSelectedMonth(null)} className="text-xs text-emerald-400 hover:underline">Clear ({selectedMonth})</button>}
            </div>
            <div className="grid grid-cols-3 sm:grid-cols-6 lg:grid-cols-9 gap-2">
              {data.monthly_pnl.map((m) => (
                <button
                  key={m.period}
                  onClick={() => setSelectedMonth((p) => (p === m.period ? null : m.period))}
                  className={`rounded-lg border p-2 text-left text-xs font-mono transition ${
                    selectedMonth === m.period
                      ? "border-emerald-400 bg-emerald-500/20"
                      : m.natural_pnl >= 0
                      ? "border-emerald-500/30 bg-emerald-500/10 hover:bg-emerald-500/15"
                      : "border-rose-500/30 bg-rose-500/10 hover:bg-rose-500/15"
                  }`}
                >
                  <div className="text-[10px] text-zinc-400">{m.period}</div>
                  <div className={`font-bold ${m.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>{fmtUsd(m.natural_pnl)}</div>
                  <div className="text-[10px] text-zinc-500">{m.wins}/{m.trades}W</div>
                </button>
              ))}
            </div>
          </div>

          <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-sm font-bold">Settled Vertical Spread Blotter ({filteredTrades.length} trades)</div>
              <div className="flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-950 p-0.5 text-xs">
                {(["ALL", "WIN", "LOSS"] as const).map((f) => (
                  <button key={f} onClick={() => setOutcomeFilter(f)} className={`px-2.5 py-1 rounded-md font-semibold ${outcomeFilter === f ? "bg-zinc-700 text-white" : "text-zinc-400 hover:text-zinc-200"}`}>{f}</button>
                ))}
              </div>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-xs font-mono border-collapse">
                <thead>
                  <tr className="border-b border-zinc-800 text-zinc-400 text-left">
                    <th className="py-2 pr-3">Date</th>
                    <th className="py-2 pr-3">Tranche</th>
                    <th className="py-2 pr-3">Vertical Legs (10w)</th>
                    <th className="py-2 pr-3">Entry → Exit</th>
                    <th className="py-2 pr-3">Max Risk</th>
                    <th className="py-2 pr-3">Reason</th>
                    <th className="py-2 pr-3 text-right">COB P&amp;L</th>
                    <th className="py-2 text-right">Natural P&amp;L</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredTrades.map((t, idx) => (
                    <tr key={`${t.date}-${t.tranche}-${idx}`} className="border-b border-zinc-800/60 hover:bg-zinc-800/30">
                      <td className="py-2 pr-3 text-zinc-200">{t.date}</td>
                      <td className="py-2 pr-3 text-zinc-300">{t.tranche.slice(0, 2)} · {t.entry_time_cst}</td>
                      <td className="py-2 pr-3 text-zinc-200">
                        {t.order_side === "CREDIT"
                          ? `Sell ${t.short_strike}${t.option_type[0]} / Buy ${t.long_strike}${t.option_type[0]}`
                          : `Buy ${t.long_strike}${t.option_type[0]} / Sell ${t.short_strike}${t.option_type[0]}`}
                      </td>
                      <td className="py-2 pr-3 text-zinc-400">{t.entry_time_cst} → {t.exit_time_cst}</td>
                      <td className="py-2 pr-3 text-zinc-300">${t.max_risk_nat_usd.toFixed(0)}</td>
                      <td className="py-2 pr-3 text-zinc-400">{t.exit_reason}</td>
                      <td className={`py-2 pr-3 text-right ${t.cob_pnl >= 0 ? "text-emerald-300/80" : "text-rose-300/80"}`}>{fmtUsd(t.cob_pnl)}</td>
                      <td className={`py-2 text-right font-bold ${t.nat_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>{fmtUsd(t.nat_pnl)}</td>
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
