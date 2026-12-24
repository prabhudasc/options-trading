"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Copy,
  FastForward,
  LineChart,
  ListChecks,
  RefreshCw,
  ShieldCheck,
  Volume2,
  VolumeX,
  XCircle,
} from "lucide-react";
import type { Last5mAltSpread, Last5mLiveResponse, Last5mSignal } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const CHIME_PREF_KEY = "last5m_chime_v1";

function fmtStrike(v: number | null | undefined): string {
  if (v == null) return "—";
  return Number.isInteger(v) ? String(v) : v.toFixed(1);
}

function playAlertChime(): void {
  if (typeof window === "undefined") return;
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    [783.99, 1046.5].forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, now + idx * 0.14);
      gain.gain.setValueAtTime(0.0001, now + idx * 0.14);
      gain.gain.exponentialRampToValueAtTime(0.12, now + idx * 0.14 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.14 + 0.25);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + idx * 0.14);
      osc.stop(now + idx * 0.14 + 0.26);
    });
    window.setTimeout(() => void ctx.close().catch(() => {}), 650);
  } catch {
    // Ignore autoplay restrictions
  }
}

function RobinhoodTwoLegTable({
  right,
  expiration,
  shortStrike,
  longStrike,
  wingWidth,
  creditLimit,
  catastropheSl,
  testId,
}: {
  right: "P" | "C";
  expiration: string;
  shortStrike: number;
  longStrike: number;
  wingWidth: number;
  creditLimit: number;
  catastropheSl?: number | null;
  testId: string;
}) {
  const isPut = right === "P";
  const optType = isPut ? "PUT" : "CALL";
  const rhName = isPut ? "Bull Put Credit Spread" : "Bear Call Credit Spread";

  return (
    <div data-testid={testId} className="rounded border border-slate-700/80 bg-[#060a10] p-3 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2">
        <span className="font-semibold text-slate-200">
          Robinhood 2-Leg Order Checklist (SPX {expiration} 0DTE)
        </span>
        <div className="flex items-center gap-1.5 text-[11px]">
          <span className="rounded border border-slate-700 bg-[#0b111b] px-2 py-0.5 text-slate-200">
            Verify: <strong className="text-white">{rhName}</strong>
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
            <td className="py-1.5 pr-3 font-semibold text-slate-200">{optType}</td>
            <td className="py-1.5 pr-3 font-mono-num font-bold text-white">{fmtStrike(shortStrike)}</td>
            <td className="py-1.5 text-slate-400">Short credit leg (follows 14:55 NYSE d-Quote wave)</td>
          </tr>
          <tr>
            <td className="py-1.5 pr-3 font-mono-num text-slate-500">2</td>
            <td className="py-1.5 pr-3">
              <span className="rounded border border-emerald-500/30 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300">
                BUY
              </span>
            </td>
            <td className="py-1.5 pr-3 font-semibold text-slate-200">{optType}</td>
            <td className="py-1.5 pr-3 font-mono-num font-bold text-white">{fmtStrike(longStrike)}</td>
            <td className="py-1.5 text-slate-400">Protective {Math.round(wingWidth)}-wide wing</td>
          </tr>
        </tbody>
      </table>
      <div className="mt-2 border-t border-slate-800/70 pt-2 text-[11px] text-slate-400">
        Submit ONE combined Limit Net Credit order (@ ${creditLimit.toFixed(2)}) between 14:56–14:57 CST.
        {catastropheSl != null && (
          <strong className="ml-1 text-amber-300">
            3.0× Catastrophe SL @ ${catastropheSl.toFixed(2)} mark.
          </strong>
        )}{" "}
        <span className="text-emerald-400/90">Hold 4m to 15:00 CST European cash settle.</span>
      </div>
    </div>
  );
}

