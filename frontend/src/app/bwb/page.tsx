"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  CheckCircle2,
  ClipboardCopy,
  Clock,
  FastForward,
  Flame,
  LineChart,
  RefreshCw,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import type { BwbLiveResponse } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const sign = v > 0 ? "+" : v < 0 ? "-" : "";
  return `${sign}$${Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export default function BwbLivePage() {
  const [data, setData] = useState<BwbLiveResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const loadLive = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/bwb/live?ticker=SPX`, { cache: "no-store" });
      if (!res.ok) {
        const b = await res.json().catch(() => ({}));
        throw new Error(b.detail || `HTTP ${res.status}`);
      }
      const json: BwbLiveResponse = await res.json();
      setData(json);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load BWB Desk");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadLive();
    const id = setInterval(() => void loadLive(), 5000);
    return () => clearInterval(id);
  }, [loadLive]);

  const copyTicket = (id: string, text: string) => {
    void navigator.clipboard.writeText(text);
    setCopiedId(id);
    setTimeout(() => setCopiedId(null), 1600);
  };

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 p-4 md:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="p-2.5 rounded-xl bg-rose-500/15 border border-rose-500/30 text-rose-300">
            <Flame className="w-6 h-6" />
          </div>
          <div>
            <div className="flex items-center gap-2 flex-wrap">
              <h1 className="text-xl font-bold tracking-tight">Broken-Wing Fly (BWB) — Live Desk</h1>
              <span className="px-2 py-0.5 text-xs font-semibold rounded-full bg-rose-500/15 border border-rose-500/40 text-rose-300">
                B3 Live Only · B1/B2 Shadow · Level 3 · Cash-Settled
              </span>
            </div>
            <p className="text-xs text-slate-400">
              B3 13:00 Call BWB Live (5Y: 116t &bull; 57.8% WR &bull; +$14,441 COB / +$10,422 Harsh &bull; PF 2.13 &bull; t = +2.86 &bull; DD -$2,040) &bull; B1 &amp; B2 Demoted to Paper/Shadow Only
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/simulated-bwb" className="px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-700 hover:border-slate-500 text-xs flex items-center gap-1.5">
            <FastForward className="w-3.5 h-3.5 text-amber-400" /> Simulated
          </Link>
          <Link href="/historical-bwb" className="px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-700 hover:border-slate-500 text-xs flex items-center gap-1.5">
            <LineChart className="w-3.5 h-3.5 text-sky-400" /> Historical
          </Link>
          <button onClick={() => void loadLive()} className="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs flex items-center gap-1.5">
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} /> Refresh
          </button>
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
          {/* Overall Banner */}
          <div className={`rounded-xl border p-4 ${
            data.overall_readiness === "ACTIONABLE"
              ? "border-emerald-500/40 bg-emerald-950/25 text-emerald-200"
              : data.overall_readiness === "READY_BEFORE_WINDOW"
              ? "border-amber-500/40 bg-amber-950/25 text-amber-200"
              : "border-slate-800 bg-slate-900/70 text-slate-200"
          }`}>
            <div className="text-xs opacity-80 flex items-center gap-2">
              <Clock className="w-3.5 h-3.5" />
              <span>{data.session_date} · {data.time_cst} · {data.source}</span>
            </div>
            <div className="text-lg font-bold mt-1">{data.headline}</div>
          </div>

          {/* 5-Factor Volatility Telemetry */}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
            {[
              { label: "SPX Spot / Open", value: data.spot.toFixed(2), sub: `Open ${data.open_price.toFixed(2)} (${data.spot >= data.open_price ? "+" : ""}${(data.spot - data.open_price).toFixed(1)})` },
              { label: "VIX / ΔVIX_AM", value: data.vix.toFixed(2), sub: `ΔVIX ${data.dvix_am >= 0 ? "+" : ""}${data.dvix_am.toFixed(2)} (VIX1D ${data.vix1d.toFixed(1)})` },
              { label: "0DTE ATM IV", value: `${data.iv_atm.toFixed(1)}%`, sub: "Live ATM Implied Vol" },
              { label: "Put Skew Slope", value: `${data.put_skew_slope >= 0 ? "+" : ""}${data.put_skew_slope.toFixed(2)}v`, sub: "25Δ Put IV − ATM IV" },
              { label: "Smile Curvature", value: `${data.smile_bfly >= 0 ? "+" : ""}${data.smile_bfly.toFixed(2)}v`, sub: "B3 needs <= +1.0v" },
              { label: "Intraday RV", value: `${data.rv_intra.toFixed(1)}%`, sub: "B3 needs <= 15.0%" },
            ].map((k) => (
              <div key={k.label} className="rounded-xl bg-slate-900/80 border border-slate-800 p-3">
                <div className="text-[11px] text-slate-400">{k.label}</div>
                <div className="text-base font-bold mt-0.5">{k.value}</div>
                <div className="text-[11px] text-slate-500 mt-0.5">{k.sub}</div>
              </div>
            ))}
          </div>

          {/* 3 Tranche Cards */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            {data.tranches.map((t) => {
              const isShadow = Boolean(t.is_shadow_only);
              return (
              <div
                key={t.tranche}
                className={`rounded-xl border p-4 flex flex-col justify-between space-y-3 ${
                  isShadow
                    ? "bg-slate-900/40 border-slate-800/80 opacity-65"
                    : "bg-slate-900/80 border-slate-800"
                }`}
              >
                <div className="space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <div>
                      <div className="text-sm font-bold text-slate-100">{t.tranche_label}</div>
                      <div className="text-[11px] text-slate-400">
                        {isShadow
                          ? "Paper / Shadow Only · Live Alerts & Webhooks Disabled"
                          : `Entry ${t.entry_time_cst} CST · Cash Settle 15:00 CST`}
                      </div>
                    </div>
                    {isShadow ? (
                      <span className="px-2 py-0.5 rounded text-[11px] font-semibold bg-amber-500/15 text-amber-300 border border-amber-500/40 shrink-0">
                        PAPER / SHADOW
                      </span>
                    ) : (
                      <span className={`px-2 py-0.5 rounded text-[11px] font-semibold shrink-0 ${
                        t.readiness === "ACTIONABLE"
                          ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
                          : t.readiness === "READY_BEFORE_WINDOW"
                          ? "bg-amber-500/20 text-amber-300 border border-amber-500/40"
                          : "bg-slate-800 text-slate-400 border border-slate-700"
                      }`}>
                        {t.triggered_alert ? "FIRED" : t.readiness.replace(/_/g, " ")}
                      </span>
                    )}
                  </div>

                  <div className="space-y-1.5">
                    {t.gates.map((g) => (
                      <div key={g.key} className="flex items-start gap-2 text-xs">
                        {g.status === "PASS" ? (
                          <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0 mt-0.5" />
                        ) : (
                          <XCircle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
                        )}
                        <div>
                          <span className={g.status === "PASS" ? "text-emerald-200 font-medium" : "text-rose-200 font-medium"}>{g.label}</span>
                          <span className="text-slate-400 ml-1.5 font-mono text-[11px]">({g.value})</span>
                        </div>
                      </div>
                    ))}
                  </div>

                  {t.recommendation && (
                    <div className="p-2.5 rounded-lg bg-slate-950 border border-slate-800 space-y-1.5 text-xs">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-rose-300">
                          Buy {t.recommendation.long_inner_strike} / Sell 2x {t.recommendation.short_center_strike} / Buy {t.recommendation.long_outer_strike}{t.recommendation.option_type[0]}
                        </span>
                        {t.recommendation.zero_risk_side !== "NONE" && (
                          <span className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 text-[10px] font-semibold">
                            $0 {t.recommendation.zero_risk_side} Risk
                          </span>
                        )}
                      </div>
                      <div className="text-[11px] font-mono text-slate-300">
                        {t.recommendation.net_debit_cob <= 0
                          ? `Net Credit $${Math.abs(t.recommendation.net_debit_cob).toFixed(2)}`
                          : `Net Debit $${t.recommendation.net_debit_cob.toFixed(2)}`}
                        {" · "}Risk ${t.recommendation.max_risk_contract.toFixed(0)} / Max +${t.recommendation.max_reward_contract.toFixed(0)}
                      </div>
                      <button
                        onClick={() => copyTicket(t.tranche, t.recommendation!.order_ticket_text)}
                        className="mt-1 inline-flex items-center gap-1 px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-[11px] text-slate-200"
                      >
                        <ClipboardCopy className="w-3 h-3" />
                        {copiedId === t.tranche ? "Copied!" : "Copy Order Ticket"}
                      </button>
                    </div>
                  )}
                </div>

                {t.triggered_alert && (
                  <div className="p-2.5 rounded-lg border border-emerald-500/30 bg-emerald-950/20 text-xs">
                    <div className="text-emerald-300 font-semibold">Fired @ {t.triggered_alert.triggered_time_cst}</div>
                    {t.triggered_alert.settled_cob_pnl !== null && (
                      <div className="mt-0.5">
                        Settled ({t.triggered_alert.settled_spot?.toFixed(2)}):{" "}
                        <span className={t.triggered_alert.settled_cob_pnl >= 0 ? "text-emerald-400 font-bold" : "text-rose-400 font-bold"}>
                          {fmtUsd(t.triggered_alert.settled_cob_pnl)}
                        </span>
                      </div>
                    )}
                  </div>
                )}
              </div>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}
