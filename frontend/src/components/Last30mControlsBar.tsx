"use client";

import { useCallback, useEffect, useState } from "react";

export interface Last30mStrategyConfig {
  wingWidth: number;
  deltaMin: number;
  deltaMax: number;
  entryTime: string;
  requireGex: boolean;
  requireDayDir: boolean;
  requireWallIntact: boolean;
  requireContango: boolean;
  anchorToWall: boolean;
  skipMonthEnd: boolean;
  requireRushGuard: boolean;
  requireMinCredit: boolean;
  requireVixSurgeGuard: boolean;
  requireBcMiddayTrend: boolean;
  requireBcVolGuard: boolean;
}

export const DEFAULT_LAST30M_CONFIG: Last30mStrategyConfig = {
  wingWidth: 10,
  deltaMin: 0.25,
  deltaMax: 0.35,
  entryTime: "14:30",
  requireGex: true,
  requireDayDir: true,
  requireWallIntact: true,
  requireContango: false,
  anchorToWall: false,
  skipMonthEnd: true,
  requireRushGuard: true,
  requireMinCredit: true,
  requireVixSurgeGuard: true,
  requireBcMiddayTrend: true,
  requireBcVolGuard: true,
};

export const LAST30M_CONFIG_STORAGE_KEY = "zero_dte_last30m_config_v3";

export const DELTA_PRESETS: Array<{ label: string; min: number; max: number }> = [
  { label: "25–35Δ (Core)", min: 0.25, max: 0.35 },
  { label: "25–38Δ", min: 0.25, max: 0.38 },
  { label: "30–42Δ", min: 0.3, max: 0.42 },
  { label: "15–25Δ (Safe)", min: 0.15, max: 0.25 },
];

export const ENTRY_TIMES = ["14:15", "14:20", "14:25", "14:28", "14:30", "14:32"];

function readStoredConfig(): Last30mStrategyConfig {
  if (typeof window === "undefined") return DEFAULT_LAST30M_CONFIG;
  try {
    const raw = window.localStorage.getItem(LAST30M_CONFIG_STORAGE_KEY);
    if (!raw) return DEFAULT_LAST30M_CONFIG;
    const parsed = JSON.parse(raw) as Partial<Last30mStrategyConfig>;
    return {
      wingWidth:
        typeof parsed.wingWidth === "number" && [5, 10, 15].includes(parsed.wingWidth)
          ? parsed.wingWidth
          : DEFAULT_LAST30M_CONFIG.wingWidth,
      deltaMin:
        typeof parsed.deltaMin === "number" && parsed.deltaMin >= 0.05 && parsed.deltaMin <= 0.45
          ? parsed.deltaMin
          : DEFAULT_LAST30M_CONFIG.deltaMin,
      deltaMax:
        typeof parsed.deltaMax === "number" && parsed.deltaMax >= 0.1 && parsed.deltaMax <= 0.49
          ? parsed.deltaMax
          : DEFAULT_LAST30M_CONFIG.deltaMax,
      entryTime:
        typeof parsed.entryTime === "string" && ENTRY_TIMES.includes(parsed.entryTime)
          ? parsed.entryTime
          : DEFAULT_LAST30M_CONFIG.entryTime,
      requireGex:
        typeof parsed.requireGex === "boolean"
          ? parsed.requireGex
          : DEFAULT_LAST30M_CONFIG.requireGex,
      requireDayDir:
        typeof parsed.requireDayDir === "boolean"
          ? parsed.requireDayDir
          : DEFAULT_LAST30M_CONFIG.requireDayDir,
      requireWallIntact:
        typeof parsed.requireWallIntact === "boolean"
          ? parsed.requireWallIntact
          : DEFAULT_LAST30M_CONFIG.requireWallIntact,
      requireContango:
        typeof parsed.requireContango === "boolean"
          ? parsed.requireContango
          : DEFAULT_LAST30M_CONFIG.requireContango,
      anchorToWall:
        typeof parsed.anchorToWall === "boolean"
          ? parsed.anchorToWall
          : DEFAULT_LAST30M_CONFIG.anchorToWall,
      skipMonthEnd:
        typeof parsed.skipMonthEnd === "boolean"
          ? parsed.skipMonthEnd
          : DEFAULT_LAST30M_CONFIG.skipMonthEnd,
      requireRushGuard:
        typeof parsed.requireRushGuard === "boolean"
          ? parsed.requireRushGuard
          : DEFAULT_LAST30M_CONFIG.requireRushGuard,
      requireMinCredit:
        typeof parsed.requireMinCredit === "boolean"
          ? parsed.requireMinCredit
          : DEFAULT_LAST30M_CONFIG.requireMinCredit,
      requireVixSurgeGuard:
        typeof parsed.requireVixSurgeGuard === "boolean"
          ? parsed.requireVixSurgeGuard
          : DEFAULT_LAST30M_CONFIG.requireVixSurgeGuard,
      requireBcMiddayTrend:
        typeof parsed.requireBcMiddayTrend === "boolean"
          ? parsed.requireBcMiddayTrend
          : DEFAULT_LAST30M_CONFIG.requireBcMiddayTrend,
      requireBcVolGuard:
        typeof parsed.requireBcVolGuard === "boolean"
          ? parsed.requireBcVolGuard
          : DEFAULT_LAST30M_CONFIG.requireBcVolGuard,
    };
  } catch {
    return DEFAULT_LAST30M_CONFIG;
  }
}

