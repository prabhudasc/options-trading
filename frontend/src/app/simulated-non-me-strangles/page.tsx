"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  FastForward,
  LineChart,
  Pause,
  Play,
  RotateCcw,
  Zap,
} from "lucide-react";
import type {
  NonMeStrangleE2Structure,
  NonMeStranglePreset,
  NonMeStrangleSimResponse,
  NonMeStrangleTrancheMode,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  return `${v >= 0 ? "+" : "-"}$${Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
}

export default function SimulatedNonMeStranglePage() {
  const [dates, setDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [preset, setPreset] = useState<NonMeStranglePreset>("RETAIL_CAP");
  const [trancheMode, setTrancheMode] = useState<NonMeStrangleTrancheMode>("ALL");
  const [e2Override, setE2Override] = useState<"DEFAULT" | NonMeStrangleE2Structure>("DEFAULT");
  const [enforceKillSwitch, setEnforceKillSwitch] = useState(true);
  const [sim, setSim] = useState<NonMeStrangleSimResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [frameIdx, setFrameIdx] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speedMs, setSpeedMs] = useState(120);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    fetch(`${API_BASE}/api/non-me-strangle/simulate/dates?ticker=SPX`)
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
      const res = await fetch(`${API_BASE}/api/non-me-strangle/simulate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: "SPX",
          date: selectedDate,
          preset,
          tranche_mode: trancheMode,
          e2_structure_override: e2Override === "DEFAULT" ? null : e2Override,
          enforce_kill_switch: enforceKillSwitch,
        }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      const json: NonMeStrangleSimResponse = await res.json();
      setSim(json);
      setFrameIdx(Math.max(0, json.frames.length - 1));
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Simulation failed");
    } finally {
      setLoading(false);
    }
  }, [selectedDate, preset, trancheMode, e2Override, enforceKillSwitch]);

  useEffect(() => {
    if (playing && sim && sim.frames.length > 0) {
      timerRef.current = setInterval(() => {
        setFrameIdx((prev) => {
          if (prev >= sim.frames.length - 1) {
            setPlaying(false);
            return prev;
          }
          return prev + 1;
        });
      }, speedMs);
    }
    return () => {
      if (timerRef.current) clearInterval(timerRef.current);
    };
  }, [playing, sim, speedMs]);

  const curFrame = sim && sim.frames.length > 0 ? sim.frames[Math.min(frameIdx, sim.frames.length - 1)] : null;

  const events = useMemo(() => {
    if (!sim) return [];
    return sim.frames.filter((f) => Boolean(f.event_note));
  }, [sim]);

  // Build simple SVG sparkline up to curFrame
  const svgPath = useMemo(() => {
    if (!sim || sim.frames.length < 2) return "";
    const slice = sim.frames.slice(0, frameIdx + 1);
    const spots = sim.frames.map((f) => f.spot);
    const minS = Math.min(...spots);
    const maxS = Math.max(...spots);
    const span = Math.max(1, maxS - minS);
    return slice
      .map((f, i) => {
        const x = (i / (sim.frames.length - 1)) * 700;
        const y = 170 - ((f.spot - minS) / span) * 150;
        return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");
  }, [sim, frameIdx]);

  return (
    <div className="min-h-screen bg-[#0a0c10] text-zinc-100 p-4 md:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800/80 pb-4">
        <div>
          <div className="flex items-center gap-2.5">
            <FastForward className="h-6 w-6 text-amber-400" />
            <h1 className="text-xl md:text-2xl font-bold tracking-tight">
              Simulated Long Strangles (Non-ME)
            </h1>
          </div>
          <p className="text-xs md:text-sm text-zinc-400 mt-1">
            Read-only 1-minute intraday replay of E1 (09:00 Put-Wall Breakdown · TP100 + BE50) &amp; E2 (14:30 Term-Discount Close)
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/non-me-strangles" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <Zap className="h-3.5 w-3.5 text-fuchsia-400" />
            Live
          </Link>
          <Link href="/historical-non-me-strangles" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <LineChart className="h-3.5 w-3.5 text-emerald-400" />
            Historical
          </Link>
        </div>
      </div>

      {/* Controls */}
      <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 flex flex-wrap items-end gap-3">
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">Trading Date</label>
          <select
            value={selectedDate}
            onChange={(e) => setSelectedDate(e.target.value)}
            className="rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs font-mono"
          >
            {dates.map((d) => (
              <option key={d} value={d}>{d}</option>
            ))}
          </select>
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">Preset</label>
          <select
            value={preset}
            onChange={(e) => setPreset(e.target.value as NonMeStranglePreset)}
            className="rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs"
          >
            <option value="RETAIL_CAP">Sniper Retail-Cap (≤$1,200)</option>
            <option value="APEX">Sniper Apex (75% WR)</option>
          </select>
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">Tranches</label>
          <select
            value={trancheMode}
            onChange={(e) => setTrancheMode(e.target.value as NonMeStrangleTrancheMode)}
            className="rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs"
          >
            <option value="ALL">All (E1 + E2)</option>
            <option value="E1_0900_PW_BREAK">E1 · 09:00 Only</option>
            <option value="E2_1430_TERM_DISC">E2 · 14:30 Only</option>
          </select>
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400 mb-1">E2 Structure</label>
          <select
            value={e2Override}
            onChange={(e) => setE2Override(e.target.value as "DEFAULT" | NonMeStrangleE2Structure)}
            className="rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs"
          >
            <option value="DEFAULT">Preset Default</option>
            <option value="STRANGLE_30D">30Δ Strangle</option>
            <option value="STRANGLE_35D">35Δ Strangle</option>
            <option value="STRADDLE_ATM">ATM Straddle</option>
          </select>
        </div>
        <label className="inline-flex items-center gap-2 rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs cursor-pointer select-none">
          <input
            type="checkbox"
            checked={enforceKillSwitch}
            onChange={(e) => setEnforceKillSwitch(e.target.checked)}
            className="accent-fuchsia-500"
          />
          <span>Enforce Rolling 10t Kill Switch</span>
        </label>
        <button
          onClick={runSim}
          disabled={loading || !selectedDate}
          className="rounded-lg bg-fuchsia-600 hover:bg-fuchsia-500 disabled:opacity-50 px-4 py-1.5 text-xs font-semibold text-white"
        >
          {loading ? "Loading..." : "Run Replay"}
        </button>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-300">
          {error}
        </div>
      )}

      {sim && curFrame && (
        <>
          {/* Causal Pre-Session Kill Switch Strip */}
          {sim.kill_switch && (
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="font-semibold text-zinc-200">
                Pre-Session Causal Kill Switch ({sim.enforce_kill_switch ? "ENFORCED" : "OFF"}):
              </span>
              <div className="flex flex-wrap items-center gap-4 font-mono text-zinc-300">
                {sim.kill_switch.tranches.map((kt) => (
                  <span key={kt.tranche}>
                    {kt.tranche === "E1_0900_PW_BREAK" ? "E1" : "E2"}{" "}
                    <span className={kt.status === "ARMED" ? "text-emerald-400" : "text-rose-400"}>
                      {kt.status}
                    </span>{" "}
                    ({kt.trades_in_window}/10t · {fmtUsd(kt.rolling_nat_pnl)} · {kt.rolling_win_rate_pct.toFixed(0)}%)
                  </span>
                ))}
              </div>
            </div>
          )}

          {/* Summary Strip */}
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Replay Time / Spot</div>
              <div className="text-base font-bold font-mono mt-1">{curFrame.time_cst}</div>
              <div className="text-xs text-zinc-400 font-mono">SPX {curFrame.spot.toFixed(2)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">HV5 / HV20 Ratio</div>
              <div className={`text-base font-bold font-mono mt-1 ${sim.hv5_hv20_ratio > 1.25 ? "text-emerald-400" : "text-zinc-200"}`}>
                {sim.hv5_hv20_ratio.toFixed(2)}x
              </div>
              <div className="text-xs text-zinc-400 font-mono">PW {curFrame.put_wall.toFixed(0)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Term Slope / Pre-30m</div>
              <div className="text-base font-bold font-mono mt-1">{curFrame.term_slope >= 0 ? "+" : ""}{curFrame.term_slope.toFixed(2)}v</div>
              <div className="text-xs text-zinc-400 font-mono">Pre30 {curFrame.pre30m_range_pts.toFixed(1)}p</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Settled Natural P&amp;L</div>
              <div className={`text-base font-bold font-mono mt-1 ${sim.total_settled_nat_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {fmtUsd(sim.total_settled_nat_pnl)}
              </div>
              <div className="text-xs text-zinc-400 font-mono">COB {fmtUsd(sim.total_settled_cob_pnl)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] text-zinc-500">Session Tag</div>
              <div className="text-base font-bold font-mono mt-1">
                {sim.is_month_end ? "MONTH-END" : sim.is_fomc ? "FOMC" : "NON-ME"}
              </div>
              <div className="text-xs text-zinc-400 font-mono">Settle {sim.settle_spot.toFixed(2)}</div>
            </div>
          </div>

          {/* Playback Scrubber + Chart */}
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <button
                  onClick={() => {
                    if (frameIdx >= sim.frames.length - 1) setFrameIdx(0);
                    setPlaying((p) => !p);
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-zinc-800 hover:bg-zinc-700 px-3 py-1.5 text-xs font-medium"
                >
                  {playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                  {playing ? "Pause" : "Play"}
                </button>
                <button
                  onClick={() => { setPlaying(false); setFrameIdx(0); }}
                  className="rounded-lg border border-zinc-700 px-2.5 py-1.5 text-xs hover:bg-zinc-800"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                </button>
                <select
                  value={speedMs}
                  onChange={(e) => setSpeedMs(Number(e.target.value))}
                  className="rounded-lg border border-zinc-700 bg-zinc-950 px-2 py-1 text-xs"
                >
                  <option value={250}>1x</option>
                  <option value={120}>2x</option>
                  <option value={40}>5x</option>
                </select>
              </div>
              <span className="text-xs font-mono text-zinc-400">
                Frame {frameIdx + 1} / {sim.frames.length}
              </span>
            </div>

            <input
              type="range"
              min={0}
              max={Math.max(0, sim.frames.length - 1)}
              value={frameIdx}
              onChange={(e) => { setPlaying(false); setFrameIdx(Number(e.target.value)); }}
              className="w-full accent-fuchsia-500"
            />

            <svg viewBox="0 0 700 180" className="w-full h-44 bg-zinc-950/80 rounded-lg border border-zinc-800">
              <path d={svgPath} fill="none" stroke="#e879f9" strokeWidth="2" />
            </svg>
          </div>

          {/* Positions & Events */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-2">
              <div className="text-sm font-bold">Positions @ {curFrame.time_cst}</div>
              {curFrame.positions.length === 0 ? (
                <div className="text-xs text-zinc-500">No tranche triggered yet on {sim.date}.</div>
              ) : (
                curFrame.positions.map((p) => (
                  <div key={p.tranche} className="rounded-lg border border-zinc-800 bg-zinc-950/70 p-3 text-xs space-y-1">
                    <div className="flex items-center justify-between">
                      <span className="font-bold text-zinc-200">{p.tranche_label} ({p.structure_label})</span>
                      <span className="font-mono text-zinc-400">{p.status}</span>
                    </div>
                    <div className="font-mono text-zinc-300">
                      Buy {p.put_strike}P / Buy {p.call_strike}C · Debit ${p.debit_nat_usd.toLocaleString()}
                    </div>
                    <div className="flex items-center justify-between font-mono">
                      <span className={p.unrealized_nat_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}>
                        P&amp;L: {fmtUsd(p.unrealized_nat_pnl)}
                      </span>
                      <span className="text-zinc-400">
                        {p.be_ratchet_armed ? "BE RATCHET ARMED (+10% floor)" : p.exit_reason || "LIVE"}
                      </span>
                    </div>
                  </div>
                ))
              )}
            </div>

            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-2">
              <div className="text-sm font-bold">Session Event Log</div>
              {events.length === 0 ? (
                <div className="text-xs text-zinc-500">No entry or exit events triggered on {sim.date}.</div>
              ) : (
                events.map((ev, i) => (
                  <div key={i} className="rounded-lg border border-zinc-800 bg-zinc-950/70 px-3 py-2 text-xs font-mono">
                    <span className="text-fuchsia-400 mr-2">{ev.time_cst}</span>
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
