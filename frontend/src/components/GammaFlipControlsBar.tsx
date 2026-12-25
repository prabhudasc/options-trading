"use client";

import { useCallback, useEffect, useState } from "react";
import { BellRing, Check, Loader2 } from "lucide-react";
import type {
  GammaFlipConfig as ApiGammaFlipConfig,
  GammaFlipDeltaTier,
  GammaFlipSideMode,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export interface GammaFlipUiConfig {
  windowStart: string;
  windowEnd: string;
  minVix: number;
  deltaTier: GammaFlipDeltaTier;
  maxEntryAsk: number | null;
  sideMode: GammaFlipSideMode;
  maxSpreadPct: number;
  requireVixGate: boolean;
  requireLiquidityGuard: boolean;
  requireFreshFlip: boolean;
  requireStrongClose: boolean;
  requireWallRoom: boolean;
  skipFomc: boolean;
  requireActiveOpen: boolean;
  requirePosGexIvGuard: boolean;
  requireRangeExtreme: boolean;
  requireBelow50Dma: boolean;
  autoAlertEnabled: boolean;
  fillDelayMinutes: number;
}

export const DEFAULT_GAMMA_FLIP_CONFIG: GammaFlipUiConfig = {
  windowStart: "08:55",
  windowEnd: "11:00",
  minVix: 18,
  deltaTier: "45D_OTM",
  maxEntryAsk: 15,
  sideMode: "BOTH",
  maxSpreadPct: 0.05,
  requireVixGate: true,
  requireLiquidityGuard: true,
  requireFreshFlip: true,
  requireStrongClose: true,
  requireWallRoom: true,
  skipFomc: true,
  requireActiveOpen: true,
  requirePosGexIvGuard: true,
  requireRangeExtreme: true,
  requireBelow50Dma: true,
  autoAlertEnabled: true,
  fillDelayMinutes: 0,
};

export const GAMMA_FLIP_STORAGE_KEY = "zero_dte_gamma_flip_config_v5";

export const GAMMA_FLIP_WINDOWS = [
  {
    key: "08:55-11:00",
    start: "08:55",
    end: "11:00",
    short: "Morning Only (≤11:00 CST)",
    label: "Morning Only • 08:55–11:00 CST (Core)",
  },
  {
    key: "08:55-14:00",
    start: "08:55",
    end: "14:00",
    short: "Full Session (≤14:00 CST)",
    label: "Full Session • 08:55–14:00 CST",
  },
  {
    key: "08:55-10:30",
    start: "08:55",
    end: "10:30",
    short: "Early (≤10:30 CST)",
    label: "Early Morning • 08:55–10:30 CST",
  },
  {
    key: "08:55-12:00",
    start: "08:55",
    end: "12:00",
    short: "Midday (≤12:00 CST)",
    label: "Through Noon • 08:55–12:00 CST",
  },
];

export const GAMMA_FLIP_RISK_CAPS: Array<{ value: number | null; label: string }> = [
  { value: 15, label: "$15 Cap (Locked $3k Safe)" },
  { value: 20, label: "$20 Cap" },
  { value: 25, label: "$25 Cap" },
  { value: null, label: "Uncapped ($10k+)" },
];

export const GAMMA_FLIP_DELTA_TIERS: Array<{ value: GammaFlipDeltaTier; label: string }> = [
  { value: "45D_OTM", label: "45Δ Near-ATM OTM (Core)" },
  { value: "60D_ITM", label: "60Δ Slightly ITM" },
  { value: "30D_OTM", label: "30Δ Core OTM" },
];

function toApiConfig(cfg: GammaFlipUiConfig): ApiGammaFlipConfig {
  return {
    window_start_cst: cfg.windowStart,
    window_end_cst: cfg.windowEnd,
    min_vix: cfg.minVix,
    delta_tier: cfg.deltaTier,
    max_entry_ask: cfg.maxEntryAsk,
    side_mode: cfg.sideMode,
    max_spread_pct: cfg.maxSpreadPct,
    require_vix_gate: cfg.requireVixGate,
    require_liquidity_guard: cfg.requireLiquidityGuard,
    require_fresh_flip: cfg.requireFreshFlip,
    require_strong_close: cfg.requireStrongClose,
    require_wall_room: cfg.requireWallRoom,
    skip_fomc: cfg.skipFomc,
    require_active_open: cfg.requireActiveOpen,
    require_pos_gex_iv_guard: cfg.requirePosGexIvGuard,
    require_range_extreme: cfg.requireRangeExtreme,
    require_below_50dma: cfg.requireBelow50Dma,
    auto_alert_enabled: cfg.autoAlertEnabled,
  };
}

function fromApiConfig(api: ApiGammaFlipConfig, prevFillDelay = 0): GammaFlipUiConfig {
  return {
    windowStart: api.window_start_cst || "08:55",
    windowEnd: api.window_end_cst || "11:00",
    minVix: typeof api.min_vix === "number" ? api.min_vix : 18,
    deltaTier: api.delta_tier || "45D_OTM",
    maxEntryAsk: typeof api.max_entry_ask === "number" ? api.max_entry_ask : null,
    sideMode: api.side_mode || "BOTH",
    maxSpreadPct: typeof api.max_spread_pct === "number" ? api.max_spread_pct : 0.05,
    requireVixGate: typeof api.require_vix_gate === "boolean" ? api.require_vix_gate : true,
    requireLiquidityGuard:
      typeof api.require_liquidity_guard === "boolean" ? api.require_liquidity_guard : true,
    requireFreshFlip:
      typeof api.require_fresh_flip === "boolean" ? api.require_fresh_flip : true,
    requireStrongClose:
      typeof api.require_strong_close === "boolean" ? api.require_strong_close : true,
    requireWallRoom:
      typeof api.require_wall_room === "boolean" ? api.require_wall_room : true,
    skipFomc: typeof api.skip_fomc === "boolean" ? api.skip_fomc : true,
    requireActiveOpen:
      typeof api.require_active_open === "boolean" ? api.require_active_open : true,
    requirePosGexIvGuard:
      typeof api.require_pos_gex_iv_guard === "boolean" ? api.require_pos_gex_iv_guard : true,
    requireRangeExtreme:
      typeof api.require_range_extreme === "boolean" ? api.require_range_extreme : true,
    requireBelow50Dma:
      typeof api.require_below_50dma === "boolean" ? api.require_below_50dma : true,
    autoAlertEnabled:
      typeof api.auto_alert_enabled === "boolean" ? api.auto_alert_enabled : true,
    fillDelayMinutes: prevFillDelay,
  };
}

function readStoredConfig(): GammaFlipUiConfig {
  if (typeof window === "undefined") return DEFAULT_GAMMA_FLIP_CONFIG;
  try {
    const raw = window.localStorage.getItem(GAMMA_FLIP_STORAGE_KEY);
    if (!raw) return DEFAULT_GAMMA_FLIP_CONFIG;
    const parsed = JSON.parse(raw) as Partial<GammaFlipUiConfig>;
    return {
      windowStart:
        typeof parsed.windowStart === "string" && /^\d{2}:\d{2}$/.test(parsed.windowStart)
          ? parsed.windowStart
          : DEFAULT_GAMMA_FLIP_CONFIG.windowStart,
      windowEnd:
        typeof parsed.windowEnd === "string" && /^\d{2}:\d{2}$/.test(parsed.windowEnd)
          ? parsed.windowEnd
          : DEFAULT_GAMMA_FLIP_CONFIG.windowEnd,
      minVix:
        typeof parsed.minVix === "number" && parsed.minVix >= 0 && parsed.minVix <= 80
          ? parsed.minVix
          : DEFAULT_GAMMA_FLIP_CONFIG.minVix,
      deltaTier:
        parsed.deltaTier === "60D_ITM" || parsed.deltaTier === "30D_OTM"
          ? parsed.deltaTier
          : "45D_OTM",
      maxEntryAsk:
        typeof parsed.maxEntryAsk === "number" && parsed.maxEntryAsk >= 2
          ? parsed.maxEntryAsk
          : null,
      sideMode:
        parsed.sideMode === "CALL_ONLY" || parsed.sideMode === "PUT_ONLY"
          ? parsed.sideMode
          : "BOTH",
      maxSpreadPct:
        typeof parsed.maxSpreadPct === "number" && parsed.maxSpreadPct >= 0.02
          ? parsed.maxSpreadPct
          : DEFAULT_GAMMA_FLIP_CONFIG.maxSpreadPct,
      requireVixGate:
        typeof parsed.requireVixGate === "boolean"
          ? parsed.requireVixGate
          : DEFAULT_GAMMA_FLIP_CONFIG.requireVixGate,
      requireLiquidityGuard:
        typeof parsed.requireLiquidityGuard === "boolean"
          ? parsed.requireLiquidityGuard
          : DEFAULT_GAMMA_FLIP_CONFIG.requireLiquidityGuard,
      requireFreshFlip:
        typeof parsed.requireFreshFlip === "boolean"
          ? parsed.requireFreshFlip
          : DEFAULT_GAMMA_FLIP_CONFIG.requireFreshFlip,
      requireStrongClose:
        typeof parsed.requireStrongClose === "boolean"
          ? parsed.requireStrongClose
          : DEFAULT_GAMMA_FLIP_CONFIG.requireStrongClose,
      requireWallRoom:
        typeof parsed.requireWallRoom === "boolean"
          ? parsed.requireWallRoom
          : DEFAULT_GAMMA_FLIP_CONFIG.requireWallRoom,
      skipFomc:
        typeof parsed.skipFomc === "boolean"
          ? parsed.skipFomc
          : DEFAULT_GAMMA_FLIP_CONFIG.skipFomc,
      requireActiveOpen:
        typeof parsed.requireActiveOpen === "boolean"
          ? parsed.requireActiveOpen
          : DEFAULT_GAMMA_FLIP_CONFIG.requireActiveOpen,
      requirePosGexIvGuard:
        typeof parsed.requirePosGexIvGuard === "boolean"
          ? parsed.requirePosGexIvGuard
          : DEFAULT_GAMMA_FLIP_CONFIG.requirePosGexIvGuard,
      requireRangeExtreme:
        typeof parsed.requireRangeExtreme === "boolean"
          ? parsed.requireRangeExtreme
          : DEFAULT_GAMMA_FLIP_CONFIG.requireRangeExtreme,
      requireBelow50Dma:
        typeof parsed.requireBelow50Dma === "boolean"
          ? parsed.requireBelow50Dma
          : DEFAULT_GAMMA_FLIP_CONFIG.requireBelow50Dma,
      autoAlertEnabled:
        typeof parsed.autoAlertEnabled === "boolean"
          ? parsed.autoAlertEnabled
          : DEFAULT_GAMMA_FLIP_CONFIG.autoAlertEnabled,
      fillDelayMinutes:
        typeof parsed.fillDelayMinutes === "number" && [0, 1, 2, 3].includes(parsed.fillDelayMinutes)
          ? parsed.fillDelayMinutes
          : DEFAULT_GAMMA_FLIP_CONFIG.fillDelayMinutes,
    };
  } catch {
    return DEFAULT_GAMMA_FLIP_CONFIG;
  }
}

export function useGammaFlipConfig(options?: { syncWithBackend?: boolean }): {
  config: GammaFlipUiConfig;
  updateConfig: (patch: Partial<GammaFlipUiConfig>) => void;
  savingBackend: boolean;
  savedToast: boolean;
  backendSyncError: string | null;
} {
  const syncWithBackend = options?.syncWithBackend ?? false;
  const [config, setConfig] = useState<GammaFlipUiConfig>(() => readStoredConfig());
  const [savingBackend, setSavingBackend] = useState<boolean>(false);
  const [savedToast, setSavedToast] = useState<boolean>(false);
  const [backendSyncError, setBackendSyncError] = useState<string | null>(null);

  useEffect(() => {
    if (!syncWithBackend) return;
    let active = true;
    const loadServerConfig = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/gamma-flip/config`);
        if (!res.ok) return;
        const apiCfg = (await res.json()) as ApiGammaFlipConfig;
        if (!active) return;
        setConfig((prev) => {
          const merged = fromApiConfig(apiCfg, prev.fillDelayMinutes);
          try {
            window.localStorage.setItem(GAMMA_FLIP_STORAGE_KEY, JSON.stringify(merged));
          } catch {
            // Ignore storage errors
          }
          return merged;
        });
      } catch {
        // Keep localStorage fallback silently
      }
    };
    void loadServerConfig();
    return () => {
      active = false;
    };
  }, [syncWithBackend]);

  const persistToBackend = useCallback(async (nextCfg: GammaFlipUiConfig) => {
    setSavingBackend(true);
    setBackendSyncError(null);
    try {
      const res = await fetch(`${API_BASE}/api/gamma-flip/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(toApiConfig(nextCfg)),
      });
      if (!res.ok) throw new Error(`Config sync HTTP ${res.status}`);
      setSavedToast(true);
      setTimeout(() => setSavedToast(false), 2000);
    } catch (err) {
      setBackendSyncError(err instanceof Error ? err.message : "Failed to save Live Alert config");
    } finally {
      setSavingBackend(false);
    }
  }, []);

  const updateConfig = useCallback(
    (patch: Partial<GammaFlipUiConfig>) => {
      setConfig((prev) => {
        const next = { ...prev, ...patch };
        try {
          window.localStorage.setItem(GAMMA_FLIP_STORAGE_KEY, JSON.stringify(next));
        } catch {
          // Ignore storage errors
        }
        if (syncWithBackend) {
          void persistToBackend(next);
        }
        return next;
      });
    },
    [syncWithBackend, persistToBackend]
  );

  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === GAMMA_FLIP_STORAGE_KEY) {
        setConfig(readStoredConfig());
      }
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  return { config, updateConfig, savingBackend, savedToast, backendSyncError };
}

