"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { Clock, FastForward, LineChart, Loader2, Lock, Unlock } from "lucide-react";
import type {
  Last10mSideMode,
  Last30mEquityPoint,
  Last5mBacktestResponse,
  Last5mDquoteFilter,
  Last5mTripleConflictMode,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
type RangePreset = "1M" | "3M" | "6M" | "1Y" | "ALL";
type TradeFilter = "ALL" | "BULL_PUT" | "BEAR_CALL" | "ACCEL" | "REVERSAL" | "FRESH" | "WINS" | "LOSSES";

function fmtUsd(v: number): string {
  return `${v >= 0 ? "+" : "-"}$${Math.abs(v).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
}

function fmtStrike(v: number): string {
  return Number.isInteger(v) ? String(v) : v.toFixed(1);
}

function subtractMonthsIso(endIso: string, months: number): string {
  const [y, m, d] = endIso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1 - months, d)).toISOString().slice(0, 10);
}

function EquityCurveSvg({ points }: { points: Last30mEquityPoint[] }) {
  if (points.length === 0) return null;
  const width = 660;
  const height = 185;
  const padL = 56;
  const padR = 14;
  const padT = 14;
  const padB = 22;
  const innerW = width - padL - padR;
  const innerH = height - padT - padB;
  const allV = [0, ...points.map((p) => p.cumulative_limit_pnl), ...points.map((p) => p.cumulative_natural_pnl)];
  const minV = Math.min(...allV);
  const maxV = Math.max(...allV);
  const xAt = (i: number) => padL + (i / Math.max(1, points.length - 1)) * innerW;
  const yAt = (v: number) => padT + ((maxV - v) / Math.max(1, maxV - minV)) * innerH;
  const limPath = points.map((p, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(p.cumulative_limit_pnl).toFixed(1)}`).join(" ");
  const natPath = points.map((p, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(p.cumulative_natural_pnl).toFixed(1)}`).join(" ");

  return (
    <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
      <div className="mb-2 flex items-center justify-between text-xs">
        <span className="font-bold uppercase tracking-wider text-white">Cumulative P&amp;L Curve (1x Contract)</span>
        <div className="flex items-center gap-3 text-[10px]">
          <span className="text-orange-300">— Limit Fill</span>
          <span className="text-sky-400">--- Natural Fill</span>
        </div>
      </div>
      <svg viewBox={`0 0 ${width} ${height}`} className="w-full h-44 overflow-visible">
        <line x1={padL} x2={width - padR} y1={yAt(0)} y2={yAt(0)} stroke="#334155" strokeDasharray="3 3" />
        <text x={padL - 5} y={yAt(maxV) + 3} textAnchor="end" fill="#64748b" fontSize="9" fontFamily="monospace">
          {fmtUsd(maxV)}
        </text>
        <text x={padL - 5} y={yAt(minV) + 3} textAnchor="end" fill="#64748b" fontSize="9" fontFamily="monospace">
          {fmtUsd(minV)}
        </text>
        <path d={natPath} fill="none" stroke="#38bdf8" strokeWidth="1.4" strokeDasharray="4 3" />
        <path d={limPath} fill="none" stroke="#fb923c" strokeWidth="2.2" />
      </svg>
    </div>
  );
}

export default function HistoricalLast5MinsPage() {
  const [researchMode, setResearchMode] = useState(false);
  const [wingWidth, setWingWidth] = useState<number>(10);
  const [otmCushion, setOtmCushion] = useState<number>(5);
  const [bar55Thresh, setBar55Thresh] = useState<number>(2.0);
  const [minCredit, setMinCredit] = useState<number>(0.20);
  const [dquoteFilter, setDquoteFilter] = useState<Last5mDquoteFilter>("ALL");
  const [sideMode, setSideMode] = useState<Last10mSideMode>("BOTH");
  const [tripleConflictMode, setTripleConflictMode] = useState<Last5mTripleConflictMode>("STEP_OUT_10PT");
  const [skipMonthEnd, setSkipMonthEnd] = useState<boolean>(false);
  const [requireContango, setRequireContango] = useState<boolean>(false);
  const [enforceKillSwitch, setEnforceKillSwitch] = useState<boolean>(true);

  const [rangePreset, setRangePreset] = useState<RangePreset>("ALL");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [tradeFilter, setTradeFilter] = useState<TradeFilter>("ALL");

  const [data, setData] = useState<Last5mBacktestResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const runBacktest = useCallback(
    async (overrideStart?: string, overrideEnd?: string) => {
      setLoading(true);
      setError(null);
      const sD = overrideStart !== undefined ? overrideStart : startDate;
      const eD = overrideEnd !== undefined ? overrideEnd : endDate;
      try {
        const res = await fetch(`${API_BASE}/api/last5m/backtest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ticker: "SPX",
            start_date: sD || null,
            end_date: eD || null,
            wing_width: researchMode ? wingWidth : 10,
            otm_cushion_pts: researchMode ? otmCushion : 5,
            bar55_threshold_pts: researchMode ? bar55Thresh : 2.0,
            min_credit_limit: researchMode ? minCredit : 0.20,
            dquote_filter: researchMode ? dquoteFilter : "ALL",
            side_mode: researchMode ? sideMode : "BOTH",
            triple_conflict_mode: researchMode ? tripleConflictMode : "STEP_OUT_10PT",
            skip_month_end: researchMode ? skipMonthEnd : false,
            require_contango: researchMode ? requireContango : false,
            enforce_kill_switch: enforceKillSwitch,
          }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = (await res.json()) as Last5mBacktestResponse;
        setData(json);
        if (!sD && json.available_start_date) setStartDate(json.available_start_date);
        if (!eD && json.available_end_date) setEndDate(json.available_end_date);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to run Last 5 Mins backtest");
      } finally {
        setLoading(false);
      }
    },
    [startDate, endDate, researchMode, wingWidth, otmCushion, bar55Thresh, minCredit, dquoteFilter, sideMode, tripleConflictMode, skipMonthEnd, requireContango, enforceKillSwitch]
  );

  useEffect(() => {
    void runBacktest();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [researchMode, wingWidth, otmCushion, bar55Thresh, minCredit, dquoteFilter, sideMode, tripleConflictMode, skipMonthEnd, requireContango, enforceKillSwitch]);

  const selectRange = (preset: RangePreset) => {
    setRangePreset(preset);
    const availEnd = data?.available_end_date || endDate;
    const availStart = data?.available_start_date || startDate;
    if (!availEnd) return;
    const nextStart =
      preset === "ALL"
        ? availStart || ""
        : subtractMonthsIso(availEnd, preset === "1M" ? 1 : preset === "3M" ? 3 : preset === "6M" ? 6 : 12);
    setStartDate(nextStart);
    setEndDate(availEnd);
    void runBacktest(nextStart, availEnd);
  };

  const filteredTrades = useMemo(() => {
    const all = data?.trades ?? [];
    if (tradeFilter === "BULL_PUT") return all.filter((t) => t.direction === "BULL_PUT_SPREAD");
    if (tradeFilter === "BEAR_CALL") return all.filter((t) => t.direction === "BEAR_CALL_SPREAD");
    if (tradeFilter === "ACCEL") return all.filter((t) => t.dquote_type === "ACCEL");
    if (tradeFilter === "REVERSAL") return all.filter((t) => t.dquote_type === "REVERSAL");
    if (tradeFilter === "FRESH") return all.filter((t) => t.dquote_type === "FRESH");
    if (tradeFilter === "WINS") return all.filter((t) => t.is_win);
    if (tradeFilter === "LOSSES") return all.filter((t) => !t.is_win);
    return all;
  }, [data, tradeFilter]);

  const s = data?.summary;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <LineChart className="h-5 w-5 text-amber-400" />
            <h1 className="text-base font-bold uppercase tracking-wider text-white">
              Historical Last 5 Mins — 5-Year d-Quote Follow Backtest
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            5-year (2022–2026) causal backtest of the 14:56 CST d-Quote Follow Credit Spread. Defaults to{" "}
            <strong className="text-orange-300">
              Live Parity (10w +5pt OTM · Auto +10pt on Triple-Conflict · |14:55| ≥ ±2.0p · Min $0.20 Cr)
            </strong>
            .
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Link
            href="/last-5-mins"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-orange-300 hover:border-orange-500/40"
          >
            <Clock className="h-3.5 w-3.5" />
            Live
          </Link>
          <Link
            href="/simulated-last-5-mins"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-sky-300 hover:border-sky-500/40"
          >
            <FastForward className="h-3.5 w-3.5" />
            Simulated
          </Link>
        </div>
      </div>

      {/* Controls Bar */}
      <section className="rounded-lg border border-slate-800 bg-[#0b111b] p-3 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setResearchMode((v) => !v)}
              className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1.5 text-[11px] font-semibold ${
                researchMode
                  ? "border-amber-500/45 bg-amber-500/15 text-amber-200"
                  : "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
              }`}
            >
              {researchMode ? <Unlock className="h-3.5 w-3.5" /> : <Lock className="h-3.5 w-3.5" />}
              {researchMode ? "Research Mode (Unlocked)" : "Live Parity Lock (10w +5pt / +10pt TC)"}
            </button>

            <label className="inline-flex items-center gap-1.5 rounded border border-emerald-500/35 bg-emerald-950/20 px-2.5 py-1 text-[11px] text-slate-200 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={enforceKillSwitch}
                onChange={(e) => setEnforceKillSwitch(e.target.checked)}
                className="rounded border-slate-600 bg-slate-950 text-emerald-500"
              />
              <span>10t Kill Switch (&lt; -$500 / &lt; 70% WR)</span>
              {data?.kill_switch && (
                <span
                  className={`rounded-full border px-1.5 py-0.5 text-[10px] font-bold ${
                    data.kill_switch.status === "STAND_DOWN"
                      ? "border-rose-500/50 bg-rose-500/20 text-rose-200"
                      : "border-emerald-500/40 bg-emerald-500/20 text-emerald-200"
                  }`}
                >
                  {data.kill_switch.status}
                  {(data.summary.kill_switch_skipped ?? 0) > 0
                    ? ` · ${data.summary.kill_switch_skipped} skipped`
                    : ""}
                </span>
              )}
            </label>

            <div className="inline-flex rounded border border-slate-800 bg-[#060a10] p-0.5 text-[11px]">
              {(["1M", "3M", "6M", "1Y", "ALL"] as RangePreset[]).map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => selectRange(p)}
                  className={`rounded px-2.5 py-1 font-semibold ${
                    rangePreset === p ? "bg-orange-500/20 text-orange-200" : "text-slate-400 hover:text-white"
                  }`}
                >
                  {p}
                </button>
              ))}
            </div>
          </div>

          <div className="flex items-center gap-2 text-xs">
            <input
              type="date"
              value={startDate}
              onChange={(e) => setStartDate(e.target.value)}
              className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-200"
            />
            <span className="text-slate-500">→</span>
            <input
              type="date"
              value={endDate}
              onChange={(e) => setEndDate(e.target.value)}
              className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-200"
            />
            <button
              type="button"
              onClick={() => void runBacktest()}
              className="rounded border border-orange-500/45 bg-orange-500/15 px-3 py-1 font-semibold text-orange-200 hover:bg-orange-500/25"
            >
              Run
            </button>
          </div>
        </div>

        {researchMode && (
          <div className="flex flex-wrap items-center gap-3 border-t border-slate-800 pt-2.5 text-xs">
            <label className="flex items-center gap-1.5 text-slate-400">
              Width:
              <select
                value={wingWidth}
                onChange={(e) => setWingWidth(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={5}>5-Wide</option>
                <option value={10}>10-Wide</option>
                <option value={15}>15-Wide</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              Cushion:
              <select
                value={otmCushion}
                onChange={(e) => setOtmCushion(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={5}>+5pt OTM (Default)</option>
                <option value={0}>OTM0 (floor5/ceil5)</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              |14:55| ≥:
              <select
                value={bar55Thresh}
                onChange={(e) => setBar55Thresh(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={1.5}>±1.5 pts</option>
                <option value={2.0}>±2.0 pts (Default)</option>
                <option value={2.5}>±2.5 pts</option>
                <option value={3.0}>±3.0 pts</option>
                <option value={4.0}>±4.0 pts</option>
                <option value={5.0}>±5.0 pts</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              Min Cr:
              <select
                value={minCredit}
                onChange={(e) => setMinCredit(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={0.15}>$0.15</option>
                <option value={0.20}>$0.20</option>
                <option value={0.35}>$0.35</option>
                <option value={0.50}>$0.50</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              d-Quote Type:
              <select
                value={dquoteFilter}
                onChange={(e) => setDquoteFilter(e.target.value as Last5mDquoteFilter)}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value="ALL">All Types</option>
                <option value="ACCEL">ACCEL Only</option>
                <option value="REVERSAL">REVERSAL Only</option>
                <option value="FRESH">FRESH Only</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              Side:
              <select
                value={sideMode}
                onChange={(e) => setSideMode(e.target.value as Last10mSideMode)}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value="BOTH">Both</option>
                <option value="BULL_PUT_ONLY">Bull Put Only</option>
                <option value="BEAR_CALL_ONLY">Bear Call Only</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              Triple-Conflict:
              <select
                value={tripleConflictMode}
                onChange={(e) => setTripleConflictMode(e.target.value as Last5mTripleConflictMode)}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value="STEP_OUT_10PT">Auto +10pt OTM (Option A)</option>
                <option value="SKIP">Skip (Stand Down)</option>
                <option value="OFF">Off (Baseline)</option>
              </select>
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300">
              <input type="checkbox" checked={skipMonthEnd} onChange={(e) => setSkipMonthEnd(e.target.checked)} />
              Skip Month-End
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300">
              <input type="checkbox" checked={requireContango} onChange={(e) => setRequireContango(e.target.checked)} />
              VIX Contango
            </label>
          </div>
        )}
      </section>

      {error && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">{error}</div>
      )}

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-lg border border-slate-800 bg-[#0b111b] p-8 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-orange-400" /> Running 5-year Last 5 Mins d-Quote backtest…
        </div>
      )}

      {!loading && data && s && (
        <>
          <section className="grid grid-cols-2 gap-2.5 md:grid-cols-6">
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Total Limit P&amp;L</div>
              <div className={`mt-1 font-mono-num text-xl font-bold ${s.total_limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                {fmtUsd(s.total_limit_pnl)}
              </div>
              <div className="text-[10px] text-slate-400">Nat {fmtUsd(s.total_natural_pnl)}</div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Win Rate</div>
              <div className="mt-1 font-mono-num text-xl font-bold text-white">{s.win_rate_pct.toFixed(1)}%</div>
              <div className="text-[10px] text-slate-400">
                {s.wins}W / {s.losses}L ({s.total_trades} trades)
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Profit Factor</div>
              <div className="mt-1 font-mono-num text-xl font-bold text-orange-300">{s.profit_factor.toFixed(2)}</div>
              <div className="text-[10px] text-slate-400">t-stat {s.t_stat.toFixed(2)}</div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Avg / Trade</div>
              <div className="mt-1 font-mono-num text-xl font-bold text-emerald-300">{fmtUsd(s.avg_trade_limit_pnl)}</div>
              <div className="text-[10px] text-slate-400">Avg Cr ${s.avg_credit_limit.toFixed(2)}</div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Max Drawdown</div>
              <div className="mt-1 font-mono-num text-xl font-bold text-rose-300">-${s.max_drawdown.toFixed(0)}</div>
              <div className="text-[10px] text-slate-400">Max Streak {s.max_consecutive_losses}L</div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Green Years</div>
              <div className="mt-1 font-mono-num text-xl font-bold text-sky-300">
                {s.green_years}/{s.total_years}
              </div>
              <div className="text-[10px] text-slate-400">
                Months {s.green_months}/{s.total_months}
              </div>
            </div>
          </section>

          <section className="grid grid-cols-1 gap-3 lg:grid-cols-3">
            <div className="lg:col-span-2">
              <EquityCurveSvg points={data.equity_curve} />
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3 space-y-2.5 text-xs">
              <div className="font-bold uppercase tracking-wider text-white">Yearly &amp; Regime Breakdown</div>
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-slate-800 text-[10px] uppercase text-slate-500">
                    <th className="py-1">Year</th>
                    <th className="py-1 text-right">Trades</th>
                    <th className="py-1 text-right">WR</th>
                    <th className="py-1 text-right">Limit</th>
                    <th className="py-1 text-right">Natural</th>
                  </tr>
                </thead>
                <tbody>
                  {data.yearly.map((y) => (
                    <tr key={y.period} className="border-b border-slate-800/50 font-mono-num">
                      <td className="py-1 text-slate-200">{y.period}</td>
                      <td className="py-1 text-right text-slate-400">{y.trades}</td>
                      <td className="py-1 text-right text-slate-300">
                        {y.trades > 0 ? `${((100 * y.wins) / y.trades).toFixed(0)}%` : "—"}
                      </td>
                      <td className={`py-1 text-right font-bold ${y.limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                        {fmtUsd(y.limit_pnl)}
                      </td>
                      <td className={`py-1 text-right ${y.natural_pnl >= 0 ? "text-sky-300" : "text-rose-400"}`}>
                        {fmtUsd(y.natural_pnl)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>

              <div className="grid grid-cols-2 gap-1.5 border-t border-slate-800 pt-2 text-[11px]">
                <div className="rounded border border-slate-800 bg-[#060a10] p-2">
                  <div className="text-[9px] uppercase text-emerald-400">Bull Put ({s.bull_put.trades})</div>
                  <div className="font-mono-num font-bold text-white">
                    {s.bull_put.win_rate_pct.toFixed(1)}% · {fmtUsd(s.bull_put.limit_pnl)}
                  </div>
                  <div className="text-[10px] text-slate-400">PF {s.bull_put.profit_factor.toFixed(2)}</div>
                </div>
                <div className="rounded border border-slate-800 bg-[#060a10] p-2">
                  <div className="text-[9px] uppercase text-rose-400">Bear Call ({s.bear_call.trades})</div>
                  <div className="font-mono-num font-bold text-white">
                    {s.bear_call.win_rate_pct.toFixed(1)}% · {fmtUsd(s.bear_call.limit_pnl)}
                  </div>
                  <div className="text-[10px] text-slate-400">PF {s.bear_call.profit_factor.toFixed(2)}</div>
                </div>
              </div>

              <div className="grid grid-cols-3 gap-1.5 text-[10px]">
                {[
                  { label: "ACCEL", st: s.accel, cls: "text-emerald-300" },
                  { label: "REVERSAL", st: s.reversal, cls: "text-amber-300" },
                  { label: "FRESH", st: s.fresh, cls: "text-sky-300" },
                ].map(({ label, st, cls }) => (
                  <div key={label} className="rounded border border-slate-800 bg-[#060a10] p-1.5">
                    <div className={`font-bold ${cls}`}>
                      {label} ({st.trades})
                    </div>
                    <div className="font-mono-num text-white">{st.win_rate_pct.toFixed(0)}% WR</div>
                    <div className="font-mono-num text-slate-400">{fmtUsd(st.limit_pnl)}</div>
                  </div>
                ))}
              </div>
            </div>
          </section>

          {/* Settled Trade Blotter */}
          <section className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-bold uppercase tracking-wider text-white">
                Settled Trade Blotter ({filteredTrades.length} trades)
              </span>
              <div className="flex flex-wrap gap-1 text-[10px]">
                {(["ALL", "BULL_PUT", "BEAR_CALL", "ACCEL", "REVERSAL", "FRESH", "WINS", "LOSSES"] as TradeFilter[]).map(
                  (f) => (
                    <button
                      key={f}
                      type="button"
                      onClick={() => setTradeFilter(f)}
                      className={`rounded border px-2 py-0.5 font-semibold ${
                        tradeFilter === f
                          ? "border-orange-500/45 bg-orange-500/15 text-orange-200"
                          : "border-slate-800 bg-[#060a10] text-slate-400 hover:text-white"
                      }`}
                    >
                      {f.replace("_", " ")}
                    </button>
                  )
                )}
              </div>
            </div>

            <div className="overflow-x-auto max-h-[420px]">
              <table className="w-full text-left border-collapse text-xs">
                <thead className="sticky top-0 bg-[#0b111b]">
                  <tr className="border-b border-slate-800 text-[10px] uppercase text-slate-500">
                    <th className="py-1.5 pr-3">Date</th>
                    <th className="py-1.5 pr-3">Side</th>
                    <th className="py-1.5 pr-3">Type</th>
                    <th className="py-1.5 pr-3 text-right">14:55 Bar</th>
                    <th className="py-1.5 pr-3">Strikes</th>
                    <th className="py-1.5 pr-3 text-right">Credit (Lim/Nat)</th>
                    <th className="py-1.5 pr-3 text-right">Settle</th>
                    <th className="py-1.5 pr-3 text-right">Limit P&amp;L</th>
                    <th className="py-1.5 pr-3 text-right">Nat P&amp;L</th>
                    <th className="py-1.5 text-right">Replay</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredTrades.map((t) => (
                    <tr key={t.date} className="border-b border-slate-800/40 font-mono-num hover:bg-slate-800/20">
                      <td className="py-1.5 pr-3 text-slate-200">{t.date}</td>
                      <td className="py-1.5 pr-3">
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                            t.direction === "BULL_PUT_SPREAD"
                              ? "bg-emerald-500/15 text-emerald-300"
                              : "bg-rose-500/15 text-rose-300"
                          }`}
                        >
                          {t.direction === "BULL_PUT_SPREAD" ? "BULL PUT" : "BEAR CALL"}
                        </span>
                      </td>
                      <td className="py-1.5 pr-3">
                        <span className="rounded border border-slate-700 bg-[#060a10] px-1.5 py-0.5 text-[10px] text-slate-300">
                          {t.dquote_type}
                        </span>
                      </td>
                      <td className={`py-1.5 pr-3 text-right ${t.bar55_pts >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                        {t.bar55_pts >= 0 ? "+" : ""}
                        {t.bar55_pts.toFixed(2)}p
                      </td>
                      <td className="py-1.5 pr-3 text-white">
                        {fmtStrike(t.short_strike)}/{fmtStrike(t.long_strike)}
                        {t.right}
                        {t.stepped_out_10pt && (
                          <span
                            title="Triple-Conflict Short-Gamma Reversal (opposes MOC + day trend under Neg GEX) — auto stepped out to +10pt OTM"
                            className="ml-1.5 rounded border border-amber-500/40 bg-amber-500/15 px-1 py-0.5 text-[9px] font-bold text-amber-300"
                          >
                            +10pt TC
                          </span>
                        )}
                      </td>
                      <td className="py-1.5 pr-3 text-right text-slate-300">
                        ${t.credit_limit.toFixed(2)} / ${t.credit_natural.toFixed(2)}
                      </td>
                      <td className="py-1.5 pr-3 text-right text-slate-300">{t.settle_spot.toFixed(2)}</td>
                      <td className={`py-1.5 pr-3 text-right font-bold ${t.limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                        {fmtUsd(t.limit_pnl)}
                      </td>
                      <td className={`py-1.5 pr-3 text-right ${t.natural_pnl >= 0 ? "text-sky-300" : "text-rose-400"}`}>
                        {fmtUsd(t.natural_pnl)}
                      </td>
                      <td className="py-1.5 text-right">
                        <Link
                          href={`/simulated-last-5-mins?date=${t.date}`}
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
          </section>
        </>
      )}
    </div>
  );
}
