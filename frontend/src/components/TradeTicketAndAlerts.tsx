"use client";

import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Bell,
  Check,
  CheckCircle2,
  Copy,
  Crosshair,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import { formatCstClock } from "@/lib/timezone";
import type { AlertEvent, MarketStatePayload, TrackedPosition } from "@/types/market";

interface TradeTicketAndAlertsProps {
  marketState: MarketStatePayload | null;
  positions: TrackedPosition[];
  alerts: AlertEvent[];
  onClosePosition: (id: number) => void;
}

export function TradeTicketAndAlerts({
  marketState,
  positions,
  alerts,
  onClosePosition,
}: TradeTicketAndAlertsProps) {
  const [copied, setCopied] = useState(false);
  const [activeTab, setActiveTab] = useState<"alerts" | "positions">("alerts");
  const [closingIds, setClosingIds] = useState<Set<number>>(() => new Set());
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    };
  }, []);

  const ticket = marketState?.active_ticket ?? null;
  const cb = marketState?.circuit_breaker ?? { active: false, reason: null };
  const openPositions = positions.filter((p) => p.status === "OPEN");
  const isLongOption = (s: string) => s === "LONG_CALL" || s === "LONG_PUT";
  const ticketIsLong = ticket ? isLongOption(ticket.strategy) : false;

  const handleCopyTicket = () => {
    if (!ticket || !marketState) return;
    const tpPart =
      ticket.take_profit > 0
        ? `TP $${ticket.take_profit.toFixed(2)}`
        : "Trail +45% Arm (+20% Floor)";
    const summary = isLongOption(ticket.strategy)
      ? `${marketState.ticker} ${ticket.strategy} | Exp ${ticket.expiration} | Buy ${ticket.long_strike} ${ticket.strategy === "LONG_CALL" ? "CALL" : "PUT"} (Δ ${ticket.short_delta}) | Debit $${ticket.max_risk.toFixed(2)} | ${tpPart} | SL $${ticket.stop_loss.toFixed(2)}`
      : `${marketState.ticker} ${ticket.strategy} | Exp ${ticket.expiration} | Short ${ticket.short_strike} / Long ${ticket.long_strike} (Δ ${ticket.short_delta}) | Credit $${ticket.credit.toFixed(2)} | Max Risk $${ticket.max_risk.toFixed(2)} | 50% TP $${ticket.take_profit.toFixed(2)} | 2x SL $${ticket.stop_loss.toFixed(2)}`;
    navigator.clipboard
      ?.writeText(summary)
      .then(() => {
        setCopied(true);
        if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
        copyTimerRef.current = setTimeout(() => setCopied(false), 1800);
      })
      .catch(() => {});
  };

  const handleCloseClick = async (posId: number) => {
    if (closingIds.has(posId)) return;
    setClosingIds((prev) => new Set(prev).add(posId));
    try {
      await Promise.resolve(onClosePosition(posId));
    } catch {
      // Handled upstream
    } finally {
      setClosingIds((prev) => {
        const next = new Set(prev);
        next.delete(posId);
        return next;
      });
    }
  };

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
      {/* Left: Top Actionable Trade Ticket Card */}
      <section className="lg:col-span-5 flex flex-col rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-2.5">
          <div className="flex items-center gap-2">
            <Crosshair className="h-4 w-4 text-sky-400" />
            <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
              Top Trade Ticket
            </h2>
          </div>
          {ticket ? (
            <button
              onClick={handleCopyTicket}
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800/80 px-2 py-0.5 text-[11px] font-medium text-slate-200 hover:bg-slate-700 transition-colors"
            >
              {copied ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
              {copied ? "Copied" : "Copy Ticket"}
            </button>
          ) : (
            <span className="font-mono-num text-[10px] font-semibold tracking-wider text-slate-500 uppercase">
              {marketState?.regime === "TREND_VOLATILE" ? "20–35Δ OTM Gate" : "10–15Δ Gatekeeper"}
            </span>
          )}
        </div>

        <div className="flex flex-1 flex-col justify-between p-4">
          {cb.active && !ticket ? (
            <div className="flex flex-1 flex-col items-center justify-center rounded-lg border border-rose-500/40 bg-rose-950/25 p-6 text-center">
              <ShieldAlert className="mb-3 h-9 w-9 text-rose-400" />
              <div className="text-xs font-bold tracking-widest text-rose-300 uppercase">
                Circuit Breaker Engaged — Credit Spreads Blocked
              </div>
              <p className="mt-2 max-w-md text-sm text-rose-200/90">
                {cb.reason ?? "Hard risk gate blocked credit spread generation."}
              </p>
              <div className="mt-4 rounded bg-rose-500/10 px-3 py-1 font-mono-num text-[11px] text-rose-300 border border-rose-500/30">
                {marketState?.regime === "TREND_VOLATILE"
                  ? "Watching Gamma Flip + Momentum for liquid 20–35Δ OTM Long Call/Put."
                  : "All entries remain suppressed until opening lockout & macro windows clear."}
              </div>
            </div>
          ) : ticket ? (
            <div className="space-y-4">
              {cb.active && (
                <div className="flex items-center gap-2 rounded border border-amber-500/40 bg-amber-950/30 px-2.5 py-1.5 text-[11px] text-amber-200">
                  <ShieldAlert className="h-3.5 w-3.5 shrink-0 text-amber-400" />
                  <span className="truncate">{cb.reason}</span>
                </div>
              )}

              {/* Strategy Banner */}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    className={`rounded px-2.5 py-1 text-xs font-bold tracking-wider uppercase ${
                      ticket.strategy === "BULL_PUT_SPREAD" || ticket.strategy === "LONG_CALL"
                        ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/40"
                        : ticket.strategy === "LONG_PUT"
                        ? "bg-rose-500/15 text-rose-300 border border-rose-500/40"
                        : "bg-amber-500/15 text-amber-300 border border-amber-500/40"
                    }`}
                  >
                    {ticket.strategy === "LONG_CALL"
                      ? "BUY OTM CALL"
                      : ticket.strategy === "LONG_PUT"
                      ? "BUY OTM PUT"
                      : ticket.strategy.replaceAll("_", " ")}
                  </span>
                  <span className="font-mono-num rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-300">
                    EXP {ticket.expiration}
                  </span>
                </div>
                <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2.5 py-0.5 text-[11px] font-bold text-emerald-300 border border-emerald-500/30">
                  <CheckCircle2 className="h-3 w-3" />
                  {ticket.status}
                </span>
              </div>

              {/* Legs Box */}
              {ticketIsLong ? (
                <div className="grid grid-cols-3 gap-2.5 rounded-md border border-slate-800 bg-[#070b11] p-3">
                  <div>
                    <div className="text-[10px] font-medium tracking-wider text-slate-500 uppercase">
                      Action (Buy)
                    </div>
                    <div className="font-mono-num mt-0.5 text-lg font-bold text-white">
                      {ticket.strategy === "LONG_CALL" ? "CALL" : "PUT"}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] font-medium tracking-wider text-slate-500 uppercase">
                      OTM Strike
                    </div>
                    <div className="font-mono-num mt-0.5 text-lg font-bold text-slate-100">
                      {ticket.long_strike.toFixed(1)}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] font-medium tracking-wider text-slate-500 uppercase">
                      Option Delta
                    </div>
                    <div className="font-mono-num mt-0.5 text-lg font-bold text-sky-400">
                      {ticket.short_delta.toFixed(2)}
                    </div>
                  </div>
                </div>
              ) : (
                <div className="grid grid-cols-3 gap-2.5 rounded-md border border-slate-800 bg-[#070b11] p-3">
                  <div>
                    <div className="text-[10px] font-medium tracking-wider text-slate-500 uppercase">
                      Short Leg (Sell)
                    </div>
                    <div className="font-mono-num mt-0.5 text-lg font-bold text-white">
                      {ticket.short_strike.toFixed(1)}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] font-medium tracking-wider text-slate-500 uppercase">
                      Long Leg (Buy)
                    </div>
                    <div className="font-mono-num mt-0.5 text-lg font-bold text-slate-300">
                      {ticket.long_strike.toFixed(1)}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] font-medium tracking-wider text-slate-500 uppercase">
                      Short Delta
                    </div>
                    <div className="font-mono-num mt-0.5 text-lg font-bold text-sky-400">
                      {ticket.short_delta.toFixed(2)}
                    </div>
                  </div>
                </div>
              )}

              {/* Economics & Mechanical Exit Targets */}
              <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                <div className="rounded-md border border-emerald-500/25 bg-emerald-950/20 p-2.5">
                  <div className="text-[10px] font-medium text-emerald-300/70 uppercase">
                    {ticketIsLong ? "Entry Debit" : "Credit"}
                  </div>
                  <div className="font-mono-num mt-0.5 text-base font-bold text-emerald-400">
                    ${(ticketIsLong ? ticket.max_risk : ticket.credit).toFixed(2)}
                  </div>
                </div>
                <div className="rounded-md border border-slate-800 bg-[#080d15] p-2.5">
                  <div className="text-[10px] font-medium text-slate-400 uppercase">Max Risk</div>
                  <div className="font-mono-num mt-0.5 text-base font-bold text-slate-100">
                    ${ticket.max_risk.toFixed(2)}
                  </div>
                </div>
                <div className="rounded-md border border-sky-500/25 bg-sky-950/20 p-2.5">
                  <div className="text-[10px] font-medium text-sky-300/80 uppercase">
                    {ticketIsLong
                      ? ticket.take_profit > 0
                        ? "TP Target"
                        : "Trail Arm (+45%)"
                      : "50% TP Target"}
                  </div>
                  <div className="font-mono-num mt-0.5 text-base font-bold text-sky-300">
                    {ticketIsLong && ticket.take_profit <= 0
                      ? `$${(ticket.max_risk * 1.45).toFixed(2)}`
                      : `$${ticket.take_profit.toFixed(2)}`}
                  </div>
                </div>
                <div className="rounded-md border border-rose-500/25 bg-rose-950/20 p-2.5">
                  <div className="text-[10px] font-medium text-rose-300/80 uppercase">
                    {ticketIsLong ? "-30% Stop Loss" : "2x Stop Loss"}
                  </div>
                  <div className="font-mono-num mt-0.5 text-base font-bold text-rose-400">
                    ${ticket.stop_loss.toFixed(2)}
                  </div>
                </div>
              </div>

              {/* Risk/Reward Footer */}
              <div className="flex items-center justify-between border-t border-slate-800/80 pt-2.5 text-[11px] text-slate-400">
                <span>
                  {ticketIsLong ? "Upside Profile:" : "Return on Risk:"}{" "}
                  <strong className="font-mono-num text-emerald-400">
                    {ticketIsLong
                      ? ticket.take_profit > 0
                        ? `+$${(ticket.take_profit - ticket.max_risk).toFixed(2)}`
                        : "Uncapped (+20% Trail Floor)"
                      : ticket.max_risk > 0
                      ? `${((ticket.credit / ticket.max_risk) * 100).toFixed(1)}%`
                      : "—"}
                  </strong>
                </span>
                <span>
                  Liquidity Gate: <strong className="text-emerald-400">PASSED (≤15% spread)</strong>
                </span>
              </div>
            </div>
          ) : (
            <div className="flex flex-1 flex-col items-center justify-center rounded-lg border border-slate-800 bg-[#080d15] p-6 text-center">
              <AlertTriangle className="mb-2.5 h-7 w-7 text-slate-500" />
              <div className="text-xs font-semibold tracking-wider text-slate-300 uppercase">
                Scanning Chain — No Qualifying Spread
              </div>
              <p className="mt-1.5 max-w-sm text-xs text-slate-500">
                Waiting for a liquid 10–15Δ spread strictly outside Call/Put Wall and intraday Expected Move bounds.
              </p>
            </div>
          )}
        </div>
      </section>

      {/* Right: Scrollable Alert History & Tracked Positions */}
      <section className="lg:col-span-7 flex flex-col rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-2">
          <div className="flex items-center gap-1.5">
            <button
              onClick={() => setActiveTab("alerts")}
              className={`inline-flex items-center gap-1.5 rounded px-3 py-1 text-xs font-semibold transition-colors ${
                activeTab === "alerts"
                  ? "bg-slate-800 text-white"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <Bell className="h-3.5 w-3.5 text-sky-400" />
              Alert Log
              <span className="font-mono-num rounded bg-slate-900 px-1.5 py-0.2 text-[10px] text-slate-300">
                {alerts.length}
              </span>
            </button>
            <button
              onClick={() => setActiveTab("positions")}
              className={`inline-flex items-center gap-1.5 rounded px-3 py-1 text-xs font-semibold transition-colors ${
                activeTab === "positions"
                  ? "bg-slate-800 text-white"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Tracked Positions
              <span className="font-mono-num rounded bg-emerald-500/15 px-1.5 py-0.2 text-[10px] text-emerald-300">
                {openPositions.length} OPEN
              </span>
            </button>
          </div>
          <span className="text-[11px] text-slate-500">SQLite Audit Trail &amp; Mechanical Exits</span>
        </div>

        <div className="max-h-[260px] flex-1 overflow-y-auto divide-y divide-slate-800/60">
          {activeTab === "alerts" ? (
            alerts.length === 0 ? (
              <div className="flex h-48 items-center justify-center text-xs text-slate-500">
                No alerts fired yet. Waiting for actionable tickets or mechanical exits...
              </div>
            ) : (
              alerts.map((ev) => {
                const badgeStyle =
                  ev.event_type === "EXIT_TAKE_PROFIT"
                    ? "bg-emerald-500/20 text-emerald-300 border-emerald-500/40"
                    : ev.event_type === "EXIT_STOP_LOSS"
                    ? "bg-rose-500/20 text-rose-300 border-rose-500/40"
                    : ev.event_type === "NEW_TICKET"
                    ? "bg-sky-500/15 text-sky-300 border-sky-500/35"
                    : "bg-slate-700/40 text-slate-300 border-slate-700";

                const timeLabel = formatCstClock(ev.timestamp, true);

                return (
                  <div
                    key={ev.id}
                    className="flex items-start justify-between gap-3 px-4 py-2.5 hover:bg-slate-800/30 transition-colors"
                  >
                    <div className="min-w-0 space-y-0.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono-num text-[11px] text-slate-500">{timeLabel}</span>
                        <span className="font-mono-num rounded bg-slate-800 px-1.5 py-0.2 text-[10px] font-bold text-slate-200">
                          {ev.ticker}
                        </span>
                        <span className={`rounded border px-1.5 py-0.2 text-[10px] font-bold uppercase ${badgeStyle}`}>
                          {ev.event_type.replaceAll("_", " ")}
                        </span>
                        <span className="text-xs font-semibold text-slate-200 truncate">{ev.title}</span>
                      </div>
                      <p className="font-mono-num text-[11px] text-slate-400">{ev.message}</p>
                    </div>
                    <span className="shrink-0 font-mono-num text-[10px] text-slate-500">
                      {ev.webhook_sent ? "WEBHOOK ✓" : "LOGGED"}
                    </span>
                  </div>
                );
              })
            )
          ) : positions.length === 0 ? (
            <div className="flex h-48 items-center justify-center text-xs text-slate-500">
              No tracked paper positions yet.
            </div>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-[#080d15] text-[10px] uppercase tracking-wider text-slate-500">
                <tr>
                  <th className="px-4 py-2">Spread</th>
                  <th className="px-2 py-2">Entry</th>
                  <th className="px-2 py-2">Mark</th>
                  <th className="px-2 py-2">TP / SL</th>
                  <th className="px-2 py-2">P&amp;L</th>
                  <th className="px-2 py-2">Status</th>
                  <th className="px-4 py-2 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono-num">
                {positions.map((pos) => (
                  <tr key={pos.id} className="hover:bg-slate-800/30">
                    <td className="px-4 py-2">
                      <div className="font-semibold text-slate-200">
                        {isLongOption(pos.strategy)
                          ? `${pos.ticker} ${pos.long_strike} ${pos.strategy === "LONG_CALL" ? "C" : "P"}`
                          : `${pos.ticker} ${pos.short_strike}/${pos.long_strike}`}
                      </div>
                      <div className="text-[10px] text-slate-500">
                        {pos.strategy === "BULL_PUT_SPREAD"
                          ? "PUT SPREAD"
                          : pos.strategy === "BEAR_CALL_SPREAD"
                          ? "CALL SPREAD"
                          : pos.strategy === "LONG_CALL"
                          ? "LONG CALL"
                          : pos.strategy === "LONG_PUT"
                          ? "LONG PUT"
                          : String(pos.strategy).replaceAll("_", " ")}{" "}
                        • {pos.expiration}
                      </div>
                    </td>
                    <td className="px-2 py-2 text-slate-300">${pos.entry_credit.toFixed(2)}</td>
                    <td className="px-2 py-2 text-white">${pos.current_mark.toFixed(2)}</td>
                    <td className="px-2 py-2 text-[11px]">
                      <span className="text-sky-400">
                        {isLongOption(pos.strategy) && pos.take_profit <= 0
                          ? "Trail +45%"
                          : `$${pos.take_profit.toFixed(2)}`}
                      </span>
                      <span className="text-slate-600"> / </span>
                      <span className="text-rose-400">${pos.stop_loss.toFixed(2)}</span>
                    </td>
                    <td
                      className={`px-2 py-2 font-semibold ${
                        pos.unrealized_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {pos.unrealized_pnl >= 0 ? "+" : ""}${pos.unrealized_pnl.toFixed(2)}{" "}
                      <span className="text-[10px] opacity-80">({pos.pnl_pct_of_max.toFixed(0)}%)</span>
                    </td>
                    <td className="px-2 py-2">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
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
                    <td className="px-4 py-2 text-right">
                      {pos.status === "OPEN" ? (
                        <button
                          disabled={closingIds.has(pos.id)}
                          onClick={() => void handleCloseClick(pos.id)}
                          className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-2 py-0.5 text-[10px] text-slate-300 hover:border-rose-500/50 hover:text-rose-300 disabled:opacity-50 transition-colors"
                        >
                          <XCircle className="h-3 w-3" />
                          {closingIds.has(pos.id) ? "Closing..." : "Close"}
                        </button>
                      ) : (
                        <span className="text-[10px] text-slate-600">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </section>
    </div>
  );
}