interface GammaFlipControlsBarProps {
  config: GammaFlipUiConfig;
  onChange: (patch: Partial<GammaFlipUiConfig>) => void;
  showExecutionTuning?: boolean;
  showAutoAlertToggle?: boolean;
  savingBackend?: boolean;
  savedToast?: boolean;
  backendSyncError?: string | null;
}

export function GammaFlipControlsBar({
  config,
  onChange,
  showExecutionTuning = false,
  showAutoAlertToggle = false,
  savingBackend = false,
  savedToast = false,
  backendSyncError = null,
}: GammaFlipControlsBarProps) {
  const windowKey = `${config.windowStart}-${config.windowEnd}`;

  return (
    <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-3 space-y-2.5">
      {/* Row 1: Entry Cutoff (Morning-Only vs Full Session) + Optional Risk Cap */}
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
            Cutoff Window
          </span>
          <div className="flex flex-wrap rounded-md border border-slate-800 bg-[#070b11] p-0.5">
            {GAMMA_FLIP_WINDOWS.map((w) => (
              <button
                key={w.key}
                type="button"
                onClick={() => onChange({ windowStart: w.start, windowEnd: w.end })}
                className={`rounded px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                  windowKey === w.key
                    ? "bg-sky-500/20 text-sky-300 ring-1 ring-inset ring-sky-500/35"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {w.short}
              </button>
            ))}
          </div>
        </div>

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
                  onClick={() => onChange({ maxEntryAsk: cap.value })}
                  className={`rounded px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                    active
                      ? cap.value === 15
                        ? "bg-amber-500/20 text-amber-300 ring-1 ring-inset ring-amber-500/40"
                        : "bg-sky-500/20 text-sky-300 ring-1 ring-inset ring-sky-500/35"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {cap.label}
                </button>
              );
            })}
          </div>
        </div>
      </div>

      {/* Row 2: Delta Tier, VIX Floor, Side Mode, Execution Tuning & Auto-Alert */}
      <div className="flex flex-wrap items-center gap-3 border-t border-slate-800/80 pt-2">
        <div className="flex items-center gap-1.5">
          <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
            Delta Tier
          </span>
          <select
            aria-label="Gamma-Flip Delta Tier"
            value={config.deltaTier}
            onChange={(e) => onChange({ deltaTier: e.target.value as GammaFlipDeltaTier })}
            className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200 focus:border-sky-500 focus:outline-none"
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
            aria-label="Minimum VIX Regime Floor"
            value={config.requireVixGate ? String(config.minVix) : "OFF"}
            onChange={(e) => {
              if (e.target.value === "OFF") {
                onChange({ requireVixGate: false });
              } else {
                onChange({ requireVixGate: true, minVix: Number(e.target.value) });
              }
            }}
            className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200 focus:border-sky-500 focus:outline-none"
          >
            <option value="16">VIX ≥ 16 (Legacy)</option>
            <option value="17">VIX ≥ 17 (Balanced)</option>
            <option value="18">VIX ≥ 18 (Sniper v3 Core)</option>
            <option value="20">VIX ≥ 20 (High Vol)</option>
            <option value="OFF">Off (All VIX)</option>
          </select>
        </div>

        <div className="flex items-center gap-1.5">
          <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
            Side
          </span>
          <select
            aria-label="Gamma-Flip direction mode"
            value={config.sideMode}
            onChange={(e) => onChange({ sideMode: e.target.value as GammaFlipSideMode })}
            className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200 focus:border-sky-500 focus:outline-none"
          >
            <option value="BOTH">Both (1st Cross)</option>
            <option value="CALL_ONLY">Long Call Only (Up Cross)</option>
            <option value="PUT_ONLY">Long Put Only (Down Cross)</option>
          </select>
        </div>

        {showExecutionTuning && (
          <div className="flex items-center gap-1.5 ml-auto">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
              Fill Delay
            </span>
            <select
              aria-label="Execution fill delay"
              value={config.fillDelayMinutes}
              onChange={(e) => onChange({ fillDelayMinutes: Number(e.target.value) })}
              className="rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-xs font-mono-num text-slate-200 focus:border-sky-500 focus:outline-none"
            >
              <option value={0}>+0m Bar Close (Exact)</option>
              <option value={1}>+1m Realistic Delay</option>
              <option value={2}>+2m Conservative</option>
            </select>
          </div>
        )}

        {showAutoAlertToggle && (
          <div className="flex flex-wrap items-center gap-2 ml-auto">
            <button
              type="button"
              onClick={() => onChange({ autoAlertEnabled: !config.autoAlertEnabled })}
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                config.autoAlertEnabled
                  ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                  : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
              }`}
            >
              <BellRing className="h-3 w-3" />
              Auto Gmail Alert: {config.autoAlertEnabled ? "ON" : "PAUSED"}
            </button>

            {savingBackend ? (
              <span className="inline-flex items-center gap-1 text-[10px] font-mono-num text-sky-300">
                <Loader2 className="h-3 w-3 animate-spin" /> Syncing…
              </span>
            ) : savedToast ? (
              <span className="inline-flex items-center gap-1 text-[10px] font-mono-num text-emerald-300">
                <Check className="h-3 w-3" /> Alert Engine Synced
              </span>
            ) : backendSyncError ? (
              <span className="text-[10px] text-rose-400">{backendSyncError}</span>
            ) : null}
          </div>
        )}
      </div>

      {/* Row 3: Sniper Pack v3 Toggleable Pitfall-Avoidance Guard Pills (Default ALL ON) */}
      <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-800/80 pt-2">
        <span className="text-[10px] font-bold uppercase tracking-wider text-amber-300/90 mr-1">
          Sniper Pack v3 Guards
        </span>
        <button
          type="button"
          onClick={() => onChange({ requireBelow50Dma: !config.requireBelow50Dma })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requireBelow50Dma
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Prior Close ≤ 50-DMA
        </button>
        <button
          type="button"
          onClick={() => onChange({ requireRangeExtreme: !config.requireRangeExtreme })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requireRangeExtreme
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Range Extreme (≥90% Day Range)
        </button>
        <button
          type="button"
          onClick={() => onChange({ skipFomc: !config.skipFomc })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.skipFomc
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Skip FOMC
        </button>
        <button
          type="button"
          onClick={() => onChange({ requireActiveOpen: !config.requireActiveOpen })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requireActiveOpen
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Active Open (≥0.50 EM)
        </button>
        <button
          type="button"
          onClick={() => onChange({ requirePosGexIvGuard: !config.requirePosGexIvGuard })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requirePosGexIvGuard
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Pos-GEX IV Guard (≤1.35×)
        </button>
        <button
          type="button"
          onClick={() => onChange({ requireFreshFlip: !config.requireFreshFlip })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requireFreshFlip
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Fresh Flip (0 Pre-08:55 Crosses)
        </button>
        <button
          type="button"
          onClick={() => onChange({ requireStrongClose: !config.requireStrongClose })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requireStrongClose
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Strong Close (≥70% Bar)
        </button>
        <button
          type="button"
          onClick={() => onChange({ requireWallRoom: !config.requireWallRoom })}
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requireWallRoom
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Wall Room (≥0.35 EM)
        </button>
        <button
          type="button"
          onClick={() =>
            onChange({
              requireLiquidityGuard: !config.requireLiquidityGuard,
              maxSpreadPct: 0.05,
            })
          }
          className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
            config.requireLiquidityGuard
              ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
              : "border-slate-700 bg-[#070b11] text-slate-400 hover:text-slate-200"
          }`}
        >
          Tight Spread (≤{Math.round(config.maxSpreadPct * 100)}% Mid)
        </button>
      </div>
    </section>
  );
}
