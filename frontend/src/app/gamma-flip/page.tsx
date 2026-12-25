"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowLeftRight,
  BellRing,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  FastForward,
  Info,
  LineChart,
  RefreshCw,
  ShieldCheck,
  Volume2,
  VolumeX,
  XCircle,
} from "lucide-react";
import {
  GammaFlipControlsBar,
  useGammaFlipConfig,
} from "@/components/GammaFlipControlsBar";
import { useMarketStreamContext } from "@/context/MarketStreamContext";
import type {
  GammaFlipCandidate,
  GammaFlipDeltaTier,
  GammaFlipExitReason,
  GammaFlipLiveResponse,
  Last30mGateStatus,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

const TIER_LABELS: Record<GammaFlipDeltaTier, string> = {
  "45D_OTM": "45Δ Near-ATM OTM",
  "60D_ITM": "60Δ Slightly ITM",
  "30D_OTM": "30Δ Core OTM",
};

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

function fmtSignedUsd(val: number): string {
  const abs = Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  });
  return `${val >= 0 ? "+" : "-"}$${abs}`;
}

function exitReasonBadge(reason: GammaFlipExitReason): string {
  if (reason === "TAKE_PROFIT" || reason === "TRAILING_STOP") {
    return "border-emerald-400/50 bg-emerald-500/20 text-emerald-200";
  }
  if (reason === "STOP_LOSS") {
    return "border-rose-400/50 bg-rose-500/20 text-rose-200";
  }
  return "border-amber-400/50 bg-amber-500/20 text-amber-200";
}

