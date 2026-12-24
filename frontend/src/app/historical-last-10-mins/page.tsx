"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { FastForward, Flame, LineChart, Loader2, Lock, Unlock } from "lucide-react";
import type { Last10mBacktestResponse, Last10mSideMode, Last30mEquityPoint } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
type RangePreset = "1M" | "3M" | "6M" | "1Y" | "ALL";
type TradeFilter = "ALL" | "BULL_PUT" | "BEAR_CALL" | "WINS" | "LOSSES" | "DQUOTE";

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
          <span className="text-fuchsia-300">— Limit Fill</span>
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
        <path d={limPath} fill="none" stroke="#e879f9" strokeWidth="2.2" />
      </svg>
    </div>
  );
}

export default function HistoricalLast10MinsPage() {
  const [researchMode, setResearchMode] = useState(false);
  const [wingWidth, setWingWidth] = useState<number>(10);
  const [shockThresh, setShockThresh] = useState<number>(3.5);
  const [otmCushion, setOtmCushion] = useState<number>(0);
  const [skipMonthEnd, setSkipMonthEnd] = useState<boolean>(true);
  const [requireContango, setRequireContango] = useState<boolean>(true);
  const [requireCounterDay, setRequireCounterDay] = useState<boolean>(true);
  const [minMocBar, setMinMocBar] = useState<number>(1.5);
  const [sideMode, setSideMode] = useState<Last10mSideMode>("BEAR_CALL_ONLY");
  const [enforceKillSwitch, setEnforceKillSwitch] = useState<boolean>(true);

  const [rangePreset, setRangePreset] = useState<RangePreset>("ALL");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [tradeFilter, setTradeFilter] = useState<TradeFilter>("ALL");

  const [data, setData] = useState<Last10mBacktestResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const runBacktest = useCallback(
    async (overrideStart?: string, overrideEnd?: string) => {
      setLoading(true);
      setError(null);
      const sD = overrideStart !== undefined ? overrideStart : startDate;
      const eD = overrideEnd !== undefined ? overrideEnd : endDate;
      try {
        const res = await fetch(`${API_BASE}/api/last10m/backtest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ticker: "SPX",
            start_date: sD || null,
            end_date: eD || null,
            wing_width: researchMode ? wingWidth : 10,
            shock_threshold_pts: researchMode ? shockThresh : 3.5,
            otm_cushion_pts: researchMode ? otmCushion : 0,
            skip_month_end: researchMode ? skipMonthEnd : true,
            require_contango: researchMode ? requireContango : true,
            require_counter_day_trend: researchMode ? requireCounterDay : true,
            min_moc_bar_pts: researchMode ? minMocBar : 1.5,
            side_mode: researchMode ? sideMode : "BEAR_CALL_ONLY",
            enforce_kill_switch: enforceKillSwitch,
          }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = (await res.json()) as Last10mBacktestResponse;
        setData(json);
        if (!sD && json.available_start_date) setStartDate(json.available_start_date);
        if (!eD && json.available_end_date) setEndDate(json.available_end_date);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to run Last 10 Mins backtest");
      } finally {
        setLoading(false);
      }
    },
    [startDate, endDate, researchMode, wingWidth, shockThresh, otmCushion, skipMonthEnd, requireContango, requireCounterDay, minMocBar, sideMode, enforceKillSwitch]
  );

  useEffect(() => {
    void runBacktest();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [researchMode, wingWidth, shockThresh, otmCushion, skipMonthEnd, requireContango, requireCounterDay, minMocBar, sideMode, enforceKillSwitch]);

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
    if (tradeFilter === "WINS") return all.filter((t) => t.is_win);
    if (tradeFilter === "LOSSES") return all.filter((t) => !t.is_win);
    if (tradeFilter === "DQUOTE") return all.filter((t) => t.dquote_reversal);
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
              Historical Last 10 Mins — 5-Year Post-MOC Backtest
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            5-year (2022–2026) historical backtest of the 14:51 CST Post-MOC 10-Wide Credit Spread. Defaults to{" "}
            <strong className="text-fuchsia-300">Live Parity (Bear Call Only · 89.7% WR · PF 4.37 · t = +4.83 · Bull Put Paper/Shadow Only)</strong>.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Link
            href="/last-10-mins"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-fuchsia-300 hover:border-fuchsia-500/40"
          >
            <Flame className="h-3.5 w-3.5" />
            Live
          </Link>
          <Link
            href="/simulated-last-10-mins"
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
              {researchMode ? "Research Mode (Unlocked)" : "Live Parity Lock (Bear Call Only)"}
            </button>

            <label className="inline-flex items-center gap-1.5 rounded border border-emerald-500/35 bg-emerald-950/20 px-2.5 py-1 text-[11px] text-slate-200 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={enforceKillSwitch}
                onChange={(e) => setEnforceKillSwitch(e.target.checked)}
                className="rounded border-slate-600 bg-slate-950 text-emerald-500"
              />
              <span>10t Kill Switch (&lt; -$600 / &lt; 50% WR)</span>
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
                    rangePreset === p ? "bg-fuchsia-500/20 text-fuchsia-200" : "text-slate-400 hover:text-white"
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
              className="rounded border border-fuchsia-500/45 bg-fuchsia-500/15 px-3 py-1 font-semibold text-fuchsia-200 hover:bg-fuchsia-500/25"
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
              Shock ≥:
              <select
                value={shockThresh}
                onChange={(e) => setShockThresh(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={2.5}>±2.5 pts</option>
                <option value={3.5}>±3.5 pts</option>
                <option value={5.0}>±5.0 pts</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              Cushion:
              <select
                value={otmCushion}
                onChange={(e) => setOtmCushion(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={0}>ATM (0pt)</option>
                <option value={5}>Conservative (+5pt OTM)</option>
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
            <label className="inline-flex items-center gap-1.5 text-slate-300">
              <input type="checkbox" checked={skipMonthEnd} onChange={(e) => setSkipMonthEnd(e.target.checked)} />
              Skip Month-End
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300">
              <input
                type="checkbox"
                checked={requireContango}
                onChange={(e) => setRequireContango(e.target.checked)}
              />
              VIX1D &lt; VIX Contango
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300">
              <input
                type="checkbox"
                checked={requireCounterDay}
                onChange={(e) => setRequireCounterDay(e.target.checked)}
              />
              Counter-Day Surprise
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              14:50 Bar ≥:
              <select
                value={minMocBar}
                onChange={(e) => setMinMocBar(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={0}>Off (0p)</option>
                <option value={1.5}>1.5 pts (Option A+)</option>
                <option value={2.0}>2.0 pts</option>
              </select>
            </label>
          </div>
        )}
      </section>

      {error && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">{error}</div>
      )}

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-lg border border-slate-800 bg-[#0b111b] p-8 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-fuchsia-400" /> Running 5-year Post-MOC backtest…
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
              <div className="mt-1 font-mono-num text-xl font-bold text-fuchsia-300">{s.profit_factor.toFixed(2)}</div>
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

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="mb-2 text-xs font-bold uppercase tracking-wider text-white">
                Yearly Breakdown ({s.green_years}/{s.total_years} Green)
              </div>
              <table className="w-full text-left text-xs border-collapse">
                <thead>
                  <tr className="border-b border-slate-800 text-[10px] uppercase text-slate-500">
                    <th className="py-1.5">Year</th>
                    <th className="py-1.5 text-right">N</th>
                    <th className="py-1.5 text-right">WR</th>
                    <th className="py-1.5 text-right">Limit</th>
                    <th className="py-1.5 text-right">Nat</th>
                  </tr>
                </thead>
                <tbody>
                  {data.yearly.map((y) => (
                    <tr key={y.period} className="border-b border-slate-800/50 font-mono-num">
                      <td className="py-1.5 text-slate-200">{y.period}</td>
                      <td className="py-1.5 text-right text-slate-400">{y.trades}</td>
                      <td className="py-1.5 text-right text-slate-300">
                        {y.trades > 0 ? ((100 * y.wins) / y.trades).toFixed(0) : "0"}%
                      </td>
                      <td className={`py-1.5 text-right font-semibold ${y.limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                        {fmtUsd(y.limit_pnl)}
                      </td>
                      <td className={`py-1.5 text-right ${y.natural_pnl >= 0 ? "text-emerald-400/80" : "text-rose-400/80"}`}>
                        {fmtUsd(y.natural_pnl)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>

              <div className="mt-3 grid grid-cols-2 gap-2 border-t border-slate-800 pt-2.5 text-[11px]">
                <div className="rounded border border-slate-800 bg-[#060a10] p-2">
                  <div className="text-[9px] uppercase text-emerald-400">Bull Put ({s.bull_put.trades})</div>
                  <div className="font-mono-num font-bold text-white">
                    {s.bull_put.win_rate_pct.toFixed(1)}% · {fmtUsd(s.bull_put.limit_pnl)}
                  </div>
                </div>
                <div className="rounded border border-slate-800 bg-[#060a10] p-2">
                  <div className="text-[9px] uppercase text-rose-400">Bear Call ({s.bear_call.trades})</div>
                  <div className="font-mono-num font-bold text-white">
                    {s.bear_call.win_rate_pct.toFixed(1)}% · {fmtUsd(s.bear_call.limit_pnl)}
                  </div>
                </div>
              </div>
            </div>
          </section>

          {/* Trade Blotter */}
          <section className="rounded-lg border border-slate-800 bg-[#0b111b] overflow-hidden">
            <div className="border-b border-slate-800 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-xs font-bold uppercase tracking-wider text-white">
                Settled Trade Blotter ({filteredTrades.length} Trades — click date to replay)
              </h2>
              <div className="inline-flex rounded border border-slate-800 bg-[#060a10] p-0.5 text-[10px]">
                {(["ALL", "BULL_PUT", "BEAR_CALL", "WINS", "LOSSES", "DQUOTE"] as TradeFilter[]).map((f) => (
                  <button
                    key={f}
                    type="button"
                    onClick={() => setTradeFilter(f)}
                    className={`rounded px-2 py-1 font-semibold ${
                      tradeFilter === f ? "bg-fuchsia-500/20 text-fuchsia-200" : "text-slate-400 hover:text-white"
                    }`}
                  >
                    {f === "DQUOTE" ? "d-Quote" : f.replace("_", " ")}
                  </button>
                ))}
              </div>
            </div>

            <div className="overflow-x-auto max-h-[420px]">
              <table className="w-full text-left text-xs border-collapse">
                <thead className="sticky top-0 bg-[#070b11]">
                  <tr className="border-b border-slate-800 text-[10px] uppercase text-slate-500">
                    <th className="px-3 py-2">Date</th>
                    <th className="px-3 py-2">Spread</th>
                    <th className="px-3 py-2 text-right">Shock</th>
                    <th className="px-3 py-2 text-right">14:51 → Close</th>
                    <th className="px-3 py-2 text-right">VIX1D/VIX</th>
                    <th className="px-3 py-2 text-right">Credit</th>
                    <th className="px-3 py-2 text-center">d-Quote Reversal</th>
                    <th className="px-3 py-2 text-center">d-Quote Time</th>
                    <th className="px-3 py-2 text-right">Limit P&amp;L</th>
                    <th className="px-3 py-2 text-right">Nat P&amp;L</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredTrades.map((t) => (
                    <tr key={t.date} className="border-b border-slate-800/50 hover:bg-slate-800/30 font-mono-num">
                      <td className="px-3 py-1.5">
                        <Link
                          href={`/simulated-last-10-mins?date=${t.date}`}
                          className="text-sky-400 hover:underline font-semibold"
                        >
                          {t.date}
                        </Link>
                      </td>
                      <td className="px-3 py-1.5">
                        <span className={t.right === "P" ? "text-emerald-300" : "text-rose-300"}>
                          {t.right === "P" ? "BP" : "BC"} {fmtStrike(t.short_strike)}/{fmtStrike(t.long_strike)}
                          {t.right}
                        </span>
                      </td>
                      <td className="px-3 py-1.5 text-right text-fuchsia-300">
                        {t.moc_shock_pts >= 0 ? "+" : ""}
                        {t.moc_shock_pts.toFixed(2)}
                      </td>
                      <td className="px-3 py-1.5 text-right text-slate-300">
                        {t.spot_1451.toFixed(1)} → {t.settle_spot.toFixed(1)}
                      </td>
                      <td className="px-3 py-1.5 text-right text-slate-400">
                        {t.vix1d.toFixed(1)}/{t.vix.toFixed(1)}
                      </td>
                      <td className="px-3 py-1.5 text-right text-slate-200">${t.credit_limit.toFixed(2)}</td>
                      <td className="px-3 py-1.5 text-center">
                        {t.dquote_reversal ? (
                          <span className="rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-bold text-amber-300">
                            Yes
                          </span>
                        ) : (
                          <span className="text-[11px] text-slate-500">No</span>
                        )}
                      </td>
                      <td className="px-3 py-1.5 text-center text-[11px] text-amber-200/90">
                        {t.dquote_reversal_time_cst ?? "—"}
                      </td>
                      <td className={`px-3 py-1.5 text-right font-bold ${t.is_win ? "text-emerald-300" : "text-rose-300"}`}>
                        {fmtUsd(t.limit_pnl)}
                      </td>
                      <td className={`px-3 py-1.5 text-right ${t.natural_pnl >= 0 ? "text-emerald-400/80" : "text-rose-400/80"}`}>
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
    </div>
  );
}
