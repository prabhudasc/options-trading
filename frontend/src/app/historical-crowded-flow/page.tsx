"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  CloudDownload,
  FastForward,
  LineChart,
  RefreshCw,
  ShieldCheck,
  Waves,
} from "lucide-react";
import type {
  CrowdedFlowBacktestResponse,
  CrowdedFlowSideMode,
  CrowdedFlowSyncResponse,
  Last30mEquityPoint,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  const s = v >= 0 ? "+" : "-";
  return `${s}$${Math.abs(v).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
}

function fmtStrike(v: number): string {
  return Number.isInteger(v) ? String(v) : v.toFixed(1);
}

function EquityCurveSvg({ points }: { points: Last30mEquityPoint[] }) {
  if (points.length === 0) return null;
  const w = 680;
  const h = 190;
  const padL = 56;
  const padR = 16;
  const padT = 14;
  const padB = 24;
  const innerW = w - padL - padR;
  const innerH = h - padT - padB;
  const ys = [0, ...points.flatMap((p) => [p.cumulative_limit_pnl, p.cumulative_natural_pnl])];
  const minY = Math.min(...ys);
  const maxY = Math.max(...ys);
  const span = Math.max(100, maxY - minY);
  const xAt = (i: number) =>
    points.length === 1 ? padL + innerW / 2 : padL + (i / (points.length - 1)) * innerW;
  const yAt = (v: number) => padT + ((maxY - v) / span) * innerH;

  const limPath = points.map((p, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(p.cumulative_limit_pnl).toFixed(1)}`).join(" ");
  const natPath = points.map((p, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(p.cumulative_natural_pnl).toFixed(1)}`).join(" ");

  return (
    <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
      <div className="mb-2 flex items-center justify-between text-xs">
        <span className="font-bold uppercase tracking-wider text-white">
          Cumulative Equity Curve (1 Contract, $1.30/leg Fees)
        </span>
        <div className="flex items-center gap-3 text-[10px] text-slate-400">
          <span className="inline-flex items-center gap-1">
            <span className="h-0.5 w-3 bg-emerald-400 inline-block" /> Limit Fill
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="h-0.5 w-3 bg-sky-400 inline-block" /> Natural Fill
          </span>
        </div>
      </div>
      <svg viewBox={`0 0 ${w} ${h}`} className="w-full h-44 overflow-visible">
        <line x1={padL} x2={w - padR} y1={yAt(0)} y2={yAt(0)} stroke="#334155" strokeDasharray="3 3" />
        <text x={padL - 5} y={yAt(maxY) + 4} textAnchor="end" fill="#64748b" fontSize="9" fontFamily="monospace">
          {fmtUsd(maxY)}
        </text>
        <text x={padL - 5} y={yAt(0) + 3} textAnchor="end" fill="#64748b" fontSize="9" fontFamily="monospace">
          $0
        </text>
        <path d={natPath} fill="none" stroke="#38bdf8" strokeWidth="1.5" strokeDasharray="4 2" />
        <path d={limPath} fill="none" stroke="#34d399" strokeWidth="2.2" />
        {points.map((p, i) =>
          i === 0 || i === points.length - 1 || i % Math.max(1, Math.floor(points.length / 5)) === 0 ? (
            <text key={p.date} x={xAt(i)} y={h - 6} textAnchor="middle" fill="#64748b" fontSize="8.5" fontFamily="monospace">
              {p.date.slice(5)}
            </text>
          ) : null
        )}
      </svg>
    </div>
  );
}

export default function HistoricalCrowdedFlowPage() {
  const [ofiThreshold, setOfiThreshold] = useState<number>(2500);
  const [otmPts, setOtmPts] = useState<number>(15);
  const [maxLambda, setMaxLambda] = useState<string>("");
  const [sideMode, setSideMode] = useState<CrowdedFlowSideMode>("BOTH");

  const [data, setData] = useState<CrowdedFlowBacktestResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [syncing, setSyncing] = useState<boolean>(false);
  const [syncMsg, setSyncMsg] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const runBacktest = useCallback(async () => {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/crowded-flow/backtest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: ctrl.signal,
        body: JSON.stringify({
          ticker: "SPX",
          ofi_threshold: ofiThreshold,
          otm_distance_pts: otmPts,
          wing_width: 10.0,
          max_kyles_lambda: maxLambda.trim() ? Number(maxLambda) : null,
          side_mode: sideMode,
        }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as CrowdedFlowBacktestResponse;
      if (!ctrl.signal.aborted) setData(json);
    } catch (err) {
      if (err instanceof Error && err.name === "AbortError") return;
      setError(err instanceof Error ? err.message : "Backtest failed");
    } finally {
      if (abortRef.current === ctrl) setLoading(false);
    }
  }, [ofiThreshold, otmPts, maxLambda, sideMode]);

  useEffect(() => {
    void runBacktest();
    return () => abortRef.current?.abort();
  }, [runBacktest]);

  const handleSyncMore = async () => {
    setSyncing(true);
    setSyncMsg(null);
    try {
      const res = await fetch(`${API_BASE}/api/crowded-flow/sync`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ticker: "SPX", start_date: "2026-01-01", max_days: 5 }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as CrowdedFlowSyncResponse;
      setSyncMsg(
        `Synced ${json.synced_dates.length} new session(s) (${json.total_cached_count} total cached).`
      );
      await runBacktest();
    } catch (err) {
      setSyncMsg(err instanceof Error ? `Sync failed: ${err.message}` : "Sync failed");
    } finally {
      setSyncing(false);
    }
  };

  const s = data?.summary;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <LineChart className="h-5 w-5 text-amber-400" />
            <h1 className="text-base font-bold uppercase tracking-wider text-white">
              Historical Crowded-Flow Fade — OPRA Microstructure Backtest
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Audits 10-Wide OTM Credit Spreads fading extreme 15m single-leg aggressive sweeps across all{" "}
            <strong className="text-slate-200">{data?.cached_days_count ?? "—"}</strong> cached OPRA tick sessions (with live FADE vs. Placebo FOLLOW verification).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/crowded-flow"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-teal-300 hover:border-teal-500/40"
          >
            <Waves className="h-3.5 w-3.5" />
            Live Desk
          </Link>
          <Link
            href="/simulated-crowded-flow"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-sky-300 hover:border-sky-500/40"
          >
            <FastForward className="h-3.5 w-3.5" />
            Simulated
          </Link>
          <button
            type="button"
            onClick={() => void handleSyncMore()}
            disabled={syncing}
            className="inline-flex items-center gap-1.5 rounded-md border border-teal-500/40 bg-teal-500/15 px-2.5 py-1.5 text-[11px] font-semibold text-teal-200 hover:bg-teal-500/25 disabled:opacity-50"
          >
            <CloudDownload className="h-3.5 w-3.5" />
            {syncing ? "Syncing 5 Days…" : "Sync +5 Dates"}
          </button>
        </div>
      </div>

      {syncMsg && (
        <div className="rounded-md border border-teal-500/35 bg-teal-500/10 px-3 py-2 text-xs text-teal-200">
          {syncMsg}
        </div>
      )}

      {/* Filter Bar */}
      <section className="rounded-lg border border-slate-800 bg-[#0b111b] p-3 flex flex-wrap items-end gap-3 text-xs">
        <div>
          <label className="block text-[10px] uppercase text-slate-500 mb-1">|15m Aggr OFI| ≥</label>
          <input
            type="number"
            step={250}
            value={ofiThreshold}
            onChange={(e) => setOfiThreshold(Number(e.target.value) || 2500)}
            className="w-24 rounded border border-slate-700 bg-[#070b11] px-2 py-1.5 font-mono-num text-xs text-white"
          />
        </div>
        <div>
          <label className="block text-[10px] uppercase text-slate-500 mb-1">OTM Distance</label>
          <select
            value={otmPts}
            onChange={(e) => setOtmPts(Number(e.target.value))}
            className="rounded border border-slate-700 bg-[#070b11] px-2 py-1.5 font-mono-num text-xs text-white"
          >
            <option value={15}>15 pts OTM (Standard)</option>
            <option value={20}>20 pts OTM (Conservative)</option>
          </select>
        </div>
        <div>
          <label className="block text-[10px] uppercase text-slate-500 mb-1">Max Kyle&apos;s λ</label>
          <select
            value={maxLambda}
            onChange={(e) => setMaxLambda(e.target.value)}
            className="rounded border border-slate-700 bg-[#070b11] px-2 py-1.5 font-mono-num text-xs text-white"
          >
            <option value="">No cap</option>
            <option value="8">λ ≤ 8.0 (Pinning)</option>
          </select>
        </div>
        <div>
          <label className="block text-[10px] uppercase text-slate-500 mb-1">Side</label>
          <select
            value={sideMode}
            onChange={(e) => setSideMode(e.target.value as CrowdedFlowSideMode)}
            className="rounded border border-slate-700 bg-[#070b11] px-2 py-1.5 text-xs text-white"
          >
            <option value="BOTH">Both Sides</option>
            <option value="BEAR_CALL_ONLY">Bear Call Only</option>
            <option value="BULL_PUT_ONLY">Bull Put Only</option>
          </select>
        </div>
        <button
          type="button"
          onClick={() => {
            setOfiThreshold(2500);
            setOtmPts(15);
            setMaxLambda("");
            setSideMode("BOTH");
          }}
          className="rounded border border-teal-500/40 bg-teal-500/10 px-2.5 py-1.5 text-[11px] font-semibold text-teal-300"
        >
          Preset: Standard 15pt
        </button>
        <button
          type="button"
          onClick={() => {
            setOfiThreshold(2500);
            setOtmPts(20);
            setMaxLambda("8");
            setSideMode("BOTH");
          }}
          className="rounded border border-sky-500/40 bg-sky-500/10 px-2.5 py-1.5 text-[11px] font-semibold text-sky-300"
        >
          Preset: Conservative 20pt + λ≤8
        </button>
        <button
          type="button"
          onClick={() => void runBacktest()}
          className="ml-auto inline-flex items-center gap-1 rounded border border-slate-700 bg-[#070b11] px-2.5 py-1.5 text-[11px] font-semibold text-slate-200"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Run
        </button>
      </section>

      {error && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">{error}</div>
      )}

      {s && (
        <>
          {/* KPI Strip */}
          <section className="grid grid-cols-2 gap-2.5 md:grid-cols-3 xl:grid-cols-6">
            <div className="rounded-lg border border-emerald-500/35 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Total Limit P&amp;L</div>
              <div
                data-testid="cf-bt-total-pnl"
                className={`mt-1 font-mono-num text-xl font-bold ${
                  s.total_limit_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {fmtUsd(s.total_limit_pnl)}
              </div>
              <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
                Nat: {fmtUsd(s.total_natural_pnl)}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Win Rate</div>
              <div data-testid="cf-bt-win-rate" className="mt-1 font-mono-num text-xl font-bold text-white">
                {s.win_rate_pct.toFixed(1)}%
              </div>
              <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
                {s.wins}W / {s.losses}L ({s.total_trades}/{s.total_days_scanned} days)
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Profit Factor</div>
              <div className="mt-1 font-mono-num text-xl font-bold text-teal-300">
                {s.profit_factor.toFixed(2)}
              </div>
              <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
                Nat PF: {s.profit_factor_natural.toFixed(2)} · t {s.t_stat >= 0 ? "+" : ""}
                {s.t_stat.toFixed(2)}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Max Drawdown</div>
              <div className="mt-1 font-mono-num text-xl font-bold text-amber-300">
                ${s.max_drawdown.toLocaleString("en-US", { maximumFractionDigits: 0 })}
              </div>
              <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
                Avg Cr ${s.avg_credit_limit.toFixed(2)} · Max L streak {s.max_consecutive_losses}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Bear Call / Bull Put</div>
              <div className="mt-1 font-mono-num text-sm font-bold text-white">
                BC {s.bear_call.win_rate_pct.toFixed(0)}% ({fmtUsd(s.bear_call.limit_pnl)})
              </div>
              <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
                BP {s.bull_put.win_rate_pct.toFixed(0)}% ({fmtUsd(s.bull_put.limit_pnl)})
              </div>
            </div>

            <div className="rounded-lg border border-teal-500/35 bg-teal-950/15 p-3">
              <div className="flex items-center gap-1 text-[10px] uppercase text-teal-300">
                <ShieldCheck className="h-3 w-3" /> Placebo FOLLOW
              </div>
              <div className="mt-1 font-mono-num text-base font-bold text-rose-300">
                {fmtUsd(s.placebo_follow_limit_pnl)} ({s.placebo_follow_win_rate_pct.toFixed(1)}%)
              </div>
              <div className="mt-0.5 font-mono-num text-[10px] text-emerald-300">
                Fade Alpha: {fmtUsd(s.total_limit_pnl - s.placebo_follow_limit_pnl)}
              </div>
            </div>
          </section>

          {/* Equity Curve + Monthly Breakdown */}
          <section className="grid grid-cols-1 gap-3 lg:grid-cols-3">
            <div className="lg:col-span-2">
              <EquityCurveSvg points={data.equity_curve} />
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3 overflow-x-auto">
              <div className="mb-2 text-xs font-bold uppercase tracking-wider text-white">
                Monthly Breakdown ({s.green_months}/{s.total_months} Green)
              </div>
              <table className="w-full text-left text-xs border-collapse">
                <thead>
                  <tr className="border-b border-slate-800 text-[10px] uppercase text-slate-500">
                    <th className="py-1.5">Month</th>
                    <th className="py-1.5 text-right">N</th>
                    <th className="py-1.5 text-right">WR</th>
                    <th className="py-1.5 text-right">Limit</th>
                    <th className="py-1.5 text-right">Nat</th>
                  </tr>
                </thead>
                <tbody>
                  {data.monthly.map((m) => (
                    <tr key={m.period} className="border-b border-slate-800/50 font-mono-num">
                      <td className="py-1.5 text-slate-200">{m.period}</td>
                      <td className="py-1.5 text-right text-slate-400">{m.trades}</td>
                      <td className="py-1.5 text-right text-slate-300">
                        {m.trades > 0 ? ((100 * m.wins) / m.trades).toFixed(0) : "0"}%
                      </td>
                      <td className={`py-1.5 text-right font-semibold ${m.limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                        {fmtUsd(m.limit_pnl)}
                      </td>
                      <td className={`py-1.5 text-right ${m.natural_pnl >= 0 ? "text-emerald-400/80" : "text-rose-400/80"}`}>
                        {fmtUsd(m.natural_pnl)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          {/* Trade Blotter */}
          <section className="rounded-lg border border-slate-800 bg-[#0b111b] overflow-hidden">
            <div className="border-b border-slate-800 px-4 py-2.5 flex items-center justify-between">
              <h2 className="text-xs font-bold uppercase tracking-wider text-white">
                Settled Trade Blotter ({data.trades.length} Trades — click date to replay in Simulated)
              </h2>
            </div>
            <div className="overflow-x-auto">
              <table data-testid="cf-bt-trades-table" className="w-full text-left text-xs border-collapse">
                <thead>
                  <tr className="border-b border-slate-800 bg-[#070b11] text-[10px] uppercase text-slate-500">
                    <th className="px-3 py-2">Date</th>
                    <th className="px-3 py-2">Entry</th>
                    <th className="px-3 py-2">Spread</th>
                    <th className="px-3 py-2 text-right">15m OFI</th>
                    <th className="px-3 py-2 text-right">λ</th>
                    <th className="px-3 py-2 text-right">Spot → Settle</th>
                    <th className="px-3 py-2 text-right">Credit</th>
                    <th className="px-3 py-2 text-right">Limit P&amp;L</th>
                    <th className="px-3 py-2 text-right">Nat P&amp;L</th>
                  </tr>
                </thead>
                <tbody>
                  {data.trades.map((t) => (
                    <tr key={t.date} className="border-b border-slate-800/50 hover:bg-slate-800/30 font-mono-num">
                      <td className="px-3 py-2">
                        <Link href={`/simulated-crowded-flow?date=${t.date}`} className="text-sky-300 hover:underline">
                          {t.date}
                        </Link>
                      </td>
                      <td className="px-3 py-2 text-slate-300">{t.entry_time_cst}</td>
                      <td className="px-3 py-2 font-semibold text-white">
                        {t.direction === "BEAR_CALL_SPREAD" ? "BC" : "BP"} {fmtStrike(t.short_strike)}/{fmtStrike(t.long_strike)}
                        {t.right}
                      </td>
                      <td className={`px-3 py-2 text-right ${t.aggr_ofi_15m > 0 ? "text-rose-300" : "text-emerald-300"}`}>
                        {t.aggr_ofi_15m >= 0 ? "+" : ""}
                        {t.aggr_ofi_15m.toLocaleString()}
                      </td>
                      <td className="px-3 py-2 text-right text-slate-300">{t.kyles_lambda.toFixed(1)}</td>
                      <td className="px-3 py-2 text-right text-slate-300">
                        {t.spot_entry.toFixed(1)} → {t.settle_spot.toFixed(1)}
                      </td>
                      <td className="px-3 py-2 text-right text-slate-200">${t.credit_limit.toFixed(2)}</td>
                      <td className={`px-3 py-2 text-right font-bold ${t.is_win ? "text-emerald-300" : "text-rose-300"}`}>
                        {fmtUsd(t.limit_pnl)}
                      </td>
                      <td className={`px-3 py-2 text-right ${t.natural_pnl >= 0 ? "text-emerald-400/80" : "text-rose-400/80"}`}>
                        {fmtUsd(t.natural_pnl)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}

      {loading && !data && (
        <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-8 text-center text-xs text-slate-400">
          Running Crowded-Flow Fade backtest across cached OPRA tick sessions…
        </div>
      )}
    </div>
  );
}
