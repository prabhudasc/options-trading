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
  TrendingUp,
  XCircle,
} from "lucide-react";
import type {
  ConvexCallC1Variant,
  ConvexCallLiveResponse,
  ConvexCallTrancheLiveView,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtUsd(v: number): string {
  const abs = Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 0 });
  return `${v >= 0 ? "+" : "-"}$${abs}`;
}

export default function ConvexCall1dteLivePage() {
  const [data, setData] = useState<ConvexCallLiveResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [c1VariantOverride, setC1VariantOverride] = useState<ConvexCallC1Variant | null>(null);
  const [resettingTarget, setResettingTarget] = useState<string | null>(null);

  const c1Variant: ConvexCallC1Variant = c1VariantOverride ?? data?.c1_variant ?? "CORE_25D_0930";

  const fetchLive = useCallback(async () => {
    try {
      const qs = new URLSearchParams({ ticker: "SPX" });
      if (c1VariantOverride !== null) qs.set("c1_variant", c1VariantOverride);
      const res = await fetch(`${API_BASE}/api/convex-call-1dte/live?${qs.toString()}`);
      if (!res.ok) {
        const txt = await res.text();
        setError(`Backend returned ${res.status}: ${txt.slice(0, 180)}`);
        setLoading(false);
        return;
      }
      setData((await res.json()) as ConvexCallLiveResponse);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to reach backend");
    } finally {
      setLoading(false);
    }
  }, [c1VariantOverride]);

  useEffect(() => {
    fetchLive();
    const id = setInterval(fetchLive, 4000);
    return () => clearInterval(id);
  }, [fetchLive]);

  const handleResetKs = async (target: "ALL" | "C1_VIX1D_INV" | "C2_DOWN3D_1030") => {
    setResettingTarget(target);
    try {
      await fetch(`${API_BASE}/api/convex-call-1dte/kill-switch/reset?target=${target}`, {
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
        return "bg-sky-500/20 text-sky-300 border-sky-500/40";
      case "SCANNING":
        return "bg-amber-500/20 text-amber-300 border-amber-500/40";
      case "LOCKED_KILL_SWITCH":
        return "bg-rose-500/20 text-rose-300 border-rose-500/40";
      default:
        return "bg-zinc-800 text-zinc-300 border-zinc-700";
    }
  };

  const renderTrancheCard = (tv: ConvexCallTrancheLiveView) => {
    const isC1 = tv.tranche === "C1_VIX1D_INV";
    const ks = tv.kill_switch;
    return (
      <div key={tv.tranche} className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4 space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <div className="flex items-center gap-2">
              <span className={`text-sm font-bold ${isC1 ? "text-sky-300" : "text-emerald-300"}`}>
                {tv.label}
              </span>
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

        {/* Triggered / Preview Order Ticket with XSP 1/10th Ref */}
        {tv.triggered_today ? (
          <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/20 p-3 space-y-2">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-emerald-300">
                FIRED @ {tv.triggered_today.triggered_time_cst}
              </span>
              {tv.triggered_today.settled_nat_pnl != null ? (
                <span className="font-mono font-semibold text-emerald-300">
                  {tv.triggered_today.exit_reason} · Nat {fmtUsd(tv.triggered_today.settled_nat_pnl)}
                </span>
              ) : (
                <span className="text-zinc-400">Holding overnight to {tv.triggered_today.expiration}</span>
              )}
            </div>
            <div className="rounded bg-zinc-950/80 px-2.5 py-2 font-mono text-xs text-zinc-100">
              {tv.triggered_today.candidate.order_ticket_text}
            </div>
            <div className="rounded border border-sky-500/30 bg-sky-950/20 px-2.5 py-1.5 font-mono text-[11px] text-sky-200">
              {tv.triggered_today.candidate.xsp_ticket_text}
            </div>
            <div className="text-[11px] text-zinc-400">{tv.triggered_today.candidate.exit_rule_label}</div>
          </div>
        ) : tv.candidate ? (
          <div className="rounded-lg border border-sky-500/30 bg-sky-950/15 p-3 space-y-2">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-sky-300">Live 1DTE Call Preview ({tv.candidate.expiration})</span>
              <span className="font-mono text-zinc-400">
                Δ {(tv.candidate.delta * 100).toFixed(0)}Δ · IV {tv.candidate.iv_pct.toFixed(1)}%
              </span>
            </div>
            <div className="rounded bg-zinc-950/80 px-2.5 py-2 font-mono text-xs text-zinc-100">
              {tv.candidate.order_ticket_text}
            </div>
            <div className="rounded border border-sky-500/30 bg-sky-950/25 px-2.5 py-1.5 font-mono text-[11px] text-sky-200">
              {tv.candidate.xsp_ticket_text}
            </div>
            <div className="grid grid-cols-3 gap-2 text-[11px] font-mono text-zinc-300">
              <div>SPX Ask: ${tv.candidate.ask_usd.toLocaleString()}</div>
              <div>XSP (~1/10): ${tv.candidate.xsp_est_cost_usd.toLocaleString()}</div>
              <div>Spread: {tv.candidate.spread_pct.toFixed(1)}%</div>
            </div>
            <div className="text-[11px] text-zinc-400">{tv.candidate.exit_rule_label}</div>
          </div>
        ) : (
          <div className="rounded-lg border border-zinc-800/70 bg-zinc-950/40 px-3 py-2.5 text-xs text-zinc-500">
            Awaiting live 1DTE SPX call quotes for next trading day expiration.
          </div>
        )}

        {/* Per-Tranche Kill Switch (Advisory Only — Off by Default) */}
        <div
          className={`flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-xs ${
            ks.active
              ? "border-amber-500/40 bg-amber-950/25 text-amber-200"
              : "border-zinc-800 bg-zinc-950/50 text-zinc-400"
          }`}
        >
          <div className="flex items-center gap-2">
            <ShieldAlert className={`h-3.5 w-3.5 ${ks.active ? "text-amber-400" : "text-emerald-400"}`} />
            <span>
              Advisory KS ({ks.rolling_trades}/{ks.window_size}t · Off by default):{" "}
              <strong className="font-mono text-zinc-200">{fmtUsd(ks.rolling_natural_pnl)}</strong> ·{" "}
              <strong className="font-mono text-zinc-200">{ks.rolling_wr_pct.toFixed(0)}% WR</strong>
              {ks.active && ks.reason
                ? ` — Advisory only (${ks.reason})`
                : ` (Monitor floor ${fmtUsd(ks.pnl_floor_usd)} or <${ks.wr_floor_pct.toFixed(0)}% WR)`}
            </span>
          </div>
          {ks.active && (
            <button
              onClick={() => handleResetKs(tv.tranche)}
              disabled={resettingTarget !== null}
              className="inline-flex items-center gap-1 rounded border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 text-[11px] font-medium text-rose-200 hover:bg-rose-500/25"
            >
              <RotateCcw className="h-3 w-3" /> Reset {isC1 ? "C1" : "C2"}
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
            <TrendingUp className="h-5 w-5 text-sky-400" />
            <h1 className="text-lg font-bold text-zinc-100">1DTE Convex Call Desk</h1>
            <Link
              href="/app-settings"
              title="Configure Live Alert Gates in Settings"
              className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition hover:opacity-85 ${
                (data?.config_profile ?? "CRO_V3") === "CRO_V3"
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  : data?.config_profile === "LEGACY_BASELINE"
                    ? "border-amber-500/40 bg-amber-500/15 text-amber-200"
                    : "border-sky-500/40 bg-sky-500/15 text-sky-200"
              }`}
            >
              {(data?.config_profile ?? "CRO_V3") === "CRO_V3"
                ? "V3 CRO-Hardened · Settings"
                : data?.config_profile === "LEGACY_BASELINE"
                  ? "Legacy Baseline · Settings"
                  : "Custom Gates · Settings"}
            </Link>
            <span className="rounded-full border border-rose-500/40 bg-rose-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-rose-300">
              $25K+ SPX / $3K+ XSP · NOT IN 3K CORE
            </span>
            {data && (
              <span className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${stateBadgeClass(data.overall_state)}`}>
                {data.overall_state.replace("_", " ")}
              </span>
            )}
          </div>
          <p className="text-xs text-zinc-400">
            Two CRO-hardened right-tail 1DTE Long Call tranches (fail-closed NO_CONCURRENT):{" "}
            <strong className="text-emerald-300">C2 10:30 CST 3-Red-Days V3</strong> (50Δ · Spot &ge; SMA50 · 0DTE GEX &le; 0 · Ask &le; $3.5K · T+1-only Trail) &amp;{" "}
            <strong className="text-sky-300">C1 14:45 CST VIX1D/VIX &ge; 1.08 V3</strong> (25Δ · Open&rarr;14:45 &gt; -1% · Ask &le; $2.5K · T+1 09:30 exit).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-lg border border-zinc-700 bg-zinc-950 p-0.5 text-xs">
            <button
              onClick={() => setC1VariantOverride("CORE_25D_0930")}
              className={`rounded-md px-2.5 py-1 font-medium ${
                c1Variant === "CORE_25D_0930" ? "bg-sky-500/20 text-sky-300" : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              C1 25Δ (09:30)
            </button>
            <button
              onClick={() => setC1VariantOverride("FREEROLL_35D")}
              className={`rounded-md px-2.5 py-1 font-medium ${
                c1Variant === "FREEROLL_35D" ? "bg-sky-500/20 text-sky-300" : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              C1 35Δ (Free-Roll)
            </button>
          </div>
          <Link
            href="/simulated-convex-call-1dte"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800/80 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
          >
            <FastForward className="h-3.5 w-3.5" /> Simulate
          </Link>
          <Link
            href="/historical-convex-call-1dte"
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

      {/* Non-V3 Risk Warning Banner when Legacy Baseline or Custom is active */}
      {data && data.config_profile && data.config_profile !== "CRO_V3" && (
        <div className="flex items-start gap-2.5 rounded-lg border border-amber-500/45 bg-amber-950/30 px-3.5 py-2.5 text-xs text-amber-200">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
          <div>
            <strong>
              {data.config_profile === "LEGACY_BASELINE"
                ? "Legacy Baseline Active:"
                : "Custom Gate Configuration Active:"}
            </strong>{" "}
            One or more CRO V3 gates are disabled in{" "}
            <Link href="/app-settings" className="underline font-semibold hover:text-amber-100">
              System → Settings
            </Link>
            . Full Legacy Baseline historically carried <strong>-$116,864</strong> gross losses and{" "}
            <strong>-$14,000 (-56%)</strong> Max DD on $25K vs <strong>-$30,633</strong> gross losses and{" "}
            <strong>-$4,877 (-19.5%)</strong> Max DD under CRO V3.
          </div>
        </div>
      )}

      {/* Mandatory Capital / Sizing Guardrail Banner */}
      <div className="flex items-start gap-2.5 rounded-lg border border-rose-500/35 bg-rose-950/25 px-3.5 py-2.5 text-xs text-rose-200">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
        <div>
          <strong>Capital &amp; Convexity Guardrail (V3 CRO-Hardened):</strong> Full 1-contract <strong>SPX</strong> tickets
          are capped at <strong>&le;$2,500 (C1)</strong> and <strong>&le;$3,500 (C2)</strong> with{" "}
          <strong>NO_CONCURRENT</strong> overnight overlap and 5Y Max DD of <strong>-$4,877 (-19.5% on $25K)</strong>{" "}
          (down from -$14,000 legacy; Gross Losses slashed -73.8% from -$116,864 to -$30,633). On a{" "}
          <strong>$3,000–$10,000</strong> account, trade the <strong>XSP (1/10th SPX)</strong> equivalent ticket shown on
          each card (~$100–$350/ct). Audited{" "}
          <Link href="/3k-challenge" className="underline hover:text-rose-100">
            3K Challenge Rank #1–#5
          </Link>{" "}
          remains untouched.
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
            <div className="text-[11px] text-zinc-400">SPX Spot</div>
            <div className="mt-0.5 font-mono text-sm font-semibold text-zinc-100">{data.spot.toFixed(2)}</div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">1DTE Expiry</div>
            <div className="mt-0.5 font-mono text-sm font-semibold text-sky-300">
              {data.next_expiration ?? "n/a"}
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">VIX1D / VIX Ratio</div>
            <div
              className={`mt-0.5 font-mono text-sm font-semibold ${
                (data.vix1d_over_vix ?? 0) >= (data.c1_min_vix_ratio ?? 1.08) ? "text-emerald-300" : "text-zinc-200"
              }`}
            >
              {(data.vix1d_over_vix ?? 0).toFixed(3)}x ({data.vix1d.toFixed(1)}/{data.vix.toFixed(1)})
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">Open &rarr; Spot / SMA50</div>
            <div className="mt-0.5 font-mono text-xs font-semibold text-zinc-200">
              {data.open_to_spot_pct != null ? `${data.open_to_spot_pct >= 0 ? "+" : ""}${data.open_to_spot_pct.toFixed(2)}%` : "No Open"} ·{" "}
              {data.sma50 != null ? data.sma50.toFixed(0) : "No SMA50"}
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
            <div className="text-[11px] text-zinc-400">3 Prior Red Days</div>
            <div className={`mt-0.5 font-mono text-sm font-semibold ${data.is_down_3d ? "text-emerald-300" : "text-zinc-400"}`}>
              {data.is_down_3d ? "ARMED (YES)" : "NO"}
            </div>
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
