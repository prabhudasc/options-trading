"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { CalendarRange, FastForward, LineChart } from "lucide-react";
import type { CalendarDeskBacktestResponse, CalendarDeskTrancheMode } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  return `${v >= 0 ? "+" : "-"}$${Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
}

export default function HistoricalCalendarDeskPage() {
  const [startDate, setStartDate] = useState("2024-01-01");
  const [endDate, setEndDate] = useState("2026-12-31");
  const [trancheMode, setTrancheMode] = useState<CalendarDeskTrancheMode>("ALL");
  const [outcomeFilter, setOutcomeFilter] = useState<"ALL" | "WIN" | "LOSS">("ALL");
  const [selectedMonth, setSelectedMonth] = useState<string | null>(null);
  const [data, setData] = useState<CalendarDeskBacktestResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runBacktest = useCallback(async () => {
    setLoading(true);
    setError(null);
    setSelectedMonth(null);
    try {
      const res = await fetch(`${API_BASE}/api/calendar-desk/backtest`, {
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
    const vals = data.equity_curve.map((p) => p.cumulative_limit_pnl);
    const minV = Math.min(0, ...vals);
    const span = Math.max(1, Math.max(100, ...vals) - minV);
    return data.equity_curve
      .map((p, i) => `${i === 0 ? "M" : "L"}${((i / (data.equity_curve.length - 1)) * 800).toFixed(1)},${(170 - ((p.cumulative_limit_pnl - minV) / span) * 150).toFixed(1)}`)
      .join(" ");
  }, [data]);

  return (
    <div className="min-h-screen bg-[#0a0c10] text-zinc-100 p-4 md:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800/80 pb-4">
        <div>
          <div className="flex items-center gap-2.5">
            <LineChart className="h-6 w-6 text-emerald-400" />
            <h1 className="text-xl md:text-2xl font-bold tracking-tight">Historical Horizontal Calendar Desk (M-FULL)</h1>
          </div>
          <p className="text-xs md:text-sm text-zinc-400 mt-1">
            3-Year Forensic Backtest · H3 (09:00 OTM Put) + H4 (11:00 OTM Call) + H1 (13:00 ATM Call) · COB Limit &amp; Harsh 25%-Spread
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/calendar-desk" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <CalendarRange className="h-3.5 w-3.5 text-cyan-400" /> Live
          </Link>
          <Link href="/simulated-calendar-desk" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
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
          <select value={trancheMode} onChange={(e) => setTrancheMode(e.target.value as CalendarDeskTrancheMode)} className="rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs">
            <option value="ALL">All (H3 + H4 + H1)</option>
            <option value="H3_0900_OTM_PUT">H3 · 09:00 OTM Put</option>
            <option value="H4_1100_OTM_CALL">H4 · 11:00 OTM Call</option>
            <option value="H1_1300_ATM_CALL">H1 · 13:00 ATM Call</option>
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
              <div className="text-[11px] text-zinc-500">Total COB P&amp;L</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.summary.total_cob_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {fmtUsd(data.summary.total_cob_pnl)}
              </div>
              <div className="text-xs text-zinc-400 font-mono">ROI +{data.summary.roi_cob_pct.toFixed(1)}% · Harsh {fmtUsd(data.summary.total_harsh_pnl)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Win Rate / Trades</div>
              <div className="text-lg font-bold font-mono mt-1 text-emerald-400">{data.summary.win_rate_pct.toFixed(1)}%</div>
              <div className="text-xs text-zinc-400 font-mono">{data.summary.wins}W / {data.summary.losses}L ({data.summary.total_trades}t)</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Profit Factor / t-stat</div>
              <div className="text-lg font-bold font-mono mt-1 text-cyan-300">PF {data.summary.profit_factor_cob.toFixed(2)}</div>
              <div className="text-xs text-zinc-400 font-mono">Harsh PF {data.summary.profit_factor_harsh.toFixed(2)} · t={data.summary.t_stat_cob >= 0 ? "+" : ""}{data.summary.t_stat_cob.toFixed(2)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Max DD / Green Mo</div>
              <div className="text-lg font-bold font-mono mt-1 text-rose-400">{fmtUsd(data.summary.max_drawdown_cob)}</div>
              <div className="text-xs text-zinc-400 font-mono">{data.summary.green_months}/{data.summary.total_months} Green Mo · LS {data.summary.max_losing_streak}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Avg Debit / Trade</div>
              <div className="text-lg font-bold font-mono mt-1">${data.summary.avg_debit_usd.toFixed(0)}</div>
              <div className="text-xs text-zinc-400 font-mono">Avg P&amp;L {fmtUsd(data.summary.avg_cob_pnl)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Per-Tranche COB</div>
              <div className="text-[11px] font-mono text-zinc-200 mt-0.5">H3: {data.summary.h3_trades}t · {data.summary.h3_win_rate_pct.toFixed(0)}% · {fmtUsd(data.summary.h3_cob_pnl)}</div>
              <div className="text-[11px] font-mono text-zinc-300">H4: {data.summary.h4_trades}t · {data.summary.h4_win_rate_pct.toFixed(0)}% · {fmtUsd(data.summary.h4_cob_pnl)}</div>
              <div className="text-[11px] font-mono text-cyan-300">H1: {data.summary.h1_trades}t · {data.summary.h1_win_rate_pct.toFixed(0)}% · {fmtUsd(data.summary.h1_cob_pnl)}</div>
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            <div className="lg:col-span-2 rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-2">
              <div className="text-sm font-bold">Cumulative COB Limit Equity Curve (1 Contract)</div>
              <svg viewBox="0 0 800 180" className="w-full h-44 bg-zinc-950/80 rounded-lg border border-zinc-800">
                <path d={eqPath} fill="none" stroke="#22d3ee" strokeWidth="2.2" />
              </svg>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-2">
              <div className="text-sm font-bold">Yearly P&amp;L Breakdown</div>
              <div className="space-y-2">
                {data.yearly_pnl.map((y) => (
                  <div key={y.period} className="flex items-center justify-between rounded-lg bg-zinc-950/70 border border-zinc-800 px-3 py-2 text-xs font-mono">
                    <span className="font-bold text-zinc-200">{y.period}</span>
                    <span className="text-zinc-400">{y.wins}/{y.trades} ({y.trades ? ((y.wins / y.trades) * 100).toFixed(0) : 0}%)</span>
                    <span className={y.limit_pnl >= 0 ? "text-emerald-400 font-bold" : "text-rose-400 font-bold"}>{fmtUsd(y.limit_pnl)}</span>
                  </div>
                ))}
              </div>
            </div>
          </div>

          <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-3">
            <div className="flex items-center justify-between">
              <div className="text-sm font-bold">Monthly P&amp;L Breakdown (Click Month to Filter Blotter)</div>
              {selectedMonth && <button onClick={() => setSelectedMonth(null)} className="text-xs text-cyan-400 hover:underline">Clear ({selectedMonth})</button>}
            </div>
            <div className="grid grid-cols-3 sm:grid-cols-6 lg:grid-cols-9 gap-2">
              {data.monthly_pnl.map((m) => (
                <button
                  key={m.period}
                  onClick={() => setSelectedMonth((p) => (p === m.period ? null : m.period))}
                  className={`rounded-lg border p-2 text-left text-xs font-mono transition ${
                    selectedMonth === m.period
                      ? "border-cyan-400 bg-cyan-500/20"
                      : m.limit_pnl >= 0
                      ? "border-emerald-500/30 bg-emerald-500/10 hover:bg-emerald-500/15"
                      : "border-rose-500/30 bg-rose-500/10 hover:bg-rose-500/15"
                  }`}
                >
                  <div className="text-[10px] text-zinc-400">{m.period}</div>
                  <div className={`font-bold ${m.limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>{fmtUsd(m.limit_pnl)}</div>
                  <div className="text-[10px] text-zinc-500">{m.wins}/{m.trades}W</div>
                </button>
              ))}
            </div>
          </div>

          <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-sm font-bold">Settled Horizontal Calendar Blotter ({filteredTrades.length} trades)</div>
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
                    <th className="py-2 pr-3">Calendar Legs (0DTE / 1DTE)</th>
                    <th className="py-2 pr-3">Entry → Exit</th>
                    <th className="py-2 pr-3">Debit</th>
                    <th className="py-2 pr-3">Reason</th>
                    <th className="py-2 pr-3 text-right">COB P&amp;L</th>
                    <th className="py-2 text-right">Harsh P&amp;L</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredTrades.map((t, idx) => (
                    <tr key={`${t.date}-${t.tranche}-${idx}`} className="border-b border-zinc-800/60 hover:bg-zinc-800/30">
                      <td className="py-2 pr-3 text-zinc-200">{t.date}</td>
                      <td className="py-2 pr-3 text-zinc-300">{t.entry_time_cst}</td>
                      <td className="py-2 pr-3 text-zinc-200">
                        Sell {t.short_expiration} {t.strike}{t.option_type[0]} / Buy {t.long_expiration} {t.strike}{t.option_type[0]}
                      </td>
                      <td className="py-2 pr-3 text-zinc-400">{t.entry_time_cst} → {t.exit_time_cst}</td>
                      <td className="py-2 pr-3 text-zinc-300">${t.debit_mid_usd.toFixed(0)}</td>
                      <td className="py-2 pr-3 text-zinc-400">{t.exit_reason}</td>
                      <td className={`py-2 pr-3 text-right font-bold ${t.cob_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>{fmtUsd(t.cob_pnl)}</td>
                      <td className={`py-2 text-right ${t.harsh_pnl >= 0 ? "text-emerald-300/80" : "text-rose-300/80"}`}>{fmtUsd(t.harsh_pnl)}</td>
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
