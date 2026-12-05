"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  Crosshair,
  FastForward,
  Flag,
  Info,
  Loader2,
  Pause,
  Play,
  RotateCcw,
  ShieldCheck,
  SkipBack,
  SkipForward,
  Target,
  TrendingUp,
  XCircle,
} from "lucide-react";
import { BUTTERFLY_WING_WIDTHS } from "@/components/MiddayButterflyControlsBar";
import { SimulatedButterflyChart } from "@/components/SimulatedButterflyChart";
import { TradingDatePicker, getLastTradingDayBefore } from "@/components/TradingDatePicker";
import { getTodayCstDate } from "@/lib/timezone";
import type {
  Last30mGateStatus,
  MiddayButterflyCandidate,
  MiddayButterflySimResponse,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

const SIM_ENTRY_OPTIONS: { value: string; label: string }[] = [
  { value: "12:00", label: "12:00 PM CST" },
  { value: "12:15", label: "12:15 PM CST" },
];

const SIM_START_OPTIONS: { value: string; label: string }[] = [
  { value: "11:30", label: "11:30 CST" },
  { value: "08:30", label: "08:30 CST (Full Day)" },
];

type ReplaySpeed = "1x" | "5x" | "15x" | "60x";

const SPEED_INTERVAL_MS: Record<ReplaySpeed, number> = {
  "1x": 1000,
  "5x": 250,
  "15x": 80,
  "60x": 25,
};

const REPLAY_SPEEDS: ReplaySpeed[] = ["1x", "5x", "15x", "60x"];

function fmtGex(val: number): string {
  const sign = val >= 0 ? "+" : "-";
  const abs = Math.abs(val);
  if (abs >= 1_000_000_000) return `${sign}$${(abs / 1_000_000_000).toFixed(2)}B`;
  if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(1)}M`;
  return `${sign}$${(abs / 1_000).toFixed(0)}K`;
}

function fmtStrike(k: number): string {
  return Number.isInteger(k) ? `${k}` : k.toFixed(1);
}

function fmtSignedUsd(val: number): string {
  const abs = Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  });
  return `${val >= 0 ? "+" : "-"}$${abs}`;
}

function fmtTimeCst(val: string | undefined | null): string {
  if (!val) return "";
  return val.toUpperCase().includes("CST") ? val : `${val} CST`;
}

function gateIcon(status: Last30mGateStatus) {
  if (status === "PASS") return <CheckCircle2 className="h-4 w-4 text-emerald-400 shrink-0" />;
  if (status === "FAIL") return <XCircle className="h-4 w-4 text-rose-400 shrink-0" />;
  if (status === "WAIT") return <Clock className="h-4 w-4 text-amber-400 shrink-0" />;
  return <Info className="h-4 w-4 text-sky-400 shrink-0" />;
}

function gateBadgeClass(status: Last30mGateStatus): string {
  if (status === "PASS") return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
  if (status === "FAIL") return "border-rose-500/40 bg-rose-500/15 text-rose-300";
  if (status === "WAIT") return "border-amber-500/40 bg-amber-500/15 text-amber-300";
  return "border-sky-500/40 bg-sky-500/15 text-sky-300";
}

function SimAltFlyCard({
  cand,
  onSelectWidth,
}: {
  cand: MiddayButterflyCandidate;
  onSelectWidth: (w: number) => void;
}) {
  return (
    <div className="rounded-md border border-slate-800 bg-[#070b11] p-2.5 flex flex-wrap items-center justify-between gap-2">
      <div className="space-y-0.5">
        <div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
          Compare Alternate Width ({cand.wing_width}-Wide)
        </div>
        <div className="font-mono-num text-xs font-semibold text-slate-200">
          {fmtStrike(cand.long_put_strike)}P / {fmtStrike(cand.center_strike)}P+C /{" "}
          {fmtStrike(cand.long_call_strike)}C • Lim{" "}
          <span className="text-emerald-300">${cand.credit_limit.toFixed(2)}</span> (Nat $
          {cand.credit_natural.toFixed(2)}) • Risk ${cand.max_risk_contract.toFixed(0)}
        </div>
      </div>
      <button
        type="button"
        onClick={() => onSelectWidth(cand.wing_width)}
        className="rounded border border-sky-500/40 bg-sky-500/10 px-2.5 py-1 text-[11px] font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
      >
        Switch to {cand.wing_width}-Wide
      </button>
    </div>
  );
}

export default function SimulatedMiddayButterflyPage() {
  const todayCst = useMemo(() => getTodayCstDate(), []);
  const [selectedDate, setSelectedDate] = useState<string>(() => getLastTradingDayBefore(todayCst));
  const [availableDates, setAvailableDates] = useState<string[]>([]);
  const [wingWidth, setWingWidth] = useState<number>(20);
  const [entryTime, setEntryTime] = useState<string>("12:00");
  const [startTime, setStartTime] = useState<string>("11:30");
  const [requirePosGex, setRequirePosGex] = useState<boolean>(true);
  const [requireContango, setRequireContango] = useState<boolean>(true);

  const [simData, setSimData] = useState<MiddayButterflySimResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [currentIdx, setCurrentIdx] = useState<number>(0);
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [speed, setSpeed] = useState<ReplaySpeed>("5x");
  const [copiedTicket, setCopiedTicket] = useState<boolean>(false);

  // Load available cached/recorded trading dates on mount
  useEffect(() => {
    let active = true;
    const loadDates = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/midday-butterfly/simulate/dates?ticker=SPX`);
        if (!res.ok) return;
        const json = (await res.json()) as {
          available_dates?: string[];
          latest_date?: string | null;
        };
        if (!active) return;
        const dates = json.available_dates ?? [];
        setAvailableDates(dates);
        if (json.latest_date) {
          setSelectedDate(json.latest_date);
        }
      } catch {
        // Non-fatal: user can still pick a date manually
      }
    };
    void loadDates();
    return () => {
      active = false;
    };
  }, []);

  const maxDate = useMemo(() => {
    if (availableDates.length > 0 && availableDates[0] > todayCst) {
      return availableDates[0];
    }
    return todayCst;
  }, [availableDates, todayCst]);

  const runSimulation = useCallback(
    async (overrides?: {
      wingWidth?: number;
      date?: string;
      entryTime?: string;
      startTime?: string;
      requirePosGex?: boolean;
      requireContango?: boolean;
    }) => {
      setIsPlaying(false);
      setLoading(true);
      setError(null);

      const payload = {
        ticker: "SPX",
        date: overrides?.date ?? selectedDate,
        wing_width: overrides?.wingWidth ?? wingWidth,
        entry_time_cst: overrides?.entryTime ?? entryTime,
        start_time_cst: overrides?.startTime ?? startTime,
        require_pos_gex: overrides?.requirePosGex ?? requirePosGex,
        require_contango: overrides?.requireContango ?? requireContango,
      };

      try {
        const res = await fetch(`${API_BASE}/api/midday-butterfly/simulate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (!res.ok) {
          let detail = `Simulation HTTP ${res.status}`;
          try {
            const errJson = (await res.json()) as { detail?: string };
            if (errJson?.detail) detail = errJson.detail;
          } catch {
            // Keep default HTTP message
          }
          throw new Error(detail);
        }
        const json = (await res.json()) as MiddayButterflySimResponse;
        setSimData(json);
        if (json.available_dates?.length) {
          setAvailableDates(json.available_dates);
        }
        setCurrentIdx(0);
        setIsPlaying(json.frames.length > 1);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to run simulation.");
      } finally {
        setLoading(false);
      }
    },
    [selectedDate, wingWidth, entryTime, startTime, requirePosGex, requireContango]
  );

  // Playback interval loop
  useEffect(() => {
    if (!isPlaying || !simData || simData.frames.length <= 1) return;
    const lastIdx = simData.frames.length - 1;
    const timer = setInterval(() => {
      setCurrentIdx((prev) => {
        if (prev >= lastIdx) {
          setIsPlaying(false);
          return lastIdx;
        }
        const next = prev + 1;
        if (next >= lastIdx) {
          setIsPlaying(false);
        }
        return next;
      });
    }, SPEED_INTERVAL_MS[speed]);
    return () => clearInterval(timer);
  }, [isPlaying, speed, simData]);

  const currentFrame = useMemo(() => {
    if (!simData || simData.frames.length === 0) return null;
    const safeIdx = Math.max(0, Math.min(currentIdx, simData.frames.length - 1));
    return simData.frames[safeIdx] ?? null;
  }, [simData, currentIdx]);

  const entryJumpIndex = useMemo(() => {
    if (!simData || simData.frames.length === 0) return 0;
    if (simData.entry_frame_index != null) return simData.entry_frame_index;
    const match = simData.frames.findIndex((f) => f.time_cst >= simData.entry_time_cst);
    return match >= 0 ? match : 0;
  }, [simData]);

  const activePosition = currentFrame?.position ?? null;
  // Once filled, display the locked entry ticket; prior to entry (or on stand-down days), show live preview ticket
  const activeTicket: MiddayButterflyCandidate | null =
    activePosition?.ticket ?? currentFrame?.recommendation ?? null;

  const handleCopyTicket = async () => {
    if (!activeTicket?.order_ticket_text) return;
    try {
      await navigator.clipboard.writeText(activeTicket.order_ticket_text);
      setCopiedTicket(true);
      setTimeout(() => setCopiedTicket(false), 2000);
    } catch {
      // Ignore clipboard errors in non-HTTPS contexts
    }
  };

  const handleTogglePlay = () => {
    if (!simData || simData.frames.length <= 1) return;
    if (isPlaying) {
      setIsPlaying(false);
    } else {
      if (currentIdx >= simData.frames.length - 1) {
        setCurrentIdx(0);
      }
      setIsPlaying(true);
    }
  };

  const handleStep = (delta: number) => {
    if (!simData || simData.frames.length === 0) return;
    setIsPlaying(false);
    setCurrentIdx((prev) => Math.max(0, Math.min(simData.frames.length - 1, prev + delta)));
  };

  const handleReset = () => {
    setIsPlaying(false);
    setCurrentIdx(0);
  };

  const handleJumpToEntry = () => {
    if (!simData) return;
    setIsPlaying(false);
    setCurrentIdx(entryJumpIndex);
  };

  const handleJumpToSettle = () => {
    if (!simData || simData.frames.length === 0) return;
    setIsPlaying(false);
    setCurrentIdx(simData.frames.length - 1);
  };

  const handleSwitchAltWidth = (nextWidth: number) => {
    setWingWidth(nextWidth);
    void runSimulation({ wingWidth: nextWidth });
  };

  const readinessBannerStyle = useMemo(() => {
    switch (currentFrame?.readiness) {
      case "ACTIONABLE":
        return "border-emerald-500/50 bg-emerald-500/12 text-emerald-200";
      case "READY_BEFORE_WINDOW":
        return "border-sky-500/45 bg-sky-500/10 text-sky-200";
      case "STAND_DOWN":
        return "border-rose-500/40 bg-rose-500/10 text-rose-200";
      case "POST_WINDOW":
        return "border-amber-500/40 bg-amber-500/10 text-amber-200";
      default:
        return "border-slate-700 bg-slate-900/60 text-slate-300";
    }
  }, [currentFrame?.readiness]);

  const payoffBar = useMemo(() => {
    if (!activeTicket || !currentFrame || currentFrame.spot <= 0) return null;
    const lo = activeTicket.long_put_strike;
    const hi = activeTicket.long_call_strike;
    const span = Math.max(1, hi - lo);
    const pct = (v: number) => Math.max(0, Math.min(100, ((v - lo) / span) * 100));
    return {
      beLoPct: pct(activeTicket.lower_breakeven),
      beHiPct: pct(activeTicket.upper_breakeven),
      centerPct: pct(activeTicket.center_strike),
      spotPct: pct(currentFrame.spot),
    };
  }, [activeTicket, currentFrame]);

  const entryDisplayLabel = entryTime === "12:15" ? "12:15 PM CST" : "12:00 PM CST";

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <FastForward className="h-5 w-5 text-sky-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Simulated Midday Butterfly — Minute-by-Minute Replay
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Replicate the Live Midday Butterfly desk across any historical or recorded SPX session: watch pre-entry GEX/VIX buildup, exact {entryDisplayLabel} 4-leg ticket trigger, live mark-to-market P&amp;L, and 15:00 CST European cash settlement.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/midday-butterfly"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-500/50 hover:text-white transition-colors"
          >
            <Crosshair className="h-3.5 w-3.5 text-sky-400" />
            Live Midday Butterfly
          </Link>
          <Link
            href="/historical-midday-butterfly"
            className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
          >
            <TrendingUp className="h-3.5 w-3.5" />
            Historical Midday Butterfly
          </Link>
        </div>
      </div>

      {/* Simulation Controls Bar */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5 space-y-3">
        {/* Row 1: Wing Width + Date + Entry CST + Run Simulation */}
        <div className="flex flex-wrap items-center gap-3">
          {/* Wing Width Options */}
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
              Wing Width
            </span>
            <div className="flex flex-wrap rounded-md border border-slate-800 bg-[#070b11] p-0.5">
              {BUTTERFLY_WING_WIDTHS.map((opt) => (
                <button
                  key={opt.w}
                  type="button"
                  onClick={() => setWingWidth(opt.w)}
                  className={`rounded px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                    wingWidth === opt.w
                      ? "bg-sky-500/20 text-sky-300 ring-1 ring-inset ring-sky-500/35"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          {/* Date Selector */}
          <div className="flex items-center gap-1.5">
            <label
              htmlFor="sim-butterfly-date-picker"
              className="text-[10px] font-bold uppercase tracking-wider text-slate-400"
            >
              Trading Date
            </label>
            <TradingDatePicker
              id="sim-butterfly-date-picker"
              value={selectedDate}
              maxDate={maxDate}
              onChange={setSelectedDate}
              disabled={loading}
            />
          </div>

          {/* Entry CST Dropdown (12:00 PM / 12:15 PM CST) */}
          <div className="flex items-center gap-1.5">
            <label
              htmlFor="sim-butterfly-entry-cst"
              className="text-[10px] font-bold uppercase tracking-wider text-slate-400"
            >
              Entry CST
            </label>
            <select
              id="sim-butterfly-entry-cst"
              aria-label="Entry CST"
              value={entryTime}
              onChange={(e) => setEntryTime(e.target.value)}
              disabled={loading}
              className="rounded-md border border-slate-800 bg-[#070b11] px-2.5 py-1.5 text-xs font-mono-num font-semibold text-slate-100 focus:border-sky-500 focus:outline-none disabled:opacity-50"
            >
              {SIM_ENTRY_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          {/* Run Simulation Button */}
          <button
            type="button"
            disabled={loading}
            onClick={() => void runSimulation()}
            className="ml-auto inline-flex items-center gap-1.5 rounded-md border border-emerald-500/50 bg-emerald-500/20 px-4 py-1.5 text-xs font-bold tracking-wide text-emerald-200 hover:bg-emerald-500/30 disabled:opacity-50 transition-colors shadow-sm"
          >
            {loading ? (
              <>
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                Loading Simulation...
              </>
            ) : (
              <>
                <Play className="h-3.5 w-3.5 fill-current" />
                Run Simulation
              </>
            )}
          </button>
        </div>

        {/* Row 2: Replay Start Window + Regime Filter Toggles + Cache Availability */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
              Replay Start
            </span>
            <div className="inline-flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
              {SIM_START_OPTIONS.map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  onClick={() => setStartTime(opt.value)}
                  className={`rounded px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                    startTime === opt.value
                      ? "bg-sky-500/20 text-sky-300 ring-1 ring-inset ring-sky-500/35"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            {availableDates.length > 0 && (
              <span className="font-mono-num text-[10px] text-slate-500">
                {availableDates.length} cached sessions ({availableDates[availableDates.length - 1]} →{" "}
                {availableDates[0]})
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => setRequirePosGex((v) => !v)}
              className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                requirePosGex
                  ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                  : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
              }`}
            >
              POS_GEX Only
            </button>
            <button
              type="button"
              onClick={() => setRequireContango((v) => !v)}
              className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                requireContango
                  ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                  : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
              }`}
            >
              Contango (VIX1D &lt; VIX)
            </button>
          </div>
        </div>
      </section>

      {error && (
        <div className="rounded-lg border border-rose-500/45 bg-rose-500/10 px-4 py-3 text-xs text-rose-200 flex items-center gap-2">
          <AlertTriangle className="h-4 w-4 text-rose-400 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* Playback Transport & Timeline Scrubber */}
      {simData && currentFrame && (
        <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            {/* Transport Buttons */}
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                onClick={handleTogglePlay}
                className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/45 bg-sky-500/15 px-3 py-1.5 text-xs font-bold text-sky-200 hover:bg-sky-500/25 transition-colors"
              >
                {isPlaying ? (
                  <>
                    <Pause className="h-3.5 w-3.5" />
                    Pause
                  </>
                ) : (
                  <>
                    <Play className="h-3.5 w-3.5 fill-current" />
                    Play
                  </>
                )}
              </button>
              <button
                type="button"
                aria-label="Step back 1 minute"
                onClick={() => handleStep(-1)}
                disabled={currentIdx <= 0}
                className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-500/50 disabled:opacity-40 transition-colors"
              >
                <SkipBack className="h-3.5 w-3.5" />
                -1m
              </button>
              <button
                type="button"
                aria-label="Step forward 1 minute"
                onClick={() => handleStep(1)}
                disabled={currentIdx >= simData.frames.length - 1}
                className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-500/50 disabled:opacity-40 transition-colors"
              >
                +1m
                <SkipForward className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                aria-label="Reset replay"
                onClick={handleReset}
                className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 text-xs font-semibold text-slate-300 hover:border-sky-500/50 hover:text-white transition-colors"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                Reset
              </button>

              {/* Speed Pills */}
              <div className="ml-1 inline-flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
                {REPLAY_SPEEDS.map((sp) => (
                  <button
                    key={sp}
                    type="button"
                    onClick={() => setSpeed(sp)}
                    className={`rounded px-2 py-1 font-mono-num text-[11px] font-bold transition-colors ${
                      speed === sp
                        ? "bg-sky-500/25 text-sky-200"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {sp}
                  </button>
                ))}
              </div>
            </div>

            {/* Jump Shortcuts + Simulated Clock */}
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={handleJumpToEntry}
                className="inline-flex items-center gap-1 rounded-md border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1.5 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/20 transition-colors"
              >
                <Target className="h-3.5 w-3.5" />
                Jump to Entry ({simData.entry_time_cst})
              </button>
              <button
                type="button"
                onClick={handleJumpToSettle}
                className="inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-1.5 text-[11px] font-semibold text-amber-200 hover:bg-amber-500/20 transition-colors"
              >
                <Flag className="h-3.5 w-3.5" />
                Jump to 15:00 Settle
              </button>
              <div className="font-mono-num flex items-center gap-2 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1 text-xs">
                <span className="font-bold text-white">{fmtTimeCst(currentFrame.time_cst)}</span>
                <span className="text-slate-500">|</span>
                <span className="text-slate-400">
                  Bar {currentIdx + 1}/{simData.total_frames}
                </span>
              </div>
            </div>
          </div>

          {/* Interactive Timeline Scrubber */}
          <div className="space-y-1">
            <input
              type="range"
              aria-label="Simulation timeline scrubber"
              min={0}
              max={Math.max(0, simData.frames.length - 1)}
              value={currentIdx}
              onChange={(e) => {
                setIsPlaying(false);
                setCurrentIdx(Number(e.target.value));
              }}
              className="w-full accent-sky-400 cursor-pointer"
            />
            <div className="flex items-center justify-between font-mono-num text-[10px] text-slate-500">
              <span>{fmtTimeCst(simData.frames[0]?.time_cst)}</span>
              <span>
                {simData.triggered && simData.entry_frame_index != null
                  ? `Triggered @ ${fmtTimeCst(simData.frames[simData.entry_frame_index]?.time_cst)}`
                  : `No Trigger (${simData.entry_time_cst} CST Stand Down)`}
              </span>
              <span>{fmtTimeCst(simData.frames[simData.frames.length - 1]?.time_cst)}</span>
            </div>
          </div>
        </section>
      )}

      {/* Simulated Position Tracker Banner (Once Filled) */}
      {simData && currentFrame && activePosition && (
        <section
          className={`rounded-lg border p-4 space-y-3 ${
            activePosition.status === "SETTLED"
              ? (activePosition.settled_limit_pnl ?? 0) >= 0
                ? "border-emerald-500/55 bg-emerald-500/10"
                : "border-rose-500/55 bg-rose-500/10"
              : activePosition.in_profit_zone
                ? "border-emerald-500/45 bg-emerald-500/8"
                : "border-amber-500/45 bg-amber-500/8"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span
                className={`rounded border px-2 py-0.5 font-mono-num text-[10px] font-bold uppercase ${
                  activePosition.status === "SETTLED"
                    ? (activePosition.settled_limit_pnl ?? 0) >= 0
                      ? "border-emerald-400/50 bg-emerald-500/20 text-emerald-200"
                      : "border-rose-400/50 bg-rose-500/20 text-rose-200"
                    : "border-sky-400/50 bg-sky-500/20 text-sky-200"
                }`}
              >
                {activePosition.status === "SETTLED"
                  ? "15:00 CST CASH SETTLED"
                  : "SIMULATED POSITION OPEN"}
              </span>
              <h2 className="font-mono-num text-xs font-bold text-white">
                {fmtStrike(activePosition.ticket.long_put_strike)}P /{" "}
                {fmtStrike(activePosition.ticket.center_strike)}P+C /{" "}
                {fmtStrike(activePosition.ticket.long_call_strike)}C ({activePosition.ticket.wing_width}
                -Wide)
              </h2>
              <span className="font-mono-num text-[11px] text-slate-300">
                Entered {fmtTimeCst(activePosition.entry_time_cst)} @ SPX {activePosition.entry_spot.toFixed(2)}
              </span>
            </div>

            <span
              className={`rounded border px-2 py-0.5 font-mono-num text-[11px] font-bold ${
                activePosition.in_profit_zone
                  ? "border-emerald-400/45 bg-emerald-500/15 text-emerald-200"
                  : "border-rose-400/45 bg-rose-500/15 text-rose-200"
              }`}
            >
              {activePosition.in_profit_zone ? "IN PROFIT ZONE" : "OUTSIDE BREAKEVEN"} (
              {activePosition.dist_to_nearest_be_pts >= 0 ? "+" : ""}
              {activePosition.dist_to_nearest_be_pts.toFixed(1)}p to BE)
            </span>
          </div>

          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6 font-mono-num">
            <div className="rounded border border-slate-800/90 bg-[#070b11]/90 p-2.5">
              <div className="text-[10px] uppercase text-slate-400">
                {activePosition.status === "SETTLED" ? "Settled Limit P&L" : "Unrealized MTM P&L"}
              </div>
              <div
                className={`mt-0.5 text-base font-bold ${
                  (activePosition.status === "SETTLED"
                    ? activePosition.settled_limit_pnl ?? activePosition.unrealized_pnl
                    : activePosition.unrealized_pnl) >= 0
                    ? "text-emerald-300"
                    : "text-rose-300"
                }`}
              >
                {fmtSignedUsd(
                  activePosition.status === "SETTLED"
                    ? activePosition.settled_limit_pnl ?? activePosition.unrealized_pnl
                    : activePosition.unrealized_pnl
                )}
              </div>
              <div className="text-[10px] text-slate-500">
                {activePosition.status === "SETTLED" && activePosition.settled_natural_pnl != null
                  ? `Nat ${fmtSignedUsd(activePosition.settled_natural_pnl)}`
                  : `${activePosition.unrealized_pnl_pct_of_max.toFixed(0)}% of max profit`}
              </div>
            </div>

            <div className="rounded border border-slate-800/90 bg-[#070b11]/90 p-2.5">
              <div className="text-[10px] uppercase text-slate-400">Entry Limit Credit</div>
              <div className="mt-0.5 text-sm font-bold text-emerald-300">
                ${activePosition.ticket.credit_limit.toFixed(2)}
              </div>
              <div className="text-[10px] text-slate-500">
                Max Risk ${activePosition.ticket.max_risk_contract.toFixed(0)}
              </div>
            </div>

            <div className="rounded border border-slate-800/90 bg-[#070b11]/90 p-2.5">
              <div className="text-[10px] uppercase text-slate-400">
                {activePosition.status === "SETTLED" ? "15:00 Cash Payout" : "Current Mark Debit"}
              </div>
              <div className="mt-0.5 text-sm font-bold text-sky-300">
                $
                {(activePosition.status === "SETTLED" && activePosition.settled_payout != null
                  ? activePosition.settled_payout
                  : activePosition.current_mark_debit
                ).toFixed(2)}
              </div>
              <div className="text-[10px] text-slate-500">
                {activePosition.status === "SETTLED" && activePosition.settled_spot != null
                  ? `Settle ${activePosition.settled_spot.toFixed(2)}`
                  : "4-leg mid close value"}
              </div>
            </div>

            <div className="rounded border border-slate-800/90 bg-[#070b11]/90 p-2.5">
              <div className="text-[10px] uppercase text-slate-400">Peak Unrealized</div>
              <div className="mt-0.5 text-sm font-bold text-emerald-300">
                {fmtSignedUsd(activePosition.peak_unrealized_pnl)}
              </div>
              <div className="text-[10px] text-slate-500">Intraday high</div>
            </div>

            <div className="rounded border border-slate-800/90 bg-[#070b11]/90 p-2.5">
              <div className="text-[10px] uppercase text-slate-400">Max Drawdown</div>
              <div className="mt-0.5 text-sm font-bold text-rose-300">
                {fmtSignedUsd(activePosition.trough_unrealized_pnl)}
              </div>
              <div className="text-[10px] text-slate-500">Intraday low</div>
            </div>

            <div className="rounded border border-slate-800/90 bg-[#070b11]/90 p-2.5">
              <div className="text-[10px] uppercase text-slate-400">Profit Zone</div>
              <div className="mt-0.5 text-sm font-bold text-white">
                {activePosition.ticket.lower_breakeven.toFixed(1)}–
                {activePosition.ticket.upper_breakeven.toFixed(1)}
              </div>
              <div className="text-[10px] text-slate-500">
                Width {activePosition.ticket.profit_zone_pts.toFixed(1)}p
              </div>
            </div>
          </div>
        </section>
      )}

      {/* Stand-Down Summary Banner when Entry Window Passed Without Trigger */}
      {simData &&
        currentFrame &&
        !simData.triggered &&
        currentFrame.time_cst >= simData.entry_time_cst && (
          <section className="rounded-lg border border-rose-500/40 bg-rose-500/8 px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-xs text-rose-200">
            <div className="flex items-center gap-2">
              <XCircle className="h-4 w-4 text-rose-400 shrink-0" />
              <span>
                <strong>No Trade Triggered on {simData.date}:</strong> Entry window (
                {simData.entry_time_cst} CST) did not pass all active regime filters — disciplined stand-down.
              </span>
            </div>
            <span className="font-mono-num text-[11px] text-slate-300">
              15:00 Close: SPX {simData.settle_spot.toFixed(2)}
            </span>
          </section>
        )}

      {/* Main 12-Col Grid: Replicates Live Midday Butterfly 1:1 */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        {/* LEFT: Readiness Tracker */}
        <section className="xl:col-span-7 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-sky-400" />
              <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                Readiness Tracker — Simulated {simData?.entry_time_cst ?? entryTime} CST POS_GEX Desk
              </h2>
            </div>

            {simData && currentFrame && (
              <div className="flex flex-wrap items-center gap-2 font-mono-num text-[10px]">
                <span className="rounded border border-sky-500/40 bg-sky-500/15 px-1.5 py-0.5 font-bold uppercase text-sky-300">
                  {simData.source === "RECORDED_LIVE"
                    ? `RECORDED LIVE • ${simData.date}`
                    : `SIMULATED CACHE • ${simData.date}`}
                </span>
                <span className="text-slate-300 font-semibold">{fmtTimeCst(currentFrame.time_cst)}</span>
              </div>
            )}
          </div>

          {currentFrame ? (
            <>
              {/* Readiness Headline Banner */}
              <div className={`rounded-lg border p-3.5 ${readinessBannerStyle}`}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-sm font-bold tracking-wide uppercase">
                    {currentFrame.headline}
                  </div>
                  {currentFrame.minutes_to_entry != null && currentFrame.minutes_to_entry > 0 && (
                    <span className="font-mono-num rounded bg-black/30 px-2 py-0.5 text-xs font-bold">
                      T-{currentFrame.minutes_to_entry}m to {simData?.entry_time_cst} CST
                    </span>
                  )}
                </div>
                <p className="mt-1 text-xs opacity-90">{currentFrame.subheadline}</p>
              </div>

              {/* 6 Telemetry KPIs */}
              {currentFrame.spot > 0 && (
                <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6 font-mono-num">
                  <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                    <div className="text-[10px] text-slate-500 uppercase">SPX Spot</div>
                    <div className="mt-0.5 text-sm font-bold text-white">
                      {currentFrame.spot.toFixed(2)}
                    </div>
                  </div>
                  <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                    <div className="text-[10px] text-slate-500 uppercase">Net GEX</div>
                    <div
                      className={`mt-0.5 text-sm font-bold ${
                        currentFrame.net_gex > 0 ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {fmtGex(currentFrame.net_gex)}
                    </div>
                  </div>
                  <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                    <div className="text-[10px] text-slate-500 uppercase">VIX1D / VIX</div>
                    <div
                      className={`mt-0.5 text-sm font-bold ${
                        currentFrame.is_contango ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {currentFrame.vix1d.toFixed(1)}/{currentFrame.vix.toFixed(1)}
                    </div>
                  </div>
                  <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                    <div className="text-[10px] text-slate-500 uppercase">Call Wall</div>
                    <div className="mt-0.5 text-sm font-bold text-emerald-300">
                      {currentFrame.call_wall.toFixed(1)}
                    </div>
                  </div>
                  <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                    <div className="text-[10px] text-slate-500 uppercase">Put Wall</div>
                    <div className="mt-0.5 text-sm font-bold text-rose-300">
                      {currentFrame.put_wall.toFixed(1)}
                    </div>
                  </div>
                  <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                    <div className="text-[10px] text-slate-500 uppercase">Exp Move</div>
                    <div className="mt-0.5 text-sm font-bold text-sky-300">
                      ±{currentFrame.expected_move.toFixed(1)}p
                    </div>
                  </div>
                </div>
              )}

              {/* Visual Butterfly Profit Tent Bar */}
              {activeTicket && payoffBar && (
                <div className="rounded border border-slate-800/80 bg-[#070b11] p-3 space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] font-mono-num text-slate-400">
                    <span className="text-rose-300">
                      Put Wing {fmtStrike(activeTicket.long_put_strike)}
                    </span>
                    <span className="text-emerald-300 font-semibold">
                      Profit Zone: {activeTicket.lower_breakeven.toFixed(1)} –{" "}
                      {activeTicket.upper_breakeven.toFixed(1)} (±
                      {activeTicket.credit_limit.toFixed(1)} pts)
                    </span>
                    <span className="text-rose-300">
                      Call Wing {fmtStrike(activeTicket.long_call_strike)}
                    </span>
                  </div>
                  <div className="relative h-3.5 rounded-full bg-rose-500/25 overflow-visible">
                    <div
                      style={{
                        left: `${payoffBar.beLoPct}%`,
                        width: `${Math.max(2, payoffBar.beHiPct - payoffBar.beLoPct)}%`,
                      }}
                      className="absolute top-0 bottom-0 rounded-full bg-emerald-500/50 border border-emerald-400/60"
                    />
                    <div
                      style={{ left: `${payoffBar.centerPct}%` }}
                      className="absolute -top-0.5 -bottom-0.5 w-0.5 -translate-x-1/2 bg-amber-300"
                      title={`Center ATM Strike ${activeTicket.center_strike}`}
                    />
                    <div
                      style={{ left: `${payoffBar.spotPct}%` }}
                      className="absolute top-1/2 h-4 w-4 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white bg-sky-400 shadow transition-all duration-150"
                      title={`SPX Spot ${currentFrame.spot.toFixed(2)}`}
                    />
                  </div>
                </div>
              )}

              {/* 4-Gate Readiness Checklist */}
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {currentFrame.gates.map((g) => (
                  <div
                    key={g.key}
                    className="rounded-md border border-slate-800/90 bg-[#070b11] p-2.5 space-y-1"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 min-w-0">
                        {gateIcon(g.status)}
                        <span className="text-xs font-semibold text-slate-200 truncate">
                          {g.label}
                        </span>
                      </div>
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[9px] font-bold uppercase ${gateBadgeClass(
                          g.status
                        )}`}
                      >
                        {g.status}
                      </span>
                    </div>
                    <div className="font-mono-num text-[11px] font-semibold text-white">
                      {g.value}
                    </div>
                    <p className="text-[11px] text-slate-400 leading-snug">{g.detail}</p>
                  </div>
                ))}
              </div>
            </>
          ) : (
            <div className="rounded-lg border border-dashed border-slate-800 bg-[#070b11] p-8 text-center space-y-2">
              <ShieldCheck className="h-7 w-7 text-slate-600 mx-auto" />
              <div className="text-xs font-semibold text-slate-300">
                Ready to Simulate {selectedDate} ({entryDisplayLabel})
              </div>
              <p className="text-[11px] text-slate-500 max-w-md mx-auto">
                Choose a Wing Width, Trading Date, and Entry CST above, then click{" "}
                <strong className="text-emerald-300">Run Simulation</strong> to populate the Readiness Tracker, 4-gate regime checks, and live Butterfly profit tent minute-by-minute.
              </p>
            </div>
          )}
        </section>

        {/* RIGHT: Exact 4-Leg Iron Butterfly Ticket */}
        <section className="xl:col-span-5 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 flex flex-col justify-between gap-4">
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                Exact 4-Leg Iron Butterfly Ticket
              </h2>
              {activeTicket && (
                <span
                  className={`rounded border px-2 py-0.5 text-[10px] font-bold uppercase ${
                    activePosition
                      ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                      : "border-sky-500/40 bg-sky-500/15 text-sky-300"
                  }`}
                >
                  {activePosition
                    ? `LOCKED FILL @ ${activePosition.entry_time_cst}`
                    : `${activeTicket.wing_width}-Wide ATM Fly`}
                </span>
              )}
            </div>

            {currentFrame && currentFrame.readiness === "STAND_DOWN" && !activePosition && activeTicket && (
              <div className="flex items-start gap-2 rounded border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200">
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-400" />
                <span>
                  <strong>Preview Only (Stand Down):</strong> Positive GEX / Contango gate failed at{" "}
                  {fmtTimeCst(currentFrame.time_cst)}. Iron Butterflies stand down unless all active gates pass inside the entry window.
                </span>
              </div>
            )}

            {activeTicket ? (
              <>
                <div className="rounded-lg border border-slate-700/80 bg-[#070b11] p-3.5 space-y-3">
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <div className="font-mono-num text-lg font-bold text-white">
                      {fmtStrike(activeTicket.long_put_strike)}P /{" "}
                      {fmtStrike(activeTicket.center_strike)}P+C /{" "}
                      {fmtStrike(activeTicket.long_call_strike)}C
                    </div>
                    <div className="font-mono-num text-[11px] text-slate-400">
                      Exp {activeTicket.expiration} • R:R{" "}
                      <strong className="text-emerald-300">
                        {activeTicket.reward_to_risk.toFixed(2)}x
                      </strong>
                    </div>
                  </div>

                  {/* 4-Leg Quotes */}
                  <div className="grid grid-cols-2 gap-2 font-mono-num text-xs">
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] font-bold uppercase text-rose-300">
                        SELL {fmtStrike(activeTicket.center_strike)}P (Body)
                      </div>
                      <div className="mt-0.5 text-slate-200">
                        ${activeTicket.short_put_bid.toFixed(2)} / $
                        {activeTicket.short_put_ask.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">
                        Mid ${activeTicket.short_put_mid.toFixed(2)}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] font-bold uppercase text-rose-300">
                        SELL {fmtStrike(activeTicket.center_strike)}C (Body)
                      </div>
                      <div className="mt-0.5 text-slate-200">
                        ${activeTicket.short_call_bid.toFixed(2)} / $
                        {activeTicket.short_call_ask.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">
                        Mid ${activeTicket.short_call_mid.toFixed(2)}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] font-bold uppercase text-emerald-300">
                        BUY {fmtStrike(activeTicket.long_put_strike)}P (Wing)
                      </div>
                      <div className="mt-0.5 text-slate-200">
                        ${activeTicket.long_put_bid.toFixed(2)} / $
                        {activeTicket.long_put_ask.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">
                        Mid ${activeTicket.long_put_mid.toFixed(2)}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] font-bold uppercase text-emerald-300">
                        BUY {fmtStrike(activeTicket.long_call_strike)}C (Wing)
                      </div>
                      <div className="mt-0.5 text-slate-200">
                        ${activeTicket.long_call_bid.toFixed(2)} / $
                        {activeTicket.long_call_ask.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">
                        Mid ${activeTicket.long_call_mid.toFixed(2)}
                      </div>
                    </div>
                  </div>

                  {/* Pricing & Risk Grid */}
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 font-mono-num">
                    <div className="rounded border border-emerald-500/30 bg-emerald-500/8 p-2">
                      <div className="text-[10px] text-emerald-300 uppercase">Limit Credit</div>
                      <div className="mt-0.5 text-base font-bold text-emerald-300">
                        ${activeTicket.credit_limit.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        Max +${activeTicket.net_credit_contract.toFixed(0)}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] text-slate-400 uppercase">Natural Cr</div>
                      <div className="mt-0.5 text-base font-bold text-sky-300">
                        ${activeTicket.credit_natural.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">
                        Mid ${activeTicket.credit_mid.toFixed(2)}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] text-slate-400 uppercase">Max Risk</div>
                      <div className="mt-0.5 text-base font-bold text-rose-300">
                        ${activeTicket.max_risk_contract.toFixed(0)}
                      </div>
                      <div className="text-[10px] text-slate-500">Incl $5.20 fee</div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] text-slate-400 uppercase">Profit Zone</div>
                      <div className="mt-0.5 text-base font-bold text-white">
                        {activeTicket.profit_zone_pts.toFixed(1)}p
                      </div>
                      <div className="text-[10px] text-slate-500">
                        ±{activeTicket.credit_limit.toFixed(1)}p
                      </div>
                    </div>
                  </div>

                  {/* Copy Order Ticket */}
                  <div className="flex items-center justify-between gap-2 rounded border border-slate-800 bg-[#0b111b] px-2.5 py-2">
                    <code className="font-mono-num text-[11px] text-slate-300 break-all">
                      {activeTicket.order_ticket_text}
                    </code>
                    <button
                      type="button"
                      onClick={() => void handleCopyTicket()}
                      className="inline-flex shrink-0 items-center gap-1 rounded border border-slate-700 bg-slate-800/80 px-2 py-1 text-[10px] font-semibold text-slate-200 hover:bg-slate-700 transition-colors"
                    >
                      {copiedTicket ? (
                        <>
                          <Check className="h-3 w-3 text-emerald-400" />
                          Copied
                        </>
                      ) : (
                        <>
                          <Copy className="h-3 w-3" />
                          Copy
                        </>
                      )}
                    </button>
                  </div>
                </div>

                {currentFrame?.alt_width_recommendation && (
                  <SimAltFlyCard
                    cand={currentFrame.alt_width_recommendation}
                    onSelectWidth={handleSwitchAltWidth}
                  />
                )}
              </>
            ) : (
              <div className="rounded-lg border border-dashed border-slate-800 bg-[#070b11] p-8 text-center text-xs text-slate-400 space-y-1.5">
                {loading ? (
                  <span>Loading minute-by-minute 0DTE option chain...</span>
                ) : currentFrame ? (
                  <span>
                    No symmetrical ATM Iron Butterfly available at {currentFrame.time_cst} CST for{" "}
                    {wingWidth}-Wide wings.
                  </span>
                ) : (
                  <>
                    <div className="font-semibold text-slate-300">Awaiting Simulation Run</div>
                    <p className="text-[11px] text-slate-500">
                      Click <strong className="text-emerald-300">Run Simulation</strong> to populate live 4-leg Bid/Ask/Mid quotes, Limit &amp; Natural Credit, Max Risk, and Breakeven Profit Zone as the day unfolds.
                    </p>
                  </>
                )}
              </div>
            )}
          </div>

          <div className="rounded-md border border-slate-800/80 bg-[#070b11] p-2.5 text-[11px] text-slate-400 leading-relaxed">
            <strong className="text-slate-200">Simulation Rule:</strong> Locks the 4-leg Iron Butterfly on the first qualifying bar in the{" "}
            <strong className="text-sky-300">{simData?.entry_time_cst ?? entryTime} CST</strong> window, tracks live 4-leg mid mark-to-market P&amp;L every minute, and settles at{" "}
            <strong className="text-emerald-300">15:00 CST European cash close</strong>.
          </div>
        </section>
      </div>

      {/* Dual-Panel Intraday Spot + Breakeven Tent + Mark-to-Market P&L Chart */}
      {simData && simData.frames.length > 0 && (
        <SimulatedButterflyChart
          frames={simData.frames}
          currentIndex={currentIdx}
          entryFrameIndex={simData.entry_frame_index}
          onSeekIndex={(idx) => {
            setIsPlaying(false);
            setCurrentIdx(idx);
          }}
        />
      )}
    </div>
  );
}
