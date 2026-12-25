"use client";

import { useCallback, useEffect, useState } from "react";

export interface MiddayButterflyConfig {
  wingWidth: number;
  entryTime: string;
  requirePosGex: boolean;
  requireContango: boolean;
  skipWednesday: boolean;
  skipThursday: boolean;
  skipMonthEnd: boolean;
  skipExtendedHodRally: boolean;
  requireInside0dteWalls: boolean;
  skipSteepWingSmile: boolean;
  skipLowVixHodCreep: boolean;
  skipOverboughtLowVix: boolean;
}

export const DEFAULT_MIDDAY_BUTTERFLY_CONFIG: MiddayButterflyConfig = {
  wingWidth: 20,
  entryTime: "12:00",
  requirePosGex: true,
  requireContango: true,
  skipWednesday: true,
  skipThursday: true,
  skipMonthEnd: true,
  skipExtendedHodRally: true,
  requireInside0dteWalls: true,
  skipSteepWingSmile: true,
  skipLowVixHodCreep: true,
  skipOverboughtLowVix: true,
};

export const MIDDAY_BUTTERFLY_STORAGE_KEY = "zero_dte_midday_butterfly_config_v3";

// Strict entry bounds: avoid entering before 11:45 AM or after 12:45 PM CST
export const BUTTERFLY_ENTRY_TIMES = ["11:45", "12:00", "12:15", "12:30", "12:45"];
export const BUTTERFLY_WING_WIDTHS = [
  { w: 20, label: "20-Wide (~$850 risk • Core)" },
  { w: 15, label: "15-Wide (~$515 risk)" },
  { w: 25, label: "25-Wide (~$1,240 risk)" },
  { w: 10, label: "10-Wide (~$250 risk)" },
];

function readStoredConfig(): MiddayButterflyConfig {
  if (typeof window === "undefined") return DEFAULT_MIDDAY_BUTTERFLY_CONFIG;
  try {
    const raw = window.localStorage.getItem(MIDDAY_BUTTERFLY_STORAGE_KEY);
    if (!raw) return DEFAULT_MIDDAY_BUTTERFLY_CONFIG;
    const parsed = JSON.parse(raw) as Partial<MiddayButterflyConfig>;
    return {
      wingWidth:
        typeof parsed.wingWidth === "number" && [10, 15, 20, 25, 30].includes(parsed.wingWidth)
          ? parsed.wingWidth
          : DEFAULT_MIDDAY_BUTTERFLY_CONFIG.wingWidth,
      entryTime:
        typeof parsed.entryTime === "string" && BUTTERFLY_ENTRY_TIMES.includes(parsed.entryTime)
          ? parsed.entryTime
          : DEFAULT_MIDDAY_BUTTERFLY_CONFIG.entryTime,
      requirePosGex:
        typeof parsed.requirePosGex === "boolean"
          ? parsed.requirePosGex
          : DEFAULT_MIDDAY_BUTTERFLY_CONFIG.requirePosGex,
      requireContango:
        typeof parsed.requireContango === "boolean"
          ? parsed.requireContango
          : DEFAULT_MIDDAY_BUTTERFLY_CONFIG.requireContango,
      skipWednesday:
        typeof parsed.skipWednesday === "boolean"
          ? parsed.skipWednesday
          : DEFAULT_MIDDAY_BUTTERFLY_CONFIG.skipWednesday,
      skipThursday:
        typeof parsed.skipThursday === "boolean"
          ? parsed.skipThursday
          : DEFAULT_MIDDAY_BUTTERFLY_CONFIG.skipThursday,
      skipMonthEnd:
        typeof parsed.skipMonthEnd === "boolean"
          ? parsed.skipMonthEnd
          : DEFAULT_MIDDAY_BUTTERFLY_CONFIG.skipMonthEnd,
      skipExtendedHodRally:
        typeof parsed.skipExtendedHodRally === "boolean"
          ? parsed.skipExtendedHodRally
          : DEFAULT_MIDDAY_BUTTERFLY_CONFIG.skipExtendedHodRally,
      requireInside0dteWalls:
        typeof parsed.requireInside0dteWalls === "boolean"
          ? parsed.requireInside0dteWalls
          : DEFAULT_MIDDAY_BUTTERFLY_CONFIG.requireInside0dteWalls,
      skipSteepWingSmile:
        typeof parsed.skipSteepWingSmile === "boolean"
          ? parsed.skipSteepWingSmile
          : DEFAULT_MIDDAY_BUTTERFLY_CONFIG.skipSteepWingSmile,
      skipLowVixHodCreep:
        typeof parsed.skipLowVixHodCreep === "boolean"
          ? parsed.skipLowVixHodCreep
          : DEFAULT_MIDDAY_BUTTERFLY_CONFIG.skipLowVixHodCreep,
      skipOverboughtLowVix:
        typeof parsed.skipOverboughtLowVix === "boolean"
          ? parsed.skipOverboughtLowVix
          : DEFAULT_MIDDAY_BUTTERFLY_CONFIG.skipOverboughtLowVix,
    };
  } catch {
    return DEFAULT_MIDDAY_BUTTERFLY_CONFIG;
  }
}

