"use client";

import { useMemo, useState } from "react";
import { BarChart2, TrendingUp } from "lucide-react";
import type { Last30mEquityPoint } from "@/types/market";

interface Last30mEquityChartProps {
  points: Last30mEquityPoint[];
  fallbackStrategyLabel?: string;
  limitSeriesLabel?: string;
  naturalSeriesLabel?: string;
  dailyTitle?: string;
}

type ViewMode = "EQUITY" | "DAILY";

function fmtUsd(val: number): string {
  const abs = Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  });
  return `${val >= 0 ? "+" : "-"}$${abs}`;
}

export function Last30mEquityChart({
  points,
  fallbackStrategyLabel = "Iron Butterfly",
  limitSeriesLabel = "Limit Credit",
  naturalSeriesLabel = "Natural Bid/Ask",
  dailyTitle = "Daily Trade Net P&L (Limit Credit, 1 Contract)",
}: Last30mEquityChartProps) {
  const [mode, setMode] = useState<ViewMode>("EQUITY");
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const dims = { width: 860, height: 220, padLeft: 68, padRight: 18, padTop: 18, padBottom: 28 };
  const plotW = dims.width - dims.padLeft - dims.padRight;
  const plotH = dims.height - dims.padTop - dims.padBottom;

  const { minVal, maxVal, zeroY, mapped } = useMemo(() => {
    if (points.length === 0) {
      return {
        minVal: -500,
        maxVal: 500,
        zeroY: dims.padTop + plotH / 2,
        mapped: [] as Array<{
          idx: number;
          x: number;
          yLim: number;
          yNat: number;
          yDaily: number;
          pt: Last30mEquityPoint;
        }>,
      };
    }

    const vals =
      mode === "EQUITY"
        ? points.flatMap((p) => [p.cumulative_limit_pnl, p.cumulative_natural_pnl])
        : points.map((p) => p.daily_limit_pnl);

    const rawMin = Math.min(0, ...vals);
    const rawMax = Math.max(0, ...vals);
    const span = Math.max(200, rawMax - rawMin);
    const lo = rawMin - span * 0.08;
    const hi = rawMax + span * 0.08;
    const toY = (v: number) => dims.padTop + ((hi - v) / (hi - lo || 1)) * plotH;
    const stepX = points.length === 1 ? 0 : plotW / (points.length - 1);

    const arr = points.map((pt, idx) => {
      const x = points.length === 1 ? dims.padLeft + plotW / 2 : dims.padLeft + idx * stepX;
      return {
        idx,
        x,
        yLim: toY(pt.cumulative_limit_pnl),
        yNat: toY(pt.cumulative_natural_pnl),
        yDaily: toY(pt.daily_limit_pnl),
        pt,
      };
    });

    return { minVal: lo, maxVal: hi, zeroY: toY(0), mapped: arr };
  }, [points, mode, plotW, plotH, dims.padLeft, dims.padTop]);

  const limPath = useMemo(() => {
    if (mapped.length === 0) return "";
    return mapped
      .map((m, i) => `${i === 0 ? "M" : "L"} ${m.x.toFixed(1)} ${m.yLim.toFixed(1)}`)
      .join(" ");
  }, [mapped]);

  const natPath = useMemo(() => {
    if (mapped.length === 0) return "";
    return mapped
      .map((m, i) => `${i === 0 ? "M" : "L"} ${m.x.toFixed(1)} ${m.yNat.toFixed(1)}`)
      .join(" ");
  }, [mapped]);

  const areaPath = useMemo(() => {
    if (mapped.length === 0) return "";
    const first = mapped[0];
    const last = mapped[mapped.length - 1];
    return `${limPath} L ${last.x.toFixed(1)} ${zeroY.toFixed(1)} L ${first.x.toFixed(1)} ${zeroY.toFixed(1)} Z`;
  }, [limPath, mapped, zeroY]);

  const last = mapped.length > 0 ? mapped[mapped.length - 1] : null;
  const active = hoveredIdx != null && mapped[hoveredIdx] ? mapped[hoveredIdx] : null;
  const isPos = (last?.pt.cumulative_limit_pnl ?? 0) >= 0;
  const barWidth = Math.max(2, Math.min(18, (plotW / Math.max(1, mapped.length)) * 0.7));
  const yTicks = [maxVal, (maxVal + minVal) / 2, minVal];

  return (
    <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
            {mode === "EQUITY"
              ? "Cumulative Equity Curve (Limit vs. Brutal Natural Bid/Ask)"
              : dailyTitle}
          </h3>
          {last && (
            <>
              <span
                className={`font-mono-num rounded border px-1.5 py-0.5 text-[10px] font-bold ${
                  last.pt.cumulative_limit_pnl >= 0
                    ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                    : "border-rose-500/40 bg-rose-500/15 text-rose-300"
                }`}
              >
                Lim {fmtUsd(last.pt.cumulative_limit_pnl)}
              </span>
              <span className="font-mono-num rounded border border-sky-500/35 bg-sky-500/10 px-1.5 py-0.5 text-[10px] font-semibold text-sky-300">
                Nat {fmtUsd(last.pt.cumulative_natural_pnl)}
              </span>
            </>
          )}
        </div>

        <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
          <button
            type="button"
            onClick={() => setMode("EQUITY")}
            className={`inline-flex items-center gap-1 rounded px-2.5 py-1 text-[11px] font-semibold transition-colors ${
              mode === "EQUITY"
                ? "bg-sky-500/20 text-sky-300"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            <TrendingUp className="h-3 w-3" />
            Equity Curve
          </button>
          <button
            type="button"
            onClick={() => setMode("DAILY")}
            className={`inline-flex items-center gap-1 rounded px-2.5 py-1 text-[11px] font-semibold transition-colors ${
              mode === "DAILY"
                ? "bg-sky-500/20 text-sky-300"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            <BarChart2 className="h-3 w-3" />
            Daily P&amp;L
          </button>
        </div>
      </div>

      {/* Hover inspection bar */}
      <div className="flex min-h-[24px] flex-wrap items-center justify-between gap-2 rounded border border-slate-800/70 bg-[#070b11] px-3 py-1 font-mono-num text-[11px]">
        {active ? (
          <div className="flex flex-wrap items-center gap-3">
            <span className="font-bold text-white">{active.pt.date}</span>
            <span className="text-slate-400">
              {active.pt.strategy === "BEAR_CALL_SPREAD"
                ? "Bear Call"
                : active.pt.strategy === "BULL_PUT_SPREAD"
                  ? "Bull Put"
                  : active.pt.daily_limit_pnl !== 0
                    ? fallbackStrategyLabel
                    : "Stand Down"}
            </span>
            <span
              className={
                active.pt.daily_limit_pnl > 0
                  ? "text-emerald-400"
                  : active.pt.daily_limit_pnl < 0
                    ? "text-rose-400"
                    : "text-slate-500"
              }
            >
              Day: {fmtUsd(active.pt.daily_limit_pnl)}
            </span>
            <span className="text-emerald-300 font-semibold">
              Cum Lim: {fmtUsd(active.pt.cumulative_limit_pnl)}
            </span>
            <span className="text-sky-300">
              Cum Nat: {fmtUsd(active.pt.cumulative_natural_pnl)}
            </span>
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-4 text-slate-500">
            <span>Hover curve to inspect any session.</span>
            <span className="inline-flex items-center gap-1.5 text-emerald-400">
              <span className="h-0.5 w-3 bg-emerald-400 inline-block" /> {limitSeriesLabel}
            </span>
            <span className="inline-flex items-center gap-1.5 text-sky-400">
              <span className="h-0.5 w-3 bg-sky-400 inline-block border-t border-dashed border-sky-400" /> {naturalSeriesLabel}
            </span>
          </div>
        )}
      </div>

      {mapped.length === 0 ? (
        <div className="flex h-44 items-center justify-center text-xs text-slate-500">
          No historical sessions in selected range.
        </div>
      ) : (
        <div className="w-full overflow-x-auto">
          <svg
            viewBox={`0 0 ${dims.width} ${dims.height}`}
            className="h-56 w-full select-none"
            role="img"
            aria-label="Last 30 Mins Historical Equity Curve"
            onMouseLeave={() => setHoveredIdx(null)}
          >
            {yTicks.map((tick, i) => {
              const y = dims.padTop + ((maxVal - tick) / (maxVal - minVal || 1)) * plotH;
              return (
                <g key={i}>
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
                    {fmtUsd(tick)}
                  </text>
                </g>
              );
            })}

            <line
              x1={dims.padLeft}
              x2={dims.width - dims.padRight}
              y1={zeroY}
              y2={zeroY}
              stroke="#475569"
              strokeWidth="1"
            />

            {mode === "EQUITY" ? (
              <>
                <path
                  d={areaPath}
                  fill={isPos ? "rgba(16, 185, 129, 0.12)" : "rgba(244, 63, 94, 0.12)"}
                />
                <path
                  d={natPath}
                  fill="none"
                  stroke="#38bdf8"
                  strokeWidth="1.5"
                  strokeDasharray="4 3"
                  strokeLinejoin="round"
                />
                <path
                  d={limPath}
                  fill="none"
                  stroke={isPos ? "#10b981" : "#f43f5e"}
                  strokeWidth="2.2"
                  strokeLinejoin="round"
                  strokeLinecap="round"
                />
                {active && (
                  <>
                    <line
                      x1={active.x}
                      x2={active.x}
                      y1={dims.padTop}
                      y2={dims.height - dims.padBottom}
                      stroke="#475569"
                      strokeDasharray="2 2"
                    />
                    <circle
                      cx={active.x}
                      cy={active.yLim}
                      r={4.5}
                      fill="#10b981"
                      stroke="#0b111b"
                      strokeWidth={1.5}
                    />
                  </>
                )}
                {mapped.map((m) => (
                  <rect
                    key={m.pt.date}
                    x={m.x - Math.max(2, plotW / Math.max(1, mapped.length) / 2)}
                    y={dims.padTop}
                    width={Math.max(4, plotW / Math.max(1, mapped.length))}
                    height={plotH}
                    fill="transparent"
                    onMouseEnter={() => setHoveredIdx(m.idx)}
                  />
                ))}
              </>
            ) : (
              mapped.map((m) => {
                if (m.pt.daily_limit_pnl === 0) return null;
                const top = Math.min(m.yDaily, zeroY);
                const h = Math.max(2, Math.abs(m.yDaily - zeroY));
                return (
                  <rect
                    key={m.pt.date}
                    x={m.x - barWidth / 2}
                    y={top}
                    width={barWidth}
                    height={h}
                    rx={1.5}
                    fill={m.pt.daily_limit_pnl > 0 ? "#10b981" : "#f43f5e"}
                    opacity={hoveredIdx === m.idx ? 1 : 0.85}
                    onMouseEnter={() => setHoveredIdx(m.idx)}
                  />
                );
              })
            )}

            {/* Start / Mid / End X-axis labels */}
            <text
              x={mapped[0].x}
              y={dims.height - 6}
              textAnchor="start"
              fill="#64748b"
              fontSize="10"
              className="font-mono-num"
            >
              {mapped[0].pt.date}
            </text>
            {mapped.length > 4 && (
              <text
                x={mapped[Math.floor(mapped.length / 2)].x}
                y={dims.height - 6}
                textAnchor="middle"
                fill="#64748b"
                fontSize="10"
                className="font-mono-num"
              >
                {mapped[Math.floor(mapped.length / 2)].pt.date}
              </text>
            )}
            {mapped.length > 1 && (
              <text
                x={mapped[mapped.length - 1].x}
                y={dims.height - 6}
                textAnchor="end"
                fill="#64748b"
                fontSize="10"
                className="font-mono-num"
              >
                {mapped[mapped.length - 1].pt.date}
              </text>
            )}
          </svg>
        </div>
      )}
    </section>
  );
}
