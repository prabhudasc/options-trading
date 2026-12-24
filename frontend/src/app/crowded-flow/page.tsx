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
  Waves,
  XCircle,
} from "lucide-react";
import type {
  CrowdedFlowLiveResponse,
  CrowdedFlowMinutePoint,
  CrowdedFlowSpreadCandidate,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const CHIME_PREF_KEY = "crowded_flow_chime_v1";

function fmtStrike(v: number): string {
  return Number.isInteger(v) ? String(v) : v.toFixed(1);
}

function fmtSigned(v: number, digits = 0): string {
  const s = v >= 0 ? "+" : "-";
  return `${s}${Math.abs(v).toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })}`;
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
    [784, 1046.5].forEach((freq, idx) => {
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
    // Ignore autoplay errors
  }
}

function OfiMiniChart({
  bars,
  threshold,
}: {
  bars: CrowdedFlowMinutePoint[];
  threshold: number;
}) {
  if (bars.length === 0) {
    return (
      <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-5 text-center text-xs text-slate-400">
        <Waves className="mx-auto h-5 w-5 text-teal-400/70" />
        <p className="mt-2 font-semibold text-slate-200">
          OPRA Single-Leg Flow Chart Warms Up at 11:00 CST
        </p>
        <p className="mt-1 text-[11px] text-slate-500">
          Streams incremental SPXW single-leg sweeps (filtering out multi-leg COB spreads) and plots rolling 15m Aggressive Delta OFI vs ±{threshold.toLocaleString()} trigger bands.
        </p>
      </div>
    );
  }

  const width = 620;
  const height = 180;
  const padL = 52;
  const padR = 14;
  const padT = 14;
  const padB = 24;
  const innerW = width - padL - padR;
  const innerH = height - padT - padB;
  const maxAbs = Math.max(threshold * 1.15, ...bars.map((b) => Math.abs(b.aggr_ofi_15m)));
  const yAt = (v: number) => padT + ((maxAbs - v) / (2 * maxAbs)) * innerH;
  const zeroY = yAt(0);
  const barW = Math.max(3, innerW / Math.max(1, bars.length) - 2);

  return (
    <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-white">
          <Waves className="h-3.5 w-3.5 text-teal-400" />
          Rolling 15m Single-Leg Aggressive Delta OFI (vs ±{threshold.toLocaleString()} Fade Trigger)
        </div>
        <div className="flex items-center gap-3 text-[10px] text-slate-400">
          <span className="text-rose-300">+≥{threshold.toLocaleString()} → Fade Bear Call</span>
          <span className="text-emerald-300">-≤-{threshold.toLocaleString()} → Fade Bull Put</span>
        </div>
      </div>

      <svg viewBox={`0 0 ${width} ${height}`} className="w-full h-44 overflow-visible">
        <line x1={padL} x2={width - padR} y1={zeroY} y2={zeroY} stroke="#334155" strokeWidth="1" />
        {/* Upper & Lower Trigger Bands */}
        <line x1={padL} x2={width - padR} y1={yAt(threshold)} y2={yAt(threshold)} stroke="#f43f5e" strokeDasharray="4 3" strokeOpacity="0.65" />
        <text x={padL - 5} y={yAt(threshold) + 3} textAnchor="end" fill="#fda4af" fontSize="9" fontFamily="monospace">
          +{threshold.toLocaleString()}
        </text>
        <line x1={padL} x2={width - padR} y1={yAt(-threshold)} y2={yAt(-threshold)} stroke="#10b981" strokeDasharray="4 3" strokeOpacity="0.65" />
        <text x={padL - 5} y={yAt(-threshold) + 3} textAnchor="end" fill="#6ee7b7" fontSize="9" fontFamily="monospace">
          -{threshold.toLocaleString()}
        </text>

        {bars.map((b, i) => {
          const x = padL + (i / Math.max(1, bars.length)) * innerW;
          const v = b.aggr_ofi_15m;
          const top = v >= 0 ? yAt(v) : zeroY;
          const h = Math.max(1.5, Math.abs(yAt(v) - zeroY));
          const triggered = Math.abs(v) >= threshold;
          const fill =
            v >= 0
              ? triggered
                ? "#f43f5e"
                : "rgba(244, 63, 94, 0.55)"
              : triggered
                ? "#10b981"
                : "rgba(16, 185, 129, 0.55)";
          return (
            <g key={b.time_epoch}>
              <rect x={x} y={top} width={barW} height={h} fill={fill} rx="1" />
              {(i === 0 || i === bars.length - 1 || i % Math.max(1, Math.floor(bars.length / 6)) === 0) && (
                <text x={x + barW / 2} y={height - 6} textAnchor="middle" fill="#64748b" fontSize="8.5" fontFamily="monospace">
                  {b.time_cst.replace(" CST", "")}
                </text>
              )}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

function TicketCard({
  cand,
  badgeText,
  accentCls,
  testIdPrefix,
}: {
  cand: CrowdedFlowSpreadCandidate;
  badgeText: string;
  accentCls: string;
  testIdPrefix: string;
}) {
  const [copied, setCopied] = useState(false);
  const [legsOpen, setLegsOpen] = useState(false);
  const isCall = cand.right === "C";
  const optType = isCall ? "CALL" : "PUT";
  const rhName = isCall ? "Bear Call Credit Spread" : "Bull Put Credit Spread";

  const handleCopy = async () => {
    try {
      await navigator.clipboard?.writeText(cand.order_ticket_text);
    } catch {
      // ignore
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div data-testid={`${testIdPrefix}-card`} className={`rounded-lg border p-3.5 space-y-2.5 ${accentCls}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded border border-teal-500/45 bg-teal-500/15 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-teal-200">
            {badgeText}
          </span>
          <span className={`text-xs font-bold ${isCall ? "text-rose-300" : "text-emerald-300"}`}>
            {isCall ? "BEAR CALL SPREAD" : "BULL PUT SPREAD"} {fmtStrike(cand.short_strike)}/{fmtStrike(cand.long_strike)}
            {cand.right} ({Math.round(cand.wing_width)}-Wide · {Math.round(cand.otm_distance_pts)}pt OTM)
          </span>
        </div>
        <span className="font-mono-num text-[11px] text-slate-400">
          Short Δ {Math.abs(cand.short_delta).toFixed(2)} · {cand.distance_to_short_pts.toFixed(1)} pts OTM
        </span>
      </div>

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 text-xs">
        <div className="rounded border border-slate-800 bg-[#060a10] px-2.5 py-1.5">
          <div className="text-[9px] uppercase tracking-wider text-slate-500">Limit / Nat Credit</div>
          <div className="mt-0.5 font-mono-num font-bold text-white">
            ${cand.credit_limit.toFixed(2)} Lim{" "}
            <span className="text-[10px] font-normal text-slate-400">(Nat ${cand.credit_natural.toFixed(2)})</span>
          </div>
        </div>
        <div className="rounded border border-slate-800 bg-[#060a10] px-2.5 py-1.5">
          <div className="text-[9px] uppercase tracking-wider text-slate-500">Max Risk / Profit</div>
          <div className="mt-0.5 font-mono-num font-bold text-slate-200">
            ${cand.max_risk_contract.toFixed(0)} risk{" "}
            <span className="text-emerald-400">(+${cand.net_credit_contract.toFixed(0)})</span>
          </div>
        </div>
        <div className="rounded border border-slate-800 bg-[#060a10] px-2.5 py-1.5">
          <div className="text-[9px] uppercase tracking-wider text-slate-500">Return on Risk</div>
          <div className="mt-0.5 font-mono-num font-bold text-emerald-300">{cand.return_on_risk_pct.toFixed(1)}%</div>
        </div>
        <div className="rounded border border-slate-800 bg-[#060a10] px-2.5 py-1.5">
          <div className="text-[9px] uppercase tracking-wider text-slate-500">Breakeven · Settle</div>
          <div className="mt-0.5 font-mono-num font-bold text-sky-300">{cand.breakeven.toFixed(2)} · 15:00 CST</div>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-800 bg-[#060a10] px-3 py-2">
        <code className="font-mono-num text-[11px] text-slate-200 break-all">{cand.order_ticket_text}</code>
        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            data-testid={`${testIdPrefix}-copy-btn`}
            onClick={() => void handleCopy()}
            className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/25"
          >
            {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
            {copied ? "Copied!" : "Copy Ticket"}
          </button>
          <button
            type="button"
            data-testid={`${testIdPrefix}-legs-toggle`}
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
        <div data-testid={`${testIdPrefix}-rh-checklist`} className="rounded border border-slate-700/80 bg-[#060a10] p-3 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2">
            <span className="font-semibold text-slate-200">
              Robinhood 2-Leg Order Checklist (SPX {cand.expiration} 0DTE)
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
                <td className="py-1.5 pr-3 font-mono-num font-bold text-white">{fmtStrike(cand.short_strike)}</td>
                <td className="py-1.5 text-slate-400">Short {Math.round(cand.otm_distance_pts)}pt OTM credit leg (fades crowded sweeps)</td>
              </tr>
              <tr>
                <td className="py-1.5 pr-3 font-mono-num text-slate-500">2</td>
                <td className="py-1.5 pr-3">
                  <span className="rounded border border-emerald-500/30 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300">
                    BUY
                  </span>
                </td>
                <td className="py-1.5 pr-3 font-semibold text-slate-200">{optType}</td>
                <td className="py-1.5 pr-3 font-mono-num font-bold text-white">{fmtStrike(cand.long_strike)}</td>
                <td className="py-1.5 text-slate-400">Protective {Math.round(cand.wing_width)}-wide wing</td>
              </tr>
            </tbody>
          </table>
          <div className="mt-2 border-t border-slate-800/70 pt-2 text-[11px] text-emerald-400/90">
            SPX European cash-settled: submit as ONE combined Limit Net Credit order (@ ${cand.credit_limit.toFixed(2)}) and hold to 15:00 CST close.
          </div>
        </div>
      )}
    </div>
  );
}

export default function LiveCrowdedFlowPage() {
  const [data, setData] = useState<CrowdedFlowLiveResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [chimeEnabled, setChimeEnabled] = useState(true);
  const chimedDateRef = useRef<string | null>(null);

  useEffect(() => {
    try {
      if (window.localStorage.getItem(CHIME_PREF_KEY) === "false") setChimeEnabled(false);
    } catch {
      // ignore
    }
  }, []);

  const fetchLive = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/crowded-flow/live?ticker=SPX`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as CrowdedFlowLiveResponse;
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
      setError(err instanceof Error ? err.message : "Failed to load Crowded-Flow Fade live feed");
    } finally {
      setLoading(false);
    }
  }, [chimeEnabled]);

  useEffect(() => {
    void fetchLive();
    const timer = window.setInterval(() => void fetchLive(), 5000);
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
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Waves className="h-5 w-5 text-teal-400" />
            <h1 className="text-base font-bold uppercase tracking-wider text-white">
              Crowded-Flow Fade — Live OPRA Microstructure Desk
            </h1>
            <span className="rounded-full border border-amber-500/45 bg-amber-500/15 px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider text-amber-200">
              PAPER / INCUBATION ONLY
            </span>
            {data && (
              <span
                data-testid="crowded-flow-readiness-badge"
                className={`rounded-full border px-2 py-0.5 text-[10px] font-bold tracking-wider ${
                  data.readiness === "ACTIONABLE"
                    ? "border-emerald-500/50 bg-emerald-500/20 text-emerald-300 animate-pulse"
                    : data.readiness === "READY_BEFORE_WINDOW"
                      ? "border-amber-500/50 bg-amber-500/20 text-amber-200 animate-pulse"
                      : "border-slate-700 bg-slate-800 text-slate-300"
                }`}
              >
                {data.readiness.replace(/_/g, " ")}
              </span>
            )}
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Fades extreme 15m single-leg aggressive SPXW sweeps (<strong className="text-slate-200">|Aggr Δ OFI| ≥ 2,500</strong>, COB spreads filtered) during{" "}
            <strong className="text-slate-200">11:30–14:15 CST</strong> with a <strong className="text-teal-300">15pt OTM 10-Wide Credit Spread</strong> (76d OPRA: 46t, 91.3% WR, t = +1.83).
          </p>
          <div className="mt-2 rounded-lg border border-amber-500/40 bg-amber-950/30 px-3 py-2 text-xs text-amber-100/90">
            <strong className="text-amber-200">Paper / Incubation Warning (Do Not Trade Live on $3,000):</strong> Underpowered sample (76 OPRA sessions / 46 trades, 6.3% of 5Y history, zero 2022–2025 bear-market data), extreme <span className="font-mono font-semibold text-amber-200">-3.01</span> negative skew (82.7% breakeven WR inside 95% Wilson CI → 82.7% lockout at lower bound), and sharp OFI 2,000→2,500 cliff. Hold in Paper/Incubation until 150+ sessions confirm t ≥ +2.5.
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/simulated-crowded-flow"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-sky-300 hover:border-sky-500/40"
          >
            <FastForward className="h-3.5 w-3.5" />
            Simulated
          </Link>
          <Link
            href="/historical-crowded-flow"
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
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-2.5 py-1.5 text-[11px] font-semibold text-slate-300 hover:border-sky-500/40"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          Unable to sync Crowded-Flow Fade ({error}).
        </div>
      )}

      {/* Hero Status Banner */}
      {data && (
        <section
          className={`rounded-lg border p-4 ${
            data.readiness === "ACTIONABLE"
              ? "border-emerald-500/50 bg-emerald-950/20"
              : data.readiness === "READY_BEFORE_WINDOW"
                ? "border-amber-500/50 bg-amber-950/15"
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

      {/* Microstructure Telemetry Strip */}
      {data && (
        <section className="grid grid-cols-2 gap-2.5 md:grid-cols-5">
          <div className="rounded-lg border border-teal-500/35 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-teal-400">
              15m Aggr Delta OFI
            </div>
            <div
              data-testid="cf-live-ofi15"
              className={`mt-1 font-mono-num text-xl font-bold ${
                Math.abs(data.aggr_ofi_15m) >= data.ofi_threshold
                  ? data.aggr_ofi_15m > 0
                    ? "text-rose-300"
                    : "text-emerald-300"
                  : "text-white"
              }`}
            >
              {fmtSigned(data.aggr_ofi_15m)}
            </div>
            <div className="mt-0.5 text-[10px] text-slate-400">
              Gate: ≥ ±{data.ofi_threshold.toLocaleString()} Δ
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              Kyle&apos;s Lambda (λ)
            </div>
            <div
              data-testid="cf-live-lambda"
              className={`mt-1 font-mono-num text-xl font-bold ${
                data.kyles_lambda <= 8 ? "text-emerald-300" : "text-amber-300"
              }`}
            >
              {data.kyles_lambda.toFixed(2)}
            </div>
            <div className="mt-0.5 text-[10px] text-slate-400">
              {data.kyles_lambda <= 8 ? "Calm Pinning (≤ 8)" : "Elevated Impact (> 8)"}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              Amihud Illiquidity
            </div>
            <div className="mt-1 font-mono-num text-xl font-bold text-slate-100">
              {data.amihud.toFixed(2)}
            </div>
            <div className="mt-0.5 text-[10px] text-slate-400">pts per 1k Δ vol</div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              1m Rolling Markout
            </div>
            <div
              className={`mt-1 font-mono-num text-xl font-bold ${
                data.markout_1m > 0 ? "text-amber-300" : "text-emerald-300"
              }`}
            >
              {fmtSigned(data.markout_1m, 2)}p
            </div>
            <div className="mt-0.5 text-[10px] text-slate-400">
              {data.markout_1m <= 0 ? "Dealers Absorbing" : "Sweeps Informed"}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#0b111b] p-3">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              ATM Net QI · Microprice
            </div>
            <div className="mt-1 font-mono-num text-lg font-bold text-sky-300">
              {fmtSigned(data.atm_net_qi, 2)}
            </div>
            <div className="mt-0.5 font-mono-num text-[10px] text-slate-400">
              |MP−Mid|: ${data.atm_mp_edge_abs.toFixed(3)} · Warmup {data.warmup_minutes}m
            </div>
          </div>
        </section>
      )}

      {/* Primary 15pt OTM + Conservative 20pt OTM Tickets */}
      {data && (data.primary_recommendation || data.conservative_alt_recommendation) && (
        <section className="space-y-3">
          {data.primary_recommendation && (
            <TicketCard
              cand={data.primary_recommendation}
              badgeText="Primary · Standard 15pt OTM (91.7% 60d WR)"
              accentCls="border-emerald-500/45 bg-[#0b111b]"
              testIdPrefix="cf-primary"
            />
          )}
          {data.conservative_alt_recommendation && (
            <TicketCard
              cand={data.conservative_alt_recommendation}
              badgeText="Conservative Alt · 20pt OTM + Low λ ≤ 8 (96.4% 60d WR)"
              accentCls="border-sky-500/40 bg-[#070d16]"
              testIdPrefix="cf-alt"
            />
          )}
        </section>
      )}

      {/* Live 15m OFI Chart */}
      {data && <OfiMiniChart bars={data.recent_bars} threshold={data.ofi_threshold} />}

      {/* 5-Gate Matrix */}
      {data && data.gates.length > 0 && (
        <section className="rounded-lg border border-slate-800 bg-[#0b111b] p-3.5">
          <h2 className="mb-2.5 text-xs font-bold uppercase tracking-wider text-white">
            Crowded-Flow Fade Gate Checklist (1x/Day · 11:30–14:15 CST)
          </h2>
          <div className="grid grid-cols-1 gap-2 md:grid-cols-2 xl:grid-cols-5">
            {data.gates.map((g) => (
              <div
                key={g.key}
                className={`rounded-md border p-2.5 text-xs ${
                  g.status === "PASS"
                    ? "border-emerald-500/40 bg-emerald-500/10"
                    : g.status === "WAIT"
                      ? "border-amber-500/35 bg-amber-500/10"
                      : "border-slate-800 bg-[#070b11]"
                }`}
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="font-semibold text-slate-200">{g.label}</span>
                  {g.status === "PASS" ? (
                    <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400 shrink-0" />
                  ) : g.status === "WAIT" ? (
                    <Clock className="h-3.5 w-3.5 text-amber-300 shrink-0" />
                  ) : (
                    <XCircle className="h-3.5 w-3.5 text-slate-500 shrink-0" />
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
          Loading Crowded-Flow Fade live microstructure desk…
        </div>
      )}
    </div>
  );
}