export function useMiddayButterflyConfig(): {
  config: MiddayButterflyConfig;
  updateConfig: (patch: Partial<MiddayButterflyConfig>) => void;
} {
  const [config, setConfig] = useState<MiddayButterflyConfig>(() => readStoredConfig());

  const updateConfig = useCallback((patch: Partial<MiddayButterflyConfig>) => {
    setConfig((prev) => {
      const next = { ...prev, ...patch };
      try {
        window.localStorage.setItem(MIDDAY_BUTTERFLY_STORAGE_KEY, JSON.stringify(next));
      } catch {
        // Ignore storage errors
      }
      return next;
    });
  }, []);

  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === MIDDAY_BUTTERFLY_STORAGE_KEY) {
        setConfig(readStoredConfig());
      }
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  return { config, updateConfig };
}

interface MiddayButterflyControlsBarProps {
  config: MiddayButterflyConfig;
  onChange: (patch: Partial<MiddayButterflyConfig>) => void;
}

export function MiddayButterflyControlsBar({ config, onChange }: MiddayButterflyControlsBarProps) {
  return (
    <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3 flex flex-wrap items-center gap-3">
      {/* Wing Width Selector */}
      <div className="flex items-center gap-1.5">
        <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
          Wing Width
        </span>
        <div className="flex flex-wrap rounded-md border border-slate-800 bg-[#070b11] p-0.5">
          {BUTTERFLY_WING_WIDTHS.map((opt) => (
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

      {/* Entry Time CST */}
      <div className="flex items-center gap-1.5">
        <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
          Entry CST
        </span>
        <select
          aria-label="Butterfly entry time CST"
          value={config.entryTime}
          onChange={(e) => onChange({ entryTime: e.target.value })}
          className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200 focus:border-sky-500 focus:outline-none"
        >
          {BUTTERFLY_ENTRY_TIMES.map((t) => (
            <option key={t} value={t}>
              {t} CST
            </option>
          ))}
        </select>
      </div>

      {/* Regime Filter Toggles */}
      <div className="flex flex-wrap items-center gap-1.5 ml-auto">
        <button
          type="button"
          onClick={() => onChange({ requirePosGex: !config.requirePosGex })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requirePosGex
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          POS_GEX ≥ +$1.0B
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
          onClick={() => onChange({ skipWednesday: !config.skipWednesday })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.skipWednesday
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Skip Wednesday
        </button>
        <button
          type="button"
          onClick={() => onChange({ skipThursday: !config.skipThursday })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.skipThursday
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Skip Thursday
        </button>
        <button
          type="button"
          onClick={() => onChange({ skipMonthEnd: !config.skipMonthEnd })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.skipMonthEnd
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Skip Month-End
        </button>
        <button
          type="button"
          onClick={() => onChange({ requireInside0dteWalls: !config.requireInside0dteWalls })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requireInside0dteWalls
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          0DTE Pin Corridor (PW0–CW0)
        </button>
        <button
          type="button"
          onClick={() => onChange({ skipSteepWingSmile: !config.skipSteepWingSmile })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.skipSteepWingSmile
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Wing Smile ≤ +2.0v
        </button>
        <button
          type="button"
          onClick={() => onChange({ skipExtendedHodRally: !config.skipExtendedHodRally })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.skipExtendedHodRally
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Skip Ext. HOD (&gt;85% &amp; &gt;0.70%)
        </button>
        <button
          type="button"
          onClick={() => onChange({ skipLowVixHodCreep: !config.skipLowVixHodCreep })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.skipLowVixHodCreep
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Skip Low-VIX HOD (&lt;14 &amp; &gt;75%)
        </button>
        <button
          type="button"
          onClick={() => onChange({ skipOverboughtLowVix: !config.skipOverboughtLowVix })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.skipOverboughtLowVix
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Skip Overbought Low-Vol (&gt;+3% 50-DMA &amp; VIX &lt;15)
        </button>
      </div>
    </section>
  );
}
