"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  CalendarRange,
  CheckCircle2,
  ClipboardCopy,
  Clock,
  FastForward,
  LineChart,
  RefreshCw,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import type { MiddayDiagonalLiveResponse } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const sign = v > 0 ? "+" : v < 0 ? "-" : "";
  return `${sign}$${Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function fmtGex(v: number): string {
  const abs = Math.abs(v);
  if (abs >= 1e9) return `${v >= 0 ? "+" : "-"}$${(abs / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${v >= 0 ? "+" : "-"}$${(abs / 1e6).toFixed(0)}M`;
  return `${v >= 0 ? "+" : "-"}$${abs.toFixed(0)}`;
}

export default function MiddayDiagonalLivePage() {
  const [data, setData] = useState<MiddayDiagonalLiveResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const loadLive = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/midday-diagonal/live?ticker=SPX`, {
        cache: "no-store",
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      const json: MiddayDiagonalLiveResponse = await res.json();
      setData(json);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load live Midday Diagonal desk");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadLive();
    const id = setInterval(() => void loadLive(), 5000);
    return () => clearInterval(id);
  }, [loadLive]);

  const copyTicket = (text: string) => {
    void navigator.clipboard.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  const readinessBannerCls =
    data?.readiness === "ACTIONABLE"
      ? "border-emerald-500/40 bg-emerald-950/30 text-emerald-200"
      : data?.readiness === "READY_BEFORE_WINDOW"
      ? "border-amber-500/40 bg-amber-950/30 text-amber-200"
      : "border-slate-700/70 bg-slate-900/70 text-slate-200";

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 p-4 md:p-6 space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="p-2.5 rounded-xl bg-orange-500/15 border border-orange-500/30 text-orange-300">
            <CalendarRange className="w-6 h-6" />
          </div>
          <div>
            <div className="flex items-center gap-2 flex-wrap">
              <h1 className="text-xl font-bold tracking-tight">Midday Diagonal (0DTE / 1DTE) — Live Desk</h1>
              <span className="px-2 py-0.5 text-xs font-semibold rounded-full bg-orange-500/15 border border-orange-500/40 text-orange-300">
                12:00 CST · SF-2b Live Only · PT-1b Shadow
              </span>
            </div>
            <p className="text-xs text-slate-400">
              SF-2b Put Diagonal in Pos GEX (&gt;+$200M, VIX&ge;15 · 5Y: 311t, 73.0% WR, +$21,232 Harsh, t=+3.21, DD -$2,284) &bull; PT-1b Neg-GEX Demoted to Paper/Shadow Only &bull; Exit 14:50 CST
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Link
            href="/simulated-midday-diagonal"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-700 hover:border-slate-500 text-xs font-medium"
          >
            <FastForward className="w-3.5 h-3.5 text-amber-400" />
            Simulated
          </Link>
          <Link
            href="/historical-midday-diagonal"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-700 hover:border-slate-500 text-xs font-medium"
          >
            <LineChart className="w-3.5 h-3.5 text-sky-400" />
            Historical
          </Link>
          <button
            onClick={() => void loadLive()}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs font-medium"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {/* $10k+ Capital & Spread-Margin Broker Warning Banner */}
      <div className="rounded-xl border border-amber-500/40 bg-amber-950/30 p-3.5 flex items-start gap-3">
        <ShieldAlert className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
        <div className="space-y-1 text-xs">
          <div className="font-bold text-amber-200">
            $10,000+ Capital &amp; Spread-Margin Broker Required — PT-1b (NEG_GEX) Demoted to Paper/Shadow Only
          </div>
          <p className="text-amber-100/85 leading-relaxed">
            5-year audit: Combined desk had <span className="font-mono font-semibold text-rose-300">98.98%</span> 1Y lockout on $3,000 (<span className="font-mono">Avg Risk $2,243</span> for SF-2b), and <span className="font-semibold text-amber-200">PT-1b failed 2022–2023 blind OOS (-$17,065 Harsh)</span>. Only <span className="font-semibold text-emerald-300">SF-2b Pos-GEX</span> survived (5/5 yrs, +$21,232 Harsh, DD -$2,284), but requires a spread-margin broker (Robinhood Level 3 flags short-0DTE / lower-strike 1DTE put diagonals with ~$731k naked buying power).
          </p>
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-amber-500/40 bg-amber-950/30 p-4 text-sm text-amber-200 flex items-center gap-2">
          <ShieldAlert className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {data && (
        <>
          {/* Readiness Banner */}
          <div className={`rounded-xl border p-4 ${readinessBannerCls}`}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="text-xs uppercase tracking-wider opacity-75 flex items-center gap-2">
                  <Clock className="w-3.5 h-3.5" />
                  <span>{data.session_date} · {data.time_cst} · {data.source}</span>
                  {data.short_expiration && data.long_expiration && (
                    <span className="px-2 py-0.5 rounded bg-slate-900/70 text-[11px]">
                      0DTE {data.short_expiration} / 1DTE {data.long_expiration}
                    </span>
                  )}
                </div>
                <div className="text-lg font-bold mt-1">{data.headline}</div>
                <div className="text-xs opacity-90 mt-0.5">{data.subheadline}</div>
              </div>
              <div className="text-right">
                <div className="text-xs opacity-75">Active Branch</div>
                <div className="text-sm font-semibold">
                  {data.active_regime === "SF_2B_POS_GEX"
                    ? "SF-2b Pos-GEX Put Diagonal"
                    : data.active_regime === "PT_1B_NEG_GEX"
                    ? "PT-1b Neg-GEX Trend Diagonal"
                    : "Neutral GEX Stand-Down"}
                </div>
              </div>
            </div>
          </div>

          {/* Telemetry Strip */}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
            {[
              { label: "SPX Spot", value: data.spot.toFixed(2), sub: `Open ${data.open_price.toFixed(2)}` },
              { label: "Session TWAP", value: data.twap.toFixed(2), sub: data.is_above_twap ? "Spot >= TWAP" : "Spot < TWAP" },
              { label: "0DTE Net GEX", value: fmtGex(data.net_gex), sub: data.is_pos_gex ? "POS GEX (SF-2b)" : data.is_neg_gex ? "NEG GEX (PT-1b)" : "NEUTRAL" },
              { label: "VIX / VIX1D", value: `${data.vix.toFixed(2)} / ${data.vix1d.toFixed(2)}`, sub: `ΔVIX_AM ${data.dvix_am >= 0 ? "+" : ""}${data.dvix_am.toFixed(2)}` },
              { label: "Dir Alignment", value: data.same_dir_as_open ? "ALIGNED" : "MIXED", sub: "TWAP vs Open" },
              { label: "1DTE Chain", value: data.has_1dte_chain ? "READY" : "MISSING", sub: data.long_expiration || "No 1DTE" },
            ].map((k) => (
              <div key={k.label} className="rounded-xl bg-slate-900/80 border border-slate-800 p-3">
                <div className="text-[11px] text-slate-400">{k.label}</div>
                <div className="text-base font-bold mt-0.5">{k.value}</div>
                <div className="text-[11px] text-slate-500 mt-0.5">{k.sub}</div>
              </div>
            ))}
          </div>

          {/* Gates + Order Ticket */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {/* Gate Checklist */}
            <div className="rounded-xl bg-slate-900/80 border border-slate-800 p-4 space-y-2.5">
              <h2 className="text-sm font-semibold text-slate-200">Guardrail Gate Checklist</h2>
              <div className="space-y-2">
                {data.gates.map((g) => (
                  <div
                    key={g.key}
                    className={`flex items-start gap-2.5 p-2.5 rounded-lg border text-xs ${
                      g.status === "PASS"
                        ? "border-emerald-500/30 bg-emerald-950/20 text-emerald-200"
                        : "border-rose-500/30 bg-rose-950/20 text-rose-200"
                    }`}
                  >
                    {g.status === "PASS" ? (
                      <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0 mt-0.5" />
                    ) : (
                      <XCircle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
                    )}
                    <div>
                      <div className="font-semibold">{g.label}</div>
                      <div className="text-[11px] opacity-80">{g.detail}</div>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            {/* Live Order Ticket / Triggered Alert */}
            <div className="rounded-xl bg-slate-900/80 border border-slate-800 p-4 space-y-3">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold text-slate-200">
                  {data.triggered_alert ? "Fired Session Alert" : "Live Diagonal Order Ticket"}
                </h2>
                {data.recommendation && (
                  <button
                    onClick={() => copyTicket(data.recommendation!.order_ticket_text)}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-slate-800 hover:bg-slate-700 text-xs text-slate-200"
                  >
                    <ClipboardCopy className="w-3.5 h-3.5" />
                    {copied ? "Copied!" : "Copy Ticket"}
                  </button>
                )}
              </div>

              {data.recommendation ? (
                <div className="space-y-3 text-xs">
                  <div className="p-3 rounded-lg bg-slate-950 border border-slate-800 font-mono text-orange-200 leading-relaxed">
                    {data.recommendation.order_ticket_text}
                  </div>
                  <div className="grid grid-cols-2 gap-2.5">
                    <div className="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800">
                      <div className="text-slate-400">Short 0DTE Leg</div>
                      <div className="font-semibold text-rose-300 mt-0.5">
                        Sell {data.recommendation.short_expiration} {data.recommendation.short_strike}{data.recommendation.option_type[0]}
                      </div>
                      <div className="text-[11px] text-slate-500">
                        Bid ${data.recommendation.short_bid.toFixed(2)} / Ask ${data.recommendation.short_ask.toFixed(2)} (&Delta; {data.recommendation.short_delta.toFixed(2)})
                      </div>
                    </div>
                    <div className="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800">
                      <div className="text-slate-400">Long 1DTE Leg</div>
                      <div className="font-semibold text-emerald-300 mt-0.5">
                        Buy {data.recommendation.long_expiration} {data.recommendation.long_strike}{data.recommendation.option_type[0]}
                      </div>
                      <div className="text-[11px] text-slate-500">
                        Bid ${data.recommendation.long_bid.toFixed(2)} / Ask ${data.recommendation.long_ask.toFixed(2)} (&Delta; {data.recommendation.long_delta.toFixed(2)})
                      </div>
                    </div>
                  </div>
                  <div className="grid grid-cols-3 gap-2">
                    <div className="p-2 rounded-lg bg-slate-950/70 border border-slate-800">
                      <div className="text-slate-400 text-[11px]">COB Limit Debit</div>
                      <div className="font-bold text-slate-100">${data.recommendation.debit_cob.toFixed(2)} (${(data.recommendation.debit_cob * 100).toFixed(0)})</div>
                    </div>
                    <div className="p-2 rounded-lg bg-slate-950/70 border border-slate-800">
                      <div className="text-slate-400 text-[11px]">TP Target (+{Math.round(data.recommendation.tp_pct * 100)}%)</div>
                      <div className="font-bold text-emerald-400">${data.recommendation.tp_target_value.toFixed(2)}</div>
                    </div>
                    <div className="p-2 rounded-lg bg-slate-950/70 border border-slate-800">
                      <div className="text-slate-400 text-[11px]">SL Stop (-{Math.round(data.recommendation.sl_pct * 100)}%)</div>
                      <div className="font-bold text-rose-400">${data.recommendation.sl_stop_value.toFixed(2)}</div>
                    </div>
                  </div>
                </div>
              ) : (
                <div className="text-xs text-slate-400 py-8 text-center">
                  No qualifying 0DTE/1DTE diagonal candidate for current Net GEX / quote state.
                </div>
              )}

              {data.triggered_alert && (
                <div className="p-3 rounded-lg border border-emerald-500/30 bg-emerald-950/20 text-xs space-y-1">
                  <div className="font-semibold text-emerald-300">
                    Triggered at {data.triggered_alert.triggered_time_cst} · Spot {data.triggered_alert.spot_at_trigger.toFixed(2)}
                  </div>
                  {data.triggered_alert.exit_reason && (
                    <div className="text-slate-200">
                      Closed ({data.triggered_alert.exit_reason}) at {data.triggered_alert.exit_time_cst} · COB P&amp;L{" "}
                      <span className={(data.triggered_alert.settled_cob_pnl || 0) >= 0 ? "text-emerald-400 font-bold" : "text-rose-400 font-bold"}>
                        {fmtUsd(data.triggered_alert.settled_cob_pnl)}
                      </span>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
