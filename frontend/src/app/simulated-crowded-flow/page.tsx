"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  ChevronLeft,
  ChevronRight,
  FastForward,
  LineChart,
  Pause,
  Play,
  RefreshCw,
  SkipBack,
  SkipForward,
  Waves,
} from "lucide-react";
import type {
  CrowdedFlowSideMode,
  CrowdedFlowSimFrame,
  CrowdedFlowSimResponse,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number | null): string {
  if (v === null || !Number.isFinite(v)) return "—";
  const s = v >= 0 ? "+" : "-";
  return `${s}$${Math.abs(v).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
}

function fmtStrike(v: number): string {
  return Number.isInteger(v) ? String(v) : v.toFixed(1);
}

function ReplayDualChart({
  frames,
  currentIdx,
  threshold,
  entryIdx,
}: {
  frames: CrowdedFlowSimFrame[];
  currentIdx: number;
  threshold: number;
  entryIdx: number | null;
}) {
  if (frames.length === 0) return null;
  const visible = frames.slice(0, currentIdx + 1);
  const w = 680;
  const hPrice = 150;
  const hOfi = 120;
  const padL = 52;
  const padR = 14;
  const innerW = w - padL - padR;

  const spots = frames.map((f) => f.spot);
  const pos = frames[currentIdx]?.position;
  const extraY = pos ? [pos.ticket.short_strike, pos.ticket.long_strike] : [];
  const minP = Math.min(...spots, ...extraY) - 3;
  const maxP = Math.max(...spots, ...extraY) + 3;
  const xAt = (i: number) =>
    frames.length <= 1 ? padL + innerW / 2 : padL + (i / (frames.length - 1)) * innerW;
  const yP = (v: number) => 12 + ((maxP - v) / Math.max(1, maxP - minP)) * (hPrice - 24);

  const maxOfi = Math.max(threshold * 1.15, ...frames.map((f) => Math.abs(f.aggr_ofi_15m)));
  const yO = (v: number) => 10 + ((maxOfi - v) / (2 * maxOfi)) * (hOfi - 26);
  const zeroO = yO(0);
  const barW = Math.max(2, innerW / Math.max(1, frames.length) - 1);

  const spotPath = visible
    .map((f, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yP(f.spot).toFixed(1)}`)
    .join(" ");

  return (
    <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <span className="font-bold uppercase tracking-wider text-white">
          SPX Price &amp; 15m Single-Leg Aggressive Delta OFI Replay
        </span>
        <span className="font-mono-num text-[11px] text-slate-400">
          {frames[currentIdx]?.time_cst} · Bar {currentIdx + 1}/{frames.length}
        </span>
      </div>

      {/* Price Chart */}
      <svg viewBox={`0 0 ${w} ${hPrice}`} className="w-full h-36 overflow-visible">
        {[0, 0.5, 1].map((t) => {
          const v = minP + t * (maxP - minP);
          return (
            <g key={t}>
              <line x1={padL} x2={w - padR} y1={yP(v)} y2={yP(v)} stroke="#1e293b" strokeDasharray="3 3" />
              <text x={padL - 5} y={yP(v) + 3} textAnchor="end" fill="#64748b" fontSize="9" fontFamily="monospace">
                {v.toFixed(0)}
              </text>
            </g>
          );
        })}
        {pos && (
          <>
            <line
              x1={padL}
              x2={w - padR}
              y1={yP(pos.ticket.short_strike)}
              y2={yP(pos.ticket.short_strike)}
              stroke="#f59e0b"
              strokeDasharray="5 3"
              strokeWidth="1.3"
            />
            <text x={w - padR - 2} y={yP(pos.ticket.short_strike) - 3} textAnchor="end" fill="#fcd34d" fontSize="8.5" fontFamily="monospace">
              Short {fmtStrike(pos.ticket.short_strike)}{pos.ticket.right}
            </text>
            <line
              x1={padL}
              x2={w - padR}
              y1={yP(pos.ticket.long_strike)}
              y2={yP(pos.ticket.long_strike)}
              stroke="#38bdf8"
              strokeDasharray="3 3"
              strokeOpacity="0.65"
            />
          </>
        )}
        <path d={spotPath} fill="none" stroke="#e2e8f0" strokeWidth="1.8" />
        {entryIdx !== null && entryIdx <= currentIdx && (
          <circle cx={xAt(entryIdx)} cy={yP(frames[entryIdx].spot)} r="4" fill="#14b8a6" stroke="#fff" strokeWidth="1.2" />
        )}
        <circle cx={xAt(currentIdx)} cy={yP(frames[currentIdx].spot)} r="3" fill="#38bdf8" />
      </svg>

      {/* OFI Bar Chart */}
      <svg viewBox={`0 0 ${w} ${hOfi}`} className="w-full h-28 overflow-visible">
        <line x1={padL} x2={w - padR} y1={zeroO} y2={zeroO} stroke="#334155" />
        <line x1={padL} x2={w - padR} y1={yO(threshold)} y2={yO(threshold)} stroke="#f43f5e" strokeDasharray="4 3" strokeOpacity="0.65" />
        <text x={padL - 5} y={yO(threshold) + 3} textAnchor="end" fill="#fda4af" fontSize="8.5" fontFamily="monospace">
          +{threshold}
        </text>
        <line x1={padL} x2={w - padR} y1={yO(-threshold)} y2={yO(-threshold)} stroke="#10b981" strokeDasharray="4 3" strokeOpacity="0.65" />
        <text x={padL - 5} y={yO(-threshold) + 3} textAnchor="end" fill="#6ee7b7" fontSize="8.5" fontFamily="monospace">
          -{threshold}
        </text>
        {visible.map((f, i) => {
          const v = f.aggr_ofi_15m;
          const top = v >= 0 ? yO(v) : zeroO;
          const bh = Math.max(1, Math.abs(yO(v) - zeroO));
          const trig = Math.abs(v) >= threshold;
          const fill = v >= 0 ? (trig ? "#f43f5e" : "rgba(244,63,94,0.45)") : trig ? "#10b981" : "rgba(16,185,129,0.45)";
          return <rect key={f.time_epoch} x={xAt(i) - barW / 2} y={top} width={barW} height={bh} fill={fill} />;
        })}
      </svg>
    </div>
  );
}

