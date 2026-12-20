"use client";

import { useCallback, useEffect, useState } from "react";
import type { WallBreakSideMode } from "@/types/market";

export interface WallBreakConfig {
  wingWidth: number;
  windowStart: string;
  windowEnd: string;
  sideMode: WallBreakSideMode;
  requireNegGex: boolean;
  requireContango: boolean;
  requireLiquidityGuard: boolean;
  requireSniperPack: boolean;
  requireFreshBreak: boolean;
  confirmBars: number;
  fillDelayMinutes: number;
}

export const DEFAULT_WALL_BREAK_CONFIG: WallBreakConfig = {
  wingWidth: 15,
  windowStart: "12:30",
  windowEnd: "14:30",
  sideMode: "BOTH",
  requireNegGex: true,
  requireContango: true,
  requireLiquidityGuard: true,
  requireSniperPack: true,
  requireFreshBreak: false,
  confirmBars: 1,
  fillDelayMinutes: 1,
};

export const WALL_BREAK_STORAGE_KEY = "zero_dte_wall_break_config_v2";

export const WALL_BREAK_WING_WIDTHS = [
  { w: 15, label: "15-Wide (~$490 risk • Core)" },
  { w: 10, label: "10-Wide (~$370 risk)" },
  { w: 20, label: "20-Wide (~$560 risk)" },
  { w: 25, label: "25-Wide (~$650 risk)" },
];

export const WALL_BREAK_WINDOWS = [
  { key: "12:30-14:30", start: "12:30", end: "14:30", label: "12:30–14:30 CST (Core)" },
  { key: "12:30-14:15", start: "12:30", end: "14:15", label: "12:30–14:15 CST" },
  { key: "13:00-14:30", start: "13:00", end: "14:30", label: "13:00–14:30 CST" },
  { key: "12:00-14:15", start: "12:00", end: "14:15", label: "12:00–14:15 CST" },
];

function readStoredConfig(): WallBreakConfig {
  if (typeof window === "undefined") return DEFAULT_WALL_BREAK_CONFIG;
  try {
    const raw = window.localStorage.getItem(WALL_BREAK_STORAGE_KEY);
    if (!raw) return DEFAULT_WALL_BREAK_CONFIG;
    const parsed = JSON.parse(raw) as Partial<WallBreakConfig>;
    return {
      wingWidth:
        typeof parsed.wingWidth === "number" && [10, 15, 20, 25].includes(parsed.wingWidth)
          ? parsed.wingWidth
          : DEFAULT_WALL_BREAK_CONFIG.wingWidth,
      windowStart:
        typeof parsed.windowStart === "string" && /^\d{2}:\d{2}$/.test(parsed.windowStart)
          ? parsed.windowStart
          : DEFAULT_WALL_BREAK_CONFIG.windowStart,
      windowEnd:
        typeof parsed.windowEnd === "string" && /^\d{2}:\d{2}$/.test(parsed.windowEnd)
          ? parsed.windowEnd
          : DEFAULT_WALL_BREAK_CONFIG.windowEnd,
      sideMode: parsed.sideMode === "PUT_ONLY" ? "PUT_ONLY" : "BOTH",
      requireNegGex:
        typeof parsed.requireNegGex === "boolean"
          ? parsed.requireNegGex
          : DEFAULT_WALL_BREAK_CONFIG.requireNegGex,
      requireContango:
        typeof parsed.requireContango === "boolean"
          ? parsed.requireContango
          : DEFAULT_WALL_BREAK_CONFIG.requireContango,
      requireLiquidityGuard:
        typeof parsed.requireLiquidityGuard === "boolean"
          ? parsed.requireLiquidityGuard
          : DEFAULT_WALL_BREAK_CONFIG.requireLiquidityGuard,
      requireSniperPack:
        typeof parsed.requireSniperPack === "boolean"
          ? parsed.requireSniperPack
          : DEFAULT_WALL_BREAK_CONFIG.requireSniperPack,
      requireFreshBreak:
        typeof parsed.requireFreshBreak === "boolean"
          ? parsed.requireFreshBreak
          : DEFAULT_WALL_BREAK_CONFIG.requireFreshBreak,
      confirmBars:
        typeof parsed.confirmBars === "number" && [1, 2].includes(parsed.confirmBars)
          ? parsed.confirmBars
          : DEFAULT_WALL_BREAK_CONFIG.confirmBars,
      fillDelayMinutes:
        typeof parsed.fillDelayMinutes === "number" && [0, 1, 2].includes(parsed.fillDelayMinutes)
          ? parsed.fillDelayMinutes
          : DEFAULT_WALL_BREAK_CONFIG.fillDelayMinutes,
    };
  } catch {
    return DEFAULT_WALL_BREAK_CONFIG;
  }
}

export function useWallBreakConfig(): {
  config: WallBreakConfig;
  updateConfig: (patch: Partial<WallBreakConfig>) => void;
} {
  const [config, setConfig] = useState<WallBreakConfig>(() => readStoredConfig());

  const updateConfig = useCallback((patch: Partial<WallBreakConfig>) => {
    setConfig((prev) => {
      const next = { ...prev, ...patch };
      try {
        window.localStorage.setItem(WALL_BREAK_STORAGE_KEY, JSON.stringify(next));
      } catch {
        // Ignore storage errors
      }
      return next;
    });
  }, []);

  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === WALL_BREAK_STORAGE_KEY) {
        setConfig(readStoredConfig());
      }
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  return { config, updateConfig };
}