function PrimaryTicketCard({ sig }: { sig: Last5mSignal }) {
  const [copied, setCopied] = useState(false);
  const [legsOpen, setLegsOpen] = useState(false);
  if (
    sig.short_strike == null ||
    sig.long_strike == null ||
    !sig.right ||
    sig.credit_limit == null ||
    sig.credit_natural == null
  ) {
    return null;
  }
  const isPut = sig.right === "P";
  const handleCopy = async () => {
    try {
      await navigator.clipboard?.writeText(sig.order_ticket_text || sig.headline);
    } catch {
      // ignore
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div
      data-testid="l5-primary-card"
      className="rounded-lg border border-orange-500/45 bg-[#0b111b] p-3.5 space-y-2.5"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded border border-orange-500/45 bg-orange-500/15 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-orange-200">
            {sig.stepped_out_10pt
              ? "Primary · 10-Wide +10pt OTM · TRIPLE-CONFLICT GUARD (95.5% WR · PF 6.92)"
              : `Primary · 10-Wide +${Math.round(sig.otm_cushion_pts)}pt OTM (95.5% WR · PF 6.92 · MDD $600)`}
          </span>
          <span className={`text-xs font-bold ${isPut ? "text-emerald-300" : "text-rose-300"}`}>
            {isPut ? "BULL PUT SPREAD" : "BEAR CALL SPREAD"} {fmtStrike(sig.short_strike)}/{fmtStrike(sig.long_strike)}
            {sig.right}
          </span>
          {sig.dquote_type && (
            <span className="rounded border border-sky-500/35 bg-sky-500/10 px-1.5 py-0.5 text-[10px] font-bold text-sky-300">
              {sig.dquote_type}
            </span>
          )}
        </div>
        {sig.catastrophe_sl_debit != null && (
          <span className="rounded border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 font-mono-num text-[10px] font-bold text-amber-300">
            3.0× Catastrophe SL @ ${sig.catastrophe_sl_debit.toFixed(2)}
          </span>
        )}
      </div>

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 text-xs">
        <div className="rounded border border-slate-800 bg-[#060a10] px-2.5 py-1.5">
          <div className="text-[9px] uppercase tracking-wider text-slate-500">Limit / Nat Credit</div>
          <div className="mt-0.5 font-mono-num font-bold text-white">
            ${sig.credit_limit.toFixed(2)} Lim{" "}
            <span className="text-[10px] font-normal text-slate-400">(Nat ${sig.credit_natural.toFixed(2)})</span>
          </div>
        </div>
        <div className="rounded border border-slate-800 bg-[#060a10] px-2.5 py-1.5">
          <div className="text-[9px] uppercase tracking-wider text-slate-500">Max Risk / Profit</div>
          <div className="mt-0.5 font-mono-num font-bold text-slate-200">
            ${(sig.max_risk_contract ?? 0).toFixed(0)} risk{" "}
            <span className="text-emerald-400">(+${(sig.net_credit_contract ?? 0).toFixed(0)})</span>
          </div>
        </div>
        <div className="rounded border border-slate-800 bg-[#060a10] px-2.5 py-1.5">
          <div className="text-[9px] uppercase tracking-wider text-slate-500">Breakeven</div>
          <div className="mt-0.5 font-mono-num font-bold text-sky-300">
            {sig.breakeven != null ? sig.breakeven.toFixed(2) : "—"}
          </div>
        </div>
        <div className="rounded border border-slate-800 bg-[#060a10] px-2.5 py-1.5">
          <div className="text-[9px] uppercase tracking-wider text-slate-500">Settlement</div>
          <div className="mt-0.5 font-mono-num font-bold text-slate-200">
            {sig.settled_limit_pnl != null
              ? `${sig.settled_limit_pnl >= 0 ? "+" : "-"}$${Math.abs(sig.settled_limit_pnl).toFixed(0)} (${sig.settled_spot?.toFixed(2)})`
              : "15:00 CST Cash"}
          </div>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-800 bg-[#060a10] px-3 py-2">
        <code className="font-mono-num text-[11px] text-slate-200 break-all">{sig.order_ticket_text}</code>
        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            data-testid="l5-primary-copy-btn"
            onClick={() => void handleCopy()}
            className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/25"
          >
            {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
            {copied ? "Copied!" : "Copy Ticket"}
          </button>
          <button
            type="button"
            data-testid="l5-primary-legs-toggle"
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
        <RobinhoodTwoLegTable
          right={sig.right}
          expiration={sig.expiration || sig.session_date}
          shortStrike={sig.short_strike}
          longStrike={sig.long_strike}
          wingWidth={sig.wing_width}
          creditLimit={sig.credit_limit}
          catastropheSl={sig.catastrophe_sl_debit}
          testId="l5-primary-rh-checklist"
        />
      )}
    </div>
  );
}

function AltOtm0Card({
  alt,
  expiration,
}: {
  alt: Last5mAltSpread;
  expiration: string;
}) {
  const [copied, setCopied] = useState(false);
  const [legsOpen, setLegsOpen] = useState(false);
  const isPut = alt.right === "P";

  const handleCopy = async () => {
    try {
      await navigator.clipboard?.writeText(alt.order_ticket_text);
    } catch {
      // ignore
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div data-testid="l5-alt-card" className="rounded-lg border border-sky-500/40 bg-[#070d16] p-3.5 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded border border-sky-500/45 bg-sky-500/15 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-sky-300">
            {alt.label}
          </span>
          <span className={`text-xs font-bold ${isPut ? "text-emerald-300" : "text-rose-300"}`}>
            {isPut ? "BULL PUT" : "BEAR CALL"} {fmtStrike(alt.short_strike)}/{fmtStrike(alt.long_strike)}
            {alt.right} ({Math.round(alt.wing_width)}-Wide)
          </span>
        </div>
        <span className="font-mono-num text-xs text-slate-300">
          ${alt.credit_limit.toFixed(2)} Lim (Nat ${alt.credit_natural.toFixed(2)}) · Risk ${alt.max_risk_contract.toFixed(0)} · BE{" "}
          {alt.breakeven.toFixed(2)}
        </span>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-800 bg-[#060a10] px-3 py-2">
        <code className="font-mono-num text-[11px] text-slate-300 break-all">{alt.order_ticket_text}</code>
        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={() => void handleCopy()}
            className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/15 px-2.5 py-1 text-[11px] font-semibold text-sky-300 hover:bg-sky-500/25"
          >
            {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
            {copied ? "Copied!" : "Copy Alt"}
          </button>
          <button
            type="button"
            onClick={() => setLegsOpen((v) => !v)}
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#0b111b] px-2.5 py-1 text-[11px] font-semibold text-slate-200 hover:border-sky-500/40"
          >
            <ListChecks className="h-3.5 w-3.5 text-sky-400" />
            2-Leg
            {legsOpen ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          </button>
        </div>
      </div>

      {legsOpen && (
        <RobinhoodTwoLegTable
          right={alt.right}
          expiration={expiration}
          shortStrike={alt.short_strike}
          longStrike={alt.long_strike}
          wingWidth={alt.wing_width}
          creditLimit={alt.credit_limit}
          testId="l5-alt-rh-checklist"
        />
      )}
    </div>
  );
}

export default function LiveLast5MinsPage() {
  const [data, setData] = useState<Last5mLiveResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [chimeEnabled, setChimeEnabled] = useState(true);
  const [ksBusy, setKsBusy] = useState(false);
  const chimedDateRef = useRef<string | null>(null);

  const handleKillSwitchAction = async (action: "rearm" | "stand-down" | "rehydrate") => {
    setKsBusy(true);
    try {
      const res = await fetch(`${API_BASE}/api/last5m/kill-switch/${action}`, { method: "POST" });
      if (res.ok) {
        const ks = await res.json();
        setData((prev) => (prev ? { ...prev, kill_switch: ks } : prev));
      }
    } finally {
      setKsBusy(false);
    }
  };

  useEffect(() => {
    try {
      if (window.localStorage.getItem(CHIME_PREF_KEY) === "false") setChimeEnabled(false);
    } catch {
      // ignore
    }
  }, []);

  const fetchLive = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/last5m/live?ticker=SPX`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as Last5mLiveResponse;
      setData(json);
      setError(null);
      if (
        chimeEnabled &&
        (json.readiness === "ACTIONABLE" || json.triggered_alert !== null) &&
        chimedDateRef.current !== json.session_date
      ) {
        chimedDateRef.current = json.session_date;
        playAlertChime();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to sync Last 5 Mins live desk");
    } finally {
      setLoading(false);
    }
  }, [chimeEnabled]);

  useEffect(() => {
    void fetchLive();
    const timer = window.setInterval(() => void fetchLive(), 3000);
    return () => window.clearInterval(timer);
  }, [fetchLive]);

  const toggleChime = () => {
    setChimeEnabled((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem(CHIME_PREF_KEY, String(next));
      } catch {
        // ignore
      }
      return next;
    });
  };

  const readinessBanner = (() => {
    if (!data) return "border-slate-800 bg-[#0b111b] text-slate-300";
    if (data.readiness === "ACTIONABLE") return "border-orange-500/50 bg-orange-500/10 text-orange-100";
    if (data.readiness === "READY_BEFORE_WINDOW") return "border-sky-500/40 bg-sky-500/10 text-sky-100";
    if (data.readiness === "STAND_DOWN") return "border-rose-500/40 bg-rose-500/10 text-rose-100";
    return "border-slate-700 bg-[#0b111b] text-slate-200";
  })();

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <Clock className="h-5 w-5 text-orange-400" />
            <h1 className="text-base font-bold uppercase tracking-wider text-white">
              Live Last 5 Mins — 14:56 CST d-Quote Follow Desk
            </h1>
            {data && (
              <span className="rounded border border-slate-700 bg-[#0b111b] px-2 py-0.5 font-mono-num text-[10px] text-slate-300">
                {data.time_cst}
              </span>
            )}
          </div>
          {data?.kill_switch && (
            <div
              className={`mt-2.5 rounded-lg border p-2.5 flex flex-wrap items-center justify-between gap-2.5 ${
                data.kill_switch.status === "STAND_DOWN"
                  ? "border-rose-500/50 bg-rose-950/35"
                  : "border-emerald-500/35 bg-emerald-950/20"
              }`}
            >
              <div className="space-y-0.5 text-xs">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="font-bold text-white">Rolling 10-Trade Kill Switch</span>
                  <span
                    className={`rounded-full border px-2 py-0.5 text-[10px] font-bold ${
                      data.kill_switch.status === "STAND_DOWN"
                        ? "border-rose-500/50 bg-rose-500/20 text-rose-200"
                        : "border-emerald-500/40 bg-emerald-500/20 text-emerald-200"
                    }`}
                  >
                    {data.kill_switch.status}
                  </span>
                  <span className="font-mono text-slate-300">
                    {data.kill_switch.trades_in_window}/{data.kill_switch.window_size}t · Nat{" "}
                    {data.kill_switch.rolling_natural_pnl >= 0 ? "+" : "-"}$
                    {Math.abs(data.kill_switch.rolling_natural_pnl).toLocaleString("en-US", { maximumFractionDigits: 0 })} ·{" "}
                    {data.kill_switch.rolling_win_rate_pct.toFixed(1)}% WR
                  </span>
                </div>
                <div className="text-[11px] text-slate-400">
                  {data.kill_switch.status === "STAND_DOWN"
                    ? `HALTED: ${data.kill_switch.tripped_reason || "Threshold breached"}`
                    : `Auto-halts live alerts if rolling ${data.kill_switch.window_size}t Natural P&L < -$500 OR WR < 70% (min ${data.kill_switch.min_trades_to_trip} trades).`}
                </div>
              </div>
              <div className="flex items-center gap-1.5">
                {data.kill_switch.status === "STAND_DOWN" ? (
                  <button
                    type="button"
                    disabled={ksBusy}
                    onClick={() => void handleKillSwitchAction("rearm")}
                    className="rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-40"
                  >
                    Re-Arm
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={ksBusy}
                    onClick={() => void handleKillSwitchAction("stand-down")}
                    className="rounded-md border border-rose-500/40 bg-rose-500/15 px-2.5 py-1 text-[11px] font-semibold text-rose-200 hover:bg-rose-500/25 disabled:opacity-40"
                  >
                    Manual Stand-Down
                  </button>
                )}
                <button
                  type="button"
                  disabled={ksBusy}
                  onClick={() => void handleKillSwitchAction("rehydrate")}
                  className="rounded-md border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-40"
                >
                  Rehydrate 10t
                </button>
              </div>
            </div>
          )}
          <p className="mt-0.5 text-xs text-slate-400">
            Strictly causal 14:56:00–14:57:59 CST NYSE d-Quote Follow desk:{" "}
            <strong className="text-orange-300">
              |14:55 Bar| ≥ ±2.0 pts → 10-Wide +5pt OTM (Auto +10pt on Triple-Conflict · Min $0.20 Cr)
            </strong>{" "}
            held 4m to 15:00 CST European cash settlement. 5-Yr Parity:{" "}
            <strong className="text-emerald-300">95.5% WR · PF 6.92 · t = +7.43 · Max DD $600 · 5/5 Green Yrs</strong>.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/simulated-last-5-mins"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-sky-300 hover:border-sky-500/40"
          >
            <FastForward className="h-3.5 w-3.5" />
            Simulated
          </Link>
          <Link
            href="/historical-last-5-mins"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-amber-300 hover:border-amber-500/40"
          >
            <LineChart className="h-3.5 w-3.5" />
            Historical
          </Link>
          <button
            type="button"
            onClick={toggleChime}
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-[11px] font-semibold ${
              chimeEnabled
                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                : "border-slate-700 bg-[#0b111b] text-slate-400"
            }`}
          >
            {chimeEnabled ? <Volume2 className="h-3.5 w-3.5" /> : <VolumeX className="h-3.5 w-3.5" />}
            {chimeEnabled ? "Chime ON" : "Muted"}
          </button>
          <button
            type="button"
            onClick={() => void fetchLive()}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-slate-200 hover:border-orange-500/40"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          {error}
        </div>
      )}

      {loading && !data && (
        <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-6 text-center text-xs text-slate-400">
          Connecting to Live Last 5 Mins d-Quote Follow desk…
        </div>
      )}

      {data && (
        <>
          <section className={`rounded-lg border p-3.5 ${readinessBanner}`}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded border border-white/15 bg-black/30 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider">
                    {data.readiness.replaceAll("_", " ")}
                  </span>
                  <h2 className="text-sm font-bold text-white">{data.headline}</h2>
                </div>
                <p className="mt-1 text-xs opacity-90">{data.subheadline}</p>
              </div>
              <div className="flex items-center gap-2 text-[11px]">
                <span className="inline-flex items-center gap-1 rounded border border-slate-700/80 bg-[#060a10] px-2.5 py-1 text-slate-300">
                  <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
                  {data.webhooks_configured ? "Live-Only Gmail/Alerts Armed" : "In-App Alerts Only"}
                </span>
              </div>
            </div>
          </section>

          {/* Telemetry Strip */}
          <section className="grid grid-cols-2 gap-2.5 md:grid-cols-6">
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">SPX Spot</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-white">
                {data.spot > 0 ? data.spot.toFixed(2) : "—"}
              </div>
              <div className="text-[10px] text-slate-400">{data.source}</div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">14:49 → 14:54 MOC</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-slate-200">
                {data.moc_pre_pts != null ? `${data.moc_pre_pts >= 0 ? "+" : ""}${data.moc_pre_pts.toFixed(2)}p` : "—"}
              </div>
              <div className="text-[10px] text-slate-400">
                14:49: {data.spot_1449 != null ? data.spot_1449.toFixed(1) : "—"}
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">14:54 Anchor</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-amber-300">
                {data.spot_1454 != null ? data.spot_1454.toFixed(2) : "—"}
              </div>
              <div className="text-[10px] text-slate-400">Pre-d-Quote base</div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">14:55 d-Quote Bar</div>
              <div
                className={`mt-1 font-mono-num text-lg font-bold ${
                  data.bar55_pts == null
                    ? "text-slate-400"
                    : data.bar55_pts > 0
                      ? "text-emerald-300"
                      : "text-rose-300"
                }`}
              >
                {data.bar55_pts != null ? `${data.bar55_pts >= 0 ? "+" : ""}${data.bar55_pts.toFixed(2)}p` : "—"}
              </div>
              <div className="text-[10px] text-slate-400">Gate ≥ ±{data.bar55_threshold_pts.toFixed(1)}p</div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">d-Quote Type</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-orange-300">
                {data.dquote_type || "PENDING"}
              </div>
              <div className="text-[10px] text-slate-400">ACCEL · REV · FRESH</div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-500">VIX1D / VIX</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-sky-300">
                {data.vix1d > 0 ? `${data.vix1d.toFixed(1)} / ${data.vix.toFixed(1)}` : "—"}
              </div>
              <div className="text-[10px] text-slate-400">
                {data.is_contango ? "Contango" : "Backwardation"} (Both OK)
              </div>
            </div>
          </section>

          {/* Active Primary & Alternate Tickets */}
          {data.signal.status === "SIGNAL_FIRED" || data.signal.status === "SETTLED" ? (
            <section className="space-y-2.5">
              <PrimaryTicketCard sig={data.signal} />
              {data.signal.alt_otm0_spread && (
                <AltOtm0Card
                  alt={data.signal.alt_otm0_spread}
                  expiration={data.signal.expiration || data.session_date}
                />
              )}
            </section>
          ) : (
            data.signal.alt_otm0_spread && (
              <section className="space-y-2">
                <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                  Reference Only (Primary +5pt OTM Credit Below ${data.min_credit_limit.toFixed(2)} Minimum)
                </div>
                <AltOtm0Card
                  alt={data.signal.alt_otm0_spread}
                  expiration={data.signal.expiration || data.session_date}
                />
              </section>
            )
          )}

          {/* 6-Gate Readiness Checklist */}
          <section className="rounded-lg border border-slate-800 bg-[#0b111b] p-3.5">
            <h3 className="mb-2.5 text-xs font-bold uppercase tracking-wider text-slate-300">
              14:56 CST d-Quote Follow Gate Checklist (Option A)
            </h3>
            <div className="grid grid-cols-1 gap-2 md:grid-cols-3 lg:grid-cols-6">
              {data.gates.map((g) => (
                <div
                  key={g.key}
                  className="rounded border border-slate-800/90 bg-[#060a10] p-2.5 text-xs space-y-1"
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="font-semibold text-slate-200">{g.label}</span>
                    {g.status === "PASS" ? (
                      <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                    ) : g.status === "FAIL" ? (
                      <XCircle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
                    ) : (
                      <Clock className="h-3.5 w-3.5 shrink-0 text-amber-400" />
                    )}
                  </div>
                  <div className="font-mono-num font-bold text-white">{g.value}</div>
                  <div className="text-[10px] leading-snug text-slate-400">{g.detail}</div>
                </div>
              ))}
            </div>
          </section>
        </>
      )}
    </div>
  );
}
