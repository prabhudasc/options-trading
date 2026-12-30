"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import {
  Check,
  CheckCircle2,
  Clock,
  Copy,
  Flame,
  Loader2,
  RefreshCw,
  RotateCcw,
  TrendingDown,
  TrendingUp,
  XCircle,
} from "lucide-react";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type Instrument = "SPX" | "XSP";
type Bracket = "OPTION_A" | "OPTION_B";
type DeltaTier = 50 | 45 | 35;

interface GateItem {
  key: string;
  label: string;
  passed: boolean;
  value: string;
  requirement: string;
}

interface BracketPrices {
  bracket: Bracket;
  label: string;
  entry_ask: number;
  entry_outlay_usd: number;
  tp_price: number;
  sl_price: number;
  max_risk_usd: number;
  trail_arm_price?: number | null;
  trail_floor_price?: number | null;
  max_hold_mins: number;
  hard_flat_cst: string;
  robinhood_copy_text: string;
}

interface Candidate {
  side: "CALL" | "PUT";
  instrument: Instrument;
  expiration: string;
  spx_strike: number;
  display_strike: number;
  delta: number;
  gamma: number;
  bid: number;
  ask: number;
  spread_pct: number;
  option_a: BracketPrices;
  option_b: BracketPrices;
}

interface ActiveTicket {
  session_date: string;
  side: "CALL" | "PUT";
  active_bracket: Bracket;
  spx_strike: number;
  xsp_strike: number;
  triggered_time_cst: string;
  spot_at_entry: number;
  spx_entry_ask: number;
  xsp_entry_ask: number;
  current_spx_bid: number;
  peak_spx_bid: number;
  trail_armed: boolean;
  active_stop_spx: number;
  tp_target_spx: number;
  deadline_cst: string;
  status: "OPEN" | "CLOSED";
  exit_reason?: string | null;
  exit_time_cst?: string | null;
  spx_net_pnl?: number | null;
  xsp_net_pnl?: number | null;
}

interface LivePayload {
  session_date: string;
  time_cst: string;
  state: string;
  state_label: string;
  in_entry_window: boolean;
  mins_until_0859_flat: number;
  instrument: Instrument;
  active_bracket: Bracket;
  delta_tier: DeltaTier;
  spot: number;
  open_0830?: number | null;
  prior_day_high?: number | null;
  prior_day_low?: number | null;
  expected_move: number;
  put_wall?: number | null;
  vix: number;
  ker: number;
  atr_1m: number;
  travel_em_frac: number;
  straddle_iv_change_pct: number;
  preflight_gates: GateItem[];
  call_gates: GateItem[];
  put_gates: GateItem[];
  call_candidate?: Candidate | null;
  put_candidate?: Candidate | null;
  active_ticket?: ActiveTicket | null;
  kill_switch: {
    active: boolean;
    reason?: string | null;
    window_size: number;
    rolling_trades: number;
    rolling_wr_pct: number;
    rolling_natural_pnl: number;
  };
  rationale: string;
}

