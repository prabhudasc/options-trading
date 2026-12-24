"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { FastForward, LineChart, Target } from "lucide-react";
import type { CallCondorBacktestResponse, CallCondorTrancheMode } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  return `${v >= 0 ? "+" : "-"}$${Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
}

export default function HistoricalCallCondorPage() {
  const [startDate, setStartDate] = useState("2022-01-01");
  const [endDate, setEndDate] = useState("2026-12-31");
  const [trancheMode, setTrancheMode] = useState<CallCondorTrancheMode>("C1_1430_TERM_SPIKE");
  const [outcomeFilter, setOutcomeFilter] = useState<"ALL" | "WIN" | "LOSS">("ALL");
  const [selectedMonth, setSelectedMonth] = useState<string | null>(null);
  const [data, setData] = useState<CallCondorBacktestResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runBacktest = useCallback(async () => {
    setLoading(true);
    setError(null);
    setSelectedMonth(null);
    try {
      const res = await fetch(`${API_BASE}/api/call-condor/backtest`, {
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
            <h1 className="text-xl md:text-2xl font-bold tracking-tight">Historical Call Condor Pin Desk</h1>
          </div>
          <p className="text-xs md:text-sm text-zinc-400 mt-1">
            5-Year Forensic Backtest (2022–2026) · C1 (14:30 Live) · C2 (11:00) &amp; C3 (13:00) Demoted to Paper/Shadow Only · 100% Cash-Settled at 15:00 CST
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/call-condor" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <Target className="h-3.5 w-3.5 text-lime-400" /> Live
          </Link>
          <Link href="/simulated-call-condor" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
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
          <select value={trancheMode} onChange={(e) => setTrancheMode(e.target.value as CallCondorTrancheMode)} className="rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs">
            <option value="C1_1430_TERM_SPIKE">C1 · 14:30 Term-Spike Close (Live Production)</option>
            <option value="ALL">All (C1 + Shadow C2 &amp; C3)</option>
            <option value="C2_1100_VOL_COMP">C2 · 11:00 Vol-Compression (Paper/Shadow Only)</option>
            <option value="C3_1300_FLAT_SMILE">C3 · 13:00 Flat-Smile Skew (Paper/Shadow Only)</option>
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
              <div className="text-lg font-bold font-mono mt-1 text-lime-300">PF {data.summary.profit_factor_cob.toFixed(2)}</div>
              <div className="text-xs text-zinc-400 font-mono">Harsh PF {data.summary.profit_factor_harsh.toFixed(2)} · t={data.summary.t_stat_cob >= 0 ? "+" : ""}{data.summary.t_stat_cob.toFixed(2)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Max DD / Green Mo</div>
              <div className="text-lg font-bold font-mono mt-1 text-rose-400">{fmtUsd(data.summary.max_drawdown_cob)}</div>
              <div className="text-xs text-zinc-400 font-mono">{data.summary.green_months}/{data.summary.total_months} Green Mo · LS {data.summary.max_losing_streak}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Avg Risk / Trade</div>
              <div className="text-lg font-bold font-mono mt-1">${data.summary.avg_max_risk.toFixed(0)}</div>
              <div className="text-xs text-zinc-400 font-mono">Avg P&amp;L {fmtUsd(data.summary.avg_cob_pnl)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Per-Tranche COB</div>
              <div className="text-[11px] font-mono text-zinc-200 mt-0.5">C2: {data.summary.c2_trades}t · {data.summary.c2_win_rate_pct.toFixed(0)}% · {fmtUsd(data.summary.c2_cob_pnl)}</div>
              <div className="text-[11px] font-mono text-zinc-300">C3: {data.summary.c3_trades}t · {data.summary.c3_win_rate_pct.toFixed(0)}% · {fmtUsd(data.summary.c3_cob_pnl)}</div>
              <div className="text-[11px] font-mono text-lime-300">C1: {data.summary.c1_trades}t · {data.summary.c1_win_rate_pct.toFixed(0)}% · {fmtUsd(data.summary.c1_cob_pnl)}</div>
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            <div className="lg:col-span-2 rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-2">
              <div className="text-sm font-bold">Cumulative COB Limit Equity Curve (1 Contract)</div>
              <svg viewBox="0 0 800 180" className="w-full h-44 bg-zinc-950/80 rounded-lg border border-zinc-800">
                <path d={eqPath} fill="none" stroke="#a3e635" strokeWidth="2.2" />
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
              {selectedMonth && <button onClick={() => setSelectedMonth(null)} className="text-xs text-lime-400 hover:underline">Clear ({selectedMonth})</button>}
            </div>
            <div className="grid grid-cols-3 sm:grid-cols-6 lg:grid-cols-9 gap-2">
              {data.monthly_pnl.map((m) => (
                <button
                  key={m.period}
                  onClick={() => setSelectedMonth((p) => (p === m.period ? null : m.period))}
                  className={`rounded-lg border p-2 text-left text-xs font-mono transition ${
                    selectedMonth === m.period
                      ? "border-lime-400 bg-lime-500/20"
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
              <div className="text-sm font-bold">Settled Call Condor Blotter ({filteredTrades.length} trades)</div>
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
                    <th className="py-2 pr-3">4-Strike Call Condor</th>
                    <th className="py-2 pr-3">Spot → Settle</th>
                    <th className="py-2 pr-3">Risk</th>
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
                        Buy {t.k1_long_low} / Sell {t.k2_short_low} / Sell {t.k3_short_high} / Buy {t.k4_long_high}C
                      </td>
                      <td className="py-2 pr-3 text-zinc-400">{t.spot_entry.toFixed(1)} → {t.settle_spot.toFixed(1)} ({t.move_pts >= 0 ? "+" : ""}{t.move_pts.toFixed(1)})</td>
                      <td className="py-2 pr-3 text-zinc-300">${t.max_risk_contract.toFixed(0)}</td>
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
