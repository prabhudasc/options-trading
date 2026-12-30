"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import {
  Menu,
  ShieldAlert,
  ShieldCheck,
  TrendingDown,
  TrendingUp,
  Wifi,
  WifiOff,
  Zap,
} from "lucide-react";
import type { ConnectionStatus } from "@/hooks/useMarketStream";
import { formatCstClock } from "@/lib/timezone";
import type { EngineHealth, MarketStatePayload, MockScenario, TickerSymbol } from "@/types/market";

interface TopStatusBarProps {
  ticker: TickerSymbol;
  onSelectTicker: (t: TickerSymbol) => void;
  marketState: MarketStatePayload | null;
  prevSpot: number | null;
  status: ConnectionStatus;
  health: EngineHealth | null;
  onSelectMockScenario: (scenario: MockScenario) => void;
  onOpenMobileMenu?: () => void;
}

const MOCK_SCENARIOS: { id: MockScenario; label: string }[] = [
  { id: "AUTO", label: "AUTO" },
  { id: "MEAN_REVERSION", label: "MEAN REV" },
  { id: "TREND_VOLATILE", label: "VOLATILE" },
  { id: "OPENING_LOCKOUT", label: "08:30 LOCK" },
  { id: "BLACKOUT", label: "BLACKOUT" },
];

const EXEC_API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

interface ExecHeaderSummary {
  mode: "OFF" | "SHADOW" | "PAPER" | "LIVE";
  instrument: "SPXW" | "XSP";
  openCount: number;
  pendingCount: number;
  haltTripped: boolean;
}

