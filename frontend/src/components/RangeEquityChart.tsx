"use client";

import { useMemo, useState } from "react";
import { BarChart2, TrendingUp } from "lucide-react";
import type { DailyBacktestRow } from "@/types/market";

export interface RangeEquityChartProps {
  dailyResults: DailyBacktestRow[];
  selectedDate: string | null;
  onSelectDate: (date: string | null) => void;
}

type ChartViewMode = "EQUITY" | "DAILY";

function formatUsd(val: number): string {
  const abs = Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  });
  return `${val >= 0 ? "+" : "-"}$${abs}`;
}

export function RangeEquityChart({
  dailyResults,
  selectedDate,
  onSelectDate,
}: RangeEquityChartProps) {
  const [viewMode, setViewMode] = useState<ChartViewMode>("EQUITY");
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const okDays = useMemo(
    () => dailyResults.filter((d) => d.status === "ok"),
    [dailyResults]
  );

  const dims = { width: 820, height: 220, padLeft: 66, padRight: 18, padTop: 18, padBottom: 30 };
  const plotW = dims.width - dims.padLeft - dims.padRight;
  const plotH = dims.height - dims.padTop - dims.padBottom;

  const { minVal, maxVal, zeroY, points } = useMemo(() => {
    if (okDays.length === 0) {
      return {
        minVal: -100,
        maxVal: 100,
        zeroY: dims.padTop + plotH / 2,
        points: [] as Array<{
          idx: number;
          x: number;
          y: number;
          val: number;
          row: DailyBacktestRow;
        }>,
      };
    }

    const values = okDays.map((d) =>
      viewMode === "EQUITY" ? d.cumulative_pnl_contract : d.net_pnl_contract
    );
    const rawMin = Math.min(0, ...values);
    const rawMax = Math.max(0, ...values);
    const span = Math.max(100, rawMax - rawMin);
    const lo = rawMin - span * 0.1;
    const hi = rawMax + span * 0.1;

    const toY = (v: number) =>
      dims.padTop + ((hi - v) / (hi - lo || 1)) * plotH;

    const stepX = okDays.length === 1 ? 0 : plotW / (okDays.length - 1);
    const pts = okDays.map((row, idx) => {
      const val = values[idx];
      const x =
        okDays.length === 1
          ? dims.padLeft + plotW / 2
          : dims.padLeft + idx * stepX;
      return { idx, x, y: toY(val), val, row };
    });

    return { minVal: lo, maxVal: hi, zeroY: toY(0), points: pts };
  }, [okDays, viewMode, plotW, plotH, dims.padLeft, dims.padTop]);

  const activeHover =
    hoveredIdx != null && points[hoveredIdx] ? points[hoveredIdx] : null;
  const lastPoint = points.length > 0 ? points[points.length - 1] : null;

  const linePath = useMemo(() => {
    if (points.length === 0) return "";
    return points
      .map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`)
      .join(" ");
  }, [points]);

  const areaPath = useMemo(() => {
    if (points.length === 0) return "";
    const first = points[0];
    const last = points[points.length - 1];
    return `${linePath} L ${last.x.toFixed(1)} ${zeroY.toFixed(1)} L ${first.x.toFixed(1)} ${zeroY.toFixed(1)} Z`;
  }, [linePath, points, zeroY]);

  const isPositiveEnd = (lastPoint?.val ?? 0) >= 0;
  const lineStroke = isPositiveEnd ? "#10b981" : "#f43f5e";
  const areaFill = isPositiveEnd ? "rgba(16, 185, 129, 0.14)" : "rgba(244, 63, 94, 0.14)";

  const barWidth = useMemo(() => {
    if (points.length === 0) return 12;
    return Math.max(4, Math.min(28, (plotW / Math.max(1, points.length)) * 0.65));
  }, [points.length, plotW]);

  const yTicks = useMemo(() => {
    const mid = (minVal + maxVal) / 2;
    return [maxVal, mid, minVal];
  }, [minVal, maxVal]);

  return (
    <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
            {viewMode === "EQUITY"
              ? "Cumulative Equity Curve (1 Contract)"
              : "Daily Net P&L Breakdown (1 Contract)"}
          </h2>
          {lastPoint && (
            <span
              className={`font-mono-num rounded border px-1.5 py-0.5 text-[10px] font-bold ${
                lastPoint.row.cumulative_pnl_contract >= 0
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  : "border-rose-500/40 bg-rose-500/15 text-rose-300"
              }`}
            >
              {formatUsd(lastPoint.row.cumulative_pnl_contract)}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2">
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
            <button
              type="button"
              onClick={() => setViewMode("EQUITY")}
              className={`inline-flex items-center gap-1 rounded px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                viewMode === "EQUITY"
                  ? "bg-sky-500/20 text-sky-300"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <TrendingUp className="h-3 w-3" />
              Cumulative Equity
            </button>
            <button
              type="button"
              onClick={() => setViewMode("DAILY")}
              className={`inline-flex items-center gap-1 rounded px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                viewMode === "DAILY"
                  ? "bg-sky-500/20 text-sky-300"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <BarChart2 className="h-3 w-3" />
              Daily P&amp;L
            </button>
          </div>
        </div>
      </div>

      {/* Hover Tooltip Bar */}
      <div className="flex min-h-[22px] flex-wrap items-center justify-between gap-2 rounded border border-slate-800/70 bg-[#070b11] px-3 py-1 font-mono-num text-[11px]">
        {activeHover ? (
          <div className="flex flex-wrap items-center gap-3">
            <span className="font-bold text-white">{activeHover.row.date}</span>
            <span className="text-slate-400">
              {activeHover.row.total_trades} trades ({activeHover.row.wins}W/{activeHover.row.losses}L •{" "}
              {activeHover.row.win_rate_pct.toFixed(1)}%)
            </span>
            <span
              className={
                activeHover.row.net_pnl_contract >= 0 ? "text-emerald-400" : "text-rose-400"
              }
            >
              Day: {formatUsd(activeHover.row.net_pnl_contract)}
            </span>
            <span
              className={
                activeHover.row.cumulative_pnl_contract >= 0
                  ? "text-sky-300 font-semibold"
                  : "text-rose-300 font-semibold"
              }
            >
              Cum: {formatUsd(activeHover.row.cumulative_pnl_contract)}
            </span>
          </div>
        ) : (
          <span className="text-slate-500">
            Hover any point/bar for daily stats or click to filter trades by date.
          </span>
        )}
        {selectedDate && (
          <button
            type="button"
            onClick={() => onSelectDate(null)}
            className="text-[10px] font-semibold text-sky-400 hover:text-sky-300"
          >
            Clear filter ({selectedDate})
          </button>
        )}
      </div>

      {/* Responsive SVG Chart */}
      {okDays.length === 0 ? (
        <div className="flex h-44 items-center justify-center text-xs text-slate-500">
          Waiting for completed trading sessions...
        </div>
      ) : (
        <div className="w-full overflow-x-auto">
          <svg
            viewBox={`0 0 ${dims.width} ${dims.height}`}
            className="h-56 w-full select-none"
            role="img"
            aria-label="Range Backtest Equity and Daily PnL Chart"
          >
            {/* Horizontal grid & Y-axis labels */}
            {yTicks.map((tick, i) => {
              const y =
                dims.padTop + ((maxVal - tick) / (maxVal - minVal || 1)) * plotH;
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
                    {formatUsd(tick)}
                  </text>
                </g>
              );
            })}

            {/* Zero Baseline */}
            <line
              x1={dims.padLeft}
              x2={dims.width - dims.padRight}
              y1={zeroY}
              y2={zeroY}
              stroke="#475569"
              strokeWidth="1"
            />

            {viewMode === "EQUITY" ? (
              <>
                <path d={areaPath} fill={areaFill} />
                <path
                  d={linePath}
                  fill="none"
                  stroke={lineStroke}
                  strokeWidth="2.2"
                  strokeLinejoin="round"
                  strokeLinecap="round"
                />
                {points.map((pt) => {
                  const isSel = selectedDate === pt.row.date;
                  const isHov = hoveredIdx === pt.idx;
                  return (
                    <g
                      key={pt.row.date}
                      className="cursor-pointer"
                      onMouseEnter={() => setHoveredIdx(pt.idx)}
                      onMouseLeave={() => setHoveredIdx(null)}
                      onClick={() =>
                        onSelectDate(selectedDate === pt.row.date ? null : pt.row.date)
                      }
                    >
                      {/* Invisible wider hit target */}
                      <circle cx={pt.x} cy={pt.y} r={10} fill="transparent" />
                      <circle
                        cx={pt.x}
                        cy={pt.y}
                        r={isSel || isHov ? 5 : points.length <= 25 ? 3.2 : 2}
                        fill={pt.val >= 0 ? "#10b981" : "#f43f5e"}
                        stroke={isSel ? "#38bdf8" : "#0b111b"}
                        strokeWidth={isSel ? 2 : 1.2}
                      />
                    </g>
                  );
                })}
              </>
            ) : (
              points.map((pt) => {
                const top = Math.min(pt.y, zeroY);
                const h = Math.max(2, Math.abs(pt.y - zeroY));
                const isSel = selectedDate === pt.row.date;
                const isHov = hoveredIdx === pt.idx;
                const fill =
                  pt.row.total_trades === 0
                    ? "#475569"
                    : pt.val >= 0
                      ? isSel || isHov
                        ? "#34d399"
                        : "#10b981"
                      : isSel || isHov
                        ? "#fb7185"
                        : "#f43f5e";
                return (
                  <rect
                    key={pt.row.date}
                    x={pt.x - barWidth / 2}
                    y={top}
                    width={barWidth}
                    height={h}
                    rx={2}
                    fill={fill}
                    stroke={isSel ? "#38bdf8" : "none"}
                    strokeWidth={isSel ? 1.5 : 0}
                    className="cursor-pointer transition-opacity"
                    onMouseEnter={() => setHoveredIdx(pt.idx)}
                    onMouseLeave={() => setHoveredIdx(null)}
                    onClick={() =>
                      onSelectDate(selectedDate === pt.row.date ? null : pt.row.date)
                    }
                  />
                );
              })
            )}

            {/* Start / Mid / End X-axis date labels */}
            {points.length > 0 && (
              <>
                <text
                  x={points[0].x}
                  y={dims.height - 8}
                  textAnchor="start"
                  fill="#64748b"
                  fontSize="10"
                  className="font-mono-num"
                >
                  {points[0].row.date}
                </text>
                {points.length > 4 && (
                  <text
                    x={points[Math.floor(points.length / 2)].x}
                    y={dims.height - 8}
                    textAnchor="middle"
                    fill="#64748b"
                    fontSize="10"
                    className="font-mono-num"
                  >
                    {points[Math.floor(points.length / 2)].row.date}
                  </text>
                )}
                {points.length > 1 && (
                  <text
                    x={points[points.length - 1].x}
                    y={dims.height - 8}
                    textAnchor="end"
                    fill="#64748b"
                    fontSize="10"
                    className="font-mono-num"
                  >
                    {points[points.length - 1].row.date}
                  </text>
                )}
              </>
            )}
          </svg>
        </div>
      )}
    </section>
  );
}
