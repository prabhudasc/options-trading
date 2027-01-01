"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  ArrowLeftRight,
  CalendarRange,
  CheckCircle2,
  ClipboardCopy,
  Clock,
  FastForward,
  History,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  XCircle,
} from "lucide-react";
import { SessionTimeBar } from "@/components/SessionTimeBar";
import type {
  Last30mReadinessState,
  LongStrangleLiveResponse,
  LongStrangleSignal,
  LongStrangleTrancheReadiness,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtDollar(v: number | null | undefined, showSign = false): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "--";
  const sign = showSign ? (v >= 0 ? "+" : "-") : v < 0 ? "-" : "";
  return `${sign}$${Math.abs(v).toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  })}`;
}

function stateBadgeCls(state: Last30mReadinessState): string {
  switch (state) {
    case "ACTIONABLE":
      return "border-emerald-500/50 bg-emerald-500/15 text-emerald-300";
    case "READY_BEFORE_WINDOW":
      return "border-amber-500/50 bg-amber-500/20 text-amber-200";
    case "STAND_DOWN":
      return "border-slate-600/60 bg-slate-800/70 text-slate-300";
    case "POST_WINDOW":
    default:
      return "border-slate-700 bg-slate-900/70 text-slate-400";
  }
}

function SignalTicketCard({
  signal,
  badge,
  copiedKey,
  onCopy,
}: {
  signal: LongStrangleSignal;
  badge: string;
  copiedKey: string | null;
  onCopy: (key: string, text: string) => void;
}) {
  const key = `${signal.tranche}-${signal.expiration}`;
  const pnl = signal.settled_pnl_nat ?? signal.live_pnl_nat;
  return (
    <div className="mt-3 rounded-lg border border-violet-500/30 bg-slate-950/80 p-3.5 space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="inline-flex items-center gap-1.5 rounded-full border border-violet-500/40 bg-violet-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-violet-200">
            <Sparkles className="h-3 w-3" />
            {badge}
          </span>
          {signal.be_armed && signal.be_floor_pts !== null && signal.be_floor_pts !== undefined && (
            <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/50 bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-amber-200">
              BE ARMED · Floor ${signal.be_floor_pts.toFixed(2)} (+10%)
            </span>
          )}
        </div>
        <span className="text-xs font-mono text-slate-400">
          Entry {signal.entry_time_cst} · Spot {signal.spot_at_entry.toFixed(2)}
        </span>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
        <div className="rounded border border-slate-800 bg-slate-900/70 p-2">
          <div className="text-[10px] uppercase text-slate-400">25Δ Strikes</div>
          <div className="mt-0.5 font-mono font-semibold text-slate-100">
            {signal.put_strike}P / {signal.call_strike}C
          </div>
          <div className="text-[10px] text-slate-400">
            Δ {signal.put_delta.toFixed(2)} / +{signal.call_delta.toFixed(2)}
          </div>
        </div>
        <div className="rounded border border-slate-800 bg-slate-900/70 p-2">
          <div className="text-[10px] uppercase text-slate-400">Entry Debit</div>
          <div className="mt-0.5 font-mono font-semibold text-amber-300">
            ${signal.debit_natural.toFixed(2)} Ask
          </div>
          <div className="text-[10px] text-slate-400">
            ${signal.debit_mid.toFixed(2)} Mid ({fmtDollar(signal.debit_natural_contract)}/ct)
          </div>
        </div>
        <div className="rounded border border-slate-800 bg-slate-900/70 p-2">
          <div className="text-[10px] uppercase text-slate-400">Exit Target</div>
          <div className="mt-0.5 font-mono font-semibold text-emerald-300">
            {signal.tp_target_pts !== null
              ? `$${signal.tp_target_pts.toFixed(2)} (+200%)`
              : "15:00 CST Close"}
          </div>
          <div className="text-[10px] text-slate-400">
            {signal.be_arm_pts !== null && signal.be_arm_pts !== undefined && signal.be_floor_pts !== null && signal.be_floor_pts !== undefined
              ? `BE Ratchet: Arm $${signal.be_arm_pts.toFixed(2)} (+75%) → Floor $${signal.be_floor_pts.toFixed(2)}`
              : signal.tp_target_contract !== null
                ? `Resting Sell ${fmtDollar(signal.tp_target_contract)}`
                : "15m European Cash Settle"}
          </div>
        </div>
        <div className="rounded border border-slate-800 bg-slate-900/70 p-2">
          <div className="text-[10px] uppercase text-slate-400">Live MTM / Status</div>
          <div
            className={`mt-0.5 font-mono font-semibold ${
              pnl === null || pnl === undefined
                ? "text-slate-300"
                : pnl >= 0
                  ? "text-emerald-300"
                  : "text-rose-300"
            }`}
          >
            {pnl !== null && pnl !== undefined ? fmtDollar(pnl, true) : signal.status}
          </div>
          <div className="text-[10px] text-slate-400">
            {signal.exit_reason ? `${signal.exit_reason} (${signal.exit_time_cst ?? ""})` : signal.xsp_reference}
          </div>
        </div>
      </div>

      <div className="flex items-center justify-between gap-2 rounded border border-slate-800 bg-slate-900/90 px-2.5 py-2">
        <code className="text-[11px] text-slate-200 break-all">{signal.order_ticket}</code>
        <button
          type="button"
          onClick={() => onCopy(key, signal.order_ticket)}
          className="shrink-0 inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-2 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-700"
        >
          <ClipboardCopy className="h-3 w-3" />
          {copiedKey === key ? "Copied" : "Copy"}
        </button>
      </div>
    </div>
  );
}

