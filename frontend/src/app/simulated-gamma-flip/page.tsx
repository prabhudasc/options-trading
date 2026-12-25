"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowLeftRight,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  FastForward,
  Flag,
  Info,
  LineChart,
  Loader2,
  Pause,
  Play,
  RotateCcw,
  ShieldCheck,
  SkipBack,
  SkipForward,
  Target,
  XCircle,
} from "lucide-react";
import {
  GAMMA_FLIP_DELTA_TIERS,
  GAMMA_FLIP_RISK_CAPS,
  GAMMA_FLIP_WINDOWS,
  useGammaFlipConfig,
} from "@/components/GammaFlipControlsBar";
import { SimulatedGammaFlipChart } from "@/components/SimulatedGammaFlipChart";
import { TradingDatePicker, getLastTradingDayBefore } from "@/components/TradingDatePicker";
import { getTodayCstDate } from "@/lib/timezone";
import type {
  GammaFlipCandidate,
  GammaFlipDeltaTier,
  GammaFlipExitReason,
  GammaFlipSideMode,
  GammaFlipSimResponse,
  Last30mGateStatus,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

const SIM_START_OPTIONS = [
  { value: "08:45", label: "08:45 CST (10m Pre-Window)" },
  { value: "08:30", label: "08:30 CST (Market Open)" },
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

function exitBadgeClass(reason: GammaFlipExitReason | null | undefined): string {
  if (reason === "TAKE_PROFIT" || reason === "TRAILING_STOP") {
    return "border-emerald-400/50 bg-emerald-500/20 text-emerald-200";
  }
  if (reason === "STOP_LOSS") {
    return "border-rose-400/50 bg-rose-500/20 text-rose-200";
  }
  return "border-amber-400/50 bg-amber-500/20 text-amber-200";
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

export default function SimulatedGammaFlipPage() {
  const { config, updateConfig } = useGammaFlipConfig();
  const todayCst = useMemo(() => getTodayCstDate(), []);

  const [selectedDate, setSelectedDate] = useState<string>(() => getLastTradingDayBefore(todayCst));
  const [availableDates, setAvailableDates] = useState<string[]>([]);
  const [startTime, setStartTime] = useState<string>("08:45");
  const [enforceKillSwitch, setEnforceKillSwitch] = useState<boolean>(true);

  const [simData, setSimData] = useState<GammaFlipSimResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [currentIdx, setCurrentIdx] = useState<number>(0);
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [speed, setSpeed] = useState<ReplaySpeed>("15x");
  const [copiedTicket, setCopiedTicket] = useState<boolean>(false);

  // Hydrate date from query string (?date=YYYY-MM-DD) or latest available cached session
  useEffect(() => {
    let active = true;
    const urlDate =
      typeof window !== "undefined"
        ? new URLSearchParams(window.location.search).get("date")
        : null;
    if (urlDate && /^\d{4}-\d{2}-\d{2}$/.test(urlDate)) {
      setSelectedDate(urlDate);
    }

    const loadDates = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/gamma-flip/simulate/dates?ticker=SPX`);
        if (!res.ok) return;
        const json = (await res.json()) as {
          available_dates?: string[];
          latest_date?: string | null;
        };
        if (!active) return;
        const dates = json.available_dates ?? [];
        setAvailableDates(dates);
        if (!urlDate && json.latest_date) {
          setSelectedDate(json.latest_date);
        }
      } catch {
        // Non-fatal
      }
    };
    void loadDates();
    return () => {
      active = false;
    };
  }, []);

  const maxDate = useMemo(() => {
    if (availableDates.length > 0 && availableDates[0] > todayCst) return availableDates[0];
    return todayCst;
  }, [availableDates, todayCst]);

  const runSimulation = useCallback(
    async (overrideDate?: string) => {
      const targetDate = overrideDate ?? selectedDate;
      setIsPlaying(false);
      setLoading(true);
      setError(null);
      try {
        const res = await fetch(`${API_BASE}/api/gamma-flip/simulate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ticker: "SPX",
            date: targetDate,
            window_start_cst: config.windowStart,
            window_end_cst: config.windowEnd,
            start_time_cst: startTime,
            min_vix: config.minVix,
            delta_tier: config.deltaTier,
            max_entry_ask: config.maxEntryAsk,
            side_mode: config.sideMode,
            max_spread_pct: config.maxSpreadPct,
            require_vix_gate: config.requireVixGate,
            require_liquidity_guard: config.requireLiquidityGuard,
            require_fresh_flip: config.requireFreshFlip,
            require_strong_close: config.requireStrongClose,
            require_wall_room: config.requireWallRoom,
            skip_fomc: config.skipFomc,
            require_active_open: config.requireActiveOpen,
            require_pos_gex_iv_guard: config.requirePosGexIvGuard,
            require_range_extreme: config.requireRangeExtreme,
            require_below_50dma: config.requireBelow50Dma,
            fill_delay_minutes: config.fillDelayMinutes,
            enforce_kill_switch: enforceKillSwitch,
          }),
        });
        if (!res.ok) {
          let detail = `Simulation HTTP ${res.status}`;
          try {
            const errJson = (await res.json()) as { detail?: string };
            if (errJson?.detail) detail = errJson.detail;
          } catch {
            // Keep HTTP status message
          }
          throw new Error(detail);
        }
        const json = (await res.json()) as GammaFlipSimResponse;
        setSimData(json);
        if (json.available_dates?.length) setAvailableDates(json.available_dates);
        setCurrentIdx(0);
        setIsPlaying(json.frames.length > 1);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to run simulation.");
      } finally {
        setLoading(false);
      }
    },
    [selectedDate, startTime, config, enforceKillSwitch]
  );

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
        if (next >= lastIdx) setIsPlaying(false);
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
    const match = simData.frames.findIndex((f) => f.time_cst >= simData.window_start_cst);
    return match >= 0 ? match : 0;
  }, [simData]);

  const exitJumpIndex = useMemo(() => {
    if (!simData || simData.frames.length === 0) return 0;
    if (simData.exit_frame_index != null) return simData.exit_frame_index;
    return simData.frames.length - 1;
  }, [simData]);

  const activePosition = currentFrame?.position ?? null;
  const activeTicket: GammaFlipCandidate | null =
    activePosition?.ticket ?? currentFrame?.recommendation ?? null;

  const handleCopyTicket = async () => {
    if (!activeTicket?.order_ticket_text) return;
    try {
      await navigator.clipboard.writeText(activeTicket.order_ticket_text);
      setCopiedTicket(true);
      setTimeout(() => setCopiedTicket(false), 2000);
    } catch {
      // Ignore
    }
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

  const windowKey = `${config.windowStart}-${config.windowEnd}`;

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <FastForward className="h-5 w-5 text-sky-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Simulated Dealer Gamma-Flip Core Scalp — Minute-by-Minute Replay
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Replay any historical 1-minute SPX session (2022–2026): inspect all 6 protective gates,
            zero-lookahead 45Δ fill (+{config.fillDelayMinutes}m), live Trail arming (+40% → 20% dd
            / +15% floor), strict -35% SL, +150% TP, and 45m Time Stop.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/gamma-flip"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-500/50 hover:text-white transition-colors"
          >
            <ArrowLeftRight className="h-3.5 w-3.5 text-sky-400" />
            Live Scalp Desk
          </Link>
          <Link
            href="/historical-gamma-flip"
            className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
          >
            <LineChart className="h-3.5 w-3.5" />
            Historical (5-Yr)
          </Link>
        </div>
      </div>

      {/* Simulation Controls */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3.5 space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-1.5">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
              Trading Date
            </span>
            <TradingDatePicker
              value={selectedDate}
              onChange={setSelectedDate}
              maxDate={maxDate}
            />
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
              Cutoff
            </span>
            <select
              aria-label="Simulation Cutoff Window CST"
              value={
                GAMMA_FLIP_WINDOWS.some((w) => w.key === windowKey) ? windowKey : "08:55-11:00"
              }
              onChange={(e) => {
                const found = GAMMA_FLIP_WINDOWS.find((w) => w.key === e.target.value);
                if (found) updateConfig({ windowStart: found.start, windowEnd: found.end });
              }}
              className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200 focus:border-sky-500 focus:outline-none"
            >
              {GAMMA_FLIP_WINDOWS.map((w) => (
                <option key={w.key} value={w.key}>
                  {w.label}
                </option>
              ))}
            </select>
          </div>

          <label className="inline-flex items-center gap-1.5 rounded-md border border-slate-800 bg-[#070b11] px-2.5 py-1 text-[11px] text-slate-200 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={enforceKillSwitch}
              onChange={(e) => setEnforceKillSwitch(e.target.checked)}
              className="accent-emerald-500"
            />
            <span>Rolling 10t Kill Switch</span>
          </label>

          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
              Risk Cap
            </span>
            <div className="flex flex-wrap rounded-md border border-slate-800 bg-[#070b11] p-0.5">
              {GAMMA_FLIP_RISK_CAPS.map((cap) => {
                const active =
                  cap.value === null
                    ? config.maxEntryAsk === null
                    : config.maxEntryAsk === cap.value;
                return (
                  <button
                    key={cap.label}
                    type="button"
                    onClick={() => updateConfig({ maxEntryAsk: cap.value })}
                    className={`rounded px-2 py-1 text-[11px] font-semibold transition-colors ${
                      active
                        ? cap.value === 15
                          ? "bg-amber-500/20 text-amber-300 ring-1 ring-inset ring-amber-500/40"
                          : "bg-sky-500/20 text-sky-300 ring-1 ring-inset ring-sky-500/35"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {cap.value === null ? "Uncapped" : `$${cap.value} Cap`}
                  </button>
                );
              })}
            </div>
          </div>

          <button
            type="button"
            disabled={loading}
            onClick={() => void runSimulation()}
            className="ml-auto inline-flex items-center gap-1.5 rounded-md border border-emerald-500/50 bg-emerald-500/20 px-4 py-1.5 text-xs font-bold text-emerald-200 hover:bg-emerald-500/30 disabled:opacity-50 transition-colors"
          >
            {loading ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Play className="h-3.5 w-3.5 fill-current" />
            )}
            {loading ? "Loading Replay..." : "Run Simulation"}
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-3 border-t border-slate-800/80 pt-2">
          <div className="flex items-center gap-1.5">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
              Delta Tier
            </span>
            <select
              aria-label="Simulation Delta Tier"
              value={config.deltaTier}
              onChange={(e) => updateConfig({ deltaTier: e.target.value as GammaFlipDeltaTier })}
              className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200"
            >
              {GAMMA_FLIP_DELTA_TIERS.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </select>
          </div>

          <div className="flex items-center gap-1.5">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
              Min VIX
            </span>
            <select
              aria-label="Simulation Min VIX"
              value={config.requireVixGate ? String(config.minVix) : "OFF"}
              onChange={(e) => {
                if (e.target.value === "OFF") updateConfig({ requireVixGate: false });
                else updateConfig({ requireVixGate: true, minVix: Number(e.target.value) });
              }}
              className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200"
            >
              <option value="16">VIX ≥ 16 (Core)</option>
              <option value="18">VIX ≥ 18</option>
              <option value="20">VIX ≥ 20</option>
              <option value="OFF">Off</option>
            </select>
          </div>

          <div className="flex items-center gap-1.5">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
              Side
            </span>
            <select
              aria-label="Simulation Side Mode"
              value={config.sideMode}
              onChange={(e) => updateConfig({ sideMode: e.target.value as GammaFlipSideMode })}
              className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200"
            >
              <option value="BOTH">Both (1st Cross)</option>
              <option value="CALL_ONLY">Calls Only</option>
              <option value="PUT_ONLY">Puts Only</option>
            </select>
          </div>

          <div className="flex items-center gap-1.5">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
              Start Replay
            </span>
            <select
              aria-label="Replay Start Time CST"
              value={startTime}
              onChange={(e) => setStartTime(e.target.value)}
              className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200"
            >
              {SIM_START_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </div>

          <div className="flex items-center gap-1.5">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
              Fill Delay
            </span>
            <select
              aria-label="Simulation Fill Delay"
              value={config.fillDelayMinutes}
              onChange={(e) => updateConfig({ fillDelayMinutes: Number(e.target.value) })}
              className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200"
            >
              <option value={0}>+0m Bar Close</option>
              <option value={1}>+1m Realistic</option>
              <option value={2}>+2m Conservative</option>
            </select>
          </div>

          <span className="ml-auto rounded border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 font-mono-num text-[10px] font-semibold text-sky-300">
            Locked: -35% SL • Trail +40%/20% (+15% flr) • +150% TP • 45m
          </span>
        </div>

        {/* Row 3: Sniper Pack v2 Guard Pills */}
        <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-800/80 pt-2">
          <span className="text-[10px] font-bold uppercase tracking-wider text-amber-300/90 mr-1">
            Sniper Pack v2 Guards
          </span>
          <button
            type="button"
            onClick={() => updateConfig({ requireBelow50Dma: !config.requireBelow50Dma })}
            className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
              config.requireBelow50Dma
                ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                : "border-slate-700 bg-[#070b11] text-slate-400"
            }`}
          >
            Prior Close ≤ 50-DMA
          </button>
          <button
            type="button"
            onClick={() => updateConfig({ skipFomc: !config.skipFomc })}
            className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
              config.skipFomc
                ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                : "border-slate-700 bg-[#070b11] text-slate-400"
            }`}
          >
            Skip FOMC
          </button>
          <button
            type="button"
            onClick={() => updateConfig({ requireRangeExtreme: !config.requireRangeExtreme })}
            className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
              config.requireRangeExtreme
                ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                : "border-slate-700 bg-[#070b11] text-slate-400"
            }`}
          >
            Range Extreme (≥90%)
          </button>
          <button
            type="button"
            onClick={() => updateConfig({ requireActiveOpen: !config.requireActiveOpen })}
            className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
              config.requireActiveOpen
                ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                : "border-slate-700 bg-[#070b11] text-slate-400"
            }`}
          >
            Active Open (≥0.50 EM)
          </button>
          <button
            type="button"
            onClick={() => updateConfig({ requirePosGexIvGuard: !config.requirePosGexIvGuard })}
            className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
              config.requirePosGexIvGuard
                ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                : "border-slate-700 bg-[#070b11] text-slate-400"
            }`}
          >
            Pos-GEX IV Guard (≤1.35×)
          </button>
          <button
            type="button"
            onClick={() => updateConfig({ requireFreshFlip: !config.requireFreshFlip })}
            className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
              config.requireFreshFlip
                ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                : "border-slate-700 bg-[#070b11] text-slate-400"
            }`}
          >
            Fresh Flip (0 Pre-08:55)
          </button>
          <button
            type="button"
            onClick={() => updateConfig({ requireStrongClose: !config.requireStrongClose })}
            className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
              config.requireStrongClose
                ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                : "border-slate-700 bg-[#070b11] text-slate-400"
            }`}
          >
            Strong Close (≥70%)
          </button>
          <button
            type="button"
            onClick={() => updateConfig({ requireWallRoom: !config.requireWallRoom })}
            className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
              config.requireWallRoom
                ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                : "border-slate-700 bg-[#070b11] text-slate-400"
            }`}
          >
            Wall Room (≥0.35 EM)
          </button>
          <button
            type="button"
            onClick={() =>
              updateConfig({
                requireLiquidityGuard: !config.requireLiquidityGuard,
                maxSpreadPct: 0.05,
              })
            }
            className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
              config.requireLiquidityGuard
                ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                : "border-slate-700 bg-[#070b11] text-slate-400"
            }`}
          >
            Tight Spread (≤{Math.round(config.maxSpreadPct * 100)}%)
          </button>
        </div>
      </section>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-xs text-rose-300 flex items-center gap-2">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {!simData && !loading && !error && (
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-8 text-center space-y-2">
          <ArrowLeftRight className="h-6 w-6 text-sky-400 mx-auto" />
          <div className="text-sm font-bold text-slate-200">
            Select a Trading Date &amp; Click &ldquo;Run Simulation&rdquo;
          </div>
          <p className="text-xs text-slate-400 max-w-xl mx-auto">
            Replays full 1-minute SPX bars, Dealer Gamma Flip trajectory, EMA9/ATR14 impulse cross,
            zero-lookahead 45Δ fill, real-time Trail arming &amp; strict -35% SL / +150% TP / 45m
            Time Stop exits. Click any trade in Historical (5-Yr) to jump directly into its replay.
          </p>
        </div>
      )}

      {simData && currentFrame && (
        <>
          {/* Playback Bar */}
          <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => {
                    if (currentIdx >= simData.frames.length - 1) setCurrentIdx(0);
                    setIsPlaying((p) => !p);
                  }}
                  className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/15 px-3 py-1 text-xs font-bold text-sky-200 hover:bg-sky-500/25"
                >
                  {isPlaying ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                  {isPlaying ? "Pause" : "Play"}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setIsPlaying(false);
                    setCurrentIdx((i) => Math.max(0, i - 1));
                  }}
                  title="Step Back 1 Minute"
                  className="rounded border border-slate-700 bg-[#070b11] p-1.5 text-slate-300 hover:text-white"
                >
                  <SkipBack className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setIsPlaying(false);
                    setCurrentIdx((i) => Math.min(simData.frames.length - 1, i + 1));
                  }}
                  title="Step Forward 1 Minute"
                  className="rounded border border-slate-700 bg-[#070b11] p-1.5 text-slate-300 hover:text-white"
                >
                  <SkipForward className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setIsPlaying(false);
                    setCurrentIdx(0);
                  }}
                  title="Reset Replay"
                  className="rounded border border-slate-700 bg-[#070b11] p-1.5 text-slate-300 hover:text-white"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                </button>

                <div className="ml-1 inline-flex rounded border border-slate-800 bg-[#070b11] p-0.5">
                  {REPLAY_SPEEDS.map((sp) => (
                    <button
                      key={sp}
                      type="button"
                      onClick={() => setSpeed(sp)}
                      className={`rounded px-2 py-0.5 font-mono-num text-[11px] font-semibold ${
                        speed === sp
                          ? "bg-sky-500/20 text-sky-300"
                          : "text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      {sp}
                    </button>
                  ))}
                </div>

                <button
                  type="button"
                  onClick={() => {
                    setIsPlaying(false);
                    setCurrentIdx(entryJumpIndex);
                  }}
                  className="inline-flex items-center gap-1 rounded border border-sky-500/35 bg-sky-500/10 px-2.5 py-1 text-[11px] font-semibold text-sky-300 hover:bg-sky-500/20"
                >
                  <Target className="h-3 w-3" />
                  {simData.triggered ? "Jump to Fill" : "Jump to Window"}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setIsPlaying(false);
                    setCurrentIdx(exitJumpIndex);
                  }}
                  className="inline-flex items-center gap-1 rounded border border-emerald-500/35 bg-emerald-500/10 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/20"
                >
                  <Flag className="h-3 w-3" />
                  {simData.triggered ? "Jump to Exit" : "Jump to End"}
                </button>
              </div>

              <div className="flex flex-wrap items-center gap-2 font-mono-num text-xs">
                <span className="font-bold text-white">
                  {simData.date} • {currentFrame.time_cst}
                </span>
                <span className="text-slate-400">
                  Bar {currentIdx + 1} / {simData.total_frames}
                </span>
                {simData.triggered && simData.final_natural_pnl != null ? (
                  <>
                    {simData.exit_reason && (
                      <span
                        className={`rounded border px-2 py-0.5 text-[10px] font-bold uppercase ${exitBadgeClass(
                          simData.exit_reason
                        )}`}
                      >
                        {simData.exit_reason.replace("_", " ")} • {simData.hold_minutes ?? 0}m
                      </span>
                    )}
                    <span
                      className={`rounded border px-2 py-0.5 font-bold ${
                        simData.final_natural_pnl >= 0
                          ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                          : "border-rose-500/40 bg-rose-500/15 text-rose-300"
                      }`}
                    >
                      Scalp P&amp;L: {fmtSignedUsd(simData.final_natural_pnl)}
                    </span>
                  </>
                ) : (
                  <span className="rounded border border-slate-700 bg-slate-800/60 px-2 py-0.5 text-slate-300">
                    No Trigger Today
                  </span>
                )}
              </div>
            </div>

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
          </section>

          {/* Chart with Entry & Exit Vertical Markers */}
          <SimulatedGammaFlipChart
            frames={simData.frames}
            currentIndex={currentIdx}
            entryFrameIndex={simData.entry_frame_index}
            exitFrameIndex={simData.exit_frame_index}
            exitReason={simData.exit_reason}
            onSeekIndex={(idx) => {
              setIsPlaying(false);
              setCurrentIdx(idx);
            }}
          />

          {/* Current Frame Readiness Banner */}
          <section className={`rounded-lg border p-3.5 space-y-2.5 ${readinessBannerStyle}`}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="flex items-center gap-2">
                  <span className="rounded border border-current/35 px-2 py-0.5 font-mono-num text-[10px] font-bold uppercase">
                    {currentFrame.readiness.replaceAll("_", " ")}
                  </span>
                  <span className="font-mono-num text-[11px] opacity-85">
                    {simData.date} • {currentFrame.time_cst}
                  </span>
                </div>
                <h2 className="mt-1 text-sm font-bold text-white">{currentFrame.headline}</h2>
                <p className="text-xs opacity-90">{currentFrame.subheadline}</p>
              </div>
              <div className="grid grid-cols-3 gap-2 font-mono-num text-xs sm:grid-cols-6">
                <div className="rounded border border-slate-800/80 bg-[#070b11]/90 px-2.5 py-1.5">
                  <div className="text-[9px] text-slate-500 uppercase">SPX</div>
                  <div className="font-bold text-white">{currentFrame.spot.toFixed(2)}</div>
                </div>
                <div className="rounded border border-amber-500/30 bg-[#070b11]/90 px-2.5 py-1.5">
                  <div className="text-[9px] text-amber-300 uppercase">GFlip</div>
                  <div className="font-bold text-amber-300">
                    {currentFrame.gamma_flip.toFixed(1)}
                  </div>
                </div>
                <div className="rounded border border-slate-800/80 bg-[#070b11]/90 px-2.5 py-1.5">
                  <div className="text-[9px] text-slate-500 uppercase">VIX</div>
                  <div className="font-bold text-emerald-300">{currentFrame.vix.toFixed(2)}</div>
                </div>
                <div className="rounded border border-slate-800/80 bg-[#070b11]/90 px-2.5 py-1.5">
                  <div className="text-[9px] text-slate-500 uppercase">EMA9</div>
                  <div className="font-bold text-violet-300">{currentFrame.ema9.toFixed(1)}</div>
                </div>
                <div className="rounded border border-slate-800/80 bg-[#070b11]/90 px-2.5 py-1.5">
                  <div className="text-[9px] text-slate-500 uppercase">Mom5</div>
                  <div
                    className={`font-bold ${
                      currentFrame.mom5 >= 0 ? "text-emerald-300" : "text-rose-300"
                    }`}
                  >
                    {currentFrame.mom5 >= 0 ? "+" : ""}
                    {currentFrame.mom5.toFixed(1)}p
                  </div>
                </div>
                <div className="rounded border border-slate-800/80 bg-[#070b11]/90 px-2.5 py-1.5">
                  <div className="text-[9px] text-slate-500 uppercase">Net GEX</div>
                  <div className="font-bold text-slate-200">{fmtGex(currentFrame.net_gex)}</div>
                </div>
              </div>
            </div>
          </section>

          {/* 2-Column Dynamic Gates + Active Core Scalp MTM / Closed Summary */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
            {/* Left: 6 Protective Gates */}
            <section className="lg:col-span-6 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-2.5">
              <div className="flex items-center gap-2">
                <ShieldCheck className="h-4 w-4 text-sky-400" />
                <h3 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                  8 Protective Gates — Sniper Pack ({currentFrame.time_cst})
                </h3>
              </div>
              <div className="space-y-2">
                {currentFrame.gates.map((g) => (
                  <div
                    key={g.key}
                    className="rounded-md border border-slate-800/80 bg-[#070b11] p-2.5 flex items-start justify-between gap-2.5"
                  >
                    <div className="flex items-start gap-2 min-w-0">
                      <div className="mt-0.5">{gateIcon(g.status)}</div>
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-xs font-semibold text-slate-100">{g.label}</span>
                          <span className="font-mono-num text-[11px] font-semibold text-sky-300">
                            {g.value}
                          </span>
                        </div>
                        <div className="mt-0.5 text-[11px] text-slate-400 break-words">
                          {g.detail}
                        </div>
                      </div>
                    </div>
                    <span
                      className={`shrink-0 rounded border px-1.5 py-0.5 font-mono-num text-[10px] font-bold ${gateBadgeClass(
                        g.status
                      )}`}
                    >
                      {g.status}
                    </span>
                  </div>
                ))}
              </div>
            </section>

            {/* Right: Core Scalp Position Monitor & Broker Bracket */}
            <section className="lg:col-span-6 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                  {activePosition
                    ? activePosition.status === "CLOSED"
                      ? `Closed Scalp Position (${activePosition.exit_reason?.replace("_", " ") ?? "CLOSED"})`
                      : "Open Core Scalp — Live SL / Trail / 45m Monitor"
                    : "Active Strike Preview"}
                </h3>
                {activeTicket && (
                  <button
                    type="button"
                    onClick={() => void handleCopyTicket()}
                    className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#070b11] px-2 py-1 text-[11px] font-semibold text-slate-200 hover:border-sky-500/50"
                  >
                    {copiedTicket ? (
                      <>
                        <Check className="h-3 w-3 text-emerald-400" /> Copied
                      </>
                    ) : (
                      <>
                        <Copy className="h-3 w-3" /> Copy Ticket
                      </>
                    )}
                  </button>
                )}
              </div>

              {activePosition ? (
                <div className="space-y-3">
                  <div
                    className={`rounded-md border p-3 font-mono-num ${
                      activePosition.unrealized_pnl >= 0
                        ? "border-emerald-500/40 bg-emerald-500/10"
                        : "border-rose-500/40 bg-rose-500/10"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-bold text-white">
                          {activePosition.ticket.right === "C" ? "LONG CALL" : "LONG PUT"}{" "}
                          {fmtStrike(activePosition.ticket.strike)}
                          {activePosition.ticket.right} (
                          {Math.round(Math.abs(activePosition.ticket.delta) * 100)}Δ)
                        </span>
                        <span
                          className={`rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase ${
                            activePosition.trail_armed
                              ? "border-emerald-400/50 bg-emerald-500/20 text-emerald-200"
                              : "border-amber-400/40 bg-amber-500/15 text-amber-200"
                          }`}
                        >
                          {activePosition.trail_armed ? "TRAIL ARMED" : "SL -35%"}
                        </span>
                      </div>
                      <span
                        className={`text-base font-bold ${
                          activePosition.unrealized_pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {fmtSignedUsd(activePosition.unrealized_pnl)} (
                        {activePosition.unrealized_roi_pct >= 0 ? "+" : ""}
                        {activePosition.unrealized_roi_pct.toFixed(1)}%)
                      </span>
                    </div>
                    <div className="mt-1 text-[11px] text-slate-300">
                      Trigger {activePosition.trigger_time_cst} → Filled{" "}
                      {activePosition.entry_time_cst} @ ${activePosition.ticket.ask.toFixed(2)} Ask
                      • SPX {activePosition.entry_spot.toFixed(2)}
                    </div>
                  </div>

                  {/* Live Bracket Telemetry */}
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 font-mono-num text-xs">
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[10px] text-slate-500 uppercase">Current / Peak Bid</div>
                      <div className="mt-0.5 font-bold text-sky-300">
                        ${activePosition.current_mark_bid.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        Peak ${activePosition.peak_bid.toFixed(2)}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[10px] text-slate-500 uppercase">
                        {activePosition.trail_armed ? "Active Trail Stop" : "Active SL (-35%)"}
                      </div>
                      <div
                        className={`mt-0.5 font-bold ${
                          activePosition.trail_armed ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        ${activePosition.active_stop_price.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        Arm ${activePosition.ticket.trail_arm_price.toFixed(2)}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[10px] text-slate-500 uppercase">Hard TP (+150%)</div>
                      <div className="mt-0.5 font-bold text-emerald-300">
                        ${activePosition.ticket.take_profit_price.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        Peak MTM {fmtSignedUsd(activePosition.peak_unrealized_pnl)}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[10px] text-slate-500 uppercase">45m Hold Timer</div>
                      <div className="mt-0.5 font-bold text-white">
                        {activePosition.minutes_held}m / 45m
                      </div>
                      <div className="text-[10px] text-slate-400">
                        {activePosition.status === "CLOSED"
                          ? "Closed"
                          : `${activePosition.minutes_remaining}m left`}
                      </div>
                    </div>
                  </div>

                  {activePosition.status === "CLOSED" &&
                    activePosition.exit_natural_pnl != null &&
                    activePosition.exit_limit_pnl != null && (
                      <div className="rounded-md border border-slate-700 bg-[#070b11] p-3 font-mono-num text-xs flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <div className="text-[10px] uppercase text-slate-400">
                            Closed Core Scalp Summary ({activePosition.exit_reason?.replace("_", " ")})
                          </div>
                          <div className="mt-0.5 text-slate-200">
                            Exited {activePosition.exit_time_cst} @ $
                            {activePosition.exit_bid?.toFixed(2)} Bid • SPX{" "}
                            {activePosition.exit_spot?.toFixed(2)} • Held{" "}
                            {activePosition.minutes_held}m
                          </div>
                        </div>
                        <div className="text-right">
                          <div
                            className={`font-bold ${
                              activePosition.exit_natural_pnl >= 0
                                ? "text-emerald-300"
                                : "text-rose-300"
                            }`}
                          >
                            Natural: {fmtSignedUsd(activePosition.exit_natural_pnl)}
                          </div>
                          <div className="text-sky-300 text-[11px]">
                            Limit: {fmtSignedUsd(activePosition.exit_limit_pnl)}
                          </div>
                        </div>
                      </div>
                    )}
                </div>
              ) : activeTicket ? (
                <div className="space-y-2.5 font-mono-num text-xs">
                  <div className="rounded-md border border-slate-700 bg-[#070b11] p-3 text-slate-200">
                    {activeTicket.order_ticket_text}
                  </div>
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[10px] text-slate-500 uppercase">Ask / Lim</div>
                      <div className="font-bold text-sky-300">
                        ${activeTicket.ask.toFixed(2)} / ${activeTicket.limit_entry.toFixed(2)}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[10px] text-slate-500 uppercase">Strict SL (-35%)</div>
                      <div className="font-bold text-rose-300">
                        ${activeTicket.stop_loss_price.toFixed(2)}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[10px] text-slate-500 uppercase">Trail (+40%)</div>
                      <div className="font-bold text-amber-300">
                        ${activeTicket.trail_arm_price.toFixed(2)}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[10px] text-slate-500 uppercase">TP (+150%)</div>
                      <div className="font-bold text-emerald-300">
                        ${activeTicket.take_profit_price.toFixed(2)}
                      </div>
                    </div>
                  </div>
                </div>
              ) : (
                <div className="rounded-md border border-slate-800 bg-[#070b11] p-6 text-center text-xs text-slate-500">
                  No qualifying option quote at {currentFrame.time_cst}.
                </div>
              )}
            </section>
          </div>
        </>
      )}
    </div>
  );
}
