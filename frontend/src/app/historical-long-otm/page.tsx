"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Calendar,
  FileSpreadsheet,
  LineChart,
  Loader2,
  RefreshCw,
  Shield,
  TrendingUp,
} from "lucide-react";
import { exportLongOtmToExcel } from "@/lib/exportExcel";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type Instrument = "SPX" | "XSP";
type GuardrailMode = "PACK_L_BALANCED" | "STRICT_SNIPER" | "UNFILTERED";
type SetupFilter = "ALL" | "PDH_PDL" | "WALL_BREAK" | "ORB30";
type SideFilter = "ALL" | "LONG_CALL" | "LONG_PUT";
type DatePreset = "1M" | "3M" | "6M" | "1Y" | "ALL" | "CUSTOM";
type ResultFilter = "ALL" | "WINS" | "LOSS";

interface TradeRec {
  date: string;
  direction: "LONG_CALL" | "LONG_PUT";
  right: "C" | "P";
  setup_type: "PDH_PDL" | "WALL_BREAK" | "ORB30";
  setup_label: string;
  instrument: Instrument;
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason: string;
  spot_entry: number;
  spot_exit: number;
  strike: number;
  entry_price: number;
  exit_value: number;
  max_risk_usd: number;
  natural_pnl: number;
  limit_pnl: number;
  conviction_score: number;
  signal_reasons: string[];
  won: boolean;
  contract: string;
}

interface BacktestResponse {
  instrument: Instrument;
  guardrail_mode: GuardrailMode;
  start_date: string;
  end_date: string;
  fee_round_trip_usd: number;
  trades: TradeRec[];
}

function shiftMonthsIso(anchorIso: string, months: number): string {
  const [y, m, d] = anchorIso.split("-").map(Number);
  if (!y || !m || !d) return "";
  const dt = new Date(Date.UTC(y, m - 1 - months, d));
  return dt.toISOString().slice(0, 10);
}

function fmtUsd(v: number, signed = true): string {
  const abs = Math.abs(v).toLocaleString("en-US", {
    minimumFractionDigits: Math.abs(v) < 100 ? 2 : 0,
    maximumFractionDigits: Math.abs(v) < 100 ? 2 : 0,
  });
  if (!signed) return v < 0 ? `-$${abs}` : `$${abs}`;
  return `${v >= 0 ? "+" : "-"}$${abs}`;
}

const GUARDRAIL_DESC: Record<GuardrailMode, string> = {
  PACK_L_BALANCED: "Pack L-Balanced (Default): Calm Contango + PDH/PDL, Wall-Break, or Coiled ORB30 + 2-Stage Trail (+30%/+75%) & -48% SL",
  STRICT_SNIPER: "Strict Sniper: Pack L-Balanced + Conviction >= 75 + Skip FOMC, Month-End & NYSE Half-Days",
  UNFILTERED: "Unfiltered Baseline: Full cached Long OTM universe without Strict Sniper exclusions",
};

