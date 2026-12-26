"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { FastForward, LineChart, Pause, Play, RotateCcw, TrendingUp } from "lucide-react";
import type {
  ConvexCallC1Variant,
  ConvexCallSimResponse,
  ConvexCallTrancheMode,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  const abs = Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 0 });
  return `${v >= 0 ? "+" : "-"}$${abs}`;
}

export default function SimulatedConvexCall1dtePage() {
  const [dates, setDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [trancheMode, setTrancheMode] = useState<ConvexCallTrancheMode>("BOTH");
  const [c1Variant, setC1Variant] = useState<ConvexCallC1Variant>("CORE_25D_0930");
  const [croV3Gates, setCroV3Gates] = useState<boolean>(true);
  const [sim, setSim] = useState<ConvexCallSimResponse | null>(null);
  const [barIdx, setBarIdx] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speedMs, setSpeedMs] = useState(60);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const qDate = params.get("date");
    fetch(`${API_BASE}/api/convex-call-1dte/simulate/dates?ticker=SPX`)
      .then((r) => r.json())
      .then((d) => {
        const list: string[] = d.available_dates || [];
        setDates(list);
        if (qDate && list.includes(qDate)) {
          setSelectedDate(qDate);
        } else if (list.length > 1) {
          setSelectedDate(list[1]);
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
      const res = await fetch(`${API_BASE}/api/convex-call-1dte/simulate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: "SPX",
          date: selectedDate,
          tranche_mode: trancheMode,
          c1_variant: c1Variant,
          c1_min_vix_ratio: croV3Gates ? 1.08 : 1.0,
          c1_min_open_ret_pct: croV3Gates ? -1.0 : -20.0,
          c1_max_ask_usd: croV3Gates ? 2500.0 : 15000.0,
          c2_require_neg_gex: true,
          c2_require_above_sma50: croV3Gates,
          c2_max_ask_usd: 3500.0,
          enforce_no_concurrent: croV3Gates,
        }),
      });
      if (!res.ok) {
        setError(`Simulation failed (${res.status})`);
        return;
      }
      const data = (await res.json()) as ConvexCallSimResponse;
      setSim(data);
      setBarIdx(Math.max(0, data.frames.length - 1));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Simulation error");
    } finally {
      setLoading(false);
    }
  }, [selectedDate, trancheMode, c1Variant, croV3Gates]);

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
            <FastForward className="h-5 w-5 text-sky-400" />
            <h1 className="text-lg font-bold text-zinc-100">Simulated 1DTE Convex Call Replay</h1>
          </div>
          <p className="text-xs text-zinc-400">
            Two-session 1-minute replay (Day T hold-only entry through Day T+1 real-bid trailing stop / causal 09:30 exit / cash settlement).
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link
            href="/convex-call-1dte"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
          >
            <TrendingUp className="h-3.5 w-3.5" /> Live Desk
          </Link>
          <Link
            href="/historical-convex-call-1dte"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
          >
            <LineChart className="h-3.5 w-3.5" /> 5Y History
          </Link>
        </div>
      </div>

      {/* Controls */}
      <div className="flex flex-wrap items-end gap-3 rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
        <div>
          <label className="block text-[11px] text-zinc-400">Entry Session (Day T)</label>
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
            onChange={(e) => setTrancheMode(e.target.value as ConvexCallTrancheMode)}
            className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100"
          >
            <option value="BOTH">Both (C1 + C2)</option>
            <option value="C1_ONLY">C1 Only (14:45 VIX1D&gt;VIX)</option>
            <option value="C2_ONLY">C2 Only (10:30 3-Red-Days)</option>
          </select>
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400">C1 Variant</label>
          <select
            value={c1Variant}
            onChange={(e) => setC1Variant(e.target.value as ConvexCallC1Variant)}
            className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100"
          >
            <option value="CORE_25D_0930">25Δ Core (T+1 09:30)</option>
            <option value="FREEROLL_35D">35Δ Free-Roll (+100%)</option>
          </select>
        </div>
        <label className="flex items-center gap-2 pb-1.5 text-xs text-zinc-300 cursor-pointer">
          <input
            type="checkbox"
            checked={croV3Gates}
            onChange={(e) => setCroV3Gates(e.target.checked)}
            className="accent-emerald-500"
          />
          CRO V3 Gates
        </label>
        <div className="flex items-center gap-1.5">
          <button
            onClick={() => {
              if (sim && barIdx >= sim.frames.length - 1) setBarIdx(0);
              setPlaying((p) => !p);
            }}
            disabled={!sim || loading}
            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-500 disabled:opacity-50"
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
            <option value={150}>1x</option>
            <option value={60}>5x</option>
            <option value={20}>15x</option>
          </select>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-4 py-3 text-xs text-rose-200">
          {error}
        </div>
      )}

      {/* Playback Scrubber */}
      {sim && frame && (
        <div className="space-y-4 rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <div className="flex items-center gap-3">
            <span className="font-mono text-xs text-sky-300 whitespace-nowrap">
              {frame.day_label} · {frame.time_cst}
            </span>
            <input
              type="range"
              min={0}
              max={Math.max(0, sim.frames.length - 1)}
              value={barIdx}
              onChange={(e) => {
                setPlaying(false);
                setBarIdx(Number(e.target.value));
              }}
              className="flex-1 accent-sky-400"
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
              <div className="text-[11px] text-zinc-400">VIX1D / VIX</div>
              <div className="font-mono text-sm font-semibold text-zinc-100">
                {frame.vix1d.toFixed(2)} / {frame.vix.toFixed(2)}
              </div>
            </div>
            <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-3">
              <div className="text-[11px] text-zinc-400">3 Prior Red Days</div>
              <div className="font-mono text-sm font-semibold text-zinc-100">{sim.is_down_3d ? "YES" : "NO"}</div>
            </div>
            <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-3">
              <div className="text-[11px] text-zinc-400">Live MTM (Nat)</div>
              <div className={`font-mono text-sm font-semibold ${frame.unrealized_nat_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                {fmtUsd(frame.unrealized_nat_pnl)}
              </div>
            </div>
            <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-3">
              <div className="text-[11px] text-zinc-400">Final Nat P&amp;L</div>
              <div className={`font-mono text-sm font-semibold ${sim.total_settled_nat_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                {fmtUsd(sim.total_settled_nat_pnl)}
              </div>
            </div>
          </div>

          <div className="space-y-2">
            <div className="text-xs font-semibold text-zinc-300">Two-Session Event Log ({sim.date} → {sim.next_date ?? "N/A"})</div>
            {eventFrames.length === 0 ? (
              <div className="rounded-lg border border-zinc-800 bg-zinc-950/40 px-3 py-2 text-xs text-zinc-500">
                No C1 or C2 1DTE Convex Calls triggered on {sim.date}.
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
                    className="flex w-full items-center justify-between rounded-lg border border-zinc-800 bg-zinc-950/60 px-3 py-2 text-left text-xs hover:border-sky-500/40"
                  >
                    <span className="font-mono text-sky-300 whitespace-nowrap">
                      {ef.day_label} · {ef.time_cst}
                    </span>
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
