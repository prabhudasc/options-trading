"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  CalendarRange,
  CheckCircle2,
  FastForward,
  LineChart,
  Pause,
  Play,
  RotateCcw,
  SkipForward,
  XCircle,
} from "lucide-react";
import type { MiddayDiagonalMode, MiddayDiagonalSimResponse } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const sign = v > 0 ? "+" : v < 0 ? "-" : "";
  return `${sign}$${Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function fmtGex(v: number): string {
  const abs = Math.abs(v);
  if (abs >= 1e9) return `${v >= 0 ? "+" : "-"}$${(abs / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${v >= 0 ? "+" : "-"}$${(abs / 1e6).toFixed(0)}M`;
  return `${v >= 0 ? "+" : "-"}$${abs.toFixed(0)}`;
}

export default function SimulatedMiddayDiagonalPage() {
  const [availableDates, setAvailableDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [mode, setMode] = useState<MiddayDiagonalMode>("SF_2B_ONLY");
  const [sim, setSim] = useState<MiddayDiagonalSimResponse | null>(null);
  const [frameIdx, setFrameIdx] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speedMs, setSpeedMs] = useState(250);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    void (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/midday-diagonal/simulate/dates?ticker=SPX`);
        if (res.ok) {
          const json = await res.json();
          const dates: string[] = json.available_dates || [];
          setAvailableDates(dates);
          if (dates.length > 0) setSelectedDate(dates[0]);
        }
      } catch {
        // ignore initial fetch error
      }
    })();
  }, []);

  const runSim = useCallback(async (dateVal: string, modeVal: MiddayDiagonalMode) => {
    if (!dateVal) return;
    setLoading(true);
    setPlaying(false);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/midday-diagonal/simulate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ticker: "SPX", date: dateVal, mode: modeVal }),
      });
      if (!res.ok) {
        const b = await res.json().catch(() => ({}));
        throw new Error(b.detail || `HTTP ${res.status}`);
      }
      const json: MiddayDiagonalSimResponse = await res.json();
      setSim(json);
      setFrameIdx(0);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Simulation failed");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (selectedDate) {
      void runSim(selectedDate, mode);
    }
  }, [selectedDate, mode, runSim]);

  useEffect(() => {
    if (!playing || !sim) return;
    const id = setInterval(() => {
      setFrameIdx((prev) => {
        if (prev >= sim.frames.length - 1) {
          setPlaying(false);
          return prev;
        }
        return prev + 1;
      });
    }, speedMs);
    return () => clearInterval(id);
  }, [playing, sim, speedMs]);

  const cur = sim?.frames[frameIdx] || null;

  const chartSvg = useMemo(() => {
    if (!sim || sim.frames.length < 2) return null;
    const W = 760;
    const H = 220;
    const pad = 24;
    const prices = sim.frames.flatMap((f) => [f.spot, f.twap]);
    const minP = Math.min(...prices);
    const maxP = Math.max(...prices);
    const span = Math.max(maxP - minP, 1.0);
    const xAt = (i: number) => pad + (i / Math.max(1, sim.frames.length - 1)) * (W - 2 * pad);
    const yAt = (p: number) => H - pad - ((p - minP) / span) * (H - 2 * pad);

    const spotPts = sim.frames.slice(0, frameIdx + 1).map((f, i) => `${xAt(i).toFixed(1)},${yAt(f.spot).toFixed(1)}`).join(" ");
    const twapPts = sim.frames.slice(0, frameIdx + 1).map((f, i) => `${xAt(i).toFixed(1)},${yAt(f.twap).toFixed(1)}`).join(" ");

    return (
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-56 bg-slate-950/70 rounded-lg border border-slate-800">
        <polyline fill="none" stroke="#64748b" strokeWidth="1.5" strokeDasharray="4 3" points={twapPts} />
        <polyline fill="none" stroke="#fb923c" strokeWidth="2.2" points={spotPts} />
        {sim.entry_bar_index !== null && sim.entry_bar_index <= frameIdx && (
          <circle
            cx={xAt(sim.entry_bar_index)}
            cy={yAt(sim.frames[sim.entry_bar_index].spot)}
            r={5}
            fill="#10b981"
          />
        )}
        {sim.exit_bar_index !== null && sim.exit_bar_index <= frameIdx && (
          <circle
            cx={xAt(sim.exit_bar_index)}
            cy={yAt(sim.frames[sim.exit_bar_index].spot)}
            r={5}
            fill="#f43f5e"
          />
        )}
      </svg>
    );
  }, [sim, frameIdx]);

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 p-4 md:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="p-2.5 rounded-xl bg-amber-500/15 border border-amber-500/30 text-amber-300">
            <FastForward className="w-6 h-6" />
          </div>
          <div>
            <h1 className="text-xl font-bold">Simulated Midday Diagonal (11:30–14:55 CST)</h1>
            <p className="text-xs text-slate-400">Minute-by-minute 0DTE/1DTE replay &bull; SF-2b Live Default ($10k+) &bull; PT-1b Paper/Shadow Only</p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/midday-diagonal" className="px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-xs flex items-center gap-1.5">
            <CalendarRange className="w-3.5 h-3.5 text-orange-400" /> Live
          </Link>
          <Link href="/historical-midday-diagonal" className="px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-xs flex items-center gap-1.5">
            <LineChart className="w-3.5 h-3.5 text-sky-400" /> Historical
          </Link>
        </div>
      </div>

      {/* $10k+ Capital & Spread-Margin Broker Warning Banner */}
      <div className="rounded-xl border border-amber-500/40 bg-amber-950/30 p-3.5 text-xs text-amber-100/90">
        <strong className="text-amber-200">$10,000+ Capital &amp; Spread-Margin Broker Required · PT-1b Demoted to Paper/Shadow Only:</strong>{" "}
        PT-1b failed 2022–2023 blind OOS (-$17,065 Harsh). SF-2b Pos-GEX survived 5/5 years (+$21,232 Harsh, DD -$2,284) but averages $2,243 risk/contract (untradable on $3,000; requires spread-margin broker).
      </div>

      {/* Controls */}
      <div className="rounded-xl bg-slate-900/80 border border-slate-800 p-3.5 flex flex-wrap items-center gap-3">
        <select
          value={selectedDate}
          onChange={(e) => setSelectedDate(e.target.value)}
          className="px-3 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-xs"
        >
          {availableDates.map((d) => (
            <option key={d} value={d}>{d}</option>
          ))}
        </select>
        <select
          value={mode}
          onChange={(e) => setMode(e.target.value as MiddayDiagonalMode)}
          className="px-3 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-xs"
        >
          <option value="SF_2B_ONLY">SF-2b Only — Pos GEX Put (Live Default · $10k+)</option>
          <option value="BOTH">Both Regimes (Includes PT-1b Paper/Shadow)</option>
          <option value="PT_1B_ONLY">PT-1b Only — Neg GEX Trend (Paper/Shadow Only)</option>
        </select>

        <div className="flex items-center gap-1.5">
          <button
            onClick={() => setPlaying((p) => !p)}
            disabled={!sim || loading}
            className="px-3 py-1.5 rounded-lg bg-orange-600 hover:bg-orange-500 text-xs font-semibold flex items-center gap-1.5"
          >
            {playing ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
            {playing ? "Pause" : "Play"}
          </button>
          <button
            onClick={() => sim && setFrameIdx((i) => Math.min(sim.frames.length - 1, i + 1))}
            className="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700"
            title="Step +1m"
          >
            <SkipForward className="w-3.5 h-3.5" />
          </button>
          <button
            onClick={() => { setPlaying(false); setFrameIdx(0); }}
            className="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700"
            title="Reset"
          >
            <RotateCcw className="w-3.5 h-3.5" />
          </button>
          <select
            value={speedMs}
            onChange={(e) => setSpeedMs(Number(e.target.value))}
            className="px-2 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-xs"
          >
            <option value={500}>1x</option>
            <option value={150}>5x</option>
            <option value={40}>20x</option>
          </select>
        </div>

        {sim && (
          <div className="flex-1 min-w-[200px] flex items-center gap-2">
            <input
              type="range"
              min={0}
              max={Math.max(0, sim.frames.length - 1)}
              value={frameIdx}
              onChange={(e) => { setPlaying(false); setFrameIdx(Number(e.target.value)); }}
              className="w-full accent-orange-400"
            />
            <span className="text-xs font-mono text-slate-300 shrink-0">{cur?.time_cst || "—"}</span>
          </div>
        )}
      </div>

      {error && <div className="p-3 rounded-xl border border-rose-500/40 bg-rose-950/30 text-xs text-rose-200">{error}</div>}

      {cur && (
        <>
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            <div className="lg:col-span-2 rounded-xl bg-slate-900/80 border border-slate-800 p-4 space-y-3">
              <div className="flex items-center justify-between text-xs">
                <span className="font-semibold text-slate-200">SPX Spot (orange) vs TWAP (dashed) · Green=Entry · Red=Exit</span>
                <span className="font-mono text-slate-400">
                  Spot {cur.spot.toFixed(2)} · TWAP {cur.twap.toFixed(2)} · GEX {fmtGex(cur.net_gex)} · VIX {cur.vix.toFixed(2)}
                </span>
              </div>
              {chartSvg}
              <div className="text-xs text-slate-300 font-medium">{cur.headline}</div>
            </div>

            <div className="rounded-xl bg-slate-900/80 border border-slate-800 p-4 space-y-3">
              <h2 className="text-sm font-semibold">Position &amp; MTM State</h2>
              {cur.position.status === "NONE" ? (
                <div className="text-xs text-slate-400 py-4">No active diagonal position at {cur.time_cst}.</div>
              ) : (
                <div className="space-y-2 text-xs">
                  <div className="font-semibold text-orange-300">{cur.position.regime_label}</div>
                  <div className="font-mono text-slate-200">
                    Sell {cur.position.short_expiration} {cur.position.short_strike}{cur.position.option_type?.[0]} / Buy {cur.position.long_expiration} {cur.position.long_strike}{cur.position.option_type?.[0]}
                  </div>
                  <div className="grid grid-cols-2 gap-2 pt-1">
                    <div className="p-2 rounded bg-slate-950 border border-slate-800">
                      <div className="text-[11px] text-slate-400">Entry Debit</div>
                      <div className="font-bold">${cur.position.debit_mid_contract.toFixed(0)}</div>
                    </div>
                    <div className="p-2 rounded bg-slate-950 border border-slate-800">
                      <div className="text-[11px] text-slate-400">Current Mid</div>
                      <div className="font-bold">${cur.position.current_value_mid.toFixed(2)}</div>
                    </div>
                    <div className="p-2 rounded bg-slate-950 border border-slate-800">
                      <div className="text-[11px] text-slate-400">COB P&amp;L</div>
                      <div className={`font-bold ${(cur.position.realized_cob_pnl ?? cur.position.unrealized_cob_pnl) >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                        {fmtUsd(cur.position.realized_cob_pnl ?? cur.position.unrealized_cob_pnl)}
                      </div>
                    </div>
                    <div className="p-2 rounded bg-slate-950 border border-slate-800">
                      <div className="text-[11px] text-slate-400">Status</div>
                      <div className="font-bold">{cur.position.exit_reason || cur.position.status}</div>
                    </div>
                  </div>
                </div>
              )}

              <div className="pt-2 border-t border-slate-800 space-y-1.5">
                <div className="text-xs font-semibold text-slate-300">Gates at {cur.time_cst}</div>
                {cur.gates.map((g) => (
                  <div key={g.key} className="flex items-center gap-1.5 text-[11px]">
                    {g.status === "PASS" ? (
                      <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
                    ) : (
                      <XCircle className="w-3.5 h-3.5 text-rose-400 shrink-0" />
                    )}
                    <span className={g.status === "PASS" ? "text-emerald-200" : "text-rose-200"}>{g.label}</span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