export default function HistoricalLongOtmPage() {
  const [instrument, setInstrument] = useState<Instrument>("SPX");
  const [guardrailMode, setGuardrailMode] = useState<GuardrailMode>("PACK_L_BALANCED");
  const [setupFilter, setSetupFilter] = useState<SetupFilter>("ALL");
  const [sideFilter, setSideFilter] = useState<SideFilter>("ALL");
  const [preset, setPreset] = useState<DatePreset>("ALL");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [resultFilter, setResultFilter] = useState<ResultFilter>("ALL");

  const [fullData, setFullData] = useState<BacktestResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const fetchFull = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/long-otm/backtest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          instrument,
          guardrail_mode: guardrailMode,
          setup_filter: "ALL",
          side_filter: "ALL",
          start_date: null,
          end_date: null,
        }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as BacktestResponse;
      setFullData(json);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load Long OTM backtest");
    } finally {
      setLoading(false);
    }
  }, [instrument, guardrailMode]);

  useEffect(() => {
    void fetchFull();
  }, [fetchFull]);

  const anchorEnd = useMemo(() => {
    if (!fullData) return "";
    return fullData.end_date || fullData.trades[fullData.trades.length - 1]?.date || "";
  }, [fullData]);

  const applyPreset = (p: Exclude<DatePreset, "CUSTOM">) => {
    setPreset(p);
    if (p === "ALL" || !anchorEnd) {
      setStartDate("");
      setEndDate("");
      return;
    }
    const mm: Record<"1M" | "3M" | "6M" | "1Y", number> = { "1M": 1, "3M": 3, "6M": 6, "1Y": 12 };
    setStartDate(shiftMonthsIso(anchorEnd, mm[p]));
    setEndDate(anchorEnd);
  };

  const scopedTrades = useMemo(() => {
    if (!fullData) return [];
    return fullData.trades.filter((t) => {
      if (startDate && t.date < startDate) return false;
      if (endDate && t.date > endDate) return false;
      if (setupFilter !== "ALL" && t.setup_type !== setupFilter) return false;
      if (sideFilter !== "ALL" && t.direction !== sideFilter) return false;
      return true;
    });
  }, [fullData, startDate, endDate, setupFilter, sideFilter]);

  const stats = useMemo(() => {
    const byDay = new Map<string, TradeRec[]>();
    const byYear = new Map<string, TradeRec[]>();
    const bySetup = new Map<string, TradeRec[]>();
    const byExit = new Map<string, TradeRec[]>();

    for (const t of scopedTrades) {
      byDay.set(t.date, [...(byDay.get(t.date) || []), t]);
      const yr = t.date.slice(0, 4);
      byYear.set(yr, [...(byYear.get(yr) || []), t]);
      bySetup.set(t.setup_label, [...(bySetup.get(t.setup_label) || []), t]);
      byExit.set(t.exit_reason, [...(byExit.get(t.exit_reason) || []), t]);
    }

    const eq: Array<{ date: string; cumNat: number; cumCob: number }> = [];
    let cumNat = 0;
    let cumCob = 0;
    let peak = 0;
    let maxDd = 0;
    for (const d of Array.from(byDay.keys()).sort()) {
      const arr = byDay.get(d)!;
      cumNat += arr.reduce((a, x) => a + x.natural_pnl, 0);
      cumCob += arr.reduce((a, x) => a + x.limit_pnl, 0);
      if (cumNat > peak) peak = cumNat;
      maxDd = Math.min(maxDd, cumNat - peak);
      eq.push({ date: d, cumNat, cumCob });
    }

    const summarizeGroup = (entries: Array<[string, TradeRec[]]>) =>
      entries.map(([label, arr]) => {
        const w = arr.filter((x) => x.won).length;
        const gp = arr.filter((x) => x.natural_pnl > 0).reduce((a, x) => a + x.natural_pnl, 0);
        const gl = arr.filter((x) => x.natural_pnl <= 0).reduce((a, x) => a + Math.abs(x.natural_pnl), 0);
        return {
          label,
          n: arr.length,
          wr: arr.length > 0 ? (w / arr.length) * 100 : 0,
          nat: arr.reduce((a, x) => a + x.natural_pnl, 0),
          cob: arr.reduce((a, x) => a + x.limit_pnl, 0),
          pf: gl > 1e-6 ? gp / gl : gp > 0 ? 99 : 0,
        };
      });

    const n = scopedTrades.length;
    const wins = scopedTrades.filter((x) => x.won).length;
    const gpN = scopedTrades.filter((x) => x.natural_pnl > 0).reduce((a, x) => a + x.natural_pnl, 0);
    const glN = scopedTrades.filter((x) => x.natural_pnl <= 0).reduce((a, x) => a + Math.abs(x.natural_pnl), 0);
    const avgRisk = n > 0 ? scopedTrades.reduce((a, x) => a + x.max_risk_usd, 0) / n : 0;

    return {
      n,
      wins,
      losses: n - wins,
      wr: n > 0 ? (wins / n) * 100 : 0,
      cumNat,
      cumCob,
      pf: glN > 1e-6 ? gpN / glN : gpN > 0 ? 99 : 0,
      maxDd,
      calmar: cumNat > 0 ? cumNat / Math.max(1, Math.abs(maxDd)) : 0,
      avgRisk,
      eq,
      yearly: summarizeGroup(Array.from(byYear.entries()).sort((a, b) => a[0].localeCompare(b[0]))),
      setups: summarizeGroup(Array.from(bySetup.entries()).sort((a, b) => b[1].length - a[1].length)),
      exits: summarizeGroup(Array.from(byExit.entries()).sort((a, b) => b[1].length - a[1].length)),
    };
  }, [scopedTrades]);

  const filteredChrono = useMemo(() => {
    if (resultFilter === "WINS") return scopedTrades.filter((t) => t.won);
    if (resultFilter === "LOSS") return scopedTrades.filter((t) => !t.won);
    return scopedTrades;
  }, [scopedTrades, resultFilter]);

  const revTrades = useMemo(() => [...filteredChrono].reverse(), [filteredChrono]);

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <TrendingUp className="h-5 w-5 text-emerald-400" />
              <h1 className="text-lg font-bold text-white">
                Long OTM Desk — 5-Year Real OPRA Backtest ({instrument})
              </h1>
              <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-0.5 text-[10px] font-bold uppercase text-emerald-200">
                100% Real OPRA · $1.30 RT Fee
              </span>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              09:00–11:00 CST Level-Conquest Breakouts (PDH/PDL · Wall-Break · Coiled ORB30) · 2-Stage Trail (+30%/+75%) &amp; -48% SL.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <div className="flex rounded-md border border-emerald-500/40 bg-[#070b11] p-0.5">
              {(["SPX", "XSP"] as Instrument[]).map((ins) => (
                <button
                  key={ins}
                  type="button"
                  onClick={() => setInstrument(ins)}
                  className={`rounded px-2.5 py-1 font-extrabold ${
                    instrument === ins ? "bg-emerald-500 text-slate-950" : "text-slate-300 hover:text-white"
                  }`}
                >
                  {ins} {ins === "XSP" ? "(1/10th)" : ""}
                </button>
              ))}
            </div>
            <button
              type="button"
              onClick={() => void fetchFull()}
              disabled={loading}
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              Refresh
            </button>
            <Link href="/long-otm" className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white">
              Live
            </Link>
            <Link href="/simulated-long-otm" className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white">
              Simulated
            </Link>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 border-t border-slate-800/80 pt-3 text-xs">
          <span className="inline-flex items-center gap-1 text-[11px] font-bold uppercase text-slate-400">
            <Shield className="h-3.5 w-3.5 text-emerald-400" />
            Guardrail Pack:
          </span>
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
            {(
              [
                { k: "PACK_L_BALANCED", lbl: "Pack L-Balanced (Default)" },
                { k: "STRICT_SNIPER", lbl: "Strict Sniper" },
                { k: "UNFILTERED", lbl: "Unfiltered" },
              ] as Array<{ k: GuardrailMode; lbl: string }>
            ).map((gm) => (
              <button
                key={gm.k}
                type="button"
                onClick={() => setGuardrailMode(gm.k)}
                className={`rounded px-2.5 py-1 font-bold ${
                  guardrailMode === gm.k ? "bg-emerald-500/25 text-emerald-200" : "text-slate-400 hover:text-white"
                }`}
              >
                {gm.lbl}
              </button>
            ))}
          </div>
          <span className="text-[11px] text-slate-400">{GUARDRAIL_DESC[guardrailMode]}</span>
        </div>
      </div>

      {/* Slicing Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0b111b] p-3">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
            {(["1M", "3M", "6M", "1Y", "ALL"] as const).map((p) => (
              <button
                key={p}
                type="button"
                onClick={() => applyPreset(p)}
                className={`rounded px-2.5 py-1 font-bold ${
                  preset === p ? "bg-indigo-500/25 text-indigo-200" : "text-slate-400 hover:text-white"
                }`}
              >
                {p}
              </button>
            ))}
          </div>
          <div className="flex items-center gap-1.5 rounded-md border border-slate-800 bg-[#070b11] px-2.5 py-1 text-[11px]">
            <Calendar className="h-3.5 w-3.5 text-slate-500" />
            <input
              type="date"
              value={startDate}
              onChange={(e) => {
                setPreset("CUSTOM");
                setStartDate(e.target.value);
              }}
              className="bg-transparent font-mono-num text-white outline-none [color-scheme:dark]"
            />
            <span className="text-slate-600">→</span>
            <input
              type="date"
              value={endDate}
              onChange={(e) => {
                setPreset("CUSTOM");
                setEndDate(e.target.value);
              }}
              className="bg-transparent font-mono-num text-white outline-none [color-scheme:dark]"
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
            {(
              [
                { k: "ALL", lbl: "All Setups" },
                { k: "PDH_PDL", lbl: "PDH/PDL" },
                { k: "WALL_BREAK", lbl: "Wall-Break" },
                { k: "ORB30", lbl: "Coiled ORB30" },
              ] as Array<{ k: SetupFilter; lbl: string }>
            ).map((sf) => (
              <button
                key={sf.k}
                type="button"
                onClick={() => setSetupFilter(sf.k)}
                className={`rounded px-2.5 py-1 font-bold ${
                  setupFilter === sf.k ? "bg-emerald-500/25 text-emerald-200" : "text-slate-400 hover:text-white"
                }`}
              >
                {sf.lbl}
              </button>
            ))}
          </div>
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
            {(
              [
                { k: "ALL", lbl: "All Sides" },
                { k: "LONG_CALL", lbl: "Calls" },
                { k: "LONG_PUT", lbl: "Puts" },
              ] as Array<{ k: SideFilter; lbl: string }>
            ).map((sf) => (
              <button
                key={sf.k}
                type="button"
                onClick={() => setSideFilter(sf.k)}
                className={`rounded px-2.5 py-1 font-bold ${
                  sideFilter === sf.k ? "bg-sky-500/25 text-sky-200" : "text-slate-400 hover:text-white"
                }`}
              >
                {sf.lbl}
              </button>
            ))}
          </div>
        </div>
      </div>

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-slate-800 bg-[#0b111b] py-12 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
          Loading 5-Year Real OPRA Long OTM index...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">{error}</div>
      )}

      {!loading && fullData && (
        <>
          {/* KPI Strip */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">{instrument} Strict Nat P&amp;L</div>
              <div className={`mt-1 font-mono-num text-xl font-extrabold ${stats.cumNat >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {fmtUsd(stats.cumNat)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Limit / Mid P&amp;L</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-sky-300">{fmtUsd(stats.cumCob)}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Win Rate</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-white">{stats.wr.toFixed(1)}%</div>
              <div className="font-mono-num text-[11px] text-slate-400">{stats.wins}W / {stats.losses}L ({stats.n})</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Profit Factor</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-amber-300">{stats.pf.toFixed(2)}</div>
              <div className="font-mono-num text-[11px] text-slate-400">Calmar {stats.calmar.toFixed(2)}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Max Drawdown</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-rose-400">{fmtUsd(stats.maxDd)}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Avg Debit Risk</div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-slate-200">{fmtUsd(stats.avgRisk, false)}</div>
            </div>
          </div>

          {/* Equity Curve */}
          {stats.eq.length >= 2 && (
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4">
              <div className="mb-2 flex items-center justify-between text-xs">
                <span className="inline-flex items-center gap-1.5 font-bold text-slate-200">
                  <LineChart className="h-4 w-4 text-emerald-400" />
                  Cumulative 1-ct {instrument} Long OTM Equity ({guardrailMode})
                </span>
                <span className="font-mono-num text-[11px] text-slate-400">
                  {stats.eq[0].date} → {stats.eq[stats.eq.length - 1].date}
                </span>
              </div>
              <svg viewBox="0 0 920 190" className="h-44 w-full rounded-lg border border-slate-800 bg-[#070b11]">
                {(() => {
                  const vals = stats.eq.flatMap((p) => [p.cumNat, p.cumCob, 0]);
                  const lo = Math.min(...vals);
                  const hi = Math.max(...vals);
                  const span = Math.max(hi - lo, instrument === "XSP" ? 100 : 1000);
                  const xF = (i: number) => 36 + (i / (stats.eq.length - 1)) * 864;
                  const yF = (v: number) => 14 + ((hi - v) / span) * 160;
                  const ptsNat = stats.eq.map((p, i) => `${xF(i).toFixed(1)},${yF(p.cumNat).toFixed(1)}`).join(" ");
                  const ptsCob = stats.eq.map((p, i) => `${xF(i).toFixed(1)},${yF(p.cumCob).toFixed(1)}`).join(" ");
                  return (
                    <>
                      <line x1={36} y1={yF(0)} x2={900} y2={yF(0)} stroke="#334155" strokeDasharray="4,4" />
                      <polyline points={ptsCob} fill="none" stroke="#38bdf8" strokeWidth="1.5" strokeDasharray="4,3" />
                      <polyline points={ptsNat} fill="none" stroke="#10b981" strokeWidth="2.4" />
                    </>
                  );
                })()}
              </svg>
            </div>
          )}

          {/* Setup-Type & Exit-Reason Attribution */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-2">
              <div className="text-xs font-bold uppercase tracking-wider text-slate-200">Setup-Type Attribution</div>
              <table className="w-full text-left font-mono-num text-xs">
                <thead className="border-b border-slate-800 text-[10px] uppercase text-slate-400">
                  <tr>
                    <th className="py-1.5">Setup</th>
                    <th className="py-1.5 text-right">Trades</th>
                    <th className="py-1.5 text-right">WR</th>
                    <th className="py-1.5 text-right">PF</th>
                    <th className="py-1.5 text-right">Strict Nat</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {stats.setups.map((s) => (
                    <tr key={s.label}>
                      <td className="py-1.5 font-semibold text-white">{s.label}</td>
                      <td className="py-1.5 text-right text-slate-300">{s.n}</td>
                      <td className="py-1.5 text-right text-slate-200">{s.wr.toFixed(1)}%</td>
                      <td className="py-1.5 text-right text-amber-300">{s.pf.toFixed(2)}</td>
                      <td className={`py-1.5 text-right font-bold ${s.nat >= 0 ? "text-emerald-400" : "text-rose-400"}`}>{fmtUsd(s.nat)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-2">
              <div className="text-xs font-bold uppercase tracking-wider text-slate-200">Exit-Reason Attribution</div>
              <table className="w-full text-left font-mono-num text-xs">
                <thead className="border-b border-slate-800 text-[10px] uppercase text-slate-400">
                  <tr>
                    <th className="py-1.5">Exit Reason</th>
                    <th className="py-1.5 text-right">Trades</th>
                    <th className="py-1.5 text-right">WR</th>
                    <th className="py-1.5 text-right">Strict Nat</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {stats.exits.map((e) => (
                    <tr key={e.label}>
                      <td className="py-1.5 font-semibold text-white">{e.label}</td>
                      <td className="py-1.5 text-right text-slate-300">{e.n}</td>
                      <td className="py-1.5 text-right text-slate-200">{e.wr.toFixed(1)}%</td>
                      <td className={`py-1.5 text-right font-bold ${e.nat >= 0 ? "text-emerald-400" : "text-rose-400"}`}>{fmtUsd(e.nat)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {/* Annual Attribution */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-2">
            <div className="text-xs font-bold uppercase tracking-wider text-slate-200">Annual Attribution</div>
            <table className="w-full text-left font-mono-num text-xs">
              <thead className="border-b border-slate-800 text-[10px] uppercase text-slate-400">
                <tr>
                  <th className="py-1.5">Year</th>
                  <th className="py-1.5 text-right">Trades</th>
                  <th className="py-1.5 text-right">WR</th>
                  <th className="py-1.5 text-right">Strict Nat P&amp;L</th>
                  <th className="py-1.5 text-right">Limit P&amp;L</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {stats.yearly.map((y) => (
                  <tr key={y.label}>
                    <td className="py-1.5 font-bold text-white">{y.label}</td>
                    <td className="py-1.5 text-right text-slate-300">{y.n}</td>
                    <td className="py-1.5 text-right text-slate-200">{y.wr.toFixed(1)}%</td>
                    <td className={`py-1.5 text-right font-bold ${y.nat >= 0 ? "text-emerald-400" : "text-rose-400"}`}>{fmtUsd(y.nat)}</td>
                    <td className={`py-1.5 text-right font-bold ${y.cob >= 0 ? "text-sky-300" : "text-rose-400"}`}>{fmtUsd(y.cob)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Trade Blotter */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-3">
                <span className="text-xs font-bold uppercase tracking-wider text-slate-200">
                  Long OTM Trade Blotter ({revTrades.length})
                </span>
                <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
                  {(["ALL", "WINS", "LOSS"] as ResultFilter[]).map((rf) => (
                    <button
                      key={rf}
                      type="button"
                      onClick={() => setResultFilter(rf)}
                      className={`rounded px-2.5 py-0.5 font-bold ${
                        resultFilter === rf ? "bg-slate-700 text-white" : "text-slate-400 hover:text-white"
                      }`}
                    >
                      {rf}
                    </button>
                  ))}
                </div>
              </div>
              <button
                type="button"
                disabled={filteredChrono.length === 0}
                onClick={() => exportLongOtmToExcel({ instrument, guardrailMode, trades: filteredChrono })}
                className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/25 disabled:opacity-40"
              >
                <FileSpreadsheet className="h-3.5 w-3.5" />
                Export to Excel ({instrument})
              </button>
            </div>
            <div className="overflow-x-auto rounded-lg border border-slate-800/90">
              <table className="w-full text-left font-mono-num text-xs">
                <thead className="border-b border-slate-800 bg-[#070b11] text-[10px] uppercase text-slate-400">
                  <tr>
                    <th className="px-2.5 py-2">Date</th>
                    <th className="px-2.5 py-2">Setup</th>
                    <th className="px-2.5 py-2">Contract</th>
                    <th className="px-2.5 py-2">Entry → Exit</th>
                    <th className="px-2.5 py-2">Exit Reason</th>
                    <th className="px-2.5 py-2 text-right">Entry / Exit</th>
                    <th className="px-2.5 py-2 text-right">Strict Nat P&amp;L</th>
                    <th className="px-2.5 py-2 text-right">Limit P&amp;L</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {revTrades.slice(0, 250).map((t, idx) => (
                    <tr key={`${t.date}-${idx}`} className="hover:bg-slate-800/30">
                      <td className="px-2.5 py-1.5 font-semibold text-white">{t.date}</td>
                      <td className="px-2.5 py-1.5 text-slate-300">{t.setup_label}</td>
                      <td className={`px-2.5 py-1.5 font-bold ${t.direction === "LONG_CALL" ? "text-emerald-300" : "text-rose-300"}`}>
                        {t.contract}
                      </td>
                      <td className="px-2.5 py-1.5 text-slate-400">{t.entry_time_cst} → {t.exit_time_cst}</td>
                      <td className="px-2.5 py-1.5 text-slate-300">{t.exit_reason}</td>
                      <td className="px-2.5 py-1.5 text-right text-slate-300">${t.entry_price.toFixed(2)} / ${t.exit_value.toFixed(2)}</td>
                      <td className={`px-2.5 py-1.5 text-right font-bold ${t.natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                        {fmtUsd(t.natural_pnl)}
                      </td>
                      <td className={`px-2.5 py-1.5 text-right ${t.limit_pnl >= 0 ? "text-sky-300" : "text-rose-400"}`}>
                        {fmtUsd(t.limit_pnl)}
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