interface WallBreakControlsBarProps {
  config: WallBreakConfig;
  onChange: (patch: Partial<WallBreakConfig>) => void;
  showExecutionTuning?: boolean;
}

export function WallBreakControlsBar({
  config,
  onChange,
  showExecutionTuning = false,
}: WallBreakControlsBarProps) {
  const windowKey = `${config.windowStart}-${config.windowEnd}`;

  return (
    <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3 space-y-2.5">
      {/* Row 1: Wing Width + Window + Side */}
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
            Debit Width
          </span>
          <div className="flex flex-wrap rounded-md border border-slate-800 bg-[#070b11] p-0.5">
            {WALL_BREAK_WING_WIDTHS.map((opt) => (
              <button
                key={opt.w}
                type="button"
                onClick={() => onChange({ wingWidth: opt.w })}
                className={`rounded px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                  config.wingWidth === opt.w
                    ? "bg-sky-500/20 text-sky-300 ring-1 ring-inset ring-sky-500/35"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex items-center gap-1.5">
          <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
            Window
          </span>
          <select
            aria-label="Wall-Break trigger window CST"
            value={
              WALL_BREAK_WINDOWS.some((w) => w.key === windowKey) ? windowKey : "12:30-14:30"
            }
            onChange={(e) => {
              const found = WALL_BREAK_WINDOWS.find((w) => w.key === e.target.value);
              if (found) onChange({ windowStart: found.start, windowEnd: found.end });
            }}
            className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200 focus:border-sky-500 focus:outline-none"
          >
            {WALL_BREAK_WINDOWS.map((w) => (
              <option key={w.key} value={w.key}>
                {w.label}
              </option>
            ))}
          </select>
        </div>

        <div className="flex items-center gap-1.5">
          <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
            Walls
          </span>
          <select
            aria-label="Wall-Break direction mode"
            value={config.sideMode}
            onChange={(e) => onChange({ sideMode: e.target.value as WallBreakSideMode })}
            className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200 focus:border-sky-500 focus:outline-none"
          >
            <option value="BOTH">Both Walls (1st Break)</option>
            <option value="PUT_ONLY">Put Wall Only (Bear Put)</option>
          </select>
        </div>

        {showExecutionTuning && (
          <div className="flex flex-wrap items-center gap-2 ml-auto">
            <div className="flex items-center gap-1.5">
              <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
                Fill Delay
              </span>
              <select
                aria-label="Execution fill delay"
                value={config.fillDelayMinutes}
                onChange={(e) => onChange({ fillDelayMinutes: Number(e.target.value) })}
                className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200 focus:border-sky-500 focus:outline-none"
              >
                <option value={1}>+1m Realistic</option>
                <option value={0}>+0m Instant</option>
                <option value={2}>+2m Conservative</option>
              </select>
            </div>
            <div className="flex items-center gap-1.5">
              <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
                Confirm
              </span>
              <select
                aria-label="Breakout confirmation bars"
                value={config.confirmBars}
                onChange={(e) => onChange({ confirmBars: Number(e.target.value) })}
                className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200 focus:border-sky-500 focus:outline-none"
              >
                <option value={1}>1-Min Break</option>
                <option value={2}>2-Min Confirm</option>
              </select>
            </div>
          </div>
        )}
      </div>

      {/* Row 2: Protective Bad-Trade Gates */}
      <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-800/80 pt-2">
        <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400 mr-1">
          Protective Gates
        </span>
        <button
          type="button"
          onClick={() => onChange({ requireNegGex: !config.requireNegGex })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requireNegGex
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          NEG_GEX Only
        </button>
        <button
          type="button"
          onClick={() => onChange({ requireContango: !config.requireContango })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requireContango
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Contango (VIX1D &lt; VIX)
        </button>
        <button
          type="button"
          onClick={() => onChange({ requireSniperPack: !config.requireSniperPack })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requireSniperPack
              ? "border-amber-400/50 bg-amber-500/15 text-amber-200"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
          title="Pack S Ultra-Sniper: Completed 1m Close + Validated +1m Fill, Bracketing ITM1 Strike, Deep NEG_GEX (-GEX/Spot² ≥ 60), ≤1.10× EM Exhaustion & V-Squeeze Stand-Down"
        >
          Pack S Ultra-Sniper
        </button>
        <button
          type="button"
          onClick={() => onChange({ requireLiquidityGuard: !config.requireLiquidityGuard })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requireLiquidityGuard
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Debit ≤50% &amp; Spread ≤$0.60
        </button>
        <button
          type="button"
          onClick={() => onChange({ requireFreshBreak: !config.requireFreshBreak })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requireFreshBreak
              ? "border-sky-500/45 bg-sky-500/15 text-sky-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Fresh Break (≤20p Past Wall)
        </button>
      </div>
    </section>
  );
}
