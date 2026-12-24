"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  FastForward,
  Layers,
  LineChart,
  RefreshCw,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import type {
  Last30mGateItem,
  Last30mReadinessState,
  VerticalDeskLiveResponse,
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

export default function LiveVerticalDeskPage() {
  const [data, setData] = useState<VerticalDeskLiveResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [rearming, setRearming] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const fetchLive = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetch(`${API_BASE}/api/vertical-desk/live?ticker=SPX`, { cache: "no-store" });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      setData(await res.json());
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to load Vertical Spread Desk live feed");
    } finally {
      setLoading(false);
    }
  }, []);

  const handleRearm = useCallback(async (target: string) => {
    setRearming(target);
    try {
      const res = await fetch(`${API_BASE}/api/vertical-desk/kill-switch/rearm`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target }),
      });
      if (res.ok) {
        await fetchLive();
      }
    } finally {
      setRearming(null);
    }
  }, [fetchLive]);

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
            <Layers className="h-6 w-6 text-emerald-400" />
            <h1 className="text-xl md:text-2xl font-bold tracking-tight">
              Vertical Spread Desk · Live (V3+V4 + Bull V1)
            </h1>
            {data && (
              <span className={`text-xs font-semibold px-2.5 py-0.5 rounded-full border ${badgeClass(data.overall_readiness)}`}>
                {data.overall_readiness.replace(/_/g, " ")}
              </span>
            )}
          </div>
          <p className="text-xs md:text-sm text-zinc-400 mt-1">
            Options Level 3 Defined-Risk 0DTE 10-Wide Verticals (Max Risk ≤ $1,000/ct) · V3 Bear Put &amp; V4 Bull Put (13:30 All-Weather) + V1 Bull Call (09:30 when SPX &gt; 200-DMA; V2 retired)
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button onClick={fetchLive} className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} /> Refresh
          </button>
          <Link href="/simulated-vertical-desk" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <FastForward className="h-3.5 w-3.5 text-amber-400" /> Simulated
          </Link>
          <Link href="/historical-vertical-desk" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium hover:bg-zinc-800">
            <LineChart className="h-3.5 w-3.5 text-emerald-400" /> Historical
          </Link>
        </div>
      </div>

      <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-3.5 text-xs text-zinc-300 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-4 w-4 text-emerald-400 shrink-0" />
          <span>
            <strong className="text-emerald-300">5Y Verified (2022–2026):</strong> 455 trades · <strong>80.4% WR</strong> ·{" "}
            <strong>+$47,913 COB</strong> (<strong>+$42,011 Natural</strong>) · <strong>PF 2.54 Nat</strong> · <strong>t = +7.22</strong> · Max DD <strong>-$1,528</strong> · <strong>5/5 Green Years (48/60 Mo)</strong>.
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
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">SPX Spot / Open</div>
              <div className="text-lg font-bold font-mono mt-1">{data.spot.toFixed(2)}</div>
              <div className={`text-xs font-mono ${data.spot >= data.open_price ? "text-emerald-400" : "text-rose-400"}`}>
                {data.spot - data.open_price >= 0 ? "+" : ""}{(data.spot - data.open_price).toFixed(1)} vs {data.open_price.toFixed(1)}
              </div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">Regime / ΔVIX</div>
              <div className={`text-sm font-bold font-mono mt-1.5 ${data.quad === "UP_VOL_CRUSH" ? "text-emerald-400" : "text-zinc-200"}`}>
                {data.quad}
              </div>
              <div className="text-xs font-mono text-zinc-400">
                VIX {data.vix.toFixed(2)} ({data.dvix_am >= 0 ? "+" : ""}{data.dvix_am.toFixed(2)})
              </div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">Prev Day Ret (&gt;+0.5%)</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.prev_day_ret_pct > 0.5 ? "text-emerald-400" : "text-zinc-200"}`}>
                {data.prev_day_ret_pct >= 0 ? "+" : ""}{data.prev_day_ret_pct.toFixed(2)}%
              </div>
              <div className="text-xs text-zinc-400">V1 Call Debit Gate</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">0DTE P/C OI Ratio</div>
              <div className="text-lg font-bold font-mono mt-1 text-cyan-300">{data.pc_oi_ratio.toFixed(2)}</div>
              <div className="text-xs text-zinc-400">V3 &gt;1.20 · V4 &lt;0.95</div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">200-DMA Bull Regime</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.above_sma200 ? "text-emerald-400" : "text-rose-400"}`}>
                {data.above_sma200 ? "BULL (V1 ON)" : "BEAR (V1 OFF)"}
              </div>
              <div className="text-xs font-mono text-zinc-400">
                {data.sma200 > 0 ? `200-DMA ${data.sma200.toFixed(0)}` : "200-DMA n/a"}
              </div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-3">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">0DTE Call Wall</div>
              <div className={`text-lg font-bold font-mono mt-1 ${data.above_call_wall ? "text-emerald-400" : "text-zinc-200"}`}>
                {data.call_wall.toFixed(0)}
              </div>
              <div className="text-xs text-zinc-400">{data.above_call_wall ? "ABOVE CW (V4 PASS)" : "Below Call Wall"}</div>
            </div>
          </div>

          {data.kill_switch && (
            <div
              className={`rounded-xl border p-4 space-y-3 ${
                data.kill_switch.any_tripped
                  ? "border-rose-500/60 bg-rose-950/25"
                  : "border-emerald-500/30 bg-zinc-900/70"
              }`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <ShieldCheck
                    className={`h-4 w-4 shrink-0 ${
                      data.kill_switch.any_tripped ? "text-rose-400" : "text-emerald-400"
                    }`}
                  />
                  <span className="text-sm font-bold">
                    Live Edge-Decay Kill Switches
                  </span>
                  <span
                    className={`text-[11px] font-semibold px-2 py-0.5 rounded-full border ${
                      data.kill_switch.any_tripped
                        ? "border-rose-500/50 bg-rose-500/20 text-rose-300"
                        : "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                    }`}
                  >
                    {data.kill_switch.desk_tripped
                      ? "DESK HARD STOP TRIPPED"
                      : data.kill_switch.any_tripped
                      ? "TRANCHE TRIPPED"
                      : "ALL ARMED · HEALTHY"}
                  </span>
                </div>
                <div className="flex items-center gap-3 text-xs font-mono">
                  <span className={data.kill_switch.desk_tripped ? "text-rose-300 font-bold" : "text-zinc-300"}>
                    Desk DD: ${data.kill_switch.desk_drawdown_usd.toFixed(0)} / ${data.kill_switch.desk_hard_stop_usd.toFixed(0)} Hard Stop
                  </span>
                  <button
                    onClick={() => handleRearm("ALL")}
                    disabled={rearming !== null}
                    className="rounded-lg border border-zinc-700 bg-zinc-800 hover:bg-zinc-700 disabled:opacity-50 px-2.5 py-1 text-[11px] font-semibold text-zinc-100"
                  >
                    {rearming === "ALL" ? "Re-Arming..." : "Re-Arm / Reset All"}
                  </button>
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                {data.kill_switch.tranches.map((ks) => (
                  <div
                    key={ks.tranche}
                    className={`rounded-lg border p-2.5 text-xs space-y-1 ${
                      ks.tripped
                        ? "border-rose-500/50 bg-rose-500/10"
                        : "border-zinc-800 bg-zinc-950/70"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="font-bold text-zinc-200 truncate">{ks.tranche.slice(0, 2)} · {ks.kind}</span>
                      <span
                        className={`text-[10px] font-semibold px-1.5 py-0.5 rounded border ${
                          ks.tripped
                            ? "border-rose-500/50 bg-rose-500/20 text-rose-300"
                            : "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                        }`}
                      >
                        {ks.tripped ? "TRIPPED" : "ARMED"}
                      </span>
                    </div>
                    {ks.kind === "DEBIT" ? (
                      <div className="font-mono text-[11px] text-zinc-300">
                        Last {ks.trades_in_window}/{ks.window_size}t: WR {ks.win_rate_pct.toFixed(1)}% (&ge;45%) · PF {ks.profit_factor.toFixed(2)} (&ge;1.05)
                      </div>
                    ) : (
                      <div className="font-mono text-[11px] text-zinc-300">
                        Last {ks.trades_in_window}/{ks.window_size}t: {ks.big_losses_in_window}/2 max losses (&le;-$700) · WR {ks.win_rate_pct.toFixed(1)}%
                      </div>
                    )}
                    <div className="flex items-center justify-between text-[10px] text-zinc-400">
                      <span className="truncate">{ks.reason}</span>
                      {ks.tripped && (
                        <button
                          onClick={() => handleRearm(ks.tranche)}
                          disabled={rearming !== null}
                          className="ml-1 shrink-0 text-amber-300 hover:underline font-semibold"
                        >
                          Re-Arm
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {data.tranches.map((tr) => (
              <div key={tr.tranche} className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-3">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="text-sm font-bold text-zinc-100">{tr.tranche_label}</div>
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
                    <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wider text-emerald-300">
                      <span>Order Ticket ({tr.recommendation.order_side})</span>
                      <span>Max Risk ${tr.recommendation.max_risk_nat_usd.toFixed(0)}</span>
                    </div>
                    <div className="text-xs font-bold font-mono text-emerald-200">
                      {tr.recommendation.order_ticket_text}
                    </div>
                    <div className="text-[11px] text-emerald-300/80">{tr.recommendation.exit_rule_label}</div>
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
