"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  FastForward,
  Flame,
  LineChart,
  Pause,
  Play,
  RotateCcw,
  SkipForward,
} from "lucide-react";
import type { BwbSimResponse, BwbTrancheMode } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const sign = v > 0 ? "+" : v < 0 ? "-" : "";
  return `${sign}$${Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 0 })}`;
}

export default function SimulatedBwbPage() {
  const [dates, setDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState("");
  const [mode, setMode] = useState<BwbTrancheMode>("B3_ONLY");
  const [sim, setSim] = useState<BwbSimResponse | null>(null);
  const [idx, setIdx] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speedMs, setSpeedMs] = useState(120);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    void (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/bwb/simulate/dates?ticker=SPX`);
        if (res.ok) {
          const j = await res.json();
          const list: string[] = j.available_dates || [];
          setDates(list);
          if (list.length > 0) setSelectedDate(list[0]);
        }
      } catch {
        // ignore
      }
    })();
  }, []);

  const runSim = useCallback(async (d: string, m: BwbTrancheMode) => {
    if (!d) return;
    setLoading(true);
    setPlaying(false);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/bwb/simulate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ticker: "SPX", date: d, tranche_mode: m }),
      });
      if (!res.ok) {
        const b = await res.json().catch(() => ({}));
        throw new Error(b.detail || `HTTP ${res.status}`);
      }
      const json: BwbSimResponse = await res.json();
      setSim(json);
      setIdx(Math.max(0, json.frames.length - 1));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Simulation failed");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (selectedDate) void runSim(selectedDate, mode);
  }, [selectedDate, mode, runSim]);

  useEffect(() => {
    if (!playing || !sim) return;
    const id = setInterval(() => {
      setIdx((p) => {
        if (p >= sim.frames.length - 1) {
          setPlaying(false);
          return p;
        }
        return p + 1;
      });
    }, speedMs);
    return () => clearInterval(id);
  }, [playing, sim, speedMs]);

  const cur = sim?.frames[idx] || null;

  const chartSvg = useMemo(() => {
    if (!sim || sim.frames.length < 2) return null;
    const W = 780;
    const H = 210;
    const pad = 22;
    const vals = sim.frames.map((f) => f.spot);
    const minP = Math.min(...vals);
    const maxP = Math.max(...vals);
    const span = Math.max(maxP - minP, 1.0);
    const xAt = (i: number) => pad + (i / Math.max(1, sim.frames.length - 1)) * (W - 2 * pad);
    const yAt = (p: number) => H - pad - ((p - minP) / span) * (H - 2 * pad);
    const pts = sim.frames.slice(0, idx + 1).map((f, i) => `${xAt(i).toFixed(1)},${yAt(f.spot).toFixed(1)}`).join(" ");
    return (
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-52 bg-slate-950/70 rounded-lg border border-slate-800">
        <polyline fill="none" stroke="#fb7185" strokeWidth="2.2" points={pts} />
        {sim.frames.slice(0, idx + 1).map((f, i) =>
          f.event_note ? <circle key={i} cx={xAt(i)} cy={yAt(f.spot)} r={5} fill="#10b981" /> : null
        )}
      </svg>
    );
  }, [sim, idx]);

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 p-4 md:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="p-2.5 rounded-xl bg-amber-500/15 border border-amber-500/30 text-amber-300">
            <FastForward className="w-6 h-6" />
          </div>
          <div>
            <h1 className="text-xl font-bold">Simulated Broken-Wing Fly (BWB)</h1>
            <p className="text-xs text-slate-400">08:45–15:00 CST Replay &bull; B3 13:00 Call BWB Live Default &bull; B1 &amp; B2 Paper/Shadow Only</p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/bwb" className="px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-xs flex items-center gap-1.5">
            <Flame className="w-3.5 h-3.5 text-rose-400" /> Live
          </Link>
          <Link href="/historical-bwb" className="px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-xs flex items-center gap-1.5">
            <LineChart className="w-3.5 h-3.5 text-sky-400" /> Historical
          </Link>
        </div>
      </div>

      <div className="rounded-xl bg-slate-900/80 border border-slate-800 p-3.5 flex flex-wrap items-center gap-3">
        <select value={selectedDate} onChange={(e) => setSelectedDate(e.target.value)} className="px-3 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-xs">
          {dates.map((d) => <option key={d} value={d}>{d}</option>)}
        </select>
        <select value={mode} onChange={(e) => setMode(e.target.value as BwbTrancheMode)} className="px-3 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-xs">
          <option value="B3_ONLY">B3 Only — 13:00 Call BWB (Live Default)</option>
          <option value="ALL">All 3 Tranches (Includes B1/B2 Paper/Shadow)</option>
          <option value="B1_ONLY">B1 Only — 09:00 Put BWB (Paper/Shadow Only)</option>
          <option value="B2_ONLY">B2 Only — 12:00 25Δ Put BWB (Paper/Shadow Only)</option>
        </select>
        <button onClick={() => setPlaying((p) => !p)} disabled={!sim || loading} className="px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-500 text-xs font-semibold flex items-center gap-1.5">
          {playing ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
          {playing ? "Pause" : "Play"}
        </button>
        <button onClick={() => sim && setIdx((i) => Math.min(sim.frames.length - 1, i + 1))} className="p-1.5 rounded-lg bg-slate-800 border border-slate-700"><SkipForward className="w-3.5 h-3.5" /></button>
        <button onClick={() => { setPlaying(false); setIdx(0); }} className="p-1.5 rounded-lg bg-slate-800 border border-slate-700"><RotateCcw className="w-3.5 h-3.5" /></button>
        <select value={speedMs} onChange={(e) => setSpeedMs(Number(e.target.value))} className="px-2 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-xs">
          <option value={300}>1x</option>
          <option value={100}>5x</option>
          <option value={25}>25x</option>
        </select>
        {sim && (
          <div className="flex-1 min-w-[200px] flex items-center gap-2">
            <input type="range" min={0} max={Math.max(0, sim.frames.length - 1)} value={idx} onChange={(e) => { setPlaying(false); setIdx(Number(e.target.value)); }} className="w-full accent-rose-400" />
            <span className="text-xs font-mono text-slate-300 shrink-0">{cur?.time_cst || "—"}</span>
          </div>
        )}
      </div>

      {error && <div className="p-3 rounded-xl border border-rose-500/40 bg-rose-950/30 text-xs text-rose-200">{error}</div>}

      {cur && sim && (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
          <div className="lg:col-span-2 rounded-xl bg-slate-900/80 border border-slate-800 p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between text-xs">
              <span className="font-semibold text-slate-200">SPX Intraday Path · Green Dots = BWB Tranche Entries</span>
              <span className="font-mono text-slate-400">
                Spot {cur.spot.toFixed(2)} · VIX {cur.vix.toFixed(1)} · Slope {cur.put_skew_slope >= 0 ? "+" : ""}{cur.put_skew_slope.toFixed(1)}v · Smile {cur.smile_bfly >= 0 ? "+" : ""}{cur.smile_bfly.toFixed(1)}v · RV {cur.rv_intra.toFixed(0)}%
              </span>
            </div>
            {chartSvg}
            <div className="text-xs text-slate-400">
              Session Settle ({sim.settle_spot.toFixed(2)}) · Total COB P&amp;L:{" "}
              <span className={sim.total_settled_cob_pnl >= 0 ? "text-emerald-400 font-bold" : "text-rose-400 font-bold"}>
                {fmtUsd(sim.total_settled_cob_pnl)}
              </span>{" "}
              (Harsh 25%: {fmtUsd(sim.total_settled_harsh_pnl)})
            </div>
          </div>

          <div className="rounded-xl bg-slate-900/80 border border-slate-800 p-4 space-y-3">
            <h2 className="text-sm font-semibold">Active &amp; Settled Tranches ({cur.positions.length})</h2>
            {cur.positions.length === 0 ? (
              <div className="text-xs text-slate-400 py-6">No BWB tranches triggered up to {cur.time_cst}.</div>
            ) : (
              <div className="space-y-2.5 text-xs">
                {cur.positions.map((p) => {
                  const pnl = p.settled_cob_pnl ?? p.unrealized_cob_pnl;
                  return (
                    <div key={p.tranche} className="p-3 rounded-lg bg-slate-950/80 border border-slate-800 space-y-1">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-rose-300">{p.tranche_label}</span>
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-slate-800 text-slate-300">{p.status}</span>
                      </div>
                      <div className="font-mono text-slate-200">
                        Buy {p.long_inner_strike} / Sell 2x {p.short_center_strike} / Buy {p.long_outer_strike}{p.option_type[0]}
                      </div>
                      <div className="flex items-center justify-between text-[11px]">
                        <span className="text-slate-400">Risk ${p.max_risk_contract.toFixed(0)}</span>
                        <span className={`font-bold font-mono ${pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                          COB {fmtUsd(pnl)}
                        </span>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
