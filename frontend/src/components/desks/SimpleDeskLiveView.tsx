"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Loader2,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  TrendingUp,
  XCircle,
} from "lucide-react";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export type SimpleDeskKind = "GAP_UP_TRAP" | "OVERNIGHT_FEAR_DIP";

interface GateItem {
  key: string;
  label: string;
  passed: boolean;
  value: string;
  requirement: string;
}

interface KillSwitchStatus {
  active: boolean;
  reason?: string | null;
  window_size: number;
  rolling_trades: number;
  rolling_wins: number;
  rolling_wr_pct: number;
  rolling_natural_pnl: number;
}

interface SpreadCandidate {
  expiration: string;
  short_strike: number;
  long_strike: number;
  width_pts: number;
  short_delta: number;
  credit_cob: number;
  credit_nat: number;
  credit_cob_usd: number;
  credit_nat_usd: number;
  max_risk_nat_usd: number;
  order_ticket_text: string;
}

interface LivePayload {
  ticker: string;
  session_date: string;
  next_expiration?: string | null;
  time_cst: string;
  state: string;
  state_label: string;
  in_window: boolean;
  spot: number;
  prior_close?: number | null;
  open_0830?: number | null;
  gap_pct?: number | null;
  ib_vwap?: number | null;
  call_wall?: number | null;
  day_ret_pct?: number | null;
  sma200?: number | null;
  vix: number;
  gates: GateItem[];
  candidate?: SpreadCandidate | null;
  kill_switch: KillSwitchStatus;
  rationale: string;
}

