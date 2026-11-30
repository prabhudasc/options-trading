"use client";

import { useState } from "react";
import {
  formatCstClock,
  formatDurationHeld,
  getCstSessionProgressPct,
} from "@/lib/timezone";
import type { LiveAlertRecord } from "@/types/market";

export interface SessionTimeBarProps {
  currentTimestamp: string | null;
  currentTimeCst: string;
  alerts: LiveAlertRecord[];
  /** Override fill percent (e.g. 100 for completed replays or historical dates). */
  overrideProgressPct?: number | null;
}

interface TimelineMarker {
  key: string;
  kind: "entry" | "exit";
  alert: LiveAlertRecord;
  pct: number;
  titleText: string;
}

const SESSION_TICKS = [
  { label: "08:30 AM", pct: 0, align: "left" as const },
  { label: "10:00 AM", pct: 23.08, align: "center" as const },
  { label: "11:30 AM", pct: 46.15, align: "center" as const },
  { label: "01:00 PM", pct: 69.23, align: "center" as const },
  { label: "03:00 PM CST", pct: 100, align: "right" as const },
];

export function SessionTimeBar({
  currentTimestamp,
  currentTimeCst,
  alerts,
  overrideProgressPct = null,
}: SessionTimeBarProps) {
  const [hoveredKey, setHoveredKey] = useState<string | null>(null);

  const fillPct =
    typeof overrideProgressPct === "number" && Number.isFinite(overrideProgressPct)
      ? Math.min(100, Math.max(0, Number(overrideProgressPct.toFixed(2))))
      : (getCstSessionProgressPct(currentTimestamp) ?? 0);

  const chronologicalAlerts = [...alerts].sort((a, b) => a.id - b.id);

  const spans = chronologicalAlerts
    .map((alert) => {
      const entryPct = getCstSessionProgressPct(alert.triggered_at);
      if (entryPct === null) return null;
      const isClosed = alert.status === "CLOSED" && Boolean(alert.closed_at);
      const rawEndPct = isClosed
        ? getCstSessionProgressPct(alert.closed_at)
        : Math.max(entryPct, fillPct);
      const endPct = rawEndPct === null ? entryPct : Math.max(entryPct, rawEndPct);
      const isWinOrOpen = !isClosed || (alert.profit_loss ?? 0) >= 0;
      return {
        id: alert.id,
        left: entryPct,
        width: Math.max(0.6, endPct - entryPct),
        cls: isWinOrOpen ? "bg-emerald-400/25" : "bg-rose-400/25",
      };
    })
    .filter((s): s is NonNullable<typeof s> => s !== null);

  const markers: TimelineMarker[] = [];
  for (const alert of chronologicalAlerts) {
    const entryPct = getCstSessionProgressPct(alert.triggered_at);
    if (entryPct !== null) {
      const entryClock = formatCstClock(alert.triggered_at, true);
      markers.push({
        key: `entry-${alert.id}`,
        kind: "entry",
        alert,
        pct: entryPct,
        titleText: `ENTRY · ${alert.contract} · ${entryClock} · Entry $${alert.entry_price.toFixed(2)}`,
      });
    }
    if (alert.status === "CLOSED" && alert.closed_at) {
      const exitPct = getCstSessionProgressPct(alert.closed_at);
      if (exitPct !== null) {
        const exitClock = formatCstClock(alert.closed_at, true);
        const held = formatDurationHeld(alert.triggered_at, alert.closed_at);
        const pnl = alert.profit_loss ?? 0;
        const pnlPct = alert.profit_loss_pct ?? 0;
        const pnlStr = `${pnl >= 0 ? "+" : "-"}$${Math.abs(pnl).toFixed(2)} (${pnlPct >= 0 ? "+" : ""}${pnlPct.toFixed(1)}%)`;
        markers.push({
          key: `exit-${alert.id}`,
          kind: "exit",
          alert,
          pct: exitPct,
          titleText: `EXIT (${alert.exit_reason ?? "CLOSED"}) · ${alert.contract} · ${exitClock} · Exit $${(alert.exit_price ?? 0).toFixed(2)} · Held ${held} · ${pnlStr}`,
        });
      }
    }
  }

  return (
    <div className="space-y-1.5 pt-1" data-testid="session-time-bar">
      <div className="flex flex-wrap items-center justify-between gap-2 font-mono-num text-[11px]">
        <div className="flex items-center gap-3">
          <span className="text-[10px] font-bold tracking-wider text-slate-400 uppercase">
            Session Time (08:30 AM – 03:00 PM CST)
          </span>
          <div className="inline-flex items-center gap-2.5 text-[10px] text-slate-400">
            <span className="inline-flex items-center gap-1">
              <span className="h-2 w-2 rounded-full bg-emerald-400" />
              Entry
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="h-2 w-2 rounded-full bg-rose-500" />
              Exit
            </span>
          </div>
        </div>
        <span className="text-slate-200">{currentTimeCst}</span>
      </div>

      {/* Horizontal Time Rail */}
      <div className="relative py-2">
        <div className="relative h-2 w-full rounded-full bg-slate-800/90">
          {/* Progress Fill */}
          <div
            data-testid="session-time-fill"
            className="h-full rounded-full bg-sky-400/75 transition-all duration-150"
            style={{ width: `${fillPct}%` }}
          />

          {/* Subtle Trade Hold Duration Spans */}
          {spans.map((span) => (
            <div
              key={`span-${span.id}`}
              className={`absolute top-0 h-full rounded-full ${span.cls}`}
              style={{ left: `${span.left}%`, width: `${span.width}%` }}
            />
          ))}

          {/* Current Time Playhead */}
          {fillPct > 0 && fillPct < 100 && (
            <div
              className="pointer-events-none absolute top-1/2 h-3.5 w-0.5 -translate-x-1/2 -translate-y-1/2 rounded-full bg-sky-200"
              style={{ left: `${fillPct}%` }}
            />
          )}

          {/* Green Entry & Red Exit Markers */}
          {markers.map((marker) => {
            const isEntry = marker.kind === "entry";
            const isHovered = hoveredKey === marker.key;
            const tooltipAlignCls =
              marker.pct < 16
                ? "left-0 translate-x-0"
                : marker.pct > 84
                  ? "right-0 translate-x-0"
                  : "left-1/2 -translate-x-1/2";

            const a = marker.alert;
            const heldText = isEntry
              ? formatDurationHeld(a.triggered_at, currentTimestamp || a.triggered_at)
              : formatDurationHeld(a.triggered_at, a.closed_at);
            const pnlVal = a.profit_loss ?? 0;
            const pnlPctVal = a.profit_loss_pct ?? 0;

            return (
              <div
                key={marker.key}
                className="absolute top-1/2 -translate-x-1/2 -translate-y-1/2 z-10"
                style={{ left: `${marker.pct}%` }}
              >
                <button
                  type="button"
                  data-marker={marker.kind}
                  data-alert-id={a.id}
                  aria-label={marker.titleText}
                  title={marker.titleText}
                  onMouseEnter={() => setHoveredKey(marker.key)}
                  onMouseLeave={() => setHoveredKey((prev) => (prev === marker.key ? null : prev))}
                  onFocus={() => setHoveredKey(marker.key)}
                  onBlur={() => setHoveredKey((prev) => (prev === marker.key ? null : prev))}
                  className={`block h-3 w-3 rounded-full border border-[#0b111b] transition-transform hover:scale-125 focus:scale-125 focus:outline-none ${
                    isEntry
                      ? "bg-emerald-400 shadow-[0_0_6px_rgba(52,211,153,0.85)]"
                      : "bg-rose-500 shadow-[0_0_6px_rgba(244,63,94,0.85)]"
                  }`}
                />

                {isHovered && (
                  <div
                    role="tooltip"
                    className={`pointer-events-none absolute bottom-5 ${tooltipAlignCls} z-30 w-56 rounded-md border border-slate-700 bg-[#070b11]/95 px-2.5 py-2 font-mono-num text-[10px] shadow-xl`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span
                        className={`font-bold uppercase ${
                          isEntry ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {isEntry ? "Entry Alert" : `Exit (${a.exit_reason ?? "CLOSED"})`}
                      </span>
                      <span className="font-bold text-white">{a.contract}</span>
                    </div>
                    <div className="mt-1 space-y-0.5 text-slate-300">
                      <div className="flex justify-between">
                        <span className="text-slate-500">Time:</span>
                        <span>
                          {formatCstClock(isEntry ? a.triggered_at : a.closed_at, true)}
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-slate-500">
                          {isEntry ? "Entry Price:" : "Exit Price:"}
                        </span>
                        <span>
                          $
                          {(isEntry ? a.entry_price : (a.exit_price ?? 0)).toFixed(2)}
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-slate-500">Time Held:</span>
                        <span>{heldText}</span>
                      </div>
                      {!isEntry && a.profit_loss !== null && (
                        <div className="flex justify-between">
                          <span className="text-slate-500">P/L:</span>
                          <span className={pnlVal >= 0 ? "text-emerald-400" : "text-rose-400"}>
                            {pnlVal >= 0 ? "+" : "-"}${Math.abs(pnlVal).toFixed(2)} (
                            {pnlPctVal >= 0 ? "+" : ""}
                            {pnlPctVal.toFixed(1)}%)
                          </span>
                        </div>
                      )}
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>

      {/* CST Session Tick Axis */}
      <div className="relative h-4 font-mono-num text-[10px] text-slate-500">
        {SESSION_TICKS.map((tick) => {
          const posCls =
            tick.align === "left"
              ? "left-0 translate-x-0"
              : tick.align === "right"
                ? "right-0 translate-x-0"
                : "-translate-x-1/2";
          return (
            <span
              key={tick.label}
              className={`absolute top-0 whitespace-nowrap ${posCls}`}
              style={tick.align === "center" ? { left: `${tick.pct}%` } : undefined}
            >
              {tick.label}
            </span>
          );
        })}
      </div>
    </div>
  );
}
