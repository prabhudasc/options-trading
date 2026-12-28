"use client";

import { Suspense, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { FastForward, LineChart, Pause, Play, RotateCcw, SkipForward, Zap } from "lucide-react";
import type { OpeningDipFadeSimResponse } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  const abs = Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 0 });
  return `${v >= 0 ? "+" : "-"}$${abs}`;
}

function fmtGex(v: number): string {
  const abs = Math.abs(v);
  if (abs >= 1e9) return `${v >= 0 ? "+" : "-"}$${(abs / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${v >= 0 ? "+" : "-"}$${(abs / 1e6).toFixed(0)}M`;
  return `${v >= 0 ? "+" : "-"}$${abs.toFixed(0)}`;
}

function SimulatedOpeningDipFadeInner() {
  const searchParams = useSearchParams();
  const initialDate = searchParams.get("date") || "";

  const [dates, setDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>(initialDate);
  const [dipThr, setDipThr] = useState<number>(-0.20);
  const [widthPts, setWidthPts] = useState<number>(10);
  const [useTp50, setUseTp50] = useState<boolean>(false);
  const [sim, setSim] = useState<OpeningDipFadeSimResponse | null>(null);
  const [barIdx, setBarIdx] = useState<number>(0);
  const [playing, setPlaying] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const loadDates = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/opening-dip-fade/simulate/dates?ticker=SPX`);
        if (!res.ok) return;
        const j = (await res.json()) as { available_dates?: string[]; latest_date?: string };
        const avail = j.available_dates || [];
        setDates(avail);
        if (!initialDate && j.latest_date) {
          setSelectedDate(j.latest_date);
        }
      } catch {
        // ignore
      }
    };
    void loadDates();
  }, [initialDate]);

  const runSim = useCallback(
    async (d: string) => {
      if (!d) return;
      setLoading(true);
      setPlaying(false);
      setError(null);
      try {
        const res = await fetch(`${API_BASE}/api/opening-dip-fade/simulate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ticker: "SPX",
            date: d,
            dip_threshold_pct: dipThr,
            width_pts: widthPts,
            target_delta: 0.25,
            tp_frac: useTp50 ? 0.5 : null,
          }),
        });
        if (!res.ok) {
          setError(`Simulation failed (${res.status})`);
          return;
        }
        const json = (await res.json()) as OpeningDipFadeSimResponse;
        setSim(json);
        setBarIdx(Math.min(15, Math.max(0, json.frames.length - 1)));
      } catch (e) {
        setError(e instanceof Error ? e.message : "Simulation error");
      } finally {
        setLoading(false);
      }
    },
    [dipThr, widthPts, useTp50]
  );

  useEffect(() => {
    if (selectedDate) {
      void runSim(selectedDate);
    }
  }, [selectedDate, runSim]);

  useEffect(() => {
    if (!playing || !sim) return;
    const t = window.setInterval(() => {
      setBarIdx((prev) => {
        if (prev >= sim.frames.length - 1) {
          setPlaying(false);
          return prev;
        }
        return prev + 1;
      });
    }, 120);
    return () => window.clearInterval(t);
  }, [playing, sim]);

  const frame = sim && sim.frames.length > 0 ? sim.frames[Math.min(barIdx, sim.frames.length - 1)] : null;
  const events = sim ? sim.frames.filter((f) => f.event_note) : [];

  return (
    <div className="min-h-screen bg-[#070b11] text-slate-100 p-4 md:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-4">
        <div>
          <div className="flex items-center gap-2.5">
            <FastForward className="h-5 w-5 text-sky-400" />
            <h1 className="text-xl font-bold tracking-tight">Opening GEX-Pin Dip Fade — Simulated Replay</h1>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Strictly causal t:00 minute-by-minute replay of 08:34–08:45 CST entry, intraday MTM, and 15:00 CST cash settlement.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/opening-dip-fade" className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-1.5 text-xs font-medium text-emerald-300">
            <Zap className="h-3.5 w-3.5" /> Live
          </Link>
          <Link href="/historical-opening-dip-fade" className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-300">
            <LineChart className="h-3.5 w-3.5" /> Historical
          </Link>
        </div>
      </div>

      {/* Controls */}
      <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 text-xs">
        <label className="flex items-center gap-2">
          <span className="text-slate-400">Date:</span>
          <select
            value={selectedDate}
            onChange={(e) => setSelectedDate(e.target.value)}
            className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 font-mono-num text-slate-100"
          >
            {dates.map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>
        </label>
        <div className="flex items-center gap-1.5">
          <span className="text-slate-400">Dip:</span>
          {[-0.15, -0.20, -0.25].map((v) => (
            <button
              key={v}
              onClick={() => setDipThr(v)}
              className={`rounded-md px-2 py-1 border ${dipThr === v ? "bg-sky-500/20 border-sky-500/50 text-sky-200" : "bg-slate-950 border-slate-700 text-slate-400"}`}
            >
              {v.toFixed(2)}%
            </button>
          ))}
        </div>
        <div className="flex items-center gap-1.5">
          <span className="text-slate-400">Width:</span>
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
      </div>

      {error && <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">{error}</div>}
      {loading && <div className="text-xs text-slate-400">Loading minute-by-minute session replay...</div>}

      {sim && frame && (
        <div className="space-y-4">
          {/* Playback Bar */}
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <button
                  onClick={() => setPlaying((p) => !p)}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-sky-500/20 border border-sky-500/50 px-3 py-1.5 text-xs font-semibold text-sky-200"
                >
                  {playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                  {playing ? "Pause" : "Play"}
                </button>
                <button
                  onClick={() => setBarIdx(0)}
                  className="rounded-lg border border-slate-700 bg-slate-950 p-1.5 text-slate-300 hover:bg-slate-800"
                  title="Reset to 08:30"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                </button>
                <button
                  onClick={() => setBarIdx(sim.frames.length - 1)}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
                >
                  <SkipForward className="h-3.5 w-3.5" /> 15:00 Close
                </button>
              </div>
              <div className="font-mono-num text-xs text-slate-300">
                Bar {barIdx + 1}/{sim.frames.length} · <strong>{frame.time_cst}</strong> ·{" "}
                {frame.in_entry_window ? <span className="text-emerald-400">IN ENTRY WINDOW</span> : <span className="text-slate-500">OUTSIDE WINDOW</span>}
              </div>
            </div>
            <input
              type="range"
              min={0}
              max={Math.max(0, sim.frames.length - 1)}
              value={barIdx}
              onChange={(e) => setBarIdx(Number(e.target.value))}
              className="w-full accent-sky-400"
            />
          </div>

          {/* Frame Telemetry */}
          <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
              <div className="text-[11px] text-slate-400">SPX Spot (Open {sim.open_spot.toFixed(2)})</div>
              <div className="mt-1 font-mono-num text-lg font-bold">{frame.spot.toFixed(2)}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
              <div className="text-[11px] text-slate-400">Dip vs 08:30 Open</div>
              <div className={`mt-1 font-mono-num text-lg font-bold ${frame.ret_open_pct <= dipThr ? "text-emerald-400" : "text-slate-200"}`}>
                {frame.ret_open_pct >= 0 ? "+" : ""}
                {frame.ret_open_pct.toFixed(2)}%
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
              <div className="text-[11px] text-slate-400">Dealer Net GEX</div>
              <div className={`mt-1 font-mono-num text-lg font-bold ${frame.net_gex > 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {fmtGex(frame.net_gex)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
              <div className="text-[11px] text-slate-400">Position Status</div>
              <div className="mt-1 font-mono-num text-base font-bold text-sky-300">
                {frame.position_status}
                {frame.short_strike ? ` (${frame.short_strike}/${frame.long_strike}P)` : ""}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
              <div className="text-[11px] text-slate-400">MTM / Settled P&L (COB)</div>
              <div className={`mt-1 font-mono-num text-lg font-bold ${frame.unrealized_cob_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {frame.position_status === "NONE" ? "—" : fmtUsd(frame.unrealized_cob_pnl)}
              </div>
            </div>
          </div>

          {/* Session Summary & Event Timeline */}
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-3">
            <h2 className="text-sm font-semibold text-slate-200">Session Outcome & Events</h2>
            {sim.trade ? (
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-xs">
                <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                  <div className="text-slate-400">Structure</div>
                  <div className="mt-1 font-mono-num font-bold text-slate-100">
                    Sell {sim.trade.short_strike}P / Buy {sim.trade.long_strike}P
                  </div>
                  <div className="text-[10px] text-slate-500">Entry {sim.trade.entry_time_cst} → {sim.trade.exit_time_cst}</div>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                  <div className="text-slate-400">COB Credit / Max Risk</div>
                  <div className="mt-1 font-mono-num font-bold text-emerald-300">
                    ${sim.trade.credit_cob_usd.toFixed(0)} / ${sim.trade.max_risk_nat_usd.toFixed(0)}
                  </div>
                  <div className="text-[10px] text-slate-500">Strict Nat Cr: ${sim.trade.credit_nat_usd.toFixed(0)}</div>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                  <div className="text-slate-400">Settled COB P&L</div>
                  <div className={`mt-1 font-mono-num text-base font-bold ${sim.trade.cob_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                    {fmtUsd(sim.trade.cob_pnl)}
                  </div>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                  <div className="text-slate-400">Settled Strict Natural P&L</div>
                  <div className={`mt-1 font-mono-num text-base font-bold ${sim.trade.natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                    {fmtUsd(sim.trade.natural_pnl)}
                  </div>
                </div>
              </div>
            ) : (
              <div className="text-xs text-slate-400">No Opening Dip Fade signal triggered on {sim.date} under current rules.</div>
            )}
            {events.length > 0 && (
              <div className="space-y-1.5 pt-1">
                {events.map((ev) => (
                  <button
                    key={ev.bar_index}
                    onClick={() => setBarIdx(ev.bar_index)}
                    className="w-full text-left rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs hover:border-sky-500/50"
                  >
                    <span className="font-mono-num text-sky-300 mr-2">{ev.time_cst}</span>
                    <span className="text-slate-200">{ev.event_note}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export default function SimulatedOpeningDipFadePage() {
  return (
    <Suspense fallback={null}>
      <SimulatedOpeningDipFadeInner />
    </Suspense>
  );
}
