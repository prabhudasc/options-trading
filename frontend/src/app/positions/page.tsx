"use client";

import { useState } from "react";
import { Briefcase, CheckCircle2, TrendingDown, TrendingUp, XCircle } from "lucide-react";
import { useMarketStreamContext } from "@/context/MarketStreamContext";

type StatusFilter = "ALL" | "OPEN" | "CLOSED_TP" | "CLOSED_SL" | "CLOSED_MANUAL";
type TickerFilter = "ALL" | "SPX" | "SPY";

export default function PositionsPage() {
  const { positions, closePosition } = useMarketStreamContext();
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("ALL");
  const [tickerFilter, setTickerFilter] = useState<TickerFilter>("ALL");

  const openCount = positions.filter((p) => p.status === "OPEN").length;
  const tpCount = positions.filter((p) => p.status === "CLOSED_TP").length;
  const slCount = positions.filter((p) => p.status === "CLOSED_SL").length;
  const totalPnl = positions.reduce((sum, p) => sum + p.unrealized_pnl, 0);

  const filtered = positions.filter((p) => {
    if (statusFilter !== "ALL" && p.status !== statusFilter) return false;
    if (tickerFilter !== "ALL" && p.ticker !== tickerFilter) return false;
    return true;
  });

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-base font-bold tracking-wider text-white uppercase">
            Tracked Positions &amp; Mechanical Exit Monitor
          </h1>
          <p className="text-xs text-slate-400">
            Real-time mark-to-market tracking for alerted spreads with automatic 50% max profit TP and 2x credit SL triggers
          </p>
        </div>
      </div>

      {/* KPI Strip */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4">
          <div className="flex items-center justify-between text-[11px] font-semibold text-slate-400 uppercase">
            <span>Open Spreads</span>
            <Briefcase className="h-4 w-4 text-sky-400" />
          </div>
          <div className="font-mono-num mt-2 text-2xl font-bold text-white">{openCount}</div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4">
          <div className="flex items-center justify-between text-[11px] font-semibold text-slate-400 uppercase">
            <span>Cumulative P&amp;L (Per Spread)</span>
            {totalPnl >= 0 ? (
              <TrendingUp className="h-4 w-4 text-emerald-400" />
            ) : (
              <TrendingDown className="h-4 w-4 text-rose-400" />
            )}
          </div>
          <div
            className={`font-mono-num mt-2 text-2xl font-bold ${
              totalPnl >= 0 ? "text-emerald-400" : "text-rose-400"
            }`}
          >
            {totalPnl >= 0 ? "+" : ""}${totalPnl.toFixed(2)}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4">
          <div className="flex items-center justify-between text-[11px] font-semibold text-slate-400 uppercase">
            <span>50% Profit Exits (TP)</span>
            <CheckCircle2 className="h-4 w-4 text-emerald-400" />
          </div>
          <div className="font-mono-num mt-2 text-2xl font-bold text-emerald-400">{tpCount}</div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4">
          <div className="flex items-center justify-between text-[11px] font-semibold text-slate-400 uppercase">
            <span>2x Credit Stops (SL)</span>
            <XCircle className="h-4 w-4 text-rose-400" />
          </div>
          <div className="font-mono-num mt-2 text-2xl font-bold text-rose-400">{slCount}</div>
        </div>
      </div>

      {/* Filters + Full Position Table */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/80 px-4 py-2.5">
          <div className="flex flex-wrap items-center gap-1.5">
            {(["ALL", "OPEN", "CLOSED_TP", "CLOSED_SL", "CLOSED_MANUAL"] as StatusFilter[]).map(
              (st) => (
                <button
                  key={st}
                  onClick={() => setStatusFilter(st)}
                  className={`rounded px-2.5 py-1 font-mono-num text-[11px] font-semibold transition-colors ${
                    statusFilter === st
                      ? "bg-sky-500/20 text-sky-300 border border-sky-500/40"
                      : "bg-[#070b11] text-slate-400 border border-slate-800 hover:text-slate-200"
                  }`}
                >
                  {st.replaceAll("_", " ")}
                </button>
              )
            )}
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

        <div className="overflow-x-auto">
          {filtered.length === 0 ? (
            <div className="flex h-56 items-center justify-center text-xs text-slate-500">
              No positions match the current filter.
            </div>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="bg-[#080d15] text-[10px] uppercase tracking-wider text-slate-500">
                <tr>
                  <th className="px-4 py-2.5">Spread / Exp</th>
                  <th className="px-3 py-2.5">Delta</th>
                  <th className="px-3 py-2.5">Entry Credit</th>
                  <th className="px-3 py-2.5">Live Mark</th>
                  <th className="px-3 py-2.5">Exit Gauge (2x SL ↔ 50% TP)</th>
                  <th className="px-3 py-2.5">P&amp;L</th>
                  <th className="px-3 py-2.5">Status</th>
                  <th className="px-4 py-2.5 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono-num">
                {filtered.map((pos) => {
                  const isLong = pos.strategy === "LONG_CALL" || pos.strategy === "LONG_PUT";
                  const targetUpper =
                    isLong && pos.take_profit <= 0
                      ? Number((pos.entry_credit * 1.45).toFixed(2))
                      : pos.take_profit;
                  // Progress from SL (0%) -> TP or Trail Arm (100%)
                  const span = Math.max(
                    0.01,
                    isLong ? targetUpper - pos.stop_loss : pos.stop_loss - pos.take_profit
                  );
                  const rawPct = isLong
                    ? ((pos.current_mark - pos.stop_loss) / span) * 100
                    : ((pos.stop_loss - pos.current_mark) / span) * 100;
                  const progressPct = Math.max(0, Math.min(100, rawPct));

                  return (
                    <tr key={pos.id} className="hover:bg-slate-800/30">
                      <td className="px-4 py-3">
                        <div className="font-semibold text-slate-100">
                          {isLong
                            ? `${pos.ticker} ${pos.long_strike} ${pos.strategy === "LONG_CALL" ? "CALL" : "PUT"}`
                            : `${pos.ticker} ${pos.short_strike}/${pos.long_strike}`}
                        </div>
                        <div className="text-[10px] text-slate-500">
                          {pos.strategy.replaceAll("_", " ")} • {pos.expiration}
                        </div>
                      </td>
                      <td className="px-3 py-3 text-sky-400">{pos.short_delta.toFixed(2)}</td>
                      <td className="px-3 py-3 text-slate-300">${pos.entry_credit.toFixed(2)}</td>
                      <td className="px-3 py-3 font-semibold text-white">
                        ${pos.current_mark.toFixed(2)}
                      </td>
                      <td className="px-3 py-3 min-w-[180px]">
                        <div className="flex justify-between text-[10px] mb-1">
                          <span className="text-rose-400">SL ${pos.stop_loss.toFixed(2)}</span>
                          <span className="text-sky-400">
                            {isLong && pos.take_profit <= 0
                              ? `Trail $${targetUpper.toFixed(2)}`
                              : `TP $${pos.take_profit.toFixed(2)}`}
                          </span>
                        </div>
                        <div className="h-2 w-full rounded-full bg-slate-800 overflow-hidden">
                          <div
                            className={`h-full rounded-full transition-all duration-300 ${
                              progressPct >= 65
                                ? "bg-emerald-400"
                                : progressPct <= 35
                                ? "bg-rose-400"
                                : "bg-sky-400"
                            }`}
                            style={{ width: `${progressPct}%` }}
                          />
                        </div>
                      </td>
                      <td
                        className={`px-3 py-3 font-semibold ${
                          pos.unrealized_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {pos.unrealized_pnl >= 0 ? "+" : ""}${pos.unrealized_pnl.toFixed(2)}
                        <span className="ml-1 text-[10px] opacity-80">
                          ({pos.pnl_pct_of_max.toFixed(0)}%)
                        </span>
                      </td>
                      <td className="px-3 py-3">
                        <span
                          className={`rounded px-2 py-0.5 text-[10px] font-bold ${
                            pos.status === "OPEN"
                              ? "bg-emerald-500/15 text-emerald-300"
                              : pos.status === "CLOSED_TP"
                              ? "bg-sky-500/15 text-sky-300"
                              : pos.status === "CLOSED_SL"
                              ? "bg-rose-500/15 text-rose-300"
                              : "bg-slate-700 text-slate-300"
                          }`}
                        >
                          {pos.status}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-right">
                        {pos.status === "OPEN" ? (
                          <button
                            onClick={() => closePosition(pos.id)}
                            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-2.5 py-1 text-[11px] text-slate-200 hover:border-rose-500/50 hover:text-rose-300 transition-colors"
                          >
                            <XCircle className="h-3.5 w-3.5" />
                            Close
                          </button>
                        ) : (
                          <span className="text-[10px] text-slate-500">Closed</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </section>
    </div>
  );
}
