"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { FastForward, LineChart, RefreshCw, Target } from "lucide-react";
import { Last30mEquityChart } from "@/components/Last30mEquityChart";
import type { MidMorningBacktestResponse, MidMorningTrancheMode } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  const abs = Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 0 });
  return `${v >= 0 ? "+" : "-"}$${abs}`;
}

export default function HistoricalMidMorningGexPage() {
  const [startDate, setStartDate] = useState("2022-01-03");
  const [endDate, setEndDate] = useState("2026-12-24");
  const [trancheMode, setTrancheMode] = useState<MidMorningTrancheMode>("BOTH");
  const [m1Delta, setM1Delta] = useState<number>(0.25);
  const [enableKs, setEnableKs] = useState<boolean>(false);
  const [data, setData] = useState<MidMorningBacktestResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runBacktest = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/mid-morning-gex/backtest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: "SPX",
          start_date: startDate,
          end_date: endDate,
          tranche_mode: trancheMode,
          m1_target_delta: m1Delta,
          enable_kill_switch: enableKs,
        }),
      });
      if (!res.ok) {
        setError(`Backtest failed (${res.status})`);
        return;
      }
      setData((await res.json()) as MidMorningBacktestResponse);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Backtest error");
    } finally {
      setLoading(false);
    }
  }, [startDate, endDate, trancheMode, m1Delta, enableKs]);

  useEffect(() => {
    runBacktest();
  }, [runBacktest]);

  const s = data?.summary;

  return (
    <div className="mx-auto max-w-7xl space-y-5 p-4 md:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-zinc-800 bg-zinc-900/70 p-4">
        <div>
          <div className="flex items-center gap-2">
            <LineChart className="h-5 w-5 text-cyan-400" />
            <h1 className="text-lg font-bold text-zinc-100">Historical Mid-Morning GEX Backtest</h1>
            <span className="rounded-full border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold text-amber-300">
              INCUBATION
            </span>
          </div>
          <p className="text-xs text-zinc-400">
            5-Year Strict Natural, COB, and +1m Delay audit across M1 (10:00 Pos-GEX Bear Call) &amp; M2 (10:30 Euro-Close 3d-VIX-Crush Bull Put).
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link
            href="/mid-morning-gex"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
          >
            <Target className="h-3.5 w-3.5" /> Live Desk
          </Link>
          <Link
            href="/simulated-mid-morning-gex"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
          >
            <FastForward className="h-3.5 w-3.5" /> Simulate
          </Link>
        </div>
      </div>

      {/* Filters */}
      <div className="flex flex-wrap items-end gap-3 rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
        <div>
          <label className="block text-[11px] text-zinc-400">Start</label>
          <input
            type="date"
            value={startDate}
            onChange={(e) => setStartDate(e.target.value)}
            className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 font-mono text-xs text-zinc-100"
          />
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400">End</label>
          <input
            type="date"
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
            className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 font-mono text-xs text-zinc-100"
          />
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400">Tranches</label>
          <select
            value={trancheMode}
            onChange={(e) => setTrancheMode(e.target.value as MidMorningTrancheMode)}
            className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-100"
          >
            <option value="BOTH">Both (M1 + M2)</option>
            <option value="M1_ONLY">M1 Only (10:00 BCS)</option>
            <option value="M2_ONLY">M2 Only (10:30 BPS)</option>
          </select>
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400">M1 Delta</label>
          <select
            value={m1Delta}
            onChange={(e) => setM1Delta(Number(e.target.value))}
            className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-100"
          >
            <option value={0.25}>25Δ Core</option>
            <option value={0.18}>18Δ Safe</option>
          </select>
        </div>
        <label className="flex items-center gap-2 pb-1.5 text-xs text-zinc-300">
          <input
            type="checkbox"
            checked={enableKs}
            onChange={(e) => setEnableKs(e.target.checked)}
            className="accent-cyan-500"
          />
          Enforce Rolling 8t Kill Switch
        </label>
        <button
          onClick={runBacktest}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} /> Run
        </button>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-4 py-3 text-xs text-rose-200">
          {error}
        </div>
      )}

      {/* KPI Strip */}
      {s && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-8">
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Trades (M1/M2)</div>
            <div className="font-mono text-sm font-bold text-zinc-100">
              {s.total_trades} <span className="text-[11px] text-zinc-400">({s.m1_trades}/{s.m2_trades})</span>
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Strict Nat P&amp;L</div>
            <div className={`font-mono text-sm font-bold ${s.total_natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
              {fmtUsd(s.total_natural_pnl)}
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">COB P&amp;L</div>
            <div className={`font-mono text-sm font-bold ${s.total_cob_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
              {fmtUsd(s.total_cob_pnl)}
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Win Rate (Nat)</div>
            <div className="font-mono text-sm font-bold text-zinc-100">{s.win_rate_nat.toFixed(1)}%</div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">PF (Nat)</div>
            <div className="font-mono text-sm font-bold text-cyan-300">{s.profit_factor_nat.toFixed(2)}</div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Max DD (Nat)</div>
            <div className="font-mono text-sm font-bold text-rose-300">{fmtUsd(s.max_drawdown_nat)}</div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Avg +1m Delay</div>
            <div className={`font-mono text-sm font-bold ${s.avg_delay1m_natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
              {fmtUsd(s.avg_delay1m_natural_pnl)}/t
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Avg Max Risk</div>
            <div className="font-mono text-sm font-bold text-zinc-100">${s.avg_max_risk_nat_usd.toFixed(0)}</div>
          </div>
        </div>
      )}

      {/* Equity Curve */}
      {data && data.equity_curve.length > 0 && (
        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <div className="mb-2 text-xs font-semibold text-zinc-300">Cumulative Equity Curve (COB vs Strict Natural)</div>
          <Last30mEquityChart points={data.equity_curve} />
        </div>
      )}

      {/* Yearly Breakdown */}
      {data && data.yearly.length > 0 && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
          {data.yearly.map((y) => (
            <div key={y.period} className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
              <div className="flex items-center justify-between text-xs">
                <span className="font-mono font-bold text-zinc-200">{y.period}</span>
                <span className="text-[11px] text-zinc-400">
                  {y.trades}t · {y.trades > 0 ? ((y.wins / y.trades) * 100).toFixed(0) : 0}% WR
                </span>
              </div>
              <div className={`mt-1 font-mono text-sm font-bold ${y.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                Nat {fmtUsd(y.natural_pnl)}
              </div>
              <div className="font-mono text-[11px] text-zinc-400">COB {fmtUsd(y.limit_pnl)}</div>
            </div>
          ))}
        </div>
      )}

      {/* Settled Trade Blotter */}
      {data && (
        <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/60">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 bg-zinc-950/70 text-[11px] text-zinc-400">
              <tr>
                <th className="px-3 py-2">Date</th>
                <th className="px-3 py-2">Tranche</th>
                <th className="px-3 py-2">Entry</th>
                <th className="px-3 py-2">Spread (10w)</th>
                <th className="px-3 py-2">Signal</th>
                <th className="px-3 py-2 text-right">Nat CR</th>
                <th className="px-3 py-2 text-right">COB P&amp;L</th>
                <th className="px-3 py-2 text-right">Nat P&amp;L</th>
                <th className="px-3 py-2 text-right">+1m Nat</th>
                <th className="px-3 py-2 text-right">Replay</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/70 font-mono">
              {data.trades.slice().reverse().map((tr, idx) => {
                const rCh = tr.option_type === "CALL" ? "C" : "P";
                return (
                  <tr key={`${tr.date}-${tr.tranche}-${idx}`} className="hover:bg-zinc-800/30">
                    <td className="px-3 py-2 text-zinc-200">{tr.date}</td>
                    <td className="px-3 py-2">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                          tr.tranche === "M1_1000_BCS"
                            ? "bg-rose-500/15 text-rose-300"
                            : "bg-emerald-500/15 text-emerald-300"
                        }`}
                      >
                        {tr.tranche === "M1_1000_BCS" ? "M1 10:00 BCS" : "M2 10:30 BPS"}
                      </span>
                    </td>
                    <td className="px-3 py-2 text-zinc-400">{tr.entry_time_cst}</td>
                    <td className="px-3 py-2 text-zinc-200">
                      Sell {tr.short_strike}
                      {rCh} / Buy {tr.long_strike}
                      {rCh}
                    </td>
                    <td className="px-3 py-2 text-zinc-400">
                      {tr.tranche === "M1_1000_BCS"
                        ? `Ret ${tr.ret_open_pct.toFixed(2)}%`
                        : `3dVIX ${(tr.dvix_3d ?? 0).toFixed(2)}`}
                    </td>
                    <td className="px-3 py-2 text-right text-zinc-300">${tr.credit_nat_usd.toFixed(0)}</td>
                    <td className={`px-3 py-2 text-right ${tr.cob_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                      {fmtUsd(tr.cob_pnl)}
                    </td>
                    <td className={`px-3 py-2 text-right font-semibold ${tr.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                      {fmtUsd(tr.natural_pnl)}
                    </td>
                    <td className="px-3 py-2 text-right text-zinc-400">
                      {tr.delay1m_natural_pnl != null ? fmtUsd(tr.delay1m_natural_pnl) : "—"}
                    </td>
                    <td className="px-3 py-2 text-right">
                      <Link
                        href={`/simulated-mid-morning-gex?date=${tr.date}`}
                        className="text-cyan-400 hover:underline"
                      >
                        Replay
                      </Link>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
