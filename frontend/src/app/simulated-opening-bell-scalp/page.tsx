"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { FastForward, Loader2, Pause, Play, RotateCcw } from "lucide-react";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type Instrument = "SPX" | "XSP";
type Bracket = "OPTION_A" | "OPTION_B";
type DeltaTier = 50 | 45 | 35;

interface SimFrame {
  bar_index: number;
  time_cst: string;
  spot: number;
  vix: number;
  option_bid?: number | null;
  tp_line?: number | null;
  stop_line?: number | null;
  unrealized_pnl: number;
  event_note?: string | null;
}

interface SimTrade {
  date: string;
  side: "CALL" | "PUT";
  contract: string;
  entry_time_cst: string;
  exit_time_cst: string;
  entry_ask: number;
  exit_bid: number;
  exit_reason: string;
  net_pnl: number;
  option_a_pnl: number;
  option_b_pnl: number;
}

interface SimResponse {
  date: string;
  instrument: Instrument;
  bracket: Bracket;
  available_dates: string[];
  pdh?: number | null;
  pdl?: number | null;
  open_0830: number;
  trade?: SimTrade | null;
  frames: SimFrame[];
}

export default function SimulatedOpeningBellScalpPage() {
  const [dates, setDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [instrument, setInstrument] = useState<Instrument>("SPX");
  const [bracket, setBracket] = useState<Bracket>("OPTION_B");
  const [deltaTier, setDeltaTier] = useState<DeltaTier>(50);
  const [sim, setSim] = useState<SimResponse | null>(null);
  const [cursor, setCursor] = useState<number>(0);
  const [playing, setPlaying] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/opening-bell-scalp/simulate/dates`);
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
  }, []);

  const runSim = useCallback(async () => {
    if (!selectedDate) return;
    setLoading(true);
    setPlaying(false);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/opening-bell-scalp/simulate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          date: selectedDate,
          instrument,
          bracket,
          delta_tier: deltaTier,
        }),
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
  }, [selectedDate, instrument, bracket, deltaTier]);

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
        const nxt = Math.min(sim.frames.length - 1, c + 1);
        if (nxt >= sim.frames.length - 1) setPlaying(false);
        return nxt;
      });
    }, 180);
    return () => window.clearInterval(id);
  }, [playing, cursor, sim]);

  const curFrame = sim && sim.frames.length > 0 ? sim.frames[Math.min(cursor, sim.frames.length - 1)] : null;
  const shown = sim ? sim.frames.slice(0, cursor + 1) : [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0b111b] p-4">
        <div>
          <div className="flex items-center gap-2">
            <FastForward className="h-5 w-5 text-amber-400" />
            <h1 className="text-lg font-bold text-white">
              08:30 Opening Scalp — Minute-by-Minute Replay (08:30–09:02 CST)
            </h1>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Replay exact 1-minute OPRA Ask entry, Bid progression, Option A vs Option B bracket targets, and 08:59 CST pre-macro exit.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <select
            value={selectedDate}
            onChange={(e) => setSelectedDate(e.target.value)}
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono-num text-white"
          >
            {dates.slice(0, 500).map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>

          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
            {(["SPX", "XSP"] as Instrument[]).map((ins) => (
              <button
                key={ins}
                type="button"
                onClick={() => setInstrument(ins)}
                className={`rounded px-2.5 py-1 font-bold ${
                  instrument === ins ? "bg-amber-500/25 text-amber-200" : "text-slate-400"
                }`}
              >
                {ins}
              </button>
            ))}
          </div>

          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
            <button
              type="button"
              onClick={() => setBracket("OPTION_A")}
              className={`rounded px-2 py-1 font-bold ${
                bracket === "OPTION_A" ? "bg-sky-500/25 text-sky-200" : "text-slate-400"
              }`}
            >
              Option A
            </button>
            <button
              type="button"
              onClick={() => setBracket("OPTION_B")}
              className={`rounded px-2 py-1 font-bold ${
                bracket === "OPTION_B" ? "bg-emerald-500/25 text-emerald-200" : "text-slate-400"
              }`}
            >
              Option B
            </button>
          </div>

          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
            {([50, 45, 35] as DeltaTier[]).map((dt) => (
              <button
                key={dt}
                type="button"
                onClick={() => setDeltaTier(dt)}
                className={`rounded px-2 py-1 font-mono-num font-bold ${
                  deltaTier === dt ? "bg-violet-500/25 text-violet-200" : "text-slate-400"
                }`}
              >
                {dt}Δ
              </button>
            ))}
          </div>

          <Link
            href="/opening-bell-scalp"
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
          >
            Live
          </Link>
          <Link
            href="/historical-opening-bell-scalp"
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
          >
            Historical 5Y
          </Link>
        </div>
      </div>

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-slate-800 bg-[#0b111b] py-12 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-amber-400" />
          Loading 08:30–09:02 CST OPRA session...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          {error}
        </div>
      )}

      {!loading && sim && (
        <>
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4">
            {sim.trade ? (
              <div className="flex flex-wrap items-center justify-between gap-3 font-mono-num text-xs">
                <div>
                  <div className="text-[11px] font-bold uppercase text-amber-300">
                    {sim.trade.entry_time_cst} → {sim.trade.exit_time_cst} ({sim.trade.exit_reason})
                  </div>
                  <div className="mt-0.5 text-sm font-bold text-white">{sim.trade.contract}</div>
                </div>
                <div className="flex flex-wrap gap-5">
                  <span>Entry Ask: ${sim.trade.entry_ask.toFixed(2)}</span>
                  <span>Exit Bid: ${sim.trade.exit_bid.toFixed(2)}</span>
                  <span
                    className={`font-extrabold ${
                      sim.trade.net_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                    }`}
                  >
                    {bracket}: {sim.trade.net_pnl >= 0 ? "+" : "-"}$
                    {Math.abs(sim.trade.net_pnl).toFixed(0)}
                  </span>
                  <span className="text-slate-400">
                    (Opt A: ${sim.trade.option_a_pnl.toFixed(0)} · Opt B: $
                    {sim.trade.option_b_pnl.toFixed(0)})
                  </span>
                </div>
              </div>
            ) : (
              <div className="text-xs text-slate-400">
                No qualifying 08:32–08:50 CST signal fired on{" "}
                <span className="font-mono-num text-white">{sim.date}</span> (PDH{" "}
                {sim.pdh?.toFixed(1) ?? "n/a"} / PDL {sim.pdl?.toFixed(1) ?? "n/a"}). Pick a triggered date from{" "}
                <Link href="/historical-opening-bell-scalp" className="font-bold text-amber-300 underline">
                  Historical 5Y
                </Link>{" "}
                to watch an active scalp play out.
              </div>
            )}
          </div>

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
                    className="inline-flex items-center gap-1.5 rounded-md border border-amber-500/50 bg-amber-500/20 px-3 py-1.5 text-xs font-bold text-amber-200"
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
                    <span className="text-slate-300">{curFrame.time_cst}</span>
                    <span className="font-bold text-white">SPX {curFrame.spot.toFixed(2)}</span>
                    {curFrame.option_bid != null && (
                      <span className="text-sky-300">Bid ${curFrame.option_bid.toFixed(2)}</span>
                    )}
                    <span
                      className={`font-bold ${
                        curFrame.unrealized_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      P&amp;L: {curFrame.unrealized_pnl >= 0 ? "+" : "-"}$
                      {Math.abs(curFrame.unrealized_pnl).toFixed(0)}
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
                className="h-1.5 w-full cursor-pointer accent-amber-500"
              />

              {shown.length >= 2 && (
                <svg viewBox="0 0 900 180" className="h-44 w-full rounded-lg border border-slate-800 bg-[#070b11]">
                  {(() => {
                    const spots = shown.map((f) => f.spot);
                    const lo = Math.min(...spots, sim.pdl ?? spots[0]);
                    const hi = Math.max(...spots, sim.pdh ?? spots[0]);
                    const span = Math.max(hi - lo, 5);
                    const yF = (v: number) => 14 + ((hi - v) / span) * 150;
                    const poly = shown
                      .map((f, i) => `${(40 + (i / (shown.length - 1)) * 840).toFixed(1)},${yF(f.spot).toFixed(1)}`)
                      .join(" ");
                    return (
                      <>
                        {sim.pdh != null && (
                          <line x1={40} y1={yF(sim.pdh)} x2={880} y2={yF(sim.pdh)} stroke="#10b981" strokeDasharray="4,4" />
                        )}
                        {sim.pdl != null && (
                          <line x1={40} y1={yF(sim.pdl)} x2={880} y2={yF(sim.pdl)} stroke="#f43f5e" strokeDasharray="4,4" />
                        )}
                        <polyline points={poly} fill="none" stroke="#fbbf24" strokeWidth="2.2" />
                      </>
                    );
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
