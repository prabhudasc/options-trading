"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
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
  Trophy,
  XCircle,
} from "lucide-react";
import { TradingDatePicker, getLastTradingDayBefore } from "@/components/TradingDatePicker";
import { getTodayCstDate } from "@/lib/timezone";
import {
  CHALLENGE_PROFILES,
  isProfileHistoricalTrade,
  type ChallengeProfileId,
} from "@/lib/challengeProfiles";
import type {
  ConsolidatedHistoricalTrade,
  ConsolidatedSimResponse,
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

export function ChallengeSimulatedView({ profileId }: { profileId: ChallengeProfileId }) {
  const profile = CHALLENGE_PROFILES[profileId];
  const isEmerald = profile.accentTone === "emerald";

  const todayCst = useMemo(() => getTodayCstDate(), []);
  const [selectedDate, setSelectedDate] = useState<string>(() => getLastTradingDayBefore(todayCst));
  const [availableDates, setAvailableDates] = useState<string[]>([]);

  const [simData, setSimData] = useState<ConsolidatedSimResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [currentIdx, setCurrentIdx] = useState<number>(0);
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [speed, setSpeed] = useState<ReplaySpeed>("15x");

  const [maxConcurrent, setMaxConcurrent] = useState<number>(profile.maxConcurrent);
  const [maxDeployedUsd, setMaxDeployedUsd] = useState<number>(profile.maxDeployedUsd);

  const deepLinkedRef = useRef<boolean>(false);
  const userInteractedRef = useRef<boolean>(false);
  const abortRef = useRef<AbortController | null>(null);
  const requestSeqRef = useRef<number>(0);

  useEffect(() => {
    try {
      const mc = window.localStorage.getItem(profile.storageKeys.maxConcurrent);
      if (mc) {
        const parsed = Number(mc);
        if (Number.isFinite(parsed) && parsed >= 1) setMaxConcurrent(Math.round(parsed));
      }
      const md = window.localStorage.getItem(profile.storageKeys.maxDeployed);
      if (md) {
        const parsed = Number(md);
        if (Number.isFinite(parsed) && parsed >= 500) setMaxDeployedUsd(Math.round(parsed));
      }
    } catch {
      // Ignore storage errors
    }
  }, [profile]);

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
            strategies: profile.rankedStrategies,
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
        setError(err instanceof Error ? err.message : `Failed to run ${profile.name} simulation.`);
      } finally {
        if (reqSeq === requestSeqRef.current) {
          setLoading(false);
        }
      }
    },
    [selectedDate, profile]
  );

  // Hydrate available dates + support ?date=YYYY-MM-DD deep-link from Historical view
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

  const activeSimData = useMemo(
    () => (simData && simData.date === selectedDate ? simData : null),
    [simData, selectedDate]
  );

  const rankDayAlerts = useMemo(
    () => (activeSimData?.alerts ?? []).filter((tr) => isProfileHistoricalTrade(profile, tr)),
    [activeSimData, profile]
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

    for (const a of rankDayAlerts) {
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
      fired: fired.reverse(),
      openCount,
      closedCount,
      realizedLim: Math.round(realizedLim * 100) / 100,
      realizedNat: Math.round(realizedNat * 100) / 100,
      openRisk: Math.round(openRisk * 100) / 100,
      wins,
      losses,
    };
  }, [activeSimData, currentBar, isAtClose, rankDayAlerts]);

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
    if (!activeSimData || !currentBar || rankDayAlerts.length === 0) return;
    setIsPlaying(false);
    const nextAlert = rankDayAlerts.find((a) => a.entry_mins_cst > currentBar.mins_cst);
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

  const chartSvg = useMemo(() => {
    if (!activeSimData || activeSimData.bars.length < 2) return null;
    const W = 820;
    const H = 185;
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
    const markers = rankDayAlerts
      .filter((a) => a.entry_mins_cst <= curMins)
      .map((a) => {
        const bIdx = activeSimData.bars.findIndex((b) => b.mins_cst >= a.entry_mins_cst);
        const safeIdx = bIdx >= 0 ? bIdx : currentIdx;
        const meta = profile.deskMeta[a.strategy_id] ?? null;
        return {
          id: a.id,
          x: xOf(safeIdx),
          y: yOf(activeSimData.bars[safeIdx]?.spot ?? a.spot_entry),
          color: meta?.dotColor ?? "#fbbf24",
          rank: meta?.rank ?? 0,
          label: `#${meta?.rank ?? "?"} ${meta?.shortLabel ?? a.strategy_label} @ ${a.entry_time_cst}`,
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
  }, [activeSimData, currentIdx, rankDayAlerts, profile]);

  const simEquityNat = profile.startingCapital + replayState.realizedNat;
  const overCapNow =
    replayState.openRisk > maxDeployedUsd || replayState.openCount > maxConcurrent;

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <FastForward className={`h-5 w-5 ${isEmerald ? "text-emerald-400" : "text-amber-400"}`} />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Simulated {profile.name} — 08:30–15:00 CST Top-5 Replay
            </h1>
            <span
              className={`rounded border px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider ${
                isEmerald
                  ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-200"
                  : "border-amber-500/45 bg-amber-500/15 text-amber-200"
              }`}
            >
              Rank #1–#5 Only
            </span>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">{profile.subtitleSimulated}</p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href={profile.routes.live}
            className={`inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:text-white transition-colors ${
              isEmerald ? "hover:border-emerald-500/50" : "hover:border-amber-500/50"
            }`}
          >
            <Trophy className={`h-3.5 w-3.5 ${isEmerald ? "text-emerald-400" : "text-amber-400"}`} />
            Live {profile.name}
          </Link>
          <Link
            href={profile.routes.historical}
            className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-semibold transition-colors ${
              isEmerald
                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20"
                : "border-amber-500/40 bg-amber-500/10 text-amber-200 hover:bg-amber-500/20"
            }`}
          >
            <TrendingUp className="h-3.5 w-3.5" />
            Historical {profile.name}
          </Link>
        </div>
      </div>

      {/* Controls Bar */}
      <section
        className={`rounded-lg border bg-[#0b111b] p-3.5 space-y-3 ${
          isEmerald ? "border-emerald-500/30" : "border-amber-500/30"
        }`}
      >
        <div className="flex flex-wrap items-center gap-3">
          <span
            className={`inline-flex items-center gap-1.5 rounded border px-2 py-1 text-[10px] font-bold uppercase tracking-wider ${
              isEmerald
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-200"
                : "border-amber-500/40 bg-amber-500/15 text-amber-200"
            }`}
          >
            <Lock className="h-3 w-3" />
            Top 5 Desks Locked (1:1 Live Rules)
          </span>

          <div className="flex items-center gap-1.5">
            <span className="text-xs font-semibold text-slate-400">Session Date:</span>
            <TradingDatePicker
              value={selectedDate}
              onChange={handleDateChange}
              maxDate={maxDate}
            />
          </div>

          <button
            type="button"
            disabled={loading}
            onClick={() => void runSimulation(selectedDate, false)}
            className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-bold disabled:opacity-50 transition-colors ${
              isEmerald
                ? "border-emerald-500/50 bg-emerald-500/20 text-emerald-100 hover:bg-emerald-500/30"
                : "border-amber-500/50 bg-amber-500/20 text-amber-100 hover:bg-amber-500/30"
            }`}
          >
            {loading ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Play className="h-3.5 w-3.5" />
            )}
            {loading ? "Simulating..." : "Run Replay"}
          </button>

          <button
            type="button"
            disabled={loading}
            onClick={() => void runSimulation(selectedDate, true)}
            className={`inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#060a10] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:text-white disabled:opacity-50 transition-colors ${
              isEmerald ? "hover:border-emerald-500/40" : "hover:border-amber-500/40"
            }`}
          >
            <Flag className="h-3.5 w-3.5 text-emerald-400" />
            Jump to Close
          </button>
        </div>

        {/* Playback Transport */}
        {activeSimData && activeSimData.bars.length > 0 && (
          <div className="flex flex-wrap items-center gap-2 border-t border-slate-800/80 pt-3">
            <button
              type="button"
              onClick={handleTogglePlay}
              className="inline-flex items-center gap-1 rounded border border-emerald-500/45 bg-emerald-500/15 px-2.5 py-1 text-xs font-bold text-emerald-200 hover:bg-emerald-500/25"
            >
              {isPlaying ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
              {isPlaying ? "Pause" : "Play"}
            </button>
            <button
              type="button"
              onClick={() => handleStep(-1)}
              className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-xs text-slate-300 hover:text-white"
              title="Back 1 min"
            >
              <SkipBack className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => handleStep(1)}
              className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-xs text-slate-300 hover:text-white"
              title="Forward 1 min"
            >
              <SkipForward className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={handleJumpNextAlert}
              className={`inline-flex items-center gap-1 rounded border px-2.5 py-1 text-xs font-semibold ${
                isEmerald
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20"
                  : "border-amber-500/40 bg-amber-500/10 text-amber-200 hover:bg-amber-500/20"
              }`}
            >
              <FastForward className="h-3 w-3" />
              Next Alert
            </button>
            <button
              type="button"
              onClick={handleJumpFullDay}
              className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-xs text-slate-300 hover:text-white"
            >
              Close
            </button>
            <button
              type="button"
              onClick={() => {
                setIsPlaying(false);
                setCurrentIdx(0);
              }}
              className="rounded border border-slate-700 bg-[#060a10] px-2 py-1 text-xs text-slate-300 hover:text-white"
              title="Reset to 08:30 CST"
            >
              <RotateCcw className="h-3.5 w-3.5" />
            </button>

            <div className="ml-2 flex items-center gap-1">
              {REPLAY_SPEEDS.map((sp) => (
                <button
                  key={sp}
                  type="button"
                  onClick={() => setSpeed(sp)}
                  className={`rounded border px-1.5 py-0.5 font-mono-num text-[11px] font-bold ${
                    speed === sp
                      ? isEmerald
                        ? "border-emerald-500/50 bg-emerald-500/20 text-emerald-200"
                        : "border-amber-500/50 bg-amber-500/20 text-amber-200"
                      : "border-slate-800 bg-[#060a10] text-slate-400 hover:text-white"
                  }`}
                >
                  {sp}
                </button>
              ))}
            </div>

            <div className="flex-1 min-w-[180px] flex items-center gap-2 ml-2">
              <input
                type="range"
                min={0}
                max={Math.max(0, activeSimData.bars.length - 1)}
                value={currentIdx}
                onChange={(e) => {
                  setIsPlaying(false);
                  setCurrentIdx(Number(e.target.value));
                }}
                className={`w-full cursor-pointer ${
                  isEmerald ? "accent-emerald-400" : "accent-amber-400"
                }`}
              />
              <span className="font-mono-num text-xs font-bold text-white whitespace-nowrap">
                {currentBar?.time_cst ?? "08:30"} CST
              </span>
            </div>
          </div>
        )}
      </section>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
          {error}
        </div>
      )}

      {!activeSimData && !loading && !error && (
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-8 text-center space-y-2">
          <Trophy
            className={`mx-auto h-7 w-7 ${isEmerald ? "text-emerald-500/50" : "text-amber-500/50"}`}
          />
          <p className="text-sm font-semibold text-slate-200">
            Select a trading session and click Run Replay
          </p>
          <p className="text-xs text-slate-400">
            Replays every {profile.name} Rank 1–5 alert chronologically across 08:30–15:00 CST while
            tracking your simulated {fmtRisk(profile.startingCapital)} buying power &amp; concurrent
            exposure cap.
          </p>
        </div>
      )}

      {activeSimData && currentBar && (
        <>
          {/* Live Simulated Exposure & Running Equity Strip */}
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">Replay Clock</div>
              <div className="mt-1 font-mono-num text-sm font-bold text-white flex items-center gap-1.5">
                <Clock className={`h-3.5 w-3.5 ${isEmerald ? "text-emerald-400" : "text-amber-400"}`} />
                {currentBar.time_cst} CST
              </div>
              <div className="text-[10px] text-slate-400 font-mono-num">
                SPX {currentBar.spot.toFixed(2)} · VIX {currentBar.vix.toFixed(2)}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                Sim {profile.capitalShort} Balance (Nat)
              </div>
              <div
                className={`mt-1 font-mono-num text-sm font-bold ${
                  simEquityNat >= profile.startingCapital ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {fmtRisk(simEquityNat)}
              </div>
              <div className="text-[10px] text-slate-400 font-mono-num">
                Day Nat: {fmtSignedUsd(replayState.realizedNat)}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                Day Limit P&amp;L
              </div>
              <div
                className={`mt-1 font-mono-num text-sm font-bold ${
                  replayState.realizedLim >= 0 ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {fmtSignedUsd(replayState.realizedLim)}
              </div>
              <div className="text-[10px] text-slate-400">
                {replayState.wins}W / {replayState.losses}L settled
              </div>
            </div>

            <div
              className={`rounded-lg border p-3 ${
                overCapNow
                  ? "border-rose-500/60 bg-rose-950/20"
                  : "border-slate-800 bg-[#0b111b]"
              }`}
            >
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                Open Risk Now
              </div>
              <div
                className={`mt-1 font-mono-num text-sm font-bold ${
                  overCapNow ? "text-rose-300" : "text-amber-300"
                }`}
              >
                {fmtRisk(replayState.openRisk)}
              </div>
              <div className="text-[10px] text-slate-400">
                Cap {fmtRisk(maxDeployedUsd)} ({replayState.openCount}/{maxConcurrent} open)
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                Top-5 Alerts Fired
              </div>
              <div className="mt-1 font-mono-num text-sm font-bold text-white">
                {replayState.fired.length} / {rankDayAlerts.length}
              </div>
              <div className="text-[10px] text-slate-400">
                {replayState.openCount} open · {replayState.closedCount} closed
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">
                Full-Day Total (Nat)
              </div>
              <div
                className={`mt-1 font-mono-num text-sm font-bold ${
                  rankDayAlerts.reduce((s, a) => s + a.natural_pnl, 0) >= 0
                    ? "text-emerald-300"
                    : "text-rose-300"
                }`}
              >
                {fmtSignedUsd(rankDayAlerts.reduce((s, a) => s + a.natural_pnl, 0))}
              </div>
              <div className="text-[10px] text-slate-400 font-mono-num">
                Lim: {fmtSignedUsd(rankDayAlerts.reduce((s, a) => s + a.limit_pnl, 0))}
              </div>
            </div>
          </div>

          {overCapNow && (
            <div className="flex items-center gap-2 rounded-lg border border-rose-500/50 bg-rose-500/15 px-3.5 py-2 text-xs text-rose-200">
              <AlertTriangle className="h-4 w-4 shrink-0 text-rose-400" />
              <span>
                <strong>Guardrail Alert at {currentBar.time_cst} CST:</strong> Simulated open risk (
                {fmtRisk(replayState.openRisk)}) or open positions ({replayState.openCount}) exceeded
                the {profile.name} cap ({fmtRisk(maxDeployedUsd)} / {maxConcurrent} concurrent).
              </span>
            </div>
          )}

          {/* Intraday SPX Path with Rank #1-#5 Dots */}
          {chartSvg && (
            <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5">
              <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
                <span className="text-xs font-bold uppercase tracking-wider text-slate-300">
                  SPX Intraday Path ({activeSimData.date}) — Rank 1–5 Entry Markers
                </span>
                <div className="flex flex-wrap items-center gap-3 text-[10px]">
                  {profile.rankedStrategies.map((sid) => {
                    const meta = profile.deskMeta[sid];
                    return (
                      <span key={sid} className="inline-flex items-center gap-1 text-slate-400">
                        <span
                          className="inline-block h-2 w-2 rounded-full"
                          style={{ backgroundColor: meta.dotColor }}
                        />
                        #{meta.rank} {meta.shortLabel}
                      </span>
                    );
                  })}
                </div>
              </div>

              <svg
                viewBox={`0 0 ${chartSvg.W} ${chartSvg.H}`}
                className="w-full h-44 rounded bg-[#060a10] border border-slate-800/70"
              >
                <path d={chartSvg.pathD} fill="none" stroke="#38bdf8" strokeWidth="1.8" />
                {chartSvg.markers.map((m) => (
                  <g key={m.id}>
                    <circle
                      cx={m.x}
                      cy={m.y}
                      r="6"
                      fill={m.color}
                      stroke="#060a10"
                      strokeWidth="1.5"
                    >
                      <title>{m.label}</title>
                    </circle>
                    <text
                      x={m.x}
                      y={m.y + 3}
                      textAnchor="middle"
                      fontSize="8"
                      fontWeight="bold"
                      fill="#060a10"
                    >
                      {m.rank}
                    </text>
                  </g>
                ))}
                <circle
                  cx={chartSvg.curX}
                  cy={chartSvg.curY}
                  r="3.5"
                  fill="#ffffff"
                  stroke="#38bdf8"
                  strokeWidth="1.5"
                />
              </svg>
            </section>
          )}

          {/* 5-Desk Day Breakdown Strip */}
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-5">
            {profile.chronoStrategies.map((sid) => {
              const meta = profile.deskMeta[sid];
              const dAlerts = rankDayAlerts.filter((a) => a.strategy_id === sid);
              const dNat = dAlerts.reduce((s, a) => s + a.natural_pnl, 0);
              const dWins = dAlerts.filter((a) => a.is_win).length;
              return (
                <div
                  key={sid}
                  className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3 text-xs"
                >
                  <div className="flex items-center justify-between gap-1">
                    <span
                      className={`rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase ${meta.rankBadgeCls}`}
                    >
                      Rank #{meta.rank}
                    </span>
                    <span className="font-mono-num text-[10px] text-slate-400">
                      {meta.windowCst}
                    </span>
                  </div>
                  <div className="mt-1.5 font-bold text-white">{meta.shortLabel}</div>
                  <div className="mt-1 flex items-center justify-between text-[11px]">
                    <span className="text-slate-400">
                      {dAlerts.length} trade{dAlerts.length === 1 ? "" : "s"} ({dWins}W)
                    </span>
                    <span
                      className={`font-mono-num font-bold ${
                        dAlerts.length === 0
                          ? "text-slate-500"
                          : dNat >= 0
                          ? "text-emerald-300"
                          : "text-rose-300"
                      }`}
                    >
                      {dAlerts.length === 0 ? "—" : `${fmtSignedUsd(dNat)} Nat`}
                    </span>
                  </div>
                </div>
              );
            })}
          </div>

          {/* Chronological Fired Rank 1-5 Alert Feed */}
          <section className="space-y-2.5">
            <h2 className="text-xs font-bold uppercase tracking-wider text-slate-300">
              Chronological Rank 1–5 Alerts Up To {currentBar.time_cst} CST ({replayState.fired.length})
            </h2>

            {replayState.fired.length === 0 ? (
              <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-6 text-center text-xs text-slate-400">
                No Rank 1–5 alerts fired by {currentBar.time_cst} CST.
                {rankDayAlerts.length > 0
                  ? ` Press Play or Next Alert (${rankDayAlerts.length} alert${
                      rankDayAlerts.length === 1 ? "" : "s"
                    } later in this session).`
                  : " Zero Rank 1–5 setups passed gates on this session."}
              </div>
            ) : (
              <div className="space-y-2">
                {replayState.fired.map((tr) => {
                  const meta = profile.deskMeta[tr.strategy_id] ?? null;
                  return (
                    <div
                      key={tr.id}
                      className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5 flex flex-wrap items-center justify-between gap-3"
                    >
                      <div className="space-y-1 min-w-[260px] flex-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          {meta && (
                            <>
                              <span
                                className={`rounded border px-1.5 py-0.5 text-[10px] font-extrabold uppercase ${meta.rankBadgeCls}`}
                              >
                                Rank #{meta.rank}
                              </span>
                              <span
                                className={`rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase ${meta.badgeCls}`}
                              >
                                {meta.shortLabel}
                              </span>
                            </>
                          )}
                          <span
                            className={`rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase ${
                              tr.liveStatus === "OPEN"
                                ? "border-amber-500/45 bg-amber-500/15 text-amber-200 animate-pulse"
                                : "border-slate-700 bg-slate-800 text-slate-300"
                            }`}
                          >
                            {tr.liveStatus}
                          </span>
                          <span className="font-mono-num text-[11px] text-slate-400">
                            {tr.entry_time_cst} → {tr.exit_time_cst} CST
                          </span>
                        </div>

                        <div className="text-xs font-bold text-white">{tr.contract}</div>
                        <div className="text-[11px] text-slate-400">
                          Risk {fmtRisk(tr.max_risk_contract)} · Exit: {tr.exit_reason} ·{" "}
                          {tr.detail_note}
                        </div>
                      </div>

                      <div className="flex items-center gap-4 text-right font-mono-num text-xs">
                        {tr.liveStatus === "CLOSED" ? (
                          <>
                            <div>
                              <div className="text-[10px] uppercase text-slate-500">Natural P&amp;L</div>
                              <div
                                className={`font-bold flex items-center justify-end gap-1 ${
                                  tr.natural_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                                }`}
                              >
                                {tr.is_win ? (
                                  <CheckCircle2 className="h-3.5 w-3.5" />
                                ) : (
                                  <XCircle className="h-3.5 w-3.5" />
                                )}
                                {fmtSignedUsd(tr.natural_pnl)}
                              </div>
                            </div>
                            <div>
                              <div className="text-[10px] uppercase text-slate-500">Limit P&amp;L</div>
                              <div
                                className={`font-semibold ${
                                  tr.limit_pnl >= 0 ? "text-emerald-400/90" : "text-rose-400/90"
                                }`}
                              >
                                {fmtSignedUsd(tr.limit_pnl)}
                              </div>
                            </div>
                          </>
                        ) : (
                          <div className="text-[11px] text-amber-300 font-semibold">
                            Position Open · Risk {fmtRisk(tr.max_risk_contract)}
                          </div>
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
