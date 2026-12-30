"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  RefreshCw,
  Save,
  Shield,
  ShieldAlert,
  Waves,
  XCircle,
} from "lucide-react";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type Instrument = "SPX" | "XSP";
type WidthPts = 10 | 15 | 20;
type DeltaTier = 12 | 15;
type GuardrailMode = "CORE" | "STRICT_SNIPER" | "UNFILTERED";
type ExitMode = "CASH_SETTLE" | "DEEP_BREACH_8PT" | "THESIS_DEATH_STOP";

interface GateItem {
  key: string;
  label: string;
  passed: boolean;
  value: string;
  requirement: string;
}

interface Candidate {
  tranche: "T1_0935" | "T2_1300";
  tranche_label: string;
  side: "BULL_PUT" | "BEAR_CALL";
  right: "P" | "C";
  instrument: Instrument;
  expiration: string;
  display_short_strike: number;
  display_long_strike: number;
  display_width_pts: number;
  short_delta: number;
  credit_nat: number;
  credit_cob: number;
  max_risk_nat_usd: number;
  order_ticket_text: string;
  xsp_order_ticket_text: string;
}

interface TriggeredTicket {
  session_date: string;
  tranche: "T1_0935" | "T2_1300";
  tranche_label: string;
  side: "BULL_PUT" | "BEAR_CALL";
  right: "P" | "C";
  triggered_time_cst: string;
  spot_at_trigger: number;
  vwap_at_trigger: number;
  width_pts: WidthPts;
  delta_tier: DeltaTier;
  guardrail_mode: GuardrailMode;
  exit_mode: ExitMode;
  spx_short_strike: number;
  spx_long_strike: number;
  xsp_short_strike: number;
  xsp_long_strike: number;
  xsp_width_pts: number;
  spx_credit_nat: number;
  spx_credit_cob: number;
  xsp_credit_nat: number;
  xsp_credit_cob: number;
  max_risk_spx_usd: number;
  gap_up_trap_overlap: boolean;
  order_ticket_text: string;
  xsp_order_ticket_text: string;
  settled: boolean;
  settled_spot?: number | null;
  exit_reason?: string | null;
  exit_time_cst?: string | null;
  spx_nat_pnl?: number | null;
  xsp_nat_pnl?: number | null;
}

interface TrancheStatus {
  tranche: "T1_0935" | "T2_1300";
  label: string;
  window_cst: string;
  enabled: boolean;
  state: string;
  state_label: string;
  gates: GateItem[];
  candidate?: Candidate | null;
  triggered?: TriggeredTicket | null;
  gap_up_trap_overlap: boolean;
}

interface KillSwitchStatus {
  active: boolean;
  reason?: string | null;
  window_size: number;
  rolling_trades: number;
  rolling_wr_pct: number;
  rolling_natural_pnl: number;
}

interface LiveResponse {
  session_date: string;
  time_cst: string;
  state: string;
  state_label: string;
  instrument: Instrument;
  width_pts: WidthPts;
  delta_tier: DeltaTier;
  guardrail_mode: GuardrailMode;
  exit_mode: ExitMode;
  config: {
    instrument: Instrument;
    width_pts: WidthPts;
    delta_tier: DeltaTier;
    guardrail_mode: GuardrailMode;
    exit_mode: ExitMode;
    enable_0935: boolean;
    enable_1300: boolean;
  };
  spot: number;
  vwap: number;
  spot_vs_vwap_pts: number;
  open_0830?: number | null;
  ib_high?: number | null;
  ib_low?: number | null;
  vix: number;
  vix_0830?: number | null;
  dvix_open?: number | null;
  vwap_slope_15m: number;
  mom_15m: number;
  em_pts: number;
  gap_up_trap_active: boolean;
  tranche_0935: TrancheStatus;
  tranche_1300: TrancheStatus;
  kill_switch: KillSwitchStatus;
  rationale: string;
}

