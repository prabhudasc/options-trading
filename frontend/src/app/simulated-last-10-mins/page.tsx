"use client";

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  FastForward,
  Flame,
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
import type { Last10mSideMode, Last10mSimFrame, Last10mSimResponse } from "@/types/market";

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
  frames: Last10mSimFrame[];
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
  const base1449 = frames[currentIdx]?.spot_1449;
  const allVals = visible.map((f) => f.spot);
  if (base1449 != null) allVals.push(base1449);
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
          SPX 14:40–15:00 CST Replay (14:49 Base · 14:51 Trigger · Short Strike)
        </span>
        <div className="flex items-center gap-3 text-[10px] text-slate-400">
          <span className="text-sky-300">— SPX Spot</span>
          {base1449 != null && <span className="text-amber-300">--- 14:49 Base ({base1449.toFixed(1)})</span>}
          {curPos && (
            <span className="text-fuchsia-300">
              --- Short {fmtStrike(curPos.short_strike)}
              {curPos.right}
            </span>
          )}
        </div>
      </div>

      <svg viewBox={`0 0 ${width} ${height}`} className="w-full h-52 overflow-visible">
        {base1449 != null && (
          <line
            x1={padL}
            x2={width - padR}
            y1={yAt(base1449)}
            y2={yAt(base1449)}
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
              stroke="#e879f9"
              strokeDasharray="4 3"
              strokeWidth="1.3"
            />
            <text
              x={padL - 5}
              y={yAt(curPos.short_strike) + 3}
              textAnchor="end"
              fill="#f0abfc"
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
            fill="#e879f9"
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
          i === 0 || i === frames.length - 1 || i % 4 === 0 ? (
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

function SimulatedLast10MinsInner() {
  const searchParams = useSearchParams();
  const initialDateParam = searchParams.get("date") || "";

  const [availableDates, setAvailableDates] = useState<string[]>([]);
  const [datesLoaded, setDatesLoaded] = useState(false);
  const [selectedDate, setSelectedDate] = useState<string>(initialDateParam);
  const [researchMode, setResearchMode] = useState(false);

  const todayCst = useMemo(
    () => new Intl.DateTimeFormat("en-CA", { timeZone: "America/Chicago" }).format(new Date()),
    []
  );
  const maxDate = useMemo(() => {
    if (availableDates.length > 0 && availableDates[0] > todayCst) return availableDates[0];
    return todayCst;
  }, [availableDates, todayCst]);

  const [wingWidth, setWingWidth] = useState<number>(10);
  const [shockThresh, setShockThresh] = useState<number>(3.5);
  const [otmCushion, setOtmCushion] = useState<number>(0);
  const [skipMonthEnd, setSkipMonthEnd] = useState<boolean>(true);
  const [requireContango, setRequireContango] = useState<boolean>(true);
  const [requireCounterDay, setRequireCounterDay] = useState<boolean>(true);
  const [minMocBar, setMinMocBar] = useState<number>(1.5);
  const [sideMode, setSideMode] = useState<Last10mSideMode>("BEAR_CALL_ONLY");

  const [sim, setSim] = useState<Last10mSimResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [fetchingTheta, setFetchingTheta] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [frameIdx, setFrameIdx] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<ReplaySpeed>("5x");

  useEffect(() => {
    void (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/last10m/simulate/dates?ticker=SPX`);
        if (!res.ok) return;
        const json = (await res.json()) as { available_dates: string[]; latest_date: string | null };
        setAvailableDates(json.available_dates || []);
        if (!initialDateParam && json.latest_date) {
          setSelectedDate(json.latest_date);
        }
      } catch {
        // ignore
      } finally {
        setDatesLoaded(true);
      }
    })();
  }, [initialDateParam]);

  const isUncachedDate = Boolean(selectedDate) && datesLoaded && !availableDates.includes(selectedDate);

  const simKey = useMemo(
    () =>
      JSON.stringify([
        selectedDate,
        researchMode,
        wingWidth,
        shockThresh,
        otmCushion,
        skipMonthEnd,
        requireContango,
        requireCounterDay,
        minMocBar,
        sideMode,
      ]),
    [
      selectedDate,
      researchMode,
      wingWidth,
      shockThresh,
      otmCushion,
      skipMonthEnd,
      requireContango,
      requireCounterDay,
      minMocBar,
      sideMode,
    ]
  );
  const loadedKeyRef = useRef<string | null>(null);

  const runSim = useCallback(
    async (opts?: { fetchIfMissing?: boolean; autoPlay?: boolean }) => {
      if (!selectedDate) return;
      const shouldFetch = Boolean(opts?.fetchIfMissing);
      setLoading(true);
      setFetchingTheta(shouldFetch);
      setError(null);
      setPlaying(false);
      try {
        const res = await fetch(`${API_BASE}/api/last10m/simulate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ticker: "SPX",
            date: selectedDate,
            wing_width: researchMode ? wingWidth : 10,
            shock_threshold_pts: researchMode ? shockThresh : 3.5,
            otm_cushion_pts: researchMode ? otmCushion : 0,
            skip_month_end: researchMode ? skipMonthEnd : true,
            require_contango: researchMode ? requireContango : true,
            require_counter_day_trend: researchMode ? requireCounterDay : true,
            min_moc_bar_pts: researchMode ? minMocBar : 1.5,
            side_mode: researchMode ? sideMode : "BEAR_CALL_ONLY",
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
        const json = (await res.json()) as Last10mSimResponse;
        loadedKeyRef.current = simKey;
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
        setError(err instanceof Error ? err.message : "Failed to load Last 10 Mins replay");
      } finally {
        setLoading(false);
        setFetchingTheta(false);
      }
    },
    [
      selectedDate,
      researchMode,
      wingWidth,
      shockThresh,
      otmCushion,
      skipMonthEnd,
      requireContango,
      requireCounterDay,
      minMocBar,
      sideMode,
      simKey,
    ]
  );

  useEffect(() => {
    if (!selectedDate || !datesLoaded) return;
    if (!availableDates.includes(selectedDate)) {
      loadedKeyRef.current = null;
      setSim(null);
      setError(null);
      setPlaying(false);
      setFrameIdx(0);
      return;
    }
    if (loadedKeyRef.current === simKey) return;
    void runSim({ fetchIfMissing: false, autoPlay: false });
  }, [selectedDate, datesLoaded, availableDates, simKey, runSim]);

  const handlePlayClick = useCallback(() => {
    if (loading || !selectedDate) return;
    if (isUncachedDate || !sim || sim.date !== selectedDate) {
      void runSim({ fetchIfMissing: true, autoPlay: true });
      return;
    }
    if (frameIdx >= sim.total_frames - 1) {
      setFrameIdx(0);
      setPlaying(true);
      return;
    }
    setPlaying((p) => !p);
  }, [loading, selectedDate, isUncachedDate, sim, frameIdx, runSim]);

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
              Simulated Last 10 Mins — 14:40–15:00 CST Post-MOC Replay
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Replays real 1-minute SPX bars &amp; 0DTE option chains across the 14:49 baseline lock, 14:51 NYSE MOC shock, live mark-to-market, and 15:00 CST settlement.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Link
            href="/last-10-mins"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-fuchsia-300 hover:border-fuchsia-500/40"
          >
            <Flame className="h-3.5 w-3.5" />
            Live
          </Link>
          <Link
            href="/historical-last-10-mins"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-amber-300 hover:border-amber-500/40"
          >
            <LineChart className="h-3.5 w-3.5" />
            History
          </Link>
        </div>
      </div>

      {/* Controls Bar (Live Parity Lock vs Research Mode) */}
      <section className="rounded-lg border border-slate-800 bg-[#0b111b] p-3 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <TradingDatePicker
              value={selectedDate || availableDates[0] || todayCst}
              maxDate={maxDate}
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
              {researchMode ? "Research Mode (Unlocked)" : "Live Parity Lock (Option A+)"}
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
              title="Reset to 14:40 CST"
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
              disabled={loading || !selectedDate}
              onClick={handlePlayClick}
              className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/15 px-3 py-1.5 text-xs font-semibold text-sky-200 disabled:opacity-60"
            >
              {fetchingTheta ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : playing ? (
                <Pause className="h-3.5 w-3.5" />
              ) : (
                <Play className="h-3.5 w-3.5" />
              )}
              {fetchingTheta ? "Fetching…" : playing ? "Pause" : "Play"}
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
              Shock ≥:
              <select
                value={shockThresh}
                onChange={(e) => setShockThresh(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={2.5}>±2.5 pts</option>
                <option value={3.5}>±3.5 pts</option>
                <option value={5.0}>±5.0 pts</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              Cushion:
              <select
                value={otmCushion}
                onChange={(e) => setOtmCushion(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={0}>ATM (0pt)</option>
                <option value={5}>Conservative (+5pt OTM)</option>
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
            <label className="inline-flex items-center gap-1.5 text-slate-300">
              <input
                type="checkbox"
                checked={skipMonthEnd}
                onChange={(e) => setSkipMonthEnd(e.target.checked)}
              />
              Skip Month-End
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300">
              <input
                type="checkbox"
                checked={requireContango}
                onChange={(e) => setRequireContango(e.target.checked)}
              />
              VIX1D &lt; VIX Contango
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300">
              <input
                type="checkbox"
                checked={requireCounterDay}
                onChange={(e) => setRequireCounterDay(e.target.checked)}
              />
              Counter-Day Surprise
            </label>
            <label className="flex items-center gap-1.5 text-slate-400">
              14:50 Bar ≥:
              <select
                value={minMocBar}
                onChange={(e) => setMinMocBar(Number(e.target.value))}
                className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-slate-100"
              >
                <option value={0}>Off (0p)</option>
                <option value={1.5}>1.5 pts (Option A+)</option>
                <option value={2.0}>2.0 pts</option>
              </select>
            </label>
          </div>
        )}
      </section>

      {error && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">{error}</div>
      )}

      {!loading && !error && isUncachedDate && !sim && (
        <div className="rounded-lg border border-sky-500/35 bg-sky-500/10 px-4 py-3 text-xs text-sky-200">
          No local cache for <span className="font-mono-num font-bold text-white">{selectedDate}</span> — click{" "}
          <strong className="text-white">Play</strong> to fetch 1-minute SPX &amp; 0DTE option chains from ThetaData,
          save to local cache, and start replay from 14:40 CST.
        </div>
      )}

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-lg border border-slate-800 bg-[#0b111b] p-8 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-sky-400" />{" "}
          {fetchingTheta
            ? `Fetching 1-minute SPX & 0DTE option chains from ThetaData for ${selectedDate}…`
            : "Loading 14:40–15:00 CST replay…"}
        </div>
      )}

      {!loading && sim && currentFrame && (
        <>
          {/* Scrubber */}
          <div className="rounded-lg border border-slate-800 bg-[#0b111b] px-3.5 py-2.5 flex items-center gap-3">
            <span className="font-mono-num text-xs font-bold text-white w-20">{currentFrame.time_cst}</span>
            <input
              type="range"
              min={0}
              max={Math.max(0, sim.total_frames - 1)}
              value={frameIdx}
              onChange={(e) => {
                setPlaying(false);
                setFrameIdx(Number(e.target.value));
              }}
              className="flex-1 accent-fuchsia-500"
            />
            <span className="font-mono-num text-[11px] text-slate-400">
              {frameIdx + 1}/{sim.total_frames}
            </span>
          </div>

          {/* Live Frame Summary */}
          <section className="grid grid-cols-2 gap-2.5 md:grid-cols-5">
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">SPX Spot</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-white">{currentFrame.spot.toFixed(2)}</div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">14:49 Base</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-amber-300">
                {currentFrame.spot_1449 != null ? currentFrame.spot_1449.toFixed(2) : "—"}
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Live Shock</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-fuchsia-300">
                {currentFrame.live_shock_pts != null
                  ? `${currentFrame.live_shock_pts >= 0 ? "+" : ""}${currentFrame.live_shock_pts.toFixed(2)} pts`
                  : "—"}
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">VIX1D / VIX</div>
              <div
                className={`mt-1 font-mono-num text-lg font-bold ${
                  currentFrame.is_contango ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {currentFrame.vix1d.toFixed(1)} / {currentFrame.vix.toFixed(1)}
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">Position P&amp;L</div>
              <div
                className={`mt-1 font-mono-num text-lg font-bold ${
                  !currentFrame.position
                    ? "text-slate-400"
                    : currentFrame.position.unrealized_pnl >= 0
                      ? "text-emerald-300"
                      : "text-rose-300"
                }`}
              >
                {currentFrame.position ? fmtUsd(currentFrame.position.unrealized_pnl) : "No Trade"}
              </div>
            </div>
          </section>

          <SimSpotChart frames={sim.frames} currentIdx={frameIdx} entryIdx={sim.entry_frame_index} />

          {currentFrame.position && (
            <section className="rounded-lg border border-fuchsia-500/40 bg-[#0b111b] p-3.5 space-y-2 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-bold text-white">
                  {currentFrame.position.status === "SETTLED" ? "SETTLED" : "OPEN"} ·{" "}
                  {currentFrame.position.direction.replace(/_/g, " ")}{" "}
                  {fmtStrike(currentFrame.position.short_strike)}/{fmtStrike(currentFrame.position.long_strike)}
                  {currentFrame.position.right} ({Math.round(currentFrame.position.wing_width)}-Wide)
                </span>
                <span className="font-mono-num text-slate-300">
                  Entry ${currentFrame.position.credit_limit.toFixed(2)} Lim · Mark $
                  {currentFrame.position.current_mark_debit.toFixed(2)} · 3.0× SL $
                  {currentFrame.position.catastrophe_sl_debit.toFixed(2)}
                </span>
              </div>
              <code className="block rounded border border-slate-800 bg-[#060a10] px-3 py-2 font-mono-num text-[11px] text-slate-300">
                {currentFrame.position.order_ticket_text}
              </code>
            </section>
          )}
        </>
      )}
    </div>
  );
}

export default function SimulatedLast10MinsPage() {
  return (
    <Suspense
      fallback={
        <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-8 text-center text-xs text-slate-400">
          Loading Simulated Last 10 Mins…
        </div>
      }
    >
      <SimulatedLast10MinsInner />
    </Suspense>
  );
}
