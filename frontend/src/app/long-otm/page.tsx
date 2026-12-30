"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import {
  Check,
  CheckCircle2,
  Copy,
  Crosshair,
  Loader2,
  RefreshCw,
  Save,
  Shield,
  ShieldAlert,
  TrendingUp,
  XCircle,
} from "lucide-react";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type Instrument = "SPX" | "XSP";
type GuardrailMode = "PACK_L_BALANCED" | "STRICT_SNIPER" | "UNFILTERED";

interface GateItem {
  key: string;
  label: string;
  passed: boolean;
  value: string;
  requirement: string;
}

interface ProximityLevel {
  key: string;
  label: string;
  level: number | null;
  distance_pts: number | null;
  conquered: boolean;
  direction: "BULLISH" | "BEARISH" | "NEUTRAL";
}

interface Candidate {
  direction: "LONG_CALL" | "LONG_PUT";
  right: "C" | "P";
  setup_type: string;
  setup_label: string;
  instrument: Instrument;
  expiration: string;
  spx_strike: number;
  display_strike: number;
  delta: number;
  entry_mid: number;
  entry_ask: number;
  stop_loss_px: number;
  trail_stage1_px: number;
  trail_stage2_px: number;
  max_risk_usd: number;
  conviction_score: number;
  signal_reasons: string[];
  order_ticket_text: string;
  xsp_order_ticket_text: string;
}

interface TriggeredTicket {
  session_date: string;
  direction: "LONG_CALL" | "LONG_PUT";
  right: "C" | "P";
  setup_label: string;
  triggered_time_cst: string;
  spot_at_trigger: number;
  spx_strike: number;
  xsp_strike: number;
  delta: number;
  spx_entry_ask: number;
  spx_entry_mid: number;
  stop_loss_px: number;
  trail_stage1_px: number;
  trail_stage2_px: number;
  peak_mid_px: number;
  active_stop_px: number;
  stage1_armed: boolean;
  stage2_armed: boolean;
  current_mid_px: number | null;
  current_mtm_spx_usd: number | null;
  conviction_score: number;
  order_ticket_text: string;
  xsp_order_ticket_text: string;
  settled: boolean;
  exit_reason: string | null;
  exit_time_cst: string | null;
  exit_bid_spx: number | null;
  spx_nat_pnl: number | null;
}

interface KillSwitchStatus {
  active: boolean;
  reason: string | null;
  rolling_trades: number;
  rolling_wins: number;
  rolling_wr_pct: number;
  rolling_natural_pnl: number;
}

interface LiveResponse {
  session_date: string;
  time_cst: string;
  state: string;
  state_label: string;
  instrument: Instrument;
  guardrail_mode: GuardrailMode;
  spot: number;
  vix: number;
  vix1d: number;
  net_gex: number;
  call_wall: number | null;
  put_wall: number | null;
  gamma_flip: number | null;
  expected_move: number;
  pdh: number | null;
  pdl: number | null;
  orb30_high: number | null;
  orb30_low: number | null;
  ker15: number;
  contango_ok: boolean;
  proximity_levels: ProximityLevel[];
  gates: GateItem[];
  candidate: Candidate | null;
  triggered: TriggeredTicket | null;
  kill_switch: KillSwitchStatus;
  rationale: string;
}

const GUARDRAIL_META: Record<GuardrailMode, { label: string; desc: string }> = {
  PACK_L_BALANCED: {
    label: "Pack L-Balanced (Default)",
    desc: "Calm Contango (VIX1D < VIX < 28) · KER15 >= 0.35 · PDH/PDL, Wall-Break, or Coiled ORB30 · 2-Stage Trail +30%/+75% · -48% SL",
  },
  STRICT_SNIPER: {
    label: "Strict Sniper",
    desc: "Pack L-Balanced + Deep Contango (VIX1D/VIX <= 0.90) + Conviction >= 75 + Skip FOMC, Month-End & Half-Days",
  },
  UNFILTERED: {
    label: "Unfiltered",
    desc: "All directional 25–35Δ OTM breakouts (relaxes contango & level-conquest filters for benchmarking)",
  },
};

