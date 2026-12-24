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
  XCircle,
  Zap,
} from "lucide-react";
import type {
  Last30mGateItem,
  Last30mReadinessState,
  NonMeStrangleLiveResponse,
  NonMeStranglePreset,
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

export default function LiveNonMeStranglePage() {
  const [preset, setPreset] = useState<NonMeStranglePreset>("RETAIL_CAP");
  const [data, setData] = useState<NonMeStrangleLiveResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [rearming, setRearming] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const handleRearm = useCallback(
    async (tranche: "ALL" | "E1_0900_PW_BREAK" | "E2_1430_TERM_DISC") => {
      setRearming(tranche);
      try {
        const res = await fetch(`${API_BASE}/api/non-me-strangle/kill-switch/rearm`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ preset, tranche }),
        });
        if (res.ok) {
          const ks = await res.json();
          setData((prev) => (prev ? { ...prev, kill_switch: ks } : prev));
        }
      } finally {
        setRearming(null);
      }
    },
    [preset]
  );

  const fetchLive = useCallback(async (p: NonMeStranglePreset) => {
    setLoading(true);
    try {
      const res = await fetch(`${API_BASE}/api/non-me-strangle/live?ticker=SPX&preset=${p}`, {
        cache: "no-store",
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      const json: NonMeStrangleLiveResponse = await res.json();
      setData(json);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to load Non-ME Long Strangle live feed");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchLive(preset);
    const id = setInterval(() => fetchLive(preset), 15000);
    return () => clearInterval(id);
  }, [fetchLive, preset]);

  return (
    <div className="min-h-screen bg-[#0a0c10] text-zinc-100 p-4 md:p-6 space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800/80 pb-4">
        <div>
          <div className="flex items-center gap-2.5">
            <Zap className="h-6 w-6 text-fuchsia-400" />
            <h1 className="text-xl md:text-2xl font-bold tracking-tight">
              Long Strangles (Non-ME) · Live Sniper Desk
            </h1>
            {data && (
              <span
                className={`text-xs font-semibold px-2.5 py-0.5 rounded-full border ${badgeClass(
                  data.overall_readiness
                )}`}
              >
                {data.overall_readiness.replace(/_/g, " ")}
              </span>
            )}
          </div>
          <p className="text-xs md:text-sm text-zinc-400 mt-1">
            Options Level 3 Defined-Risk · Strictly Non-Month-End (Zero overlap with Month-End Long Strangles) ·
            E1 09:00 Put-Wall Breakdown (TP100 + BE50) &amp; E2 14:30 Term-Discount Close (15:00 Cash Settle)
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Preset Toggle */}
          <div className="flex items-center rounded-lg border border-zinc-700 bg-zinc-900 p-0.5">
            <button
              onClick={() => setPreset("RETAIL_CAP")}
              className={`px-3 py-1.5 text-xs font-semibold rounded-md transition ${
                preset === "RETAIL_CAP"
                  ? "bg-fuchsia-600 text-white"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              Sniper Retail-Cap (≤$1,200)
            </button>
            <button
              onClick={() => setPreset("APEX")}
              className={`px-3 py-1.5 text-xs font-semibold rounded-md transition ${
                preset === "APEX"
                  ? "bg-amber-600 text-white"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              Sniper Apex (75% WR)
            </button>
          </div>

          <button
            onClick={() => fetchLive(preset)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
          <Link
            href="/simulated-non-me-strangles"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800"
          >
            <FastForward className="h-3.5 w-3.5 text-amber-400" />
            Simulated
          </Link>
          <Link
            href="/historical-non-me-strangles"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800"
          >
            <LineChart className="h-3.5 w-3.5 text-emerald-400" />
            Historical
          </Link>
        </div>
      </div>

      {/* Preset Spec Strip */}
      <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-3.5 text-xs text-zinc-300 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-4 w-4 text-fuchsia-400 shrink-0" />
          {preset === "RETAIL_CAP" ? (
            <span>
              <strong className="text-fuchsia-300">Sniper Retail-Cap:</strong> E1 Delta-Steps 20Δ→15Δ→10Δ with strict{" "}
              <strong>≤ $1,200 hard debit cap</strong> · E2 uses <strong>30Δ Long Strangle</strong> (Avg $521, Max $1,010) ·
              3Y Verified: <strong>69.0% WR · +$30,020 Nat (+60.4% ROI) · PF 4.21 · DD -$1,965 · 87% Green Months</strong>.
            </span>
          ) : (
            <span>
              <strong className="text-amber-300">Sniper Apex:</strong> E1 Delta-Steps 20Δ→15Δ→10Δ (uncapped on rare panic days) ·
              E2 uses <strong>ATM Straddle</strong> (Avg $1,098) · 3Y Verified:{" "}
              <strong>75.3% WR · +$38,008 Nat (+52.4% ROI) · PF 4.88 · DD -$1,965 · 90% Green Months</strong>.
            </span>
          )}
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
          {/* Live Telemetry Cards */}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">SPX Spot / Open</div>
              <div className="text-lg font-bold font-mono mt-1">{data.spot.toFixed(2)}</div>
              <div className={`text-xs font-mono ${data.spot < data.open_price ? "text-rose-400" : "text-emerald-400"}`}>
                {data.spot - data.open_price >= 0 ? "+" : ""}
                {(data.spot - data.open_price).toFixed(1)} vs {data.open_price.toFixed(1)}
              </div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">HV5 / HV20 Ratio</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.hv5_hv20_ratio > 1.25 ? "text-emerald-400" : "text-zinc-200"}`}>
                {data.hv5_hv20_ratio.toFixed(2)}x
              </div>
              <div className="text-xs text-zinc-400 font-mono">
                HV5 {data.hv5.toFixed(1)} / HV20 {data.hv20.toFixed(1)}
              </div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">0DTE Put Wall</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.spot < data.put_wall ? "text-emerald-400" : "text-zinc-200"}`}>
                {data.put_wall.toFixed(0)}
              </div>
              <div className="text-xs text-zinc-400 font-mono">
                {data.spot < data.put_wall ? "BELOW PUT WALL" : `+${(data.spot - data.put_wall).toFixed(1)} above PW`}
              </div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">Term Slope (0D−1D)</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.term_slope < -2.0 ? "text-emerald-400" : "text-zinc-200"}`}>
                {data.term_slope >= 0 ? "+" : ""}
                {data.term_slope.toFixed(2)}v
              </div>
              <div className="text-xs text-zinc-400 font-mono">
                0D {data.iv_atm.toFixed(1)}% · 1D {data.iv_1dte.toFixed(1)}%
              </div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">Pre-30m Range</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.pre30m_range_pts >= 8.0 ? "text-emerald-400" : "text-zinc-200"}`}>
                {data.pre30m_range_pts.toFixed(1)} pts
              </div>
              <div className="text-xs text-zinc-400">14:00–14:30 CST (≥8pt)</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">VIX / Session</div>
              <div className="text-lg font-bold font-mono mt-1">{data.vix.toFixed(2)}</div>
              <div className="text-xs text-zinc-400">
                {data.is_month_end ? "MONTH-END (SKIP)" : data.is_fomc ? "FOMC (E2 SKIP)" : "Clean Non-ME Day"}
              </div>
            </div>
          </div>

          {/* Live Edge-Decay Kill Switch (Rolling 10-Trade Window) */}
          {data.kill_switch && (
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <ShieldCheck
                    className={`h-4 w-4 ${
                      data.kill_switch.overall_status === "ARMED" ? "text-emerald-400" : "text-rose-400"
                    }`}
                  />
                  <span className="text-sm font-bold text-zinc-100">
                    Edge-Decay Kill Switch · Rolling {data.kill_switch.window_size}-Trade Window ({preset})
                  </span>
                  <span
                    className={`text-[11px] font-semibold px-2 py-0.5 rounded-full border ${
                      data.kill_switch.overall_status === "ARMED"
                        ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                        : "border-rose-500/40 bg-rose-500/15 text-rose-300"
                    }`}
                  >
                    {data.kill_switch.overall_status.replace(/_/g, " ")}
                  </span>
                </div>
                {data.kill_switch.overall_status !== "ARMED" && (
                  <button
                    onClick={() => handleRearm("ALL")}
                    disabled={rearming !== null}
                    className="rounded-lg border border-rose-500/40 bg-rose-500/15 hover:bg-rose-500/25 px-3 py-1 text-xs font-semibold text-rose-200 disabled:opacity-50"
                  >
                    {rearming === "ALL" ? "Re-Arming..." : "Re-Arm All Tranches"}
                  </button>
                )}
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {data.kill_switch.tranches.map((kt) => {
                  const tripped = kt.status === "STAND_DOWN";
                  return (
                    <div
                      key={kt.tranche}
                      className={`rounded-lg border p-3 flex flex-wrap items-center justify-between gap-2 ${
                        tripped
                          ? "border-rose-500/40 bg-rose-500/10"
                          : "border-zinc-800 bg-zinc-950/70"
                      }`}
                    >
                      <div className="space-y-0.5">
                        <div className="flex items-center gap-2">
                          <span className="text-xs font-bold text-zinc-100">{kt.tranche_label}</span>
                          <span
                            className={`text-[10px] font-semibold px-2 py-0.5 rounded-full border ${
                              tripped
                                ? "border-rose-500/40 bg-rose-500/20 text-rose-300"
                                : "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                            }`}
                          >
                            {kt.status.replace(/_/g, " ")}
                          </span>
                        </div>
                        <div className="text-xs font-mono text-zinc-300">
                          Window: {kt.trades_in_window}/{kt.window_size}t · PnL{" "}
                          <span className={kt.rolling_nat_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}>
                            {kt.rolling_nat_pnl >= 0 ? "+" : "-"}$
                            {Math.abs(kt.rolling_nat_pnl).toLocaleString(undefined, { maximumFractionDigits: 0 })}
                          </span>{" "}
                          · WR {kt.rolling_win_rate_pct.toFixed(0)}%
                        </div>
                        <div className="text-[11px] text-zinc-500">
                          Trips if PnL &lt; {kt.min_pnl_threshold_usd < 0 ? `-$${Math.abs(kt.min_pnl_threshold_usd).toLocaleString()}` : "$0"} OR WR &lt; {kt.min_wr_threshold_pct.toFixed(0)}% (min {kt.min_trades_to_trip}t)
                          {kt.tripped_reason ? ` · ${kt.tripped_reason}` : ""}
                        </div>
                      </div>
                      {tripped && (
                        <button
                          onClick={() => handleRearm(kt.tranche)}
                          disabled={rearming !== null}
                          className="rounded-md border border-rose-500/40 bg-rose-500/20 hover:bg-rose-500/30 px-2.5 py-1 text-[11px] font-semibold text-rose-200 disabled:opacity-50"
                        >
                          {rearming === kt.tranche ? "Re-Arming..." : "Re-Arm"}
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* 2 Tranche Readiness Cards */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {data.tranches.map((tr) => (
              <div
                key={tr.tranche}
                className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-3"
              >
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="text-sm font-bold text-zinc-100">{tr.tranche_label}</div>
                    <div className="text-xs text-zinc-400 mt-0.5">{tr.headline}</div>
                  </div>
                  <span
                    className={`text-[11px] font-semibold px-2 py-0.5 rounded-full border shrink-0 ${badgeClass(
                      tr.readiness
                    )}`}
                  >
                    {tr.entry_time_cst} · {tr.readiness.replace(/_/g, " ")}
                  </span>
                </div>

                {/* Gates */}
                <div className="space-y-1.5">
                  {tr.gates.map((g) => (
                    <div
                      key={g.key}
                      className="flex items-center justify-between gap-2 rounded-lg bg-zinc-950/70 px-3 py-2 border border-zinc-800/80 text-xs"
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        {gateIcon(g)}
                        <div className="truncate">
                          <span className="font-medium text-zinc-200">{g.label}</span>
                          <span className="text-zinc-500 ml-2 hidden sm:inline">{g.detail}</span>
                        </div>
                      </div>
                      <span className="font-mono text-zinc-300 shrink-0">{g.value}</span>
                    </div>
                  ))}
                </div>

                {/* Actionable Recommendation Ticket */}
                {tr.recommendation && (
                  <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 space-y-1">
                    <div className="text-[11px] font-semibold uppercase tracking-wider text-emerald-300">
                      Robinhood Order Ticket ({tr.recommendation.structure_label})
                    </div>
                    <div className="text-sm font-bold font-mono text-emerald-200">
                      {tr.recommendation.order_ticket_text}
                    </div>
                    <div className="text-xs text-emerald-300/80 font-mono">
                      Put Ask ${tr.recommendation.put_ask.toFixed(2)} · Call Ask ${tr.recommendation.call_ask.toFixed(2)} ·
                      COB Limit ${tr.recommendation.debit_cob_usd.toFixed(0)} · Spread {tr.recommendation.spread_pct.toFixed(1)}%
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
