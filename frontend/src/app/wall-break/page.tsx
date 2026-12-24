"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  BellRing,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  FastForward,
  Info,
  RefreshCw,
  ShieldCheck,
  TrendingUp,
  Volume2,
  VolumeX,
  XCircle,
  Zap,
} from "lucide-react";
import {
  WallBreakControlsBar,
  useWallBreakConfig,
} from "@/components/WallBreakControlsBar";
import { useMarketStreamContext } from "@/context/MarketStreamContext";
import type {
  Last30mGateStatus,
  WallBreakCandidate,
  WallBreakLiveResponse,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function fmtGex(val: number): string {
  const sign = val >= 0 ? "+" : "-";
  const abs = Math.abs(val);
  if (abs >= 1_000_000_000) return `${sign}$${(abs / 1_000_000_000).toFixed(2)}B`;
  if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(1)}M`;
  return `${sign}$${(abs / 1_000).toFixed(0)}K`;
}

function fmtStrike(k: number): string {
  return Number.isInteger(k) ? `${k}` : k.toFixed(1);
}

function playWallBreakChime(): void {
  if (typeof window === "undefined") return;
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    [523.25, 783.99, 1046.5].forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "triangle";
      osc.frequency.setValueAtTime(freq, now + idx * 0.11);
      gain.gain.setValueAtTime(0.0001, now + idx * 0.11);
      gain.gain.exponentialRampToValueAtTime(0.18, now + idx * 0.11 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.11 + 0.24);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + idx * 0.11);
      osc.stop(now + idx * 0.11 + 0.26);
    });
  } catch {
    // Ignore browser autoplay restrictions
  }
}

function gateIcon(status: Last30mGateStatus) {
  if (status === "PASS") return <CheckCircle2 className="h-4 w-4 text-emerald-400 shrink-0" />;
  if (status === "FAIL") return <XCircle className="h-4 w-4 text-rose-400 shrink-0" />;
  if (status === "WAIT") return <Clock className="h-4 w-4 text-amber-400 shrink-0" />;
  return <Info className="h-4 w-4 text-sky-400 shrink-0" />;
}

function gateBadgeClass(status: Last30mGateStatus): string {
  if (status === "PASS") return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
  if (status === "FAIL") return "border-rose-500/40 bg-rose-500/15 text-rose-300";
  if (status === "WAIT") return "border-amber-500/40 bg-amber-500/15 text-amber-300";
  return "border-sky-500/40 bg-sky-500/15 text-sky-300";
}

function AltWallBreakCard({
  cand,
  onSelectWidth,
}: {
  cand: WallBreakCandidate;
  onSelectWidth: (w: number) => void;
}) {
  return (
    <div className="rounded-md border border-slate-800 bg-[#070b11] p-2.5 flex flex-wrap items-center justify-between gap-2">
      <div className="space-y-0.5">
        <div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
          Compare Alternate Width ({cand.wing_width}-Wide)
        </div>
        <div className="font-mono-num text-xs font-semibold text-slate-200">
          BUY {fmtStrike(cand.long_strike)}
          {cand.right} / SELL {fmtStrike(cand.short_strike)}
          {cand.right} • Lim{" "}
          <span className="text-sky-300">${cand.debit_limit.toFixed(2)}</span> (Nat $
          {cand.debit_natural.toFixed(2)}) • Risk ${cand.max_risk_contract.toFixed(0)} • Max +$
          {cand.max_profit_contract.toFixed(0)}
        </div>
      </div>
      <button
        type="button"
        onClick={() => onSelectWidth(cand.wing_width)}
        className="rounded border border-sky-500/40 bg-sky-500/10 px-2.5 py-1 text-[11px] font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
      >
        Switch to {cand.wing_width}-Wide
      </button>
    </div>
  );
}

export default function LiveWallBreakPage() {
  const { marketState } = useMarketStreamContext();
  const { config, updateConfig } = useWallBreakConfig();

  const [liveData, setLiveData] = useState<WallBreakLiveResponse | null>(null);
  const [liveLoading, setLiveLoading] = useState<boolean>(true);
  const [rearming, setRearming] = useState<boolean>(false);
  const [liveError, setLiveError] = useState<string | null>(null);

  const handleRearm = useCallback(async () => {
    setRearming(true);
    try {
      const res = await fetch(`${API_BASE}/api/wall-break/kill-switch/rearm`, {
        method: "POST",
      });
      if (res.ok) {
        const ks = await res.json();
        setLiveData((prev) => (prev ? { ...prev, kill_switch: ks } : prev));
      }
    } finally {
      setRearming(false);
    }
  }, []);
  const [copiedTicket, setCopiedTicket] = useState<boolean>(false);
  const [soundEnabled, setSoundEnabled] = useState<boolean>(true);
  const chimedSessionRef = useRef<string | null>(null);

  const fetchLive = useCallback(async () => {
    setLiveError(null);
    const params = new URLSearchParams({
      ticker: "SPX",
      wing_width: String(config.wingWidth),
      window_start_cst: config.windowStart,
      window_end_cst: config.windowEnd,
      side_mode: config.sideMode,
      require_neg_gex: String(config.requireNegGex),
      require_contango: String(config.requireContango),
      require_liquidity_guard: String(config.requireLiquidityGuard),
      require_sniper_pack: String(config.requireSniperPack),
      require_fresh_break: String(config.requireFreshBreak),
    });
    try {
      const res = await fetch(`${API_BASE}/api/wall-break/live?${params.toString()}`);
      if (!res.ok) throw new Error(`Wall-Break live HTTP ${res.status}`);
      const json = (await res.json()) as WallBreakLiveResponse;
      setLiveData(json);
    } catch (err) {
      setLiveError(err instanceof Error ? err.message : "Failed to load live readiness.");
    } finally {
      setLiveLoading(false);
    }
  }, [config]);

  useEffect(() => {
    void fetchLive();
    const id = setInterval(() => {
      void fetchLive();
    }, 10_000);
    return () => clearInterval(id);
  }, [fetchLive]);

  useEffect(() => {
    if (marketState && marketState.ticker.toUpperCase() === "SPX") {
      void fetchLive();
    }
  }, [marketState?.timestamp, marketState?.ticker, fetchLive]);

  useEffect(() => {
    if (!soundEnabled || !liveData || liveData.source !== "LIVE_FEED") return;
    const isLiveAlert = Boolean(liveData.triggered_alert) || liveData.readiness === "ACTIONABLE";
    if (!isLiveAlert) return;
    const key = `${liveData.session_date}:${liveData.triggered_alert?.alert_id ?? "actionable"}`;
    if (chimedSessionRef.current !== key) {
      chimedSessionRef.current = key;
      playWallBreakChime();
    }
  }, [soundEnabled, liveData]);

  const handleCopyTicket = async () => {
    if (!liveData?.recommendation?.order_ticket_text) return;
    try {
      await navigator.clipboard.writeText(liveData.recommendation.order_ticket_text);
      setCopiedTicket(true);
      setTimeout(() => setCopiedTicket(false), 2000);
    } catch {
      // Ignore clipboard errors in non-HTTPS contexts
    }
  };

  const readinessBannerStyle = useMemo(() => {
    switch (liveData?.readiness) {
      case "ACTIONABLE":
        return "border-emerald-500/50 bg-emerald-500/12 text-emerald-200";
      case "READY_BEFORE_WINDOW":
        return "border-sky-500/45 bg-sky-500/10 text-sky-200";
      case "STAND_DOWN":
        return "border-rose-500/40 bg-rose-500/10 text-rose-200";
      case "POST_WINDOW":
        return "border-amber-500/40 bg-amber-500/10 text-amber-200";
      default:
        return "border-slate-700 bg-slate-900/60 text-slate-300";
    }
  }, [liveData?.readiness]);

  const rec = liveData?.recommendation ?? null;

  const payoffBar = useMemo(() => {
    if (!rec || !liveData || liveData.spot <= 0) return null;
    const lo = Math.min(rec.long_strike, rec.short_strike) - 5;
    const hi = Math.max(rec.long_strike, rec.short_strike) + 5;
    const span = Math.max(1, hi - lo);
    const pct = (v: number) => Math.max(0, Math.min(100, ((v - lo) / span) * 100));
    const profitLeft = rec.right === "P" ? pct(rec.short_strike) : pct(rec.breakeven);
    const profitRight = rec.right === "P" ? pct(rec.breakeven) : pct(rec.short_strike);
    return {
      profitLeft,
      profitWidth: Math.max(2, profitRight - profitLeft),
      bePct: pct(rec.breakeven),
      wallPct: pct(rec.wall_level),
      spotPct: pct(liveData.spot),
    };
  }, [rec, liveData]);

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <Zap className="h-5 w-5 text-amber-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Live NEG_GEX Wall-Break — {config.windowStart}–{config.windowEnd} CST Debit Vertical Desk
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Dynamic 1x/day NEG_GEX + Contango counterpart to Midday Butterfly: triggers on the first clean Put-Wall or Call-Wall break with 5 protective bad-trade gates and holds to 15:00 CST European cash settlement.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-[11px] font-semibold ${
              liveData?.webhooks_configured
                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                : "border-slate-700 bg-[#0b111b] text-slate-300"
            }`}
          >
            <BellRing className="h-3.5 w-3.5" />
            {liveData?.webhooks_configured
              ? "Auto 12:30–14:30 Alert • Gmail / Webhook + Log"
              : "Auto 12:30–14:30 Alert • Log + Chime"}
          </span>
          <button
            type="button"
            onClick={() => {
              const next = !soundEnabled;
              setSoundEnabled(next);
              if (next) playWallBreakChime();
            }}
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-semibold transition-colors ${
              soundEnabled
                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20"
                : "border-slate-700 bg-[#0b111b] text-slate-400 hover:text-slate-200"
            }`}
          >
            {soundEnabled ? <Volume2 className="h-3.5 w-3.5" /> : <VolumeX className="h-3.5 w-3.5" />}
            {soundEnabled ? "Chime On" : "Muted"}
          </button>
          <Link
            href="/simulated-wall-break"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-500/50 hover:text-white transition-colors"
          >
            <FastForward className="h-3.5 w-3.5 text-sky-400" />
            Simulated Wall-Break
          </Link>
          <Link
            href="/historical-wall-break"
            className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
          >
            <TrendingUp className="h-3.5 w-3.5" />
            Historical Wall-Break
          </Link>
          <button
            type="button"
            onClick={() => void fetchLive()}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-500/50 hover:text-white transition-colors"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${liveLoading ? "animate-spin text-sky-400" : ""}`} />
            Refresh Live
          </button>
        </div>
      </div>

      {/* Synced Controls Bar */}
      <WallBreakControlsBar config={config} onChange={updateConfig} />

      {/* Rolling 10-Trade Edge-Decay Kill Switch */}
      {liveData?.kill_switch && (
        <section
          aria-label="Wall-Break Rolling 10-Trade Kill Switch"
          className={`rounded-lg border p-3.5 flex flex-wrap items-center justify-between gap-3 ${
            liveData.kill_switch.status === "STAND_DOWN"
              ? "border-rose-500/50 bg-rose-500/10"
              : "border-slate-800/90 bg-[#0b111b]"
          }`}
        >
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <ShieldCheck
                className={`h-4 w-4 ${
                  liveData.kill_switch.status === "ARMED" ? "text-emerald-400" : "text-rose-400"
                }`}
              />
              <span className="text-xs font-bold tracking-wider uppercase text-slate-100">
                Edge-Decay Kill Switch · Rolling {liveData.kill_switch.window_size}-Trade Window
              </span>
              <span
                className={`rounded-full border px-2 py-0.5 text-[10px] font-bold uppercase ${
                  liveData.kill_switch.status === "ARMED"
                    ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                    : "border-rose-500/40 bg-rose-500/20 text-rose-300"
                }`}
              >
                {liveData.kill_switch.status.replace(/_/g, " ")}
              </span>
            </div>
            <div className="font-mono-num text-xs text-slate-300">
              Window: {liveData.kill_switch.trades_in_window}/{liveData.kill_switch.window_size}t · Rolling PnL{" "}
              <strong
                className={
                  liveData.kill_switch.rolling_natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                }
              >
                {liveData.kill_switch.rolling_natural_pnl >= 0 ? "+" : "-"}$
                {Math.abs(liveData.kill_switch.rolling_natural_pnl).toLocaleString(undefined, {
                  maximumFractionDigits: 0,
                })}
              </strong>{" "}
              · WR <strong>{liveData.kill_switch.rolling_win_rate_pct.toFixed(0)}%</strong>
              <span className="ml-2 text-[11px] text-slate-500">
                (Halts if PnL &lt; $0 OR WR &lt; 40%, min {liveData.kill_switch.min_trades_to_trip}t)
              </span>
              {liveData.kill_switch.tripped_reason && (
                <span className="ml-2 text-rose-300">· {liveData.kill_switch.tripped_reason}</span>
              )}
            </div>
          </div>

          {liveData.kill_switch.status === "STAND_DOWN" && (
            <button
              type="button"
              onClick={() => void handleRearm()}
              disabled={rearming}
              className="rounded-md border border-rose-500/45 bg-rose-500/20 hover:bg-rose-500/30 px-3 py-1.5 text-xs font-bold text-rose-200 disabled:opacity-50"
            >
              {rearming ? "Re-Arming..." : "Re-Arm Kill Switch"}
            </button>
          )}
        </section>
      )}

      {/* Today's Fired Automatic Alert Banner */}
      {liveData?.triggered_alert && (
        <section className="rounded-lg border border-emerald-500/50 bg-emerald-500/10 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <BellRing className="h-4 w-4 text-emerald-300" />
              <h2 className="text-xs font-bold tracking-wider text-emerald-200 uppercase">
                Wall-Break Alert Fired Today ({liveData.triggered_alert.session_date} •{" "}
                {liveData.triggered_alert.triggered_time_cst})
              </h2>
            </div>
            <div className="flex flex-wrap items-center gap-2 font-mono-num text-[11px]">
              <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 font-semibold text-emerald-200">
                SPX {liveData.triggered_alert.spot_at_trigger.toFixed(2)} • Wall{" "}
                {liveData.triggered_alert.wall_level.toFixed(0)} • GEX{" "}
                {fmtGex(liveData.triggered_alert.net_gex)}
              </span>
              {liveData.triggered_alert.webhook_dispatched && (
                <span className="rounded border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 font-semibold text-sky-200">
                  Gmail / Webhook Sent
                </span>
              )}
              {liveData.triggered_alert.settled_limit_pnl != null && (
                <span
                  className={`rounded border px-2 py-0.5 font-bold ${
                    liveData.triggered_alert.settled_limit_pnl >= 0
                      ? "border-emerald-400/50 bg-emerald-500/20 text-emerald-200"
                      : "border-rose-400/50 bg-rose-500/20 text-rose-200"
                  }`}
                >
                  15:00 Settle {liveData.triggered_alert.settled_spot?.toFixed(2)} •{" "}
                  {liveData.triggered_alert.settled_limit_pnl >= 0 ? "+" : "-"}$
                  {Math.abs(liveData.triggered_alert.settled_limit_pnl).toFixed(0)}
                </span>
              )}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2 font-mono-num text-xs">
            <div className="rounded-md border border-emerald-500/35 bg-[#070b11] p-3 space-y-1">
              <div className="text-[10px] font-bold uppercase tracking-wider text-emerald-300">
                Primary 15-Wide Debit Vertical
              </div>
              <div className="text-sm font-bold text-white">
                BUY {fmtStrike(liveData.triggered_alert.primary_15w.long_strike)}
                {liveData.triggered_alert.primary_15w.right} / SELL{" "}
                {fmtStrike(liveData.triggered_alert.primary_15w.short_strike)}
                {liveData.triggered_alert.primary_15w.right}
              </div>
              <div className="text-slate-300">
                Lim{" "}
                <strong className="text-sky-300">
                  ${liveData.triggered_alert.primary_15w.debit_limit.toFixed(2)}
                </strong>{" "}
                • Nat ${liveData.triggered_alert.primary_15w.debit_natural.toFixed(2)} • Risk $
                {liveData.triggered_alert.primary_15w.max_risk_contract.toFixed(0)} • Max +$
                {liveData.triggered_alert.primary_15w.max_profit_contract.toFixed(0)}
              </div>
            </div>

            {liveData.triggered_alert.alt_10w && (
              <div className="rounded-md border border-slate-700 bg-[#070b11] p-3 space-y-1">
                <div className="text-[10px] font-bold uppercase tracking-wider text-sky-300">
                  Alternate 10-Wide Debit Vertical
                </div>
                <div className="text-sm font-bold text-white">
                  BUY {fmtStrike(liveData.triggered_alert.alt_10w.long_strike)}
                  {liveData.triggered_alert.alt_10w.right} / SELL{" "}
                  {fmtStrike(liveData.triggered_alert.alt_10w.short_strike)}
                  {liveData.triggered_alert.alt_10w.right}
                </div>
                <div className="text-slate-300">
                  Lim{" "}
                  <strong className="text-sky-300">
                    ${liveData.triggered_alert.alt_10w.debit_limit.toFixed(2)}
                  </strong>{" "}
                  • Nat ${liveData.triggered_alert.alt_10w.debit_natural.toFixed(2)} • Risk $
                  {liveData.triggered_alert.alt_10w.max_risk_contract.toFixed(0)} • Max +$
                  {liveData.triggered_alert.alt_10w.max_profit_contract.toFixed(0)}
                </div>
              </div>
            )}
          </div>
        </section>
      )}

      {/* Main 12-Col Grid */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        {/* LEFT: 5-Gate Readiness Tracker */}
        <section className="xl:col-span-7 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-amber-400" />
              <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                Live NEG_GEX Wall-Break Readiness Tracker (5 Protective Gates)
              </h2>
            </div>

            {liveData && (
              <div className="flex flex-wrap items-center gap-2 font-mono-num text-[10px]">
                <span
                  className={`rounded border px-1.5 py-0.5 font-bold uppercase ${
                    liveData.source === "LIVE_FEED"
                      ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                      : "border-amber-500/40 bg-amber-500/15 text-amber-300"
                  }`}
                >
                  {liveData.source === "LIVE_FEED"
                    ? "LIVE FEED"
                    : liveData.source === "RECORDED_LIVE"
                      ? `LAST LIVE SESSION • ${liveData.session_date}`
                      : liveData.source === "THETADATA_CACHE"
                        ? `CACHE PREVIEW • ${liveData.session_date}`
                        : "NO DATA"}
                </span>
                <span className="text-slate-400">{liveData.time_cst}</span>
              </div>
            )}
          </div>

          {liveError && (
            <div className="rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
              {liveError}
            </div>
          )}

          {liveData && (
            <div className={`rounded-lg border p-3.5 ${readinessBannerStyle}`}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="text-sm font-bold tracking-wide uppercase">
                  {liveData.headline}
                </div>
                {liveData.minutes_to_window != null && liveData.minutes_to_window > 0 && (
                  <span className="font-mono-num rounded bg-black/30 px-2 py-0.5 text-xs font-bold">
                    T-{liveData.minutes_to_window}m to {liveData.window_start_cst} CST
                  </span>
                )}
              </div>
              <p className="mt-1 text-xs opacity-90">{liveData.subheadline}</p>
            </div>
          )}

          {/* 6 Telemetry KPIs */}
          {liveData && liveData.spot > 0 && (
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6 font-mono-num">
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">SPX Spot</div>
                <div className="mt-0.5 text-sm font-bold text-white">
                  {liveData.spot.toFixed(2)}
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Net GEX</div>
                <div
                  className={`mt-0.5 text-sm font-bold ${
                    liveData.is_neg_gex ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {fmtGex(liveData.net_gex)}
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">VIX1D / VIX</div>
                <div
                  className={`mt-0.5 text-sm font-bold ${
                    liveData.is_contango ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {liveData.vix1d.toFixed(1)}/{liveData.vix.toFixed(1)}
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Put Wall</div>
                <div className="mt-0.5 text-sm font-bold text-rose-300">
                  {liveData.put_wall.toFixed(0)}
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Call Wall</div>
                <div className="mt-0.5 text-sm font-bold text-emerald-300">
                  {liveData.call_wall.toFixed(0)}
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Gamma Flip</div>
                <div className="mt-0.5 text-sm font-bold text-sky-300">
                  {liveData.gamma_flip.toFixed(0)}
                </div>
              </div>
            </div>
          )}

          {/* Visual Debit Vertical Target & Breakeven Bar */}
          {rec && payoffBar && (
            <div className="rounded border border-slate-800/80 bg-[#070b11] p-3 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] font-mono-num text-slate-400">
                <span className={rec.right === "P" ? "text-emerald-300 font-semibold" : "text-slate-400"}>
                  {rec.right === "P"
                    ? `Max Profit ≤ ${fmtStrike(rec.short_strike)}`
                    : `Long ${fmtStrike(rec.long_strike)}C`}
                </span>
                <span className="text-amber-300 font-semibold">
                  Breakeven {rec.breakeven.toFixed(2)} • Wall {rec.wall_level.toFixed(0)}
                </span>
                <span className={rec.right === "C" ? "text-emerald-300 font-semibold" : "text-slate-400"}>
                  {rec.right === "C"
                    ? `Max Profit ≥ ${fmtStrike(rec.short_strike)}`
                    : `Long ${fmtStrike(rec.long_strike)}P`}
                </span>
              </div>
              <div className="relative h-3.5 rounded-full bg-rose-500/20 overflow-visible">
                <div
                  style={{
                    left: `${payoffBar.profitLeft}%`,
                    width: `${payoffBar.profitWidth}%`,
                  }}
                  className="absolute top-0 bottom-0 rounded-full bg-emerald-500/50 border border-emerald-400/60"
                />
                <div
                  style={{ left: `${payoffBar.bePct}%` }}
                  className="absolute -top-0.5 -bottom-0.5 w-0.5 -translate-x-1/2 bg-amber-300"
                  title={`Breakeven ${rec.breakeven.toFixed(2)}`}
                />
                <div
                  style={{ left: `${payoffBar.spotPct}%` }}
                  className="absolute top-1/2 h-4 w-4 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white bg-sky-400 shadow"
                  title={`SPX Spot ${liveData?.spot.toFixed(2)}`}
                />
              </div>
            </div>
          )}

          {/* 5-Gate Readiness Checklist */}
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {(liveData?.gates ?? []).map((g) => (
              <div
                key={g.key}
                className="rounded-md border border-slate-800/90 bg-[#070b11] p-2.5 space-y-1"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 min-w-0">
                    {gateIcon(g.status)}
                    <span className="text-xs font-semibold text-slate-200 truncate">
                      {g.label}
                    </span>
                  </div>
                  <span
                    className={`rounded border px-1.5 py-0.5 text-[9px] font-bold uppercase ${gateBadgeClass(
                      g.status
                    )}`}
                  >
                    {g.status}
                  </span>
                </div>
                <div className="font-mono-num text-[11px] font-semibold text-white">
                  {g.value}
                </div>
                <p className="text-[11px] text-slate-400 leading-snug">{g.detail}</p>
              </div>
            ))}
          </div>
        </section>

        {/* RIGHT: Exact 2-Leg Debit Vertical Ticket */}
        <section className="xl:col-span-5 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 flex flex-col justify-between gap-4">
          <div className="space-y-3">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                Exact 2-Leg Wall-Break Debit Ticket
              </h2>
              {rec && (
                <span
                  className={`rounded border px-2 py-0.5 text-[10px] font-bold uppercase ${
                    rec.right === "P"
                      ? "border-rose-500/45 bg-rose-500/15 text-rose-300"
                      : "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                  }`}
                >
                  {rec.right === "P" ? "BEAR PUT" : "BULL CALL"} • {rec.wing_width}-Wide
                </span>
              )}
            </div>

            {liveData?.readiness === "STAND_DOWN" && rec && (
              <div className="flex items-start gap-2 rounded border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200">
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-400" />
                <span>
                  <strong>Preview Only (Protective Gate Blocked):</strong> Do not trade unless all 5 protective gates pass inside {config.windowStart}–{config.windowEnd} CST.
                </span>
              </div>
            )}

            {rec ? (
              <>
                <div className="rounded-lg border border-slate-700/80 bg-[#070b11] p-3.5 space-y-3">
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <div className="font-mono-num text-lg font-bold text-white">
                      BUY {fmtStrike(rec.long_strike)}
                      {rec.right} / SELL {fmtStrike(rec.short_strike)}
                      {rec.right}
                    </div>
                    <div className="font-mono-num text-[11px] text-slate-400">
                      Exp {rec.expiration} • R:R{" "}
                      <strong className="text-emerald-300">{rec.reward_to_risk.toFixed(2)}x</strong>
                    </div>
                  </div>

                  {/* 2-Leg Live Quotes */}
                  <div className="grid grid-cols-2 gap-2 font-mono-num text-xs">
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
                      <div className="text-[10px] font-bold uppercase text-emerald-300">
                        BUY {fmtStrike(rec.long_strike)}
                        {rec.right} (ATM Long)
                      </div>
                      <div className="mt-0.5 text-slate-100 font-semibold">
                        ${rec.long_bid.toFixed(2)} / ${rec.long_ask.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">
                        Mid ${rec.long_mid.toFixed(2)} • Δ {rec.long_delta.toFixed(2)}
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
                      <div className="text-[10px] font-bold uppercase text-rose-300">
                        SELL {fmtStrike(rec.short_strike)}
                        {rec.right} (Target Wing)
                      </div>
                      <div className="mt-0.5 text-slate-100 font-semibold">
                        ${rec.short_bid.toFixed(2)} / ${rec.short_ask.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">
                        Mid ${rec.short_mid.toFixed(2)} • Δ {rec.short_delta.toFixed(2)}
                      </div>
                    </div>
                  </div>

                  {/* Pricing & Risk Grid */}
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 font-mono-num">
                    <div className="rounded border border-sky-500/35 bg-sky-500/10 p-2">
                      <div className="text-[10px] text-sky-300 uppercase">Limit Debit</div>
                      <div className="mt-0.5 text-base font-bold text-sky-300">
                        ${rec.debit_limit.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        {(rec.debit_pct_of_width * 100).toFixed(0)}% of width
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] text-slate-400 uppercase">Natural Deb</div>
                      <div className="mt-0.5 text-base font-bold text-slate-100">
                        ${rec.debit_natural.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">Sp ${rec.spread_cost.toFixed(2)}</div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] text-slate-400 uppercase">Max Risk</div>
                      <div className="mt-0.5 text-base font-bold text-rose-300">
                        ${rec.max_risk_contract.toFixed(0)}
                      </div>
                      <div className="text-[10px] text-slate-500">Incl $2.60 fee</div>
                    </div>
                    <div className="rounded border border-emerald-500/30 bg-emerald-500/8 p-2">
                      <div className="text-[10px] text-emerald-300 uppercase">Max Profit</div>
                      <div className="mt-0.5 text-base font-bold text-emerald-300">
                        +${rec.max_profit_contract.toFixed(0)}
                      </div>
                      <div className="text-[10px] text-slate-400">BE {rec.breakeven.toFixed(1)}</div>
                    </div>
                  </div>

                  {/* Copy Order Ticket */}
                  <div className="flex items-center justify-between gap-2 rounded border border-slate-800 bg-[#0b111b] px-2.5 py-2">
                    <code className="font-mono-num text-[11px] text-slate-300 break-all">
                      {rec.order_ticket_text}
                    </code>
                    <button
                      type="button"
                      onClick={() => void handleCopyTicket()}
                      className="inline-flex shrink-0 items-center gap-1 rounded border border-slate-700 bg-slate-800/80 px-2 py-1 text-[10px] font-semibold text-slate-200 hover:bg-slate-700 transition-colors"
                    >
                      {copiedTicket ? (
                        <>
                          <Check className="h-3 w-3 text-emerald-400" />
                          Copied
                        </>
                      ) : (
                        <>
                          <Copy className="h-3 w-3" />
                          Copy
                        </>
                      )}
                    </button>
                  </div>
                </div>

                {liveData?.alt_width_recommendation && (
                  <AltWallBreakCard
                    cand={liveData.alt_width_recommendation}
                    onSelectWidth={(w) => updateConfig({ wingWidth: w })}
                  />
                )}
              </>
            ) : (
              <div className="rounded-lg border border-slate-800 bg-[#070b11] p-6 text-center text-xs text-slate-400">
                {liveLoading
                  ? "Scanning live 0DTE option chain..."
                  : "No liquid ATM 2-leg Debit Vertical available at the selected width."}
              </div>
            )}
          </div>

          <div className="rounded-md border border-slate-800/80 bg-[#070b11] p-2.5 text-[11px] text-slate-400 leading-relaxed">
            <strong className="text-slate-200">Exit Rule:</strong> Strictly 1x/day on the first qualifying wall break — hold to{" "}
            <strong className="text-emerald-300">15:00 CST European cash settlement</strong> (defined upfront debit risk, zero exit slippage/commission, captures the 14:00–15:00 short-gamma cascade).
          </div>
        </section>
      </div>
    </div>
  );
}
