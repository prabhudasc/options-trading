"use client";

import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  Clock,
  FastForward,
  LineChart,
  Loader2,
  Lock,
  Pause,
  Play,
  RotateCcw,
  SkipBack,
  SkipForward,
  Unlock,
} from "lucide-react";
import { TradingDatePicker } from "@/components/TradingDatePicker";
import type {
  Last10mSideMode,
  Last5mDquoteFilter,
  Last5mSimFrame,
  Last5mSimResponse,
  Last5mTripleConflictMode,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type ReplaySpeed = "1x" | "5x" | "15x" | "60x";
const SPEED_MS: Record<ReplaySpeed, number> = { "1x": 900, "5x": 250, "15x": 90, "60x": 35 };

function fmtUsd(v: number): string {
  return `${v >= 0 ? "+" : "-"}$${Math.abs(v).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
}

function fmtStrike(v: number): string {
  return Number.isInteger(v) ? String(v) : v.toFixed(1);
}

function SimSpotChart({
  frames,
  currentIdx,
  entryIdx,
}: {
  frames: Last5mSimFrame[];
  currentIdx: number;
  entryIdx: number | null;
}) {
  const visible = frames.slice(0, currentIdx + 1);
  if (visible.length === 0) return null;

  const width = 680;
  const height = 210;
  const padL = 56;
  const padR = 16;
  const padT = 16;
  const padB = 26;
  const innerW = width - padL - padR;
  const innerH = height - padT - padB;

  const curPos = frames[currentIdx]?.position;
  const base1454 = frames[currentIdx]?.spot_1454;
  const allVals = visible.map((f) => f.spot);
  if (base1454 != null) allVals.push(base1454);
  if (curPos) {
    allVals.push(curPos.short_strike, curPos.breakeven);
  }
  const minP = Math.min(...allVals) - 2;
  const maxP = Math.max(...allVals) + 2;
  const xAt = (i: number) => padL + (i / Math.max(1, frames.length - 1)) * innerW;
  const yAt = (p: number) => padT + ((maxP - p) / Math.max(0.5, maxP - minP)) * innerH;

  const path = visible.map((f, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(f.spot).toFixed(1)}`).join(" ");

  return (
    <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-[11px]">
        <span className="font-bold uppercase tracking-wider text-white">
          SPX 14:45–15:00 CST Replay (14:54 Anchor · 14:55 d-Quote · 14:56 Trigger)
        </span>
        <div className="flex items-center gap-3 text-[10px] text-slate-400">
          <span className="text-sky-300">— SPX Spot</span>
          {base1454 != null && <span className="text-amber-300">--- 14:54 Anchor ({base1454.toFixed(1)})</span>}
          {curPos && (
            <span className="text-orange-300">
              --- Short {fmtStrike(curPos.short_strike)}
              {curPos.right}
            </span>
          )}
        </div>
      </div>

      <svg viewBox={`0 0 ${width} ${height}`} className="w-full h-52 overflow-visible">
        {base1454 != null && (
          <line
            x1={padL}
            x2={width - padR}
            y1={yAt(base1454)}
            y2={yAt(base1454)}
            stroke="#f59e0b"
            strokeDasharray="4 3"
            strokeOpacity="0.65"
          />
        )}
        {curPos && (
          <>
            <line
              x1={padL}
              x2={width - padR}
              y1={yAt(curPos.short_strike)}
              y2={yAt(curPos.short_strike)}
              stroke="#fb923c"
              strokeDasharray="4 3"
              strokeWidth="1.3"
            />
            <text
              x={padL - 5}
              y={yAt(curPos.short_strike) + 3}
              textAnchor="end"
              fill="#fdba74"
              fontSize="9"
              fontFamily="monospace"
            >
              {fmtStrike(curPos.short_strike)}
            </text>
          </>
        )}

        <path d={path} fill="none" stroke="#38bdf8" strokeWidth="2.2" />

        {entryIdx != null && entryIdx <= currentIdx && (
          <circle
            cx={xAt(entryIdx)}
            cy={yAt(frames[entryIdx].spot)}
            r="4.5"
            fill="#fb923c"
            stroke="#060a10"
            strokeWidth="1.5"
          />
        )}

        <circle
          cx={xAt(currentIdx)}
          cy={yAt(frames[currentIdx].spot)}
          r="4"
          fill="#38bdf8"
          stroke="#ffffff"
          strokeWidth="1.2"
        />

        {frames.map((f, i) =>
          i === 0 || i === frames.length - 1 || i % 3 === 0 ? (
            <text
              key={f.time_epoch}
              x={xAt(i)}
              y={height - 6}
              textAnchor="middle"
              fill="#64748b"
              fontSize="8.5"
              fontFamily="monospace"
            >
              {f.time_cst.replace(" CST", "")}
            </text>
          ) : null
        )}
      </svg>
    </div>
  );
}

