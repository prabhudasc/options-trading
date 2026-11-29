"use client";

import type { MarketStatePayload } from "@/types/market";

interface GexProfilePanelProps {
  marketState: MarketStatePayload | null;
  expanded?: boolean;
}

function formatGex(val: number): string {
  const abs = Math.abs(val);
  const sign = val >= 0 ? "+" : "-";
  if (abs >= 1_000_000_000) return `${sign}$${(abs / 1_000_000_000).toFixed(2)}B`;
  if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(1)}M`;
  if (abs >= 1_000) return `${sign}$${(abs / 1_000).toFixed(0)}K`;
  return `${sign}$${abs.toFixed(0)}`;
}

export function GexProfilePanel({ marketState, expanded = false }: GexProfilePanelProps) {
  const gex = marketState?.gex ?? null;
  const spot = marketState?.spot ?? 0;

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
        </div>
      </div>

      {/* Microstructure Level Mini-Cards */}
      <div className="grid grid-cols-4 divide-x divide-slate-800/80 border-b border-slate-800/80 bg-[#080d15] text-center">
        <div className="px-2 py-2">
          <div className="text-[10px] text-slate-500 uppercase">Call Wall</div>
          <div className="font-mono-num text-xs font-bold text-emerald-400">
            {gex ? gex.call_wall.toFixed(0) : "--"}
          </div>
        </div>
        <div className="px-2 py-2">
          <div className="text-[10px] text-slate-500 uppercase">Put Wall</div>
          <div className="font-mono-num text-xs font-bold text-rose-400">
            {gex ? gex.put_wall.toFixed(0) : "--"}
          </div>
        </div>
        <div className="px-2 py-2">
          <div className="text-[10px] text-slate-500 uppercase">γ Flip</div>
          <div className="font-mono-num text-xs font-bold text-amber-400">
            {gex ? gex.gamma_flip.toFixed(1) : "--"}
          </div>
        </div>
        <div className="px-2 py-2">
          <div className="text-[10px] text-slate-500 uppercase">Exp Move</div>
          <div className="font-mono-num text-xs font-bold text-sky-400">
            {gex ? `±${gex.expected_move.toFixed(1)}` : "--"}
          </div>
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
