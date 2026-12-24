"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { CalendarRange, FastForward, LineChart, RefreshCw } from "lucide-react";
import type {
  MiddayDiagonalBacktestResponse,
  MiddayDiagonalMode,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  const sign = v > 0 ? "+" : v < 0 ? "-" : "";
  return `${sign}$${Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 0 })}`;
}

export default function HistoricalMiddayDiagonalPage() {
  const [startDate, setStartDate] = useState("2022-01-01");
  const [endDate, setEndDate] = useState("2026-12-31");
  const [mode, setMode] = useState<MiddayDiagonalMode>("SF_2B_ONLY");
  const [sfOffset, setSfOffset] = useState<number>(15);
  const [data, setData] = useState<MiddayDiagonalBacktestResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [outcomeFilter, setOutcomeFilter] = useState<"ALL" | "WIN" | "LOSS">("ALL");
  const [regimeFilter, setRegimeFilter] = useState<"ALL" | "SF_2B_POS_GEX" | "PT_1B_NEG_GEX">("ALL");
  const [monthFilter, setMonthFilter] = useState<string | null>(null);

  const runBacktest = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/midday-diagonal/backtest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: "SPX",
          start_date: startDate,
          end_date: endDate,
          mode,
          sf_offset_pts: sfOffset,
        }),
      });
      if (!res.ok) {
        const b = await res.json().catch(() => ({}));
        throw new Error(b.detail || `HTTP ${res.status}`);
      }
      const json: MiddayDiagonalBacktestResponse = await res.json();
      setData(json);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Backtest failed");
    } finally {
      setLoading(false);
    }
  }, [startDate, endDate, mode, sfOffset]);

  useEffect(() => {
    void runBacktest();
  }, [runBacktest]);

  const filteredTrades = useMemo(() => {
    if (!data) return [];
    return data.trades.filter((t) => {
      if (outcomeFilter === "WIN" && !t.win) return false;
      if (outcomeFilter === "LOSS" && t.win) return false;
      if (regimeFilter !== "ALL" && t.regime !== regimeFilter) return false;
      if (monthFilter && !t.date.startsWith(monthFilter)) return false;
      return true;
    });
  }, [data, outcomeFilter, regimeFilter, monthFilter]);

  const eqSvg = useMemo(() => {
    if (!data || data.equity_curve.length < 2) return null;
    const W = 820;
    const H = 200;
    const pad = 22;
    const vals = data.equity_curve.flatMap((p) => [p.cumulative_limit_pnl, p.cumulative_natural_pnl, 0]);
    const minV = Math.min(...vals);
    const maxV = Math.max(...vals);
    const span = Math.max(maxV - minV, 1.0);
    const xAt = (i: number) => pad + (i / Math.max(1, data.equity_curve.length - 1)) * (W - 2 * pad);
    const yAt = (v: number) => H - pad - ((v - minV) / span) * (H - 2 * pad);
    const cobPts = data.equity_curve.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p.cumulative_limit_pnl).toFixed(1)}`).join(" ");
    const harshPts = data.equity_curve.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p.cumulative_natural_pnl).toFixed(1)}`).join(" ");
    return (
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-52 bg-slate-950/70 rounded-lg border border-slate-800">
        <line x1={pad} x2={W - pad} y1={yAt(0)} y2={yAt(0)} stroke="#334155" strokeDasharray="3 3" />
        <polyline fill="none" stroke="#94a3b8" strokeWidth="1.6" points={harshPts} />
        <polyline fill="none" stroke="#10b981" strokeWidth="2.4" points={cobPts} />
      </svg>
    );
  }, [data]);

  const s = data?.summary;

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 p-4 md:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="p-2.5 rounded-xl bg-sky-500/15 border border-sky-500/30 text-sky-300">
            <LineChart className="w-6 h-6" />
          </div>
          <div>
            <h1 className="text-xl font-bold">Historical Midday Diagonal (0DTE / 1DTE)</h1>
            <p className="text-xs text-slate-400">5-Year 12:00 CST Backtest &bull; SF-2b (Pos GEX Put Diagonal) Live Default &bull; PT-1b (Neg GEX) Paper/Shadow Only</p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/midday-diagonal" className="px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-xs flex items-center gap-1.5">
            <CalendarRange className="w-3.5 h-3.5 text-orange-400" /> Live
          </Link>
          <Link href="/simulated-midday-diagonal" className="px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-xs flex items-center gap-1.5">
            <FastForward className="w-3.5 h-3.5 text-amber-400" /> Simulated
          </Link>
        </div>
      </div>

      {/* $10k+ Capital & Spread-Margin Broker Warning Banner */}
      <div className="rounded-xl border border-amber-500/40 bg-amber-950/30 p-3.5 text-xs text-amber-100/90">
        <strong className="text-amber-200">$10,000+ Capital &amp; Spread-Margin Broker Required · PT-1b Demoted to Paper/Shadow Only:</strong>{" "}
        PT-1b failed 2022–2023 blind OOS (-$17,065 Harsh) and caused all 5 worst days. SF-2b Pos-GEX survived 5/5 years (+$21,232 Harsh, t = +3.21, DD -$2,284), but averages $2,243 risk/contract (untradable on $3,000; requires spread-margin broker rather than Robinhood).
      </div>

      {/* Controls */}
      <div className="rounded-xl bg-slate-900/80 border border-slate-800 p-3.5 flex flex-wrap items-center gap-3">
        <input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} className="px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-xs" />
        <input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} className="px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-xs" />
        <select value={mode} onChange={(e) => setMode(e.target.value as MiddayDiagonalMode)} className="px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-xs">
          <option value="SF_2B_ONLY">SF-2b Only — Pos GEX Put (Live Default · $10k+)</option>
          <option value="BOTH">Both Regimes (Includes PT-1b Paper/Shadow)</option>
          <option value="PT_1B_ONLY">PT-1b Only — Neg GEX Trend (Paper/Shadow Only)</option>
        </select>
        <select value={sfOffset} onChange={(e) => setSfOffset(Number(e.target.value))} className="px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-xs">
          <option value={15}>SF-2b Offset: 15pt (Default)</option>
          <option value={10}>SF-1b Offset: 10pt</option>
        </select>
        <button
          onClick={() => void runBacktest()}
          disabled={loading}
          className="px-3.5 py-1.5 rounded-lg bg-orange-600 hover:bg-orange-500 text-xs font-semibold flex items-center gap-1.5"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
          Run Backtest
        </button>
      </div>

      {error && <div className="p-3 rounded-xl border border-rose-500/40 bg-rose-950/30 text-xs text-rose-200">{error}</div>}

      {s && data && (
        <>
          {/* KPI Strip */}
          <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-3">
            {[
              { label: "Total Trades", value: `${s.total_trades}`, sub: `SF:${s.sf_trades} · PT:${s.pt_trades}` },
              { label: "Win Rate (COB)", value: `${s.win_rate_pct.toFixed(1)}%`, sub: `${s.wins}W / ${s.losses}L` },
              { label: "COB Limit P&L", value: fmtUsd(s.total_cob_pnl), sub: `ROI ${s.roi_cob_pct >= 0 ? "+" : ""}${s.roi_cob_pct.toFixed(1)}%`, pos: s.total_cob_pnl >= 0 },
              { label: "Harsh 25% P&L", value: fmtUsd(s.total_harsh_pnl), sub: `PF ${s.profit_factor_harsh.toFixed(2)} · t=${s.t_stat_harsh.toFixed(2)}`, pos: s.total_harsh_pnl >= 0 },
              { label: "PF / t-Stat (COB)", value: `${s.profit_factor_cob.toFixed(2)}`, sub: `t = +${s.t_stat_cob.toFixed(2)}` },
              { label: "Max DD (COB)", value: fmtUsd(s.max_drawdown_cob), sub: `Harsh ${fmtUsd(s.max_drawdown_harsh)}`, pos: false },
              { label: "SF-2b Pos-GEX", value: fmtUsd(s.sf_cob_pnl), sub: `${s.sf_win_rate_pct.toFixed(1)}% WR (${s.sf_trades}t)`, pos: s.sf_cob_pnl >= 0 },
              { label: "PT-1b Neg-GEX", value: fmtUsd(s.pt_cob_pnl), sub: `${s.pt_win_rate_pct.toFixed(1)}% WR (${s.pt_trades}t)`, pos: s.pt_cob_pnl >= 0 },
            ].map((k) => (
              <div key={k.label} className="rounded-xl bg-slate-900/80 border border-slate-800 p-3">
                <div className="text-[11px] text-slate-400">{k.label}</div>
                <div className={`text-base font-bold mt-0.5 ${k.pos === true ? "text-emerald-400" : k.pos === false ? "text-rose-400" : "text-slate-100"}`}>
                  {k.value}
                </div>
                <div className="text-[11px] text-slate-500 mt-0.5">{k.sub}</div>
              </div>
            ))}
          </div>

          {/* Equity Curve + Yearly */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            <div className="lg:col-span-2 rounded-xl bg-slate-900/80 border border-slate-800 p-4 space-y-2">
              <div className="text-xs font-semibold text-slate-300">Cumulative Equity Curve — Green: COB Limit ($12.60 RT) · Gray: Harsh 25%-Spread</div>
              {eqSvg}
            </div>
            <div className="rounded-xl bg-slate-900/80 border border-slate-800 p-4 space-y-2">
              <div className="text-xs font-semibold text-slate-300">Year-by-Year Attribution</div>
              <div className="space-y-2 text-xs">
                {data.yearly_pnl.map((y) => (
                  <div key={y.period} className="flex items-center justify-between p-2 rounded-lg bg-slate-950/70 border border-slate-800">
                    <div>
                      <span className="font-bold text-slate-200">{y.period}</span>
                      <span className="text-slate-500 ml-2">{y.trades}t · {y.trades > 0 ? ((y.wins / y.trades) * 100).toFixed(1) : "0.0"}%</span>
                    </div>
                    <div className="text-right font-mono">
                      <div className={y.limit_pnl >= 0 ? "text-emerald-400 font-bold" : "text-rose-400 font-bold"}>{fmtUsd(y.limit_pnl)}</div>
                      <div className="text-[10px] text-slate-500">Harsh {fmtUsd(y.natural_pnl)}</div>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* Monthly P&L Grid */}
          <div className="rounded-xl bg-slate-900/80 border border-slate-800 p-4 space-y-2.5">
            <div className="flex items-center justify-between">
              <h2 className="text-xs font-semibold text-slate-300">Monthly P&amp;L Breakdown (Click Month to Filter Blotter)</h2>
              {monthFilter && (
                <button onClick={() => setMonthFilter(null)} className="text-xs text-orange-400 hover:underline">
                  Clear Month Filter ({monthFilter})
                </button>
              )}
            </div>
            <div className="grid grid-cols-3 sm:grid-cols-6 lg:grid-cols-12 gap-2">
              {data.monthly_pnl.map((m) => (
                <button
                  key={m.period}
                  onClick={() => setMonthFilter((cur) => (cur === m.period ? null : m.period))}
                  className={`p-2 rounded-lg border text-left text-[11px] transition ${
                    monthFilter === m.period
                      ? "border-orange-400 bg-orange-950/40"
                      : m.limit_pnl >= 0
                      ? "border-emerald-500/25 bg-emerald-950/20 hover:border-emerald-400/50"
                      : "border-rose-500/25 bg-rose-950/20 hover:border-rose-400/50"
                  }`}
                >
                  <div className="text-slate-400 font-mono">{m.period}</div>
                  <div className={`font-bold mt-0.5 ${m.limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                    {fmtUsd(m.limit_pnl)}
                  </div>
                  <div className="text-[10px] text-slate-500">{m.trades}t · {m.trades > 0 ? ((m.wins / m.trades) * 100).toFixed(0) : "0"}%</div>
                </button>
              ))}
            </div>
          </div>

          {/* Settled Trade Blotter */}
          <div className="rounded-xl bg-slate-900/80 border border-slate-800 p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold">Settled Midday Diagonal Blotter ({filteredTrades.length})</h2>
              <div className="flex items-center gap-2 text-xs">
                {(["ALL", "WIN", "LOSS"] as const).map((f) => (
                  <button
                    key={f}
                    onClick={() => setOutcomeFilter(f)}
                    className={`px-2.5 py-1 rounded-md border ${
                      outcomeFilter === f ? "border-orange-400 bg-orange-500/20 text-orange-200" : "border-slate-700 bg-slate-950 text-slate-400"
                    }`}
                  >
                    {f}
                  </button>
                ))}
                {(["ALL", "SF_2B_POS_GEX", "PT_1B_NEG_GEX"] as const).map((r) => (
                  <button
                    key={r}
                    onClick={() => setRegimeFilter(r)}
                    className={`px-2.5 py-1 rounded-md border ${
                      regimeFilter === r ? "border-sky-400 bg-sky-500/20 text-sky-200" : "border-slate-700 bg-slate-950 text-slate-400"
                    }`}
                  >
                    {r === "ALL" ? "All Regimes" : r === "SF_2B_POS_GEX" ? "SF-2b" : "PT-1b"}
                  </button>
                ))}
              </div>
            </div>

            <div className="overflow-x-auto max-h-[420px]">
              <table className="w-full text-xs text-left">
                <thead className="text-[11px] text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-2 pr-3">Date</th>
                    <th className="py-2 pr-3">Regime</th>
                    <th className="py-2 pr-3">Contract (0DTE / 1DTE)</th>
                    <th className="py-2 pr-3">Exit</th>
                    <th className="py-2 pr-3 text-right">Debit</th>
                    <th className="py-2 pr-3 text-right">VIX</th>
                    <th className="py-2 pr-3 text-right">COB P&amp;L</th>
                    <th className="py-2 text-right">Harsh 25%</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70 font-mono">
                  {filteredTrades.map((t) => (
                    <tr key={`${t.date}-${t.regime}`} className="hover:bg-slate-800/40">
                      <td className="py-2 pr-3 text-slate-200">{t.date}</td>
                      <td className="py-2 pr-3">
                        <span className={`px-1.5 py-0.5 rounded text-[10px] font-sans font-semibold ${
                          t.regime === "SF_2B_POS_GEX"
                            ? "bg-emerald-500/15 text-emerald-300"
                            : "bg-amber-500/15 text-amber-300"
                        }`}>
                          {t.regime === "SF_2B_POS_GEX" ? "SF-2b" : "PT-1b"}
                        </span>
                      </td>
                      <td className="py-2 pr-3 text-slate-300">
                        Sell {t.short_strike}{t.option_type[0]} / Buy {t.long_strike}{t.option_type[0]}
                      </td>
                      <td className="py-2 pr-3 text-slate-400">{t.exit_time_cst} ({t.exit_reason})</td>
                      <td className="py-2 pr-3 text-right text-slate-300">${t.debit_mid_contract.toFixed(0)}</td>
                      <td className="py-2 pr-3 text-right text-slate-400">{t.vix.toFixed(1)}</td>
                      <td className={`py-2 pr-3 text-right font-bold ${t.cob_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                        {fmtUsd(t.cob_pnl)}
                      </td>
                      <td className={`py-2 text-right ${t.harsh_pnl >= 0 ? "text-emerald-300/80" : "text-rose-300/80"}`}>
                        {fmtUsd(t.harsh_pnl)}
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