function SimulatedLast5MinsInner() {
  const searchParams = useSearchParams();
  const initialDateParam = searchParams.get("date") || "";

  const [availableDates, setAvailableDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>(initialDateParam);
  const [researchMode, setResearchMode] = useState(false);

  const [wingWidth, setWingWidth] = useState<number>(10);
  const [otmCushion, setOtmCushion] = useState<number>(5);
  const [bar55Thresh, setBar55Thresh] = useState<number>(2.0);
  const [minCredit, setMinCredit] = useState<number>(0.20);
  const [dquoteFilter, setDquoteFilter] = useState<Last5mDquoteFilter>("ALL");
  const [sideMode, setSideMode] = useState<Last10mSideMode>("BOTH");
  const [tripleConflictMode, setTripleConflictMode] = useState<Last5mTripleConflictMode>("STEP_OUT_10PT");
  const [skipMonthEnd, setSkipMonthEnd] = useState<boolean>(false);
  const [requireContango, setRequireContango] = useState<boolean>(false);

  const [sim, setSim] = useState<Last5mSimResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [frameIdx, setFrameIdx] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<ReplaySpeed>("5x");

  useEffect(() => {
    void (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/last5m/simulate/dates?ticker=SPX`);
        if (!res.ok) return;
        const json = (await res.json()) as { available_dates: string[]; latest_date: string | null };
        setAvailableDates(json.available_dates || []);
        if (!initialDateParam && json.latest_date) {
          setSelectedDate(json.latest_date);
        }
      } catch {
        // ignore
      }
    })();
  }, [initialDateParam]);

  const runSim = useCallback(
    async (opts?: { fetchIfMissing?: boolean; autoPlay?: boolean }) => {
      if (!selectedDate) return;
      const shouldFetch = opts?.fetchIfMissing ?? true;
      setLoading(true);
      setError(null);
      setPlaying(false);
      try {
        const res = await fetch(`${API_BASE}/api/last5m/simulate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ticker: "SPX",
            date: selectedDate,
            wing_width: researchMode ? wingWidth : 10,
            otm_cushion_pts: researchMode ? otmCushion : 5,
            bar55_threshold_pts: researchMode ? bar55Thresh : 2.0,
            min_credit_limit: researchMode ? minCredit : 0.20,
            dquote_filter: researchMode ? dquoteFilter : "ALL",
            side_mode: researchMode ? sideMode : "BOTH",
            triple_conflict_mode: researchMode ? tripleConflictMode : "STEP_OUT_10PT",
            skip_month_end: researchMode ? skipMonthEnd : false,
            require_contango: researchMode ? requireContango : false,
            fetch_if_missing: shouldFetch,
          }),
        });
        if (!res.ok) {
          let detail = `HTTP ${res.status}`;
          try {
            const errJson = (await res.json()) as { detail?: string };
            if (errJson?.detail) detail = errJson.detail;
          } catch {
            const txt = await res.text();
            if (txt) detail = `HTTP ${res.status}: ${txt}`;
          }
          throw new Error(detail);
        }
        const json = (await res.json()) as Last5mSimResponse;
        setSim(json);
        setAvailableDates((prev) =>
          prev.includes(selectedDate) ? prev : [...prev, selectedDate].sort().reverse()
        );
        if (opts?.autoPlay) {
          setFrameIdx(0);
          setPlaying(json.total_frames > 1);
        } else {
          setFrameIdx(
            json.entry_frame_index != null
              ? json.entry_frame_index
              : Math.max(0, json.total_frames - 1)
          );
        }
      } catch (err) {
        setSim(null);
        setError(err instanceof Error ? err.message : "Failed to load Last 5 Mins replay");
      } finally {
        setLoading(false);
      }
    },
    [selectedDate, researchMode, wingWidth, otmCushion, bar55Thresh, minCredit, dquoteFilter, sideMode, tripleConflictMode, skipMonthEnd, requireContango]
  );

  useEffect(() => {
    void runSim({ fetchIfMissing: true, autoPlay: false });
  }, [runSim]);

  const handlePlayClick = useCallback(() => {
    if (loading || !selectedDate) return;
    if (!sim || sim.date !== selectedDate) {
      void runSim({ fetchIfMissing: true, autoPlay: true });
      return;
    }
    if (frameIdx >= sim.total_frames - 1) {
      setFrameIdx(0);
      setPlaying(true);
      return;
    }
    setPlaying((p) => !p);
  }, [loading, selectedDate, sim, frameIdx, runSim]);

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
    }, SPEED_MS[speed]);
    return () => window.clearInterval(timer);
  }, [playing, sim, speed]);

  const currentFrame = useMemo(() => (sim && sim.frames[frameIdx]) || null, [sim, frameIdx]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <FastForward className="h-5 w-5 text-sky-400" />
            <h1 className="text-base font-bold uppercase tracking-wider text-white">
              Simulated Last 5 Mins — 14:45–15:00 CST d-Quote Replay
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Replays real 1-minute SPX bars &amp; 0DTE option chains across the 14:54 anchor, 14:55 NYSE d-Quote bar, 14:56 credit spread fill, live mark-to-market, and 15:00 CST cash settlement.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Link
            href="/last-5-mins"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-orange-300 hover:border-orange-500/40"
          >
            <Clock className="h-3.5 w-3.5" />
            Live
          </Link>
          <Link
            href="/historical-last-5-mins"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-amber-300 hover:border-amber-500/40"
          >
            <LineChart className="h-3.5 w-3.5" />
            Historical
          </Link>
        </div>
      </div>

      {/* Controls Bar */}
      <section className="rounded-lg border border-slate-800 bg-[#0b111b] p-3 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <TradingDatePicker
              value={selectedDate || availableDates[0] || "2026-12-08"}
              maxDate={availableDates[0] || "2026-12-31"}
              onChange={(d) => setSelectedDate(d)}
            />
            <button
              type="button"
              onClick={() => setResearchMode((v) => !v)}
              className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1.5 text-[11px] font-semibold ${
                researchMode
                  ? "border-amber-500/45 bg-amber-500/15 text-amber-200"
                  : "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
              }`}
            >
              {researchMode ? <Unlock className="h-3.5 w-3.5" /> : <Lock className="h-3.5 w-3.5" />}
              {researchMode ? "Research Mode (Unlocked)" : "Live Parity Lock (10w +5pt / +10pt TC)"}
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => {
                setPlaying(false);
                setFrameIdx(0);
              }}
              className="rounded border border-slate-700 bg-[#060a10] p-1.5 text-slate-300 hover:text-white"
              title="Reset to 14:45 CST"
            >
              <RotateCcw className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setFrameIdx((v) => Math.max(0, v - 1))}
              className="rounded border border-slate-700 bg-[#060a10] p-1.5 text-slate-300 hover:text-white"
            >
              <SkipBack className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={handlePlayClick}
              disabled={loading || !selectedDate}
              className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/15 px-3 py-1.5 text-xs font-semibold text-sky-200 disabled:opacity-50"
            >
              {playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
              {playing ? "Pause" : "Play"}
            </button>
            <button
              type="button"
              onClick={() => setFrameIdx((v) => Math.min((sim?.total_frames || 1) - 1, v + 1))}
              className="rounded border border-slate-700 bg-[#060a10] p-1.5 text-slate-300 hover:text-white"
            >
              <SkipForward className="h-3.5 w-3.5" />
            </button>
            {(["1x", "5x", "15x", "60x"] as ReplaySpeed[]).map((sp) => (
              <button
                key={sp}
                type="button"
                onClick={() => setSpeed(sp)}
                className={`rounded border px-2 py-1 text-[10px] font-bold ${
                  speed === sp
                    ? "border-sky-500/45 bg-sky-500/20 text-sky-200"
                    : "border-slate-800 bg-[#060a10] text-slate-400"
                }`}
              >
                {sp}
              </button>
            ))}
          </div>
        </div>

        {researchMode && (
          <div className="flex flex-wrap items-center gap-3 border-t border-slate-800 pt-2.5 text-xs">
            <label className="flex items-center gap-1.5 text-slate-400">
              Width:
              <select
                value={wingWidth}
                onChange={(e) => setWingWidth(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={5}>5-Wide</option>
                <option value={10}>10-Wide</option>
                <option value={15}>15-Wide</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              Cushion:
              <select
                value={otmCushion}
                onChange={(e) => setOtmCushion(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={5}>+5pt OTM (Default)</option>
                <option value={0}>OTM0 (floor5/ceil5)</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              |14:55| ≥:
              <select
                value={bar55Thresh}
                onChange={(e) => setBar55Thresh(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={1.5}>±1.5 pts</option>
                <option value={2.0}>±2.0 pts (Default)</option>
                <option value={2.5}>±2.5 pts</option>
                <option value={3.0}>±3.0 pts</option>
                <option value={4.0}>±4.0 pts</option>
                <option value={5.0}>±5.0 pts</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              Min Cr:
              <select
                value={minCredit}
                onChange={(e) => setMinCredit(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={0.15}>$0.15</option>
                <option value={0.20}>$0.20</option>
                <option value={0.35}>$0.35</option>
                <option value={0.50}>$0.50</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              Type:
              <select
                value={dquoteFilter}
                onChange={(e) => setDquoteFilter(e.target.value as Last5mDquoteFilter)}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value="ALL">All Types</option>
                <option value="ACCEL">ACCEL Only</option>
                <option value="REVERSAL">REVERSAL Only</option>
                <option value="FRESH">FRESH Only</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              Side:
              <select
                value={sideMode}
                onChange={(e) => setSideMode(e.target.value as Last10mSideMode)}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value="BOTH">Both</option>
                <option value="BULL_PUT_ONLY">Bull Put Only</option>
                <option value="BEAR_CALL_ONLY">Bear Call Only</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              Triple-Conflict:
              <select
                value={tripleConflictMode}
                onChange={(e) => setTripleConflictMode(e.target.value as Last5mTripleConflictMode)}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value="STEP_OUT_10PT">Auto +10pt OTM (Option A)</option>
                <option value="SKIP">Skip (Stand Down)</option>
                <option value="OFF">Off (Baseline)</option>
              </select>
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300">
              <input type="checkbox" checked={skipMonthEnd} onChange={(e) => setSkipMonthEnd(e.target.checked)} />
              Skip Month-End
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300">
              <input type="checkbox" checked={requireContango} onChange={(e) => setRequireContango(e.target.checked)} />
              Contango Only
            </label>
          </div>
        )}
      </section>

      {error && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          {error}
        </div>
      )}

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-lg border border-slate-800 bg-[#0b111b] p-8 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-orange-400" /> Loading 14:45–15:00 CST replay…
        </div>
      )}

      {!loading && sim && currentFrame && (
        <>
          <div className="flex items-center gap-3 rounded-lg border border-slate-800 bg-[#0b111b] px-3 py-2 text-xs">
            <span className="font-mono-num font-bold text-orange-300 w-20">{currentFrame.time_cst}</span>
            <input
              type="range"
              min={0}
              max={Math.max(0, sim.total_frames - 1)}
              value={frameIdx}
              onChange={(e) => {
                setPlaying(false);
                setFrameIdx(Number(e.target.value));
              }}
              className="flex-1 accent-orange-400"
            />
            <span className="font-mono-num text-slate-400">
              Bar {frameIdx + 1}/{sim.total_frames}
            </span>
          </div>

          <section className="grid grid-cols-2 gap-2.5 md:grid-cols-5">
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">SPX Spot</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-white">{currentFrame.spot.toFixed(2)}</div>
              <div className="text-[10px] text-slate-400">Settle {sim.final_settle_spot?.toFixed(2) ?? "—"}</div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">14:55 d-Quote</div>
              <div
                className={`mt-1 font-mono-num text-lg font-bold ${
                  currentFrame.live_bar55_pts == null
                    ? "text-slate-400"
                    : currentFrame.live_bar55_pts > 0
                      ? "text-emerald-300"
                      : "text-rose-300"
                }`}
              >
                {currentFrame.live_bar55_pts != null
                  ? `${currentFrame.live_bar55_pts >= 0 ? "+" : ""}${currentFrame.live_bar55_pts.toFixed(2)}p`
                  : "—"}
              </div>
              <div className="text-[10px] text-slate-400">Type: {currentFrame.dquote_type ?? "—"}</div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">14:49 → 14:54 MOC</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-slate-200">
                {sim.moc_pre_pts != null ? `${sim.moc_pre_pts >= 0 ? "+" : ""}${sim.moc_pre_pts.toFixed(2)}p` : "—"}
              </div>
              <div className="text-[10px] text-slate-400">
                14:54: {currentFrame.spot_1454?.toFixed(1) ?? "—"}
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Status</div>
              <div className="mt-1 font-mono-num text-sm font-bold text-orange-300">
                {sim.triggered ? (sim.direction === "BULL_PUT_SPREAD" ? "BULL PUT" : "BEAR CALL") : "NO TRADE"}
              </div>
              <div className="text-[10px] text-slate-400 truncate">{currentFrame.headline}</div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Settled P&amp;L</div>
              <div
                className={`mt-1 font-mono-num text-lg font-bold ${
                  sim.final_limit_pnl == null
                    ? "text-slate-400"
                    : sim.final_limit_pnl >= 0
                      ? "text-emerald-300"
                      : "text-rose-300"
                }`}
              >
                {sim.final_limit_pnl != null ? fmtUsd(sim.final_limit_pnl) : "—"}
              </div>
              <div className="text-[10px] text-slate-400">
                {sim.final_natural_pnl != null ? `Nat ${fmtUsd(sim.final_natural_pnl)}` : "Stand down"}
              </div>
            </div>
          </section>

          <SimSpotChart frames={sim.frames} currentIdx={frameIdx} entryIdx={sim.entry_frame_index} />

          {currentFrame.position && (
            <section className="rounded-lg border border-orange-500/40 bg-[#0b111b] p-3.5 space-y-2.5 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded border border-orange-500/45 bg-orange-500/15 px-2 py-0.5 text-[10px] font-bold uppercase text-orange-200">
                    {currentFrame.position.status} · {currentFrame.position.dquote_type}
                  </span>
                  {currentFrame.position.stepped_out_10pt && (
                    <span className="rounded border border-amber-500/45 bg-amber-500/15 px-2 py-0.5 text-[10px] font-bold uppercase text-amber-300">
                      +10pt TC Guard
                    </span>
                  )}
                  <span className="font-bold text-white">
                    {currentFrame.position.direction.replace("_", " ")} {fmtStrike(currentFrame.position.short_strike)}/
                    {fmtStrike(currentFrame.position.long_strike)}
                    {currentFrame.position.right} ({Math.round(currentFrame.position.wing_width)}-Wide)
                  </span>
                </div>
                <span
                  className={`font-mono-num text-sm font-bold ${
                    currentFrame.position.unrealized_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                  }`}
                >
                  MTM {fmtUsd(currentFrame.position.unrealized_pnl)} ({currentFrame.position.unrealized_pnl_pct_of_max.toFixed(0)}%)
                </span>
              </div>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
                <div className="rounded border border-slate-800 bg-[#060a10] p-2">
                  <div className="text-[9px] uppercase text-slate-500">Entry Credit</div>
                  <div className="font-mono-num font-bold text-white">
                    ${currentFrame.position.credit_limit.toFixed(2)} Lim (Nat ${currentFrame.position.credit_natural.toFixed(2)})
                  </div>
                </div>
                <div className="rounded border border-slate-800 bg-[#060a10] p-2">
                  <div className="text-[9px] uppercase text-slate-500">Current Mark</div>
                  <div className="font-mono-num font-bold text-sky-300">
                    ${currentFrame.position.current_mark_debit.toFixed(2)}
                  </div>
                </div>
                <div className="rounded border border-slate-800 bg-[#060a10] p-2">
                  <div className="text-[9px] uppercase text-slate-500">Dist to Short</div>
                  <div
                    className={`font-mono-num font-bold ${
                      currentFrame.position.dist_to_short_pts >= 0 ? "text-emerald-300" : "text-rose-300"
                    }`}
                  >
                    {currentFrame.position.dist_to_short_pts >= 0 ? "+" : ""}
                    {currentFrame.position.dist_to_short_pts.toFixed(2)} pts
                  </div>
                </div>
                <div className="rounded border border-slate-800 bg-[#060a10] p-2">
                  <div className="text-[9px] uppercase text-slate-500">Peak / Trough</div>
                  <div className="font-mono-num font-bold text-slate-200">
                    {fmtUsd(currentFrame.position.peak_unrealized_pnl)} / {fmtUsd(currentFrame.position.trough_unrealized_pnl)}
                  </div>
                </div>
                <div className="rounded border border-slate-800 bg-[#060a10] p-2">
                  <div className="text-[9px] uppercase text-slate-500">Max Risk</div>
                  <div className="font-mono-num font-bold text-slate-200">
                    ${currentFrame.position.max_risk_contract.toFixed(0)}
                  </div>
                </div>
              </div>
              <code className="block rounded border border-slate-800 bg-[#060a10] px-2.5 py-1.5 font-mono-num text-[11px] text-slate-300">
                {currentFrame.position.order_ticket_text}
              </code>
            </section>
          )}
        </>
      )}
    </div>
  );
}

export default function SimulatedLast5MinsPage() {
  return (
    <Suspense
      fallback={
        <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-6 text-xs text-slate-400">
          Loading Simulated Last 5 Mins…
        </div>
      }
    >
      <SimulatedLast5MinsInner />
    </Suspense>
  );
}
