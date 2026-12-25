"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { FastForward, LineChart, RefreshCw, Zap } from "lucide-react";
import { Last30mEquityChart } from "@/components/Last30mEquityChart";
import type { OpeningDipFadeBacktestResponse } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  const abs = Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 0 });
  return `${v >= 0 ? "+" : "-"}$${abs}`;
}

export default function HistoricalOpeningDipFadePage() {
  const [startDate, setStartDate] = useState("2022-01-03");
  const [endDate, setEndDate] = useState("2026-12-24");
  const [dipThr, setDipThr] = useState(-0.20);
  const [widthPts, setWidthPts] = useState(10);
  const [useTp50, setUseTp50] = useState(false);
  const [enableKs, setEnableKs] = useState(false);
  const [data, setData] = useState<OpeningDipFadeBacktestResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runBacktest = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/opening-dip-fade/backtest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: "SPX",
          start_date: startDate,
          end_date: endDate,
          dip_threshold_pct: dipThr,
          width_pts: widthPts,
          target_delta: 0.25,
          tp_frac: useTp50 ? 0.5 : null,
          enable_kill_switch: enableKs,
        }),
      });
      if (!res.ok) {
        setError(`Backtest failed (${res.status})`);
        return;
      }
      setData((await res.json()) as OpeningDipFadeBacktestResponse);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Backtest error");
    } finally {
      setLoading(false);
    }
  }, [startDate, endDate, dipThr, widthPts, useTp50, enableKs]);

  useEffect(() => {
    void runBacktest();
  }, [runBacktest]);

  const s = data?.summary;

  return (
    <div className="min-h-screen bg-[#070b11] text-slate-100 p-4 md:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-4">
        <div>
          <div className="flex items-center gap-2.5">
            <LineChart className="h-5 w-5 text-amber-400" />
            <h1 className="text-xl font-bold tracking-tight">Opening GEX-Pin Dip Fade — Historical Backtest</h1>
            <span className="rounded-full bg-emerald-500/15 border border-emerald-500/40 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-300">
              t:00 Causal · $0 Exit Cost Cash Settle
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            5-year (2022–2026) causal backtest of 08:34–08:45 CST Pos-GEX Opening Dip Fade (0DTE 25Δ Bull Put Credit Spread).
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/opening-dip-fade" className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-1.5 text-xs font-medium text-emerald-300">
            <Zap className="h-3.5 w-3.5" /> Live
          </Link>
          <Link href="/simulated-opening-dip-fade" className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-medium text-sky-300">
            <FastForward className="h-3.5 w-3.5" /> Simulated
          </Link>
        </div>
      </div>

      {/* Controls */}
      <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 text-xs">
        <input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 font-mono-num" />
        <span className="text-slate-500">to</span>
        <input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 font-mono-num" />
        <div className="flex items-center gap-1.5">
          {[
            { lbl: "Active (-0.15%)", val: -0.15 },
            { lbl: "Core (-0.20%)", val: -0.20 },
            { lbl: "Sniper (-0.25%)", val: -0.25 },
          ].map((t) => (
            <button
              key={t.val}
              onClick={() => setDipThr(t.val)}
              className={`rounded-md px-2.5 py-1 border ${dipThr === t.val ? "bg-amber-500/20 border-amber-500/50 text-amber-200" : "bg-slate-950 border-slate-700 text-slate-400"}`}
            >
              {t.lbl}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-1">
          {[10, 15].map((w) => (
            <button
              key={w}
              onClick={() => setWidthPts(w)}
              className={`rounded-md px-2 py-1 border ${widthPts === w ? "bg-sky-500/20 border-sky-500/50 text-sky-200" : "bg-slate-950 border-slate-700 text-slate-400"}`}
            >
              {w}pt
            </button>
          ))}
        </div>
        <label className="flex items-center gap-1.5 cursor-pointer">
          <input type="checkbox" checked={useTp50} onChange={(e) => setUseTp50(e.target.checked)} className="accent-emerald-500" />
          <span className="text-slate-300">50% Opening-Hr TP</span>
        </label>
        <label className="flex items-center gap-1.5 cursor-pointer">
          <input type="checkbox" checked={enableKs} onChange={(e) => setEnableKs(e.target.checked)} className="accent-rose-500" />
          <span className="text-slate-300">Rolling 8-Trade KS</span>
        </label>
        <button
          onClick={() => void runBacktest()}
          disabled={loading}
          className="ml-auto inline-flex items-center gap-1.5 rounded-lg bg-amber-500/20 border border-amber-500/50 px-3 py-1.5 font-semibold text-amber-200 hover:bg-amber-500/30"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} /> Run
        </button>
      </div>

      {error && <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">{error}</div>}

      {s && data && (
        <>
          {/* KPI Cards */}
          <div className="grid grid-cols-2 md:grid-cols-6 gap-3">
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
              <div className="text-[11px] text-slate-400">Strict Natural P&L</div>
              <div className={`mt-1 font-mono-num text-lg font-bold ${s.total_natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {fmtUsd(s.total_natural_pnl)}
              </div>
              <div className="text-[10px] text-slate-500 font-mono-num">Avg {fmtUsd(s.avg_natural_pnl)} / tr</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
              <div className="text-[11px] text-slate-400">COB Limit P&L</div>
              <div className={`mt-1 font-mono-num text-lg font-bold ${s.total_cob_pnl >= 0 ? "text-sky-400" : "text-rose-400"}`}>
                {fmtUsd(s.total_cob_pnl)}
              </div>
              <div className="text-[10px] text-slate-500 font-mono-num">Avg {fmtUsd(s.avg_cob_pnl)} / tr</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
              <div className="text-[11px] text-slate-400">Trades & Win Rate</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-slate-100">
                {s.total_trades} · {s.win_rate_nat.toFixed(1)}%
              </div>
              <div className="text-[10px] text-slate-500 font-mono-num">
                {s.wins_nat}W / {s.losses_nat}L ({s.total_sessions} days)
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
              <div className="text-[11px] text-slate-400">Profit Factor (Nat / COB)</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-emerald-300">
                {s.profit_factor_nat.toFixed(2)} / {s.profit_factor_cob.toFixed(2)}
              </div>
              <div className="text-[10px] text-slate-500 font-mono-num">+1m Delay: {fmtUsd(s.avg_delay1m_natural_pnl)}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
              <div className="text-[11px] text-slate-400">Max DD / Worst Day</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-rose-400">
                {fmtUsd(s.max_drawdown_nat)}
              </div>
              <div className="text-[10px] text-slate-500 font-mono-num">Worst: {fmtUsd(s.worst_day_nat)}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
              <div className="text-[11px] text-slate-400">Avg Credit / Max Risk</div>
              <div className="mt-1 font-mono-num text-base font-bold text-amber-300">
                ${s.avg_credit_nat_usd.toFixed(0)} / ${s.avg_max_risk_nat_usd.toFixed(0)}
              </div>
              <div className="text-[10px] text-slate-500 font-mono-num">KS Halts: {s.kill_switch_halts}</div>
            </div>
          </div>

          {/* Equity Curve */}
          {data.equity_curve.length > 0 && (
            <Last30mEquityChart
              points={data.equity_curve}
              fallbackStrategyLabel="Opening Dip Fade"
              limitSeriesLabel="COB Limit"
              naturalSeriesLabel="Strict Natural"
              dailyTitle="Per-Trade Net P&L (COB Limit, 1 Contract)"
            />
          )}

          {/* Yearly Breakdown */}
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <h2 className="text-sm font-semibold text-slate-200 mb-3">Yearly Performance (1 Contract)</h2>
            <div className="grid grid-cols-2 md:grid-cols-5 gap-2.5">
              {data.yearly.map((y) => (
                <div key={y.period} className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 text-xs">
                  <div className="flex items-center justify-between text-slate-400">
                    <span className="font-bold text-slate-200">{y.period}</span>
                    <span className="font-mono-num">{y.trades}t · {y.trades ? ((y.wins / y.trades) * 100).toFixed(0) : 0}%</span>
                  </div>
                  <div className={`mt-1 font-mono-num text-base font-bold ${y.natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                    {fmtUsd(y.natural_pnl)} <span className="text-[10px] text-slate-500">Nat</span>
                  </div>
                  <div className="text-[10px] font-mono-num text-sky-400">COB {fmtUsd(y.limit_pnl)}</div>
                </div>
              ))}
            </div>
          </div>

          {/* Settled Trade Blotter */}
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <h2 className="text-sm font-semibold text-slate-200 mb-3">Settled Trade Blotter ({data.trades.length} trades)</h2>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-slate-800 text-slate-400 text-left">
                    <th className="py-2 pr-3">Date</th>
                    <th className="py-2 pr-3">Entry</th>
                    <th className="py-2 pr-3">Dip %</th>
                    <th className="py-2 pr-3">Bull Put Spread</th>
                    <th className="py-2 pr-3 text-right">Nat Cr</th>
                    <th className="py-2 pr-3 text-right">COB P&L</th>
                    <th className="py-2 pr-3 text-right">Natural P&L</th>
                    <th className="py-2 pr-3 text-right">+1m Delay</th>
                    <th className="py-2 pr-3">Exit</th>
                    <th className="py-2 text-right">Replay</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70 font-mono-num">
                  {[...data.trades].reverse().map((tr) => (
                    <tr key={`${tr.date}-${tr.entry_time_cst}`} className="hover:bg-slate-800/40">
                      <td className="py-2 pr-3 text-slate-200">{tr.date}</td>
                      <td className="py-2 pr-3 text-slate-400">{tr.entry_time_cst}</td>
                      <td className="py-2 pr-3 text-amber-300">{tr.ret_open_pct.toFixed(2)}%</td>
                      <td className="py-2 pr-3 text-slate-200">
                        Sell {tr.short_strike}P / Buy {tr.long_strike}P
                      </td>
                      <td className="py-2 pr-3 text-right text-slate-300">${tr.credit_nat_usd.toFixed(0)}</td>
                      <td className={`py-2 pr-3 text-right font-semibold ${tr.cob_pnl >= 0 ? "text-sky-400" : "text-rose-400"}`}>
                        {fmtUsd(tr.cob_pnl)}
                      </td>
                      <td className={`py-2 pr-3 text-right font-bold ${tr.natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                        {fmtUsd(tr.natural_pnl)}
                      </td>
                      <td className={`py-2 pr-3 text-right ${(tr.delay1m_natural_pnl ?? 0) >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                        {tr.delay1m_natural_pnl != null ? fmtUsd(tr.delay1m_natural_pnl) : "—"}
                      </td>
                      <td className="py-2 pr-3 text-slate-400">{tr.exit_reason}</td>
                      <td className="py-2 text-right">
                        <Link
                          href={`/simulated-opening-dip-fade?date=${tr.date}`}
                          className="text-sky-400 hover:text-sky-300 underline"
                        >
                          Replay
                        </Link>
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
