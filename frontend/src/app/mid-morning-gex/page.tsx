"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  CheckCircle2,
  FastForward,
  LineChart,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  Target,
  XCircle,
} from "lucide-react";
import type { MidMorningGexLiveResponse, MidMorningTrancheLiveView } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtGex(v: number): string {
  const abs = Math.abs(v);
  if (abs >= 1e9) return `${v >= 0 ? "+" : "-"}$${(abs / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${v >= 0 ? "+" : "-"}$${(abs / 1e6).toFixed(0)}M`;
  return `${v >= 0 ? "+" : "-"}$${abs.toFixed(0)}`;
}

function fmtUsd(v: number): string {
  const abs = Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 0 });
  return `${v >= 0 ? "+" : "-"}$${abs}`;
}

export default function MidMorningGexLivePage() {
  const [data, setData] = useState<MidMorningGexLiveResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [m1Delta, setM1Delta] = useState<number>(0.25);
  const [resettingTarget, setResettingTarget] = useState<string | null>(null);

  const fetchLive = useCallback(async () => {
    try {
      const qs = new URLSearchParams({
        ticker: "SPX",
        m1_target_delta: String(m1Delta),
      });
      const res = await fetch(`${API_BASE}/api/mid-morning-gex/live?${qs.toString()}`);
      if (!res.ok) {
        const txt = await res.text();
        setError(`Backend returned ${res.status}: ${txt.slice(0, 180)}`);
        setLoading(false);
        return;
      }
      setData((await res.json()) as MidMorningGexLiveResponse);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to reach backend");
    } finally {
      setLoading(false);
    }
  }, [m1Delta]);

  useEffect(() => {
    fetchLive();
    const id = setInterval(fetchLive, 4000);
    return () => clearInterval(id);
  }, [fetchLive]);

  const handleResetKs = async (target: "ALL" | "M1_1000_BCS" | "M2_1030_BPS") => {
    setResettingTarget(target);
    try {
      await fetch(`${API_BASE}/api/mid-morning-gex/kill-switch/reset?target=${target}`, {
        method: "POST",
      });
      await fetchLive();
    } finally {
      setResettingTarget(null);
    }
  };

  const stateBadgeClass = (state: string) => {
    switch (state) {
      case "TRIGGERED":
        return "bg-emerald-500/20 text-emerald-300 border-emerald-500/40";
      case "ARMED":
        return "bg-cyan-500/20 text-cyan-300 border-cyan-500/40";
      case "SCANNING":
        return "bg-amber-500/20 text-amber-300 border-amber-500/40";
      case "LOCKED_KILL_SWITCH":
        return "bg-rose-500/20 text-rose-300 border-rose-500/40";
      default:
        return "bg-zinc-800 text-zinc-300 border-zinc-700";
    }
  };

  const renderTrancheCard = (tv: MidMorningTrancheLiveView) => {
    const isBear = tv.tranche === "M1_1000_BCS";
    const accent = isBear ? "text-rose-300" : "text-emerald-300";
    const ks = tv.kill_switch;
    return (
      <div key={tv.tranche} className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4 space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <div className="flex items-center gap-2">
              <span className={`text-sm font-bold ${accent}`}>{tv.label}</span>
              <span className="rounded border border-zinc-700 bg-zinc-800 px-1.5 py-0.5 text-[10px] font-mono text-zinc-300">
                {tv.window_label}
              </span>
            </div>
            <p className="mt-1 text-xs text-zinc-400">{tv.rationale}</p>
          </div>
          <span className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${stateBadgeClass(tv.state)}`}>
            {tv.state_label}
          </span>
        </div>

        {/* Causal Gates */}
        <div className="space-y-1.5">
          {tv.gates.map((g) => (
            <div
              key={g.key}
              className="flex items-center justify-between rounded-lg border border-zinc-800/80 bg-zinc-950/60 px-3 py-2 text-xs"
            >
              <div className="flex items-center gap-2">
                {g.passed ? (
                  <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400 shrink-0" />
                ) : (
                  <XCircle className="h-3.5 w-3.5 text-zinc-500 shrink-0" />
                )}
                <span className="font-medium text-zinc-200">{g.label}</span>
              </div>
              <div className="text-right font-mono">
                <span className={g.passed ? "text-emerald-300" : "text-zinc-400"}>{g.value}</span>
                <span className="ml-2 text-[10px] text-zinc-500">({g.requirement})</span>
              </div>
            </div>
          ))}
        </div>

        {/* Triggered / Preview Order Ticket */}
        {tv.triggered_today ? (
          <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/20 p-3 space-y-2">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-emerald-300">
                FIRED @ {tv.triggered_today.triggered_time_cst}
              </span>
              {tv.triggered_today.settled_cob_pnl != null ? (
                <span className="font-mono font-semibold text-emerald-300">
                  Settled COB {fmtUsd(tv.triggered_today.settled_cob_pnl)} / Nat {fmtUsd(tv.triggered_today.settled_nat_pnl ?? 0)}
                </span>
              ) : (
                <span className="text-zinc-400">Hold to 15:00 CST Cash Settle ($0 exit fee)</span>
              )}
            </div>
            <div className="rounded bg-zinc-950/80 px-2.5 py-2 font-mono text-xs text-zinc-100">
              {tv.triggered_today.candidate.order_ticket_text}
            </div>
            <div className="grid grid-cols-3 gap-2 text-[11px] font-mono text-zinc-300">
              <div>COB Credit: ${tv.triggered_today.candidate.credit_cob.toFixed(2)}</div>
              <div>Nat Credit: ${tv.triggered_today.candidate.credit_nat.toFixed(2)}</div>
              <div>Max Risk: ${tv.triggered_today.candidate.max_risk_nat_usd.toFixed(0)}</div>
            </div>
          </div>
        ) : tv.candidate ? (
          <div className="rounded-lg border border-cyan-500/30 bg-cyan-950/15 p-3 space-y-2">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-cyan-300">Live 10pt Credit Spread Preview</span>
              <span className="font-mono text-zinc-400">
                Short Δ {(Math.abs(tv.candidate.short_delta) * 100).toFixed(0)}Δ
              </span>
            </div>
            <div className="rounded bg-zinc-950/80 px-2.5 py-2 font-mono text-xs text-zinc-100">
              {tv.candidate.order_ticket_text}
            </div>
            <div className="grid grid-cols-3 gap-2 text-[11px] font-mono text-zinc-300">
              <div>COB: ${tv.candidate.credit_cob.toFixed(2)} (${tv.candidate.credit_cob_usd.toFixed(0)})</div>
              <div>Nat: ${tv.candidate.credit_nat.toFixed(2)} (${tv.candidate.credit_nat_usd.toFixed(0)})</div>
              <div>Risk: ${tv.candidate.max_risk_nat_usd.toFixed(0)}</div>
            </div>
          </div>
        ) : (
          <div className="rounded-lg border border-zinc-800/70 bg-zinc-950/40 px-3 py-2.5 text-xs text-zinc-500">
            No live spread candidate constructed yet for this tranche.
          </div>
        )}

        {/* Per-Tranche Kill Switch Footer */}
        <div
          className={`flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-xs ${
            ks.active
              ? "border-rose-500/40 bg-rose-950/30 text-rose-200"
              : "border-zinc-800 bg-zinc-950/50 text-zinc-400"
          }`}
        >
          <div className="flex items-center gap-2">
            <ShieldAlert className={`h-3.5 w-3.5 ${ks.active ? "text-rose-400" : "text-emerald-400"}`} />
            <span>
              KS ({ks.rolling_trades}/{ks.window_size}t):{" "}
              <strong className="font-mono text-zinc-200">{fmtUsd(ks.rolling_natural_pnl)}</strong> ·{" "}
              <strong className="font-mono text-zinc-200">{ks.rolling_wr_pct.toFixed(0)}% WR</strong>
              {ks.active && ks.reason ? ` — ${ks.reason}` : " (Floor -$1,200 or <65% WR)"}
            </span>
          </div>
          {ks.active && (
            <button
              onClick={() => handleResetKs(tv.tranche)}
              disabled={resettingTarget !== null}
              className="inline-flex items-center gap-1 rounded border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 text-[11px] font-medium text-rose-200 hover:bg-rose-500/25"
            >
              <RotateCcw className="h-3 w-3" /> Reset {isBear ? "M1" : "M2"}
            </button>
          )}
        </div>
      </div>
    );
  };

  return (
    <div className="mx-auto max-w-6xl space-y-5 p-4 md:p-6">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-4 rounded-xl border border-zinc-800 bg-zinc-900/70 p-4">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <Target className="h-5 w-5 text-cyan-400" />
            <h1 className="text-lg font-bold text-zinc-100">Mid-Morning GEX Desk</h1>
            <span className="rounded-full border border-amber-500/40 bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-amber-300">
              INCUBATION · NOT IN 3K CORE
            </span>
            {data && (
              <span className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${stateBadgeClass(data.overall_state)}`}>
                {data.overall_state.replace("_", " ")}
              </span>
            )}
          </div>
          <p className="text-xs text-zinc-400">
            Two uncorrelated mid-morning cash-settled 10pt credit spreads (r = -0.019):{" "}
            <strong className="text-rose-300">M1 10:00 CST Pos-GEX Bear Call</strong> (SPX &le; Open -0.20%) &amp;{" "}
            <strong className="text-emerald-300">M2 10:30 CST Euro-Close Bull Put</strong> (Pos-GEX &amp; 3-day VIX &Delta; &le; -2.0).
            Strictly causal &amp; held to 15:00 CST settlement ($0 exit fee).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-lg border border-zinc-700 bg-zinc-950 p-0.5 text-xs">
            <button
              onClick={() => setM1Delta(0.25)}
              className={`rounded-md px-2.5 py-1 font-medium ${
                m1Delta === 0.25 ? "bg-cyan-500/20 text-cyan-300" : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              M1 Core (25Δ)
            </button>
            <button
              onClick={() => setM1Delta(0.18)}
              className={`rounded-md px-2.5 py-1 font-medium ${
                m1Delta === 0.18 ? "bg-cyan-500/20 text-cyan-300" : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              M1 Safe (18Δ)
            </button>
          </div>
          <Link
            href="/simulated-mid-morning-gex"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800/80 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
          >
            <FastForward className="h-3.5 w-3.5" /> Simulate
          </Link>
          <Link
            href="/historical-mid-morning-gex"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800/80 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
          >
            <LineChart className="h-3.5 w-3.5" /> 5Y History
          </Link>
          <button
            onClick={fetchLive}
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800/80 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} /> Refresh
          </button>
        </div>
      </div>

      {/* Incubation Notice Banner */}
      <div className="flex items-start gap-2.5 rounded-lg border border-amber-500/30 bg-amber-950/20 px-3.5 py-2.5 text-xs text-amber-200">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
        <div>
          <strong>Live Incubation Discipline:</strong> This desk runs live in Consolidated Alerts with independent
          per-tranche rolling 8-trade kill switches (&lt; -$1,200 Natural or &lt; 65% WR). Your audited{" "}
          <Link href="/3k-challenge" className="underline hover:text-amber-100">
            3K Challenge Rank #1–#5
          </Link>{" "}
          remains frozen and untouched until forward incubation confirms real fill parity.
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-4 py-3 text-xs text-rose-200">
          {error}
        </div>
      )}

      {/* Telemetry Strip */}
      {data && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Time (CST)</div>
            <div className="mt-0.5 font-mono text-sm font-semibold text-zinc-100">{data.time_cst}</div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">SPX Spot / Open</div>
            <div className="mt-0.5 font-mono text-sm font-semibold text-zinc-100">
              {data.spot.toFixed(2)} <span className="text-xs text-zinc-500">/ {data.open_spot.toFixed(2)}</span>
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Ret vs 08:30 Open</div>
            <div
              className={`mt-0.5 font-mono text-sm font-semibold ${
                data.ret_open_pct <= data.m1_dip_threshold_pct ? "text-rose-300" : "text-zinc-200"
              }`}
            >
              {data.ret_open_pct >= 0 ? "+" : ""}
              {data.ret_open_pct.toFixed(2)}%
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">3-Day VIX Close Δ</div>
            <div
              className={`mt-0.5 font-mono text-sm font-semibold ${
                data.dvix_3d != null && data.dvix_3d <= data.m2_dvix3d_threshold
                  ? "text-emerald-300"
                  : "text-zinc-200"
              }`}
            >
              {data.dvix_3d != null ? `${data.dvix_3d >= 0 ? "+" : ""}${data.dvix_3d.toFixed(2)}` : "n/a"}
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">0DTE Net GEX</div>
            <div className={`mt-0.5 font-mono text-sm font-semibold ${data.net_gex > 0 ? "text-emerald-300" : "text-rose-300"}`}>
              {fmtGex(data.net_gex)}
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">VIX</div>
            <div className="mt-0.5 font-mono text-sm font-semibold text-zinc-100">{data.vix.toFixed(2)}</div>
          </div>
        </div>
      )}

      {/* Two Independent Tranche Cards */}
      {data && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {data.tranches.map(renderTrancheCard)}
        </div>
      )}
    </div>
  );
}
