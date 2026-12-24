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
  Flame,
  LineChart,
  ListChecks,
  RefreshCw,
  ShieldCheck,
  Volume2,
  VolumeX,
  XCircle,
} from "lucide-react";
import type { Last10mLiveResponse, PostMocAltSpread, PostMocSignal } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const CHIME_PREF_KEY = "last10m_chime_v1";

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
    [659.25, 987.77].forEach((freq, idx) => {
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
            <td className="py-1.5 text-slate-400">Short credit leg (follows 14:50 NYSE MOC wave)</td>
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
        Submit ONE combined Limit Net Credit order (@ ${creditLimit.toFixed(2)}) before 14:53 CST.
        {catastropheSl != null && (
          <strong className="ml-1 text-amber-300">
            3.0× Catastrophe SL @ ${catastropheSl.toFixed(2)} mark.
          </strong>
        )}{" "}
        <span className="text-emerald-400/90">Hold 9m to 15:00 CST European cash settle.</span>
      </div>
    </div>
  );
}

function PrimaryTicketCard({ sig }: { sig: PostMocSignal }) {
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
      data-testid="l10-primary-card"
      className="rounded-lg border border-fuchsia-500/45 bg-[#0b111b] p-3.5 space-y-2.5"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded border border-fuchsia-500/45 bg-fuchsia-500/15 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-fuchsia-200">
            Primary · ATM 10-Wide (Option A+ · 85.7% WR · PF 2.70)
          </span>
          <span className={`text-xs font-bold ${isPut ? "text-emerald-300" : "text-rose-300"}`}>
            {isPut ? "BULL PUT SPREAD" : "BEAR CALL SPREAD"} {fmtStrike(sig.short_strike)}/{fmtStrike(sig.long_strike)}
            {sig.right}
          </span>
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
            data-testid="l10-primary-copy-btn"
            onClick={() => void handleCopy()}
            className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/25"
          >
            {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
            {copied ? "Copied!" : "Copy Ticket"}
          </button>
          <button
            type="button"
            data-testid="l10-primary-legs-toggle"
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
          testId="l10-primary-rh-checklist"
        />
      )}
    </div>
  );
}

function ConservativeAltCard({
  alt,
  right,
  expiration,
}: {
  alt: PostMocAltSpread;
  right: "P" | "C";
  expiration: string;
}) {
  const [copied, setCopied] = useState(false);
  const [legsOpen, setLegsOpen] = useState(false);
  const isPut = right === "P";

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
    <div data-testid="l10-alt-card" className="rounded-lg border border-sky-500/40 bg-[#070d16] p-3.5 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded border border-sky-500/45 bg-sky-500/15 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-sky-300">
            Conservative Alt · +5pt OTM Cushion (90.5% 5-Yr WR)
          </span>
          <span className={`text-xs font-bold ${isPut ? "text-emerald-300" : "text-rose-300"}`}>
            {isPut ? "BULL PUT" : "BEAR CALL"} {fmtStrike(alt.short_strike)}/{fmtStrike(alt.long_strike)}
            {right} ({Math.round(alt.wing_width)}-Wide)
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
          right={right}
          expiration={expiration}
          shortStrike={alt.short_strike}
          longStrike={alt.long_strike}
          wingWidth={alt.wing_width}
          creditLimit={alt.credit_limit}
          testId="l10-alt-rh-checklist"
        />
      )}
    </div>
  );
}

