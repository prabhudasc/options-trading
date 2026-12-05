"use client";

import { useEffect, useMemo, useState } from "react";
import { HelpCircle, Pin } from "lucide-react";
import { formatCstClock, getTodayCstDate } from "@/lib/timezone";
import type { MarketStatePayload } from "@/types/market";

interface GexProfilePanelProps {
  marketState: MarketStatePayload | null;
  expanded?: boolean;
}

interface GexBaseline {
  ticker: string;
  dateCst: string;
  capturedAt: string;
  net_gex: number;
  call_wall: number;
  put_wall: number;
  gamma_flip: number;
}

function getCstDateFromIso(iso: string | undefined): string {
  if (!iso) return getTodayCstDate();
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return getTodayCstDate();
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/Chicago",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(d);
  const year = parts.find((p) => p.type === "year")?.value;
  const month = parts.find((p) => p.type === "month")?.value;
  const day = parts.find((p) => p.type === "day")?.value;
  if (!year || !month || !day) return getTodayCstDate();
  return `${year}-${month}-${day}`;
}

function readStoredBaseline(key: string): GexBaseline | null {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<GexBaseline>;
    if (
      typeof parsed.net_gex === "number" &&
      typeof parsed.call_wall === "number" &&
      typeof parsed.put_wall === "number" &&
      typeof parsed.gamma_flip === "number" &&
      typeof parsed.capturedAt === "string"
    ) {
      return parsed as GexBaseline;
    }
    return null;
  } catch {
    return null;
  }
}

function writeStoredBaseline(key: string, baseline: GexBaseline): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(baseline));
  } catch {
    // Ignore storage quota / private-mode errors
  }
}

