"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  BarChart3,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Clock,
  Copy,
  Download,
  Flame,
  ListChecks,
  Magnet,
  RefreshCw,
  Target,
  TrendingUp,
  Volume2,
  VolumeX,
} from "lucide-react";
import { TradingDatePicker } from "@/components/TradingDatePicker";
import { getTodayCstDate } from "@/lib/timezone";
import type {
  PostMocSignal,
  PredictedCloseDayResponse,
  PredictedCloseHistoryResponse,
  PredictedCloseMinuteRow,
  PredictedCloseStrikeBar,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const CHIME_PREF_KEY = "predicted_close_chime_v1";

type HistoryRange = "1M" | "3M" | "6M" | "1Y";

function fmtGex(val: number): string {
  if (!Number.isFinite(val) || val === 0) return "$0";
  const sign = val > 0 ? "+" : "-";
  const abs = Math.abs(val);
  if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(0)}M`;
  return `${sign}$${abs.toFixed(0)}`;
}

function fmtSignedPts(val: number | null): string {
  if (val === null || !Number.isFinite(val)) return "—";
  return `${val >= 0 ? "+" : ""}${val.toFixed(2)} pts`;
}

function fmtSignedPct(val: number | null): string {
  if (val === null || !Number.isFinite(val)) return "—";
  return `${val >= 0 ? "+" : ""}${val.toFixed(3)}%`;
}

function fmtUsdSigned(val: number | null): string {
  if (val === null || !Number.isFinite(val)) return "—";
  const sign = val >= 0 ? "+" : "-";
  return `${sign}$${Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  })}`;
}

function fmtStrikeNum(val: number | null): string {
  if (val === null || !Number.isFinite(val)) return "—";
  return Number.isInteger(val) ? String(val) : val.toFixed(1);
}

function PostMocSignalCard({ signal }: { signal: PostMocSignal }) {
  const [copied, setCopied] = useState(false);
  const [legsOpen, setLegsOpen] = useState(false);
  const [copiedOtm, setCopiedOtm] = useState(false);
  const [otmLegsOpen, setOtmLegsOpen] = useState(false);

  const hasSpread =
    (signal.status === "SIGNAL_FIRED" || signal.status === "SETTLED") &&
    signal.short_strike !== null &&
    signal.long_strike !== null &&
    signal.right !== null;
  const isBull = signal.direction === "BULL_PUT_SPREAD";
  const optionType = signal.right === "C" ? "CALL" : "PUT";
  const rhStrategyName = isBull ? "Bull Put Credit Spread" : "Bear Call Credit Spread";

  const handleCopy = async () => {
    const text = signal.order_ticket_text || signal.headline;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      }
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    }
  };

  const handleCopyOtm = async () => {
    const text = signal.conservative_otm?.order_ticket_text || "";
    if (!text) return;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      }
      setCopiedOtm(true);
      window.setTimeout(() => setCopiedOtm(false), 1800);
    } catch {
      setCopiedOtm(true);
      window.setTimeout(() => setCopiedOtm(false), 1800);
    }
  };

  const borderCls =
    signal.status === "SIGNAL_FIRED"
      ? "border-emerald-500/55 bg-emerald-950/15"
      : signal.status === "SETTLED"
        ? signal.is_win
          ? "border-emerald-500/45 bg-[#0b111b]"
          : "border-rose-500/45 bg-[#0b111b]"
        : signal.status === "WATCHING_SHOCK"
          ? "border-amber-500/45 bg-amber-950/10"
          : "border-slate-800 bg-[#0b111b]";

  const statusBadge = (() => {
    if (signal.status === "SIGNAL_FIRED") {
      return {
        label: "SIGNAL FIRED · LIVE",
        cls: "border-emerald-500/50 bg-emerald-500/20 text-emerald-300 animate-pulse",
      };
    }
    if (signal.status === "SETTLED") {
      return signal.is_win
        ? { label: "SETTLED · WIN", cls: "border-emerald-500/45 bg-emerald-500/15 text-emerald-300" }
        : { label: "SETTLED · LOSS", cls: "border-rose-500/45 bg-rose-500/15 text-rose-300" };
    }
    if (signal.status === "WATCHING_SHOCK") {
      return { label: "WATCHING MOC", cls: "border-amber-500/50 bg-amber-500/20 text-amber-200 animate-pulse" };
    }
    if (signal.status === "WAITING_1449") {
      return { label: "WAITING 14:49", cls: "border-sky-500/40 bg-sky-500/15 text-sky-300" };
    }
    if (signal.status === "NO_SHOCK") {
      return { label: "NO SHOCK · STAND DOWN", cls: "border-slate-700 bg-slate-800/80 text-slate-300" };
    }
    return { label: "NO DATA", cls: "border-slate-700 bg-slate-800/80 text-slate-400" };
  })();

  const shockAbs = signal.moc_shock_pts !== null ? Math.abs(signal.moc_shock_pts) : 0;
  const shockTriggered = signal.moc_shock_pts !== null && shockAbs >= signal.shock_threshold_pts;

  return (
    <section
      data-testid="post-moc-signal-card"
      className={`rounded-lg border p-3.5 transition-colors ${borderCls}`}
    >
      {/* Top Header */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Flame className="h-4 w-4 text-fuchsia-400 shrink-0" />
          <h2 className="text-xs font-bold uppercase tracking-wider text-white">
            14:51 CST Post-MOC Imbalance Follow ({intWing(signal.wing_width)}-Wide Credit Spread)
          </h2>
          <span
            data-testid="post-moc-status-badge"
            className={`rounded-full border px-2 py-0.5 text-[10px] font-bold tracking-wider ${statusBadge.cls}`}
          >
            {statusBadge.label}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-[10px] text-slate-400">
          <span className="rounded border border-fuchsia-500/35 bg-fuchsia-500/10 px-2 py-0.5 font-semibold text-fuchsia-300">
            Option A+ · 85.7% WR · PF 2.70 · Max DD $950 · Counter-Day + 14:50 ≥ 1.5p
          </span>
          <span className="hidden sm:inline text-slate-500">
            Auto-routed to Consolidated Alerts &amp; Gmail
          </span>
        </div>
      </div>

      {/* Headline + Shock Telemetry Strip */}
      <div className="mt-2.5 flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="text-sm font-bold text-white">{signal.headline}</div>
          <p className="mt-0.5 text-[11px] text-slate-400">{signal.detail}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <div className="rounded border border-slate-800 bg-[#070b11] px-2.5 py-1.5">
            <div className="text-[9px] uppercase tracking-wider text-slate-500">14:49 Base</div>
            <div className="font-mono-num font-semibold text-slate-200">
              {signal.spot_1449 !== null ? signal.spot_1449.toFixed(2) : "—"}
            </div>
          </div>
          <div className="rounded border border-slate-800 bg-[#070b11] px-2.5 py-1.5">
            <div className="text-[9px] uppercase tracking-wider text-slate-500">14:51 Spot</div>
            <div className="font-mono-num font-semibold text-white">
              {signal.spot_1451 !== null ? signal.spot_1451.toFixed(2) : "—"}
            </div>
          </div>
          <div
            className={`rounded border px-2.5 py-1.5 ${
              shockTriggered
                ? (signal.moc_shock_pts ?? 0) > 0
                  ? "border-emerald-500/45 bg-emerald-500/10"
                  : "border-rose-500/45 bg-rose-500/10"
                : "border-slate-800 bg-[#070b11]"
            }`}
          >
            <div className="text-[9px] uppercase tracking-wider text-slate-400">
              MOC Shock (≥ ±{signal.shock_threshold_pts.toFixed(1)})
            </div>
            <div
              data-testid="post-moc-shock-value"
              className={`font-mono-num font-bold ${
                signal.moc_shock_pts === null
                  ? "text-slate-400"
                  : shockTriggered
                    ? signal.moc_shock_pts > 0
                      ? "text-emerald-300"
                      : "text-rose-300"
                    : "text-slate-300"
              }`}
            >
              {fmtSignedPts(signal.moc_shock_pts)}
            </div>
          </div>
          {signal.settled_limit_pnl !== null && (
            <div
              className={`rounded border px-2.5 py-1.5 ${
                signal.is_win
                  ? "border-emerald-500/45 bg-emerald-500/10"
                  : "border-rose-500/45 bg-rose-500/10"
              }`}
            >
              <div className="text-[9px] uppercase tracking-wider text-slate-400">
                15:00 Settle ({signal.settled_spot?.toFixed(2) ?? "—"})
              </div>
              <div
                data-testid="post-moc-settled-pnl"
                className={`font-mono-num font-bold ${
                  signal.is_win ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {fmtUsdSigned(signal.settled_limit_pnl)} Lim
                <span className="ml-1.5 text-[10px] font-normal text-slate-300">
                  ({fmtUsdSigned(signal.settled_natural_pnl)} Nat)
                </span>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Actionable Order Ticket + Expandable 2-Leg Robinhood Checklist */}
      {hasSpread && (
        <div className="mt-3 space-y-2.5 border-t border-slate-800/80 pt-3">
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <div className="rounded border border-slate-800/90 bg-[#070b11] px-2.5 py-1.5">
              <div className="text-[9px] uppercase tracking-wider text-slate-500">Structure</div>
              <div className={`mt-0.5 text-xs font-bold ${isBull ? "text-emerald-300" : "text-rose-300"}`}>
                {isBull ? "BULL PUT" : "BEAR CALL"} {fmtStrikeNum(signal.short_strike)}/{fmtStrikeNum(signal.long_strike)}
                {signal.right}
              </div>
            </div>
            <div className="rounded border border-slate-800/90 bg-[#070b11] px-2.5 py-1.5">
              <div className="text-[9px] uppercase tracking-wider text-slate-500">Limit / Natural Credit</div>
              <div className="mt-0.5 font-mono-num text-xs font-bold text-white">
                ${signal.credit_limit?.toFixed(2) ?? "—"} Lim{" "}
                <span className="text-[10px] font-normal text-slate-400">
                  (Nat ${signal.credit_natural?.toFixed(2) ?? "—"})
                </span>
              </div>
            </div>
            <div className="rounded border border-slate-800/90 bg-[#070b11] px-2.5 py-1.5">
              <div className="text-[9px] uppercase tracking-wider text-slate-500">Max Risk / Profit</div>
              <div className="mt-0.5 font-mono-num text-xs font-bold text-slate-200">
                ${signal.max_risk_contract?.toFixed(0) ?? "—"} risk{" "}
                <span className="text-emerald-400">
                  (+${signal.net_credit_contract?.toFixed(0) ?? "—"})
                </span>
              </div>
            </div>
            <div className="rounded border border-slate-800/90 bg-[#070b11] px-2.5 py-1.5">
              <div className="text-[9px] uppercase tracking-wider text-slate-500">Breakeven · 3.0× Catastrophe SL</div>
              <div data-testid="post-moc-sl-level" className="mt-0.5 font-mono-num text-xs font-bold text-sky-300">
                {signal.breakeven?.toFixed(2) ?? "—"}
                {signal.catastrophe_sl_debit != null && (
                  <span className="ml-1.5 text-amber-300">· SL ${signal.catastrophe_sl_debit.toFixed(2)}</span>
                )}
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-slate-800 bg-[#060a10] px-3 py-2">
            <code
              data-testid="post-moc-ticket-text"
              className="font-mono-num text-[11px] text-slate-200 break-all"
            >
              {signal.order_ticket_text}
            </code>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                data-testid="post-moc-copy-btn"
                onClick={() => void handleCopy()}
                className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/25"
              >
                {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                {copied ? "Copied!" : "Copy Ticket"}
              </button>
              <button
                type="button"
                data-testid="post-moc-legs-toggle"
                onClick={() => setLegsOpen((v) => !v)}
                className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#0b111b] px-2.5 py-1 text-[11px] font-semibold text-slate-200 hover:border-sky-500/40"
              >
                <ListChecks className="h-3.5 w-3.5 text-sky-400" />
                Robinhood 2-Leg
                {legsOpen ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
              </button>
            </div>
          </div>

          {legsOpen && (
            <div
              data-testid="post-moc-rh-checklist"
              className="rounded-md border border-slate-700/80 bg-[#060a10] p-3 text-xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2">
                <span className="font-semibold text-slate-200">
                  Robinhood 2-Leg Order Checklist (SPX {signal.expiration ?? signal.session_date} 0DTE)
                </span>
                <div className="flex items-center gap-1.5 text-[11px]">
                  <span className="rounded border border-slate-700 bg-[#0b111b] px-2 py-0.5 text-slate-200">
                    Verify: <strong className="text-white">{rhStrategyName}</strong>
                  </span>
                  <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 font-bold text-emerald-300">
                    NET CREDIT
                  </span>
                </div>
              </div>
              <table className="mt-2 w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-slate-800/80 text-[10px] uppercase tracking-wider text-slate-500">
                    <th className="py-1 pr-3">#</th>
                    <th className="py-1 pr-3">Action</th>
                    <th className="py-1 pr-3">Type</th>
                    <th className="py-1 pr-3">Strike</th>
                    <th className="py-1">Role</th>
                  </tr>
                </thead>
                <tbody>
                  <tr className="border-b border-slate-800/40">
                    <td className="py-1.5 pr-3 font-mono-num text-slate-500">1</td>
                    <td className="py-1.5 pr-3">
                      <span className="rounded border border-rose-500/30 bg-rose-500/15 px-1.5 py-0.5 text-[10px] font-bold text-rose-300">
                        SELL
                      </span>
                    </td>
                    <td className="py-1.5 pr-3 font-semibold text-slate-200">{optionType}</td>
                    <td className="py-1.5 pr-3 font-mono-num font-bold text-white">
                      {fmtStrikeNum(signal.short_strike)}
                    </td>
                    <td className="py-1.5 text-slate-400">Short credit leg (follows 14:50 MOC wave)</td>
                  </tr>
                  <tr>
                    <td className="py-1.5 pr-3 font-mono-num text-slate-500">2</td>
                    <td className="py-1.5 pr-3">
                      <span className="rounded border border-emerald-500/30 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300">
                        BUY
                      </span>
                    </td>
                    <td className="py-1.5 pr-3 font-semibold text-slate-200">{optionType}</td>
                    <td className="py-1.5 pr-3 font-mono-num font-bold text-white">
                      {fmtStrikeNum(signal.long_strike)}
                    </td>
                    <td className="py-1.5 text-slate-400">
                      Protective {intWing(signal.wing_width)}-wide wing
                    </td>
                  </tr>
                </tbody>
              </table>
              <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/70 pt-2 text-[11px] text-slate-400">
                <span>
                  Submit as ONE combined Limit Net Credit order (@ ${signal.credit_limit?.toFixed(2)} Limit) before 14:53 CST.
                  {signal.catastrophe_sl_debit != null && (
                    <strong className="ml-1 text-amber-300">
                      3.0× Catastrophe SL @ ${signal.catastrophe_sl_debit.toFixed(2)} mark.
                    </strong>
                  )}
                </span>
                <span className="text-emerald-400/90">
                  SPX European cash-settled: hold 9m to 15:00 CST close (no assignment risk)
                </span>
              </div>
            </div>
          )}

          {/* Conservative +5pt OTM Cushion Alternate Ticket (90.0% WR, $1,604 MDD, PF 1.86) */}
          {signal.conservative_otm && (
            <div
              data-testid="post-moc-conservative-card"
              className="rounded-md border border-sky-500/35 bg-[#070d16] p-3 space-y-2"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded border border-sky-500/45 bg-sky-500/15 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-sky-300">
                    Conservative Alt · +5pt OTM Cushion
                  </span>
                  <span className="text-[11px] font-semibold text-slate-300">
                    90.0% 5-Yr WR · PF 1.86 · $1,604 Max DD (60% Fewer Losses)
                  </span>
                </div>
                {signal.conservative_otm.settled_limit_pnl !== null && (
                  <span
                    data-testid="post-moc-otm-settled-pnl"
                    className={`rounded border px-2 py-0.5 font-mono-num text-[11px] font-bold ${
                      signal.conservative_otm.is_win
                        ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                        : "border-rose-500/45 bg-rose-500/15 text-rose-300"
                    }`}
                  >
                    {signal.conservative_otm.is_win ? "WIN" : "LOSS"} ·{" "}
                    {fmtUsdSigned(signal.conservative_otm.settled_limit_pnl)} Lim (
                    {fmtUsdSigned(signal.conservative_otm.settled_natural_pnl)} Nat)
                  </span>
                )}
              </div>

              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 text-xs">
                <div className="rounded border border-slate-800/90 bg-[#060a10] px-2.5 py-1.5">
                  <div className="text-[9px] uppercase tracking-wider text-slate-500">OTM Structure (+5pt)</div>
                  <div className={`mt-0.5 font-bold ${isBull ? "text-emerald-300" : "text-rose-300"}`}>
                    {isBull ? "BULL PUT" : "BEAR CALL"} {fmtStrikeNum(signal.conservative_otm.short_strike)}/
                    {fmtStrikeNum(signal.conservative_otm.long_strike)}
                    {signal.right}
                  </div>
                </div>
                <div className="rounded border border-slate-800/90 bg-[#060a10] px-2.5 py-1.5">
                  <div className="text-[9px] uppercase tracking-wider text-slate-500">Limit / Natural Credit</div>
                  <div className="mt-0.5 font-mono-num font-bold text-white">
                    ${signal.conservative_otm.credit_limit.toFixed(2)} Lim{" "}
                    <span className="text-[10px] font-normal text-slate-400">
                      (Nat ${signal.conservative_otm.credit_natural.toFixed(2)})
                    </span>
                  </div>
                </div>
                <div className="rounded border border-slate-800/90 bg-[#060a10] px-2.5 py-1.5">
                  <div className="text-[9px] uppercase tracking-wider text-slate-500">Max Risk / Profit</div>
                  <div className="mt-0.5 font-mono-num font-bold text-slate-200">
                    ${signal.conservative_otm.max_risk_contract.toFixed(0)} risk{" "}
                    <span className="text-emerald-400">
                      (+${signal.conservative_otm.net_credit_contract.toFixed(0)})
                    </span>
                  </div>
                </div>
                <div className="rounded border border-slate-800/90 bg-[#060a10] px-2.5 py-1.5">
                  <div className="text-[9px] uppercase tracking-wider text-slate-500">OTM Breakeven</div>
                  <div className="mt-0.5 font-mono-num font-bold text-sky-300">
                    {signal.conservative_otm.breakeven.toFixed(2)}
                  </div>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-800 bg-[#060a10] px-3 py-1.5">
                <code className="font-mono-num text-[11px] text-slate-300 break-all">
                  {signal.conservative_otm.order_ticket_text}
                </code>
                <div className="flex items-center gap-2 shrink-0">
                  <button
                    type="button"
                    data-testid="post-moc-otm-copy-btn"
                    onClick={() => void handleCopyOtm()}
                    className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/15 px-2.5 py-1 text-[11px] font-semibold text-sky-300 hover:bg-sky-500/25"
                  >
                    {copiedOtm ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                    {copiedOtm ? "Copied!" : "Copy OTM"}
                  </button>
                  <button
                    type="button"
                    data-testid="post-moc-otm-legs-toggle"
                    onClick={() => setOtmLegsOpen((v) => !v)}
                    className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#0b111b] px-2.5 py-1 text-[11px] font-semibold text-slate-200 hover:border-sky-500/40"
                  >
                    <ListChecks className="h-3.5 w-3.5 text-sky-400" />
                    OTM 2-Leg
                    {otmLegsOpen ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                  </button>
                </div>
              </div>

              {otmLegsOpen && (
                <div
                  data-testid="post-moc-otm-rh-checklist"
                  className="rounded border border-slate-700/80 bg-[#060a10] p-2.5 text-xs"
                >
                  <table className="w-full text-left border-collapse">
                    <thead>
                      <tr className="border-b border-slate-800/80 text-[10px] uppercase tracking-wider text-slate-500">
                        <th className="py-1 pr-3">#</th>
                        <th className="py-1 pr-3">Action</th>
                        <th className="py-1 pr-3">Type</th>
                        <th className="py-1 pr-3">Strike</th>
                        <th className="py-1">Role</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr className="border-b border-slate-800/40">
                        <td className="py-1.5 pr-3 font-mono-num text-slate-500">1</td>
                        <td className="py-1.5 pr-3">
                          <span className="rounded border border-rose-500/30 bg-rose-500/15 px-1.5 py-0.5 text-[10px] font-bold text-rose-300">
                            SELL
                          </span>
                        </td>
                        <td className="py-1.5 pr-3 font-semibold text-slate-200">{optionType}</td>
                        <td className="py-1.5 pr-3 font-mono-num font-bold text-white">
                          {fmtStrikeNum(signal.conservative_otm.short_strike)}
                        </td>
                        <td className="py-1.5 text-slate-400">Short credit leg (+5pt OTM cushion)</td>
                      </tr>
                      <tr>
                        <td className="py-1.5 pr-3 font-mono-num text-slate-500">2</td>
                        <td className="py-1.5 pr-3">
                          <span className="rounded border border-emerald-500/30 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300">
                            BUY
                          </span>
                        </td>
                        <td className="py-1.5 pr-3 font-semibold text-slate-200">{optionType}</td>
                        <td className="py-1.5 pr-3 font-mono-num font-bold text-white">
                          {fmtStrikeNum(signal.conservative_otm.long_strike)}
                        </td>
                        <td className="py-1.5 text-slate-400">
                          Protective {intWing(signal.conservative_otm.wing_width)}-wide wing
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </section>
  );
}

function intWing(w: number): number {
  return Math.round(w);
}

function playSoftChime(): void {
  if (typeof window === "undefined") return;
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    [659.25, 880].forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, now + idx * 0.14);
      gain.gain.setValueAtTime(0.0001, now + idx * 0.14);
      gain.gain.exponentialRampToValueAtTime(0.11, now + idx * 0.14 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.14 + 0.24);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + idx * 0.14);
      osc.stop(now + idx * 0.14 + 0.25);
    });
    window.setTimeout(() => void ctx.close().catch(() => {}), 650);
  } catch {
    // Ignore autoplay restrictions
  }
}

function confidenceBadgeClass(conf: PredictedCloseMinuteRow["confidence"]): string {
  if (conf === "HIGH") return "border-emerald-500/45 bg-emerald-500/15 text-emerald-300";
  if (conf === "LOW") return "border-rose-500/45 bg-rose-500/15 text-rose-300";
  return "border-amber-500/45 bg-amber-500/15 text-amber-200";
}

function ConvergenceChart({
  rows,
  actualClose,
}: {
  rows: PredictedCloseMinuteRow[];
  actualClose: number | null;
}) {
  if (rows.length === 0) return null;

  const width = 640;
  const height = 220;
  const padL = 56;
  const padR = 16;
  const padT = 16;
  const padB = 28;
  const innerW = width - padL - padR;
  const innerH = height - padT - padB;

  const allY: number[] = [];
  for (const r of rows) {
    allY.push(r.spot, r.predicted_close, r.predicted_low, r.predicted_high);
  }
  if (actualClose !== null) allY.push(actualClose);
  const rawMin = Math.min(...allY);
  const rawMax = Math.max(...allY);
  const span = Math.max(4, rawMax - rawMin);
  const yMin = rawMin - span * 0.12;
  const yMax = rawMax + span * 0.12;

  const xAt = (i: number) =>
    rows.length === 1 ? padL + innerW / 2 : padL + (i / (rows.length - 1)) * innerW;
  const yAt = (v: number) => padT + ((yMax - v) / (yMax - yMin)) * innerH;

  const spotPath = rows.map((r, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(r.spot).toFixed(1)}`).join(" ");
  const predPath = rows
    .map((r, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(r.predicted_close).toFixed(1)}`)
    .join(" ");

  const bandTop = rows.map((r, i) => `${xAt(i).toFixed(1)},${yAt(r.predicted_high).toFixed(1)}`).join(" ");
  const bandBot = [...rows]
    .reverse()
    .map((r, idx) => {
      const origIdx = rows.length - 1 - idx;
      return `${xAt(origIdx).toFixed(1)},${yAt(r.predicted_low).toFixed(1)}`;
    })
    .join(" ");

  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => yMin + f * (yMax - yMin));
  const latest = rows[rows.length - 1];

  return (
    <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-white">
          <TrendingUp className="h-3.5 w-3.5 text-sky-400" />
          14:45 → 15:00 CST Convergence Chart
        </div>
        <div className="flex flex-wrap items-center gap-3 text-[10px] text-slate-400">
          <span className="inline-flex items-center gap-1">
            <span className="h-0.5 w-3 bg-sky-400 inline-block" /> Predicted Close
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="h-0.5 w-3 bg-slate-200 inline-block" /> SPX Spot
          </span>
          {actualClose !== null && (
            <span className="inline-flex items-center gap-1 text-emerald-300">
              <span className="h-0.5 w-3 bg-emerald-400 inline-block" /> Actual ({actualClose.toFixed(2)})
            </span>
          )}
        </div>
      </div>

      <svg viewBox={`0 0 ${width} ${height}`} className="w-full h-52 overflow-visible">
        {ticks.map((v, i) => {
          const y = yAt(v);
          return (
            <g key={i}>
              <line x1={padL} x2={width - padR} y1={y} y2={y} stroke="#1e293b" strokeDasharray="3 3" />
              <text x={padL - 6} y={y + 3} textAnchor="end" fill="#64748b" fontSize="9.5" fontFamily="monospace">
                {v.toFixed(1)}
              </text>
            </g>
          );
        })}

        {/* Predicted Low-High Band */}
        {rows.length > 1 && (
          <polygon points={`${bandTop} ${bandBot}`} fill="rgba(56, 189, 248, 0.12)" />
        )}

        {/* Reference levels if in range */}
        {[
          { val: latest.call_wall, color: "#10b981", lbl: `CW ${latest.call_wall.toFixed(0)}` },
          { val: latest.put_wall, color: "#f43f5e", lbl: `PW ${latest.put_wall.toFixed(0)}` },
          { val: latest.gamma_flip, color: "#f59e0b", lbl: `GF ${latest.gamma_flip.toFixed(0)}` },
        ].map((ref) => {
          if (ref.val < yMin || ref.val > yMax) return null;
          const y = yAt(ref.val);
          return (
            <g key={ref.lbl}>
              <line x1={padL} x2={width - padR} y1={y} y2={y} stroke={ref.color} strokeOpacity="0.45" strokeDasharray="4 4" />
              <text x={width - padR - 2} y={y - 3} textAnchor="end" fill={ref.color} fontSize="8.5" fontFamily="monospace">
                {ref.lbl}
              </text>
            </g>
          );
        })}

        {/* Actual 15:00 Close line */}
        {actualClose !== null && (
          <line
            x1={padL}
            x2={width - padR}
            y1={yAt(actualClose)}
            y2={yAt(actualClose)}
            stroke="#34d399"
            strokeWidth="1.5"
            strokeDasharray="6 3"
          />
        )}

        {/* Spot line */}
        <path d={spotPath} fill="none" stroke="#e2e8f0" strokeWidth="1.6" />
        {/* Predicted Close line */}
        <path d={predPath} fill="none" stroke="#38bdf8" strokeWidth="2.2" />

        {/* Points */}
        {rows.map((r, i) => (
          <g key={r.time_cst}>
            <circle cx={xAt(i)} cy={yAt(r.predicted_close)} r="2.6" fill="#38bdf8" />
            {(i === 0 || i === rows.length - 1 || i % 3 === 0) && (
              <text
                x={xAt(i)}
                y={height - 6}
                textAnchor="middle"
                fill="#64748b"
                fontSize="9"
                fontFamily="monospace"
              >
                {r.time_cst.replace(" CST", "")}
              </text>
            )}
          </g>
        ))}
      </svg>
    </div>
  );
}

function StrikeGexMiniProfile({
  bars,
  spot,
  predictedClose,
}: {
  bars: PredictedCloseStrikeBar[];
  spot: number;
  predictedClose: number | null;
}) {
  if (bars.length === 0) return null;
  const maxAbs = Math.max(1, ...bars.map((b) => Math.abs(b.net_gex)));
  const sortedDesc = [...bars].sort((a, b) => b.strike - a.strike);

  return (
    <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
      <div className="mb-2 flex items-center justify-between">
        <div className="flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-white">
          <BarChart3 className="h-3.5 w-3.5 text-emerald-400" />
          Dealer GEX Strike Profile (±35 pts)
        </div>
        <span className="text-[10px] text-slate-400">
          <span className="text-emerald-400">Green = Pin Magnet</span> ·{" "}
          <span className="text-rose-400">Red = Repeller</span>
        </span>
      </div>

      <div className="max-h-52 overflow-y-auto space-y-1 pr-1">
        {sortedDesc.map((b) => {
          const pct = Math.min(100, (Math.abs(b.net_gex) / maxAbs) * 100);
          const isPos = b.net_gex >= 0;
          const isSpot = Math.abs(b.strike - spot) <= 2.5;
          const isPred = predictedClose !== null && Math.abs(b.strike - predictedClose) <= 2.5;
          return (
            <div
              key={b.strike}
              className={`grid grid-cols-[54px_1fr_72px] items-center gap-2 rounded px-1.5 py-0.5 text-[11px] ${
                isSpot ? "bg-slate-800/70 ring-1 ring-slate-600/70" : ""
              }`}
            >
              <div className="font-mono-num font-bold text-slate-200 flex items-center gap-1">
                {b.strike.toFixed(0)}
                {isPred && <span className="h-1.5 w-1.5 rounded-full bg-sky-400" title="Near Predicted Close" />}
              </div>
              <div className="h-2.5 w-full rounded bg-[#070b11] overflow-hidden">
                <div
                  className={`h-full rounded ${isPos ? "bg-emerald-500/80" : "bg-rose-500/80"}`}
                  style={{ width: `${Math.max(3, pct)}%` }}
                />
              </div>
              <div
                className={`font-mono-num text-right text-[10px] font-semibold ${
                  isPos ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {fmtGex(b.net_gex)}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export default function PredictedClosePricePage() {
  const todayCst = useMemo(() => getTodayCstDate(), []);
  const [selectedDate, setSelectedDate] = useState<string>(todayCst);
  const [dayData, setDayData] = useState<PredictedCloseDayResponse | null>(null);
  const [dayLoading, setDayLoading] = useState<boolean>(true);
  const [dayError, setDayError] = useState<string | null>(null);

  const [historyRange, setHistoryRange] = useState<HistoryRange>("3M");
  const [historyData, setHistoryData] = useState<PredictedCloseHistoryResponse | null>(null);
  const [historyLoading, setHistoryLoading] = useState<boolean>(true);

  const [chimeEnabled, setChimeEnabled] = useState<boolean>(true);
  const chimedDateRef = useRef<string | null>(null);
  const postMocChimedDateRef = useRef<string | null>(null);
  const abortDayRef = useRef<AbortController | null>(null);
  const abortHistRef = useRef<AbortController | null>(null);

  useEffect(() => {
    try {
      const saved = window.localStorage.getItem(CHIME_PREF_KEY);
      if (saved === "false") setChimeEnabled(false);
    } catch {
      // ignore
    }
  }, []);

  const fetchDay = useCallback(
    async (dateOverride?: string, silent = false) => {
      const d = dateOverride ?? selectedDate;
      abortDayRef.current?.abort();
      const ctrl = new AbortController();
      abortDayRef.current = ctrl;
      if (!silent) setDayLoading(true);
      setDayError(null);
      try {
        const res = await fetch(
          `${API_BASE}/api/predicted-close?ticker=SPX&date=${encodeURIComponent(d)}`,
          { signal: ctrl.signal }
        );
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = (await res.json()) as PredictedCloseDayResponse;
        if (ctrl.signal.aborted) return;
        setDayData(json);

        // Soft chime once when Today transitions into the 14:45–15:00 CST LIVE_WINDOW
        if (
          chimeEnabled &&
          json.is_today &&
          json.phase === "LIVE_WINDOW" &&
          chimedDateRef.current !== json.date
        ) {
          chimedDateRef.current = json.date;
          playSoftChime();
        }

        // Chime once when the 14:51 CST Post-MOC Imbalance Follow signal fires live
        if (
          chimeEnabled &&
          json.is_today &&
          json.post_moc?.status === "SIGNAL_FIRED" &&
          postMocChimedDateRef.current !== json.date
        ) {
          postMocChimedDateRef.current = json.date;
          playSoftChime();
        }
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") return;
        setDayError(err instanceof Error ? err.message : "Failed to load predicted close data");
      } finally {
        if (abortDayRef.current === ctrl) setDayLoading(false);
      }
    },
    [selectedDate, chimeEnabled]
  );

  const fetchHistory = useCallback(async (rng: HistoryRange) => {
    abortHistRef.current?.abort();
    const ctrl = new AbortController();
    abortHistRef.current = ctrl;
    setHistoryLoading(true);
    try {
      const res = await fetch(`${API_BASE}/api/predicted-close/history?ticker=SPX&range=${rng}`, {
        signal: ctrl.signal,
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as PredictedCloseHistoryResponse;
      if (!ctrl.signal.aborted) setHistoryData(json);
    } catch {
      // Scorecard errors handled gracefully without blocking main day view
    } finally {
      if (abortHistRef.current === ctrl) setHistoryLoading(false);
    }
  }, []);

  // Load selected day + auto-poll every 5s when viewing Today before/during the 14:45–15:00 window
  useEffect(() => {
    void fetchDay(selectedDate, false);
    const isTodaySelected = selectedDate === todayCst;
    if (!isTodaySelected) {
      return () => {
        abortDayRef.current?.abort();
      };
    }
    const timer = window.setInterval(() => {
      void fetchDay(selectedDate, true);
    }, 5000);
    return () => {
      window.clearInterval(timer);
      abortDayRef.current?.abort();
    };
  }, [selectedDate, todayCst, fetchDay]);

  useEffect(() => {
    void fetchHistory(historyRange);
    return () => {
      abortHistRef.current?.abort();
    };
  }, [historyRange, fetchHistory]);

  const toggleChime = () => {
    setChimeEnabled((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem(CHIME_PREF_KEY, String(next));
      } catch {
        // ignore
      }
      if (next) playSoftChime();
      return next;
    });
  };

  const availableDates = dayData?.available_dates ?? [todayCst];
  const currentIdx = availableDates.indexOf(selectedDate);
  const canPrev = currentIdx >= 0 && currentIdx < availableDates.length - 1;
  const canNext = currentIdx > 0;

  const handlePrevDay = () => {
    if (canPrev) setSelectedDate(availableDates[currentIdx + 1]);
  };
  const handleNextDay = () => {
    if (canNext) setSelectedDate(availableDates[currentIdx - 1]);
  };

  const handleExportCsv = () => {
    if (!dayData || dayData.rows.length === 0) return;
    const header = [
      "Date",
      "Time_CST",
      "Spot_Price",
      "Call_Wall",
      "Put_Wall",
      "Gamma_Flip",
      "Net_GEX",
      "Primary_Magnet",
      "Predicted_Close_Spot_Price",
      "Predicted_Low",
      "Predicted_High",
      "Actual_Close_Spot_Price",
      "Diff_Pts",
      "Diff_Pct",
      "Beat_Spot",
    ].join(",");
    const lines = dayData.rows.map((r) =>
      [
        dayData.date,
        r.time_cst,
        r.spot,
        r.call_wall,
        r.put_wall,
        r.gamma_flip,
        r.net_gex,
        r.primary_magnet_strike ?? "",
        r.predicted_close,
        r.predicted_low,
        r.predicted_high,
        r.actual_close ?? "",
        r.diff_pts ?? "",
        r.diff_pct ?? "",
        r.beat_spot ?? "",
      ].join(",")
    );
    const blob = new Blob([[header, ...lines].join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `spx_predicted_close_${dayData.date}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const spotlightRow: PredictedCloseMinuteRow | null = useMemo(() => {
    if (!dayData) return null;
    if (dayData.rows.length > 0) return dayData.rows[dayData.rows.length - 1];
    return dayData.preview;
  }, [dayData]);

  const firstRow: PredictedCloseMinuteRow | null = dayData && dayData.rows.length > 0 ? dayData.rows[0] : null;

  return (
    <div className="space-y-4">
      {/* Header & Date Selector Bar */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Target className="h-5 w-5 text-sky-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              SPX Close &amp; Post-MOC — Dealer GEX Estimator
            </h1>
            {dayData && (
              <span
                data-testid="predicted-close-phase-badge"
                className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10px] font-bold tracking-wider ${
                  dayData.phase === "LIVE_WINDOW"
                    ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-300"
                    : dayData.phase === "PRE_WINDOW"
                      ? "border-amber-500/45 bg-amber-500/15 text-amber-200"
                      : dayData.phase === "SETTLED"
                        ? "border-sky-500/40 bg-sky-500/15 text-sky-300"
                        : "border-slate-700 bg-slate-800 text-slate-400"
                }`}
              >
                {dayData.phase === "LIVE_WINDOW" && (
                  <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse" />
                )}
                {dayData.phase === "LIVE_WINDOW"
                  ? "LIVE 14:45–15:00 CST"
                  : dayData.phase === "PRE_WINDOW"
                    ? `PRE-WINDOW · T-${dayData.minutes_to_window ?? "?"}m`
                    : dayData.phase === "SETTLED"
                      ? "SETTLED 15:00 CST"
                      : "NO DATA"}
              </span>
            )}
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Reads live Dealer GEX Profile (Call Wall, Put Wall, Gamma Flip, Pin Magnets &amp; Repellers) from{" "}
            <strong className="text-slate-200">14:45 – 15:00 CST</strong> to project SPX cash settlement and track accuracy vs. actual close.
          </p>
        </div>

        {/* Date Selector & Action Controls */}
        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex items-center gap-1">
            <button
              type="button"
              onClick={handlePrevDay}
              disabled={!canPrev}
              className="rounded-md border border-slate-700 bg-[#0b111b] p-1.5 text-slate-300 hover:border-sky-500/40 disabled:opacity-35"
              title="Previous trading day"
              aria-label="Previous trading day"
            >
              <ChevronLeft className="h-4 w-4" />
            </button>
            <TradingDatePicker
              id="predicted-close-date"
              value={selectedDate}
              maxDate={todayCst}
              onChange={(d) => setSelectedDate(d)}
            />
            <button
              type="button"
              onClick={handleNextDay}
              disabled={!canNext}
              className="rounded-md border border-slate-700 bg-[#0b111b] p-1.5 text-slate-300 hover:border-sky-500/40 disabled:opacity-35"
              title="Next trading day"
              aria-label="Next trading day"
            >
              <ChevronRight className="h-4 w-4" />
            </button>
          </div>

          {selectedDate !== todayCst && (
            <button
              type="button"
              onClick={() => setSelectedDate(todayCst)}
              className="rounded-md border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1.5 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/20"
            >
              Today
            </button>
          )}

          <button
            type="button"
            onClick={toggleChime}
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-[11px] font-semibold ${
              chimeEnabled
                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                : "border-slate-700 bg-[#0b111b] text-slate-400"
            }`}
            title="Play soft chime at 14:45 CST when official tracking starts"
          >
            {chimeEnabled ? <Volume2 className="h-3.5 w-3.5" /> : <VolumeX className="h-3.5 w-3.5" />}
            14:45 Chime
          </button>

          <button
            type="button"
            onClick={handleExportCsv}
            disabled={!dayData || dayData.rows.length === 0}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-slate-300 hover:border-sky-500/40 disabled:opacity-40"
          >
            <Download className="h-3.5 w-3.5" />
            CSV
          </button>

          <button
            type="button"
            onClick={() => void fetchDay(selectedDate, false)}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-slate-300 hover:border-sky-500/40"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {dayError && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          Unable to load predicted close data ({dayError}).
        </div>
      )}

      {/* PRE-WINDOW Live Preview Banner */}
      {dayData?.phase === "PRE_WINDOW" && (
        <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-100 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Clock className="h-4 w-4 text-amber-300 shrink-0" />
            <span>
              <strong>LIVE PREVIEW — Official 14:45–15:00 CST Table Starts in T-{dayData.minutes_to_window}m.</strong>{" "}
              Showing live GEX magnet read right now; official rows auto-populate at 14:45:00 CST. Pick any past date above to inspect historical accuracy immediately.
            </span>
          </div>
          <span className="font-mono-num text-[11px] text-amber-300">{dayData.current_time_cst}</span>
        </div>
      )}

      {/* Spotlight KPI Strip */}
      {spotlightRow && (
        <section className="grid grid-cols-2 gap-2.5 md:grid-cols-4 xl:grid-cols-6">
          <div className="rounded-lg border border-sky-500/40 bg-[#0b111b] p-3">
            <div className="flex items-center justify-between text-[10px] font-semibold uppercase tracking-wider text-sky-400">
              <span>{dayData?.phase === "PRE_WINDOW" ? "Preview Pred Close" : "Predicted Close (14:45)"}</span>
              <span className={`rounded border px-1.5 py-0.2 text-[9px] font-bold ${confidenceBadgeClass(spotlightRow.confidence)}`}>
                {spotlightRow.confidence}
              </span>
            </div>
            <div data-testid="hero-predicted-close" className="mt-1 font-mono-num text-xl font-bold text-white">
              {(firstRow ?? spotlightRow).predicted_close.toFixed(2)}
            </div>
            <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
              Zone {(firstRow ?? spotlightRow).predicted_low.toFixed(1)} – {(firstRow ?? spotlightRow).predicted_high.toFixed(1)}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              Actual Close (15:00)
            </div>
            <div data-testid="hero-actual-close" className="mt-1 font-mono-num text-xl font-bold text-emerald-300">
              {dayData?.summary.actual_close != null
                ? dayData.summary.actual_close.toFixed(2)
                : "PENDING"}
            </div>
            <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
              14:45 Spot: {(firstRow ?? spotlightRow).spot.toFixed(2)}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              % Diff (Actual vs Pred)
            </div>
            <div
              data-testid="hero-diff-pct"
              className={`mt-1 font-mono-num text-xl font-bold ${
                dayData?.summary.first_diff_pct == null
                  ? "text-slate-400"
                  : Math.abs(dayData.summary.first_diff_pct) <= 0.1
                    ? "text-emerald-400"
                    : "text-amber-300"
              }`}
            >
              {fmtSignedPct(dayData?.summary.first_diff_pct ?? null)}
            </div>
            <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
              {fmtSignedPts(dayData?.summary.first_diff_pts ?? null)}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              Call Wall / Put Wall
            </div>
            <div className="mt-1 font-mono-num text-base font-bold text-white">
              <span className="text-emerald-400">{spotlightRow.call_wall.toFixed(0)}</span>
              <span className="mx-1 text-slate-600">/</span>
              <span className="text-rose-400">{spotlightRow.put_wall.toFixed(0)}</span>
            </div>
            <div className="mt-0.5 font-mono-num text-[10px] text-amber-300">
              Gamma Flip: {spotlightRow.gamma_flip.toFixed(1)}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              <Magnet className="h-3 w-3 text-emerald-400" /> #1 Pin Magnet
            </div>
            <div className="mt-1 font-mono-num text-base font-bold text-emerald-300">
              {spotlightRow.primary_magnet_strike != null ? spotlightRow.primary_magnet_strike.toFixed(0) : "—"}
              <span className="ml-1.5 text-[11px] font-normal text-slate-400">
                ({fmtGex(spotlightRow.primary_magnet_gex)})
              </span>
            </div>
            <div className="mt-0.5 font-mono-num text-[10px] text-rose-300/90">
              Repeller:{" "}
              {spotlightRow.repeller_strike != null
                ? `${spotlightRow.repeller_strike.toFixed(0)} (${fmtGex(spotlightRow.repeller_gex)})`
                : "None near spot"}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              Dealer Net GEX
            </div>
            <div
              className={`mt-1 font-mono-num text-base font-bold ${
                spotlightRow.net_gex >= 0 ? "text-emerald-400" : "text-rose-400"
              }`}
            >
              {fmtGex(spotlightRow.net_gex)}
            </div>
            <div className="mt-0.5 text-[10px] text-slate-400 truncate" title={spotlightRow.regime_note}>
              {spotlightRow.regime_note}
            </div>
          </div>
        </section>
      )}

      {/* 14:51 CST Post-MOC Imbalance Follow Signal Card */}
      {dayData?.post_moc && <PostMocSignalCard signal={dayData.post_moc} />}

      {/* Visual Convergence Chart + Dealer GEX Strike Profile */}
      {dayData && (dayData.rows.length > 0 || dayData.strike_profile.length > 0) && (
        <section className="grid grid-cols-1 gap-3 lg:grid-cols-2">
          {dayData.rows.length > 0 ? (
            <ConvergenceChart rows={dayData.rows} actualClose={dayData.summary.actual_close} />
          ) : (
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-6 flex flex-col items-center justify-center text-center">
              <Clock className="h-6 w-6 text-amber-400" />
              <p className="mt-2 text-xs font-semibold text-slate-200">
                Convergence chart activates at 14:45 CST
              </p>
              <p className="mt-1 text-[11px] text-slate-500">
                Select any past date in the date picker above to view its 14:45 → 15:00 CST chart immediately.
              </p>
            </div>
          )}
          <StrikeGexMiniProfile
            bars={dayData.strike_profile}
            spot={spotlightRow?.spot ?? 0}
            predictedClose={spotlightRow?.predicted_close ?? null}
          />
        </section>
      )}

      {/* Main 14:45–15:00 CST Minute-by-Minute Table */}
      <section className="rounded-lg border border-slate-800 bg-[#0b111b] overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-3">
          <div>
            <h2 className="text-xs font-bold uppercase tracking-wider text-white">
              14:45 – 15:00 CST Minute-by-Minute Predicted Close Table ({dayData?.date ?? selectedDate})
            </h2>
            <p className="text-[11px] text-slate-400">
              {dayData?.summary.mean_abs_err_pts != null ? (
                <>
                  Day MAE: <strong className="text-sky-300">{dayData.summary.mean_abs_err_pts.toFixed(2)} pts</strong> (
                  {dayData.summary.mean_abs_err_pct?.toFixed(3)}%) vs. Naive Spot{" "}
                  <strong className="text-slate-200">{dayData.summary.naive_mean_abs_err_pts?.toFixed(2)} pts</strong> · Beat Spot:{" "}
                  <strong className="text-emerald-300">{dayData.summary.beat_spot_rate_pct?.toFixed(0)}%</strong> of minutes
                </>
              ) : (
                "Official rows populate minute-by-minute from 14:45 CST to 14:59 CST and lock Actual Close at 15:00 CST."
              )}
            </p>
          </div>
          {dayData && (
            <span className="rounded border border-slate-700 bg-[#070b11] px-2 py-0.5 font-mono-num text-[10px] text-slate-400">
              Source: {dayData.source}
            </span>
          )}
        </div>

        {dayLoading && !dayData ? (
          <div className="p-8 text-center text-xs text-slate-400">Loading 14:45–15:00 CST GEX data…</div>
        ) : !dayData || dayData.rows.length === 0 ? (
          <div className="p-8 text-center text-xs text-slate-400">
            {dayData?.phase === "PRE_WINDOW"
              ? `Official 14:45–15:00 CST table starts in ${dayData.minutes_to_window} minutes. Use the Date Selector above or click any date in the Historical Scorecard below to inspect past performance.`
              : `No 14:45–15:00 CST session data found for ${selectedDate} (weekend, market holiday, or half-day close).`}
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table data-testid="predicted-close-minute-table" className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="border-b border-slate-800 bg-[#070b11] text-[10px] font-bold uppercase tracking-wider text-slate-500">
                  <th className="px-3 py-2.5">Time CST</th>
                  <th className="px-3 py-2.5 text-right">Spot Price</th>
                  <th className="px-3 py-2.5 text-right">Call Wall</th>
                  <th className="px-3 py-2.5 text-right">Put Wall</th>
                  <th className="px-3 py-2.5 text-right">Gamma Flip</th>
                  <th className="px-3 py-2.5 text-right">#1 Magnet</th>
                  <th className="px-3 py-2.5 text-right text-sky-300">Predicted Close Spot Price</th>
                  <th className="px-3 py-2.5 text-right text-emerald-300">Actual Close Spot Price</th>
                  <th className="px-3 py-2.5 text-right">% Diff (Actual vs Predicted)</th>
                </tr>
              </thead>
              <tbody>
                {dayData.rows.map((r) => (
                  <tr
                    key={r.time_cst}
                    className="border-b border-slate-800/70 hover:bg-slate-800/30 transition-colors font-mono-num"
                  >
                    <td className="px-3 py-2 whitespace-nowrap text-slate-200 font-semibold">{r.time_cst}</td>
                    <td className="px-3 py-2 text-right text-slate-200">{r.spot.toFixed(2)}</td>
                    <td className="px-3 py-2 text-right text-emerald-400">{r.call_wall.toFixed(0)}</td>
                    <td className="px-3 py-2 text-right text-rose-400">{r.put_wall.toFixed(0)}</td>
                    <td className="px-3 py-2 text-right text-amber-300">{r.gamma_flip.toFixed(1)}</td>
                    <td className="px-3 py-2 text-right text-slate-300">
                      {r.primary_magnet_strike != null ? r.primary_magnet_strike.toFixed(0) : "—"}
                    </td>
                    <td className="px-3 py-2 text-right font-bold text-sky-300">
                      {r.predicted_close.toFixed(2)}
                      <span className="ml-1.5 text-[10px] font-normal text-slate-400">
                        ({r.gex_pull_pts >= 0 ? "+" : ""}
                        {r.gex_pull_pts.toFixed(1)})
                      </span>
                    </td>
                    <td className="px-3 py-2 text-right font-bold text-emerald-300">
                      {r.actual_close != null ? (
                        r.actual_close.toFixed(2)
                      ) : (
                        <span className="text-[10px] font-semibold text-amber-300">PENDING 15:00</span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-right whitespace-nowrap">
                      {r.diff_pct != null ? (
                        <div className="inline-flex items-center gap-1.5">
                          <span
                            className={`font-bold ${
                              Math.abs(r.diff_pct) <= 0.1
                                ? "text-emerald-400"
                                : Math.abs(r.diff_pct) <= 0.2
                                  ? "text-amber-300"
                                  : "text-rose-400"
                            }`}
                          >
                            {fmtSignedPct(r.diff_pct)}
                          </span>
                          <span className="text-[10px] text-slate-400">({fmtSignedPts(r.diff_pts)})</span>
                          {r.beat_spot && (
                            <span
                              title="GEX prediction beat naive Spot price"
                              className="inline-flex items-center text-emerald-400"
                            >
                              <CheckCircle2 className="h-3 w-3" />
                            </span>
                          )}
                        </div>
                      ) : (
                        <span className="text-slate-500">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Multi-Day Historical Accuracy Scorecard (14:45 CST Locked Prediction vs 15:00 CST Actual Close) */}
      <section className="rounded-lg border border-slate-800 bg-[#0b111b] overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-3">
          <div>
            <h2 className="text-xs font-bold uppercase tracking-wider text-white">
              Multi-Day Accuracy Scorecard (14:45 CST Locked Prediction vs. 15:00 CST Close)
            </h2>
            <p className="text-[11px] text-slate-400">
              Click any date row to load its full 14:45–14:59 CST minute-by-minute tape &amp; convergence chart above.
            </p>
          </div>
          <div className="inline-flex rounded-md border border-slate-700 bg-[#070b11] p-0.5 text-[11px]">
            {(["1M", "3M", "6M", "1Y"] as const).map((rk) => (
              <button
                key={rk}
                type="button"
                onClick={() => setHistoryRange(rk)}
                className={`rounded px-2.5 py-1 font-semibold transition-colors ${
                  historyRange === rk ? "bg-sky-500/20 text-sky-300" : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {rk}
              </button>
            ))}
          </div>
        </div>

        {historyData && historyData.summary.total_days > 0 && (
          <div className="grid grid-cols-2 gap-2 border-b border-slate-800 bg-[#070b11] p-3 md:grid-cols-5">
            <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
              <div className="text-[10px] uppercase text-slate-500">Mean Abs Error ({historyData.summary.total_days}d)</div>
              <div className="mt-0.5 font-mono-num text-sm font-bold text-sky-300">
                {historyData.summary.mean_abs_err_pts.toFixed(2)} pts ({historyData.summary.mean_abs_err_pct.toFixed(3)}%)
              </div>
            </div>
            <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
              <div className="text-[10px] uppercase text-slate-500">Edge vs. Naive Spot</div>
              <div
                className={`mt-0.5 font-mono-num text-sm font-bold ${
                  historyData.summary.edge_vs_spot_pts >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {historyData.summary.edge_vs_spot_pts >= 0 ? "+" : ""}
                {historyData.summary.edge_vs_spot_pts.toFixed(2)} pts ({historyData.summary.beat_spot_pct.toFixed(1)}% beat)
              </div>
            </div>
            <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
              <div className="text-[10px] uppercase text-slate-500">Within ±5 / ±10 pts</div>
              <div className="mt-0.5 font-mono-num text-sm font-bold text-white">
                {historyData.summary.within_5pts_pct.toFixed(1)}% / {historyData.summary.within_10pts_pct.toFixed(1)}%
              </div>
            </div>
            <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
              <div className="text-[10px] uppercase text-slate-500">Inside Predicted Zone</div>
              <div className="mt-0.5 font-mono-num text-sm font-bold text-emerald-300">
                {historyData.summary.in_range_pct.toFixed(1)}%
              </div>
            </div>
            <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
              <div className="text-[10px] uppercase text-slate-500">GEX Pull Direction Acc</div>
              <div className="mt-0.5 font-mono-num text-sm font-bold text-amber-300">
                {historyData.summary.direction_accuracy_pct.toFixed(1)}% ({historyData.summary.direction_sample_size}d)
              </div>
            </div>
          </div>
        )}

        {historyLoading && !historyData ? (
          <div className="p-6 text-center text-xs text-slate-400">Building historical accuracy scorecard…</div>
        ) : !historyData || historyData.rows.length === 0 ? (
          <div className="p-6 text-center text-xs text-slate-400">No historical sessions found in range.</div>
        ) : (
          <div className="max-h-80 overflow-y-auto overflow-x-auto">
            <table data-testid="predicted-close-history-table" className="w-full text-left border-collapse text-xs">
              <thead className="sticky top-0 bg-[#070b11] z-10">
                <tr className="border-b border-slate-800 text-[10px] font-bold uppercase tracking-wider text-slate-500">
                  <th className="px-3 py-2">Date</th>
                  <th className="px-3 py-2 text-right">14:45 Spot</th>
                  <th className="px-3 py-2 text-right">CW / PW / GF</th>
                  <th className="px-3 py-2 text-right text-sky-300">Predicted Close Spot Price</th>
                  <th className="px-3 py-2 text-right text-emerald-300">Actual Close Spot Price</th>
                  <th className="px-3 py-2 text-right">% Diff (Actual vs Predicted)</th>
                  <th className="px-3 py-2 text-center">Edge</th>
                </tr>
              </thead>
              <tbody>
                {historyData.rows.map((h) => {
                  const isSel = h.date === selectedDate;
                  return (
                    <tr
                      key={h.date}
                      onClick={() => {
                        setSelectedDate(h.date);
                        window.scrollTo?.({ top: 0, behavior: "smooth" });
                      }}
                      className={`cursor-pointer border-b border-slate-800/60 font-mono-num transition-colors ${
                        isSel ? "bg-sky-500/15" : "hover:bg-slate-800/40"
                      }`}
                    >
                      <td className="px-3 py-2 font-semibold text-white whitespace-nowrap">{h.date}</td>
                      <td className="px-3 py-2 text-right text-slate-300">{h.spot_1445.toFixed(2)}</td>
                      <td className="px-3 py-2 text-right text-[11px] text-slate-400 whitespace-nowrap">
                        <span className="text-emerald-400">{h.call_wall.toFixed(0)}</span> /{" "}
                        <span className="text-rose-400">{h.put_wall.toFixed(0)}</span> /{" "}
                        <span className="text-amber-300">{h.gamma_flip.toFixed(0)}</span>
                      </td>
                      <td className="px-3 py-2 text-right font-bold text-sky-300">{h.predicted_close.toFixed(2)}</td>
                      <td className="px-3 py-2 text-right font-bold text-emerald-300">{h.actual_close.toFixed(2)}</td>
                      <td className="px-3 py-2 text-right whitespace-nowrap">
                        <span
                          className={`font-bold ${
                            h.abs_err_pct <= 0.1
                              ? "text-emerald-400"
                              : h.abs_err_pct <= 0.2
                                ? "text-amber-300"
                                : "text-rose-400"
                          }`}
                        >
                          {fmtSignedPct(h.diff_pct)}
                        </span>
                        <span className="ml-1.5 text-[10px] text-slate-400">({fmtSignedPts(h.diff_pts)})</span>
                      </td>
                      <td className="px-3 py-2 text-center">
                        {h.beat_spot ? (
                          <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300">
                            Beat Spot
                          </span>
                        ) : (
                          <span className="text-[10px] text-slate-500">—</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