function BracketCard({
  cand,
  activeBracket,
}: {
  cand: Candidate;
  activeBracket: Bracket;
}) {
  const [copied, setCopied] = useState<string | null>(null);
  const br = activeBracket === "OPTION_A" ? cand.option_a : cand.option_b;
  const alt = activeBracket === "OPTION_A" ? cand.option_b : cand.option_a;
  const isCall = cand.side === "CALL";

  const copyText = (txt: string, key: string) => {
    void navigator.clipboard.writeText(txt);
    setCopied(key);
    window.setTimeout(() => setCopied(null), 1800);
  };

  return (
    <div
      className={`rounded-xl border p-4 space-y-2.5 ${
        isCall
          ? "border-emerald-500/35 bg-emerald-500/5"
          : "border-rose-500/35 bg-rose-500/5"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          {isCall ? (
            <TrendingUp className="h-4 w-4 text-emerald-400" />
          ) : (
            <TrendingDown className="h-4 w-4 text-rose-400" />
          )}
          <span className="font-mono-num text-sm font-extrabold text-white">
            Buy 1 {cand.instrument} {cand.display_strike}
            {isCall ? "C" : "P"} ({Math.round(Math.abs(cand.delta) * 100)}Δ)
          </span>
          <span className="rounded bg-slate-800 px-2 py-0.5 font-mono-num text-[10px] text-slate-300">
            Spread {cand.spread_pct.toFixed(1)}%
          </span>
        </div>

        <button
          type="button"
          onClick={() => copyText(br.robinhood_copy_text, "main")}
          className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1 text-[11px] font-semibold text-slate-200 hover:border-amber-400"
        >
          {copied === "main" ? (
            <Check className="h-3 w-3 text-emerald-400" />
          ) : (
            <Copy className="h-3 w-3 text-amber-400" />
          )}
          {copied === "main" ? "Copied" : "Copy Ticket"}
        </button>
      </div>

      <div className="grid grid-cols-2 gap-2 font-mono-num text-xs sm:grid-cols-4">
        <div className="rounded-lg border border-slate-800 bg-[#070b11] p-2">
          <div className="text-[10px] text-slate-400">Entry Ask (Outlay)</div>
          <div className="font-bold text-white">
            ${br.entry_ask.toFixed(2)} (${br.entry_outlay_usd.toFixed(0)})
          </div>
        </div>
        <div className="rounded-lg border border-emerald-500/30 bg-[#070b11] p-2">
          <div className="text-[10px] text-emerald-300">Limit Sell TP</div>
          <div className="font-bold text-emerald-400">${br.tp_price.toFixed(2)}</div>
        </div>
        <div className="rounded-lg border border-rose-500/30 bg-[#070b11] p-2">
          <div className="text-[10px] text-rose-300">Hard Stop (Max Risk)</div>
          <div className="font-bold text-rose-400">
            ${br.sl_price.toFixed(2)} (-${br.max_risk_usd.toFixed(0)})
          </div>
        </div>
        <div className="rounded-lg border border-amber-500/30 bg-[#070b11] p-2">
          <div className="text-[10px] text-amber-300">
            {br.trail_arm_price ? "Trail Arm → Floor" : "Hard Flat Cutoff"}
          </div>
          <div className="font-bold text-amber-300">
            {br.trail_arm_price && br.trail_floor_price
              ? `$${br.trail_arm_price.toFixed(2)} → $${br.trail_floor_price.toFixed(2)}`
              : br.hard_flat_cst}
          </div>
        </div>
      </div>

      <div className="text-[11px] font-mono-num text-slate-400">
        Alt ({alt.bracket === "OPTION_A" ? "Option A Fixed" : "Option B Trail"}): TP $
        {alt.tp_price.toFixed(2)} · SL ${alt.sl_price.toFixed(2)} · Flat &le; {alt.hard_flat_cst}
      </div>
    </div>
  );
}

export default function OpeningBellScalpLivePage() {
  const [instrument, setInstrument] = useState<Instrument>("SPX");
  const [bracket, setBracket] = useState<Bracket>("OPTION_B");
  const [deltaTier, setDeltaTier] = useState<DeltaTier>(50);
  const [data, setData] = useState<LivePayload | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const loadLive = useCallback(async () => {
    try {
      const url = `${API_BASE}/api/opening-bell-scalp/live?instrument=${instrument}&bracket=${bracket}&delta_tier=${deltaTier}`;
      const res = await fetch(url);
      if (!res.ok) {
        const txt = await res.text();
        throw new Error(txt || `HTTP ${res.status}`);
      }
      const json = (await res.json()) as LivePayload;
      setData(json);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to fetch live Opening Scalp state");
    } finally {
      setLoading(false);
    }
  }, [instrument, bracket, deltaTier]);

  useEffect(() => {
    setLoading(true);
    void loadLive();
    const id = window.setInterval(() => void loadLive(), 10000);
    return () => window.clearInterval(id);
  }, [loadLive]);

  const persistConfig = async (
    nextInst: Instrument,
    nextBr: Bracket,
    nextDelta: DeltaTier
  ) => {
    setInstrument(nextInst);
    setBracket(nextBr);
    setDeltaTier(nextDelta);
    try {
      await fetch(`${API_BASE}/api/opening-bell-scalp/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          instrument: nextInst,
          active_bracket: nextBr,
          delta_tier: nextDelta,
        }),
      });
    } catch {
      // non-fatal UI preview fallback
    }
  };

  const resetKs = async () => {
    await fetch(`${API_BASE}/api/opening-bell-scalp/kill-switch/reset`, { method: "POST" });
    await loadLive();
  };

  return (
    <div className="space-y-4">
      {/* Header + SPX/XSP & Option A/B Controls */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0b111b] p-4">
        <div>
          <div className="flex items-center gap-2">
            <Flame className="h-5 w-5 text-amber-400" />
            <h1 className="text-lg font-bold text-white">
              08:30 Opening Scalp — Live PDH/PDL Ignition Desk
            </h1>
            <span className="rounded-full border border-amber-500/40 bg-amber-500/15 px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider text-amber-200">
              08:32–08:50 Entry · 08:59 Hard Flat · Consolidated Only
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Asymmetric Spot-Vol Jacobian Single-Leg Scalp: Velocity PDH Stop-Run Long Calls (KER &ge; 0.45) &amp; Coiled Air-Pocket PDL Long Puts (&le; 0.45x EM, &ge; 8pt Put-Wall Gap).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          {/* SPX / XSP Toggle */}
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
            {(["SPX", "XSP"] as Instrument[]).map((ins) => (
              <button
                key={ins}
                type="button"
                onClick={() => void persistConfig(ins, bracket, deltaTier)}
                className={`rounded px-2.5 py-1 font-bold ${
                  instrument === ins
                    ? "bg-amber-500/25 text-amber-200"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                {ins} {ins === "XSP" ? "(1/10th)" : ""}
              </button>
            ))}
          </div>

          {/* Option A / Option B Active Live Bracket Toggle */}
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
            <button
              type="button"
              onClick={() => void persistConfig(instrument, "OPTION_A", deltaTier)}
              className={`rounded px-2.5 py-1 font-bold ${
                bracket === "OPTION_A"
                  ? "bg-sky-500/25 text-sky-200"
                  : "text-slate-400 hover:text-white"
              }`}
            >
              Option A (+35%/-25%)
            </button>
            <button
              type="button"
              onClick={() => void persistConfig(instrument, "OPTION_B", deltaTier)}
              className={`rounded px-2.5 py-1 font-bold ${
                bracket === "OPTION_B"
                  ? "bg-emerald-500/25 text-emerald-200"
                  : "text-slate-400 hover:text-white"
              }`}
            >
              Option B (Pro Trail)
            </button>
          </div>

          {/* Delta Tier */}
          <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
            {([50, 45, 35] as DeltaTier[]).map((dt) => (
              <button
                key={dt}
                type="button"
                onClick={() => void persistConfig(instrument, bracket, dt)}
                className={`rounded px-2 py-1 font-mono-num font-bold ${
                  deltaTier === dt
                    ? "bg-violet-500/25 text-violet-200"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                {dt}Δ
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={() => void loadLive()}
            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
          >
            <RefreshCw className="h-3.5 w-3.5" />
          </button>
          <Link
            href="/simulated-opening-bell-scalp"
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
          >
            Simulated
          </Link>
          <Link
            href="/historical-opening-bell-scalp"
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
          >
            Historical 5Y
          </Link>
        </div>
      </div>

      {loading && !data && (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-slate-800 bg-[#0b111b] py-12 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-amber-400" />
          Loading live 08:30 Opening Scalp telemetry...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-xs text-amber-200">
          Live feed notice: {error}. Open{" "}
          <Link href="/historical-opening-bell-scalp" className="font-bold underline">
            Historical 5Y (SPX &amp; XSP)
          </Link>{" "}
          or{" "}
          <Link href="/simulated-opening-bell-scalp" className="font-bold underline">
            Simulated Replay
          </Link>{" "}
          anytime.
        </div>
      )}

      {data && (
        <>
          {/* Pre-09:00 Countdown & Live Context Strip */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">Desk State</div>
              <div className="mt-1 text-xs font-extrabold text-amber-300">{data.state_label}</div>
              <div className="font-mono-num text-[11px] text-slate-400">{data.time_cst}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="flex items-center gap-1 text-[10px] font-semibold uppercase text-slate-400">
                <Clock className="h-3 w-3 text-amber-400" />
                08:59 Pre-Macro Timer
              </div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-white">
                {data.mins_until_0859_flat}m left
              </div>
              <div className="text-[10px] text-slate-400">Avoids 09:00 +30% spread cliff</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">SPX / VIX</div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-white">
                {data.spot.toFixed(2)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">VIX {data.vix.toFixed(2)}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">PDH / PDL</div>
              <div className="mt-1 font-mono-num text-sm font-bold text-slate-200">
                {data.prior_day_high ? data.prior_day_high.toFixed(1) : "n/a"} /{" "}
                {data.prior_day_low ? data.prior_day_low.toFixed(1) : "n/a"}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                Open {data.open_0830 ? data.open_0830.toFixed(1) : "n/a"}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase text-slate-400">KER / Travel</div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-sky-300">
                {data.ker.toFixed(2)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                {data.travel_em_frac.toFixed(2)}x EM · ΔIV {data.straddle_iv_change_pct >= 0 ? "+" : ""}
                {data.straddle_iv_change_pct.toFixed(2)}%
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="flex items-center justify-between text-[10px] font-semibold uppercase text-slate-400">
                <span>Rolling 8t KS</span>
                <button
                  type="button"
                  onClick={() => void resetKs()}
                  className="inline-flex items-center gap-0.5 text-slate-400 hover:text-white"
                >
                  <RotateCcw className="h-3 w-3" />
                  Reset
                </button>
              </div>
              <div
                className={`mt-1 text-sm font-bold ${
                  data.kill_switch.active ? "text-rose-400" : "text-emerald-400"
                }`}
              >
                {data.kill_switch.active ? "TRIPPED" : "OK (Advisory)"}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                {data.kill_switch.rolling_trades}/8t · $
                {data.kill_switch.rolling_natural_pnl.toFixed(0)}
              </div>
            </div>
          </div>

          {/* Active Live Ticket Monitor (if triggered today) */}
          {data.active_ticket && (
            <div className="rounded-xl border border-amber-400/50 bg-amber-500/10 p-4 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2 font-mono-num text-xs">
                <span className="font-bold text-amber-200">
                  LIVE {data.active_ticket.status} TICKET ({data.active_ticket.active_bracket}) ·{" "}
                  {data.active_ticket.side} SPX {data.active_ticket.spx_strike} / XSP{" "}
                  {data.active_ticket.xsp_strike}
                </span>
                <span className="text-slate-300">
                  Deadline: {data.active_ticket.deadline_cst}
                </span>
              </div>
              <div className="flex flex-wrap gap-5 font-mono-num text-xs text-slate-200">
                <span>Entry Ask: ${data.active_ticket.spx_entry_ask.toFixed(2)}</span>
                <span>Current Bid: ${data.active_ticket.current_spx_bid.toFixed(2)}</span>
                <span className="text-emerald-300">
                  TP Target: ${data.active_ticket.tp_target_spx.toFixed(2)}
                </span>
                <span className="text-rose-300">
                  Active Stop: ${data.active_ticket.active_stop_spx.toFixed(2)}
                  {data.active_ticket.trail_armed ? " (TRAIL ARMED)" : ""}
                </span>
                {data.active_ticket.spx_net_pnl != null && (
                  <span className="font-bold text-white">
                    Realized: ${data.active_ticket.spx_net_pnl.toFixed(0)} SPX / $
                    {(data.active_ticket.xsp_net_pnl ?? 0).toFixed(0)} XSP
                  </span>
                )}
              </div>
            </div>
          )}

          {/* Copy-Ready Dollar Bracket Cards */}
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            {data.call_candidate && (
              <BracketCard cand={data.call_candidate} activeBracket={bracket} />
            )}
            {data.put_candidate && (
              <BracketCard cand={data.put_candidate} activeBracket={bracket} />
            )}
          </div>

          {/* Pre-Flight + Asymmetric Call vs Put Gate Panels */}
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
            {[
              { title: "1. Pre-Flight Gates", gates: data.preflight_gates },
              { title: "2A. Long Call Gates (Velocity PDH)", gates: data.call_gates },
              { title: "2B. Long Put Gates (Coiled Air-Pocket PDL)", gates: data.put_gates },
            ].map((panel) => (
              <div
                key={panel.title}
                className="rounded-xl border border-slate-800 bg-[#0b111b] p-3.5 space-y-2"
              >
                <div className="text-xs font-bold uppercase tracking-wider text-slate-200">
                  {panel.title}
                </div>
                {panel.gates.map((g) => (
                  <div
                    key={g.key}
                    className={`rounded-lg border p-2.5 ${
                      g.passed
                        ? "border-emerald-500/35 bg-emerald-500/10"
                        : "border-slate-800 bg-[#070b11]"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-bold text-white">{g.label}</span>
                      {g.passed ? (
                        <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                      ) : (
                        <XCircle className="h-3.5 w-3.5 text-slate-500" />
                      )}
                    </div>
                    <div className="mt-0.5 font-mono-num text-[11px] text-slate-200">{g.value}</div>
                    <div className="text-[10px] text-slate-400">{g.requirement}</div>
                  </div>
                ))}
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