export function useLast30mConfig(): {
  config: Last30mStrategyConfig;
  updateConfig: (patch: Partial<Last30mStrategyConfig>) => void;
} {
  const [config, setConfig] = useState<Last30mStrategyConfig>(() => readStoredConfig());

  const updateConfig = useCallback((patch: Partial<Last30mStrategyConfig>) => {
    setConfig((prev) => {
      const next = { ...prev, ...patch };
      try {
        window.localStorage.setItem(LAST30M_CONFIG_STORAGE_KEY, JSON.stringify(next));
      } catch {
        // Ignore storage quota / private mode errors
      }
      return next;
    });
  }, []);

  // Keep multiple open browser tabs in sync
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === LAST30M_CONFIG_STORAGE_KEY) {
        setConfig(readStoredConfig());
      }
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  return { config, updateConfig };
}

interface Last30mControlsBarProps {
  config: Last30mStrategyConfig;
  onChange: (patch: Partial<Last30mStrategyConfig>) => void;
}

export function Last30mControlsBar({ config, onChange }: Last30mControlsBarProps) {
  return (
    <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3 flex flex-wrap items-center gap-3">
      {/* Wing Width Selector */}
      <div className="flex items-center gap-1.5">
        <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
          Wing Width
        </span>
        <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
          {[
            { w: 10, label: "10-Wide (~$1.60–$1.90)" },
            { w: 5, label: "5-Wide (~$1.10–$1.30)" },
            { w: 15, label: "15-Wide" },
          ].map((opt) => (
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

      {/* Delta Band Selector */}
      <div className="flex items-center gap-1.5">
        <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
          Target Δ
        </span>
        <select
          aria-label="Target delta band"
          value={`${config.deltaMin}-${config.deltaMax}`}
          onChange={(e) => {
            const [lo, hi] = e.target.value.split("-").map(Number);
            onChange({ deltaMin: lo, deltaMax: hi });
          }}
          className="rounded-md border border-slate-800 bg-[#070b11] px-2.5 py-1 text-xs font-mono-num text-slate-200 focus:border-sky-500 focus:outline-none"
        >
          {DELTA_PRESETS.map((dp) => (
            <option key={dp.label} value={`${dp.min}-${dp.max}`}>
              {dp.label}
            </option>
          ))}
        </select>
      </div>

      {/* Entry Time CST */}
      <div className="flex items-center gap-1.5">
        <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
          Entry CST
        </span>
        <select
          aria-label="Entry time CST"
          value={config.entryTime}
          onChange={(e) => onChange({ entryTime: e.target.value })}
          className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200 focus:border-sky-500 focus:outline-none"
        >
          {ENTRY_TIMES.map((t) => (
            <option key={t} value={t}>
              {t} CST
            </option>
          ))}
        </select>
      </div>

      {/* Structural Rule Toggles */}
      <div className="flex flex-wrap items-center gap-1.5 ml-auto">
        {[
          {
            label: "GEX Align",
            active: config.requireGex,
            onClick: () => onChange({ requireGex: !config.requireGex }),
          },
          {
            label: "Day Confirm",
            active: config.requireDayDir,
            onClick: () => onChange({ requireDayDir: !config.requireDayDir }),
          },
          {
            label: "Wall Intact",
            active: config.requireWallIntact,
            onClick: () => onChange({ requireWallIntact: !config.requireWallIntact }),
          },
          {
            label: "Skip Month-End",
            active: config.skipMonthEnd,
            onClick: () => onChange({ skipMonthEnd: !config.skipMonthEnd }),
          },
          {
            label: "15m Rush ≤ +10p",
            active: config.requireRushGuard,
            onClick: () => onChange({ requireRushGuard: !config.requireRushGuard }),
          },
          {
            label: "Min Cr ≥ 10% BC / 11% BP",
            active: config.requireMinCredit,
            onClick: () => onChange({ requireMinCredit: !config.requireMinCredit }),
          },
          {
            label: "30m VIX ≤ +0.30",
            active: config.requireVixSurgeGuard,
            onClick: () => onChange({ requireVixSurgeGuard: !config.requireVixSurgeGuard }),
          },
          {
            label: "BC Midday > -0.10%",
            active: config.requireBcMiddayTrend,
            onClick: () => onChange({ requireBcMiddayTrend: !config.requireBcMiddayTrend }),
          },
          {
            label: "BC VIX1D/VIX < 1.05",
            active: config.requireBcVolGuard,
            onClick: () => onChange({ requireBcVolGuard: !config.requireBcVolGuard }),
          },
          {
            label: "Contango (VIX1D < VIX)",
            active: config.requireContango,
            onClick: () => onChange({ requireContango: !config.requireContango }),
          },
          {
            label: "Wall-Anchored Strikes",
            active: config.anchorToWall,
            onClick: () => onChange({ anchorToWall: !config.anchorToWall }),
          },
        ].map((pill) => (
          <button
            key={pill.label}
            type="button"
            onClick={pill.onClick}
            className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
              pill.active
                ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
            }`}
          >
            {pill.label}
          </button>
        ))}
      </div>
    </section>
  );
}