function TrancheCard({
  tranche,
  accent,
  statsBanner,
  copiedKey,
  onCopy,
}: {
  tranche: LongStrangleTrancheReadiness;
  accent: "violet" | "emerald";
  statsBanner: string;
  copiedKey: string | null;
  onCopy: (key: string, text: string) => void;
}) {
  const borderCls =
    accent === "violet"
      ? "border-violet-500/35 bg-slate-900/75"
      : "border-emerald-500/35 bg-slate-900/75";
  const activeSignal = tranche.triggered_alert?.signal ?? tranche.preview_signal;
  return (
    <div className={`rounded-xl border p-4 ${borderCls}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">{tranche.label}</h2>
          <p className="mt-0.5 text-xs text-slate-400">
            Window: <span className="font-mono text-slate-200">{tranche.entry_window_cst}</span> · {statsBanner}
          </p>
        </div>
        <span
          className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${stateBadgeCls(
            tranche.state
          )}`}
        >
          {tranche.is_fired ? "FIRED" : tranche.state.replace("_", " ")}
        </span>
      </div>

      <p className="mt-2 text-xs text-slate-300">{tranche.state_reason}</p>

      <div className="mt-3 space-y-1.5">
        {tranche.gates.map((g) => (
          <div
            key={g.key}
            className="flex items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-slate-950/60 px-2.5 py-1.5 text-xs"
          >
            <div className="flex items-center gap-2 min-w-0">
              {g.status === "PASS" ? (
                <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
              ) : (
                <XCircle className="h-3.5 w-3.5 shrink-0 text-slate-500" />
              )}
              <span className="font-medium text-slate-200 truncate">{g.label}</span>
            </div>
            <span className="text-[11px] font-mono text-slate-400 text-right">{g.detail}</span>
          </div>
        ))}
      </div>

      {activeSignal && (
        <SignalTicketCard
          signal={activeSignal}
          badge={tranche.is_fired ? "LIVE FIRED TICKET" : "LIVE PREVIEW (NOT FIRED YET)"}
          copiedKey={copiedKey}
          onCopy={onCopy}
        />
      )}
    </div>
  );
}