const GUARDRAIL_META: Record<GuardrailMode, { label: string; desc: string }> = {
  CORE: {
    label: "Core Pareto",
    desc: "15m VWAP Slope Agreement (±0.30p) + Intraday ΔVIX <= +0.80 vs 08:30 Open",
  },
  STRICT_SNIPER: {
    label: "Strict Sniper",
    desc: "Core Pareto + 15m Mom (±4p) + Straddle/VIX Vol-Spring & Gap-Shock + VWAP/Open Cushions + Macro/Cross-Tranche Guards",
  },
  UNFILTERED: {
    label: "Unfiltered",
    desc: "Baseline Intraday VWAP Alignment Only (All VWAP signals enabled)",
  },
};

export default function VwapThetaLivePage() {
  const [instrument, setInstrument] = useState<Instrument>("SPX");
  const [widthPts, setWidthPts] = useState<WidthPts>(20);
  const [deltaTier, setDeltaTier] = useState<DeltaTier>(15);
  const [guardrailMode, setGuardrailMode] = useState<GuardrailMode>("STRICT_SNIPER");
  const [exitMode, setExitMode] = useState<ExitMode>("THESIS_DEATH_STOP");
  const [enable0935, setEnable0935] = useState<boolean>(true);
  const [enable1300, setEnable1300] = useState<boolean>(true);
  const [data, setData] = useState<LiveResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState<boolean>(false);
  const [savedMsg, setSavedMsg] = useState<boolean>(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  useEffect(() => {
    (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/vwap-theta/config`);
        if (res.ok) {
          const cfg = await res.json();
          setInstrument(cfg.instrument || "SPX");
          setWidthPts(cfg.width_pts || 20);
          setDeltaTier(cfg.delta_tier || 15);
          setGuardrailMode(cfg.guardrail_mode || "STRICT_SNIPER");
          setExitMode(cfg.exit_mode || "THESIS_DEATH_STOP");
          setEnable0935(cfg.enable_0935 ?? true);
          setEnable1300(cfg.enable_1300 ?? true);
        }
      } catch {
        // ignore initial config load error
      }
    })();
  }, []);

  const fetchLive = useCallback(async () => {
    try {
      const qs = new URLSearchParams({
        instrument,
        width_pts: String(widthPts),
        delta_tier: String(deltaTier),
        guardrail_mode: guardrailMode,
        exit_mode: exitMode,
      });
      const res = await fetch(`${API_BASE}/api/vwap-theta/live?${qs.toString()}`);
      if (!res.ok) {
        const detail = await res.text();
        throw new Error(res.status === 503 ? "Awaiting live SPX 0DTE market feed..." : detail);
      }
      const json = (await res.json()) as LiveResponse;
      setData(json);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load live VWAP Theta Desk");
    }
  }, [instrument, widthPts, deltaTier, guardrailMode, exitMode]);

  useEffect(() => {
    void fetchLive();
    const id = window.setInterval(() => void fetchLive(), 4000);
    return () => window.clearInterval(id);
  }, [fetchLive]);

  const saveDefaults = async () => {
    setSaving(true);
    try {
      await fetch(`${API_BASE}/api/vwap-theta/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          instrument,
          width_pts: widthPts,
          delta_tier: deltaTier,
          guardrail_mode: guardrailMode,
          exit_mode: exitMode,
          enable_0935: enable0935,
          enable_1300: enable1300,
        }),
      });
      setSavedMsg(true);
      window.setTimeout(() => setSavedMsg(false), 2000);
      void fetchLive();
    } finally {
      setSaving(false);
    }
  };

  const copyText = (id: string, txt: string) => {
    navigator.clipboard.writeText(txt).catch(() => {});
    setCopiedId(id);
    window.setTimeout(() => setCopiedId(null), 1800);
  };

  const renderTrancheCard = (tr: TrancheStatus) => {
    const isBull = tr.candidate?.side === "BULL_PUT" || tr.triggered?.side === "BULL_PUT";
    const activeTicketText = tr.triggered
      ? instrument === "XSP"
        ? tr.triggered.xsp_order_ticket_text
        : tr.triggered.order_ticket_text
      : tr.candidate
      ? tr.candidate.order_ticket_text
      : "";

    return (
      <div
        key={tr.tranche}
        className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-sm font-bold text-white">{tr.label}</h2>
              <span className="rounded border border-slate-700 bg-slate-800/70 px-2 py-0.5 font-mono-num text-[10px] text-slate-300">
                {tr.window_cst}
              </span>
            </div>
          </div>
          <span
            className={`rounded-full border px-2.5 py-0.5 text-[10px] font-bold uppercase ${
              tr.state === "TRIGGERED" || tr.state === "ARMED"
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                : tr.state === "CLOSED"
                ? "border-sky-500/40 bg-sky-500/15 text-sky-300"
                : "border-slate-700 bg-slate-800/80 text-slate-300"
            }`}
          >
            {tr.state_label}
          </span>
        </div>

        {tr.gap_up_trap_overlap && (
          <div className="flex items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
            <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
            <span>
              <strong>Advisory:</strong> Gap-Up Trap Bear Call already fired at 09:30 CST. Size
              combined Bear Call exposure accordingly.
            </span>
          </div>
        )}

        {/* Gate Checklist */}
        <div className="space-y-1.5">
          {tr.gates.map((g) => (
            <div
              key={g.key}
              className="flex items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-[#070b11] px-3 py-2 text-xs"
            >
              <div className="flex items-center gap-2">
                {g.passed ? (
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                ) : (
                  <XCircle className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                )}
                <div>
                  <div className="font-semibold text-slate-200">{g.label}</div>
                  <div className="text-[10px] text-slate-500">{g.requirement}</div>
                </div>
              </div>
              <div className="font-mono-num text-right text-[11px] text-slate-300">{g.value}</div>
            </div>
          ))}
        </div>

        {/* Copy-Ready Order Ticket */}
        {(tr.triggered || tr.candidate) && (
          <div
            className={`rounded-lg border p-3 space-y-2 ${
              isBull
                ? "border-emerald-500/35 bg-emerald-500/10"
                : "border-rose-500/35 bg-rose-500/10"
            }`}
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-[11px] font-bold uppercase tracking-wider text-white">
                {tr.triggered ? "Fired Ticket" : "Live Preview Ticket"} ({instrument})
              </span>
              <button
                type="button"
                onClick={() => copyText(tr.tranche, activeTicketText)}
                className="inline-flex items-center gap-1 rounded border border-slate-600 bg-slate-900/80 px-2 py-0.5 text-[10px] font-semibold text-slate-200 hover:text-white"
              >
                {copiedId === tr.tranche ? (
                  <>
                    <Check className="h-3 w-3 text-emerald-400" /> Copied
                  </>
                ) : (
                  <>
                    <Copy className="h-3 w-3" /> Copy Ticket
                  </>
                )}
              </button>
            </div>
            <div className="font-mono-num text-xs text-slate-100">{activeTicketText}</div>
            {tr.candidate && (
              <div className="flex flex-wrap gap-3 font-mono-num text-[11px] text-slate-300">
                <span>
                  COB Credit: <strong className="text-white">${tr.candidate.credit_cob.toFixed(2)}</strong>
                </span>
                <span>
                  Natural: <strong>${tr.candidate.credit_nat.toFixed(2)}</strong>
                </span>
                <span>
                  Max Risk: <strong>${tr.candidate.max_risk_nat_usd.toLocaleString()}</strong>
                </span>
                <span>
                  Short Δ: <strong>{Math.abs(tr.candidate.short_delta * 100).toFixed(1)}Δ</strong>
                </span>
              </div>
            )}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="space-y-4">
      {/* Header & Toggles */}
      <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <Waves className="h-5 w-5 text-indigo-400" />
              <h1 className="text-lg font-bold text-white">VWAP Theta Desk — Live</h1>
              <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-0.5 text-[10px] font-bold uppercase text-emerald-200">
                {GUARDRAIL_META[guardrailMode].label} ·{" "}
                {exitMode === "THESIS_DEATH_STOP"
                  ? "Neg-GEX Stop"
                  : exitMode === "DEEP_BREACH_8PT"
                  ? "-8pt Breach Stop"
                  : "15:00 Cash Settle"}
              </span>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              Dual-tranche 0DTE credit spreads aligned with Intraday VWAP. Routed to Consolidated Alerts (strictly excluded from 3K &amp; 5K Challenge).
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            {/* SPX / XSP */}
            <div className="flex rounded-md border border-indigo-500/40 bg-[#070b11] p-0.5">
              {(["SPX", "XSP"] as Instrument[]).map((ins) => (
                <button
                  key={ins}
                  type="button"
                  onClick={() => setInstrument(ins)}
                  className={`rounded px-2.5 py-1 font-extrabold ${
                    instrument === ins ? "bg-indigo-500 text-white" : "text-slate-300 hover:text-white"
                  }`}
                >
                  {ins} {ins === "XSP" ? "(1/10th)" : ""}
                </button>
              ))}
            </div>

            {/* Width 10w / 15w / 20w */}
            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {([10, 15, 20] as WidthPts[]).map((w) => (
                <button
                  key={w}
                  type="button"
                  onClick={() => setWidthPts(w)}
                  className={`rounded px-2.5 py-1 font-mono-num font-bold ${
                    widthPts === w ? "bg-emerald-500/25 text-emerald-200" : "text-slate-400 hover:text-white"
                  }`}
                >
                  {instrument === "XSP" ? `$${w <= 10 ? 1 : 2}w (${w}w)` : `${w}w`}
                </button>
              ))}
            </div>

            {/* Delta 12Δ / 15Δ */}
            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {([12, 15] as DeltaTier[]).map((d) => (
                <button
                  key={d}
                  type="button"
                  onClick={() => setDeltaTier(d)}
                  className={`rounded px-2.5 py-1 font-mono-num font-bold ${
                    deltaTier === d ? "bg-violet-500/25 text-violet-200" : "text-slate-400 hover:text-white"
                  }`}
                >
                  {d}Δ
                </button>
              ))}
            </div>

            <button
              type="button"
              onClick={() => void saveDefaults()}
              disabled={saving}
              className="inline-flex items-center gap-1 rounded-md border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-1.5 font-semibold text-indigo-200 hover:bg-indigo-500/25"
            >
              <Save className="h-3.5 w-3.5" />
              {savedMsg ? "Saved!" : "Save Defaults"}
            </button>

            <Link
              href="/simulated-vwap-theta"
              className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
            >
              Simulated
            </Link>
            <Link
              href="/historical-vwap-theta"
              className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
            >
              Historical
            </Link>
          </div>
        </div>

        {/* Pareto Guardrails & Exit Mode Bar */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1 text-[11px] font-bold uppercase text-slate-400">
              <Shield className="h-3.5 w-3.5 text-emerald-400" />
              Pareto Guardrails:
            </span>
            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {(
                [
                  { k: "CORE", lbl: "Core Pareto" },
                  { k: "STRICT_SNIPER", lbl: "Strict Sniper (Default)" },
                  { k: "UNFILTERED", lbl: "Unfiltered" },
                ] as Array<{ k: GuardrailMode; lbl: string }>
              ).map((gm) => (
                <button
                  key={gm.k}
                  type="button"
                  onClick={() => setGuardrailMode(gm.k)}
                  className={`rounded px-2.5 py-1 font-bold ${
                    guardrailMode === gm.k
                      ? "bg-emerald-500/25 text-emerald-200"
                      : "text-slate-400 hover:text-white"
                  }`}
                >
                  {gm.lbl}
                </button>
              ))}
            </div>
            <span className="text-[11px] text-slate-400">{GUARDRAIL_META[guardrailMode].desc}</span>
          </div>

          <div className="flex items-center gap-2">
            <span className="text-[11px] font-bold uppercase text-slate-400">Exit Rule:</span>
            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() => setExitMode("CASH_SETTLE")}
                className={`rounded px-2.5 py-1 font-bold ${
                  exitMode === "CASH_SETTLE"
                    ? "bg-sky-500/25 text-sky-200"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                15:00 Cash Settle
              </button>
              <button
                type="button"
                onClick={() => setExitMode("DEEP_BREACH_8PT")}
                className={`rounded px-2.5 py-1 font-bold ${
                  exitMode === "DEEP_BREACH_8PT"
                    ? "bg-amber-500/25 text-amber-200"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                -8pt Breach Stop
              </button>
              <button
                type="button"
                onClick={() => setExitMode("THESIS_DEATH_STOP")}
                className={`rounded px-2.5 py-1 font-bold ${
                  exitMode === "THESIS_DEATH_STOP"
                    ? "bg-rose-500/25 text-rose-200"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                Neg-GEX Stop (Default)
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* Advisory Kill-Switch Banner */}
      {data?.kill_switch.active && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-500/50 bg-amber-500/10 p-3 text-xs text-amber-200">
          <div className="flex items-center gap-2">
            <ShieldAlert className="h-4 w-4 text-amber-400" />
            <span>
              <strong>Advisory Kill Switch Active:</strong> {data.kill_switch.reason} (Alerts still
              fire with a caution badge; reset in App Settings Kill-Switch Center).
            </span>
          </div>
          <Link
            href="/app-settings"
            className="rounded border border-amber-400/50 px-2.5 py-1 font-semibold text-amber-100 hover:bg-amber-500/20"
          >
            Kill-Switch Center
          </Link>
        </div>
      )}

      {error && (
        <div className="flex items-center justify-between rounded-xl border border-slate-800 bg-[#0b111b] p-4 text-xs text-slate-300">
          <span>{error}</span>
          <button
            type="button"
            onClick={() => void fetchLive()}
            className="inline-flex items-center gap-1 rounded border border-slate-700 px-2.5 py-1 text-slate-200 hover:text-white"
          >
            <RefreshCw className="h-3.5 w-3.5" /> Retry
          </button>
        </div>
      )}

      {data && (
        <>
          {/* Live SPX vs VWAP + Pareto Guardrail Telemetry Strip */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">SPX Spot</div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-white">
                {data.spot.toLocaleString("en-US", { minimumFractionDigits: 2 })}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">{data.time_cst}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">Intraday VWAP</div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-indigo-300">
                {data.vwap.toLocaleString("en-US", { minimumFractionDigits: 2 })}
              </div>
              <div
                className={`font-mono-num text-[11px] font-bold ${
                  data.spot_vs_vwap_pts >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {data.spot_vs_vwap_pts >= 0 ? "+" : ""}
                {data.spot_vs_vwap_pts.toFixed(2)} pts ({data.spot_vs_vwap_pts >= 0 ? "Bull Put Bias" : "Bear Call Bias"})
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">15m VWAP Slope &amp; Mom</div>
              <div
                className={`mt-1 font-mono-num text-lg font-extrabold ${
                  data.vwap_slope_15m >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {data.vwap_slope_15m >= 0 ? "+" : ""}
                {data.vwap_slope_15m.toFixed(2)} pts
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                15m Spot: {data.mom_15m >= 0 ? "+" : ""}
                {data.mom_15m.toFixed(1)}p · Open {data.open_0830 ? data.open_0830.toFixed(1) : "—"}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">Live VIX / ΔVIX Open</div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-amber-300">
                {data.vix.toFixed(2)}
              </div>
              <div
                className={`font-mono-num text-[11px] font-bold ${
                  (data.dvix_open ?? 0) <= 0.8 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                ΔVIX {(data.dvix_open ?? 0) >= 0 ? "+" : ""}
                {(data.dvix_open ?? 0).toFixed(2)} (Cap +0.80)
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">20-Trade Rolling KS</div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-white">
                {data.kill_switch.rolling_trades}/{data.kill_switch.window_size}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                {data.kill_switch.rolling_wr_pct.toFixed(1)}% WR · $
                {data.kill_switch.rolling_natural_pnl.toLocaleString()}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">Active Tranches</div>
              <div className="mt-1 flex flex-col gap-1 text-[11px]">
                <label className="flex items-center gap-1.5 text-slate-200">
                  <input
                    type="checkbox"
                    checked={enable0935}
                    onChange={(e) => setEnable0935(e.target.checked)}
                    className="accent-indigo-500"
                  />
                  09:35 Post-IB
                </label>
                <label className="flex items-center gap-1.5 text-slate-200">
                  <input
                    type="checkbox"
                    checked={enable1300}
                    onChange={(e) => setEnable1300(e.target.checked)}
                    className="accent-indigo-500"
                  />
                  13:00 Bull Put
                </label>
              </div>
            </div>
          </div>

          {/* Dual Tranche Cards */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            {renderTrancheCard(data.tranche_0935)}
            {renderTrancheCard(data.tranche_1300)}
          </div>
        </>
      )}
    </div>
  );
}
