"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { FastForward, Loader2, Pause, Play, RotateCcw, Shield, TrendingUp } from "lucide-react";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type Instrument = "SPX" | "XSP";
type GuardrailMode = "PACK_L_BALANCED" | "STRICT_SNIPER" | "UNFILTERED";

interface SimFrame {
  bar_index: number;
  time_cst: string;
  spot: number;
  vix: number;
  vix1d: number;
  option_mid: number | null;
  mtm_pnl: number;
  stage1_armed: boolean;
  stage2_armed: boolean;
  event_note: string | null;
}

interface SimTrade {
  date: string;
  direction: "LONG_CALL" | "LONG_PUT";
  setup_label: string;
  contract: string;
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason: string;
  entry_price: number;
  exit_value: number;
  natural_pnl: number;
  limit_pnl: number;
}

interface SimResponse {
  date: string;
  instrument: Instrument;
  guardrail_mode: GuardrailMode;
  available_dates: string[];
  pdh: number | null;
  pdl: number | null;
  orb30_high: number | null;
  orb30_low: number | null;
  call_wall: number | null;
  put_wall: number | null;
  trades: SimTrade[];
  frames: SimFrame[];
}

export default function SimulatedLongOtmPage() {
  const [dates, setDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [instrument, setInstrument] = useState<Instrument>("SPX");
  const [guardrailMode, setGuardrailMode] = useState<GuardrailMode>("PACK_L_BALANCED");
  const [sim, setSim] = useState<SimResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [cursor, setCursor] = useState<number>(0);
  const [playing, setPlaying] = useState<boolean>(false);

  useEffect(() => {
    void (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/long-otm/simulate/dates`);
        if (!res.ok) return;
        const j = await res.json();
        const avail: string[] = j.available_dates || [];
        setDates(avail);
        if (avail.length > 0) setSelectedDate(avail[0]);
      } catch {
        // ignore
      }
    })();
  }, []);

  const runSim = useCallback(async () => {
    if (!selectedDate) return;
    setLoading(true);
    setError(null);
    setPlaying(false);
    try {
      const res = await fetch(`${API_BASE}/api/long-otm/simulate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          date: selectedDate,
          instrument,
          guardrail_mode: guardrailMode,
        }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as SimResponse;
      setSim(json);
      setCursor(Math.max(0, json.frames.length - 1));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load replay");
    } finally {
      setLoading(false);
    }
  }, [selectedDate, instrument, guardrailMode]);

  useEffect(() => {
    void runSim();
  }, [runSim]);

  useEffect(() => {
    if (!playing || !sim || sim.frames.length === 0) return;
    const id = setInterval(() => {
      setCursor((prev) => {
        if (prev >= sim.frames.length - 1) {
          setPlaying(false);
          return prev;
        }
        return prev + 1;
      });
    }, 180);
    return () => clearInterval(id);
  }, [playing, sim]);

  const visibleFrames = sim ? sim.frames.slice(0, cursor + 1) : [];
  const curFrame = visibleFrames[visibleFrames.length - 1] || null;
  const eventNotes = visibleFrames.filter((f) => f.event_note);

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <FastForward className="h-5 w-5 text-emerald-400" />
              <h1 className="text-lg font-bold text-white">Simulated Long OTM — 1-Minute Intraday Replay ({instrument})</h1>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              Watch Spot conquer PDH/PDL, ORB30, and Dealer Walls with +30% / +75% trailing-stop ratchet milestones and real OPRA option MTM.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <select
              value={selectedDate}
              onChange={(e) => setSelectedDate(e.target.value)}
              className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono-num text-white"
            >
              {dates.slice(0, 300).map((d) => (
                <option key={d} value={d}>{d}</option>
              ))}
            </select>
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
                  {ins}
                </button>
              ))}
            </div>
            <Link href="/long-otm" className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white">
              Live
            </Link>
            <Link href="/historical-long-otm" className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white">
              Historical
            </Link>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-3 text-xs">
          <div className="flex items-center gap-2">
            <span className="inline-flex items-center gap-1 text-[11px] font-bold uppercase text-slate-400">
              <Shield className="h-3.5 w-3.5 text-emerald-400" />
              Guardrail Pack:
            </span>
            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {(
                [
                  { k: "PACK_L_BALANCED", lbl: "Pack L-Balanced" },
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
          </div>

          {sim && sim.frames.length > 0 && (
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => {
                  if (cursor >= sim.frames.length - 1) setCursor(0);
                  setPlaying((p) => !p);
                }}
                className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 font-bold text-emerald-200"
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
                className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#070b11] px-2 py-1 text-slate-300"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                Reset
              </button>
              <input
                type="range"
                min={0}
                max={Math.max(0, sim.frames.length - 1)}
                value={cursor}
                onChange={(e) => {
                  setPlaying(false);
                  setCursor(Number(e.target.value));
                }}
                className="w-40 accent-emerald-400"
              />
              <span className="font-mono-num text-[11px] text-slate-300">{curFrame?.time_cst || "—"}</span>
            </div>
          )}
        </div>
      </div>

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-slate-800 bg-[#0b111b] py-12 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
          Loading 08:30–15:00 CST replay for {selectedDate}...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">{error}</div>
      )}

      {!loading && sim && (
        <>
          {/* Levels & Live Cursor KPIs */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6 font-mono-num text-xs">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">Spot @ {curFrame?.time_cst}</div>
              <div className="mt-1 text-lg font-extrabold text-white">{curFrame ? curFrame.spot.toFixed(2) : "—"}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">PDH / PDL</div>
              <div className="mt-1 text-sm font-bold text-sky-300">
                {sim.pdh ? sim.pdh.toFixed(1) : "—"} / {sim.pdl ? sim.pdl.toFixed(1) : "—"}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">ORB30 Hi / Lo</div>
              <div className="mt-1 text-sm font-bold text-indigo-300">
                {sim.orb30_high ? sim.orb30_high.toFixed(1) : "—"} / {sim.orb30_low ? sim.orb30_low.toFixed(1) : "—"}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">Call / Put Wall</div>
              <div className="mt-1 text-sm font-bold text-amber-300">
                {sim.call_wall ? sim.call_wall.toFixed(0) : "—"} / {sim.put_wall ? sim.put_wall.toFixed(0) : "—"}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">Option Mid</div>
              <div className="mt-1 text-lg font-extrabold text-slate-200">
                {curFrame?.option_mid !== null && curFrame?.option_mid !== undefined ? `$${curFrame.option_mid.toFixed(2)}` : "—"}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">MTM P&amp;L ({instrument})</div>
              <div className={`mt-1 text-lg font-extrabold ${(curFrame?.mtm_pnl ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {curFrame ? `${curFrame.mtm_pnl >= 0 ? "+" : "-"}$${Math.abs(curFrame.mtm_pnl).toFixed(0)}` : "$0"}
              </div>
            </div>
          </div>

          {/* Spot + Structural Levels Chart */}
          {visibleFrames.length >= 2 && (
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-2">
              <div className="flex items-center gap-2 text-xs font-bold text-slate-200">
                <TrendingUp className="h-4 w-4 text-emerald-400" />
                SPX Intraday Path &amp; Conquest Levels ({sim.date})
              </div>
              <svg viewBox="0 0 920 200" className="h-48 w-full rounded-lg border border-slate-800 bg-[#070b11]">
                {(() => {
                  const spots = sim.frames.map((f) => f.spot);
                  const extras = [sim.pdh, sim.pdl, sim.orb30_high, sim.orb30_low].filter((v): v is number => v !== null);
                  const lo = Math.min(...spots, ...extras) - 3;
                  const hi = Math.max(...spots, ...extras) + 3;
                  const span = Math.max(hi - lo, 5);
                  const xF = (i: number) => 36 + (i / Math.max(1, sim.frames.length - 1)) * 864;
                  const yF = (v: number) => 14 + ((hi - v) / span) * 170;
                  const pts = visibleFrames.map((f, i) => `${xF(i).toFixed(1)},${yF(f.spot).toFixed(1)}`).join(" ");
                  return (
                    <>
                      {sim.pdh && <line x1={36} y1={yF(sim.pdh)} x2={900} y2={yF(sim.pdh)} stroke="#38bdf8" strokeDasharray="4,4" strokeOpacity="0.6" />}
                      {sim.pdl && <line x1={36} y1={yF(sim.pdl)} x2={900} y2={yF(sim.pdl)} stroke="#fb7185" strokeDasharray="4,4" strokeOpacity="0.6" />}
                      {sim.orb30_high && <line x1={36} y1={yF(sim.orb30_high)} x2={900} y2={yF(sim.orb30_high)} stroke="#818cf8" strokeDasharray="2,3" strokeOpacity="0.5" />}
                      {sim.orb30_low && <line x1={36} y1={yF(sim.orb30_low)} x2={900} y2={yF(sim.orb30_low)} stroke="#818cf8" strokeDasharray="2,3" strokeOpacity="0.5" />}
                      <polyline points={pts} fill="none" stroke="#10b981" strokeWidth="2.2" />
                    </>
                  );
                })()}
              </svg>
            </div>
          )}

          {/* Session Trades & Event Timeline */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-2">
              <div className="text-xs font-bold uppercase tracking-wider text-slate-200">
                Session Trades ({sim.trades.length} fired under {guardrailMode})
              </div>
              {sim.trades.length === 0 ? (
                <div className="text-xs text-slate-500">No qualifying Long OTM level-conquest trade fired on {sim.date}.</div>
              ) : (
                sim.trades.map((t, idx) => (
                  <div key={idx} className="rounded-lg border border-slate-800 bg-[#070b11] p-3 font-mono-num text-xs space-y-1">
                    <div className="flex items-center justify-between">
                      <span className="font-bold text-white">{t.contract} · {t.setup_label}</span>
                      <span className={`font-extrabold ${t.natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                        {t.natural_pnl >= 0 ? "+" : "-"}${Math.abs(t.natural_pnl).toFixed(0)} Nat
                      </span>
                    </div>
                    <div className="text-slate-400">
                      {t.entry_time_cst} (${t.entry_price.toFixed(2)}) → {t.exit_time_cst} (${t.exit_value.toFixed(2)}) · {t.exit_reason}
                    </div>
                  </div>
                ))
              )}
            </div>

            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-2">
              <div className="text-xs font-bold uppercase tracking-wider text-slate-200">
                Ratchet &amp; Execution Timeline
              </div>
              {eventNotes.length === 0 ? (
                <div className="text-xs text-slate-500">No execution milestones reached by {curFrame?.time_cst || "start"}.</div>
              ) : (
                <div className="space-y-1.5 font-mono-num text-xs">
                  {eventNotes.map((f) => (
                    <div key={f.bar_index} className="rounded border border-slate-800 bg-[#070b11] px-2.5 py-1.5 text-slate-200">
                      <span className="text-emerald-400">{f.time_cst}</span> · {f.event_note}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