export default function LiveLongStranglesPage() {
  const [data, setData] = useState<LongStrangleLiveResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [rearming, setRearming] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const fetchLive = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/long-strangles/live?ticker=SPX`, {
        cache: "no-store",
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as LongStrangleLiveResponse;
      setData(json);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load Long Strangles live status");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchLive();
    const timer = setInterval(fetchLive, 5000);
    return () => clearInterval(timer);
  }, [fetchLive]);

  const handleRearm = useCallback(
    async (target: "ALL" | "PRIMARY_1030" | "BONUS_1445") => {
      setRearming(target);
      try {
        const res = await fetch(`${API_BASE}/api/long-strangles/kill-switch/rearm`, {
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
    },
    [fetchLive]
  );

  const handleCopy = (key: string, text: string) => {
    navigator.clipboard?.writeText(text).catch(() => {});
    setCopiedKey(key);
    setTimeout(() => setCopiedKey(null), 1800);
  };

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 p-4 sm:p-6 space-y-5">
      <SessionTimeBar
        currentTimestamp={new Date().toISOString()}
        currentTimeCst={data?.timestamp_cst ?? ""}
        alerts={[]}
      />

      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <ArrowLeftRight className="h-5 w-5 text-violet-400" />
            <h1 className="text-xl font-bold tracking-tight text-slate-100">
              Long Strangles (Month-End) — Live Desk
            </h1>
            {data && (
              <span
                className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${stateBadgeCls(
                  data.state
                )}`}
              >
                {data.state.replace("_", " ")}
              </span>
            )}
          </div>
          <p className="mt-1 text-xs text-slate-400">
            2-Tranche 0DTE SPX Month-End Rebalance Long Gamma · Zero overlap with Iron Condor (G3+) &amp; Last 10 Mins · Live-only Gmail &amp; Consolidated Alerts
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/simulated-long-strangles"
            className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-medium text-sky-300 hover:bg-sky-500/20"
          >
            <FastForward className="h-3.5 w-3.5" />
            Simulated Replay
          </Link>
          <Link
            href="/historical-long-strangles"
            className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-300 hover:bg-amber-500/20"
          >
            <History className="h-3.5 w-3.5" />
            5Y History
          </Link>
          <button
            type="button"
            onClick={fetchLive}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {/* Month-End Calendar Banner */}
      {data && (
        <div
          className={`rounded-xl border p-4 flex flex-wrap items-center justify-between gap-3 ${
            data.is_month_end
              ? "border-emerald-500/45 bg-emerald-950/30"
              : "border-slate-800 bg-slate-900/70"
          }`}
        >
          <div className="flex items-start gap-3">
            <CalendarRange
              className={`h-5 w-5 mt-0.5 ${data.is_month_end ? "text-emerald-400" : "text-violet-400"}`}
            />
            <div>
              <div className="text-sm font-semibold text-slate-100">
                {data.is_month_end
                  ? `MONTH-END REBALANCE DAY ACTIVE (${data.session_date}) — ${
                      data.is_quarter_end
                        ? "Quarter-End: Primary 10:30 Tranche Only"
                        : "Non-Quarter-End: BOTH 10:30 Primary & 14:45 Bonus Armed"
                    }`
                  : `Next Month-End Rebalance: ${data.next_month_end_date} (${data.days_until_next_month_end} calendar days away)`}
              </div>
              <div className="mt-0.5 text-xs text-slate-400">
                {data.is_month_end
                  ? data.state_reason
                  : `Upcoming profile: ${
                      data.next_month_end_is_quarter_end
                        ? "Quarter-End (Mar/Jun/Sep/Dec) → Primary 10:30 CST 25Δ Strangle only"
                        : "Non-Quarter-End → BOTH Primary 10:30 CST (+200% TP) & Ultra-Low-Cost Bonus 14:45 CST (15m Close)"
                    }`}
              </div>
            </div>
          </div>
          <div className="flex items-center gap-4 text-xs font-mono">
            <div>
              <span className="text-slate-500">SPX</span>{" "}
              <span className="text-slate-100 font-semibold">
                {data.spot > 0 ? data.spot.toFixed(2) : "--"}
              </span>
            </div>
            <div>
              <span className="text-slate-500">VIX</span>{" "}
              <span className="text-slate-200">{data.vix > 0 ? data.vix.toFixed(2) : "--"}</span>
            </div>
            {data.net_gex_0dte_b !== null && data.net_gex_0dte_b !== undefined && (
              <div>
                <span className="text-slate-500">0DTE GEX</span>{" "}
                <span className={data.net_gex_0dte_b > 0 ? "text-emerald-300" : "text-rose-300"}>
                  {data.net_gex_0dte_b >= 0 ? "+" : ""}
                  {data.net_gex_0dte_b.toFixed(2)}B
                </span>
              </div>
            )}
            {data.mtd_ret_pct !== null && data.mtd_ret_pct !== undefined && (
              <div>
                <span className="text-slate-500">MTD</span>{" "}
                <span className={data.mtd_ret_pct >= 0 ? "text-emerald-300" : "text-rose-300"}>
                  {data.mtd_ret_pct >= 0 ? "+" : ""}
                  {data.mtd_ret_pct.toFixed(2)}%
                </span>
              </div>
            )}
            <div>
              <span className="text-slate-500">Feed</span>{" "}
              <span className="text-slate-300">{data.data_source}</span>
            </div>
          </div>
        </div>
      )}

      {/* 5Y Plan 2C Live Parity Lock Summary Strip */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <div className="rounded-xl border border-violet-500/30 bg-slate-900/75 p-3.5">
          <div className="flex items-center justify-between text-[11px] font-semibold uppercase text-violet-300">
            <span>Primary Retail Pick (10:30 CST · Plan 2C)</span>
            <ShieldCheck className="h-4 w-4" />
          </div>
          <div className="mt-1 text-base font-bold text-slate-100">
            25Δ Strangle · +200% TP + BE Ratchet (+75%→+10%)
          </div>
          <div className="mt-1 text-xs text-slate-400">
            Non-Dec NYE · AM Exhaust &lt;1.9× · No-FOMC · No +GEX Pin (N=32) · <span className="text-emerald-300 font-semibold">68.8% WR · PF 6.00 · t=+3.79</span> · +$34,735 Nat
          </div>
        </div>

        <div className="rounded-xl border border-emerald-500/30 bg-slate-900/75 p-3.5">
          <div className="flex items-center justify-between text-[11px] font-semibold uppercase text-emerald-300">
            <span>Ultra-Low-Cost Bonus (14:45 CST · Plan 2C)</span>
            <Clock className="h-4 w-4" />
          </div>
          <div className="mt-1 text-base font-bold text-slate-100">
            25Δ Long Strangle · Hold 15m to Close
          </div>
          <div className="mt-1 text-xs text-slate-400">
            Non-QE · No FOMC · IV/VIX ≤1.8× · No Neg-GEX Up-Mo (N=24) · <span className="text-emerald-300 font-semibold">83.3% WR · +201.0% ROI · PF 26.87 · t=+4.91</span> · $285 Max DD
          </div>
        </div>

        <div className="rounded-xl border border-sky-500/30 bg-slate-900/75 p-3.5">
          <div className="flex items-center justify-between text-[11px] font-semibold uppercase text-sky-300">
            <span>Combined 2-Tranche 5Y Portfolio (Plan 2C)</span>
            <Sparkles className="h-4 w-4" />
          </div>
          <div className="mt-1 text-base font-bold text-emerald-300">
            +$51,405 Natural · 5/5 Green Years · PF 7.77
          </div>
          <div className="mt-1 text-xs text-slate-400">
            56 trades (42W/14L) · <span className="text-slate-200 font-semibold">75.0% WR · PF 7.77</span> · Zero +200% Winners Lost vs Plan 2B
          </div>
        </div>
      </div>

      {loading && (
        <div className="flex items-center justify-center py-12 text-slate-400 text-sm gap-2">
          <Loader2 className="h-4 w-4 animate-spin" /> Loading live Month-End readiness...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-950/30 p-4 text-xs text-rose-200">
          Failed to sync live readiness: {error}
        </div>
      )}

      {/* Live Edge-Decay Kill Switches (Rolling 8-Trade Window) */}
      {data?.kill_switch && (
        <div
          className={`rounded-xl border p-4 space-y-3 ${
            data.kill_switch.any_tripped
              ? "border-rose-500/60 bg-rose-950/25"
              : "border-emerald-500/30 bg-slate-900/75"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldCheck
                className={`h-4 w-4 shrink-0 ${
                  data.kill_switch.any_tripped ? "text-rose-400" : "text-emerald-400"
                }`}
              />
              <span className="text-sm font-semibold text-slate-100">
                Live Edge-Decay Kill Switches (Rolling 8-Trade Window)
              </span>
              <span
                className={`text-[11px] font-semibold px-2 py-0.5 rounded-full border ${
                  data.kill_switch.any_tripped
                    ? "border-rose-500/50 bg-rose-500/20 text-rose-300"
                    : "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                }`}
              >
                {data.kill_switch.any_tripped ? "TRANCHE TRIPPED" : "ALL ARMED · HEALTHY"}
              </span>
            </div>
            <button
              type="button"
              onClick={() => handleRearm("ALL")}
              disabled={rearming !== null}
              className="rounded-lg border border-slate-700 bg-slate-800 hover:bg-slate-700 disabled:opacity-50 px-2.5 py-1 text-[11px] font-semibold text-slate-100"
            >
              {rearming === "ALL" ? "Re-Arming..." : "Re-Arm / Reset All"}
            </button>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {data.kill_switch.tranches.map((ks) => (
              <div
                key={ks.tranche}
                className={`rounded-lg border p-3 text-xs space-y-1.5 ${
                  ks.tripped
                    ? "border-rose-500/50 bg-rose-500/10"
                    : "border-slate-800 bg-slate-950/70"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-slate-100">{ks.tranche_label}</span>
                  <span
                    className={`text-[10px] font-semibold px-1.5 py-0.5 rounded border ${
                      ks.tripped
                        ? "border-rose-500/50 bg-rose-500/20 text-rose-300"
                        : "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                    }`}
                  >
                    {ks.tripped ? "TRIPPED · STAND DOWN" : "ARMED"}
                  </span>
                </div>
                <div className="font-mono text-[11px] text-slate-300">
                  Last {ks.trades_in_window}/{ks.window_size}t: Real/Imp{" "}
                  <span
                    className={
                      ks.avg_real_imp_ratio !== null && ks.avg_real_imp_ratio < ks.min_real_imp_ratio
                        ? "text-rose-300 font-bold"
                        : "text-emerald-300"
                    }
                  >
                    {ks.avg_real_imp_ratio !== null ? `${ks.avg_real_imp_ratio.toFixed(2)}x` : "--"}
                  </span>{" "}
                  (&ge;{ks.min_real_imp_ratio.toFixed(2)}x) · P&amp;L{" "}
                  <span className={ks.rolling_pnl_usd < 0 ? "text-rose-300 font-bold" : "text-emerald-300"}>
                    {fmtDollar(ks.rolling_pnl_usd, true)}
                  </span>{" "}
                  (&ge;$0) · WR{" "}
                  <span className={ks.win_rate_pct < ks.min_win_rate_pct ? "text-rose-300 font-bold" : "text-emerald-300"}>
                    {ks.win_rate_pct.toFixed(1)}%
                  </span>{" "}
                  (&ge;{ks.min_win_rate_pct.toFixed(0)}%)
                </div>
                <div className="flex items-center justify-between text-[11px] text-slate-400">
                  <span className="truncate">{ks.reason}</span>
                  {ks.tripped && (
                    <button
                      type="button"
                      onClick={() => handleRearm(ks.tranche)}
                      disabled={rearming !== null}
                      className="ml-2 shrink-0 text-amber-300 hover:underline font-semibold"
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

      {/* Dual-Tranche Live Readiness Cards */}
      {data && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <TrancheCard
            tranche={data.primary_1030}
            accent="violet"
            statsBanner="Plan 2C: Non-Dec NYE · AM Exhaust <1.9× · No-FOMC · No POS-GEX Pin · +200% TP + BE Ratchet · 68.8% WR · PF 6.00"
            copiedKey={copiedKey}
            onCopy={handleCopy}
          />
          <TrancheCard
            tranche={data.bonus_1445}
            accent="emerald"
            statsBanner="Plan 2B: Non-QE · No FOMC · Sprd ≤10% · IV/VIX ≤1.8× · No Neg-GEX Up-Mo · 83.3% WR · PF 26.87"
            copiedKey={copiedKey}
            onCopy={handleCopy}
          />
        </div>
      )}

      {/* Desk Playbook Notes */}
      {data && data.notes.length > 0 && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300 mb-2">
            Execution &amp; Parity Rules (1:1 Live · Simulated · Historical)
          </h3>
          <ul className="space-y-1.5 text-xs text-slate-400 list-disc pl-4">
            {data.notes.map((n, i) => (
              <li key={i}>{n}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