export default function LiveLast10MinsPage() {
  const [data, setData] = useState<Last10mLiveResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [chimeEnabled, setChimeEnabled] = useState(true);
  const [ksBusy, setKsBusy] = useState(false);
  const chimedDateRef = useRef<string | null>(null);

  const handleKillSwitchAction = async (action: "rearm" | "stand-down" | "rehydrate") => {
    setKsBusy(true);
    try {
      const res = await fetch(`${API_BASE}/api/last10m/kill-switch/${action}`, { method: "POST" });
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
      const res = await fetch(`${API_BASE}/api/last10m/live?ticker=SPX`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as Last10mLiveResponse;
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
      setError(err instanceof Error ? err.message : "Failed to sync Last 10 Mins live desk");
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
      if (next) playAlertChime();
      return next;
    });
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Flame className="h-5 w-5 text-fuchsia-400" />
            <h1 className="text-base font-bold uppercase tracking-wider text-white">
              Last 10 Mins — Live 14:51 CST Post-MOC Desk
            </h1>
            <span className="rounded-full border border-fuchsia-500/45 bg-fuchsia-500/15 px-2 py-0.5 text-[10px] font-bold tracking-wider text-fuchsia-200">
              BEAR CALL ONLY · BULL PUT SHADOW
            </span>
            {data && (
              <span
                data-testid="l10-readiness-badge"
                className={`rounded-full border px-2 py-0.5 text-[10px] font-bold tracking-wider ${
                  data.readiness === "ACTIONABLE"
                    ? "border-emerald-500/50 bg-emerald-500/20 text-emerald-300 animate-pulse"
                    : data.readiness === "READY_BEFORE_WINDOW"
                      ? "border-amber-500/50 bg-amber-500/20 text-amber-200"
                      : "border-slate-700 bg-slate-800 text-slate-300"
                }`}
              >
                {data.readiness.replace(/_/g, " ")}
              </span>
            )}
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Live locked to <strong className="text-fuchsia-300">Bear Call Credit Spreads ONLY</strong> (SELL MOC wave ≤ -3.5 pts · 5Y: <strong className="text-slate-200">89.7% WR, PF 4.37, t = +4.83, DD -$803</strong>) · Bull Put demoted to Paper/Shadow Only · Tight 10t Kill Switch (&lt; -$600 Nat / &lt; 50% WR).
          </p>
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
                    : `Auto-halts live alerts if rolling ${data.kill_switch.window_size}t Natural P&L < -$600 OR WR < 50% (min ${data.kill_switch.min_trades_to_trip} trades).`}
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
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/simulated-last-10-mins"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-sky-300 hover:border-sky-500/40"
          >
            <FastForward className="h-3.5 w-3.5" />
            Simulated
          </Link>
          <Link
            href="/historical-last-10-mins"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-amber-300 hover:border-amber-500/40"
          >
            <LineChart className="h-3.5 w-3.5" />
            History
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
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-slate-300 hover:border-sky-500/40"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          Unable to sync Last 10 Mins ({error}).
        </div>
      )}

      {data && (
        <section
          className={`rounded-lg border p-4 ${
            data.readiness === "ACTIONABLE"
              ? "border-emerald-500/50 bg-emerald-950/20"
              : data.readiness === "READY_BEFORE_WINDOW"
                ? "border-fuchsia-500/40 bg-fuchsia-950/15"
                : "border-slate-800 bg-[#0b111b]"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <div className="text-sm font-bold text-white">{data.headline}</div>
              <p className="mt-0.5 text-xs text-slate-400">{data.subheadline}</p>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs font-mono-num">
              <span className="rounded border border-slate-700 bg-[#060a10] px-2.5 py-1 text-slate-200">
                SPX {data.spot > 0 ? data.spot.toFixed(2) : "—"}
              </span>
              <span className="rounded border border-slate-700 bg-[#060a10] px-2.5 py-1 text-slate-300">
                {data.time_cst}
              </span>
              {data.webhooks_configured && (
                <span className="inline-flex items-center gap-1 rounded border border-emerald-500/35 bg-emerald-500/10 px-2 py-1 text-[10px] font-semibold text-emerald-300">
                  <ShieldCheck className="h-3 w-3" /> Gmail Auto-Alert ON
                </span>
              )}
            </div>
          </div>
        </section>
      )}

      {/* Telemetry Strip */}
      {data && (
        <section className="grid grid-cols-2 gap-2.5 md:grid-cols-5">
          <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">14:49:00 Base</div>
            <div data-testid="l10-spot-1449" className="mt-1 font-mono-num text-lg font-bold text-slate-100">
              {data.spot_1449 != null ? data.spot_1449.toFixed(2) : "Pending"}
            </div>
            <div className="mt-0.5 text-[10px] text-slate-400">Pre-MOC anchor</div>
          </div>

          <div className="rounded-lg border border-fuchsia-500/35 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-fuchsia-400">
              Live MOC Shock
            </div>
            <div
              data-testid="l10-shock-val"
              className={`mt-1 font-mono-num text-xl font-bold ${
                data.moc_shock_pts == null
                  ? "text-slate-400"
                  : Math.abs(data.moc_shock_pts) >= data.shock_threshold_pts
                    ? data.moc_shock_pts > 0
                      ? "text-emerald-300"
                      : "text-rose-300"
                    : "text-white"
              }`}
            >
              {data.moc_shock_pts != null ? `${data.moc_shock_pts >= 0 ? "+" : ""}${data.moc_shock_pts.toFixed(2)} pts` : "—"}
            </div>
            <div className="mt-0.5 text-[10px] text-slate-400">Gate: ≥ ±{data.shock_threshold_pts.toFixed(1)} pts</div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">VIX1D / VIX</div>
            <div
              data-testid="l10-contango-val"
              className={`mt-1 font-mono-num text-lg font-bold ${
                data.is_contango ? "text-emerald-300" : "text-rose-300"
              }`}
            >
              {data.vix > 0 ? `${data.vix1d.toFixed(1)} / ${data.vix.toFixed(1)}` : "—"}
            </div>
            <div className="mt-0.5 text-[10px] text-slate-400">
              {data.is_contango ? "Contango PASS" : "Backwardation BLOCK"}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">Calendar Guard</div>
            <div className={`mt-1 font-mono-num text-lg font-bold ${data.is_month_end ? "text-rose-300" : "text-emerald-300"}`}>
              {data.is_month_end ? "MONTH-END" : "CLEAR"}
            </div>
            <div className="mt-0.5 text-[10px] text-slate-400">
              {data.is_month_end ? "Skipped (Option A)" : "Non-rebalance day"}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">Trigger Window</div>
            <div className="mt-1 font-mono-num text-lg font-bold text-sky-300">
              {data.minutes_to_trigger && data.minutes_to_trigger > 0 ? `T-${data.minutes_to_trigger}m` : "14:51–14:53"}
            </div>
            <div className="mt-0.5 text-[10px] text-slate-400">Settles 15:00 CST</div>
          </div>
        </section>
      )}

      {/* Active Tickets */}
      {data && (data.signal.status === "SIGNAL_FIRED" || data.signal.status === "SETTLED") && (
        <section className="space-y-3">
          <PrimaryTicketCard sig={data.signal} />
          {data.signal.conservative_otm && data.signal.right && (
            <ConservativeAltCard
              alt={data.signal.conservative_otm}
              right={data.signal.right}
              expiration={data.signal.expiration || data.signal.session_date}
            />
          )}
        </section>
      )}

      {/* 6-Gate Option A+ Matrix */}
      {data && data.gates.length > 0 && (
        <section className="rounded-lg border border-slate-800 bg-[#0b111b] p-3.5">
          <h2 className="mb-2.5 text-xs font-bold uppercase tracking-wider text-white">
            Last 10 Mins (Option A+) 6-Gate Checklist — 1×/Day at 14:51 CST
          </h2>
          <div className="grid grid-cols-1 gap-2 md:grid-cols-2 xl:grid-cols-6">
            {data.gates.map((g) => (
              <div
                key={g.key}
                className={`rounded-md border p-2.5 text-xs ${
                  g.status === "PASS"
                    ? "border-emerald-500/40 bg-emerald-500/10"
                    : g.status === "WAIT"
                      ? "border-amber-500/35 bg-amber-500/10"
                      : "border-rose-500/35 bg-rose-500/10"
                }`}
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="font-semibold text-slate-200">{g.label}</span>
                  {g.status === "PASS" ? (
                    <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400 shrink-0" />
                  ) : g.status === "WAIT" ? (
                    <Clock className="h-3.5 w-3.5 text-amber-300 shrink-0" />
                  ) : (
                    <XCircle className="h-3.5 w-3.5 text-rose-400 shrink-0" />
                  )}
                </div>
                <div className="mt-1 font-mono-num text-[11px] font-bold text-white">{g.value}</div>
                <p className="mt-0.5 text-[10px] text-slate-400">{g.detail}</p>
              </div>
            ))}
          </div>
        </section>
      )}

      {loading && !data && (
        <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-8 text-center text-xs text-slate-400">
          Loading Last 10 Mins live Post-MOC desk…
        </div>
      )}
    </div>
  );
}