function playGammaFlipChime(): void {
  if (typeof window === "undefined") return;
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    [587.33, 880.0, 1174.66].forEach((freq, idx) => {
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
    // Ignore autoplay restrictions
  }
}

function playPreArmedChime(): void {
  if (typeof window === "undefined") return;
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    [440.0, 554.37].forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, now + idx * 0.14);
      gain.gain.setValueAtTime(0.0001, now + idx * 0.14);
      gain.gain.exponentialRampToValueAtTime(0.1, now + idx * 0.14 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.14 + 0.22);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + idx * 0.14);
      osc.stop(now + idx * 0.14 + 0.24);
    });
  } catch {
    // Ignore autoplay restrictions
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

function AltTierCard({
  cand,
  onSelectTier,
}: {
  cand: GammaFlipCandidate;
  onSelectTier: (tier: GammaFlipDeltaTier) => void;
}) {
  return (
    <div className="rounded-md border border-slate-800 bg-[#070b11] p-2.5 flex flex-wrap items-center justify-between gap-2">
      <div className="space-y-0.5">
        <div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
          Compare Alternate Delta ({TIER_LABELS[cand.delta_tier]})
        </div>
        <div className="font-mono-num text-xs font-semibold text-slate-200">
          BUY {fmtStrike(cand.strike)}
          {cand.right} ({Math.round(Math.abs(cand.delta) * 100)}Δ) • Ask{" "}
          <span className="text-sky-300">${cand.ask.toFixed(2)}</span> • SL $
          {cand.stop_loss_price.toFixed(2)} (-35%, Risk ${cand.stop_loss_risk_contract.toFixed(0)}) •
          Trail ${cand.trail_arm_price.toFixed(2)}
        </div>
      </div>
      <button
        type="button"
        onClick={() => onSelectTier(cand.delta_tier)}
        className="rounded border border-sky-500/40 bg-sky-500/10 px-2.5 py-1 text-[11px] font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
      >
        Switch to {cand.delta_tier === "60D_ITM" ? "60Δ ITM" : "45Δ OTM"}
      </button>
    </div>
  );
}

export default function LiveGammaFlipPage() {
  const { marketState } = useMarketStreamContext();
  const { config, updateConfig, savingBackend, savedToast, backendSyncError } =
    useGammaFlipConfig({ syncWithBackend: true });

  const [liveData, setLiveData] = useState<GammaFlipLiveResponse | null>(null);
  const [liveLoading, setLiveLoading] = useState<boolean>(true);
  const [rearming, setRearming] = useState<boolean>(false);
  const [liveError, setLiveError] = useState<string | null>(null);

  const handleRearm = useCallback(async () => {
    setRearming(true);
    try {
      const res = await fetch(`${API_BASE}/api/gamma-flip/kill-switch/rearm`, {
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
  const preArmChimedRef = useRef<string | null>(null);

  const fetchLive = useCallback(async () => {
    setLiveError(null);
    const params = new URLSearchParams({
      ticker: "SPX",
      window_start_cst: config.windowStart,
      window_end_cst: config.windowEnd,
      min_vix: String(config.minVix),
      delta_tier: config.deltaTier,
      side_mode: config.sideMode,
      max_spread_pct: String(config.maxSpreadPct),
      require_vix_gate: String(config.requireVixGate),
      require_liquidity_guard: String(config.requireLiquidityGuard),
      require_fresh_flip: String(config.requireFreshFlip),
      require_strong_close: String(config.requireStrongClose),
      require_wall_room: String(config.requireWallRoom),
      skip_fomc: String(config.skipFomc),
      require_active_open: String(config.requireActiveOpen),
      require_pos_gex_iv_guard: String(config.requirePosGexIvGuard),
      require_range_extreme: String(config.requireRangeExtreme),
      require_below_50dma: String(config.requireBelow50Dma),
      use_saved_cap: "false",
    });
    if (config.maxEntryAsk != null) {
      params.set("max_entry_ask", String(config.maxEntryAsk));
    }
    try {
      const res = await fetch(`${API_BASE}/api/gamma-flip/live?${params.toString()}`);
      if (!res.ok) throw new Error(`Gamma-Flip live HTTP ${res.status}`);
      const json = (await res.json()) as GammaFlipLiveResponse;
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
    const key = `${liveData.session_date}:${liveData.triggered_alert?.alert_id ?? "actionable"}:${liveData.triggered_alert?.exit_alert_id ?? "open"}`;
    if (chimedSessionRef.current !== key) {
      chimedSessionRef.current = key;
      playGammaFlipChime();
    }
  }, [soundEnabled, liveData]);

  // Soft 2-note pre-alert chime when SPX enters <=5 pts of Gamma Flip with all Sniper Pack guards green
  useEffect(() => {
    if (!soundEnabled || !liveData || liveData.source !== "LIVE_FEED") return;
    if (!liveData.pre_armed || liveData.triggered_alert) return;
    const key = `${liveData.session_date}:${liveData.pre_armed_direction ?? "PRE"}`;
    if (preArmChimedRef.current !== key) {
      preArmChimedRef.current = key;
      playPreArmedChime();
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
  const gflipDist = liveData ? liveData.spot - liveData.gamma_flip : 0;
  const trig = liveData?.triggered_alert ?? null;

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <ArrowLeftRight className="h-5 w-5 text-sky-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Live Dealer Gamma-Flip Core Scalp — {TIER_LABELS[config.deltaTier]} ({config.windowStart}–
              {config.windowEnd} CST)
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            1x/Day Intraday Momentum Scalp on Dealer Gamma-Flip Cross (VIX ≥{" "}
            {config.requireVixGate ? config.minVix : 0}): locked{" "}
            <strong className="text-slate-200">-35% SL</strong>,{" "}
            <strong className="text-slate-200">Trail +40% arm / 20% pullback / +15% floor</strong>,{" "}
            <strong className="text-slate-200">+150% Hard TP</strong>, and{" "}
            <strong className="text-slate-200">45m Time Stop</strong> (14:45 CST EOD flatten) with live Entry &amp; Exit Gmail alerts.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-[11px] font-semibold ${
              liveData?.webhooks_configured && config.autoAlertEnabled
                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                : "border-slate-700 bg-[#0b111b] text-slate-300"
            }`}
          >
            <BellRing className="h-3.5 w-3.5" />
            {!config.autoAlertEnabled
              ? "Auto Alerts Paused"
              : liveData?.webhooks_configured
                ? `Auto Entry + Exit Alerts • Gmail`
                : `Auto Entry + Exit • Log + Chime`}
          </span>
          <button
            type="button"
            onClick={() => {
              const next = !soundEnabled;
              setSoundEnabled(next);
              if (next) playGammaFlipChime();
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
            href="/simulated-gamma-flip"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0b111b] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-500/50 hover:text-white transition-colors"
          >
            <FastForward className="h-3.5 w-3.5 text-sky-400" />
            Simulated Scalp
          </Link>
          <Link
            href="/historical-gamma-flip"
            className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
          >
            <LineChart className="h-3.5 w-3.5" />
            Historical (5-Yr)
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

      {/* Synced Controls Bar (Persists Directly to Backend Alert Config) */}
      <GammaFlipControlsBar
        config={config}
        onChange={updateConfig}
        showAutoAlertToggle
        savingBackend={savingBackend}
        savedToast={savedToast}
        backendSyncError={backendSyncError}
      />

      {/* Rolling 10-Trade Edge-Decay Kill Switch */}
      {liveData?.kill_switch && (
        <section
          aria-label="Gamma-Flip Rolling 10-Trade Kill Switch"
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
                (Halts if PnL &lt; -$500 OR WR &lt; 40%, min {liveData.kill_switch.min_trades_to_trip}t)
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

      {/* Pre-Armed Heads-Up Banner (<= 5 pts to Gamma Flip, UI + Soft Chime Only) */}
      {liveData?.pre_armed && !trig && liveData.recommendation && (
        <section className="rounded-lg border border-amber-400/60 bg-amber-500/12 p-3.5 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex h-2.5 w-2.5 rounded-full bg-amber-400 animate-pulse" />
              <h2 className="text-xs font-bold tracking-wider text-amber-200 uppercase">
                PRE-ARMED (SPX {Math.abs(liveData.dist_to_gflip_pts).toFixed(1)}p FROM GAMMA FLIP) — STAGE{" "}
                {liveData.pre_armed_direction === "LONG_CALL" ? "LONG CALL" : "LONG PUT"} NOW
              </h2>
            </div>
            <div className="flex items-center gap-2">
              <span className="rounded border border-amber-400/40 bg-amber-500/15 px-2 py-0.5 font-mono-num text-[10px] font-bold text-amber-200">
                UI Heads-Up Only • Gmail Fires on Bar Close
              </span>
              <button
                type="button"
                onClick={() => void handleCopyTicket()}
                className="inline-flex items-center gap-1 rounded border border-amber-400/50 bg-amber-500/20 px-2.5 py-1 text-[11px] font-bold text-amber-100 hover:bg-amber-500/30"
              >
                {copiedTicket ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                Stage / Copy Ticket
              </button>
            </div>
          </div>
          <div className="rounded border border-amber-500/30 bg-[#070b11] px-3 py-2 font-mono-num text-xs text-amber-100">
            {liveData.recommendation.order_ticket_text}
          </div>
        </section>
      )}

      {/* Full Live Scalp Monitor Banner (Active OPEN or Realized CLOSED Position) */}
      {trig && (
        <section
          className={`rounded-lg border p-4 space-y-3 ${
            trig.status === "OPEN"
              ? "border-sky-500/50 bg-sky-500/10"
              : (trig.exit_natural_pnl ?? 0) >= 0
                ? "border-emerald-500/50 bg-emerald-500/10"
                : "border-rose-500/50 bg-rose-500/10"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <BellRing className="h-4 w-4 text-emerald-300" />
              <h2 className="text-xs font-bold tracking-wider text-white uppercase">
                {trig.status === "OPEN"
                  ? `Live Scalp Monitor OPEN (${trig.session_date} • Entered ${trig.triggered_time_cst})`
                  : `Scalp Closed (${trig.session_date} • ${trig.triggered_time_cst} → ${trig.exit_time_cst ?? ""})`}
              </h2>
              {trig.status === "OPEN" ? (
                <span
                  className={`rounded border px-2 py-0.5 font-mono-num text-[10px] font-bold uppercase ${
                    trig.trail_armed
                      ? "border-emerald-400/50 bg-emerald-500/20 text-emerald-200"
                      : "border-amber-400/40 bg-amber-500/15 text-amber-200"
                  }`}
                >
                  {trig.trail_armed ? "TRAIL ARMED (+15% Floor Locked)" : "SL -35% Active"}
                </span>
              ) : trig.exit_reason ? (
                <span
                  className={`rounded border px-2 py-0.5 font-mono-num text-[10px] font-bold uppercase ${exitReasonBadge(
                    trig.exit_reason
                  )}`}
                >
                  {trig.exit_reason.replace("_", " ")}
                </span>
              ) : null}
            </div>

            <div className="flex flex-wrap items-center gap-2 font-mono-num text-[11px]">
              {trig.webhook_dispatched && (
                <span className="rounded border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 font-semibold text-sky-200">
                  Entry Gmail Sent
                </span>
              )}
              {trig.exit_webhook_dispatched && (
                <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 font-semibold text-emerald-200">
                  Exit Gmail Sent
                </span>
              )}
              {trig.status === "OPEN" && trig.unrealized_pnl != null && (
                <span
                  className={`rounded border px-2 py-0.5 font-bold ${
                    trig.unrealized_pnl >= 0
                      ? "border-emerald-400/50 bg-emerald-500/20 text-emerald-200"
                      : "border-rose-400/50 bg-rose-500/20 text-rose-200"
                  }`}
                >
                  Live MTM: {fmtSignedUsd(trig.unrealized_pnl)} (
                  {(trig.unrealized_roi_pct ?? 0) >= 0 ? "+" : ""}
                  {(trig.unrealized_roi_pct ?? 0).toFixed(1)}%)
                </span>
              )}
              {trig.status === "CLOSED" && trig.exit_natural_pnl != null && (
                <span
                  className={`rounded border px-2 py-0.5 font-bold ${
                    trig.exit_natural_pnl >= 0
                      ? "border-emerald-400/50 bg-emerald-500/20 text-emerald-200"
                      : "border-rose-400/50 bg-rose-500/20 text-rose-200"
                  }`}
                >
                  Realized: {fmtSignedUsd(trig.exit_natural_pnl)} (
                  {(trig.exit_roi_pct ?? 0) >= 0 ? "+" : ""}
                  {(trig.exit_roi_pct ?? 0).toFixed(1)}%)
                </span>
              )}
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6 font-mono-num text-xs">
            <div className="rounded border border-slate-800 bg-[#070b11] p-2">
              <div className="text-[10px] text-slate-500 uppercase">Contract / Entry</div>
              <div className="font-bold text-white">
                {fmtStrike(trig.primary.strike)}
                {trig.primary.right} @ ${trig.primary.ask.toFixed(2)}
              </div>
              <div className="text-[10px] text-slate-400">SPX {trig.spot_at_trigger.toFixed(1)}</div>
            </div>
            <div className="rounded border border-slate-800 bg-[#070b11] p-2">
              <div className="text-[10px] text-slate-500 uppercase">
                {trig.status === "OPEN" ? "Live Bid / Peak" : "Exit Bid / Peak"}
              </div>
              <div className="font-bold text-sky-300">
                ${(trig.status === "OPEN" ? trig.current_bid ?? trig.primary.bid : trig.exit_bid ?? 0).toFixed(2)}
              </div>
              <div className="text-[10px] text-slate-400">
                Peak ${(trig.peak_bid ?? trig.primary.ask).toFixed(2)}
              </div>
            </div>
            <div className="rounded border border-slate-800 bg-[#070b11] p-2">
              <div className="text-[10px] text-slate-500 uppercase">
                {trig.trail_armed ? "Active Trail Stop" : "Strict SL (-35%)"}
              </div>
              <div
                className={`font-bold ${
                  trig.trail_armed ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                ${(trig.active_stop_price ?? trig.primary.stop_loss_price).toFixed(2)}
              </div>
              <div className="text-[10px] text-slate-400">
                Init SL ${trig.primary.stop_loss_price.toFixed(2)}
              </div>
            </div>
            <div className="rounded border border-slate-800 bg-[#070b11] p-2">
              <div className="text-[10px] text-slate-500 uppercase">Trail Arm (+40%)</div>
              <div className="font-bold text-amber-300">
                ${trig.primary.trail_arm_price.toFixed(2)}
              </div>
              <div className="text-[10px] text-slate-400">
                Flr ${trig.primary.trail_floor_price.toFixed(2)} (+15%)
              </div>
            </div>
            <div className="rounded border border-slate-800 bg-[#070b11] p-2">
              <div className="text-[10px] text-slate-500 uppercase">Hard TP (+150%)</div>
              <div className="font-bold text-emerald-300">
                ${trig.primary.take_profit_price.toFixed(2)}
              </div>
              <div className="text-[10px] text-slate-400">2.50x Entry</div>
            </div>
            <div className="rounded border border-slate-800 bg-[#070b11] p-2">
              <div className="text-[10px] text-slate-500 uppercase">45m Time Stop</div>
              <div className="font-bold text-white">
                {trig.status === "OPEN"
                  ? `${trig.minutes_remaining}m left`
                  : `Held ${trig.minutes_held}m`}
              </div>
              <div className="text-[10px] text-slate-400">
                {trig.status === "OPEN" ? `${trig.minutes_held}m elapsed` : "14:45 CST EOD cap"}
              </div>
            </div>
          </div>

          <div className="rounded-md border border-slate-700/80 bg-[#070b11] px-3 py-2 font-mono-num text-[11px] font-semibold text-slate-200">
            {trig.primary.order_ticket_text}
          </div>
        </section>
      )}

      {liveError && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-xs text-rose-300 flex items-center gap-2">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>{liveError}</span>
        </div>
      )}

      {/* Live Readiness Banner & Intraday Telemetry */}
      {liveData && (
        <>
          <section className={`rounded-lg border p-4 space-y-3 ${readinessBannerStyle}`}>
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded border border-current/35 px-2 py-0.5 font-mono-num text-[10px] font-bold uppercase">
                    {liveData.readiness.replaceAll("_", " ")}
                  </span>
                  <span className="font-mono-num text-[11px] opacity-85">
                    {liveData.session_date} • {liveData.time_cst} • Source: {liveData.source}
                  </span>
                  {liveData.max_entry_ask != null && (
                    <span className="rounded border border-amber-400/40 bg-amber-500/15 px-2 py-0.5 font-mono-num text-[10px] font-bold text-amber-200">
                      Risk Cap ≤ ${liveData.max_entry_ask.toFixed(0)}
                    </span>
                  )}
                </div>
                <h2 className="text-sm font-bold tracking-wide text-white">{liveData.headline}</h2>
                <p className="text-xs opacity-90">{liveData.subheadline}</p>
              </div>
              {liveData.cross_direction && (
                <span
                  className={`rounded-md border px-2.5 py-1 font-mono-num text-xs font-bold uppercase ${
                    liveData.cross_direction === "LONG_CALL"
                      ? "border-emerald-400/50 bg-emerald-500/20 text-emerald-200"
                      : "border-rose-400/50 bg-rose-500/20 text-rose-200"
                  }`}
                >
                  {liveData.cross_direction === "LONG_CALL"
                    ? "▲ Upward GFlip Reclaim (CALL)"
                    : "▼ Downward GFlip Break (PUT)"}
                </span>
              )}
            </div>

            {/* Live Telemetry Strip */}
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-8 font-mono-num text-xs">
              <div className="rounded border border-slate-800/80 bg-[#070b11]/90 p-2">
                <div className="text-[10px] text-slate-500 uppercase">SPX Spot</div>
                <div className="mt-0.5 font-bold text-white">{liveData.spot.toFixed(2)}</div>
                <div className="text-[10px] text-slate-400">
                  Prev {liveData.prev_close.toFixed(2)}
                </div>
              </div>
              <div className="rounded border border-amber-500/30 bg-[#070b11]/90 p-2">
                <div className="text-[10px] text-amber-300/90 uppercase">Gamma Flip</div>
                <div className="mt-0.5 font-bold text-amber-300">
                  {liveData.gamma_flip.toFixed(2)}
                </div>
                <div className="text-[10px] text-slate-400">
                  {gflipDist >= 0 ? "+" : ""}
                  {gflipDist.toFixed(1)}p vs GFlip
                </div>
              </div>
              <div className="rounded border border-slate-800/80 bg-[#070b11]/90 p-2">
                <div className="text-[10px] text-slate-500 uppercase">VIX / Floor</div>
                <div
                  className={`mt-0.5 font-bold ${
                    !config.requireVixGate || liveData.vix >= config.minVix
                      ? "text-emerald-400"
                      : "text-rose-400"
                  }`}
                >
                  {liveData.vix.toFixed(2)}
                </div>
                <div className="text-[10px] text-slate-400">
                  VIX1D {liveData.vix1d.toFixed(2)}
                </div>
              </div>
              <div className="rounded border border-slate-800/80 bg-[#070b11]/90 p-2">
                <div className="text-[10px] text-slate-500 uppercase">EMA 9</div>
                <div className="mt-0.5 font-bold text-violet-300">{liveData.ema9.toFixed(2)}</div>
                <div className="text-[10px] text-slate-400">
                  {liveData.spot >= liveData.ema9 ? "Above EMA9" : "Below EMA9"}
                </div>
              </div>
              <div className="rounded border border-slate-800/80 bg-[#070b11]/90 p-2">
                <div className="text-[10px] text-slate-500 uppercase">Bar Body</div>
                <div
                  className={`mt-0.5 font-bold ${
                    liveData.bar_body >= 0 ? "text-emerald-300" : "text-rose-300"
                  }`}
                >
                  {liveData.bar_body >= 0 ? "+" : ""}
                  {liveData.bar_body.toFixed(2)}p
                </div>
                <div className="text-[10px] text-slate-400">ATR14 {liveData.atr14.toFixed(2)}</div>
              </div>
              <div className="rounded border border-slate-800/80 bg-[#070b11]/90 p-2">
                <div className="text-[10px] text-slate-500 uppercase">5-Min Mom</div>
                <div
                  className={`mt-0.5 font-bold ${
                    liveData.mom5 >= 0 ? "text-emerald-300" : "text-rose-300"
                  }`}
                >
                  {liveData.mom5 >= 0 ? "+" : ""}
                  {liveData.mom5.toFixed(2)}p
                </div>
                <div className="text-[10px] text-slate-400">
                  Need ±{(0.7 * liveData.atr14).toFixed(2)}p
                </div>
              </div>
              <div className="rounded border border-slate-800/80 bg-[#070b11]/90 p-2">
                <div className="text-[10px] text-slate-500 uppercase">Net GEX</div>
                <div
                  className={`mt-0.5 font-bold ${
                    liveData.net_gex >= 0 ? "text-emerald-300" : "text-rose-300"
                  }`}
                >
                  {fmtGex(liveData.net_gex)}
                </div>
                <div className="text-[10px] text-slate-400">
                  CW {liveData.call_wall.toFixed(0)} / PW {liveData.put_wall.toFixed(0)}
                </div>
              </div>
              <div className="rounded border border-slate-800/80 bg-[#070b11]/90 p-2">
                <div className="text-[10px] text-slate-500 uppercase">Warmup</div>
                <div
                  className={`mt-0.5 font-bold ${
                    liveData.warmup_bars >= 15 ? "text-emerald-400" : "text-amber-300"
                  }`}
                >
                  {liveData.warmup_bars} / 15
                </div>
                <div className="text-[10px] text-slate-400">
                  EM ±{liveData.expected_move.toFixed(1)}p
                </div>
              </div>
            </div>
          </section>

          {/* Main 2-Column Desk: Protective Gates + Exact Core Scalp Order Ticket */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
            {/* Left: 6 Protective Gates */}
            <section className="lg:col-span-6 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <ShieldCheck className="h-4 w-4 text-sky-400" />
                  <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                    8 Protective Gates — Sniper Pack + Core Scalp
                  </h2>
                </div>
                <span className="font-mono-num text-[10px] text-slate-400">
                  1x/Day • 45m Max Hold
                </span>
              </div>

              <div className="space-y-2">
                {liveData.gates.map((g) => (
                  <div
                    key={g.key}
                    className="rounded-md border border-slate-800/80 bg-[#070b11] p-2.5 flex items-start justify-between gap-3"
                  >
                    <div className="flex items-start gap-2.5 min-w-0">
                      <div className="mt-0.5">{gateIcon(g.status)}</div>
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-xs font-semibold text-slate-100">{g.label}</span>
                          <span className="font-mono-num text-[11px] font-semibold text-sky-300">
                            {g.value}
                          </span>
                        </div>
                        <div className="mt-0.5 text-[11px] text-slate-400 break-words">
                          {g.detail}
                        </div>
                      </div>
                    </div>
                    <span
                      className={`shrink-0 rounded border px-1.5 py-0.5 font-mono-num text-[10px] font-bold ${gateBadgeClass(
                        g.status
                      )}`}
                    >
                      {g.status}
                    </span>
                  </div>
                ))}
              </div>
            </section>

            {/* Right: Exact Strike & Core Scalp Broker Bracket Ticket */}
            <section className="lg:col-span-6 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                  Exact 0DTE Core Scalp Ticket &amp; Broker Bracket ({TIER_LABELS[config.deltaTier]})
                </h2>
                {rec && (
                  <button
                    type="button"
                    onClick={() => void handleCopyTicket()}
                    className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#070b11] px-2 py-1 text-[11px] font-semibold text-slate-200 hover:border-sky-500/50 hover:text-white transition-colors"
                  >
                    {copiedTicket ? (
                      <>
                        <Check className="h-3 w-3 text-emerald-400" />
                        Copied
                      </>
                    ) : (
                      <>
                        <Copy className="h-3 w-3" />
                        Copy Ticket
                      </>
                    )}
                  </button>
                )}
              </div>

              {rec ? (
                <div className="space-y-3">
                  {/* Primary Order Line */}
                  <div
                    className={`rounded-md border p-3 font-mono-num ${
                      rec.right === "C"
                        ? "border-emerald-500/40 bg-emerald-500/10"
                        : "border-rose-500/40 bg-rose-500/10"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-sm font-bold text-white">
                        BUY 1x {liveData.ticker} {rec.expiration} {fmtStrike(rec.strike)}
                        {rec.right} ({rec.right === "C" ? "LONG CALL SCALP" : "LONG PUT SCALP"})
                      </span>
                      <span className="rounded border border-white/20 bg-black/30 px-2 py-0.5 text-[11px] font-bold text-white">
                        {Math.round(Math.abs(rec.delta) * 100)}Δ
                      </span>
                    </div>
                    <div className="mt-1.5 text-xs text-slate-200">{rec.order_ticket_text}</div>
                  </div>

                  {/* Core Scalp 4-Card Broker Bracket */}
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 font-mono-num text-xs">
                    <div className="rounded border border-slate-800 bg-[#070b11] p-2">
                      <div className="text-[10px] text-slate-500 uppercase">Entry Ask / Lim</div>
                      <div className="mt-0.5 text-sm font-bold text-sky-300">
                        ${rec.ask.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        Lim ${rec.limit_entry.toFixed(2)} • Sprd {(rec.spread_pct * 100).toFixed(1)}%
                      </div>
                    </div>
                    <div className="rounded border border-rose-500/35 bg-rose-500/8 p-2">
                      <div className="text-[10px] text-rose-300 uppercase">Strict SL (-35%)</div>
                      <div className="mt-0.5 text-sm font-bold text-rose-300">
                        ${rec.stop_loss_price.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-300">
                        SL Risk ~${rec.stop_loss_risk_contract.toFixed(0)}
                      </div>
                    </div>
                    <div className="rounded border border-amber-500/35 bg-amber-500/8 p-2">
                      <div className="text-[10px] text-amber-300 uppercase">Trail Arm (+40%)</div>
                      <div className="mt-0.5 text-sm font-bold text-amber-300">
                        ${rec.trail_arm_price.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-300">
                        20% dd • Flr ${rec.trail_floor_price.toFixed(2)}
                      </div>
                    </div>
                    <div className="rounded border border-emerald-500/35 bg-emerald-500/8 p-2">
                      <div className="text-[10px] text-emerald-300 uppercase">Hard TP (+150%)</div>
                      <div className="mt-0.5 text-sm font-bold text-emerald-300">
                        ${rec.take_profit_price.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-300">
                        Time Stop: {rec.time_stop_minutes}m
                      </div>
                    </div>
                  </div>

                  {/* Core Scalp Playbook Rules */}
                  <div className="rounded-md border border-slate-800/80 bg-[#070b11] p-3 text-[11px] text-slate-300 space-y-1">
                    <div className="font-bold uppercase tracking-wider text-sky-300 text-[10px]">
                      Locked Core Scalp Exit Protocol (100% Parity Across Live, Sim &amp; Historical)
                    </div>
                    <p className="text-slate-400">
                      1) Attach strict resting{" "}
                      <span className="font-mono-num text-rose-300">
                        -35% SL (${rec.stop_loss_price.toFixed(2)}, ~${rec.stop_loss_risk_contract.toFixed(0)} risk)
                      </span>
                      . 2) Once option Bid hits{" "}
                      <span className="font-mono-num text-amber-300">
                        +40% (${rec.trail_arm_price.toFixed(2)})
                      </span>
                      , arm trailing stop at{" "}
                      <span className="font-mono-num text-emerald-300">
                        max(${rec.trail_floor_price.toFixed(2)} [+15%], 80% of Peak Bid)
                      </span>
                      . 3) Take full profit at{" "}
                      <span className="font-mono-num text-emerald-300">
                        +150% (${rec.take_profit_price.toFixed(2)})
                      </span>{" "}
                      or flatten at <strong>{rec.time_stop_minutes} minutes</strong> (or 14:45 CST EOD).
                    </p>
                  </div>

                  {liveData.alt_tier_recommendation && (
                    <AltTierCard
                      cand={liveData.alt_tier_recommendation}
                      onSelectTier={(tier) => updateConfig({ deltaTier: tier })}
                    />
                  )}
                </div>
              ) : (
                <div className="rounded-md border border-slate-800 bg-[#070b11] p-6 text-center space-y-1.5">
                  <div className="text-xs font-semibold text-slate-300">
                    No Qualifying {TIER_LABELS[config.deltaTier]} Contract
                  </div>
                  <p className="text-[11px] text-slate-500">
                    {config.maxEntryAsk != null
                      ? `Waiting for a qualifying ${TIER_LABELS[config.deltaTier]} quote priced ≤ $${config.maxEntryAsk.toFixed(0)} Ask (or widen/uncap Risk Cap).`
                      : "Waiting for live 0DTE SPX option quotes inside the selected delta band."}
                  </p>
                </div>
              )}
            </section>
          </div>
        </>
      )}
    </div>
  );
}
