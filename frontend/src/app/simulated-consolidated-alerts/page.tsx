"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  BellRing,
  CheckCircle2,
  Clock,
  FastForward,
  Flag,
  Loader2,
  Lock,
  Pause,
  Play,
  RotateCcw,
  SkipBack,
  SkipForward,
  TrendingUp,
  XCircle,
} from "lucide-react";
import { TradingDatePicker, getLastTradingDayBefore } from "@/components/TradingDatePicker";
import { getTodayCstDate } from "@/lib/timezone";
import type {
  ConsolidatedHistoricalTrade,
  ConsolidatedSimResponse,
  ConsolidatedStrategyId,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type ReplaySpeed = "1x" | "5x" | "15x" | "60x";

const SPEED_INTERVAL_MS: Record<ReplaySpeed, number> = {
  "1x": 900,
  "5x": 200,
  "15x": 65,
  "60x": 20,
};

const REPLAY_SPEEDS: ReplaySpeed[] = ["1x", "5x", "15x", "60x"];

const STRATEGY_STYLE: Record<
  ConsolidatedStrategyId,
  { short: string; badge: string; dotColor: string }
> = {
  GAMMA_FLIP: {
    short: "Gamma-Flip",
    badge: "border-violet-500/40 bg-violet-500/15 text-violet-300",
    dotColor: "#a78bfa",
  },
  LIVE_ALERTS: {
    short: "Long OTM",
    badge: "border-sky-500/40 bg-sky-500/15 text-sky-300",
    dotColor: "#38bdf8",
  },
  IRON_CONDOR: {
    short: "Iron Condor",
    badge: "border-indigo-500/40 bg-indigo-500/15 text-indigo-300",
    dotColor: "#818cf8",
  },
  LONG_STRANGLE_ME: {
    short: "Strangle ME",
    badge: "border-purple-500/40 bg-purple-500/15 text-purple-300",
    dotColor: "#c084fc",
  },
  MIDDAY_BUTTERFLY: {
    short: "Midday Fly",
    badge: "border-cyan-500/40 bg-cyan-500/15 text-cyan-300",
    dotColor: "#22d3ee",
  },
  MIDDAY_DIAGONAL: {
    short: "Midday Diag",
    badge: "border-orange-500/40 bg-orange-500/15 text-orange-300",
    dotColor: "#fb923c",
  },
  BWB_DESK: {
    short: "BWB Desk",
    badge: "border-rose-500/40 bg-rose-500/15 text-rose-300",
    dotColor: "#fb7185",
  },
  NON_ME_STRANGLE: {
    short: "Strangle Non-ME",
    badge: "border-fuchsia-500/40 bg-fuchsia-500/15 text-fuchsia-300",
    dotColor: "#e879f9",
  },
  CALL_CONDOR_PIN: {
    short: "Call Condor",
    badge: "border-lime-500/40 bg-lime-500/15 text-lime-300",
    dotColor: "#a3e635",
  },
  CALENDAR_DESK: {
    short: "Calendar",
    badge: "border-cyan-500/40 bg-cyan-500/15 text-cyan-300",
    dotColor: "#22d3ee",
  },
  VERTICAL_DESK: {
    short: "Vertical Desk",
    badge: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
    dotColor: "#10b981",
  },
  OPENING_DIP_FADE: {
    short: "Opening Dip",
    badge: "border-emerald-400/45 bg-emerald-500/15 text-emerald-200",
    dotColor: "#34d399",
  },
  MID_MORNING_GEX: {
    short: "Mid-Morning GEX",
    badge: "border-cyan-400/45 bg-cyan-500/15 text-cyan-200",
    dotColor: "#22d3ee",
  },
  CONVEX_CALL_1DTE: {
    short: "1DTE Convex",
    badge: "border-sky-400/45 bg-sky-500/15 text-sky-200",
    dotColor: "#38bdf8",
  },
  GAP_UP_TRAP: {
    short: "Gap-Up Trap",
    badge: "border-rose-400/45 bg-rose-500/15 text-rose-200",
    dotColor: "#fb7185",
  },
  OVERNIGHT_FEAR_DIP: {
    short: "Overnight 1DTE",
    badge: "border-teal-400/45 bg-teal-500/15 text-teal-200",
    dotColor: "#2dd4bf",
  },
  OPENING_BELL_SCALP: {
    short: "08:30 Scalp",
    badge: "border-amber-400/45 bg-amber-500/15 text-amber-200",
    dotColor: "#fbbf24",
  },
  VWAP_THETA: {
    short: "VWAP Theta",
    badge: "border-indigo-400/45 bg-indigo-500/15 text-indigo-200",
    dotColor: "#818cf8",
  },
  WALL_BREAK: {
    short: "Wall-Break",
    badge: "border-amber-500/40 bg-amber-500/15 text-amber-300",
    dotColor: "#fbbf24",
  },
  CROWDED_FLOW: {
    short: "Crowded-Flow",
    badge: "border-teal-500/40 bg-teal-500/15 text-teal-300",
    dotColor: "#2dd4bf",
  },
  LAST_30_MINS: {
    short: "Last 30m",
    badge: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
    dotColor: "#34d399",
  },
  POST_MOC: {
    short: "Last 10m",
    badge: "border-fuchsia-500/40 bg-fuchsia-500/15 text-fuchsia-300",
    dotColor: "#e879f9",
  },
  LAST_5_MINS: {
    short: "Last 5m",
    badge: "border-orange-500/40 bg-orange-500/15 text-orange-300",
    dotColor: "#fb923c",
  },
};

function fmtSignedUsd(val: number): string {
  const abs = Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  });
  return `${val >= 0 ? "+" : "-"}$${abs}`;
}

