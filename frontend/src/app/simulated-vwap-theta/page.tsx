"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { FastForward, Loader2, Pause, Play, RotateCcw, Shield } from "lucide-react";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type Instrument = "SPX" | "XSP";
type WidthPts = 10 | 15 | 20;
type DeltaTier = 12 | 15;
type GuardrailMode = "CORE" | "STRICT_SNIPER" | "UNFILTERED";
type ExitMode = "CASH_SETTLE" | "DEEP_BREACH_8PT" | "THESIS_DEATH_STOP";

interface SimFrame {
  bar_index: number;
  time_cst: string;
  spot: number;
  vwap: number;
  vix: number;
  t1_mtm_pnl: number;
  t2_mtm_pnl: number;
  total_mtm_pnl: number;
  event_note?: string | null;
}

interface SimTrade {
  date: string;
  tranche: "T1_0935" | "T2_1300";
  tranche_label: string;
  side: "BULL_PUT" | "BEAR_CALL";
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason?: string;
  contract: string;
  spot_entry: number;
  vwap_entry: number;
  spot_settle: number;
  dvix_open?: number;
  vwap_slope_15m?: number;
  credit_nat: number;
  credit_cob: number;
  max_risk_usd: number;
  natural_pnl: number;
  limit_pnl: number;
  won: boolean;
}

interface SimResponse {
  date: string;
  instrument: Instrument;
  width_pts: WidthPts;
  delta_tier: DeltaTier;
  guardrail_mode: GuardrailMode;
  exit_mode: ExitMode;
  available_dates: string[];
  open_0830: number;
  close_1500: number;
  trades: SimTrade[];
  frames: SimFrame[];
}

function fmtUsd(v: number): string {
  const abs = Math.abs(v).toLocaleString("en-US", { maximumFractionDigits: 0 });
  return `${v >= 0 ? "+" : "-"}$${abs}`;
}

