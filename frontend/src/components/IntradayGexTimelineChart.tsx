"use client";

import { useMemo, useState } from "react";
import { Activity, Calendar, Loader2 } from "lucide-react";
import type { GexHistoryPoint, GexHistorySource } from "@/types/market";

interface IntradayGexTimelineChartProps {
  ticker: string;
  selectedDate: string;
  availableDates: string[];
  source: GexHistorySource;
  points: GexHistoryPoint[];
  loading: boolean;
  error: string | null;
  onSelectDate: (dateStr: string) => void;
}

function formatGexCompact(val: number): string {
  const abs = Math.abs(val);
  const sign = val >= 0 ? "+" : "-";
  if (abs >= 1_000_000_000) return `${sign}$${(abs / 1_000_000_000).toFixed(2)}B`;
  if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(1)}M`;
  if (abs >= 1_000) return `${sign}$${(abs / 1_000).toFixed(0)}K`;
  return `${sign}$${abs.toFixed(0)}`;
}

function formatDeltaPts(val: number, decimals = 0): string {
  if (Math.abs(val) < 0.05) return "0";
  return `${val > 0 ? "+" : "-"}${Math.abs(val).toFixed(decimals)}`;
}

export function IntradayGexTimelineChart({
  ticker,
  selectedDate,
  availableDates,
  source,
  points,
  loading,
  error,
  onSelectDate,
}: IntradayGexTimelineChartProps) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const chart = useMemo(() => {
    if (points.length === 0) return null;

    const width = 920;
    const priceTop = 14;
    const priceHeight = 165;
    const gexTop = 205;
    const gexHeight = 95;
    const leftPad = 56;
    const rightPad = 14;
    const plotW = width - leftPad - rightPad;

    // Price Y bounds covering Spot, Call Wall, Put Wall, and Gamma Flip
    let minP = Infinity;
    let maxP = -Infinity;
    for (const p of points) {
      minP = Math.min(minP, p.spot, p.put_wall, p.call_wall, p.gamma_flip);
      maxP = Math.max(maxP, p.spot, p.put_wall, p.call_wall, p.gamma_flip);
    }
    const pPad = Math.max(5, (maxP - minP) * 0.08);
    minP -= pPad;
    maxP += pPad;
    const pSpan = Math.max(1, maxP - minP);

    // Clamp extreme last-minute 0DTE gamma spike using 98th percentile so intraday curve stays readable
    const absGexSorted = points.map((p) => Math.abs(p.net_gex)).sort((a, b) => a - b);
    const p98 = absGexSorted[Math.min(absGexSorted.length - 1, Math.floor(absGexSorted.length * 0.98))] || 1;
    const maxAbsGex = Math.max(p98 * 1.15, 1);

    const xFor = (i: number) =>
      points.length <= 1 ? leftPad + plotW / 2 : leftPad + (i / (points.length - 1)) * plotW;
    const yPrice = (v: number) => priceTop + ((maxP - v) / pSpan) * priceHeight;
    const gexZeroY = gexTop + gexHeight / 2;
    const yGex = (v: number) => {
      const clamped = Math.max(-maxAbsGex, Math.min(maxAbsGex, v));
      return gexZeroY - (clamped / maxAbsGex) * (gexHeight / 2 - 4);
    };

    const buildLine = (getter: (p: GexHistoryPoint) => number) =>
      points.map((p, i) => `${i === 0 ? "M" : "L"}${xFor(i).toFixed(1)},${yPrice(getter(p)).toFixed(1)}`).join(" ");

    const spotPath = buildLine((p) => p.spot);
    const cwPath = buildLine((p) => p.call_wall);
    const pwPath = buildLine((p) => p.put_wall);
    const gfPath = buildLine((p) => p.gamma_flip);

    // Net GEX line + split positive/negative fill segments
    const gexLinePath = points
      .map((p, i) => `${i === 0 ? "M" : "L"}${xFor(i).toFixed(1)},${yGex(p.net_gex).toFixed(1)}`)
      .join(" ");

    // Price grid ticks (4 levels)
    const priceTicks = [0, 0.33, 0.67, 1].map((frac) => {
      const val = maxP - frac * pSpan;
      return { val, y: priceTop + frac * priceHeight };
    });

    // Time ticks (up to 6 evenly spaced labels)
    const timeTickIndices: number[] = [];
    const step = Math.max(1, Math.floor((points.length - 1) / 5));
    for (let i = 0; i < points.length; i += step) {
      timeTickIndices.push(i);
    }
    if (timeTickIndices[timeTickIndices.length - 1] !== points.length - 1) {
      timeTickIndices.push(points.length - 1);
    }

    return {
      width,
      height: 325,
      leftPad,
      rightPad,
      plotW,
      priceTop,
      priceHeight,
      gexTop,
      gexHeight,
      gexZeroY,
      maxAbsGex,
      xFor,
      yPrice,
      yGex,
      spotPath,
      cwPath,
      pwPath,
      gfPath,
      gexLinePath,
      priceTicks,
      timeTickIndices,
    };
  }, [points]);

  const openPt = points.length > 0 ? points[0] : null;
  const activeIdx =
    hoverIdx !== null && hoverIdx >= 0 && hoverIdx < points.length
      ? hoverIdx
      : points.length > 0
      ? points.length - 1
      : null;
  const activePt = activeIdx !== null ? points[activeIdx] : null;

  const quickDates = availableDates.slice(0, 6);

  return (
    <section
      data-testid="intraday-gex-timeline"
      className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden"
    >
      {/* Header & Date Selector */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 px-4 py-2.5">
        <div className="flex items-center gap-2">
          <Activity className="h-4 w-4 text-sky-400" />
          <div>
            <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
              {ticker} Intraday GEX Shift Timeline
            </h2>
            <p className="text-[11px] text-slate-400">
              Full-session Spot, Call Wall, Put Wall, γ Flip &amp; Total Net GEX evolution (CST)
            </p>
          </div>
          {source !== "EMPTY" && (
            <span
              className={`rounded border px-1.5 py-0.5 font-mono-num text-[10px] font-bold uppercase ${
                source === "RECORDED_LIVE"
                  ? "border-amber-500/40 bg-amber-500/15 text-amber-300"
                  : "border-sky-500/40 bg-sky-500/15 text-sky-300"
              }`}
            >
              {source === "RECORDED_LIVE" ? "Recorded Live" : "Cached 1m"}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {quickDates.map((d) => (
            <button
              key={d}
              type="button"
              onClick={() => onSelectDate(d)}
              className={`rounded border px-2 py-0.5 font-mono-num text-[10px] font-semibold transition-colors ${
                selectedDate === d
                  ? "border-sky-500/50 bg-sky-500/20 text-sky-200"
                  : "border-slate-800 bg-[#070b11] text-slate-400 hover:text-slate-200"
              }`}
            >
              {d.slice(5)}
            </button>
          ))}
          {availableDates.length > 0 && (
            <label className="inline-flex items-center gap-1 rounded border border-slate-800 bg-[#070b11] px-2 py-0.5 text-[10px] text-slate-400">
              <Calendar className="h-3 w-3 text-slate-500" />
              <select
                aria-label="Select GEX history date"
                value={selectedDate}
                onChange={(e) => onSelectDate(e.target.value)}
                className="bg-transparent font-mono-num text-[11px] font-semibold text-slate-200 focus:outline-none"
              >
                {availableDates.map((d) => (
                  <option key={d} value={d} className="bg-[#0b111b] text-slate-200">
                    {d}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
      </div>

      {/* Live / Hover Readout Strip */}
      {activePt && openPt && (
        <div
          data-testid="gex-timeline-readout"
          className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-slate-800/70 bg-[#080d15] px-4 py-1.5 font-mono-num text-[11px]"
        >
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
            <span className="font-bold text-slate-200">{activePt.time_cst}</span>
            <span className="text-sky-300">
              Spot <strong>{activePt.spot.toFixed(2)}</strong>
            </span>
            <span className="text-emerald-400">
              CW <strong>{activePt.call_wall.toFixed(0)}</strong>{" "}
              <span className="text-slate-400">({formatDeltaPts(activePt.call_wall - openPt.call_wall)})</span>
            </span>
            <span className="text-rose-400">
              PW <strong>{activePt.put_wall.toFixed(0)}</strong>{" "}
              <span className="text-slate-400">({formatDeltaPts(activePt.put_wall - openPt.put_wall)})</span>
            </span>
            <span className="text-amber-400">
              γFlip <strong>{activePt.gamma_flip.toFixed(1)}</strong>{" "}
              <span className="text-slate-400">({formatDeltaPts(activePt.gamma_flip - openPt.gamma_flip, 1)})</span>
            </span>
            <span className={activePt.net_gex >= 0 ? "text-emerald-400" : "text-rose-400"}>
              Net GEX <strong>{formatGexCompact(activePt.net_gex)}</strong>{" "}
              <span className="text-slate-400">(Δ {formatGexCompact(activePt.net_gex - openPt.net_gex)})</span>
            </span>
          </div>
          <div className="flex items-center gap-3 text-[10px] text-slate-400">
            <span className="inline-flex items-center gap-1"><span className="h-0.5 w-3 bg-sky-300" />Spot</span>
            <span className="inline-flex items-center gap-1"><span className="h-0.5 w-3 bg-emerald-400" />CW</span>
            <span className="inline-flex items-center gap-1"><span className="h-0.5 w-3 bg-rose-400" />PW</span>
            <span className="inline-flex items-center gap-1"><span className="h-0.5 w-3 border-b border-dashed border-amber-400" />γFlip</span>
          </div>
        </div>
      )}

      {/* Chart Canvas */}
      <div className="p-3">
        {loading ? (
          <div className="flex h-64 items-center justify-center gap-2 text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-sky-400" />
            Computing intraday GEX shift timeline...
          </div>
        ) : error ? (
          <div className="flex h-64 items-center justify-center text-xs text-rose-300">{error}</div>
        ) : !chart ? (
          <div className="flex h-64 items-center justify-center text-xs text-slate-500">
            No recorded live ticks or cached 1m option chains found for {ticker} on {selectedDate}.
          </div>
        ) : (
          <svg
            viewBox={`0 0 ${chart.width} ${chart.height}`}
            className="w-full h-auto select-none"
            onMouseLeave={() => setHoverIdx(null)}
            onMouseMove={(e) => {
              const rect = e.currentTarget.getBoundingClientRect();
              const relX = ((e.clientX - rect.left) / rect.width) * chart.width;
              const ratio = Math.max(0, Math.min(1, (relX - chart.leftPad) / chart.plotW));
              setHoverIdx(Math.round(ratio * (points.length - 1)));
            }}
          >
            {/* Top Panel Grid (Price / Walls) */}
            {chart.priceTicks.map((t, idx) => (
              <g key={idx}>
                <line
                  x1={chart.leftPad}
                  x2={chart.width - chart.rightPad}
                  y1={t.y}
                  y2={t.y}
                  stroke="#1e293b"
                  strokeWidth="1"
                  strokeDasharray="2 3"
                />
                <text
                  x={chart.leftPad - 6}
                  y={t.y + 3}
                  textAnchor="end"
                  fill="#64748b"
                  fontSize="10"
                  fontFamily="monospace"
                >
                  {t.val.toFixed(0)}
                </text>
              </g>
            ))}

            {/* Walls, Gamma Flip & Spot Lines */}
            <path d={chart.cwPath} fill="none" stroke="#34d399" strokeWidth="1.5" opacity="0.85" />
            <path d={chart.pwPath} fill="none" stroke="#fb7185" strokeWidth="1.5" opacity="0.85" />
            <path
              d={chart.gfPath}
              fill="none"
              stroke="#fbbf24"
              strokeWidth="1.25"
              strokeDasharray="4 3"
              opacity="0.85"
            />
            <path d={chart.spotPath} fill="none" stroke="#38bdf8" strokeWidth="2" />

            {/* Divider between Price Panel and Net GEX Panel */}
            <line
              x1={chart.leftPad}
              x2={chart.width - chart.rightPad}
              y1={chart.gexTop - 12}
              y2={chart.gexTop - 12}
              stroke="#1e293b"
              strokeWidth="1"
            />
            <text
              x={chart.leftPad}
              y={chart.gexTop - 2}
              fill="#64748b"
              fontSize="9"
              fontFamily="monospace"
            >
              TOTAL NET GEX (vs $0 ZERO LINE)
            </text>

            {/* Net GEX Zero Axis & Axis Labels */}
            <line
              x1={chart.leftPad}
              x2={chart.width - chart.rightPad}
              y1={chart.gexZeroY}
              y2={chart.gexZeroY}
              stroke="#475569"
              strokeWidth="1"
              strokeDasharray="3 3"
            />
            <text x={chart.leftPad - 6} y={chart.gexTop + 8} textAnchor="end" fill="#34d399" fontSize="9" fontFamily="monospace">
              {formatGexCompact(chart.maxAbsGex)}
            </text>
            <text x={chart.leftPad - 6} y={chart.gexZeroY + 3} textAnchor="end" fill="#94a3b8" fontSize="9" fontFamily="monospace">
              $0
            </text>
            <text x={chart.leftPad - 6} y={chart.gexTop + chart.gexHeight} textAnchor="end" fill="#fb7185" fontSize="9" fontFamily="monospace">
              {formatGexCompact(-chart.maxAbsGex)}
            </text>

            {/* Net GEX Diverging Bars */}
            {points.map((p, i) => {
              const x = chart.xFor(i);
              const y = chart.yGex(p.net_gex);
              const barW = Math.max(1.2, chart.plotW / Math.max(1, points.length) - 0.3);
              const isPos = p.net_gex >= 0;
              return (
                <rect
                  key={p.time}
                  x={x - barW / 2}
                  y={isPos ? y : chart.gexZeroY}
                  width={barW}
                  height={Math.max(1, Math.abs(y - chart.gexZeroY))}
                  fill={isPos ? "#10b981" : "#f43f5e"}
                  opacity="0.65"
                />
              );
            })}
            <path d={chart.gexLinePath} fill="none" stroke="#e2e8f0" strokeWidth="1" opacity="0.55" />

            {/* X-Axis CST Time Labels */}
            {chart.timeTickIndices.map((idx) => (
              <text
                key={idx}
                x={chart.xFor(idx)}
                y={chart.height - 6}
                textAnchor="middle"
                fill="#64748b"
                fontSize="10"
                fontFamily="monospace"
              >
                {points[idx].time_cst.replace(" CST", "")}
              </text>
            ))}

            {/* Hover Crosshair */}
            {activeIdx !== null && activePt && (
              <g>
                <line
                  x1={chart.xFor(activeIdx)}
                  x2={chart.xFor(activeIdx)}
                  y1={chart.priceTop}
                  y2={chart.gexTop + chart.gexHeight}
                  stroke="#94a3b8"
                  strokeWidth="1"
                  strokeDasharray="2 2"
                />
                <circle
                  cx={chart.xFor(activeIdx)}
                  cy={chart.yPrice(activePt.spot)}
                  r="3.5"
                  fill="#38bdf8"
                  stroke="#0b111b"
                  strokeWidth="1.5"
                />
              </g>
            )}
          </svg>
        )}
      </div>
    </section>
  );
}
