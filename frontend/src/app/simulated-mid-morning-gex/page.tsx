"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { FastForward, LineChart, Pause, Play, RotateCcw, Target } from "lucide-react";
import type { MidMorningSimResponse, MidMorningTrancheMode } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  const abs = Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 0 });
  return `${v >= 0 ? "+" : "-"}$${abs}`;
}

export default function SimulatedMidMorningGexPage() {
  const [dates, setDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [trancheMode, setTrancheMode] = useState<MidMorningTrancheMode>("BOTH");
  const [m1Delta, setM1Delta] = useState<number>(0.25);
  const [sim, setSim] = useState<MidMorningSimResponse | null>(null);
  const [barIdx, setBarIdx] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speedMs, setSpeedMs] = useState(120);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const qDate = params.get("date");
    fetch(`${API_BASE}/api/mid-morning-gex/simulate/dates?ticker=SPX`)
      .then((r) => r.json())
      .then((d) => {
        const list: string[] = d.available_dates || [];
        setDates(list);
        if (qDate && list.includes(qDate)) {
          setSelectedDate(qDate);
        } else if (list.length > 0) {
          setSelectedDate(list[0]);
        }
      })
      .catch(() => setError("Failed to load cached dates"));
  }, []);

  const runSim = useCallback(async () => {
    if (!selectedDate) return;
    setLoading(true);
    setPlaying(false);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/mid-morning-gex/simulate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: "SPX",
          date: selectedDate,
          tranche_mode: trancheMode,
          m1_target_delta: m1Delta,
        }),
      });
      if (!res.ok) {
        setError(`Simulation failed (${res.status})`);
        return;
      }
      const data = (await res.json()) as MidMorningSimResponse;
      setSim(data);
      setBarIdx(Math.max(0, data.frames.length - 1));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Simulation error");
    } finally {
      setLoading(false);
    }
  }, [selectedDate, trancheMode, m1Delta]);

  useEffect(() => {
    if (selectedDate) runSim();
  }, [selectedDate, runSim]);

  useEffect(() => {
    if (!playing || !sim || sim.frames.length === 0) return;
    const id = setInterval(() => {
      setBarIdx((prev) => {
        if (prev >= sim.frames.length - 1) {
          setPlaying(false);
          return prev;
        }
        return prev + 1;
      });
    }, speedMs);
    return () => clearInterval(id);
  }, [playing, sim, speedMs]);

  const frame = sim && sim.frames.length > 0 ? sim.frames[Math.min(barIdx, sim.frames.length - 1)] : null;
  const eventFrames = sim ? sim.frames.filter((f) => f.event_note) : [];

  return (
    <div className="mx-auto max-w-6xl space-y-5 p-4 md:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-zinc-800 bg-zinc-900/70 p-4">
        <div>
          <div className="flex items-center gap-2">
            <FastForward className="h-5 w-5 text-cyan-400" />
            <h1 className="text-lg font-bold text-zinc-100">Simulated Mid-Morning GEX Replay</h1>
          </div>
          <p className="text-xs text-zinc-400">
            Minute-by-minute 08:30–15:00 CST replay of M1 (10:00 Pos-GEX Bear Call) and M2 (10:30 Euro-Close Bull Put).
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link
            href="/mid-morning-gex"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
          >
            <Target className="h-3.5 w-3.5" /> Live Desk
          </Link>
          <Link
            href="/historical-mid-morning-gex"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
          >
            <LineChart className="h-3.5 w-3.5" /> 5Y History
          </Link>
        </div>
      </div>

      {/* Controls */}
      <div className="flex flex-wrap items-end gap-3 rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
        <div>
          <label className="block text-[11px] text-zinc-400">Session Date</label>
          <select
            value={selectedDate}
            onChange={(e) => setSelectedDate(e.target.value)}
            className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 font-mono text-xs text-zinc-100"
          >
            {dates.map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400">Tranches</label>
          <select
            value={trancheMode}
            onChange={(e) => setTrancheMode(e.target.value as MidMorningTrancheMode)}
            className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100"
          >
            <option value="BOTH">Both (M1 + M2)</option>
            <option value="M1_ONLY">M1 Only (10:00 BCS)</option>
            <option value="M2_ONLY">M2 Only (10:30 BPS)</option>
          </select>
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400">M1 Delta</label>
          <select
            value={m1Delta}
            onChange={(e) => setM1Delta(Number(e.target.value))}
            className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100"
          >
            <option value={0.25}>25Δ Core</option>
            <option value={0.18}>18Δ Safe</option>
          </select>
        </div>
        <div className="flex items-center gap-1.5">
          <button
            onClick={() => {
              if (sim && barIdx >= sim.frames.length - 1) setBarIdx(0);
              setPlaying((p) => !p);
            }}
            disabled={!sim || loading}
            className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
          >
            {playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
            {playing ? "Pause" : "Play"}
          </button>
          <button
            onClick={() => {
              setPlaying(false);
              setBarIdx(0);
            }}
            disabled={!sim}
            className="rounded-lg border border-zinc-700 bg-zinc-800 p-1.5 text-zinc-300 hover:bg-zinc-700"
          >
            <RotateCcw className="h-3.5 w-3.5" />
          </button>
          <select
            value={speedMs}
            onChange={(e) => setSpeedMs(Number(e.target.value))}
            className="rounded-lg border border-zinc-700 bg-zinc-950 px-2 py-1.5 text-xs text-zinc-200"
          >
            <option value={250}>1x</option>
            <option value={120}>5x</option>
            <option value={40}>15x</option>
          </select>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-4 py-3 text-xs text-rose-200">
          {error}
        </div>
      )}

      {/* Playback Scrubber & Live Frame Telemetry */}
      {sim && frame && (
        <div className="space-y-4 rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <div className="flex items-center gap-3">
            <span className="font-mono text-xs text-cyan-300 w-20">{frame.time_cst}</span>
            <input
              type="range"
              min={0}
              max={Math.max(0, sim.frames.length - 1)}
              value={barIdx}
              onChange={(e) => {
                setPlaying(false);
                setBarIdx(Number(e.target.value));
              }}
              className="flex-1 accent-cyan-400"
            />
            <span className="font-mono text-xs text-zinc-400">
              {barIdx + 1}/{sim.frames.length}
            </span>
          </div>

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
            <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-3">
              <div className="text-[11px] text-zinc-400">SPX Spot</div>
              <div className="font-mono text-sm font-semibold text-zinc-100">{frame.spot.toFixed(2)}</div>
            </div>
            <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-3">
              <div className="text-[11px] text-zinc-400">Ret vs Open</div>
              <div className="font-mono text-sm font-semibold text-zinc-100">
                {frame.ret_open_pct >= 0 ? "+" : ""}
                {frame.ret_open_pct.toFixed(2)}%
              </div>
            </div>
            <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-3">
              <div className="text-[11px] text-zinc-400">3d VIX Δ (Prior)</div>
              <div className="font-mono text-sm font-semibold text-zinc-100">
                {sim.dvix_3d != null ? `${sim.dvix_3d >= 0 ? "+" : ""}${sim.dvix_3d.toFixed(2)}` : "n/a"}
              </div>
            </div>
            <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-3">
              <div className="text-[11px] text-zinc-400">Settled COB P&amp;L</div>
              <div
                className={`font-mono text-sm font-semibold ${
                  sim.total_settled_cob_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {fmtUsd(sim.total_settled_cob_pnl)}
              </div>
            </div>
            <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-3">
              <div className="text-[11px] text-zinc-400">Settled Nat P&amp;L</div>
              <div
                className={`font-mono text-sm font-semibold ${
                  sim.total_settled_nat_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {fmtUsd(sim.total_settled_nat_pnl)}
              </div>
            </div>
          </div>

          {/* Event Timeline */}
          <div className="space-y-2">
            <div className="text-xs font-semibold text-zinc-300">Session Event Log</div>
            {eventFrames.length === 0 ? (
              <div className="rounded-lg border border-zinc-800 bg-zinc-950/40 px-3 py-2 text-xs text-zinc-500">
                No M1 or M2 trades triggered on {sim.date}.
              </div>
            ) : (
              <div className="space-y-1.5">
                {eventFrames.map((ef) => (
                  <button
                    key={ef.bar_index}
                    onClick={() => {
                      setPlaying(false);
                      setBarIdx(ef.bar_index);
                    }}
                    className="flex w-full items-center justify-between rounded-lg border border-zinc-800 bg-zinc-950/60 px-3 py-2 text-left text-xs hover:border-cyan-500/40"
                  >
                    <span className="font-mono text-cyan-300">{ef.time_cst}</span>
                    <span className="flex-1 px-3 text-zinc-200">{ef.event_note}</span>
                    <span className="font-mono text-zinc-400">SPX {ef.spot.toFixed(2)}</span>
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