export default function LongOtmLivePage() {
  const [instrument, setInstrument] = useState<Instrument>("SPX");
  const [guardrailMode, setGuardrailMode] = useState<GuardrailMode>("PACK_L_BALANCED");
  const [enableCalls, setEnableCalls] = useState<boolean>(true);
  const [enablePuts, setEnablePuts] = useState<boolean>(true);
  const [enablePdhPdl, setEnablePdhPdl] = useState<boolean>(true);
  const [enableWall, setEnableWall] = useState<boolean>(true);
  const [enableOrb30, setEnableOrb30] = useState<boolean>(true);

  const [data, setData] = useState<LiveResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState<boolean>(false);
  const [savedMsg, setSavedMsg] = useState<boolean>(false);
  const [copied, setCopied] = useState<boolean>(false);

  useEffect(() => {
    void (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/long-otm/config`);
        if (!res.ok) return;
        const cfg = await res.json();
        setInstrument(cfg.instrument || "SPX");
        setGuardrailMode(cfg.guardrail_mode || "PACK_L_BALANCED");
        setEnableCalls(cfg.enable_calls ?? true);
        setEnablePuts(cfg.enable_puts ?? true);
        setEnablePdhPdl(cfg.enable_pdh_pdl ?? true);
        setEnableWall(cfg.enable_wall_break ?? true);
        setEnableOrb30(cfg.enable_orb30 ?? true);
      } catch {
        // ignore
      }
    })();
  }, []);

  const fetchLive = useCallback(async () => {
    try {
      const params = new URLSearchParams({
        instrument,
        guardrail_mode: guardrailMode,
      });
      const res = await fetch(`${API_BASE}/api/long-otm/live?${params.toString()}`);
      if (!res.ok) {
        const txt = await res.text();
        throw new Error(txt || `HTTP ${res.status}`);
      }
      const json = (await res.json()) as LiveResponse;
      setData(json);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Awaiting live SPX 0DTE feed");
    }
  }, [instrument, guardrailMode]);

  useEffect(() => {
    void fetchLive();
    const id = setInterval(() => void fetchLive(), 5000);
    return () => clearInterval(id);
  }, [fetchLive]);

  const saveConfig = async () => {
    setSaving(true);
    setSavedMsg(false);
    try {
      const res = await fetch(`${API_BASE}/api/long-otm/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          instrument,
          guardrail_mode: guardrailMode,
          enable_calls: enableCalls,
          enable_puts: enablePuts,
          enable_pdh_pdl: enablePdhPdl,
          enable_wall_break: enableWall,
          enable_orb30: enableOrb30,
        }),
      });
      if (res.ok) {
        setSavedMsg(true);
        setTimeout(() => setSavedMsg(false), 2500);
        void fetchLive();
      }
    } finally {
      setSaving(false);
    }
  };

  const resetKillSwitch = async () => {
    await fetch(`${API_BASE}/api/long-otm/kill-switch/reset`, { method: "POST" });
    void fetchLive();
  };

  const copyTicket = (text: string) => {
    void navigator.clipboard.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div className="space-y-4">
      {/* Header & Controls */}
      <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <TrendingUp className="h-5 w-5 text-emerald-400" />
              <h1 className="text-lg font-bold text-white">
                Long OTM Desk — Live Level-Conquest Radar ({instrument})
              </h1>
              <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-0.5 text-[10px] font-bold uppercase text-emerald-200">
                09:00–11:00 CST · 25–35Δ
              </span>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              Standalone Pack L-Balanced 0DTE convexity engine · 2-Stage Trail (+30% / +75%) · -48% SL · Routed to Consolidated Alerts &amp; Email/Push.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <div className="flex rounded-md border border-emerald-500/40 bg-[#070b11] p-0.5">
              {(["SPX", "XSP"] as Instrument[]).map((ins) => (
                <button
                  key={ins}
                  type="button"
                  onClick={() => setInstrument(ins)}
                  className={`rounded px-2.5 py-1 font-extrabold ${
                    instrument === ins ? "bg-emerald-500 text-slate-950" : "text-slate-300 hover:text-white"
                  }`}
                >
                  {ins} {ins === "XSP" ? "(1/10th)" : ""}
                </button>
              ))}
            </div>

            <button
              type="button"
              onClick={() => void saveConfig()}
              disabled={saving}
              className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/40 bg-emerald-500/15 px-3 py-1.5 font-semibold text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-40"
            >
              {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : savedMsg ? <Check className="h-3.5 w-3.5" /> : <Save className="h-3.5 w-3.5" />}
              {savedMsg ? "Saved" : "Save Live Config"}
            </button>

            <button
              type="button"
              onClick={() => void fetchLive()}
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh
            </button>

            <Link
              href="/simulated-long-otm"
              className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
            >
              Simulated
            </Link>
            <Link
              href="/historical-long-otm"
              className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
            >
              Historical
            </Link>
          </div>
        </div>

        {/* Guardrail Presets & Setup Toggles */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1 text-[11px] font-bold uppercase text-slate-400">
              <Shield className="h-3.5 w-3.5 text-emerald-400" />
              Guardrail Pack:
            </span>
            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {(["PACK_L_BALANCED", "STRICT_SNIPER", "UNFILTERED"] as GuardrailMode[]).map((gm) => (
                <button
                  key={gm}
                  type="button"
                  onClick={() => setGuardrailMode(gm)}
                  className={`rounded px-2.5 py-1 font-bold ${
                    guardrailMode === gm
                      ? "bg-emerald-500/25 text-emerald-200"
                      : "text-slate-400 hover:text-white"
                  }`}
                >
                  {GUARDRAIL_META[gm].label}
                </button>
              ))}
            </div>
            <span className="text-[11px] text-slate-400">{GUARDRAIL_META[guardrailMode].desc}</span>
          </div>

          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
            {[
              { lbl: "Calls", v: enableCalls, set: setEnableCalls },
              { lbl: "Puts", v: enablePuts, set: setEnablePuts },
              { lbl: "PDH/PDL", v: enablePdhPdl, set: setEnablePdhPdl },
              { lbl: "Wall-Break", v: enableWall, set: setEnableWall },
              { lbl: "ORB30", v: enableOrb30, set: setEnableOrb30 },
            ].map((tg) => (
              <button
                key={tg.lbl}
                type="button"
                onClick={() => tg.set(!tg.v)}
                className={`rounded border px-2 py-0.5 font-bold ${
                  tg.v
                    ? "border-sky-500/40 bg-sky-500/15 text-sky-200"
                    : "border-slate-800 bg-[#070b11] text-slate-500"
                }`}
              >
                {tg.lbl}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Advisory Kill-Switch Banner */}
      {data?.kill_switch.active && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-500/50 bg-amber-500/10 p-3 text-xs text-amber-200">
          <div className="flex items-center gap-2">
            <ShieldAlert className="h-4 w-4 text-amber-400" />
            <span>
              <strong>Advisory Kill Switch Active:</strong> {data.kill_switch.reason} (Rolling {data.kill_switch.rolling_trades} trades · WR {data.kill_switch.rolling_wr_pct}%)
            </span>
          </div>
          <button
            type="button"
            onClick={() => void resetKillSwitch()}
            className="rounded border border-amber-500/40 bg-amber-500/20 px-2.5 py-1 text-[11px] font-bold text-amber-100 hover:bg-amber-500/30"
          >
            Reset Kill Switch
          </button>
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-xs text-amber-200">
          {error}
        </div>
      )}

      {data && (
        <>
          {/* Telemetry Strip */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Desk State</div>
              <div className="mt-1 text-sm font-extrabold text-emerald-300">{data.state}</div>
              <div className="text-[11px] text-slate-400">{data.time_cst}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">SPX Spot / EM</div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-white">{data.spot.toLocaleString("en-US", { minimumFractionDigits: 2 })}</div>
              <div className="font-mono-num text-[11px] text-slate-400">0DTE EM ±{data.expected_move.toFixed(1)}p</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Vol Term Structure</div>
              <div className={`mt-1 font-mono-num text-lg font-extrabold ${data.contango_ok ? "text-emerald-400" : "text-rose-400"}`}>
                {data.vix1d.toFixed(2)} / {data.vix.toFixed(2)}
              </div>
              <div className="text-[11px] text-slate-400">{data.contango_ok ? "Calm Contango" : "Backwardation / High Vol"}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">KER15 Efficiency</div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-sky-300">{data.ker15.toFixed(2)}</div>
              <div className="text-[11px] text-slate-400">Threshold &gt;= 0.35</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Dealer Net GEX</div>
              <div className={`mt-1 font-mono-num text-lg font-extrabold ${data.net_gex >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {(data.net_gex / 1e9).toFixed(2)}B
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">Flip {data.gamma_flip ? data.gamma_flip.toFixed(0) : "—"}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Rolling KS (20t)</div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-white">
                {data.kill_switch.rolling_wr_pct.toFixed(1)}%
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                ${data.kill_switch.rolling_natural_pnl >= 0 ? "+" : ""}{data.kill_switch.rolling_natural_pnl.toFixed(0)} ({data.kill_switch.rolling_trades}t)
              </div>
            </div>
          </div>

          {/* Setup Proximity Radar + Readiness Checklist */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
              <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
                <Crosshair className="h-4 w-4 text-sky-400" />
                Live Setup Proximity Radar (PDH/PDL · Walls · ORB30)
              </div>
              <div className="divide-y divide-slate-800/70 rounded-lg border border-slate-800 bg-[#070b11]">
                {data.proximity_levels.map((lvl) => (
                  <div key={lvl.key} className="flex items-center justify-between px-3 py-2 text-xs">
                    <div className="flex items-center gap-2">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                          lvl.direction === "BULLISH"
                            ? "bg-emerald-500/20 text-emerald-300"
                            : "bg-rose-500/20 text-rose-300"
                        }`}
                      >
                        {lvl.direction === "BULLISH" ? "CALL" : "PUT"}
                      </span>
                      <span className="font-semibold text-slate-200">{lvl.label}</span>
                    </div>
                    <div className="flex items-center gap-3 font-mono-num">
                      <span className="text-slate-300">{lvl.level !== null ? lvl.level.toFixed(2) : "—"}</span>
                      <span className={`w-20 text-right font-bold ${lvl.conquered ? "text-emerald-400" : "text-slate-400"}`}>
                        {lvl.distance_pts !== null ? `${lvl.distance_pts >= 0 ? "+" : ""}${lvl.distance_pts.toFixed(1)}p` : "—"}
                      </span>
                      <span
                        className={`w-20 rounded px-1.5 py-0.5 text-center text-[10px] font-bold ${
                          lvl.conquered
                            ? "bg-emerald-500/25 text-emerald-200"
                            : "bg-slate-800 text-slate-400"
                        }`}
                      >
                        {lvl.conquered ? "CONQUERED" : "WAITING"}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
              <div className="text-xs font-bold uppercase tracking-wider text-slate-200">
                Readiness Gate Checklist ({data.guardrail_mode})
              </div>
              <div className="divide-y divide-slate-800/70 rounded-lg border border-slate-800 bg-[#070b11]">
                {data.gates.map((g) => (
                  <div key={g.key} className="flex items-center justify-between gap-2 px-3 py-2 text-xs">
                    <div className="flex items-center gap-2">
                      {g.passed ? (
                        <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
                      ) : (
                        <XCircle className="h-4 w-4 shrink-0 text-rose-400" />
                      )}
                      <div>
                        <div className="font-semibold text-slate-200">{g.label}</div>
                        <div className="text-[10px] text-slate-500">{g.requirement}</div>
                      </div>
                    </div>
                    <div className="font-mono-num text-right text-[11px] font-semibold text-slate-300">{g.value}</div>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* Active Triggered Ticket OR Pre-Armed Candidate */}
          {(data.triggered || data.candidate) && (
            <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/5 p-4 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="text-xs font-bold uppercase tracking-wider text-emerald-300">
                  {data.triggered
                    ? `Triggered Session Ticket (${data.triggered.setup_label} · ${data.triggered.triggered_time_cst})`
                    : `Pre-Armed Candidate (${data.candidate?.setup_label})`}
                </div>
                <button
                  type="button"
                  onClick={() =>
                    copyTicket(
                      data.triggered
                        ? instrument === "XSP"
                          ? data.triggered.xsp_order_ticket_text
                          : data.triggered.order_ticket_text
                        : data.candidate!.order_ticket_text
                    )
                  }
                  className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-200 hover:bg-emerald-500/25"
                >
                  {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                  {copied ? "Copied" : "Copy Order Ticket"}
                </button>
              </div>
              <div className="rounded-lg border border-slate-800 bg-[#070b11] p-3 font-mono-num text-xs text-white">
                {data.triggered
                  ? instrument === "XSP"
                    ? data.triggered.xsp_order_ticket_text
                    : data.triggered.order_ticket_text
                  : data.candidate?.order_ticket_text}
              </div>
              {data.triggered && (
                <div className="grid grid-cols-2 gap-2 pt-1 font-mono-num text-xs lg:grid-cols-5">
                  <div className="rounded bg-[#070b11] p-2">
                    <span className="text-[10px] text-slate-400">Live Mid / Peak</span>
                    <div className="font-bold text-white">
                      ${(data.triggered.current_mid_px ?? data.triggered.spx_entry_mid).toFixed(2)} / ${data.triggered.peak_mid_px.toFixed(2)}
                    </div>
                  </div>
                  <div className="rounded bg-[#070b11] p-2">
                    <span className="text-[10px] text-slate-400">Active Stop</span>
                    <div className="font-bold text-amber-300">${data.triggered.active_stop_px.toFixed(2)}</div>
                  </div>
                  <div className="rounded bg-[#070b11] p-2">
                    <span className="text-[10px] text-slate-400">Stage 1 (+30%)</span>
                    <div className={`font-bold ${data.triggered.stage1_armed ? "text-emerald-400" : "text-slate-400"}`}>
                      {data.triggered.stage1_armed ? "ARMED" : `$${data.triggered.trail_stage1_px.toFixed(2)}`}
                    </div>
                  </div>
                  <div className="rounded bg-[#070b11] p-2">
                    <span className="text-[10px] text-slate-400">Stage 2 (+75%)</span>
                    <div className={`font-bold ${data.triggered.stage2_armed ? "text-emerald-400" : "text-slate-400"}`}>
                      {data.triggered.stage2_armed ? "ARMED" : `$${data.triggered.trail_stage2_px.toFixed(2)}`}
                    </div>
                  </div>
                  <div className="rounded bg-[#070b11] p-2">
                    <span className="text-[10px] text-slate-400">{data.triggered.settled ? "Realized P&L" : "Live MTM P&L"}</span>
                    <div
                      className={`font-bold ${
                        ((data.triggered.settled ? data.triggered.spx_nat_pnl : data.triggered.current_mtm_spx_usd) ?? 0) >= 0
                          ? "text-emerald-400"
                          : "text-rose-400"
                      }`}
                    >
                      ${(((data.triggered.settled ? data.triggered.spx_nat_pnl : data.triggered.current_mtm_spx_usd) ?? 0) >= 0 ? "+" : "")}
                      {((data.triggered.settled ? data.triggered.spx_nat_pnl : data.triggered.current_mtm_spx_usd) ?? 0).toFixed(0)}
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
