"use client";

import { useState } from "react";
import { Bell, Send } from "lucide-react";
import { useMarketStreamContext } from "@/context/MarketStreamContext";
import { formatCstDateTime } from "@/lib/timezone";

type EventFilter =
  | "ALL"
  | "NEW_TICKET"
  | "EXIT_TAKE_PROFIT"
  | "EXIT_STOP_LOSS"
  | "EXIT_TRAILING_STOP"
  | "EXIT_TIME_STOP"
  | "MANUAL_CLOSE";
type TickerFilter = "ALL" | "SPX" | "SPY";

export default function AlertsLogPage() {
  const { alerts } = useMarketStreamContext();
  const [eventFilter, setEventFilter] = useState<EventFilter>("ALL");
  const [tickerFilter, setTickerFilter] = useState<TickerFilter>("ALL");

  const filtered = alerts.filter((ev) => {
    if (eventFilter !== "ALL" && ev.event_type !== eventFilter) return false;
    if (tickerFilter !== "ALL" && ev.ticker !== tickerFilter) return false;
    return true;
  });

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-base font-bold tracking-wider text-white uppercase">
          Alert &amp; Trade Ticket Audit Log
        </h1>
        <p className="text-xs text-slate-400">
          SQLite-persisted stream of actionable trade tickets, 50% TP / 2x SL mechanical exit triggers, and Discord/Telegram webhook dispatch status
        </p>
      </div>

      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
        {/* Filter Toolbar */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/80 px-4 py-2.5">
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                "ALL",
                "NEW_TICKET",
                "EXIT_TAKE_PROFIT",
                "EXIT_STOP_LOSS",
                "EXIT_TRAILING_STOP",
                "EXIT_TIME_STOP",
                "MANUAL_CLOSE",
              ] as EventFilter[]
            ).map((evType) => (
              <button
                key={evType}
                onClick={() => setEventFilter(evType)}
                className={`rounded px-2.5 py-1 font-mono-num text-[11px] font-semibold transition-colors ${
                  eventFilter === evType
                    ? "bg-sky-500/20 text-sky-300 border border-sky-500/40"
                    : "bg-[#070b11] text-slate-400 border border-slate-800 hover:text-slate-200"
                }`}
              >
                {evType.replaceAll("_", " ")}
              </button>
            ))}
          </div>

          <div className="flex items-center gap-1 rounded border border-slate-800 bg-[#070b11] p-0.5">
            {(["ALL", "SPX", "SPY"] as TickerFilter[]).map((sym) => (
              <button
                key={sym}
                onClick={() => setTickerFilter(sym)}
                className={`rounded px-2.5 py-0.5 font-mono-num text-[11px] font-semibold transition-colors ${
                  tickerFilter === sym
                    ? "bg-slate-800 text-white"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {sym}
              </button>
            ))}
          </div>
        </div>

        {/* Scrollable Full Alert List */}
        <div className="divide-y divide-slate-800/60 max-h-[680px] overflow-y-auto">
          {filtered.length === 0 ? (
            <div className="flex h-64 flex-col items-center justify-center gap-2 text-xs text-slate-500">
              <Bell className="h-6 w-6 opacity-50" />
              No alert events match the selected filters.
            </div>
          ) : (
            filtered.map((ev, idx) => {
              const badgeStyle =
                ev.event_type === "EXIT_TAKE_PROFIT" || ev.event_type === "EXIT_TRAILING_STOP"
                  ? "bg-emerald-500/20 text-emerald-300 border-emerald-500/40"
                  : ev.event_type === "EXIT_STOP_LOSS" || ev.event_type === "EXIT_TIME_STOP"
                  ? "bg-rose-500/20 text-rose-300 border-rose-500/40"
                  : ev.event_type === "NEW_TICKET"
                  ? "bg-sky-500/15 text-sky-300 border-sky-500/35"
                  : "bg-slate-700/40 text-slate-300 border-slate-700";

              const tsFormatted = formatCstDateTime(ev.timestamp, true);

              const detailEntries = Object.entries(ev.details || {});

              return (
                <div
                  key={ev.id ?? `${ev.timestamp}-${ev.event_type}-${idx}`}
                  className="px-4 py-3 hover:bg-slate-800/25 transition-colors space-y-2"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono-num text-[11px] text-slate-500">
                        {tsFormatted}
                      </span>
                      <span className="font-mono-num rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-bold text-slate-200">
                        {ev.ticker}
                      </span>
                      <span
                        className={`rounded border px-2 py-0.5 text-[10px] font-bold uppercase ${badgeStyle}`}
                      >
                        {ev.event_type.replaceAll("_", " ")}
                      </span>
                      <span className="text-xs font-semibold text-white">{ev.title}</span>
                    </div>

                    <span
                      className={`inline-flex items-center gap-1 font-mono-num text-[10px] font-semibold ${
                        ev.webhook_sent ? "text-emerald-400" : "text-slate-500"
                      }`}
                    >
                      <Send className="h-3 w-3" />
                      {ev.webhook_sent ? "WEBHOOK DISPATCHED" : "SQLITE LOGGED"}
                    </span>
                  </div>

                  <p className="font-mono-num text-xs text-slate-300">{ev.message}</p>

                  {detailEntries.length > 0 && (
                    <div className="flex flex-wrap gap-2 pt-0.5">
                      {detailEntries.map(([k, v]) => (
                        <span
                          key={k}
                          className="font-mono-num rounded border border-slate-800 bg-[#070b11] px-2 py-0.5 text-[10px] text-slate-400"
                        >
                          <span className="text-slate-500 uppercase">{k.replaceAll("_", " ")}:</span>{" "}
                          <strong className="text-slate-200">{String(v)}</strong>
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </section>
    </div>
  );
}