export default function SimulatedVwapThetaPage() {
  const [dates, setDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [instrument, setInstrument] = useState<Instrument>("SPX");
  const [widthPts, setWidthPts] = useState<WidthPts>(20);
  const [deltaTier, setDeltaTier] = useState<DeltaTier>(15);
  const [guardrailMode, setGuardrailMode] = useState<GuardrailMode>("STRICT_SNIPER");
  const [exitMode, setExitMode] = useState<ExitMode>("THESIS_DEATH_STOP");
  const [sim, setSim] = useState<SimResponse | null>(null);
  const [cursor, setCursor] = useState<number>(0);
  const [playing, setPlaying] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const [dRes, cRes] = await Promise.all([
          fetch(`${API_BASE}/api/vwap-theta/simulate/dates`),
          fetch(`${API_BASE}/api/vwap-theta/config`).catch(() => null),
        ]);
        if (cRes && cRes.ok && active) {
          const cfg = await cRes.json();
          if (cfg.instrument) setInstrument(cfg.instrument);
          if (cfg.width_pts) setWidthPts(cfg.width_pts);
          if (cfg.delta_tier) setDeltaTier(cfg.delta_tier);
          if (cfg.guardrail_mode) setGuardrailMode(cfg.guardrail_mode);
          if (cfg.exit_mode) setExitMode(cfg.exit_mode);
        }
        if (!dRes.ok) throw new Error(`HTTP ${dRes.status}`);
        const json = (await dRes.json()) as { available_dates: string[]; latest_date: string | null };
        if (!active) return;
        setDates(json.available_dates || []);
        if (json.latest_date) setSelectedDate(json.latest_date);
      } catch (err) {
        if (active) setError(err instanceof Error ? err.message : "Failed to load dates");
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  const runSim = useCallback(async () => {
    if (!selectedDate) return;
    setLoading(true);
    setPlaying(false);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/vwap-theta/simulate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          date: selectedDate,
          instrument,
          width_pts: widthPts,
          delta_tier: deltaTier,
          guardrail_mode: guardrailMode,
          exit_mode: exitMode,
        }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as SimResponse;
      setSim(json);
      setCursor(Math.max(0, json.frames.length - 1));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Simulation failed");
    } finally {
      setLoading(false);
    }
  }, [selectedDate, instrument, widthPts, deltaTier, guardrailMode, exitMode]);

  useEffect(() => {
    void runSim();
  }, [runSim]);

  useEffect(() => {
    if (!playing || !sim || sim.frames.length === 0) return;
    const id = window.setInterval(() => {
      setCursor((c) => {
        if (c >= sim.frames.length - 1) {
          setPlaying(false);
          return c;
        }
        return c + 1;
      });
    }, 180);
    return () => window.clearInterval(id);
  }, [playing, sim]);

  const frame = sim && sim.frames.length > 0 ? sim.frames[Math.min(cursor, sim.frames.length - 1)] : null;

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <FastForward className="h-5 w-5 text-indigo-400" />
              <h1 className="text-lg font-bold text-white">Simulated VWAP Theta Desk</h1>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              08:30–15:00 CST intraday replay of 09:35 Post-IB VWAP &amp; 13:00 Afternoon Bull Put MTM, Pareto guardrails, and exit management.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <select
              value={selectedDate}
              onChange={(e) => setSelectedDate(e.target.value)}
              className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono-num text-white"
            >
              {dates.slice(0, 320).map((d) => (
                <option key={d} value={d}>
                  {d}
                </option>
              ))}
            </select>

            <div className="flex rounded-md border border-indigo-500/40 bg-[#070b11] p-0.5">
              {(["SPX", "XSP"] as Instrument[]).map((ins) => (
                <button
                  key={ins}
                  type="button"
                  onClick={() => setInstrument(ins)}
                  className={`rounded px-2.5 py-1 font-bold ${
                    instrument === ins ? "bg-indigo-500 text-white" : "text-slate-300"
                  }`}
                >
                  {ins}
                </button>
              ))}
            </div>

            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {([10, 15, 20] as WidthPts[]).map((w) => (
                <button
                  key={w}
                  type="button"
                  onClick={() => setWidthPts(w)}
                  className={`rounded px-2 py-1 font-mono-num font-bold ${
                    widthPts === w ? "bg-emerald-500/25 text-emerald-200" : "text-slate-400"
                  }`}
                >
                  {w}w
                </button>
              ))}
            </div>

            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {([12, 15] as DeltaTier[]).map((d) => (
                <button
                  key={d}
                  type="button"
                  onClick={() => setDeltaTier(d)}
                  className={`rounded px-2 py-1 font-mono-num font-bold ${
                    deltaTier === d ? "bg-violet-500/25 text-violet-200" : "text-slate-400"
                  }`}
                >
                  {d}Δ
                </button>
              ))}
            </div>

            <Link
              href="/vwap-theta"
              className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
            >
              Live
            </Link>
            <Link
              href="/historical-vwap-theta"
              className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-semibold text-slate-300 hover:text-white"
            >
              Historical
            </Link>
          </div>
        </div>

        {/* Guardrails & Exit Mode Bar */}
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

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-slate-800 bg-[#0b111b] py-12 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-indigo-400" />
          Loading 08:30–15:00 CST replay for {selectedDate}...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          {error}
        </div>
      )}

      {!loading && sim && frame && (
        <>
          {/* Playback Controls */}
          <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 bg-[#0b111b] p-3">
            <button
              type="button"
              onClick={() => {
                if (cursor >= sim.frames.length - 1) setCursor(0);
                setPlaying((p) => !p);
              }}
              className="inline-flex items-center gap-1.5 rounded-md border border-indigo-500/40 bg-indigo-500/20 px-3 py-1.5 text-xs font-bold text-indigo-200 hover:bg-indigo-500/30"
            >
              {playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
              {playing ? "Pause" : "Replay"}
            </button>
            <button
              type="button"
              onClick={() => {
                setPlaying(false);
                setCursor(0);
              }}
              className="rounded-md border border-slate-700 bg-[#070b11] p-1.5 text-slate-300 hover:text-white"
            >
              <RotateCcw className="h-3.5 w-3.5" />
            </button>
            <input
              type="range"
              min={0}
              max={Math.max(0, sim.frames.length - 1)}
              value={cursor}
              onChange={(e) => {
                setPlaying(false);
                setCursor(Number(e.target.value));
              }}
              className="flex-1 accent-indigo-500"
            />
            <span className="font-mono-num text-xs font-bold text-white">{frame.time_cst}</span>
          </div>

          {/* Live Frame KPI Strip */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">SPX Spot</div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-white">
                {frame.spot.toFixed(2)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">Intraday VWAP</div>
              <div className="mt-1 font-mono-num text-lg font-extrabold text-indigo-300">
                {frame.vwap.toFixed(2)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">09:35 MTM ({instrument})</div>
              <div
                className={`mt-1 font-mono-num text-lg font-extrabold ${
                  frame.t1_mtm_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {fmtUsd(frame.t1_mtm_pnl)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">13:00 MTM ({instrument})</div>
              <div
                className={`mt-1 font-mono-num text-lg font-extrabold ${
                  frame.t2_mtm_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {fmtUsd(frame.t2_mtm_pnl)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] uppercase text-slate-400">Total Session P&amp;L</div>
              <div
                className={`mt-1 font-mono-num text-lg font-extrabold ${
                  frame.total_mtm_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {fmtUsd(frame.total_mtm_pnl)}
              </div>
            </div>
          </div>

          {/* Spot vs VWAP SVG Chart */}
          {sim.frames.length >= 2 && (
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4">
              <div className="mb-2 flex items-center justify-between text-xs">
                <span className="font-bold text-slate-200">
                  Intraday Spot (White) vs. VWAP (Indigo Dashed) — {sim.date}
                </span>
                {frame.event_note && (
                  <span className="rounded border border-indigo-500/40 bg-indigo-500/15 px-2 py-0.5 font-mono-num text-[11px] text-indigo-200">
                    {frame.event_note}
                  </span>
                )}
              </div>
              <svg viewBox="0 0 920 200" className="h-48 w-full rounded-lg border border-slate-800 bg-[#070b11]">
                {(() => {
                  const vis = sim.frames.slice(0, cursor + 1);
                  const vals = sim.frames.flatMap((f) => [f.spot, f.vwap]);
                  const lo = Math.min(...vals) - 2;
                  const hi = Math.max(...vals) + 2;
                  const span = Math.max(hi - lo, 5);
                  const xF = (i: number) => 36 + (i / (sim.frames.length - 1)) * 864;
                  const yF = (v: number) => 14 + ((hi - v) / span) * 172;
                  const spPts = vis.map((f, i) => `${xF(i).toFixed(1)},${yF(f.spot).toFixed(1)}`).join(" ");
                  const vwPts = vis.map((f, i) => `${xF(i).toFixed(1)},${yF(f.vwap).toFixed(1)}`).join(" ");
                  return (
                    <>
                      <polyline points={vwPts} fill="none" stroke="#818cf8" strokeWidth="1.6" strokeDasharray="5,4" />
                      <polyline points={spPts} fill="none" stroke="#f8fafc" strokeWidth="2.2" />
                    </>
                  );
                })()}
              </svg>
            </div>
          )}

          {/* Triggered Tranches Summary */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-2">
            <div className="text-xs font-bold uppercase tracking-wider text-slate-200">
              Session Tranches ({sim.trades.length} fired under {guardrailMode})
            </div>
            {sim.trades.length === 0 ? (
              <div className="text-xs text-slate-500">
                No qualifying tranches fired on {sim.date} under {guardrailMode} guardrails.
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                {sim.trades.map((t) => (
                  <div
                    key={`${t.date}-${t.tranche}`}
                    className="rounded-lg border border-slate-800 bg-[#070b11] p-3 space-y-1 font-mono-num text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="font-bold text-white">{t.tranche_label}</span>
                        <span
                          className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${
                            t.exit_reason === "-8pt Breach Stop"
                              ? "border-amber-500/40 bg-amber-500/15 text-amber-200"
                              : "border-slate-700 bg-slate-800 text-slate-300"
                          }`}
                        >
                          {t.exit_reason ?? "15:00 Cash Settle"} ({t.exit_time_cst})
                        </span>
                      </div>
                      <span className={`font-bold ${t.natural_pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                        {fmtUsd(t.natural_pnl)} Nat (COB {fmtUsd(t.limit_pnl)})
                      </span>
                    </div>
                    <div className="text-slate-300">{t.contract}</div>
                    <div className="text-[11px] text-slate-400">
                      Entry {t.entry_time_cst} (Spot {t.spot_entry.toFixed(1)} vs VWAP {t.vwap_entry.toFixed(1)} · Slope{" "}
                      {(t.vwap_slope_15m ?? 0) >= 0 ? "+" : ""}
                      {(t.vwap_slope_15m ?? 0).toFixed(2)} · ΔVIX {(t.dvix_open ?? 0) >= 0 ? "+" : ""}
                      {(t.dvix_open ?? 0).toFixed(2)}) → Exit {t.spot_settle.toFixed(1)} · Nat Cr ${t.credit_nat.toFixed(2)}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