function formatGex(val: number): string {
  const abs = Math.abs(val);
  const sign = val >= 0 ? "+" : "-";
  if (abs >= 1_000_000_000) return `${sign}$${(abs / 1_000_000_000).toFixed(2)}B`;
  if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(1)}M`;
  if (abs >= 1_000) return `${sign}$${(abs / 1_000).toFixed(0)}K`;
  return `${sign}$${abs.toFixed(0)}`;
}

function formatLevelDelta(delta: number, decimals = 0): { text: string; cls: string } {
  if (Math.abs(delta) < 0.05) {
    return { text: "—", cls: "text-slate-500" };
  }
  const arrow = delta > 0 ? "↑" : "↓";
  const sign = delta > 0 ? "+" : "-";
  const mag = Math.abs(delta).toFixed(decimals);
  return {
    text: `${arrow} ${sign}${mag}`,
    cls: delta > 0 ? "text-emerald-400" : "text-rose-400",
  };
}

interface GexSparkPoint {
  minEpoch: number;
  net_gex: number;
}

function readStoredSparkline(key: string): GexSparkPoint[] {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (p): p is GexSparkPoint =>
        p && typeof p.minEpoch === "number" && typeof p.net_gex === "number"
    );
  } catch {
    return [];
  }
}

function writeStoredSparkline(key: string, points: GexSparkPoint[]): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(points.slice(-180)));
  } catch {
    // Ignore storage errors
  }
}

export function GexProfilePanel({ marketState, expanded = false }: GexProfilePanelProps) {
  const gex = marketState?.gex ?? null;
  const spot = marketState?.spot ?? 0;
  const ticker = marketState?.ticker ?? "";
  const dateCst = useMemo(() => getCstDateFromIso(marketState?.timestamp), [marketState?.timestamp]);
  const storageKey = ticker ? `gex_baseline_v1:${ticker}:${dateCst}` : "";
  const sparkKey = ticker ? `gex_spark_v1:${ticker}:${dateCst}` : "";

  const [baseline, setBaseline] = useState<GexBaseline | null>(null);
  const [sparkPoints, setSparkPoints] = useState<GexSparkPoint[]>([]);
  const [showGuide, setShowGuide] = useState<boolean>(false);

  useEffect(() => {
    if (!sparkKey || !marketState || !gex || gex.profile.length === 0) return;
    const ep = Math.floor(new Date(marketState.timestamp || Date.now()).getTime() / 1000);
    const minEpoch = Number.isFinite(ep) ? Math.floor(ep / 60) * 60 : Math.floor(Date.now() / 60000) * 60;

    setSparkPoints((prev) => {
      const seed = prev.length > 0 ? prev : readStoredSparkline(sparkKey);
      const next = [...seed];
      const last = next[next.length - 1];
      if (!last || minEpoch > last.minEpoch) {
        next.push({ minEpoch, net_gex: gex.net_gex });
      } else if (minEpoch === last.minEpoch) {
        next[next.length - 1] = { minEpoch, net_gex: gex.net_gex };
      }
      const trimmed = next.slice(-180);
      writeStoredSparkline(sparkKey, trimmed);
      return trimmed;
    });
  }, [sparkKey, marketState, gex]);

  useEffect(() => {
    if (!storageKey || !marketState || !gex || gex.profile.length === 0) return;

    // If current state already matches this (ticker, dateCst), keep it intact
    if (baseline && baseline.ticker === ticker && baseline.dateCst === dateCst) {
      return;
    }

    const stored = readStoredBaseline(storageKey);
    if (stored) {
      setBaseline(stored);
      return;
    }

    const fresh: GexBaseline = {
      ticker,
      dateCst,
      capturedAt: marketState.timestamp || new Date().toISOString(),
      net_gex: gex.net_gex,
      call_wall: gex.call_wall,
      put_wall: gex.put_wall,
      gamma_flip: gex.gamma_flip,
    };
    writeStoredBaseline(storageKey, fresh);
    setBaseline(fresh);
  }, [storageKey, marketState, gex, ticker, dateCst, baseline]);

  const handlePinNow = () => {
    if (!storageKey || !marketState || !gex) return;
    const pinned: GexBaseline = {
      ticker,
      dateCst,
      capturedAt: marketState.timestamp || new Date().toISOString(),
      net_gex: gex.net_gex,
      call_wall: gex.call_wall,
      put_wall: gex.put_wall,
      gamma_flip: gex.gamma_flip,
    };
    writeStoredBaseline(storageKey, pinned);
    setBaseline(pinned);
  };

  const activeBaseline =
    baseline && baseline.ticker === ticker && baseline.dateCst === dateCst ? baseline : null;

  const netGexDelta = gex && activeBaseline ? gex.net_gex - activeBaseline.net_gex : null;
  const callWallDelta = gex && activeBaseline ? formatLevelDelta(gex.call_wall - activeBaseline.call_wall, 0) : null;
  const putWallDelta = gex && activeBaseline ? formatLevelDelta(gex.put_wall - activeBaseline.put_wall, 0) : null;
  const gammaFlipDelta = gex && activeBaseline ? formatLevelDelta(gex.gamma_flip - activeBaseline.gamma_flip, 1) : null;

  // Sort high-to-low strike descending so strike ladder aligns vertically with the candlestick y-axis
  const rows = gex ? [...gex.profile].sort((a, b) => b.strike - a.strike) : [];
  const maxAbsGex = rows.reduce((acc, r) => Math.max(acc, Math.abs(r.net_gex)), 1);

  // Closest strike to spot for highlighting
  const closestSpotStrike = rows.reduce<number | null>((best, r) => {
    if (best === null) return r.strike;
    return Math.abs(r.strike - spot) < Math.abs(best - spot) ? r.strike : best;
  }, null);

  return (
    <section className="flex h-full flex-col rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
      {/* Header & Aggregate GEX KPI */}
      <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-2.5">
        <div>
          <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
            Dealer GEX Profile
          </h2>
          <p className="text-[11px] text-slate-400">Strike-by-strike Net Gamma Exposure</p>
        </div>
        <div className="text-right">
          <div className="text-[10px] font-medium tracking-wider text-slate-500 uppercase">
            Total Net GEX
          </div>
          <div
            className={`font-mono-num text-sm font-bold ${
              !gex
                ? "text-slate-400"
                : gex.net_gex > 0
                ? "text-emerald-400"
                : "text-rose-400"
            }`}
          >
            {gex ? formatGex(gex.net_gex) : "--"}
          </div>
          {netGexDelta !== null && (
            <div
              data-testid="net-gex-delta"
              className={`font-mono-num text-[10px] font-semibold ${
                Math.abs(netGexDelta) < 1_000
                  ? "text-slate-500"
                  : netGexDelta > 0
                  ? "text-emerald-400"
                  : "text-rose-400"
              }`}
            >
              Δ {Math.abs(netGexDelta) < 1_000 ? "$0" : formatGex(netGexDelta)}
            </div>
          )}
        </div>
      </div>

      {/* Intraday Shift Baseline Strip */}
      <div className="flex items-center justify-between border-b border-slate-800/80 bg-[#090f18] px-3 py-1.5 text-[10px]">
        <span className="font-mono-num text-slate-400" title="Live Δ compares current GEX levels against this pinned baseline">
          {activeBaseline
            ? `Baseline: ${formatCstClock(activeBaseline.capturedAt, false)}`
            : "Baseline: awaiting snapshot..."}
        </span>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={handlePinNow}
            disabled={!gex || gex.profile.length === 0}
            title="Re-anchor opening baseline to current live GEX snapshot"
            className="inline-flex items-center gap-1 rounded border border-slate-700/80 bg-slate-800/60 px-2 py-0.5 font-mono-num text-[10px] font-semibold text-slate-300 transition-colors hover:border-sky-500/50 hover:text-sky-300 disabled:opacity-40"
          >
            <Pin className="h-2.5 w-2.5" />
            Pin Now
          </button>
          <button
            type="button"
            onClick={() => setShowGuide((prev) => !prev)}
            aria-expanded={showGuide}
            aria-label="Toggle GEX shift guide"
            title="Quick guide to reading intraday GEX shifts"
            className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono-num text-[10px] font-semibold transition-colors ${
              showGuide
                ? "border-sky-500/50 bg-sky-500/15 text-sky-300"
                : "border-slate-700/80 bg-slate-800/60 text-slate-400 hover:border-sky-500/50 hover:text-sky-300"
            }`}
          >
            <HelpCircle className="h-2.5 w-2.5" />
            Guide
          </button>
        </div>
      </div>

      {/* Collapsible Compact GEX Shift Cheat-Sheet */}
      {showGuide && (
        <div
          data-testid="gex-shift-guide"
          className="border-b border-slate-800/80 bg-[#070c14] px-3 py-2 text-[10px] leading-relaxed text-slate-300 space-y-1"
        >
          <div className="flex items-start gap-1.5">
            <span className="shrink-0 font-mono-num font-bold text-emerald-400">CW/PW — &amp; Δ+</span>
            <span>Walls locked, cushion growing → <strong className="text-slate-100">Pinning day</strong> (ideal for Iron Condor).</span>
          </div>
          <div className="flex items-start gap-1.5">
            <span className="shrink-0 font-mono-num font-bold text-emerald-300">CW ↑ &amp; γFlip ↑</span>
            <span>Ceiling rolling higher → <strong className="text-slate-100">Bullish melt-up</strong> (watch IC short call; hold Long Call).</span>
          </div>
          <div className="flex items-start gap-1.5">
            <span className="shrink-0 font-mono-num font-bold text-rose-400">PW ↓ &amp; γFlip ↓</span>
            <span>Support sliding lower → <strong className="text-slate-100">Bearish slide</strong> (watch IC short put; hold Long Put).</span>
          </div>
          <div className="flex items-start gap-1.5">
            <span className="shrink-0 font-mono-num font-bold text-amber-300">Net GEX Δ ↓↓</span>
            <span>Dealer cushion draining → <strong className="text-slate-100">Vol expansion</strong> (avoid oversizing IC; watch 14:25 CST).</span>
          </div>
        </div>
      )}

      {/* Compact Live Net GEX Intraday Sparkline */}
      {sparkPoints.length >= 2 && (
        <div
          data-testid="gex-net-sparkline"
          className="border-b border-slate-800/80 bg-[#080d15] px-3 py-1.5"
          title="Intraday Total Net GEX trajectory (green above $0, red below $0)"
        >
          <div className="mb-0.5 flex items-center justify-between font-mono-num text-[9px] text-slate-500">
            <span className="uppercase tracking-wider">Net GEX Path ({sparkPoints.length}m)</span>
            <span>
              {formatGex(Math.min(...sparkPoints.map((p) => p.net_gex)))} ..{" "}
              {formatGex(Math.max(...sparkPoints.map((p) => p.net_gex)))}
            </span>
          </div>
          {(() => {
            const w = 260;
            const h = 26;
            const maxAbs = Math.max(1, ...sparkPoints.map((p) => Math.abs(p.net_gex)));
            const zeroY = h / 2;
            const dPath = sparkPoints
              .map((p, idx) => {
                const x = (idx / (sparkPoints.length - 1)) * w;
                const y = zeroY - (p.net_gex / maxAbs) * (h / 2 - 2);
                return `${idx === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
              })
              .join(" ");
            const lastVal = sparkPoints[sparkPoints.length - 1].net_gex;
            const strokeColor = lastVal >= 0 ? "#34d399" : "#fb7185";
            return (
              <svg viewBox={`0 0 ${w} ${h}`} className="h-6 w-full overflow-visible">
                <line x1={0} x2={w} y1={zeroY} y2={zeroY} stroke="#334155" strokeWidth="1" strokeDasharray="2 2" />
                <path d={dPath} fill="none" stroke={strokeColor} strokeWidth="1.5" />
              </svg>
            );
          })()}
        </div>
      )}

      {/* Microstructure Level Mini-Cards */}
      <div className="grid grid-cols-4 divide-x divide-slate-800/80 border-b border-slate-800/80 bg-[#080d15] text-center">
        <div className="px-2 py-2">
          <div className="text-[10px] text-slate-500 uppercase">Call Wall</div>
          <div className="font-mono-num text-xs font-bold text-emerald-400">
            {gex ? gex.call_wall.toFixed(0) : "--"}
          </div>
          {callWallDelta && (
            <div data-testid="call-wall-delta" className={`font-mono-num text-[10px] font-semibold ${callWallDelta.cls}`}>
              {callWallDelta.text}
            </div>
          )}
        </div>
        <div className="px-2 py-2">
          <div className="text-[10px] text-slate-500 uppercase">Put Wall</div>
          <div className="font-mono-num text-xs font-bold text-rose-400">
            {gex ? gex.put_wall.toFixed(0) : "--"}
          </div>
          {putWallDelta && (
            <div data-testid="put-wall-delta" className={`font-mono-num text-[10px] font-semibold ${putWallDelta.cls}`}>
              {putWallDelta.text}
            </div>
          )}
        </div>
        <div className="px-2 py-2">
          <div className="text-[10px] text-slate-500 uppercase">γ Flip</div>
          <div className="font-mono-num text-xs font-bold text-amber-400">
            {gex ? gex.gamma_flip.toFixed(1) : "--"}
          </div>
          {gammaFlipDelta && (
            <div data-testid="gamma-flip-delta" className={`font-mono-num text-[10px] font-semibold ${gammaFlipDelta.cls}`}>
              {gammaFlipDelta.text}
            </div>
          )}
        </div>
        <div className="px-2 py-2">
          <div className="text-[10px] text-slate-500 uppercase">Exp Move</div>
          <div className="font-mono-num text-xs font-bold text-sky-400">
            {gex ? `±${gex.expected_move.toFixed(1)}` : "--"}
          </div>
          {activeBaseline && (
            <div className="font-mono-num text-[10px] text-slate-500">pts</div>
          )}
        </div>
      </div>

      {/* Horizontal Diverging Bar Chart */}
      <div className={`flex-1 overflow-y-auto px-3 py-2 ${expanded ? "max-h-[680px]" : "max-h-[395px]"}`}>
        {rows.length === 0 ? (
          <div className="flex h-64 items-center justify-center text-xs text-slate-500">
            Awaiting live option chain GEX snapshot...
          </div>
        ) : (
          <div className="space-y-1">
            {rows.map((pt) => {
              const pct = Math.min(100, (Math.abs(pt.net_gex) / maxAbsGex) * 100);
              const isPos = pt.net_gex >= 0;
              const isCallWall = gex !== null && Math.abs(pt.strike - gex.call_wall) < 0.01;
              const isPutWall = gex !== null && Math.abs(pt.strike - gex.put_wall) < 0.01;
              const isSpot = closestSpotStrike !== null && pt.strike === closestSpotStrike;

              return (
                <div
                  key={pt.strike}
                  className={`grid grid-cols-[62px_1fr_68px] items-center gap-2 rounded px-1.5 py-0.5 text-[11px] ${
                    isSpot
                      ? "bg-sky-500/10 ring-1 ring-sky-500/30"
                      : isCallWall
                      ? "bg-emerald-500/10"
                      : isPutWall
                      ? "bg-rose-500/10"
                      : "hover:bg-slate-800/40"
                  }`}
                >
                  {/* Strike & Badges */}
                  <div className="flex items-center gap-1 font-mono-num">
                    <span
                      className={`font-semibold ${
                        isSpot
                          ? "text-sky-300"
                          : isCallWall
                          ? "text-emerald-300"
                          : isPutWall
                          ? "text-rose-300"
                          : "text-slate-300"
                      }`}
                    >
                      {pt.strike.toFixed(pt.strike % 1 === 0 ? 0 : 1)}
                    </span>
                    {isCallWall && (
                      <span className="rounded bg-emerald-500/20 px-1 text-[9px] font-bold text-emerald-300">
                        CW
                      </span>
                    )}
                    {isPutWall && (
                      <span className="rounded bg-rose-500/20 px-1 text-[9px] font-bold text-rose-300">
                        PW
                      </span>
                    )}
                    {isSpot && !isCallWall && !isPutWall && (
                      <span className="rounded bg-sky-500/20 px-1 text-[9px] font-bold text-sky-300">
                        ATM
                      </span>
                    )}
                  </div>

                  {/* Diverging Center-Zero Horizontal Bar */}
                  <div className="relative flex h-3.5 items-center">
                    {/* Left half (Negative GEX) */}
                    <div className="flex h-full w-1/2 justify-end pr-0.5">
                      {!isPos && (
                        <div
                          className="h-full rounded-l bg-gradient-to-l from-rose-500 to-rose-400/80 transition-all duration-300"
                          style={{ width: `${pct}%` }}
                        />
                      )}
                    </div>
                    {/* Center Zero Axis */}
                    <div className="h-4 w-px bg-slate-600/80" />
                    {/* Right half (Positive GEX) */}
                    <div className="flex h-full w-1/2 justify-start pl-0.5">
                      {isPos && (
                        <div
                          className="h-full rounded-r bg-gradient-to-r from-emerald-500 to-emerald-400/80 transition-all duration-300"
                          style={{ width: `${pct}%` }}
                        />
                      )}
                    </div>
                  </div>

                  {/* Formatted Net GEX */}
                  <div
                    className={`text-right font-mono-num text-[10px] font-medium ${
                      isPos ? "text-emerald-400" : "text-rose-400"
                    }`}
                  >
                    {formatGex(pt.net_gex)}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
