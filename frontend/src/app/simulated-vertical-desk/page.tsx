"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { FastForward, Layers, LineChart, Pause, Play, RotateCcw } from "lucide-react";
import type { VerticalDeskSimResponse, VerticalDeskTrancheMode } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  return `${v >= 0 ? "+" : "-"}$${Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
}

export default function SimulatedVerticalDeskPage() {
  const [dates, setDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState("");
  const [trancheMode, setTrancheMode] = useState<VerticalDeskTrancheMode>("ALL");
  const [sim, setSim] = useState<VerticalDeskSimResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [frameIdx, setFrameIdx] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speedMs, setSpeedMs] = useState(120);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    fetch(`${API_BASE}/api/vertical-desk/simulate/dates?ticker=SPX`)
      .then((r) => r.json())
      .then((d) => {
        const list: string[] = d.available_dates || [];
        setDates(list);
        if (list.length > 0) setSelectedDate(list[0]);
      })
      .catch(() => {});
  }, []);

  const runSim = useCallback(async () => {
    if (!selectedDate) return;
    setLoading(true);
    setPlaying(false);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/vertical-desk/simulate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ticker: "SPX", date: selectedDate, tranche_mode: trancheMode }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      const json: VerticalDeskSimResponse = await res.json();
      setSim(json);
      setFrameIdx(Math.max(0, json.frames.length - 1));
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Simulation failed");
    } finally {
      setLoading(false);
    }
  }, [selectedDate, trancheMode]);

  useEffect(() => {
    if (playing && sim && sim.frames.length > 0) {
      timerRef.current = setInterval(() => {
        setFrameIdx((prev) => {
          if (prev >= sim.frames.length - 1) { setPlaying(false); return prev; }
          return prev + 1;
        });
      }, speedMs);
    }
    return () => { if (timerRef.current) clearInterval(timerRef.current); };
  }, [playing, sim, speedMs]);

  const cur = sim && sim.frames.length > 0 ? sim.frames[Math.min(frameIdx, sim.frames.length - 1)] : null;
  const events = useMemo(() => (sim ? sim.frames.filter((f) => Boolean(f.event_note)) : []), [sim]);

  const svgPath = useMemo(() => {
    if (!sim || sim.frames.length < 2) return "";
    const slice = sim.frames.slice(0, frameIdx + 1);
    const spots = sim.frames.map((f) => f.spot);
    const minS = Math.min(...spots);
    const span = Math.max(1, Math.max(...spots) - minS);
    return slice.map((f, i) => `${i === 0 ? "M" : "L"}${((i / (sim.frames.length - 1)) * 700).toFixed(1)},${(170 - ((f.spot - minS) / span) * 150).toFixed(1)}`).join(" ");
  }, [sim, frameIdx]);

  return (
    <div className="min-h-screen bg-[#0a0c10] text-zinc-100 p-4 md:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800/80 pb-4">
        <div>
          <div className="flex items-center gap-2.5">
            <FastForward className="h-6 w-6 text-amber-400" />
            <h1 className="text-xl md:text-2xl font-bold tracking-tight">Simulated Vertical Spread Desk (Clean All-4)</h1>
          </div>
          <p className="text-xs md:text-sm text-zinc-400 mt-1">
            Read-only intraday replay of V1 Call Debit (09:30), V2 Call Credit (12:00), V3 Put Debit &amp; V4 Put Credit (13:30 CST)
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/vertical-desk" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <Layers className="h-3.5 w-3.5 text-emerald-400" /> Live
          </Link>
          <Link href="/historical-vertical-desk" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <LineChart className="h-3.5 w-3.5 text-emerald-400" /> Historical
          </Link>
        </div>
      </div>

      <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 flex flex-wrap items-end gap-3">
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">Trading Date</label>
          <select value={selectedDate} onChange={(e) => setSelectedDate(e.target.value)} className="rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs font-mono">
            {dates.map((d) => <option key={d} value={d}>{d}</option>)}
          </select>
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">Tranches</label>
          <select value={trancheMode} onChange={(e) => setTrancheMode(e.target.value as VerticalDeskTrancheMode)} className="rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs">
            <option value="ALL">All (V1 + V2 + V3 + V4)</option>
            <option value="V1_0930_CALL_DEBIT">V1 · 09:30 Bull Call Debit</option>
            <option value="V2_1200_CALL_CREDIT">V2 · 12:00 Bear Call Credit</option>
            <option value="V3_1330_PUT_DEBIT">V3 · 13:30 Bear Put Debit</option>
            <option value="V4_1330_PUT_CREDIT">V4 · 13:30 Bull Put Credit</option>
          </select>
        </div>
        <button onClick={runSim} disabled={loading || !selectedDate} className="rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 px-4 py-1.5 text-xs font-semibold text-white">
          {loading ? "Loading..." : "Run Replay"}
        </button>
      </div>

      {error && <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-300">{error}</div>}

      {sim && cur && (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Time / Spot</div>
              <div className="text-base font-bold font-mono mt-1">{cur.time_cst}</div>
              <div className="text-xs text-zinc-400 font-mono">SPX {cur.spot.toFixed(2)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">PrevRet / ΔVIX</div>
              <div className="text-base font-bold font-mono mt-1">{cur.prev_day_ret_pct >= 0 ? "+" : ""}{cur.prev_day_ret_pct.toFixed(2)}%</div>
              <div className="text-xs text-zinc-400 font-mono">ΔVIX {cur.dvix_am >= 0 ? "+" : ""}{cur.dvix_am.toFixed(2)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">P/C OI / PutSlp</div>
              <div className="text-base font-bold font-mono mt-1">{cur.pc_oi_ratio.toFixed(2)}</div>
              <div className="text-xs text-zinc-400 font-mono">PutSlp {cur.put_skew_slope >= 0 ? "+" : ""}{cur.put_skew_slope.toFixed(1)}v</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Call Wall / VIX</div>
              <div className="text-base font-bold font-mono mt-1">CW {cur.call_wall.toFixed(0)}</div>
              <div className="text-xs text-zinc-400 font-mono">VIX {cur.vix.toFixed(2)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Settled COB P&amp;L</div>
              <div className={`text-base font-bold font-mono mt-1 ${sim.total_settled_cob_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {fmtUsd(sim.total_settled_cob_pnl)}
              </div>
              <div className="text-xs text-zinc-400 font-mono">Natural {fmtUsd(sim.total_settled_nat_pnl)}</div>
            </div>
          </div>

          <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-3">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <button onClick={() => { if (frameIdx >= sim.frames.length - 1) setFrameIdx(0); setPlaying((p) => !p); }} className="inline-flex items-center gap-1.5 rounded-lg bg-zinc-800 hover:bg-zinc-700 px-3 py-1.5 text-xs font-medium">
                  {playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />} {playing ? "Pause" : "Play"}
                </button>
                <button onClick={() => { setPlaying(false); setFrameIdx(0); }} className="rounded-lg border border-zinc-700 px-2.5 py-1.5 text-xs hover:bg-zinc-800">
                  <RotateCcw className="h-3.5 w-3.5" />
                </button>
                <select value={speedMs} onChange={(e) => setSpeedMs(Number(e.target.value))} className="rounded-lg border border-zinc-700 bg-zinc-950 px-2 py-1 text-xs">
                  <option value={250}>1x</option><option value={120}>2x</option><option value={40}>5x</option>
                </select>
              </div>
              <span className="text-xs font-mono text-zinc-400">Frame {frameIdx + 1} / {sim.frames.length}</span>
            </div>
            <input type="range" min={0} max={Math.max(0, sim.frames.length - 1)} value={frameIdx} onChange={(e) => { setPlaying(false); setFrameIdx(Number(e.target.value)); }} className="w-full accent-emerald-500" />
            <svg viewBox="0 0 700 180" className="w-full h-44 bg-zinc-950/80 rounded-lg border border-zinc-800">
              <path d={svgPath} fill="none" stroke="#10b981" strokeWidth="2" />
            </svg>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-2">
              <div className="text-sm font-bold">Positions @ {cur.time_cst}</div>
              {cur.positions.length === 0 ? (
                <div className="text-xs text-zinc-500">No Vertical Spread tranche triggered yet on {sim.date}.</div>
              ) : (
                cur.positions.map((p) => (
                  <div key={p.tranche} className="rounded-lg border border-zinc-800 bg-zinc-950/70 p-3 text-xs space-y-1">
                    <div className="flex items-center justify-between">
                      <span className="font-bold text-zinc-200">{p.tranche_label}</span>
                      <span className="font-mono text-zinc-400">{p.status} · {p.exit_reason || "OPEN"}</span>
                    </div>
                    <div className="font-mono text-zinc-300">
                      {p.order_side === "CREDIT"
                        ? `Sell ${p.short_strike}${p.option_type[0]} / Buy ${p.long_strike}${p.option_type[0]}`
                        : `Buy ${p.long_strike}${p.option_type[0]} / Sell ${p.short_strike}${p.option_type[0]}`}{" "}
                      · Max Risk ${p.max_risk_nat_usd.toFixed(0)}
                    </div>
                    <div className={`font-mono font-bold ${p.unrealized_cob_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                      COB P&amp;L: {fmtUsd(p.unrealized_cob_pnl)}
                      {p.settled_nat_pnl !== null && (
                        <span className="text-zinc-400 font-normal ml-2">(Nat {fmtUsd(p.settled_nat_pnl)})</span>
                      )}
                    </div>
                  </div>
                ))
              )}
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-2">
              <div className="text-sm font-bold">Session Event Log</div>
              {events.length === 0 ? (
                <div className="text-xs text-zinc-500">No entries triggered on {sim.date}.</div>
              ) : (
                events.map((ev, i) => (
                  <div key={i} className="rounded-lg border border-zinc-800 bg-zinc-950/70 px-3 py-2 text-xs font-mono">
                    <span className="text-emerald-400 mr-2">{ev.time_cst}</span>
                    <span className="text-zinc-200">{ev.event_note}</span>
                  </div>
                ))
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
