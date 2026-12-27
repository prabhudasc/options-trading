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
  Crosshair,
  Info,
  Lock,
  RefreshCw,
  ShieldCheck,
  TrendingUp,
  Volume2,
  VolumeX,
  XCircle,
} from "lucide-react";
import { useMarketStreamContext } from "@/context/MarketStreamContext";
import type {
  Last30mGateStatus,
  MiddayButterflyLiveResponse,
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

function playButterflyChime(): void {
  if (typeof window === "undefined") return;
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    [659.25, 987.77].forEach((freq, idx) => {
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

function isWithinButterflyWindowCst(timeCst: string | undefined | null): boolean {
  if (!timeCst) return false;
  const match = timeCst.match(/(\d{1,2}):(\d{2})(?::(\d{2}))?/);
  if (!match) return false;
  const h = Number(match[1]);
  const m = Number(match[2]);
  const s = match[3] ? Number(match[3]) : 0;
  const secs = h * 3600 + m * 60 + s;
  return secs >= 12 * 3600 && secs < 12 * 3600 + 15 * 60;
}

export default function LiveMiddayButterflyPage() {
  const { marketState } = useMarketStreamContext();

  const [liveData, setLiveData] = useState<MiddayButterflyLiveResponse | null>(null);
  const [liveLoading, setLiveLoading] = useState<boolean>(true);
  const [rearming, setRearming] = useState<boolean>(false);
  const [liveError, setLiveError] = useState<string | null>(null);

  const handleRearm = useCallback(async () => {
    setRearming(true);
    try {
      const res = await fetch(`${API_BASE}/api/midday-butterfly/kill-switch/rearm`, {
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
    try {
      const res = await fetch(`${API_BASE}/api/midday-butterfly/live?ticker=SPX`);
      if (!res.ok) throw new Error(`Midday Butterfly live HTTP ${res.status}`);
      const json = (await res.json()) as MiddayButterflyLiveResponse;
      setLiveData(json);
    } catch (err) {
      setLiveError(err instanceof Error ? err.message : "Failed to load live readiness.");
    } finally {
      setLiveLoading(false);
    }
  }, []);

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

  // Play browser chime strictly once per session ONLY when the authoritative 20-Wide backend alert fired inside 12:00:00–12:14:59 CST
  useEffect(() => {
    if (!soundEnabled || !liveData || liveData.source !== "LIVE_FEED") return;
    const triggered = liveData.triggered_alert;
    if (!triggered) return;
    if (!isWithinButterflyWindowCst(triggered.triggered_time_cst)) return;
    const key = `${liveData.session_date}:${triggered.alert_id}`;
    if (chimedSessionRef.current !== key) {
      chimedSessionRef.current = key;
      playButterflyChime();
    }
  }, [soundEnabled, liveData]);

  const handleCopyTicket = async () => {
    if (!liveData?.recommendation?.order_ticket_text) return;
    try {
      await navigator.clipboard.writeText(liveData.recommendation.order_ticket_text);
      setCopiedTicket(true);
      setTimeout(() => setCopiedTicket(false), 2000);
    } catch {
      // Ignore clipboard errors in non-HTTPS environments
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
    const lo = rec.long_put_strike;
    const hi = rec.long_call_strike;
    const span = Math.max(1, hi - lo);
    const pct = (v: number) => Math.max(0, Math.min(100, ((v - lo) / span) * 100));
    return {
      beLoPct: pct(rec.lower_breakeven),
      beHiPct: pct(rec.upper_breakeven),
      centerPct: pct(rec.center_strike),
      spotPct: pct(liveData.spot),
    };
  }, [rec, liveData]);

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <Crosshair className="h-5 w-5 text-sky-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Live Midday Butterfly — 12:00–12:15 CST POS_GEX ATM Desk
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Strictly locked 20-Wide ATM Iron Butterfly (tie ↑) • POS_GEX (≥ +$1.0B) + Contango (VIX1D &lt; VIX) • Entry 12:00–12:15 CST (hard cutoff 12:15:00 CST) • Hold to 15:00 CST cash settlement.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-[11px] font-semibold ${
              liveData?.webhooks_configured
                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                : "border-slate-700 bg-[#0b111b] text-slate-300"
            }`}
            title="Backend fires 1x/day strictly in 12:00:00–12:14:59 CST (hard cutoff 12:15:00 CST) matching Simulated & Historical 1:1"
          >
            <BellRing className="h-3.5 w-3.5" />
            {liveData?.webhooks_configured
              ? "Auto Alert 12:00–12:15 (Cutoff 12:15) • Gmail / Webhook + Log"
              : "Auto Alert 12:00–12:15 (Cutoff 12:15) • Log + Chime"}
          </span>
          <button
            type="button"
            onClick={() => {
              const next = !soundEnabled;
              setSoundEnabled(next);
              if (next) playButterflyChime();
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
            href="/historical-midday-butterfly"
            className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-semibold text-sky-300 hover:bg-sky-500/20 transition-colors"
          >
            <TrendingUp className="h-3.5 w-3.5" />
            Historical Midday Butterfly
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

      {/* Locked Production Playbook Strip */}
      <section
        aria-label="Locked Live Midday Butterfly playbook criteria"
        className="rounded-lg border border-emerald-500/30 bg-[#0b111b] p-3 flex flex-wrap items-center gap-2.5"
      >
        <span className="inline-flex items-center gap-1.5 rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-1 text-[10px] font-bold uppercase tracking-wider text-emerald-300">
          <Lock className="h-3 w-3" />
          Strict Playbook Criteria Locked
        </span>
        <div className="flex flex-wrap items-center gap-2 font-mono-num text-[11px]">
          <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
            <span className="text-slate-400">Strike:</span>{" "}
            <strong className="text-white">Nearest ATM 5-pt (Tie ↑)</strong>
          </span>
          <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
            <span className="text-slate-400">Width:</span>{" "}
            <strong className="text-sky-300">20-Wide Only</strong>
          </span>
          <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
            <span className="text-slate-400">Gates:</span>{" "}
            <strong className="text-emerald-300">
              POS_GEX + Contango + Pack M3+ (No Wed/Thu/ME • 0DTE Walls • Smile ≤ +2.0v • No Ext/Low-VIX HOD • No Ext50&gt;+3%/VIX&lt;15)
            </strong>
          </span>
          <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
            <span className="text-slate-400">Entry:</span>{" "}
            <strong className="text-amber-300">12:00–12:15 CST</strong>{" "}
            <span className="text-rose-300">(Hard Cutoff 12:15:00 CST)</span>
          </span>
          <span className="rounded border border-slate-700/80 bg-[#070b11] px-2.5 py-1 text-slate-200">
            <span className="text-slate-400">Exit:</span>{" "}
            <strong className="text-emerald-300">Hold to 15:00 CST Cash Settle</strong>
          </span>
        </div>
      </section>

      {/* Rolling 10-Trade Edge-Decay Kill Switch */}
      {liveData?.kill_switch && (
        <section
          aria-label="Midday Butterfly Rolling 10-Trade Kill Switch"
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
                  liveData.kill_switch.rolling_limit_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                }
              >
                {liveData.kill_switch.rolling_limit_pnl >= 0 ? "+" : "-"}$
                {Math.abs(liveData.kill_switch.rolling_limit_pnl).toLocaleString(undefined, {
                  maximumFractionDigits: 0,
                })}
              </strong>{" "}
              · WR <strong>{liveData.kill_switch.rolling_win_rate_pct.toFixed(0)}%</strong>
              <span className="ml-2 text-[11px] text-slate-500">
                (Halts if PnL &lt; -$1,800 OR WR &lt; 40%, min {liveData.kill_switch.min_trades_to_trip}t)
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

      {/* Today's Fired 20-Wide Midday Butterfly Automatic Alert Card */}
      {liveData?.triggered_alert && (
        <section className="rounded-lg border border-emerald-500/50 bg-emerald-500/10 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <BellRing className="h-4 w-4 text-emerald-300" />
              <h2 className="text-xs font-bold tracking-wider text-emerald-200 uppercase">
                20-Wide Midday Butterfly Alert Fired Today ({liveData.triggered_alert.session_date} •{" "}
                {liveData.triggered_alert.triggered_time_cst})
              </h2>
            </div>
            <div className="flex flex-wrap items-center gap-2 font-mono-num text-[11px]">
              <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 font-semibold text-emerald-200">
                SPX {liveData.triggered_alert.spot_at_trigger.toFixed(2)} • GEX{" "}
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

          <div className="rounded-md border border-emerald-500/35 bg-[#070b11] p-3 font-mono-num text-xs flex flex-wrap items-center justify-between gap-3">
            <div className="space-y-1">
              <div className="text-[10px] font-bold uppercase tracking-wider text-emerald-300">
                Strict 20-Wide ATM Butterfly (POS_GEX + Contango • Hold to 15:00 CST Cash Settlement)
              </div>
              <div className="text-sm font-bold text-white">
                Buy {fmtStrike(liveData.triggered_alert.primary_20w.long_put_strike)}P / Sell{" "}
                {fmtStrike(liveData.triggered_alert.primary_20w.center_strike)}P+C / Buy{" "}
                {fmtStrike(liveData.triggered_alert.primary_20w.long_call_strike)}C (
                {liveData.triggered_alert.primary_20w.wing_width}w)
              </div>
            </div>
            <div className="text-slate-300">
              Lim{" "}
              <strong className="text-emerald-300">
                ${liveData.triggered_alert.primary_20w.credit_limit.toFixed(2)}
              </strong>{" "}
              • Nat ${liveData.triggered_alert.primary_20w.credit_natural.toFixed(2)} • Risk $
              {liveData.triggered_alert.primary_20w.max_risk_contract.toFixed(0)} • BE{" "}
              {liveData.triggered_alert.primary_20w.lower_breakeven.toFixed(1)}–
              {liveData.triggered_alert.primary_20w.upper_breakeven.toFixed(1)}
            </div>
          </div>
        </section>
      )}

      {/* Main 12-Col Grid */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        {/* LEFT: Live Readiness Tracker */}
        <section className="xl:col-span-7 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-sky-400" />
              <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                Live 12:00–12:15 CST POS_GEX Readiness Tracker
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
                <div className="text-[10px] text-slate-500 uppercase">Net GEX</div>
                <div
                  className={`mt-0.5 text-sm font-bold ${
                    liveData.is_pos_gex
                      ? "text-emerald-400"
                      : liveData.net_gex > 0
                        ? "text-amber-400"
                        : "text-rose-400"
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
                <div className="text-[10px] text-slate-500 uppercase">Exp Move</div>
                <div className="mt-0.5 text-sm font-bold text-sky-300">
                  ±{liveData.expected_move.toFixed(1)}p
                </div>
              </div>
            </div>
          )}

          {/* Visual Butterfly Profit Tent Bar */}
          {rec && payoffBar && (
            <div className="rounded border border-slate-800/80 bg-[#070b11] p-3 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] font-mono-num text-slate-400">
                <span className="text-rose-300">Put Wing {fmtStrike(rec.long_put_strike)}</span>
                <span className="text-emerald-300 font-semibold">
                  Profit Zone: {rec.lower_breakeven.toFixed(1)} – {rec.upper_breakeven.toFixed(1)} (±
                  {rec.credit_limit.toFixed(1)} pts)
                </span>
                <span className="text-rose-300">Call Wing {fmtStrike(rec.long_call_strike)}</span>
              </div>
              <div className="relative h-3.5 rounded-full bg-rose-500/25 overflow-visible">
                {/* Green Profit Zone between Lower BE and Upper BE */}
                <div
                  style={{
                    left: `${payoffBar.beLoPct}%`,
                    width: `${Math.max(2, payoffBar.beHiPct - payoffBar.beLoPct)}%`,
                  }}
                  className="absolute top-0 bottom-0 rounded-full bg-emerald-500/50 border border-emerald-400/60"
                />
                {/* Center Pin Strike */}
                <div
                  style={{ left: `${payoffBar.centerPct}%` }}
                  className="absolute -top-0.5 -bottom-0.5 w-0.5 -translate-x-1/2 bg-amber-300"
                  title={`Center ATM Strike ${rec.center_strike}`}
                />
                {/* Live Spot Dot */}
                <div
                  style={{ left: `${payoffBar.spotPct}%` }}
                  className="absolute top-1/2 h-4 w-4 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white bg-sky-400 shadow"
                  title={`SPX Spot ${liveData?.spot.toFixed(2)}`}
                />
              </div>
            </div>
          )}

          {/* 4-Gate Readiness Checklist */}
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

        {/* RIGHT: Exact 4-Leg Iron Butterfly Recommendation Card */}
        <section className="xl:col-span-5 rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 flex flex-col justify-between gap-4">
          <div className="space-y-3">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                Exact 4-Leg Iron Butterfly Ticket
              </h2>
              {rec && (
                <span className="rounded border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 text-[10px] font-bold uppercase text-sky-300">
                  {rec.wing_width}-Wide ATM Fly
                </span>
              )}
            </div>

            {liveData?.readiness === "STAND_DOWN" && rec && (
              <div className="flex items-start gap-2 rounded border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200">
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-400" />
                <span>
                  <strong>Preview Only (Stand Down):</strong> One or more Pack M3 structural gates failed (POS_GEX, 0DTE Pin Corridor, Contango, Wing Smile ≤ +2.0v, Calendar, or HOD Creep) — no alert will trigger unless all gates pass before the 12:15:00 CST hard cutoff.
                </span>
              </div>
            )}

            {liveData?.readiness === "POST_WINDOW" && rec && (
              <div className="flex items-start gap-2 rounded border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-[11px] text-rose-200">
                <Lock className="h-4 w-4 shrink-0 mt-0.5 text-rose-400" />
                <span>
                  <strong>Post-Cutoff (12:15:00 CST Locked):</strong> The 12:15 CST hard cutoff has passed — zero Midday Butterfly alerts will trigger for the rest of this session.
                </span>
              </div>
            )}

            {rec ? (
              <>
                <div className="rounded-lg border border-slate-700/80 bg-[#070b11] p-3.5 space-y-3">
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <div className="font-mono-num text-lg font-bold text-white">
                      Buy {fmtStrike(rec.long_put_strike)}P / Sell {fmtStrike(rec.center_strike)}P+C / Buy{" "}
                      {fmtStrike(rec.long_call_strike)}C ({rec.wing_width}w)
                    </div>
                    <div className="font-mono-num text-[11px] text-slate-400">
                      Exp {rec.expiration} • R:R{" "}
                      <strong className="text-emerald-300">{rec.reward_to_risk.toFixed(2)}x</strong>
                    </div>
                  </div>

                  {/* 4-Leg Live Quotes */}
                  <div className="grid grid-cols-2 gap-2 font-mono-num text-xs">
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] font-bold uppercase text-rose-300">
                        SELL {fmtStrike(rec.center_strike)}P (Body)
                      </div>
                      <div className="mt-0.5 text-slate-200">
                        ${rec.short_put_bid.toFixed(2)} / ${rec.short_put_ask.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">Mid ${rec.short_put_mid.toFixed(2)}</div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] font-bold uppercase text-rose-300">
                        SELL {fmtStrike(rec.center_strike)}C (Body)
                      </div>
                      <div className="mt-0.5 text-slate-200">
                        ${rec.short_call_bid.toFixed(2)} / ${rec.short_call_ask.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">Mid ${rec.short_call_mid.toFixed(2)}</div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] font-bold uppercase text-emerald-300">
                        BUY {fmtStrike(rec.long_put_strike)}P (Wing)
                      </div>
                      <div className="mt-0.5 text-slate-200">
                        ${rec.long_put_bid.toFixed(2)} / ${rec.long_put_ask.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">Mid ${rec.long_put_mid.toFixed(2)}</div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] font-bold uppercase text-emerald-300">
                        BUY {fmtStrike(rec.long_call_strike)}C (Wing)
                      </div>
                      <div className="mt-0.5 text-slate-200">
                        ${rec.long_call_bid.toFixed(2)} / ${rec.long_call_ask.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-500">Mid ${rec.long_call_mid.toFixed(2)}</div>
                    </div>
                  </div>

                  {/* Pricing & Risk Grid */}
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 font-mono-num">
                    <div className="rounded border border-emerald-500/30 bg-emerald-500/8 p-2">
                      <div className="text-[10px] text-emerald-300 uppercase">Limit Credit</div>
                      <div className="mt-0.5 text-base font-bold text-emerald-300">
                        ${rec.credit_limit.toFixed(2)}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        Max +${rec.net_credit_contract.toFixed(0)}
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
                      <div className="text-[10px] text-slate-500">Incl $5.20 fee</div>
                    </div>
                    <div className="rounded border border-slate-800 bg-[#0b111b] p-2">
                      <div className="text-[10px] text-slate-400 uppercase">Profit Zone</div>
                      <div className="mt-0.5 text-base font-bold text-white">
                        {rec.profit_zone_pts.toFixed(1)}p
                      </div>
                      <div className="text-[10px] text-slate-500">±{rec.credit_limit.toFixed(1)}p</div>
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
              </>
            ) : (
              <div className="rounded-lg border border-slate-800 bg-[#070b11] p-6 text-center text-xs text-slate-400">
                {liveLoading
                  ? "Scanning live 0DTE option chain..."
                  : "No symmetrical ATM Iron Butterfly available at the selected wing width."}
              </div>
            )}
          </div>

          <div className="rounded-md border border-slate-800/80 bg-[#070b11] p-2.5 text-[11px] text-slate-400 leading-relaxed">
            <strong className="text-slate-200">Exit Rule:</strong> Hold to{" "}
            <strong className="text-emerald-300">15:00 CST European cash settlement</strong> (defined max risk; early 4-leg exits lose heavily to 8-leg fees &amp; bid/ask slippage).
          </div>
        </section>
      </div>
    </div>
  );
}