export function SimpleDeskLiveView({ kind }: { kind: SimpleDeskKind }) {
  const isGap = kind === "GAP_UP_TRAP";
  const endpointBase = isGap ? "/api/gap-up-trap" : "/api/overnight-fear-dip";
  const title = isGap ? "Gap-Up Trap — Live Desk" : "Overnight Fear-Dip 1DTE — Live Desk";
  const subtitle = isGap
    ? "09:30 CST Overnight Gap-Up Bull-Trap Bear Call Ceiling (0DTE Cash-Settled at 15:00 CST · Excluded from 3K/5K)"
    : "14:50 CST Bull-Regime (>200-DMA) Fear-Dip 1DTE 18Δ 10w Bull Put Spread (T+1 15:00 CST Cash Settle · Excluded from 3K/5K)";
  const simHref = isGap ? "/simulated-gap-up-trap" : "/simulated-overnight-fear-dip";
  const histHref = isGap ? "/historical-gap-up-trap" : "/historical-overnight-fear-dip";

  const [widthPts, setWidthPts] = useState<number>(10);
  const [data, setData] = useState<LivePayload | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [resettingKs, setResettingKs] = useState<boolean>(false);

  const loadLive = useCallback(async () => {
    try {
      const url = `${API_BASE}${endpointBase}/live?ticker=SPX&width_pts=${widthPts}`;
      const res = await fetch(url);
      if (!res.ok) {
        const txt = await res.text();
        throw new Error(txt || `HTTP ${res.status}`);
      }
      const json = (await res.json()) as LivePayload;
      setData(json);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load live desk state");
    } finally {
      setLoading(false);
    }
  }, [endpointBase, widthPts]);

  useEffect(() => {
    setLoading(true);
    void loadLive();
    const id = window.setInterval(() => void loadLive(), 15000);
    return () => window.clearInterval(id);
  }, [loadLive]);

  const handleResetKs = async () => {
    setResettingKs(true);
    try {
      await fetch(`${API_BASE}${endpointBase}/kill-switch/reset`, { method: "POST" });
      await loadLive();
    } finally {
      setResettingKs(false);
    }
  };

  const AccentIcon = isGap ? ShieldAlert : TrendingUp;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0b111b] p-4">
        <div>
          <div className="flex items-center gap-2">
            <AccentIcon className={`h-5 w-5 ${isGap ? "text-rose-400" : "text-teal-400"}`} />
            <h1 className="text-lg font-bold text-white">{title}</h1>
            <span className="rounded-full border border-slate-700 bg-slate-800/80 px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider text-slate-300">
              Consolidated Only · Not in 3K/5K
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-400">{subtitle}</p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {isGap && (
            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {[10, 5].map((w) => (
                <button
                  key={w}
                  type="button"
                  onClick={() => setWidthPts(w)}
                  className={`rounded px-2.5 py-1 font-bold ${
                    widthPts === w
                      ? "bg-rose-500/20 text-rose-200"
                      : "text-slate-400 hover:text-white"
                  }`}
                >
                  {w}w {w === 10 ? "(Default)" : "(Small)"}
                </button>
              ))}
            </div>
          )}
          <button
            type="button"
            onClick={() => void loadLive()}
            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 text-xs font-semibold text-slate-300 hover:text-white"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
          <Link
            href={simHref}
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 text-xs font-semibold text-slate-300 hover:text-white"
          >
            Simulated
          </Link>
          <Link
            href={histHref}
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 text-xs font-semibold text-slate-300 hover:text-white"
          >
            Historical 5Y
          </Link>
        </div>
      </div>

      {loading && !data && (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-slate-800 bg-[#0b111b] py-12 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-sky-400" />
          Loading live SPX snapshot...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-xs text-amber-200">
          Live feed notice: {error}. You can still inspect full 5-year OPRA results in{" "}
          <Link href={histHref} className="underline font-bold">
            Historical
          </Link>{" "}
          or replay any session in{" "}
          <Link href={simHref} className="underline font-bold">
            Simulated
          </Link>
          .
        </div>
      )}

      {data && (
        <>
          {/* Status Banner & Context Metrics */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Readiness</div>
              <div className="mt-1 text-sm font-bold text-white">{data.state_label}</div>
              <div className="font-mono-num text-[11px] text-slate-400">{data.time_cst}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">SPX Spot / VIX</div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-white">
                {data.spot.toLocaleString("en-US", { minimumFractionDigits: 2 })}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">VIX {data.vix.toFixed(2)}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">
                {isGap ? "Overnight Gap" : "Day Return"}
              </div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-sky-300">
                {isGap
                  ? data.gap_pct != null
                    ? `${data.gap_pct >= 0 ? "+" : ""}${data.gap_pct.toFixed(2)}%`
                    : "n/a"
                  : data.day_ret_pct != null
                  ? `${data.day_ret_pct >= 0 ? "+" : ""}${data.day_ret_pct.toFixed(2)}%`
                  : "n/a"}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                Prior Close {data.prior_close ? data.prior_close.toFixed(1) : "n/a"}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">
                {isGap ? "IB VWAP / Call Wall" : "200-DMA / Exp"}
              </div>
              <div className="mt-1 font-mono-num text-base font-bold text-white">
                {isGap
                  ? `${data.ib_vwap ? data.ib_vwap.toFixed(1) : "n/a"} / ${data.call_wall ? data.call_wall.toFixed(0) : "n/a"}`
                  : `${data.sma200 ? data.sma200.toFixed(1) : "n/a"}`}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                {isGap ? "08:30–09:29 IB Anchor" : `Next Exp: ${data.next_expiration || "n/a"}`}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="flex items-center justify-between text-[10px] font-semibold uppercase text-slate-400">
                <span>Rolling 8t Kill Switch</span>
                <button
                  type="button"
                  disabled={resettingKs}
                  onClick={() => void handleResetKs()}
                  className="inline-flex items-center gap-0.5 text-[10px] text-slate-400 hover:text-white"
                  title="Reset kill switch"
                >
                  <RotateCcw className="h-3 w-3" />
                  Reset
                </button>
              </div>
              <div
                className={`mt-1 text-sm font-bold ${
                  data.kill_switch.active ? "text-rose-400" : "text-emerald-400"
                }`}
              >
                {data.kill_switch.active ? "TRIPPED" : "OK (Advisory)"}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                {data.kill_switch.rolling_trades}/{data.kill_switch.window_size}t · $
                {data.kill_switch.rolling_natural_pnl.toLocaleString()}
              </div>
            </div>
          </div>

          {/* Causal Gate Checklist */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
            <div className="text-xs font-bold uppercase tracking-wider text-slate-200">
              Causal Entry Gates
            </div>
            <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2 lg:grid-cols-3">
              {data.gates.map((g) => (
                <div
                  key={g.key}
                  className={`rounded-lg border p-3 ${
                    g.passed
                      ? "border-emerald-500/35 bg-emerald-500/10"
                      : "border-slate-800 bg-[#070b11]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-bold text-white">{g.label}</span>
                    {g.passed ? (
                      <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                    ) : (
                      <XCircle className="h-4 w-4 text-slate-500" />
                    )}
                  </div>
                  <div className="mt-1 font-mono-num text-xs font-semibold text-slate-200">
                    {g.value}
                  </div>
                  <div className="mt-0.5 text-[10px] text-slate-400">Req: {g.requirement}</div>
                </div>
              ))}
            </div>
          </div>

          {/* Candidate Order Ticket */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-2">
            <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
              <AlertTriangle className="h-4 w-4 text-amber-400" />
              <span>Live Order Ticket Preview</span>
            </div>
            <p className="text-xs text-slate-400">{data.rationale}</p>
            {data.candidate ? (
              <div className="rounded-lg border border-emerald-500/35 bg-[#070b11] p-3 font-mono-num text-xs text-emerald-200">
                <div className="font-bold text-white">{data.candidate.order_ticket_text}</div>
                <div className="mt-1.5 flex flex-wrap gap-4 text-[11px] text-slate-300">
                  <span>Credit COB: ${data.candidate.credit_cob_usd.toFixed(0)}</span>
                  <span>Credit Nat: ${data.candidate.credit_nat_usd.toFixed(0)}</span>
                  <span>Max Risk (Nat): ${data.candidate.max_risk_nat_usd.toFixed(0)}</span>
                  <span>Short Δ: {data.candidate.short_delta.toFixed(3)}</span>
                </div>
              </div>
            ) : (
              <div className="rounded-lg border border-slate-800 bg-[#070b11] p-3 text-xs text-slate-500">
                No qualifying spread candidate in current snapshot.
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
