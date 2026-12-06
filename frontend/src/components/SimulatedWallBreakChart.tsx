"use client";

import { useMemo } from "react";
import type { WallBreakSimFrame } from "@/types/market";

interface SimulatedWallBreakChartProps {
  frames: WallBreakSimFrame[];
  currentIndex: number;
  entryFrameIndex: number | null;
  onSeekIndex: (idx: number) => void;
}

function fmtUsd(val: number): string {
  const abs = Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  });
  return `${val >= 0 ? "+" : "-"}$${abs}`;
}

export function SimulatedWallBreakChart({
  frames,
  currentIndex,
  entryFrameIndex,
  onSeekIndex,
}: SimulatedWallBreakChartProps) {
  const dims = {
    width: 880,
    padLeft: 66,
    padRight: 18,
    topH: 175,
    gap: 24,
    botH: 115,
    padTop: 14,
    padBottom: 24,
  };
  const totalH = dims.padTop + dims.topH + dims.gap + dims.botH + dims.padBottom;
  const plotW = dims.width - dims.padLeft - dims.padRight;
  const botTop = dims.padTop + dims.topH + dims.gap;

  const visible = useMemo(
    () => frames.slice(0, Math.max(1, currentIndex + 1)),
    [frames, currentIndex]
  );

  const currentFrame = frames[currentIndex] ?? null;
  const lockedTicket = currentFrame?.position?.ticket ?? null;

  const {
    toX,
    toSpotY,
    spotMin,
    spotMax,
    spotPath,
    pwPath,
    toPnlY,
    pnlMin,
    pnlMax,
    zeroPnlY,
    pnlPath,
    pnlArea,
  } = useMemo(() => {
    const n = Math.max(1, frames.length);
    const xFn = (idx: number) =>
      n === 1 ? dims.padLeft + plotW / 2 : dims.padLeft + (idx / (n - 1)) * plotW;

    const spotVals = visible.map((f) => f.spot);
    if (currentFrame && currentFrame.put_wall > 0) spotVals.push(currentFrame.put_wall);
    if (lockedTicket) {
      spotVals.push(lockedTicket.long_strike, lockedTicket.short_strike, lockedTicket.breakeven);
    }
    const rawSMin = spotVals.length ? Math.min(...spotVals) : 5980;
    const rawSMax = spotVals.length ? Math.max(...spotVals) : 6020;
    const sSpan = Math.max(10, rawSMax - rawSMin);
    const sLo = rawSMin - sSpan * 0.12;
    const sHi = rawSMax + sSpan * 0.12;
    const sY = (v: number) => dims.padTop + ((sHi - v) / (sHi - sLo || 1)) * dims.topH;

    const sPath = visible
      .map((f, i) => `${i === 0 ? "M" : "L"} ${xFn(f.bar_index).toFixed(1)} ${sY(f.spot).toFixed(1)}`)
      .join(" ");

    const pWallPath = visible
      .filter((f) => f.put_wall > 0)
      .map((f, i) => `${i === 0 ? "M" : "L"} ${xFn(f.bar_index).toFixed(1)} ${sY(f.put_wall).toFixed(1)}`)
      .join(" ");

    const pnlPts = visible
      .filter((f) => f.position != null)
      .map((f) => ({ idx: f.bar_index, pnl: f.position!.unrealized_pnl }));
    const pVals = pnlPts.length ? [0, ...pnlPts.map((p) => p.pnl)] : [-300, 0, 500];
    const rawPMin = Math.min(...pVals);
    const rawPMax = Math.max(...pVals);
    const pSpan = Math.max(250, rawPMax - rawPMin);
    const pLo = rawPMin - pSpan * 0.12;
    const pHi = rawPMax + pSpan * 0.12;
    const pY = (v: number) => botTop + ((pHi - v) / (pHi - pLo || 1)) * dims.botH;
    const zY = pY(0);

    const pPath = pnlPts
      .map((p, i) => `${i === 0 ? "M" : "L"} ${xFn(p.idx).toFixed(1)} ${pY(p.pnl).toFixed(1)}`)
      .join(" ");
    const pArea =
      pnlPts.length > 0
        ? `${pPath} L ${xFn(pnlPts[pnlPts.length - 1].idx).toFixed(1)} ${zY.toFixed(1)} L ${xFn(pnlPts[0].idx).toFixed(1)} ${zY.toFixed(1)} Z`
        : "";

    return {
      toX: xFn,
      toSpotY: sY,
      spotMin: sLo,
      spotMax: sHi,
      spotPath: sPath,
      pwPath: pWallPath,
      toPnlY: pY,
      pnlMin: pLo,
      pnlMax: pHi,
      zeroPnlY: zY,
      pnlPath: pPath,
      pnlArea: pArea,
    };
  }, [frames.length, visible, currentFrame, lockedTicket, plotW, dims.padLeft, dims.padTop, dims.topH, dims.botH, botTop]);

  if (frames.length === 0 || !currentFrame) return null;

  const curX = toX(currentFrame.bar_index);
  const curSpotY = toSpotY(currentFrame.spot);
  const curPnl = currentFrame.position?.unrealized_pnl ?? null;
  const entryX = entryFrameIndex != null ? toX(entryFrameIndex) : null;
  const pnlPositive = (curPnl ?? 0) >= 0;

  return (
    <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs font-bold tracking-wider text-slate-200 uppercase">
          Intraday Replay Chart — SPX Spot vs. GEX Wall, Debit Target &amp; Mark-to-Market P&amp;L
        </div>
        <div className="flex flex-wrap items-center gap-3 font-mono-num text-[10px] text-slate-400">
          <span className="inline-flex items-center gap-1 text-sky-300">
            <span className="h-0.5 w-3 bg-sky-400 inline-block" /> SPX Spot
          </span>
          <span className="inline-flex items-center gap-1 text-rose-300">
            <span className="h-0.5 w-3 border-t border-dashed border-rose-400 inline-block" /> Put Wall
          </span>
          {lockedTicket && (
            <>
              <span className="inline-flex items-center gap-1 text-emerald-300">
                <span className="h-2.5 w-3 bg-emerald-500/25 border border-emerald-400/50 inline-block" />{" "}
                Profit Zone ({lockedTicket.right === "P" ? "≤" : "≥"}{" "}
                {lockedTicket.breakeven.toFixed(1)} → Target {lockedTicket.short_strike})
              </span>
            </>
          )}
          <span className="text-slate-500">Click anywhere on chart to scrub</span>
        </div>
      </div>

      <div className="w-full overflow-x-auto">
        <svg
          viewBox={`0 0 ${dims.width} ${totalH}`}
          className="h-80 w-full select-none cursor-pointer"
          role="img"
          aria-label="Simulated Wall-Break Intraday Spot and PnL Chart"
          onClick={(e) => {
            const rect = e.currentTarget.getBoundingClientRect();
            const relX = ((e.clientX - rect.left) / rect.width) * dims.width;
            const frac = Math.max(0, Math.min(1, (relX - dims.padLeft) / plotW));
            const idx = Math.round(frac * (frames.length - 1));
            onSeekIndex(idx);
          }}
        >
          {/* TOP PANEL GRID */}
          {[spotMax, (spotMax + spotMin) / 2, spotMin].map((tick, i) => {
            const y = toSpotY(tick);
            return (
              <g key={`sp-${i}`}>
                <line
                  x1={dims.padLeft}
                  x2={dims.width - dims.padRight}
                  y1={y}
                  y2={y}
                  stroke="#1e293b"
                  strokeDasharray="3 3"
                />
                <text
                  x={dims.padLeft - 8}
                  y={y + 3}
                  textAnchor="end"
                  fill="#94a3b8"
                  fontSize="10"
                  className="font-mono-num"
                >
                  {tick.toFixed(1)}
                </text>
              </g>
            );
          })}

          {/* Put Wall Trajectory */}
          {pwPath && (
            <path
              d={pwPath}
              fill="none"
              stroke="#fb7185"
              strokeWidth="1.2"
              strokeOpacity="0.65"
              strokeDasharray="4 3"
            />
          )}

          {/* Shaded Profit Zone once filled */}
          {lockedTicket && (
            <>
              <rect
                x={entryX ?? dims.padLeft}
                y={
                  lockedTicket.right === "P"
                    ? toSpotY(lockedTicket.breakeven)
                    : toSpotY(lockedTicket.short_strike)
                }
                width={Math.max(0, dims.width - dims.padRight - (entryX ?? dims.padLeft))}
                height={Math.max(
                  2,
                  Math.abs(toSpotY(lockedTicket.short_strike) - toSpotY(lockedTicket.breakeven))
                )}
                fill="rgba(16, 185, 129, 0.14)"
              />
              {/* Breakeven Line */}
              <line
                x1={entryX ?? dims.padLeft}
                x2={dims.width - dims.padRight}
                y1={toSpotY(lockedTicket.breakeven)}
                y2={toSpotY(lockedTicket.breakeven)}
                stroke="#f59e0b"
                strokeWidth="1.2"
                strokeDasharray="3 3"
              />
              {/* Max Profit Target (Short Strike) */}
              <line
                x1={entryX ?? dims.padLeft}
                x2={dims.width - dims.padRight}
                y1={toSpotY(lockedTicket.short_strike)}
                y2={toSpotY(lockedTicket.short_strike)}
                stroke="#10b981"
                strokeWidth="1.2"
                strokeDasharray="4 2"
              />
            </>
          )}

          {/* Entry Vertical Line */}
          {entryX != null && entryFrameIndex != null && currentIndex >= entryFrameIndex && (
            <>
              <line
                x1={entryX}
                x2={entryX}
                y1={dims.padTop}
                y2={botTop + dims.botH}
                stroke="#34d399"
                strokeWidth="1.2"
                strokeDasharray="3 2"
              />
              <text
                x={entryX + 4}
                y={dims.padTop + 10}
                fill="#34d399"
                fontSize="9"
                className="font-mono-num"
              >
                FILL {frames[entryFrameIndex]?.time_cst}
              </text>
            </>
          )}

          {/* SPX Spot Path */}
          <path
            d={spotPath}
            fill="none"
            stroke="#38bdf8"
            strokeWidth="2"
            strokeLinejoin="round"
            strokeLinecap="round"
          />
          <circle cx={curX} cy={curSpotY} r={4.5} fill="#38bdf8" stroke="#ffffff" strokeWidth={1.5} />

          {/* BOTTOM PANEL: UNREALIZED P&L */}
          <text
            x={dims.padLeft}
            y={botTop - 6}
            fill="#94a3b8"
            fontSize="9"
            fontWeight="bold"
            className="uppercase"
          >
            Simulated 2-Leg Debit Vertical Mark-to-Market Unrealized P&amp;L (1 Contract)
          </text>

          {[pnlMax, 0, pnlMin].map((tick, i) => {
            const y = toPnlY(tick);
            return (
              <g key={`pn-${i}`}>
                <line
                  x1={dims.padLeft}
                  x2={dims.width - dims.padRight}
                  y1={y}
                  y2={y}
                  stroke={tick === 0 ? "#475569" : "#1e293b"}
                  strokeDasharray={tick === 0 ? undefined : "3 3"}
                />
                <text
                  x={dims.padLeft - 8}
                  y={y + 3}
                  textAnchor="end"
                  fill="#94a3b8"
                  fontSize="10"
                  className="font-mono-num"
                >
                  {fmtUsd(tick)}
                </text>
              </g>
            );
          })}

          {pnlPath ? (
            <>
              <path
                d={pnlArea}
                fill={pnlPositive ? "rgba(16, 185, 129, 0.16)" : "rgba(244, 63, 94, 0.16)"}
              />
              <path
                d={pnlPath}
                fill="none"
                stroke={pnlPositive ? "#10b981" : "#f43f5e"}
                strokeWidth="2"
                strokeLinejoin="round"
              />
              {curPnl != null && (
                <circle
                  cx={curX}
                  cy={toPnlY(curPnl)}
                  r={4.2}
                  fill={pnlPositive ? "#10b981" : "#f43f5e"}
                  stroke="#ffffff"
                  strokeWidth={1.4}
                />
              )}
            </>
          ) : (
            <text
              x={dims.padLeft + plotW / 2}
              y={zeroPnlY - 6}
              textAnchor="middle"
              fill="#64748b"
              fontSize="11"
            >
              Awaiting NEG_GEX wall break trigger...
            </text>
          )}

          {/* X-axis Labels */}
          <text x={toX(0)} y={totalH - 6} textAnchor="start" fill="#64748b" fontSize="10" className="font-mono-num">
            {frames[0].time_cst}
          </text>
          {frames.length > 4 && (
            <text
              x={toX(Math.floor(frames.length / 2))}
              y={totalH - 6}
              textAnchor="middle"
              fill="#64748b"
              fontSize="10"
              className="font-mono-num"
            >
              {frames[Math.floor(frames.length / 2)].time_cst}
            </text>
          )}
          <text
            x={toX(frames.length - 1)}
            y={totalH - 6}
            textAnchor="end"
            fill="#64748b"
            fontSize="10"
            className="font-mono-num"
          >
            {frames[frames.length - 1].time_cst}
          </text>
        </svg>
      </div>
    </section>
  );
}
