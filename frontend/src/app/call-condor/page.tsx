"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  FastForward,
  LineChart,
  RefreshCw,
  ShieldCheck,
  Target,
  XCircle,
} from "lucide-react";
import type {
  CallCondorLiveResponse,
  Last30mGateItem,
  Last30mReadinessState,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function badgeClass(state: Last30mReadinessState): string {
  switch (state) {
    case "ACTIONABLE":
      return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
    case "READY_BEFORE_WINDOW":
      return "border-sky-500/40 bg-sky-500/15 text-sky-300";
    case "POST_WINDOW":
      return "border-zinc-700 bg-zinc-800/70 text-zinc-400";
    default:
      return "border-amber-500/40 bg-amber-500/15 text-amber-300";
  }
}

function gateIcon(g: Last30mGateItem) {
  if (g.status === "PASS") return <CheckCircle2 className="h-4 w-4 text-emerald-400 shrink-0" />;
  if (g.status === "WAIT") return <Clock className="h-4 w-4 text-sky-400 shrink-0" />;
  return <XCircle className="h-4 w-4 text-rose-400 shrink-0" />;
}

export default function LiveCallCondorPage() {
  const [data, setData] = useState<CallCondorLiveResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const fetchLive = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetch(`${API_BASE}/api/call-condor/live?ticker=SPX`, { cache: "no-store" });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      setData(await res.json());
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to load Call Condor Pin live feed");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchLive();
    const id = setInterval(fetchLive, 15000);
    return () => clearInterval(id);
  }, [fetchLive]);

  return (
    <div className="min-h-screen bg-[#0a0c10] text-zinc-100 p-4 md:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800/80 pb-4">
        <div>
          <div className="flex items-center gap-2.5">
            <Target className="h-6 w-6 text-lime-400" />
            <h1 className="text-xl md:text-2xl font-bold tracking-tight">
              Call Condor Pin Desk · Live (C2 / C3 / C1)
            </h1>
            {data && (
              <span className={`text-xs font-semibold px-2.5 py-0.5 rounded-full border ${badgeClass(data.overall_readiness)}`}>
                {data.overall_readiness.replace(/_/g, " ")}
              </span>
            )}
          </div>
          <p className="text-xs md:text-sm text-zinc-400 mt-1">
            Options Level 3 Defined-Risk · Unified 4-Strike All-Call Condor: Buy (ATM−20)C / Sell (ATM−10)C / Sell (ATM+10)C / Buy (ATM+20)C · Hold to 15:00 CST Cash Settlement
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={fetchLive}
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
          <Link href="/simulated-call-condor" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <FastForward className="h-3.5 w-3.5 text-amber-400" />
            Simulated
          </Link>
          <Link href="/historical-call-condor" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <LineChart className="h-3.5 w-3.5 text-emerald-400" />
            Historical
          </Link>
        </div>
      </div>

      <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-3.5 text-xs text-zinc-300 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-4 w-4 text-lime-400 shrink-0" />
          <span>
            <strong className="text-lime-300">C1 · 14:30 Term-Spike Pin LIVE (5Y Blind OOS Verified):</strong> 102 trades ·{" "}
            <strong>88.2% WR</strong> · <strong>+$5,634 COB</strong> (+$3,848 Harsh) · <strong>PF 2.88</strong> ·{" "}
            <strong>t = +4.02</strong> · Max DD -$675 · 5/5 Green Years.{" "}
            <strong className="text-amber-300">C2 &amp; C3 Demoted to Paper / Shadow Only</strong> (failed 2022–2023 blind OOS).
          </span>
        </div>
        {data && <span className="text-zinc-500 font-mono">{data.session_date} · {data.time_cst}</span>}
      </div>

      {error && (
        <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 flex items-center gap-3 text-sm text-amber-200">
          <AlertTriangle className="h-5 w-5 text-amber-400 shrink-0" />
          <div>
            <div className="font-semibold">Live Feed Waiting</div>
            <div className="text-xs text-amber-300/90 mt-0.5">{error}</div>
          </div>
        </div>
      )}

      {data && (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">SPX Spot / VIX</div>
              <div className="text-lg font-bold font-mono mt-1">{data.spot.toFixed(2)}</div>
              <div className="text-xs text-zinc-400 font-mono">VIX {data.vix.toFixed(2)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">HV5 / HV20 (&lt;0.85)</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.hv5_hv20_ratio < 0.85 ? "text-emerald-400" : "text-zinc-200"}`}>
                {data.hv5_hv20_ratio.toFixed(2)}x
              </div>
              <div className="text-xs text-zinc-400 font-mono">HV5 {data.hv5.toFixed(1)} / HV20 {data.hv20.toFixed(1)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">25Δ Skew (&gt;+3.0v)</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.skew_25d > 3.0 ? "text-emerald-400" : "text-zinc-200"}`}>
                {data.skew_25d >= 0 ? "+" : ""}{data.skew_25d.toFixed(2)}v
              </div>
              <div className="text-xs text-zinc-400 font-mono">IV_25P − IV_25C</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">Smile Bfly (≤+0.5v)</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.smile_bfly <= 0.5 ? "text-emerald-400" : "text-zinc-200"}`}>
                {data.smile_bfly >= 0 ? "+" : ""}{data.smile_bfly.toFixed(2)}v
              </div>
              <div className="text-xs text-zinc-400 font-mono">Wing Curvature</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">Term Slope (&gt;+2.0v)</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.term_slope > 2.0 ? "text-emerald-400" : "text-zinc-200"}`}>
                {data.term_slope >= 0 ? "+" : ""}{data.term_slope.toFixed(2)}v
              </div>
              <div className="text-xs text-zinc-400 font-mono">0D {data.iv_atm.toFixed(1)} · 1D {data.iv_1dte.toFixed(1)}</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">Pre-30m (&lt;8pt)</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.pre30m_range_pts > 0 && data.pre30m_range_pts < 8.0 ? "text-emerald-400" : "text-zinc-200"}`}>
                {data.pre30m_range_pts.toFixed(1)} pts
              </div>
              <div className="text-xs text-zinc-400">14:00–14:30 CST</div>
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            {data.tranches.map((tr) => (
              <div
                key={tr.tranche}
                className={`rounded-xl border p-4 space-y-3 ${
                  tr.is_shadow_only
                    ? "border-amber-500/30 bg-zinc-900/40 opacity-80"
                    : "border-zinc-800 bg-zinc-900/70"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-sm font-bold text-zinc-100">{tr.tranche_label}</span>
                      {tr.is_shadow_only && (
                        <span className="text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded-full border border-amber-500/40 bg-amber-500/15 text-amber-300">
                          Paper / Shadow Only
                        </span>
                      )}
                    </div>
                    <div className="text-xs text-zinc-400 mt-0.5">{tr.headline}</div>
                  </div>
                  <span className={`text-[11px] font-semibold px-2 py-0.5 rounded-full border shrink-0 ${badgeClass(tr.readiness)}`}>
                    {tr.entry_time_cst}
                  </span>
                </div>

                <div className="space-y-1.5">
                  {tr.gates.map((g) => (
                    <div key={g.key} className="flex items-center justify-between gap-2 rounded-lg bg-zinc-950/70 px-3 py-2 border border-zinc-800/80 text-xs">
                      <div className="flex items-center gap-2 min-w-0">
                        {gateIcon(g)}
                        <span className="font-medium text-zinc-200 truncate">{g.label}</span>
                      </div>
                      <span className="font-mono text-zinc-300 shrink-0">{g.value}</span>
                    </div>
                  ))}
                </div>

                {tr.recommendation && (
                  <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 space-y-1">
                    <div className="text-[11px] font-semibold uppercase tracking-wider text-emerald-300">
                      Robinhood Order Ticket (Long Call Condor)
                    </div>
                    <div className="text-xs font-bold font-mono text-emerald-200">
                      {tr.recommendation.order_ticket_text}
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