function fmtRisk(val: number): string {
  return `$${Math.round(val).toLocaleString("en-US")}`;
}

export default function SimulatedConsolidatedAlertsPage() {
  const todayCst = useMemo(() => getTodayCstDate(), []);
  const [selectedDate, setSelectedDate] = useState<string>(() => getLastTradingDayBefore(todayCst));
  const [availableDates, setAvailableDates] = useState<string[]>([]);

  const [simData, setSimData] = useState<ConsolidatedSimResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [currentIdx, setCurrentIdx] = useState<number>(0);
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [speed, setSpeed] = useState<ReplaySpeed>("15x");
  const deepLinkedRef = useRef<boolean>(false);
  const userInteractedRef = useRef<boolean>(false);
  const abortRef = useRef<AbortController | null>(null);
  const requestSeqRef = useRef<number>(0);

  const handleDateChange = useCallback((nextDate: string) => {
    userInteractedRef.current = true;
    abortRef.current?.abort();
    requestSeqRef.current += 1;
    setSelectedDate(nextDate);
    setSimData(null);
    setError(null);
    setIsPlaying(false);
    setLoading(false);
    setCurrentIdx(0);
  }, []);

  const runSimulation = useCallback(
    async (overrideDate?: string, jumpToClose = false) => {
      const targetDate = overrideDate ?? selectedDate;
      userInteractedRef.current = true;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      const reqSeq = ++requestSeqRef.current;

      setIsPlaying(false);
      setSimData(null);
      setCurrentIdx(0);
      setLoading(true);
      setError(null);
      try {
        const res = await fetch(`${API_BASE}/api/consolidated-alerts/simulate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify({
            ticker: "SPX",
            date: targetDate,
            fetch_if_missing: true,
          }),
        });
        if (controller.signal.aborted || reqSeq !== requestSeqRef.current) return;
        if (!res.ok) {
          let detail = `Simulation HTTP ${res.status}`;
          try {
            const errJson = (await res.json()) as { detail?: string };
            if (errJson?.detail) detail = errJson.detail;
          } catch {
            // Keep HTTP status fallback
          }
          throw new Error(detail);
        }
        const json = (await res.json()) as ConsolidatedSimResponse;
        if (controller.signal.aborted || reqSeq !== requestSeqRef.current) return;
        if (json.date !== targetDate) {
          throw new Error(
            `Simulation date mismatch: requested ${targetDate} but received ${json.date}.`
          );
        }
        setSimData(json);
        if (json.available_dates?.length) {
          setAvailableDates(json.available_dates);
        }
        if (jumpToClose && json.bars.length > 0) {
          setCurrentIdx(json.bars.length - 1);
          setIsPlaying(false);
        } else {
          setCurrentIdx(0);
          setIsPlaying(json.bars.length > 1);
        }
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") return;
        if (reqSeq !== requestSeqRef.current) return;
        setError(err instanceof Error ? err.message : "Failed to run consolidated simulation.");
      } finally {
        if (reqSeq === requestSeqRef.current) {
          setLoading(false);
        }
      }
    },
    [selectedDate]
  );

  // Hydrate available dates + support ?date=YYYY-MM-DD deep-link from Historical Replay Day
  useEffect(() => {
    let active = true;
    const urlDate =
      typeof window !== "undefined"
        ? new URLSearchParams(window.location.search).get("date")
        : null;
    const validDeepDate = urlDate && /^\d{4}-\d{2}-\d{2}$/.test(urlDate) ? urlDate : null;

    if (validDeepDate && !deepLinkedRef.current) {
      deepLinkedRef.current = true;
      userInteractedRef.current = true;
      setSelectedDate(validDeepDate);
      void runSimulation(validDeepDate, false);
    }

    const loadDates = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/consolidated-alerts/simulate/dates?ticker=SPX`);
        if (!res.ok) return;
        const json = (await res.json()) as {
          available_dates?: string[];
          latest_date?: string | null;
        };
        if (!active) return;
        const dates = json.available_dates ?? [];
        setAvailableDates(dates);
        if (!validDeepDate && !userInteractedRef.current && json.latest_date) {
          setSelectedDate(json.latest_date);
        }
      } catch {
        // Non-fatal
      }
    };
    void loadDates();
    return () => {
      active = false;
      abortRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Hard invariant: never render simulation output whose date does not match selectedDate
  const activeSimData = useMemo(
    () => (simData && simData.date === selectedDate ? simData : null),
    [simData, selectedDate]
  );

  // Playback loop
  useEffect(() => {
    if (!isPlaying || !activeSimData || activeSimData.bars.length <= 1) return;
    const lastIdx = activeSimData.bars.length - 1;
    const timer = setInterval(() => {
      setCurrentIdx((prev) => {
        if (prev >= lastIdx) {
          setIsPlaying(false);
          return lastIdx;
        }
        const next = prev + 1;
        if (next >= lastIdx) setIsPlaying(false);
        return next;
      });
    }, SPEED_INTERVAL_MS[speed]);
    return () => clearInterval(timer);
  }, [isPlaying, speed, activeSimData]);

  const maxDate = useMemo(() => {
    if (availableDates.length > 0 && availableDates[0] > todayCst) {
      return availableDates[0];
    }
    return todayCst;
  }, [availableDates, todayCst]);

  const currentBar = useMemo(() => {
    if (!activeSimData || activeSimData.bars.length === 0) return null;
    const safeIdx = Math.max(0, Math.min(currentIdx, activeSimData.bars.length - 1));
    return activeSimData.bars[safeIdx] ?? null;
  }, [activeSimData, currentIdx]);

  const isAtClose =
    activeSimData != null &&
    activeSimData.bars.length > 0 &&
    currentIdx >= activeSimData.bars.length - 1;

  // Derive live OPEN / CLOSED alerts and running P&L at currentBar.mins_cst
  const replayState = useMemo(() => {
    if (!activeSimData || !currentBar) {
      return {
        fired: [] as Array<ConsolidatedHistoricalTrade & { liveStatus: "OPEN" | "CLOSED" }>,
        openCount: 0,
        closedCount: 0,
        realizedLim: 0,
        realizedNat: 0,
        openRisk: 0,
        wins: 0,
        losses: 0,
      };
    }
    const curMins = currentBar.mins_cst;
    const fired: Array<ConsolidatedHistoricalTrade & { liveStatus: "OPEN" | "CLOSED" }> = [];
    let openCount = 0;
    let closedCount = 0;
    let realizedLim = 0;
    let realizedNat = 0;
    let openRisk = 0;
    let wins = 0;
    let losses = 0;

    for (const a of activeSimData.alerts) {
      if (a.entry_mins_cst <= curMins) {
        const closed = isAtClose || a.exit_mins_cst <= curMins;
        fired.push({ ...a, liveStatus: closed ? "CLOSED" : "OPEN" });
        if (closed) {
          closedCount += 1;
          realizedLim += a.limit_pnl;
          realizedNat += a.natural_pnl;
          if (a.is_win) wins += 1;
          else losses += 1;
        } else {
          openCount += 1;
          openRisk += a.max_risk_contract;
        }
      }
    }

    return {
      fired: fired.reverse(), // newest trigger at top
      openCount,
      closedCount,
      realizedLim: Math.round(realizedLim * 100) / 100,
      realizedNat: Math.round(realizedNat * 100) / 100,
      openRisk: Math.round(openRisk * 100) / 100,
      wins,
      losses,
    };
  }, [activeSimData, currentBar, isAtClose]);

  const handleTogglePlay = () => {
    if (!activeSimData || activeSimData.bars.length <= 1) return;
    if (isPlaying) {
      setIsPlaying(false);
    } else {
      if (currentIdx >= activeSimData.bars.length - 1) setCurrentIdx(0);
      setIsPlaying(true);
    }
  };

  const handleStep = (delta: number) => {
    if (!activeSimData || activeSimData.bars.length === 0) return;
    setIsPlaying(false);
    setCurrentIdx((prev) => Math.max(0, Math.min(activeSimData.bars.length - 1, prev + delta)));
  };

  const handleJumpNextAlert = () => {
    if (!activeSimData || !currentBar || activeSimData.alerts.length === 0) return;
    setIsPlaying(false);
    const nextAlert = activeSimData.alerts.find((a) => a.entry_mins_cst > currentBar.mins_cst);
    if (!nextAlert) {
      setCurrentIdx(activeSimData.bars.length - 1);
      return;
    }
    const targetIdx = activeSimData.bars.findIndex((b) => b.mins_cst >= nextAlert.entry_mins_cst);
    setCurrentIdx(targetIdx >= 0 ? targetIdx : activeSimData.bars.length - 1);
  };

  const handleJumpFullDay = () => {
    if (!activeSimData || activeSimData.bars.length === 0) return;
    setIsPlaying(false);
    setCurrentIdx(activeSimData.bars.length - 1);
  };

  // Compact inline SVG intraday SPX chart up to currentIdx with alert markers
  const chartSvg = useMemo(() => {
    if (!activeSimData || activeSimData.bars.length < 2) return null;
    const W = 820;
    const H = 180;
    const padX = 36;
    const padY = 18;
    const spots = activeSimData.bars.map((b) => b.spot);
    const minS = Math.min(...spots) - 2;
    const maxS = Math.max(...spots) + 2;
    const spanS = Math.max(1, maxS - minS);
    const total = activeSimData.bars.length - 1;

    const xOf = (idx: number) => padX + (idx / Math.max(1, total)) * (W - padX * 2);
    const yOf = (px: number) => H - padY - ((px - minS) / spanS) * (H - padY * 2);

    const visibleBars = activeSimData.bars.slice(0, currentIdx + 1);
    const pathD = visibleBars
      .map((b, i) => `${i === 0 ? "M" : "L"}${xOf(i).toFixed(1)},${yOf(b.spot).toFixed(1)}`)
      .join(" ");

    const curMins = activeSimData.bars[currentIdx]?.mins_cst ?? 0;
    const markers = activeSimData.alerts
      .filter((a) => a.entry_mins_cst <= curMins)
      .map((a) => {
        const bIdx = activeSimData.bars.findIndex((b) => b.mins_cst >= a.entry_mins_cst);
        const safeIdx = bIdx >= 0 ? bIdx : currentIdx;
        return {
          id: a.id,
          x: xOf(safeIdx),
          y: yOf(activeSimData.bars[safeIdx]?.spot ?? a.spot_entry),
          color: STRATEGY_STYLE[a.strategy_id].dotColor,
          label: `${STRATEGY_STYLE[a.strategy_id].short} @ ${a.entry_time_cst}`,
        };
      });

    return {
      W,
      H,
      minS,
      maxS,
      pathD,
      markers,
      curX: xOf(currentIdx),
      curY: yOf(activeSimData.bars[currentIdx].spot),
    };
  }, [activeSimData, currentIdx]);

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <FastForward className="h-5 w-5 text-sky-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Simulated Consolidated Alerts — 08:30–15:00 CST All-Desk Replay
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Minute-by-minute chronological replay of every alert across all 10 live strategy desks
            (1:1 locked Live production rules · auto-fetches missing dates from ThetaData · zero
            emails).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/consolidated-alerts"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-500/50 hover:text-white transition-colors"
          >
            <BellRing className="h-3.5 w-3.5 text-emerald-400" />
            Consolidated Live Alerts
          </Link>
          <Link
            href="/historical-consolidated-alerts"
            className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
          >
            <TrendingUp className="h-3.5 w-3.5" />
            Historical Consolidated
          </Link>
        </div>
      </div>

      {/* Controls Bar */}
      <section className="rounded-lg border border-emerald-500/30 bg-[#0b111b] p-3.5 space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <span className="inline-flex items-center gap-1.5 rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-1 text-[10px] font-bold uppercase tracking-wider text-emerald-300">
            <Lock className="h-3 w-3" />
            All 10 Desks Locked (1:1 Live Rules)
          </span>

          <div className="flex items-center gap-1.5">
            <label
              htmlFor="sim-consolidated-date-picker"
              className="text-[10px] font-bold uppercase tracking-wider text-slate-400"
            >
              Trading Date
            </label>
            <TradingDatePicker
              id="sim-consolidated-date-picker"
              value={selectedDate}
              maxDate={maxDate}
              onChange={handleDateChange}
              disabled={loading}
            />
          </div>

          {availableDates.length > 0 && (
            <span className="font-mono-num text-[10px] text-slate-500">
              {availableDates.length} cached sessions (missing dates auto-fetch from ThetaData)
            </span>
          )}

          <div className="ml-auto flex items-center gap-2">
            <button
              type="button"
              disabled={loading}
              onClick={() => void runSimulation(selectedDate, false)}
              className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/50 bg-emerald-500/20 px-4 py-1.5 text-xs font-bold tracking-wide text-emerald-200 hover:bg-emerald-500/30 disabled:opacity-50 transition-colors"
            >
              {loading ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  Loading / Fetching...
                </>
              ) : (
                <>
                  <Play className="h-3.5 w-3.5 fill-current" />
                  Run Simulation
                </>
              )}
            </button>
          </div>
        </div>

        {/* Playback Transport Bar */}
        {activeSimData && currentBar && (
          <div className="flex flex-wrap items-center gap-2 border-t border-slate-800/80 pt-2.5">
            <button
              type="button"
              onClick={handleTogglePlay}
              className="inline-flex items-center gap-1 rounded border border-sky-500/45 bg-sky-500/15 px-2.5 py-1 text-xs font-bold text-sky-200 hover:bg-sky-500/25"
            >
              {isPlaying ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
              {isPlaying ? "Pause" : "Play"}
            </button>
            <button
              type="button"
              aria-label="Step back 1 minute"
              onClick={() => handleStep(-1)}
              className="rounded border border-slate-700 bg-[#070b11] p-1 text-slate-300 hover:text-white"
            >
              <SkipBack className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              aria-label="Step forward 1 minute"
              onClick={() => handleStep(1)}
              className="rounded border border-slate-700 bg-[#070b11] p-1 text-slate-300 hover:text-white"
            >
              <SkipForward className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => {
                setIsPlaying(false);
                setCurrentIdx(0);
              }}
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#070b11] px-2 py-1 text-[11px] font-semibold text-slate-300 hover:text-white"
            >
              <RotateCcw className="h-3 w-3" />
              08:30
            </button>

            <div className="flex rounded border border-slate-800 bg-[#070b11] p-0.5">
              {REPLAY_SPEEDS.map((sp) => (
                <button
                  key={sp}
                  type="button"
                  onClick={() => setSpeed(sp)}
                  className={`rounded px-2 py-0.5 font-mono-num text-[11px] font-semibold ${
                    speed === sp ? "bg-sky-500/25 text-sky-200" : "text-slate-400 hover:text-white"
                  }`}
                >
                  {sp}
                </button>
              ))}
            </div>

            <button
              type="button"
              onClick={handleJumpNextAlert}
              className="inline-flex items-center gap-1 rounded border border-amber-500/45 bg-amber-500/15 px-2.5 py-1 text-[11px] font-bold text-amber-200 hover:bg-amber-500/25"
            >
              <FastForward className="h-3 w-3" />
              Jump to Next Alert
            </button>

            <button
              type="button"
              onClick={handleJumpFullDay}
              className="inline-flex items-center gap-1 rounded border border-emerald-500/45 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-bold text-emerald-200 hover:bg-emerald-500/25"
            >
              <Flag className="h-3 w-3" />
              Full Day (15:00 Close)
            </button>

            <input
              type="range"
              aria-label="Replay timeline scrubber"
              min={0}
              max={Math.max(0, activeSimData.bars.length - 1)}
              value={currentIdx}
              onChange={(e) => {
                setIsPlaying(false);
                setCurrentIdx(Number(e.target.value));
              }}
              className="flex-1 min-w-[140px] accent-sky-400"
            />
            <span className="font-mono-num text-xs font-bold text-white">
              {currentBar.time_cst}
            </span>
          </div>
        )}
      </section>

      {error && (
        <div className="rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}

      {!activeSimData && !loading && !error && (
        <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-8 text-center text-xs text-slate-400">
          Selected date: <strong className="font-mono-num text-white">{selectedDate}</strong> — click{" "}
          <strong className="text-emerald-300">Run Simulation</strong> to replay every alert that
          would have fired across all 10 desks.
        </div>
      )}

      {activeSimData && currentBar && (
        <>
          {/* Live Replay Telemetry Strip */}
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6 font-mono-num">
            <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
              <div className="text-[10px] text-slate-500 uppercase">Clock / Spot</div>
              <div className="mt-0.5 text-sm font-bold text-white">
                {currentBar.spot.toFixed(2)}
              </div>
              <div className="text-[10px] text-sky-300">{currentBar.time_cst}</div>
            </div>
            <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
              <div className="text-[10px] text-slate-500 uppercase">VIX1D / VIX</div>
              <div
                className={`mt-0.5 text-sm font-bold ${
                  currentBar.vix1d < currentBar.vix ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {currentBar.vix1d.toFixed(1)} / {currentBar.vix.toFixed(1)}
              </div>
              <div className="text-[10px] text-slate-400">
                {currentBar.vix1d < currentBar.vix ? "Contango" : "Backwardation"}
              </div>
            </div>
            <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
              <div className="text-[10px] text-slate-500 uppercase">Alerts Fired</div>
              <div className="mt-0.5 text-sm font-bold text-white">
                {replayState.fired.length} / {activeSimData.total_alerts}
              </div>
              <div className="text-[10px] text-slate-400">
                {replayState.openCount} open · {replayState.closedCount} settled
              </div>
            </div>
            <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
              <div className="text-[10px] text-slate-500 uppercase">Realized Lim P&amp;L</div>
              <div
                className={`mt-0.5 text-sm font-bold ${
                  replayState.realizedLim >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {fmtSignedUsd(replayState.realizedLim)}
              </div>
              <div className="text-[10px] text-slate-400">
                {replayState.wins}W / {replayState.losses}L
              </div>
            </div>
            <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
              <div className="text-[10px] text-slate-500 uppercase">Realized Nat P&amp;L</div>
              <div
                className={`mt-0.5 text-sm font-bold ${
                  replayState.realizedNat >= 0 ? "text-sky-300" : "text-rose-400"
                }`}
              >
                {fmtSignedUsd(replayState.realizedNat)}
              </div>
              <div className="text-[10px] text-slate-400">
                Full Day: {fmtSignedUsd(activeSimData.total_natural_pnl)}
              </div>
            </div>
            <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
              <div className="text-[10px] text-slate-500 uppercase">Open / Peak Risk</div>
              <div className="mt-0.5 text-sm font-bold text-amber-300">
                {fmtRisk(replayState.openRisk)}
              </div>
              <div className="text-[10px] text-slate-400">
                Peak {fmtRisk(activeSimData.peak_concurrent_risk)} ({activeSimData.peak_concurrent_positions}x)
              </div>
            </div>
          </div>

          {/* Intraday SPX Price Chart with Alert Trigger Dots */}
          {chartSvg && (
            <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3">
              <div className="flex items-center justify-between text-[11px] font-bold uppercase tracking-wider text-slate-400 mb-1.5">
                <span>SPX Intraday Replay ({activeSimData.date} · 08:30–15:00 CST)</span>
                <span className="font-mono-num text-[10px] text-slate-500">
                  Colored dots mark exact strategy alert triggers
                </span>
              </div>
              <svg
                role="img"
                aria-label="Simulated Consolidated Alerts Intraday SPX Chart"
                viewBox={`0 0 ${chartSvg.W} ${chartSvg.H}`}
                className="w-full h-44 bg-[#070b11] rounded border border-slate-800/80"
              >
                <path d={chartSvg.pathD} fill="none" stroke="#38bdf8" strokeWidth="2" />
                {chartSvg.markers.map((m) => (
                  <g key={m.id}>
                    <circle cx={m.x} cy={m.y} r="5" fill={m.color} stroke="#070b11" strokeWidth="1.5">
                      <title>{m.label}</title>
                    </circle>
                  </g>
                ))}
                <circle
                  cx={chartSvg.curX}
                  cy={chartSvg.curY}
                  r="4"
                  fill="#ffffff"
                  stroke="#38bdf8"
                  strokeWidth="2"
                />
              </svg>
            </section>
          )}

          {/* 10-Desk Day Summary Matrix */}
          <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3 space-y-2">
            <div className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
              All 10 Desks — Session Summary ({activeSimData.date})
            </div>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-5 font-mono-num">
              {activeSimData.desk_summaries.map((d) => (
                <div
                  key={d.strategy_id}
                  className={`rounded border p-2 ${
                    d.fired_count > 0
                      ? d.limit_pnl >= 0
                        ? "border-emerald-500/35 bg-emerald-500/8"
                        : "border-rose-500/35 bg-rose-500/8"
                      : "border-slate-800 bg-[#070b11]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="text-[10px] font-bold text-slate-200 truncate">
                      {STRATEGY_STYLE[d.strategy_id].short}
                    </span>
                    <span className="text-[9px] text-slate-500">{d.window_cst.split(" ")[0]}</span>
                  </div>
                  <div className="mt-1 flex items-baseline justify-between">
                    <span className="text-[10px] text-slate-400">
                      {d.fired_count > 0 ? `${d.fired_count} fired` : "Stand down"}
                    </span>
                    {d.fired_count > 0 && (
                      <span
                        className={`text-xs font-bold ${
                          d.limit_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {fmtSignedUsd(d.limit_pnl)}
                      </span>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </section>

          {/* Live Chronological Alert Feed */}
          <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-2.5">
            <div className="flex items-center justify-between">
              <h2 className="text-xs font-bold uppercase tracking-wider text-slate-200">
                Simulated Consolidated Alert Feed (As of {currentBar.time_cst})
              </h2>
              <span className="font-mono-num text-[11px] text-slate-400">
                {replayState.fired.length} alert{replayState.fired.length === 1 ? "" : "s"} fired so
                far
              </span>
            </div>

            {replayState.fired.length === 0 ? (
              <div className="rounded border border-slate-800 bg-[#070b11] p-6 text-center text-xs text-slate-500">
                {activeSimData.total_alerts === 0
                  ? `No strategy desks triggered on ${activeSimData.date} under locked Live production rules.`
                  : "No alerts have fired yet at this timestamp — press Play or click Jump to Next Alert."}
              </div>
            ) : (
              <div className="space-y-2">
                {replayState.fired.map((a) => {
                  const st = STRATEGY_STYLE[a.strategy_id];
                  const isClosed = a.liveStatus === "CLOSED";
                  return (
                    <div
                      key={a.id}
                      className="rounded-md border border-slate-800 bg-[#070b11] p-3 flex flex-wrap items-center justify-between gap-3 font-mono-num text-xs"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        {isClosed ? (
                          a.is_win ? (
                            <CheckCircle2 className="h-4 w-4 text-emerald-400 shrink-0" />
                          ) : (
                            <XCircle className="h-4 w-4 text-rose-400 shrink-0" />
                          )
                        ) : (
                          <Clock className="h-4 w-4 text-amber-400 shrink-0 animate-pulse" />
                        )}
                        <span className={`rounded border px-2 py-0.5 text-[10px] font-bold ${st.badge}`}>
                          {a.strategy_label}
                        </span>
                        <span className="font-bold text-white">{a.contract}</span>
                        <span className="text-[11px] text-slate-400">
                          {a.entry_time_cst}
                          {isClosed ? ` → ${a.exit_time_cst}` : " • OPEN"}
                        </span>
                        {a.detail_note && (
                          <span className="text-[10px] text-slate-500">({a.detail_note})</span>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-3">
                        <span className="text-[11px] text-slate-400">
                          Risk {fmtRisk(a.max_risk_contract)}
                        </span>
                        {isClosed ? (
                          <>
                            <span className="rounded border border-slate-700 bg-slate-800/80 px-1.5 py-0.5 text-[10px] text-slate-300">
                              {a.exit_reason.replace(/_/g, " ")}
                            </span>
                            <span
                              className={`text-sm font-bold ${
                                a.limit_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                              }`}
                            >
                              {fmtSignedUsd(a.limit_pnl)}
                            </span>
                          </>
                        ) : (
                          <span className="rounded border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[10px] font-bold text-amber-200">
                            OPEN POSITION
                          </span>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
