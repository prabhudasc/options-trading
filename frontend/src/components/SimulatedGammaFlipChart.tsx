"use client";

import { useMemo } from "react";
import type { GammaFlipExitReason, GammaFlipSimFrame } from "@/types/market";

interface SimulatedGammaFlipChartProps {
  frames: GammaFlipSimFrame[];
  currentIndex: number;
  entryFrameIndex: number | null;
  exitFrameIndex?: number | null;
  exitReason?: GammaFlipExitReason | null;
  onSeekIndex: (idx: number) => void;
}

function fmtUsd(val: number): string {
  const abs = Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  });
  return `${val >= 0 ? "+" : "-"}$${abs}`;
}

function exitColor(reason: GammaFlipExitReason | null | undefined): string {
  if (reason === "TAKE_PROFIT" || reason === "TRAILING_STOP") return "#10b981";
  if (reason === "STOP_LOSS") return "#f43f5e";
  return "#f59e0b";
}

function exitShortLabel(reason: GammaFlipExitReason | null | undefined): string {
  if (reason === "TRAILING_STOP") return "TRAIL";
  if (reason === "TAKE_PROFIT") return "TP +150%";
  if (reason === "STOP_LOSS") return "SL -35%";
  if (reason === "TIME_STOP") return "45m TIME";
  if (reason === "EOD_FLATTEN") return "EOD";
  return "EXIT";
}

