"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { FastForward, Loader2, Pause, Play, RotateCcw } from "lucide-react";
import type { SimpleDeskKind } from "./SimpleDeskLiveView";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

interface SimFrame {
  bar_index: number;
  day_label?: string;
  time_cst: string;
  spot: number;
  vix: number;
  unrealized_nat_pnl: number;
  event_note?: string | null;
}

interface SimTrade {
  date: string;
  expiration?: string;
  contract: string;
  credit_nat: number;
  credit_cob: number;
  max_risk_nat_usd: number;
  natural_pnl: number;
  limit_pnl: number;
  won: boolean;
}

interface SimResponse {
  date: string;
  next_date?: string | null;
  available_dates: string[];
  trade?: SimTrade | null;
  frames: SimFrame[];
}

export function SimpleDeskSimView({ kind }: { kind: SimpleDeskKind }) {
  const isGap = kind === "GAP_UP_TRAP";
  const endpointBase = isGap ? "/api/gap-up-trap" : "/api/overnight-fear-dip";
  const title = isGap
    ? "Gap-Up Trap — Simulated Replay"
    : "Overnight Fear-Dip 1DTE — Simulated Replay";
  const liveHref = isGap ? "/gap-up-trap" : "/overnight-fear-dip";
  const histHref = isGap ? "/historical-gap-up-trap" : "/historical-overnight-fear-dip";

  const [dates, setDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [widthPts, setWidthPts] = useState<number>(10);
  const [sim, setSim] = useState<SimResponse | null>(null);
  const [cursor, setCursor] = useState<number>(0);
  const [playing, setPlaying] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const res = await fetch(`${API_BASE}${endpointBase}/simulate/dates?ticker=SPX`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = (await res.json()) as { available_dates: string[]; latest_date: string | null };
        if (!active) return;
        setDates(json.available_dates || []);
        if (json.latest_date) setSelectedDate(json.latest_date);
      } catch (err) {
        if (active) setError(err instanceof Error ? err.message : "Failed to load dates");
      }
    })();
    return () => {
      active = false;
    };
  }, [endpointBase]);

  const runSim = useCallback(async () => {
    if (!selectedDate) return;
    setLoading(true);
    setPlaying(false);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}${endpointBase}/simulate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ticker: "SPX", date: selectedDate, width_pts: widthPts }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as SimResponse;
      setSim(json);
      setCursor(Math.max(0, json.frames.length - 1));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Simulation failed");
    } finally {
      setLoading(false);
    }
  }, [endpointBase, selectedDate, widthPts]);

  useEffect(() => {
    void runSim();
  }, [runSim]);

  useEffect(() => {
    if (!playing || !sim) return;
    if (cursor >= sim.frames.length - 1) {
      setPlaying(false);
      return;
    }
    const id = window.setInterval(() => {
      setCursor((c) => {
        const nxt = Math.min(sim.frames.length - 1, c + 4);
        if (nxt >= sim.frames.length - 1) setPlaying(false);
        return nxt;
      });
    }, 60);
    return () => window.clearInterval(id);
  }, [playing, cursor, sim]);

  const curFrame = sim && sim.frames.length > 0 ? sim.frames[Math.min(cursor, sim.frames.length - 1)] : null;
  const shownFrames = sim ? sim.frames.slice(0, cursor + 1) : [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0b111b] p-4">
        <div>
          <div className="flex items-center gap-2">
            <FastForward className="h-5 w-5 text-sky-400" />
            <h1 className="text-lg font-bold text-white">{title}</h1>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            {isGap
              ? "Minute-by-minute 08:30–15:00 CST replay of Gap-Up Trap entry, MTM P&L, and 15:00 CST cash settlement."
              : "Two-session (Day T 14:35 CST → Day T+1 15:00 CST) replay of Overnight Fear-Dip 1DTE Bull Put Spread."}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <select
            value={selectedDate}
            onChange={(e) => setSelectedDate(e.target.value)}
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono-num text-white"
          >
            {dates.slice(0, 400).map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>

          {isGap && (
            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {[10, 5].map((w) => (
                <button
                  key={w}
                  type="button"
                  onClick={() => setWidthPts(w)}
                  className={`rounded px-2 py-1 font-bold ${
                    widthPts === w ? "bg-rose-500/20 text-rose-200" : "text-slate-400"
                  }`}
                >
                  {w}w
                </button>
              ))}
            </div>
          )}

          <Link
            href={liveHref}
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
          >
            Live
          </Link>
          <Link
            href={histHref}
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
          >
            Historical 5Y
          </Link>
        </div>
      </div>

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-slate-800 bg-[#0b111b] py-12 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-sky-400" />
          Loading 1-minute OPRA replay...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          {error}
        </div>
      )}

      {!loading && sim && (
        <>
          {/* Trade Outcome Banner */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4">
            {sim.trade ? (
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="text-[11px] font-bold uppercase text-emerald-300">
                    Signal Triggered on {sim.trade.date}
                    {sim.trade.expiration ? ` → Exp ${sim.trade.expiration}` : ""}
                  </div>
                  <div className="mt-0.5 font-mono-num text-sm font-bold text-white">
                    {sim.trade.contract}
                  </div>
                </div>
                <div className="flex flex-wrap gap-4 font-mono-num text-xs">
                  <div>
                    <span className="text-slate-400">Nat Credit: </span>
                    <span className="font-bold text-white">${sim.trade.credit_nat.toFixed(2)}</span>
                  </div>
                  <div>
                    <span className="text-slate-400">Max Risk: </span>
                    <span className="font-bold text-slate-200">
                      ${sim.trade.max_risk_nat_usd.toFixed(0)}
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400">Settled Nat P&amp;L: </span>
                    <span
                      className={`font-extrabold ${
                        sim.trade.natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {sim.trade.natural_pnl >= 0 ? "+" : "-"}$
                      {Math.abs(sim.trade.natural_pnl).toFixed(0)}
                    </span>
                  </div>
                </div>
              </div>
            ) : (
              <div className="text-xs text-slate-400">
                No qualifying signal fired on <span className="font-mono-num text-white">{sim.date}</span> (gates stood down). Pick a trade date from the{" "}
                <Link href={histHref} className="font-bold text-sky-300 underline">
                  Historical 5Y blotter
                </Link>{" "}
                to replay an active trigger.
              </div>
            )}
          </div>

          {/* Playback Controls + Current Frame */}
          {sim.frames.length > 0 && (
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      if (cursor >= sim.frames.length - 1) setCursor(0);
                      setPlaying((p) => !p);
                    }}
                    className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/50 bg-sky-500/20 px-3 py-1.5 text-xs font-bold text-sky-200"
                  >
                    {playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                    {playing ? "Pause" : "Play"}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setPlaying(false);
                      setCursor(0);
                    }}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 text-xs font-semibold text-slate-300"
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                    Reset
                  </button>
                </div>

                {curFrame && (
                  <div className="flex flex-wrap items-center gap-4 font-mono-num text-xs">
                    <span className="text-slate-300">
                      {curFrame.day_label ? `${curFrame.day_label} · ` : ""}
                      {curFrame.time_cst}
                    </span>
                    <span className="font-bold text-white">SPX {curFrame.spot.toFixed(2)}</span>
                    <span
                      className={`font-bold ${
                        curFrame.unrealized_nat_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      MTM: {curFrame.unrealized_nat_pnl >= 0 ? "+" : "-"}$
                      {Math.abs(curFrame.unrealized_nat_pnl).toFixed(0)}
                    </span>
                  </div>
                )}
              </div>

              <input
                type="range"
                min={0}
                max={Math.max(0, sim.frames.length - 1)}
                value={cursor}
                onChange={(e) => {
                  setPlaying(false);
                  setCursor(Number(e.target.value));
                }}
                className="h-1.5 w-full cursor-pointer accent-sky-500"
              />

              {/* Simple Spot + MTM Chart */}
              {shownFrames.length >= 2 && (
                <svg viewBox="0 0 900 180" className="h-44 w-full rounded-lg border border-slate-800 bg-[#070b11]">
                  {(() => {
                    const spots = shownFrames.map((f) => f.spot);
                    const minS = Math.min(...spots);
                    const maxS = Math.max(...spots);
                    const span = Math.max(maxS - minS, 5);
                    const poly = shownFrames
                      .map((f, i) => {
                        const x = 40 + (i / (shownFrames.length - 1)) * 840;
                        const y = 16 + ((maxS - f.spot) / span) * 144;
                        return `${x.toFixed(1)},${y.toFixed(1)}`;
                      })
                      .join(" ");
                    return <polyline points={poly} fill="none" stroke="#38bdf8" strokeWidth="2" />;
                  })()}
                </svg>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
