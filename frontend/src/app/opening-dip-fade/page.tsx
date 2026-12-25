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
  XCircle,
  Zap,
} from "lucide-react";
import type { OpeningDipFadeLiveResponse } from "@/types/market";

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

export default function OpeningDipFadeLivePage() {
  const [data, setData] = useState<OpeningDipFadeLiveResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [dipThr, setDipThr] = useState<number>(-0.20);
  const [widthPts, setWidthPts] = useState<number>(10);
  const [resettingKs, setResettingKs] = useState(false);

  const fetchLive = useCallback(async () => {
    try {
      const qs = new URLSearchParams({
        ticker: "SPX",
        dip_threshold_pct: String(dipThr),
        width_pts: String(widthPts),
      });
      const res = await fetch(`${API_BASE}/api/opening-dip-fade/live?${qs.toString()}`);
      if (!res.ok) {
        const txt = await res.text();
        setError(`Backend returned ${res.status}: ${txt.slice(0, 180)}`);
        setLoading(false);
        return;
      }
      const json = (await res.json()) as OpeningDipFadeLiveResponse;
      setData(json);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to fetch live Opening Dip Fade state");
    } finally {
      setLoading(false);
    }
  }, [dipThr, widthPts]);

  useEffect(() => {
    void fetchLive();
    const id = window.setInterval(() => void fetchLive(), 5000);
    return () => window.clearInterval(id);
  }, [fetchLive]);

  const handleResetKs = async () => {
    setResettingKs(true);
    try {
      await fetch(`${API_BASE}/api/opening-dip-fade/kill-switch/reset`, { method: "POST" });
      await fetchLive();
    } finally {
      setResettingKs(false);
    }
  };

  const stateBadgeClass = (state?: string) => {
    switch (state) {
      case "TRIGGERED":
      case "ARMED":
        return "bg-emerald-500/20 text-emerald-300 border-emerald-500/50";
      case "SCANNING":
        return "bg-sky-500/20 text-sky-300 border-sky-500/50";
      case "LOCKED_KILL_SWITCH":
        return "bg-rose-500/20 text-rose-300 border-rose-500/50";
      default:
        return "bg-slate-800/80 text-slate-300 border-slate-700";
    }
  };

  return (
    <div className="min-h-screen bg-[#070b11] text-slate-100 p-4 md:p-6 space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-4">
        <div>
          <div className="flex items-center gap-2.5">
            <Zap className="h-5 w-5 text-emerald-400" />
            <h1 className="text-xl font-bold tracking-tight">Opening GEX-Pin Dip Fade — Live Desk</h1>
            <span className="rounded-full bg-emerald-500/15 border border-emerald-500/40 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-300">
              08:34–08:45 CST · 0DTE Bull Put
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Inverted opening-30-min thesis: Sell 25Δ 0DTE Bull Put Credit Spread on opening dips under Positive Net GEX and hold to 15:00 CST cash settlement ($0 exit fee/spread).
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link
            href="/simulated-opening-dip-fade"
            className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-medium text-sky-300 hover:bg-sky-500/20"
          >
            <FastForward className="h-3.5 w-3.5" /> Simulated
          </Link>
          <Link
            href="/historical-opening-dip-fade"
            className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-300 hover:bg-amber-500/20"
          >
            <LineChart className="h-3.5 w-3.5" /> Historical
          </Link>
          <button
            onClick={() => void fetchLive()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
          >
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </button>
        </div>
      </div>

      {/* Config Bar */}
      <div className="flex flex-wrap items-center gap-4 rounded-xl border border-slate-800 bg-slate-900/60 px-4 py-3 text-xs">
        <div className="flex items-center gap-2">
          <span className="text-slate-400">Dip Tier:</span>
          {[
            { label: "Active (-0.15%)", val: -0.15 },
            { label: "Core (-0.20%)", val: -0.20 },
            { label: "Sniper (-0.25%)", val: -0.25 },
          ].map((opt) => (
            <button
              key={opt.val}
              onClick={() => setDipThr(opt.val)}
              className={`rounded-md px-2.5 py-1 font-medium border ${
                dipThr === opt.val
                  ? "bg-emerald-500/20 border-emerald-500/50 text-emerald-200"
                  : "bg-slate-900 border-slate-700 text-slate-400 hover:text-slate-200"
              }`}
            >
              {opt.label}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-2">
          <span className="text-slate-400">Wing Width:</span>
          {[10, 15].map((w) => (
            <button
              key={w}
              onClick={() => setWidthPts(w)}
              className={`rounded-md px-2.5 py-1 font-medium border ${
                widthPts === w
                  ? "bg-sky-500/20 border-sky-500/50 text-sky-200"
                  : "bg-slate-900 border-slate-700 text-slate-400 hover:text-slate-200"
              }`}
            >
              {w} pt
            </button>
          ))}
        </div>
        {data && (
          <div className="ml-auto flex items-center gap-3 font-mono-num text-slate-300">
            <span>{data.session_date}</span>
            <span>{data.time_cst}</span>
            <span className={`rounded-full border px-2.5 py-0.5 text-[11px] font-bold ${stateBadgeClass(data.state)}`}>
              {data.state_label}
            </span>
          </div>
        )}
      </div>

      {error && (
        <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-xs text-amber-200 flex items-center gap-2">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {loading && !data && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-8 text-center text-sm text-slate-400">
          Connecting to live SPX opening feed...
        </div>
      )}

      {data && (
        <>
          {/* Live Telemetry Strip */}
          <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
              <div className="text-[11px] text-slate-400">08:30 Open / Live Spot</div>
              <div className="mt-1 font-mono-num text-base font-bold text-slate-100">
                {data.open_spot.toLocaleString("en-US", { minimumFractionDigits: 2 })} →{" "}
                {data.spot.toLocaleString("en-US", { minimumFractionDigits: 2 })}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
              <div className="text-[11px] text-slate-400">Opening Dip vs Open</div>
              <div
                className={`mt-1 font-mono-num text-lg font-bold ${
                  data.ret_open_pct <= data.dip_threshold_pct ? "text-emerald-400" : "text-slate-200"
                }`}
              >
                {data.ret_open_pct >= 0 ? "+" : ""}
                {data.ret_open_pct.toFixed(2)}%
              </div>
              <div className="text-[10px] text-slate-500">Trigger: ≤ {data.dip_threshold_pct.toFixed(2)}%</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
              <div className="text-[11px] text-slate-400">Dealer Net GEX</div>
              <div className={`mt-1 font-mono-num text-lg font-bold ${data.net_gex > 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {fmtGex(data.net_gex)}
              </div>
              <div className="text-[10px] text-slate-500">{data.net_gex > 0 ? "Long-Gamma Pin Active" : "Neg GEX — Stand Down"}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
              <div className="text-[11px] text-slate-400">Live VIX</div>
              <div className="mt-1 font-mono-num text-lg font-bold text-slate-100">{data.vix.toFixed(2)}</div>
              <div className="text-[10px] text-slate-500">Window: 08:34–08:45 CST</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
              <div className="flex items-center justify-between text-[11px] text-slate-400">
                <span>Rolling 8-Trade KS</span>
                <button
                  onClick={() => void handleResetKs()}
                  disabled={resettingKs}
                  title="Reset Rolling Kill Switch"
                  className="text-slate-400 hover:text-slate-200"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                </button>
              </div>
              <div className={`mt-1 font-mono-num text-base font-bold ${data.kill_switch.active ? "text-rose-400" : "text-emerald-400"}`}>
                {data.kill_switch.active ? "HALTED" : "ACTIVE / OK"}
              </div>
              <div className="text-[10px] text-slate-500 font-mono-num">
                {data.kill_switch.rolling_trades}/{data.kill_switch.window_size} tr · {fmtUsd(data.kill_switch.rolling_natural_pnl)} · {data.kill_switch.rolling_wr_pct.toFixed(0)}% WR
              </div>
            </div>
          </div>

          {data.kill_switch.active && (
            <div className="rounded-xl border border-rose-500/50 bg-rose-500/10 p-4 flex items-center justify-between gap-3">
              <div className="flex items-center gap-2 text-xs text-rose-200">
                <ShieldAlert className="h-4 w-4 text-rose-400 shrink-0" />
                <span>
                  <strong>Kill Switch Tripped:</strong> {data.kill_switch.reason}
                </span>
              </div>
              <button
                onClick={() => void handleResetKs()}
                className="rounded-md border border-rose-500/50 bg-rose-500/20 px-3 py-1 text-xs font-semibold text-rose-200 hover:bg-rose-500/30"
              >
                Reset Kill Switch
              </button>
            </div>
          )}

          {/* Gate Checklist + Live Candidate Order Ticket */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-3">
              <h2 className="text-sm font-semibold text-slate-200">Causal Entry Gates (08:34–08:45 CST)</h2>
              <div className="space-y-2">
                {data.gates.map((g) => (
                  <div key={g.key} className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs">
                    <div className="flex items-center gap-2">
                      {g.passed ? (
                        <CheckCircle2 className="h-4 w-4 text-emerald-400 shrink-0" />
                      ) : (
                        <XCircle className="h-4 w-4 text-slate-500 shrink-0" />
                      )}
                      <div>
                        <div className="font-medium text-slate-200">{g.label}</div>
                        <div className="text-[10px] text-slate-500">{g.requirement}</div>
                      </div>
                    </div>
                    <span className={`font-mono-num font-semibold ${g.passed ? "text-emerald-300" : "text-slate-400"}`}>
                      {g.value}
                    </span>
                  </div>
                ))}
              </div>
              <p className="text-xs text-slate-400 pt-1">{data.rationale}</p>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-3">
              <h2 className="text-sm font-semibold text-slate-200">
                {data.triggered_today ? "Triggered Today — Active Bull Put Ticket" : "Live 0DTE Bull Put Preview (1 ct)"}
              </h2>
              {(data.triggered_today?.candidate || data.candidate) ? (() => {
                const c = data.triggered_today?.candidate ?? data.candidate!;
                return (
                  <div className="space-y-3">
                    <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 font-mono-num text-xs font-semibold text-emerald-200">
                      {c.order_ticket_text}
                    </div>
                    <div className="grid grid-cols-2 gap-2.5 text-xs">
                      <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
                        <div className="text-[10px] text-slate-400">Sell Short Put (~25Δ)</div>
                        <div className="mt-0.5 font-mono-num font-bold text-rose-300">
                          Sell 1 {c.short_strike}P ({c.short_delta.toFixed(2)}Δ)
                        </div>
                        <div className="text-[10px] text-slate-500 font-mono-num">
                          Bid ${c.short_bid.toFixed(2)} / Ask ${c.short_ask.toFixed(2)}
                        </div>
                      </div>
                      <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
                        <div className="text-[10px] text-slate-400">Buy Protective Wing ({c.width_pts}pt)</div>
                        <div className="mt-0.5 font-mono-num font-bold text-emerald-300">
                          Buy 1 {c.long_strike}P
                        </div>
                        <div className="text-[10px] text-slate-500 font-mono-num">
                          Bid ${c.long_bid.toFixed(2)} / Ask ${c.long_ask.toFixed(2)}
                        </div>
                      </div>
                      <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
                        <div className="text-[10px] text-slate-400">Est. Credit (COB / Strict Nat)</div>
                        <div className="mt-0.5 font-mono-num font-bold text-emerald-300">
                          ${c.credit_cob_usd.toFixed(0)} COB / ${c.credit_nat_usd.toFixed(0)} Nat
                        </div>
                      </div>
                      <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
                        <div className="text-[10px] text-slate-400">Max Risk (100% Defined)</div>
                        <div className="mt-0.5 font-mono-num font-bold text-amber-300">
                          ${c.max_risk_nat_usd.toFixed(0)} / ct
                        </div>
                      </div>
                    </div>
                    <div className="text-[11px] text-slate-400">
                      Exit Plan: Hold to <strong>15:00 CST Cash Settlement ($0 exit spread & $0 exit fee)</strong>. Entry fee: $2.60/ct.
                    </div>
                  </div>
                );
              })() : (
                <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-6 text-center text-xs text-slate-500">
                  No valid 0DTE 25Δ Put Credit Spread quote available right now.
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