export default function SimulatedCrowdedFlowPage() {
  const [cachedDates, setCachedDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [ofiThreshold, setOfiThreshold] = useState<number>(2500);
  const [otmPts, setOtmPts] = useState<number>(15);
  const [maxLambda, setMaxLambda] = useState<string>("");
  const [sideMode, setSideMode] = useState<CrowdedFlowSideMode>("BOTH");

  const [sim, setSim] = useState<CrowdedFlowSimResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const [frameIdx, setFrameIdx] = useState<number>(0);
  const [playing, setPlaying] = useState<boolean>(false);
  const [speedMs, setSpeedMs] = useState<number>(250);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const params = typeof window !== "undefined" ? new URLSearchParams(window.location.search) : null;
    const urlDate = params?.get("date") || "";
    void (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/crowded-flow/simulate/dates?ticker=SPX`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = (await res.json()) as { cached_dates: string[]; latest_date: string | null };
        setCachedDates(json.cached_dates || []);
        const pick = urlDate || json.latest_date || json.cached_dates?.[0] || "";
        setSelectedDate(pick);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load cached dates");
        setLoading(false);
      }
    })();
  }, []);

  const runSim = useCallback(
    async (dateStr: string) => {
      if (!dateStr) return;
      abortRef.current?.abort();
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      setLoading(true);
      setPlaying(false);
      setError(null);
      try {
        const res = await fetch(`${API_BASE}/api/crowded-flow/simulate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: ctrl.signal,
          body: JSON.stringify({
            ticker: "SPX",
            date: dateStr,
            ofi_threshold: ofiThreshold,
            otm_distance_pts: otmPts,
            wing_width: 10.0,
            max_kyles_lambda: maxLambda.trim() ? Number(maxLambda) : null,
            side_mode: sideMode,
            auto_fetch_if_missing: true,
          }),
        });
        if (!res.ok) {
          const detail = await res.text();
          throw new Error(detail || `HTTP ${res.status}`);
        }
        const json = (await res.json()) as CrowdedFlowSimResponse;
        if (ctrl.signal.aborted) return;
        setSim(json);
        if (json.cached_dates.length > 0) setCachedDates(json.cached_dates);
        setFrameIdx(json.entry_frame_index !== null ? json.entry_frame_index : Math.max(0, json.total_frames - 1));
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") return;
        setError(err instanceof Error ? err.message : "Simulation failed");
      } finally {
        if (abortRef.current === ctrl) setLoading(false);
      }
    },
    [ofiThreshold, otmPts, maxLambda, sideMode]
  );

  useEffect(() => {
    if (selectedDate) void runSim(selectedDate);
  }, [selectedDate, runSim]);

  useEffect(() => {
    if (!playing || !sim) return;
    const timer = window.setInterval(() => {
      setFrameIdx((cur) => {
        if (cur >= sim.total_frames - 1) {
          setPlaying(false);
          return cur;
        }
        return cur + 1;
      });
    }, speedMs);
    return () => window.clearInterval(timer);
  }, [playing, sim, speedMs]);

  const currentFrame = useMemo(() => (sim && sim.frames[frameIdx]) || null, [sim, frameIdx]);
  const curDateIdx = cachedDates.indexOf(selectedDate);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 flex-wrap">
            <FastForward className="h-5 w-5 text-sky-400" />
            <h1 className="text-base font-bold uppercase tracking-wider text-white">
              Simulated Crowded-Flow Fade — Minute-by-Minute OPRA Replay
            </h1>
            <span className="rounded-full border border-amber-500/45 bg-amber-500/15 px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider text-amber-200">
              PAPER / INCUBATION ONLY
            </span>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Replays real OPRA single-leg 15m aggressive delta sweeps, Kyle&apos;s Lambda (λ), and live spread mark-to-market from 11:00 to 15:00 CST across {cachedDates.length} pre-cached 2026 sessions.
          </p>
          <div className="mt-2 rounded-lg border border-amber-500/40 bg-amber-950/30 px-3 py-2 text-xs text-amber-100/90">
            <strong className="text-amber-200">Paper / Incubation Warning:</strong> Only 76 OPRA micro sessions (46 trades, t = +1.83, 6.3% of 5Y history, zero 2022–2025 bear-market data) with -3.01 negative skew and an OFI 2,000→2,500 cliff. Do not allocate live $3,000 core capital until 150+ sessions confirm t ≥ +2.5.
          </div>
        </div>

        <div className="flex items-center gap-2">
          <Link
            href="/crowded-flow"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-teal-300 hover:border-teal-500/40"
          >
            <Waves className="h-3.5 w-3.5" />
            Live Desk
          </Link>
          <Link
            href="/historical-crowded-flow"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-amber-300 hover:border-amber-500/40"
          >
            <LineChart className="h-3.5 w-3.5" />
            Historical
          </Link>
        </div>
      </div>

      {/* Parameter & Date Bar */}
      <section className="rounded-lg border border-slate-800 bg-[#0b111b] p-3 flex flex-wrap items-end gap-3 text-xs">
        <div>
          <label className="block text-[10px] uppercase tracking-wider text-slate-500 mb-1">
            Cached Session ({cachedDates.length})
          </label>
          <div className="inline-flex items-center gap-1">
            <button
              type="button"
              onClick={() => curDateIdx >= 0 && curDateIdx < cachedDates.length - 1 && setSelectedDate(cachedDates[curDateIdx + 1])}
              disabled={curDateIdx < 0 || curDateIdx >= cachedDates.length - 1}
              className="rounded border border-slate-700 bg-[#070b11] p-1.5 text-slate-300 disabled:opacity-35"
              aria-label="Previous cached date"
            >
              <ChevronLeft className="h-3.5 w-3.5" />
            </button>
            <select
              data-testid="cf-sim-date-select"
              value={selectedDate}
              onChange={(e) => setSelectedDate(e.target.value)}
              className="rounded border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono-num text-xs text-white"
            >
              {cachedDates.map((d) => (
                <option key={d} value={d}>
                  {d}
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={() => curDateIdx > 0 && setSelectedDate(cachedDates[curDateIdx - 1])}
              disabled={curDateIdx <= 0}
              className="rounded border border-slate-700 bg-[#070b11] p-1.5 text-slate-300 disabled:opacity-35"
              aria-label="Next cached date"
            >
              <ChevronRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        <div>
          <label className="block text-[10px] uppercase tracking-wider text-slate-500 mb-1">|15m OFI| Gate</label>
          <input
            type="number"
            step={250}
            value={ofiThreshold}
            onChange={(e) => setOfiThreshold(Number(e.target.value) || 2500)}
            className="w-24 rounded border border-slate-700 bg-[#070b11] px-2 py-1.5 font-mono-num text-xs text-white"
          />
        </div>

        <div>
          <label className="block text-[10px] uppercase tracking-wider text-slate-500 mb-1">OTM Distance</label>
          <select
            value={otmPts}
            onChange={(e) => setOtmPts(Number(e.target.value))}
            className="rounded border border-slate-700 bg-[#070b11] px-2 py-1.5 font-mono-num text-xs text-white"
          >
            <option value={15}>15 pts (Standard 91.7%)</option>
            <option value={20}>20 pts (Conservative 96.4%)</option>
          </select>
        </div>

        <div>
          <label className="block text-[10px] uppercase tracking-wider text-slate-500 mb-1">Max Kyle&apos;s λ</label>
          <select
            value={maxLambda}
            onChange={(e) => setMaxLambda(e.target.value)}
            className="rounded border border-slate-700 bg-[#070b11] px-2 py-1.5 font-mono-num text-xs text-white"
          >
            <option value="">No cap (Standard)</option>
            <option value="8">λ ≤ 8.0 (Pinning Only)</option>
          </select>
        </div>

        <div>
          <label className="block text-[10px] uppercase tracking-wider text-slate-500 mb-1">Side</label>
          <select
            value={sideMode}
            onChange={(e) => setSideMode(e.target.value as CrowdedFlowSideMode)}
            className="rounded border border-slate-700 bg-[#070b11] px-2 py-1.5 text-xs text-white"
          >
            <option value="BOTH">Both Sides</option>
            <option value="BEAR_CALL_ONLY">Bear Call Only</option>
            <option value="BULL_PUT_ONLY">Bull Put Only</option>
          </select>
        </div>

        <button
          type="button"
          onClick={() => {
            setOfiThreshold(2500);
            setOtmPts(15);
            setMaxLambda("");
            setSideMode("BOTH");
          }}
          className="rounded border border-teal-500/40 bg-teal-500/10 px-2.5 py-1.5 text-[11px] font-semibold text-teal-300"
        >
          Standard 15pt
        </button>
        <button
          type="button"
          onClick={() => {
            setOfiThreshold(2500);
            setOtmPts(20);
            setMaxLambda("8");
            setSideMode("BOTH");
          }}
          className="rounded border border-sky-500/40 bg-sky-500/10 px-2.5 py-1.5 text-[11px] font-semibold text-sky-300"
        >
          Conservative 20pt + λ≤8
        </button>

        <button
          type="button"
          onClick={() => void runSim(selectedDate)}
          className="ml-auto inline-flex items-center gap-1 rounded border border-slate-700 bg-[#070b11] px-2.5 py-1.5 text-[11px] font-semibold text-slate-200 hover:border-sky-500/40"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Reload
        </button>
      </section>

      {error && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">{error}</div>
      )}

      {loading && !sim && (
        <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-8 text-center text-xs text-slate-400">
          Loading Crowded-Flow Fade minute-by-minute OPRA replay…
        </div>
      )}

      {sim && currentFrame && (
        <>
          {/* Playback Controls */}
          <section className="rounded-lg border border-slate-800 bg-[#0b111b] p-3 flex flex-wrap items-center gap-2 text-xs">
            <button
              type="button"
              onClick={() => setPlaying((p) => !p)}
              className="inline-flex items-center gap-1.5 rounded bg-sky-500/20 border border-sky-500/45 px-3 py-1.5 font-semibold text-sky-200"
            >
              {playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
              {playing ? "Pause" : "Play"}
            </button>
            <button
              type="button"
              onClick={() => setFrameIdx(0)}
              className="rounded border border-slate-700 bg-[#070b11] p-1.5 text-slate-300"
              title="Start"
            >
              <SkipBack className="h-3.5 w-3.5" />
            </button>
            {sim.entry_frame_index !== null && (
              <button
                type="button"
                onClick={() => setFrameIdx(sim.entry_frame_index!)}
                className="rounded border border-teal-500/40 bg-teal-500/15 px-2.5 py-1 font-semibold text-teal-200"
              >
                Jump to Entry ({sim.frames[sim.entry_frame_index]?.time_cst})
              </button>
            )}
            <button
              type="button"
              onClick={() => setFrameIdx(sim.total_frames - 1)}
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#070b11] px-2.5 py-1 text-slate-300"
            >
              15:00 Settle
              <SkipForward className="h-3.5 w-3.5" />
            </button>
            <input
              type="range"
              min={0}
              max={Math.max(0, sim.total_frames - 1)}
              value={frameIdx}
              onChange={(e) => {
                setPlaying(false);
                setFrameIdx(Number(e.target.value));
              }}
              className="flex-1 min-w-[160px] accent-teal-400"
            />
            <select
              value={speedMs}
              onChange={(e) => setSpeedMs(Number(e.target.value))}
              className="rounded border border-slate-700 bg-[#070b11] px-2 py-1 font-mono-num text-[11px] text-slate-200"
            >
              <option value={500}>1x</option>
              <option value={250}>2x</option>
              <option value={100}>5x</option>
              <option value={40}>10x</option>
            </select>
          </section>

          {/* Dual Replay Chart */}
          <ReplayDualChart
            frames={sim.frames}
            currentIdx={frameIdx}
            threshold={sim.ofi_threshold}
            entryIdx={sim.entry_frame_index}
          />

          {/* Live Frame Telemetry + Simulated Position */}
          <section className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3.5 space-y-2 text-xs">
              <div className="font-bold uppercase tracking-wider text-white">
                Frame Telemetry · {currentFrame.time_cst}
              </div>
              <div className="grid grid-cols-3 gap-2">
                <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                  <div className="text-[9px] uppercase text-slate-500">SPX Spot</div>
                  <div className="font-mono-num text-sm font-bold text-white">{currentFrame.spot.toFixed(2)}</div>
                </div>
                <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                  <div className="text-[9px] uppercase text-slate-500">15m Aggr OFI</div>
                  <div className="font-mono-num text-sm font-bold text-teal-300">
                    {currentFrame.aggr_ofi_15m >= 0 ? "+" : ""}
                    {currentFrame.aggr_ofi_15m.toLocaleString()}
                  </div>
                </div>
                <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                  <div className="text-[9px] uppercase text-slate-500">Kyle&apos;s λ / 1m Mk</div>
                  <div className="font-mono-num text-sm font-bold text-slate-200">
                    {currentFrame.kyles_lambda.toFixed(2)} · {currentFrame.markout_1m.toFixed(2)}p
                  </div>
                </div>
              </div>
              <div className="text-[11px] text-slate-400">{currentFrame.headline}</div>
            </div>

            <div
              data-testid="cf-sim-position-card"
              className="rounded-lg border border-slate-800 bg-[#0b111b] p-3.5 space-y-2 text-xs"
            >
              <div className="flex items-center justify-between">
                <span className="font-bold uppercase tracking-wider text-white">Simulated Position</span>
                {sim.triggered ? (
                  <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-[10px] font-bold text-emerald-300">
                    Day Result: {fmtUsd(sim.final_limit_pnl)} Lim ({fmtUsd(sim.final_natural_pnl)} Nat)
                  </span>
                ) : (
                  <span className="rounded border border-slate-700 bg-slate-800 px-2 py-0.5 text-[10px] text-slate-400">
                    NO TRIGGER ON {sim.date}
                  </span>
                )}
              </div>

              {currentFrame.position ? (
                <div className="space-y-2">
                  <div className="grid grid-cols-3 gap-2">
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[9px] uppercase text-slate-500">Spread ({currentFrame.position.entry_time_cst})</div>
                      <div className="font-mono-num font-bold text-white">
                        {fmtStrike(currentFrame.position.ticket.short_strike)}/{fmtStrike(currentFrame.position.ticket.long_strike)}
                        {currentFrame.position.ticket.right}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[9px] uppercase text-slate-500">Credit / Mark</div>
                      <div className="font-mono-num font-bold text-slate-200">
                        ${currentFrame.position.ticket.credit_limit.toFixed(2)} / ${currentFrame.position.current_mark_debit.toFixed(2)}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[9px] uppercase text-slate-500">
                        {currentFrame.position.status === "SETTLED" ? "Settled Limit P&L" : "Unrealized P&L"}
                      </div>
                      <div
                        className={`font-mono-num font-bold ${
                          currentFrame.position.unrealized_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {fmtUsd(currentFrame.position.unrealized_pnl)}
                      </div>
                    </div>
                  </div>
                  <code className="block rounded border border-slate-800 bg-[#060a10] p-2 font-mono-num text-[10px] text-slate-300">
                    {currentFrame.position.ticket.order_ticket_text}
                  </code>
                </div>
              ) : (
                <p className="text-slate-400">
                  {sim.triggered
                    ? `Entry triggers at ${sim.frames[sim.entry_frame_index ?? 0]?.time_cst} — click Jump to Entry above.`
                    : `No minute during ${sim.window_start_cst}–${sim.window_end_cst} CST met |15m Aggr OFI| ≥ ${sim.ofi_threshold.toLocaleString()}.`}
                </p>
              )}
            </div>
          </section>
        </>
      )}
    </div>
  );
}