export function TopStatusBar({
  ticker,
  onSelectTicker,
  marketState,
  prevSpot,
  status,
  health,
  onSelectMockScenario,
  onOpenMobileMenu,
}: TopStatusBarProps) {
  const spot = marketState?.spot ?? null;
  const spotDelta = spot !== null && prevSpot !== null ? spot - prevSpot : 0;
  const vix = marketState?.vix ?? null;
  const vix1d = marketState?.vix1d ?? null;
  const volSpread = vix !== null && vix1d !== null ? vix - vix1d : null;
  const isContango = volSpread !== null && volSpread > 0;
  const regime = marketState?.regime ?? null;
  const cbActive = marketState?.circuit_breaker.active ?? false;
  const cbReason = marketState?.circuit_breaker.reason ?? null;

  const formattedTime = formatCstClock(marketState?.timestamp, true);
  const [execSummary, setExecSummary] = useState<ExecHeaderSummary>({
    mode: "OFF",
    instrument: "SPXW",
    openCount: 0,
    pendingCount: 0,
    haltTripped: false,
  });

  useEffect(() => {
    if (typeof fetch !== "function") return;
    let alive = true;
    const pollExec = async () => {
      try {
        const res = await fetch(`${EXEC_API_BASE}/api/execution/status`, { cache: "no-store" });
        if (!res.ok || !alive) return;
        const body = await res.json();
        if (!alive || !body?.config) return;
        setExecSummary({
          mode: body.config.mode || "OFF",
          instrument: body.config.default_instrument || "SPXW",
          openCount: Array.isArray(body.open_structures) ? body.open_structures.length : 0,
          pendingCount: Array.isArray(body.pending_approvals) ? body.pending_approvals.length : 0,
          haltTripped: Boolean(body.daily_halt_tripped),
        });
      } catch {
        // Silent fallback if backend is restarting
      }
    };
    void pollExec();
    const timer = setInterval(pollExec, 12000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, []);

  return (
    <header className="sticky top-0 z-30 border-b border-slate-800/90 bg-[#0b111b]/95 backdrop-blur-md">
      <div className="mx-auto flex max-w-[1680px] flex-wrap items-center justify-between gap-3 px-4 py-2.5">
        {/* Left: Mobile Drawer Button + Ticker Switcher + Live Spot + Clock */}
        <div className="flex flex-wrap items-center gap-3.5">
          {onOpenMobileMenu && (
            <button
              onClick={onOpenMobileMenu}
              aria-label="Open navigation menu"
              className="lg:hidden rounded-md border border-slate-800 bg-[#070b11] p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white transition-colors"
            >
              <Menu className="h-4 w-4" />
            </button>
          )}

          {/* Ticker Selector */}
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
            {(["SPX", "SPY"] as TickerSymbol[]).map((sym) => (
              <button
                key={sym}
                onClick={() => onSelectTicker(sym)}
                className={`rounded px-3 py-1 text-xs font-semibold tracking-wide transition-colors ${
                  ticker === sym
                    ? "bg-slate-800 text-white shadow-sm"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {sym}
              </button>
            ))}
          </div>

          {/* Live Price */}
          <div className="flex items-baseline gap-2.5">
            <span className="font-mono-num text-2xl font-bold tracking-tight text-white">
              {spot !== null
                ? spot.toLocaleString("en-US", {
                    minimumFractionDigits: 2,
                    maximumFractionDigits: 2,
                  })
                : "----.--"}
            </span>
            {spot !== null && prevSpot !== null && (
              <span
                className={`font-mono-num inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-xs font-medium ${
                  spotDelta >= 0
                    ? "bg-emerald-500/10 text-emerald-400"
                    : "bg-rose-500/10 text-rose-400"
                }`}
              >
                {spotDelta >= 0 ? (
                  <TrendingUp className="h-3 w-3" />
                ) : (
                  <TrendingDown className="h-3 w-3" />
                )}
                {spotDelta >= 0 ? "+" : ""}
                {spotDelta.toFixed(2)}
              </span>
            )}
          </div>

          <div className="hidden sm:flex items-center gap-1.5 text-[11px] text-slate-400 border-l border-slate-800 pl-3.5">
            {status === "connected" ? (
              <Wifi className="h-3 w-3 text-emerald-400" />
            ) : (
              <WifiOff className="h-3 w-3 text-amber-400" />
            )}
            <span className="font-mono-num">{formattedTime}</span>
          </div>
        </div>

        {/* Right: VIX vs VIX1D Term Structure + Regime + Circuit Breaker */}
        <div className="flex flex-wrap items-center gap-3">
          {/* VIX vs VIX1D Spread */}
          <div className="flex items-center gap-3 rounded-md border border-slate-800 bg-[#070b11] px-3 py-1.5">
            <div className="flex flex-col">
              <span className="text-[10px] font-medium tracking-wider text-slate-500 uppercase">
                VIX
              </span>
              <span className="font-mono-num text-sm font-semibold text-slate-100">
                {vix !== null ? vix.toFixed(2) : "--.--"}
              </span>
            </div>
            <div className="h-6 w-px bg-slate-800" />
            <div className="flex flex-col">
              <span className="text-[10px] font-medium tracking-wider text-slate-500 uppercase">
                VIX1D
              </span>
              <span className="font-mono-num text-sm font-semibold text-slate-100">
                {vix1d !== null ? vix1d.toFixed(2) : "--.--"}
              </span>
            </div>
            <div className="h-6 w-px bg-slate-800" />
            <div className="flex flex-col">
              <span className="text-[10px] font-medium tracking-wider text-slate-500 uppercase">
                Spread (VIX−1D)
              </span>
              <span
                className={`font-mono-num text-xs font-semibold ${
                  volSpread === null
                    ? "text-slate-400"
                    : isContango
                    ? "text-emerald-400"
                    : "text-rose-400"
                }`}
              >
                {volSpread !== null
                  ? `${volSpread >= 0 ? "+" : ""}${volSpread.toFixed(2)} ${
                      isContango ? "CONTANGO" : "BACKWARD"
                    }`
                  : "--"}
              </span>
            </div>
          </div>

          {/* Regime Badge */}
          <div
            className={`flex items-center gap-2 rounded-md border px-3 py-1.5 text-xs font-bold tracking-wider uppercase ${
              regime === "MEAN_REVERSION"
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                : regime === "TREND_VOLATILE"
                ? "border-rose-500/50 bg-rose-500/15 text-rose-300"
                : "border-slate-700 bg-slate-800/50 text-slate-400"
            }`}
          >
            <span
              className={`h-2 w-2 rounded-full ${
                regime === "MEAN_REVERSION"
                  ? "bg-emerald-400 shadow-[0_0_8px_#34d399]"
                  : regime === "TREND_VOLATILE"
                  ? "bg-rose-500 shadow-[0_0_8px_#f43f5e]"
                  : "bg-slate-500"
              }`}
            />
            {regime ?? "CALIBRATING"}
          </div>

          {/* Circuit Breaker Status */}
          <div
            title={cbReason ?? "All risk checks clear"}
            className={`flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-semibold tracking-wide ${
              cbActive
                ? "border-rose-500/60 bg-rose-950/70 text-rose-200"
                : "border-emerald-500/30 bg-emerald-950/40 text-emerald-300"
            }`}
          >
            {cbActive ? (
              <>
                <ShieldAlert className="h-3.5 w-3.5 text-rose-400 animate-pulse" />
                <span>BREAKER: LOCKED</span>
              </>
            ) : (
              <>
                <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
                <span>BREAKER: CLEAR</span>
              </>
            )}
          </div>

          {/* Alpaca Execution Status Pill */}
          <Link
            href="/alpaca-execution"
            title="Open Alpaca Execution Control Center"
            className={`flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-semibold tracking-wide transition-colors ${
              execSummary.haltTripped
                ? "border-rose-500/70 bg-rose-950/80 text-rose-200 animate-pulse"
                : execSummary.pendingCount > 0
                ? "border-amber-400/70 bg-amber-500/20 text-amber-200 animate-pulse"
                : execSummary.mode === "LIVE"
                ? "border-emerald-400/60 bg-emerald-500/20 text-emerald-200 hover:bg-emerald-500/30"
                : execSummary.mode === "PAPER"
                ? "border-sky-500/50 bg-sky-500/15 text-sky-200 hover:bg-sky-500/25"
                : execSummary.mode === "SHADOW"
                ? "border-indigo-500/40 bg-indigo-500/15 text-indigo-200 hover:bg-indigo-500/25"
                : "border-slate-700 bg-slate-900/70 text-slate-400 hover:text-slate-200 hover:border-slate-600"
            }`}
          >
            <Zap className="h-3.5 w-3.5 shrink-0" />
            <span>
              {execSummary.haltTripped
                ? "EXEC: HALTED"
                : execSummary.pendingCount > 0
                ? `APPROVE (${execSummary.pendingCount})`
                : execSummary.mode === "OFF"
                ? "EXEC: OFF"
                : `EXEC: ${execSummary.mode} · ${execSummary.instrument}${
                    execSummary.openCount > 0 ? ` (${execSummary.openCount})` : ""
                  }`}
            </span>
          </Link>
        </div>
      </div>

      {/* Optional Mock Mode Scenario Strip */}
      {health?.mock_mode && (
        <div className="border-t border-slate-800/70 bg-[#080d15]">
          <div className="mx-auto flex max-w-[1680px] flex-wrap items-center justify-between gap-2 px-4 py-1.5 text-[11px]">
            <div className="flex items-center gap-2 text-amber-300/90">
              <span className="rounded bg-amber-500/15 px-1.5 py-0.5 font-mono-num text-[10px] font-bold tracking-wider text-amber-300 border border-amber-500/30">
                MOCK_MODE
              </span>
              <span className="text-slate-400">
                Synthetic replay active — switch scenarios:
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-1">
              {MOCK_SCENARIOS.map((sc) => {
                const active = health.mock_scenario === sc.id;
                return (
                  <button
                    key={sc.id}
                    onClick={() => onSelectMockScenario(sc.id)}
                    className={`rounded px-2 py-0.5 font-mono-num text-[10px] font-semibold transition-colors ${
                      active
                        ? "bg-sky-500/20 text-sky-300 border border-sky-500/40"
                        : "bg-slate-900 text-slate-400 border border-slate-800 hover:text-slate-200 hover:border-slate-700"
                    }`}
                  >
                    {sc.label}
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      )}
    </header>
  );
}