export function SimulatedGammaFlipChart({
  frames,
  currentIndex,
  entryFrameIndex,
  exitFrameIndex = null,
  exitReason = null,
  onSeekIndex,
}: SimulatedGammaFlipChartProps) {
  const dims = {
    width: 880,
    padLeft: 66,
    padRight: 18,
    topH: 180,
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
    gflipPath,
    ema9Path,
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

    const spotVals: number[] = [];
    for (const f of visible) {
      spotVals.push(f.spot);
      if (f.gamma_flip > 0) spotVals.push(f.gamma_flip);
      if (f.ema9 > 0) spotVals.push(f.ema9);
    }
    if (lockedTicket) {
      spotVals.push(lockedTicket.strike, lockedTicket.breakeven);
    }
    const rawSMin = spotVals.length ? Math.min(...spotVals) : 5980;
    const rawSMax = spotVals.length ? Math.max(...spotVals) : 6020;
    const sSpan = Math.max(12, rawSMax - rawSMin);
    const sLo = rawSMin - sSpan * 0.12;
    const sHi = rawSMax + sSpan * 0.12;
    const sY = (v: number) => dims.padTop + ((sHi - v) / (sHi - sLo || 1)) * dims.topH;

    const sPath = visible
      .map((f, i) => `${i === 0 ? "M" : "L"} ${xFn(f.bar_index).toFixed(1)} ${sY(f.spot).toFixed(1)}`)
      .join(" ");

    const gfPath = visible
      .filter((f) => f.gamma_flip > 0)
      .map((f, i) => `${i === 0 ? "M" : "L"} ${xFn(f.bar_index).toFixed(1)} ${sY(f.gamma_flip).toFixed(1)}`)
      .join(" ");

    const ePath = visible
      .filter((f) => f.ema9 > 0)
      .map((f, i) => `${i === 0 ? "M" : "L"} ${xFn(f.bar_index).toFixed(1)} ${sY(f.ema9).toFixed(1)}`)
      .join(" ");

    const pnlPts = visible
      .filter((f) => f.position != null)
      .map((f) => ({ idx: f.bar_index, pnl: f.position!.unrealized_pnl }));
    const pVals = pnlPts.length ? [0, ...pnlPts.map((p) => p.pnl)] : [-500, 0, 800];
    const rawPMin = Math.min(...pVals);
    const rawPMax = Math.max(...pVals);
    const pSpan = Math.max(350, rawPMax - rawPMin);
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
      gflipPath: gfPath,
      ema9Path: ePath,
      toPnlY: pY,
      pnlMin: pLo,
      pnlMax: pHi,
      zeroPnlY: zY,
      pnlPath: pPath,
      pnlArea: pArea,
    };
  }, [
    frames.length,
    visible,
    lockedTicket,
    plotW,
    dims.padLeft,
    dims.padTop,
    dims.topH,
    dims.botH,
    botTop,
  ]);

  if (frames.length === 0 || !currentFrame) return null;

  const curX = toX(currentFrame.bar_index);
  const curSpotY = toSpotY(currentFrame.spot);
  const curPnl = currentFrame.position?.unrealized_pnl ?? null;
  const entryX = entryFrameIndex != null ? toX(entryFrameIndex) : null;
  const exitX = exitFrameIndex != null ? toX(exitFrameIndex) : null;
  const showExitMarker = exitX != null && exitFrameIndex != null && currentIndex >= exitFrameIndex;
  const pnlPositive = (curPnl ?? 0) >= 0;
  const exCol = exitColor(exitReason);

  return (
    <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs font-bold tracking-wider text-slate-200 uppercase">
          Intraday Scalp Replay Chart — SPX Spot vs. Dealer Gamma Flip, EMA9, Entry/Exit Markers &amp; Option MTM P&amp;L
        </div>
        <div className="flex flex-wrap items-center gap-3 font-mono-num text-[10px] text-slate-400">
          <span className="inline-flex items-center gap-1 text-sky-300">
            <span className="h-0.5 w-3 bg-sky-400 inline-block" /> SPX Spot
          </span>
          <span className="inline-flex items-center gap-1 text-amber-300">
            <span className="h-0.5 w-3 border-t border-dashed border-amber-400 inline-block" /> Gamma Flip
          </span>
          <span className="inline-flex items-center gap-1 text-violet-300">
            <span className="h-0.5 w-3 border-t border-dotted border-violet-400 inline-block" /> EMA9
          </span>
          <span className="text-slate-500">Click chart to scrub</span>
        </div>
      </div>

      <div className="w-full overflow-x-auto">
        <svg
          viewBox={`0 0 ${dims.width} ${totalH}`}
          className="h-80 w-full select-none cursor-pointer"
          role="img"
          aria-label="Simulated Gamma-Flip Core Scalp Intraday Spot and PnL Chart"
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

          {/* Shaded Active Scalp Window between Entry & Exit */}
          {entryX != null && entryFrameIndex != null && currentIndex >= entryFrameIndex && (
            <rect
              x={entryX}
              y={dims.padTop}
              width={Math.max(
                2,
                (showExitMarker && exitX != null ? exitX : curX) - entryX
              )}
              height={dims.topH}
              fill="rgba(56, 189, 248, 0.06)"
            />
          )}

          {/* Strike & Breakeven Lines */}
          {lockedTicket && (
            <>
              <line
                x1={entryX ?? dims.padLeft}
                x2={showExitMarker && exitX != null ? exitX : dims.width - dims.padRight}
                y1={toSpotY(lockedTicket.strike)}
                y2={toSpotY(lockedTicket.strike)}
                stroke="#38bdf8"
                strokeWidth="1.1"
                strokeDasharray="2 3"
                strokeOpacity="0.8"
              />
              <line
                x1={entryX ?? dims.padLeft}
                x2={showExitMarker && exitX != null ? exitX : dims.width - dims.padRight}
                y1={toSpotY(lockedTicket.breakeven)}
                y2={toSpotY(lockedTicket.breakeven)}
                stroke="#10b981"
                strokeWidth="1.1"
                strokeDasharray="4 2"
                strokeOpacity="0.7"
              />
            </>
          )}

          {/* Gamma Flip Trajectory */}
          {gflipPath && (
            <path
              d={gflipPath}
              fill="none"
              stroke="#f59e0b"
              strokeWidth="1.4"
              strokeOpacity="0.85"
              strokeDasharray="5 3"
            />
          )}

          {/* EMA9 Trajectory */}
          {ema9Path && (
            <path
              d={ema9Path}
              fill="none"
              stroke="#a78bfa"
              strokeWidth="1.1"
              strokeOpacity="0.7"
              strokeDasharray="2 2"
            />
          )}

          {/* Entry Vertical Marker */}
          {entryX != null && entryFrameIndex != null && currentIndex >= entryFrameIndex && (
            <>
              <line
                x1={entryX}
                x2={entryX}
                y1={dims.padTop}
                y2={botTop + dims.botH}
                stroke="#38bdf8"
                strokeWidth="1.3"
                strokeDasharray="3 2"
              />
              <text
                x={entryX + 4}
                y={dims.padTop + 10}
                fill="#38bdf8"
                fontSize="9"
                fontWeight="bold"
                className="font-mono-num"
              >
                FILL {frames[entryFrameIndex]?.time_cst}
              </text>
            </>
          )}

          {/* Exit Vertical Marker (SL / TRAIL / TP / TIME / EOD) */}
          {showExitMarker && exitX != null && exitFrameIndex != null && (
            <>
              <line
                x1={exitX}
                x2={exitX}
                y1={dims.padTop}
                y2={botTop + dims.botH}
                stroke={exCol}
                strokeWidth="1.5"
                strokeDasharray="3 2"
              />
              <text
                x={Math.min(dims.width - dims.padRight - 72, exitX + 4)}
                y={dims.padTop + 22}
                fill={exCol}
                fontSize="9"
                fontWeight="bold"
                className="font-mono-num"
              >
                {exitShortLabel(exitReason)} {frames[exitFrameIndex]?.time_cst}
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

          {/* BOTTOM PANEL: CORE SCALP MTM P&L */}
          <text
            x={dims.padLeft}
            y={botTop - 6}
            fill="#94a3b8"
            fontSize="9"
            fontWeight="bold"
            className="uppercase"
          >
            Core Scalp Mark-to-Market P&amp;L (-35% SL • Trail +40%/20% • +150% TP • 45m Time Stop)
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
              Awaiting Dealer Gamma-Flip impulse cross (VIX ≥ floor)...
            </text>
          )}

          {/* X-axis Labels */}
          <text
            x={toX(0)}
            y={totalH - 6}
            textAnchor="start"
            fill="#64748b"
            fontSize="10"
            className="font-mono-num"
          >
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
