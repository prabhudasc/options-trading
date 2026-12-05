"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowDownRight,
  ArrowUpRight,
  BellRing,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  Info,
  LineChart,
  RefreshCw,
  ShieldCheck,
  Timer,
  Volume2,
  VolumeX,
  XCircle,
} from "lucide-react";
import { Last30mControlsBar, useLast30mConfig } from "@/components/Last30mControlsBar";
import { useMarketStreamContext } from "@/context/MarketStreamContext";
import type {
  Last30mGateStatus,
  Last30mLiveResponse,
  Last30mSpreadCandidate,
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

function playAlertChime(): void {
  if (typeof window === "undefined") return;
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    const notes = [880, 1174.66]; // A5 -> D6 crisp two-tone chime
    notes.forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, now + idx * 0.14);
      gain.gain.setValueAtTime(0.0001, now + idx * 0.14);
      gain.gain.exponentialRampToValueAtTime(0.18, now + idx * 0.14 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.14 + 0.28);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + idx * 0.14);
      osc.stop(now + idx * 0.14 + 0.3);
    });
  } catch {
    // Ignore autoplay/WebAudio restrictions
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

function SpreadMiniSummary({
  label,
  cand,
  onSelectWidth,
}: {
  label: string;
  cand: Last30mSpreadCandidate;
  onSelectWidth: (width: number) => void;
}) {
  return (
    <div className="rounded-md border border-slate-800 bg-[#070b11] p-2.5 flex flex-wrap items-center justify-between gap-2">
      <div className="space-y-0.5">
        <div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
          {label} ({cand.wing_width}-Wide Alternate)
        </div>
        <div className="font-mono-num text-xs font-semibold text-slate-200">
          SELL {fmtStrike(cand.short_strike)}
          {cand.right} / BUY {fmtStrike(cand.long_strike)}
          {cand.right} • Δ {Math.abs(cand.short_delta).toFixed(2)} • Lim{" "}
          <span className="text-emerald-300">${cand.credit_limit.toFixed(2)}</span> (Nat $
          {cand.credit_natural.toFixed(2)}) • Risk ${cand.max_risk_contract.toFixed(0)}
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

export default function LiveLast30MinsPage() {
  const { marketState } = useMarketStreamContext();
  const { config, updateConfig } = useLast30mConfig();

  const [liveData, setLiveData] = useState<Last30mLiveResponse | null>(null);
  const [liveLoading, setLiveLoading] = useState<boolean>(true);
  const [liveError, setLiveError] = useState<string | null>(null);
  const [copiedTicket, setCopiedTicket] = useState<boolean>(false);
  const [soundEnabled, setSoundEnabled] = useState<boolean>(true);
  const chimedSessionRef = useRef<string | null>(null);

  const fetchLive = useCallback(async () => {
    setLiveError(null);
    const params = new URLSearchParams({
      ticker: "SPX",
      wing_width: String(config.wingWidth),
      delta_min: String(config.deltaMin),
      delta_max: String(config.deltaMax),
      entry_time_cst: config.entryTime,
      require_gex_alignment: String(config.requireGex),
      require_day_direction: String(config.requireDayDir),
      require_wall_intact: String(config.requireWallIntact),
      require_contango: String(config.requireContango),
      anchor_to_wall: String(config.anchorToWall),
    });
    try {
      const res = await fetch(`${API_BASE}/api/last30m/live?${params.toString()}`);
      if (!res.ok) throw new Error(`Live readiness HTTP ${res.status}`);
      const json = (await res.json()) as Last30mLiveResponse;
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

  // Play browser chime once per session when live 14:30 alert fires or flips ACTIONABLE
  useEffect(() => {
    if (!soundEnabled || !liveData) return;
    if (liveData.source !== "LIVE_FEED") return;
    const isLiveAlert = Boolean(liveData.triggered_alert) || liveData.readiness === "ACTIONABLE";
    if (!isLiveAlert) return;
    const chimeKey = `${liveData.session_date}:${liveData.triggered_alert?.alert_id ?? "actionable"}`;
    if (chimedSessionRef.current !== chimeKey) {
      chimedSessionRef.current = chimeKey;
      playAlertChime();
    }
  }, [soundEnabled, liveData]);

  const handleCopyTicket = async () => {
    if (!liveData?.recommendation?.order_ticket_text) return;
    try {
      await navigator.clipboard.writeText(liveData.recommendation.order_ticket_text);
      setCopiedTicket(true);
      setTimeout(() => setCopiedTicket(false), 2000);
    } catch {
      // Clipboard may be unavailable in non-HTTPS test environments
    }
  };

  const wallGauge = useMemo(() => {
    if (!liveData || liveData.spot <= 0) return null;
    const lo = Math.min(liveData.put_wall, liveData.spot, liveData.day_open) - 10;
    const hi = Math.max(liveData.call_wall, liveData.spot, liveData.day_open) + 10;
    const span = Math.max(1, hi - lo);
    const pct = (v: number) => Math.max(2, Math.min(98, ((v - lo) / span) * 100));
    return {
      pwPct: pct(liveData.put_wall),
      cwPct: pct(liveData.call_wall),
      spotPct: pct(liveData.spot),
      openPct: pct(liveData.day_open),
    };
  }, [liveData]);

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

  return (
    <div className="space-y-4">
      {/* Page Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <Timer className="h-5 w-5 text-sky-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Live Last 30 Mins — {config.entryTime} CST GEX Wall-Intact Desk
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Real-time 25–35Δ credit spread readiness backed by intact dealer GEX walls + EOD mean reversion (POS GEX + Up Day → Bear Call; NEG GEX + Down Day → Bull Put; hold to 15:00 CST cash settlement).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-[11px] font-semibold ${
              liveData?.webhooks_configured
                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                : "border-slate-700 bg-[#0b111b] text-slate-300"
            }`}
            title="Backend automatically fires 1x/day at 14:30 CST when all Strategy H gates pass"
          >
            <BellRing className="h-3.5 w-3.5" />
            {liveData?.webhooks_configured
              ? "Auto 14:30 Alert • Gmail / Webhook + Log"
              : "Auto 14:30 Alert • Log + Chime"}
          </span>
          <button
            type="button"
            onClick={() => {
              const next = !soundEnabled;
              setSoundEnabled(next);
              if (next) playAlertChime();
            }}
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-semibold transition-colors ${
              soundEnabled
                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20"
                : "border-slate-700 bg-[#0b111b] text-slate-400 hover:text-slate-200"
            }`}
            aria-label={soundEnabled ? "Mute alert chime" : "Enable alert chime"}
          >
            {soundEnabled ? <Volume2 className="h-3.5 w-3.5" /> : <VolumeX className="h-3.5 w-3.5" />}
            {soundEnabled ? "Chime On" : "Muted"}
          </button>
          <Link
            href="/historical-last-30-mins"
            className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
          >
            <LineChart className="h-3.5 w-3.5" />
            Historical Last 30 Mins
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

      {/* Synced Strategy Preset Strip */}
      <Last30mControlsBar config={config} onChange={updateConfig} />

      {/* Today's Fired 14:30 CST Automatic Alert Card */}
      {liveData?.triggered_alert && (
        <section className="rounded-lg border border-emerald-500/50 bg-emerald-500/10 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <BellRing className="h-4 w-4 text-emerald-300" />
              <h2 className="text-xs font-bold tracking-wider text-emerald-200 uppercase">
                14:30 CST Alert Fired Today ({liveData.triggered_alert.session_date} •{" "}
                {liveData.triggered_alert.triggered_time_cst})
              </h2>
            </div>
            <div className="flex flex-wrap items-center gap-2 font-mono-num text-[11px]">
              <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 font-semibold text-emerald-200">
                SPX {liveData.triggered_alert.spot_at_trigger.toFixed(2)} (
                {liveData.triggered_alert.day_change_pts >= 0 ? "+" : ""}
                {liveData.triggered_alert.day_change_pts.toFixed(1)}p)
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
                Primary 10-Wide Ticket
              </div>
              <div className="text-sm font-bold text-white">
                SELL {fmtStrike(liveData.triggered_alert.primary_10w.short_strike)}
                {liveData.triggered_alert.primary_10w.right} / BUY{" "}
                {fmtStrike(liveData.triggered_alert.primary_10w.long_strike)}
                {liveData.triggered_alert.primary_10w.right}
              </div>
              <div className="text-slate-300">
                Lim{" "}
                <strong className="text-emerald-300">
                  ${liveData.triggered_alert.primary_10w.credit_limit.toFixed(2)}
                </strong>{" "}
                • Nat ${liveData.triggered_alert.primary_10w.credit_natural.toFixed(2)} • Risk $
                {liveData.triggered_alert.primary_10w.max_risk_contract.toFixed(0)} • |Δ|{" "}
                {Math.abs(liveData.triggered_alert.primary_10w.short_delta).toFixed(2)}
              </div>
            </div>

            {liveData.triggered_alert.alt_5w && (
              <div className="rounded-md border border-slate-700 bg-[#070b11] p-3 space-y-1">
                <div className="text-[10px] font-bold uppercase tracking-wider text-sky-300">
                  Alternate 5-Wide Ticket
                </div>
                <div className="text-sm font-bold text-white">
                  SELL {fmtStrike(liveData.triggered_alert.alt_5w.short_strike)}
                  {liveData.triggered_alert.alt_5w.right} / BUY{" "}
                  {fmtStrike(liveData.triggered_alert.alt_5w.long_strike)}
                  {liveData.triggered_alert.alt_5w.right}
                </div>
                <div className="text-slate-300">
                  Lim{" "}
                  <strong className="text-emerald-300">
                    ${liveData.triggered_alert.alt_5w.credit_limit.toFixed(2)}
                  </strong>{" "}
                  • Nat ${liveData.triggered_alert.alt_5w.credit_natural.toFixed(2)} • Risk $
                  {liveData.triggered_alert.alt_5w.max_risk_contract.toFixed(0)} • |Δ|{" "}
                  {Math.abs(liveData.triggered_alert.alt_5w.short_delta).toFixed(2)}
                </div>
              </div>
            )}
          </div>
        </section>
      )}

      {/* Live Readiness Tracker (7) + Exact Recommendation Card (5) */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        {/* LEFT: Live GEX Wall-Intact Readiness Tracker */}
        <section className="xl:col-span-7 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-sky-400" />
              <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                Live {config.entryTime} CST GEX Wall-Intact Readiness Tracker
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
                {liveData.minutes_to_entry != null && liveData.minutes_to_entry > 0 && (
                  <span className="font-mono-num rounded bg-black/30 px-2 py-0.5 text-xs font-bold">
                    T-{liveData.minutes_to_entry}m to {liveData.entry_time_cst} CST
                  </span>
                )}
              </div>
              <p className="mt-1 text-xs opacity-90">{liveData.subheadline}</p>
            </div>
          )}

          {liveData && liveData.spot > 0 && (
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6 font-mono-num">
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">SPX Spot</div>
                <div className="mt-0.5 text-sm font-bold text-white">
                  {liveData.spot.toFixed(2)}
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Day Move</div>
                <div
                  className={`mt-0.5 text-sm font-bold ${
                    liveData.day_change_pts >= 0 ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {liveData.day_change_pts >= 0 ? "+" : ""}
                  {liveData.day_change_pts.toFixed(1)}p
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Net GEX</div>
                <div
                  className={`mt-0.5 text-sm font-bold ${
                    liveData.net_gex >= 0 ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {fmtGex(liveData.net_gex)}
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Call Wall</div>
                <div className="mt-0.5 text-sm font-bold text-emerald-300">
                  {liveData.call_wall.toFixed(1)}
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">Put Wall</div>
                <div className="mt-0.5 text-sm font-bold text-rose-300">
                  {liveData.put_wall.toFixed(1)}
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-2.5">
                <div className="text-[10px] text-slate-500 uppercase">VIX1D / VIX</div>
                <div
                  className={`mt-0.5 text-sm font-bold ${
                    liveData.is_contango ? "text-emerald-400" : "text-amber-400"
                  }`}
                >
                  {liveData.vix1d.toFixed(1)}/{liveData.vix.toFixed(1)}
                </div>
              </div>
            </div>
          )}

          {liveData && wallGauge && (
            <div className="rounded border border-slate-800/80 bg-[#070b11] p-3 space-y-2">
              <div className="flex items-center justify-between text-[10px] font-mono-num text-slate-400">
                <span className="text-rose-300 font-semibold">
                  Put Wall {liveData.put_wall.toFixed(1)}
                </span>
                <span>
                  Open {liveData.day_open.toFixed(1)} • Spot{" "}
                  <strong className="text-white">{liveData.spot.toFixed(2)}</strong>
                </span>
                <span className="text-emerald-300 font-semibold">
                  Call Wall {liveData.call_wall.toFixed(1)}
                </span>
              </div>
              <div className="relative h-3 rounded-full bg-slate-800/90 overflow-visible">
                <div
                  style={{ left: `${wallGauge.pwPct}%` }}
                  className="absolute top-0 bottom-0 w-1 -translate-x-1/2 rounded-full bg-rose-400"
                  title={`Put Wall ${liveData.put_wall.toFixed(1)}`}
                />
                <div
                  style={{ left: `${wallGauge.cwPct}%` }}
                  className="absolute top-0 bottom-0 w-1 -translate-x-1/2 rounded-full bg-emerald-400"
                  title={`Call Wall ${liveData.call_wall.toFixed(1)}`}
                />
                <div
                  style={{ left: `${wallGauge.openPct}%` }}
                  className="absolute -top-0.5 -bottom-0.5 w-0.5 -translate-x-1/2 bg-slate-400"
                  title={`Day Open ${liveData.day_open.toFixed(1)}`}
                />
                <div
                  style={{ left: `${wallGauge.spotPct}%` }}
                  className="absolute top-1/2 h-4 w-4 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white bg-sky-400 shadow"
                  title={`SPX Spot ${liveData.spot.toFixed(2)}`}
                />
              </div>
            </div>
          )}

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

        {/* RIGHT: Exact Strike & Credit Recommendation Card */}
        <section className="xl:col-span-5 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 flex flex-col justify-between gap-4">
          <div className="space-y-3">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                Exact Strike &amp; Credit Recommendation
              </h2>
              {rec && (
                <span
                  className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[10px] font-bold uppercase ${
                    rec.strategy === "BEAR_CALL_SPREAD"
                      ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                      : "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  }`}
                >
                  {rec.strategy === "BEAR_CALL_SPREAD" ? (
                    <ArrowDownRight className="h-3 w-3" />
                  ) : (
                    <ArrowUpRight className="h-3 w-3" />
                  )}
                  {rec.strategy === "BEAR_CALL_SPREAD" ? "Bear Call Spread" : "Bull Put Spread"}
                </span>
              )}
            </div>

            {liveData?.readiness === "STAND_DOWN" && rec && (
              <div className="flex items-start gap-2 rounded border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200">
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-400" />
                <span>
                  <strong>Preview Only (Stand Down):</strong> One or more Strategy H gates failed. Strikes below are shown for reference only — do not trade unless all gates align at {config.entryTime} CST.
                </span>
              </div>
            )}

            {rec ? (
              <>
                <div className="rounded-lg border border-slate-700/80 bg-[#070b11] p-3.5 space-y-3">
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <div className="font-mono-num text-lg font-bold text-white">
                      SELL {fmtStrike(rec.short_strike)}
                      {rec.right} / BUY {fmtStrike(rec.long_strike)}
                      {rec.right}
                    </div>
                    <div className="font-mono-num text-[11px] text-slate-400">
                      Exp {rec.expiration} • {rec.wing_width}-Wide • |Δ|{" "}
                      <strong className="text-sky-300">
                        {Math.abs(rec.short_delta).toFixed(2)}
                      </strong>
                    </div>
                  </div>

                  <div className="grid grid-cols-2 gap-2 font-mono-num text-xs">
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
                      <div className="text-[10px] font-bold uppercase text-rose-300">
                        Short Leg (Sell {fmtStrike(rec.short_strike)}
                        {rec.right})
                      </div>
                      <div className="mt-1 text-slate-200">
                        Bid <strong className="text-white">${rec.short_bid.toFixed(2)}</strong> / Ask{" "}
                        <strong className="text-white">${rec.short_ask.toFixed(2)}</strong>
                      </div>
                      <div className="text-[11px] text-slate-400">
                        Mid ${rec.short_mid.toFixed(2)} • {rec.distance_to_short_pts.toFixed(1)} pts OTM
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2.5">
                      <div className="text-[10px] font-bold uppercase text-emerald-300">
                        Long Leg (Buy {fmtStrike(rec.long_strike)}
                        {rec.right})
                      </div>
                      <div className="mt-1 text-slate-200">
                        Bid <strong className="text-white">${rec.long_bid.toFixed(2)}</strong> / Ask{" "}
                        <strong className="text-white">${rec.long_ask.toFixed(2)}</strong>
                      </div>
                      <div className="text-[11px] text-slate-400">
                        Mid ${rec.long_mid.toFixed(2)} • Defined {rec.wing_width}-pt Wing
                      </div>
                    </div>
                  </div>

                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 font-mono-num">
                    <div className="rounded border border-emerald-500/30 bg-emerald-500/8 p-2">
                      <div className="text-[10px] text-emerald-300 uppercase">Limit Credit</div>
                      <div className="mt-0.5 text-base font-bold text-emerald-300">
                        ${rec.credit_limit.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        Net +${rec.net_credit_contract.toFixed(0)}/ct
                      </div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] text-slate-400 uppercase">Natural Cr</div>
                      <div className="mt-0.5 text-base font-bold text-sky-300">
                        ${rec.credit_natural.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">Mid ${rec.credit_mid.toFixed(2)}</div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] text-slate-400 uppercase">Max Risk</div>
                      <div className="mt-0.5 text-base font-bold text-rose-300">
                        ${rec.max_risk_contract.toFixed(0)}
                      </div>
                      <div className="text-[10px] text-slate-500">RoR {rec.return_on_risk_pct.toFixed(1)}%</div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] text-slate-400 uppercase">Breakeven</div>
                      <div className="mt-0.5 text-base font-bold text-white">
                        {rec.breakeven.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">15:00 Settle</div>
                    </div>
                  </div>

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
                  <SpreadMiniSummary
                    label="Compare Alternate Width"
                    cand={liveData.alt_width_recommendation}
                    onSelectWidth={(w) => updateConfig({ wingWidth: w })}
                  />
                )}
              </>
            ) : (
              <div className="rounded-lg border border-slate-800 bg-[#070b11] p-6 text-center text-xs text-slate-400">
                {liveLoading
                  ? "Scanning live 0DTE option chain..."
                  : "No liquid spread matches the current delta & wing-width settings."}
              </div>
            )}
          </div>

          <div className="rounded-md border border-slate-800/80 bg-[#070b11] p-2.5 text-[11px] text-slate-400 leading-relaxed">
            <strong className="text-slate-200">Exit Rule:</strong> Hold to{" "}
            <strong className="text-emerald-300">15:00 CST European cash settlement</strong> (no intraday TP/SL; late-day bid/ask spreads erode early exits).{" "}
            <strong className="text-amber-300">Broker Note:</strong> Robinhood may restrict or auto-close 0DTE spreads near 14:30 CST — brokers supporting full SPX cash settlement (thinkorswim, Tastytrade, IBKR) are preferred.
          </div>
        </section>
      </div>
    </div>
  );
}
