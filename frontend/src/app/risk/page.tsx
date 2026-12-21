"use client";

import { CalendarClock, Clock, ShieldAlert, ShieldCheck, SlidersHorizontal } from "lucide-react";
import { useMarketStreamContext } from "@/context/MarketStreamContext";
import { formatCstDateTime } from "@/lib/timezone";

export default function RiskBlackoutsPage() {
  const { marketState, blackouts, engineConfig } = useMarketStreamContext();

  const cb = marketState?.circuit_breaker ?? { active: false, reason: null };
  const regimePass = marketState?.regime === "MEAN_REVERSION";

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-base font-bold tracking-wider text-white uppercase">
          Risk Gatekeeper &amp; Macro Blackout Schedule
        </h1>
        <p className="text-xs text-slate-400">
          Deterministic hard circuit breakers, liquidity filters, and scheduled macro event blackout windows (`config/blackouts.json`)
        </p>
      </div>

      {/* Live Gatekeeper Status Banner */}
      <section
        className={`rounded-lg border p-4 flex flex-wrap items-center justify-between gap-3 ${
          cb.active
            ? "border-rose-500/50 bg-rose-950/30"
            : "border-emerald-500/35 bg-emerald-950/20"
        }`}
      >
        <div className="flex items-center gap-3">
          {cb.active ? (
            <ShieldAlert className="h-7 w-7 text-rose-400 shrink-0" />
          ) : (
            <ShieldCheck className="h-7 w-7 text-emerald-400 shrink-0" />
          )}
          <div>
            <div
              className={`text-xs font-bold tracking-wider uppercase ${
                cb.active ? "text-rose-300" : "text-emerald-300"
              }`}
            >
              {cb.active ? "Circuit Breaker Locked — Credit Spreads Suppressed" : "All Circuit Breakers Clear"}
            </div>
            <p className="mt-0.5 text-xs text-slate-300">
              {cb.active
                ? cb.reason
                : "Regime is MEAN_REVERSION (Net GEX > 0 & VIX1D < VIX) outside opening lockout and macro blackout windows."}
            </p>
          </div>
        </div>
        <span
          className={`font-mono-num rounded px-2.5 py-1 text-xs font-bold uppercase ${
            cb.active
              ? "bg-rose-500/20 text-rose-200 border border-rose-500/40"
              : "bg-emerald-500/20 text-emerald-200 border border-emerald-500/40"
          }`}
        >
          {cb.active ? "NO-TRADE LOCK" : "GATE OPEN"}
        </span>
      </section>

      {/* Rule Cards + Strategy Risk Parameters */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <section className="lg:col-span-5 rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
          <div className="flex items-center gap-2 border-b border-slate-800/80 px-4 py-2.5">
            <SlidersHorizontal className="h-4 w-4 text-sky-400" />
            <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
              Active Deterministic Risk Rules
            </h2>
          </div>
          <div className="divide-y divide-slate-800/60 text-xs">
            <div className="flex items-center justify-between px-4 py-3">
              <span className="text-slate-400">Volatility Regime Gate</span>
              <span
                className={`font-mono-num font-bold ${
                  regimePass ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {marketState?.regime ?? "--"}
              </span>
            </div>
            <div className="flex items-center justify-between px-4 py-3">
              <span className="flex items-center gap-1.5 text-slate-400">
                <Clock className="h-3.5 w-3.5 text-amber-400" />
                Opening Volatility Lockout
              </span>
              <span className="font-mono-num font-semibold text-slate-200">
                {engineConfig?.opening_lockout_et ?? "08:30–09:00 AM CST"}
              </span>
            </div>
            <div className="flex items-center justify-between px-4 py-3">
              <span className="text-slate-400">Target Short Delta Band</span>
              <span className="font-mono-num font-semibold text-sky-300">
                {engineConfig
                  ? `${Math.round(engineConfig.target_delta_min * 100)}–${Math.round(
                      engineConfig.target_delta_max * 100
                    )}Δ`
                  : "10–15Δ"}
              </span>
            </div>
            <div className="flex items-center justify-between px-4 py-3">
              <span className="text-slate-400">Max Leg Bid/Ask Spread Ratio</span>
              <span className="font-mono-num font-semibold text-slate-200">
                {engineConfig
                  ? `≤ ${Math.round(engineConfig.max_spread_liquidity_ratio * 100)}% (bid > 0)`
                  : "≤ 15% (bid > 0)"}
              </span>
            </div>
            <div className="flex items-center justify-between px-4 py-3">
              <span className="text-slate-400">Configured Spread Widths</span>
              <span className="font-mono-num font-semibold text-slate-200">
                SPX ${engineConfig?.spx_spread_width ?? 5} / SPY ${engineConfig?.spy_spread_width ?? 1}
              </span>
            </div>
            <div className="flex items-center justify-between px-4 py-3">
              <span className="text-slate-400">Credit Spread Exits (Mean Reversion)</span>
              <span className="font-mono-num font-semibold text-slate-200">
                <span className="text-emerald-400">
                  {engineConfig ? `${Math.round(engineConfig.take_profit_pct * 100)}% TP` : "50% TP"}
                </span>{" "}
                /{" "}
                <span className="text-rose-400">
                  {engineConfig ? `${engineConfig.stop_loss_multiplier}x SL` : "2x SL"}
                </span>
              </span>
            </div>
            <div className="flex items-center justify-between px-4 py-3">
              <span className="text-slate-400">Long OTM Call/Put (Pack L-Balanced · Calm Contango)</span>
              <span className="font-mono-num font-semibold text-slate-200">
                <span className="text-sky-300">
                  {engineConfig
                    ? `${Math.round(engineConfig.long_otm_delta_min * 100)}–${Math.round(
                        engineConfig.long_otm_delta_max * 100
                      )}Δ`
                    : "25–35Δ"}
                </span>{" "}
                •{" "}
                <span className="text-emerald-400">
                  {engineConfig && engineConfig.long_otm_take_profit_multiplier > 1
                    ? `+${Math.round((engineConfig.long_otm_take_profit_multiplier - 1) * 100)}% TP`
                    : "2-Stage Trail (+30%/+10% floor · +75%/20%)"}
                </span>{" "}
                /{" "}
                <span className="text-rose-400">
                  {engineConfig
                    ? `-${Math.round((1 - engineConfig.long_otm_stop_loss_multiplier) * 100)}% SL`
                    : "-48% SL"}
                </span>
              </span>
            </div>
          </div>
        </section>

        {/* Macro Event Blackout Calendar */}
        <section className="lg:col-span-7 rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
          <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-2.5">
            <div className="flex items-center gap-2">
              <CalendarClock className="h-4 w-4 text-amber-400" />
              <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                Configured Macro Blackout Windows
              </h2>
            </div>
            <span className="font-mono-num text-[11px] text-slate-500">backend/config/blackouts.json</span>
          </div>

          <div className="overflow-x-auto">
            {blackouts.length === 0 ? (
              <div className="flex h-48 items-center justify-center text-xs text-slate-500">
                No macro blackout windows loaded.
              </div>
            ) : (
              <table className="w-full text-left text-xs">
                <thead className="bg-[#080d15] text-[10px] uppercase tracking-wider text-slate-500">
                  <tr>
                    <th className="px-4 py-2.5">Event</th>
                    <th className="px-3 py-2.5">Start (CST)</th>
                    <th className="px-3 py-2.5">End (CST)</th>
                    <th className="px-4 py-2.5 text-right">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60 font-mono-num">
                  {blackouts.map((win) => (
                    <tr key={`${win.name}-${win.start}`} className="hover:bg-slate-800/25">
                      <td className="px-4 py-3 font-sans font-semibold text-slate-200">{win.name}</td>
                      <td className="px-3 py-3 text-slate-300">{formatCstDateTime(win.start, false)}</td>
                      <td className="px-3 py-3 text-slate-300">{formatCstDateTime(win.end, false)}</td>
                      <td className="px-4 py-3 text-right">
                        <span
                          className={`rounded px-2 py-0.5 text-[10px] font-bold uppercase ${
                            win.enabled
                              ? "bg-amber-500/15 text-amber-300 border border-amber-500/30"
                              : "bg-slate-800 text-slate-500"
                          }`}
                        >
                          {win.enabled ? "ARMED" : "DISABLED"}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
