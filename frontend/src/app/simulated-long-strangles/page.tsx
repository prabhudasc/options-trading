"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  ArrowLeftRight,
  FastForward,
  History,
  Loader2,
  Pause,
  Play,
  Radio,
  RotateCcw,
  ShieldCheck,
  SlidersHorizontal,
} from "lucide-react";
import type {
  LongStrangleBonusExitMode,
  LongStranglePrimaryExitMode,
  LongStrangleSimPositionState,
  LongStrangleSimResponse,
  LongStrangleStructureMode,
  LongStrangleTrancheMode,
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

function posBadgeCls(status: LongStrangleSimPositionState["status"]): string {
  switch (status) {
    case "TP_HIT":
    case "BE_LOCK":
      return "border-emerald-500/50 bg-emerald-500/20 text-emerald-300";
    case "OPEN":
      return "border-sky-500/45 bg-sky-500/15 text-sky-300";
    case "CASH_SETTLED":
    case "TRAIL_STOP":
      return "border-amber-500/45 bg-amber-500/15 text-amber-200";
    case "SKIPPED":
      return "border-slate-700 bg-slate-800/80 text-slate-400";
    default:
      return "border-slate-700 bg-slate-900 text-slate-400";
  }
}

function SimPositionCard({ pos }: { pos: LongStrangleSimPositionState }) {
  const pnl = pos.mtm_pnl_nat;
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-4 space-y-2.5">
      <div className="flex items-center justify-between gap-2">
        <div className="text-sm font-semibold text-slate-100">{pos.tranche_label}</div>
        <div className="flex items-center gap-1.5">
          {pos.status === "OPEN" && pos.be_armed && pos.be_floor_pts !== null && pos.be_floor_pts !== undefined && (
            <span className="rounded-full border border-amber-500/50 bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold text-amber-200">
              BE ARMED (${pos.be_floor_pts.toFixed(2)})
            </span>
          )}
          <span className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${posBadgeCls(pos.status)}`}>
            {pos.status.replace("_", " ")}
          </span>
        </div>
      </div>

      {pos.status === "SKIPPED" ? (
        <p className="text-xs text-slate-400">{pos.skip_reason ?? "Skipped"}</p>
      ) : pos.status === "WAITING" ? (
        <p className="text-xs text-slate-400">Waiting for scheduled entry window...</p>
      ) : (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
            <div className="rounded border border-slate-800 bg-slate-950/70 p-2">
              <div className="text-[10px] text-slate-400 uppercase">Strikes</div>
              <div className="font-mono font-semibold text-slate-100">
                {pos.put_strike}P / {pos.call_strike}C
              </div>
              <div className="text-[10px] text-slate-500">Entry {pos.entry_time_cst}</div>
            </div>
            <div className="rounded border border-slate-800 bg-slate-950/70 p-2">
              <div className="text-[10px] text-slate-400 uppercase">Debit (Ask/Mid)</div>
              <div className="font-mono font-semibold text-amber-300">
                ${pos.debit_natural?.toFixed(2)}
              </div>
              <div className="text-[10px] text-slate-500">Mid ${pos.debit_mid?.toFixed(2)}</div>
            </div>
            <div className="rounded border border-slate-800 bg-slate-950/70 p-2">
              <div className="text-[10px] text-slate-400 uppercase">Mark / Target</div>
              <div className="font-mono font-semibold text-slate-100">
                ${pos.current_value_nat?.toFixed(2) ?? "--"}
              </div>
              <div className="text-[10px] text-slate-500">
                {pos.tp_target_pts ? `TP $${pos.tp_target_pts.toFixed(2)}` : "15:00 Close"}
              </div>
            </div>
            <div className="rounded border border-slate-800 bg-slate-950/70 p-2">
              <div className="text-[10px] text-slate-400 uppercase">MTM P&amp;L (Nat)</div>
              <div
                className={`font-mono font-semibold ${
                  pnl !== null && pnl !== undefined && pnl >= 0 ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {fmtDollar(pnl, true)}
              </div>
              <div className="text-[10px] text-slate-500">
                ROI {pos.mtm_roi_nat_pct !== null && pos.mtm_roi_nat_pct !== undefined ? `${pos.mtm_roi_nat_pct > 0 ? "+" : ""}${pos.mtm_roi_nat_pct.toFixed(1)}%` : "--"} · MFE +{pos.mfe_pct?.toFixed(0) ?? 0}%
              </div>
            </div>
          </div>
          {pos.order_ticket && (
            <div className="rounded border border-slate-800 bg-slate-950/80 px-2.5 py-1.5 text-[11px] font-mono text-slate-300 break-all">
              {pos.order_ticket}
            </div>
          )}
        </>
      )}
    </div>
  );
}

export default function SimulatedLongStranglesPage() {
  const [monthEndDates, setMonthEndDates] = useState<string[]>([]);
  const [allDates, setAllDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [researchMode, setResearchMode] = useState(false);

  const [trancheMode, setTrancheMode] = useState<LongStrangleTrancheMode>("BOTH");
  const [structureMode, setStructureMode] = useState<LongStrangleStructureMode>("STRANGLE_25D");
  const [primaryExit, setPrimaryExit] = useState<LongStranglePrimaryExitMode>("TP_200_BE");
  const [primarySkipFomc, setPrimarySkipFomc] = useState(true);
  const [primarySkipDecYearEnd, setPrimarySkipDecYearEnd] = useState(true);
  const [primaryMaxAmExhaust, setPrimaryMaxAmExhaust] = useState(1.9);
  const [primarySkipPosGexPin, setPrimarySkipPosGexPin] = useState(true);
  const [bonusExit, setBonusExit] = useState<LongStrangleBonusExitMode>("HTC");
  const [bonusSkipQE, setBonusSkipQE] = useState(true);
  const [bonusSkipFomc, setBonusSkipFomc] = useState(true);
  const [bonusMaxSpread, setBonusMaxSpread] = useState(10);
  const [bonusMaxIvVix, setBonusMaxIvVix] = useState(1.8);
  const [bonusSkipNegGexUpMo, setBonusSkipNegGexUpMo] = useState(true);
  const [allowNonME, setAllowNonME] = useState(false);

  const [sim, setSim] = useState<LongStrangleSimResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [frameIdx, setFrameIdx] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(10);

  useEffect(() => {
    (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/long-strangles/dates?ticker=SPX`, {
          cache: "no-store",
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = await res.json();
        const me = (json.month_end_dates ?? []) as string[];
        const all = (json.available_dates ?? []) as string[];
        setMonthEndDates(me);
        setAllDates(all);
        if (json.latest_month_end_date) {
          setSelectedDate(json.latest_month_end_date);
        }
      } catch (e) {
        setError(e instanceof Error ? e.message : "Failed to load cached dates");
      }
    })();
  }, []);

  const runSim = useCallback(
    async (dateStr: string) => {
      if (!dateStr) return;
      setLoading(true);
      setError(null);
      setPlaying(false);
      try {
        const res = await fetch(`${API_BASE}/api/long-strangles/simulate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ticker: "SPX",
            date: dateStr,
            tranche_mode: researchMode ? trancheMode : "BOTH",
            structure_mode: researchMode ? structureMode : "STRANGLE_25D",
            primary_exit_mode: researchMode ? primaryExit : "TP_200_BE",
            primary_skip_fomc: researchMode ? primarySkipFomc : true,
            primary_skip_dec_year_end: researchMode ? primarySkipDecYearEnd : true,
            primary_max_am_exhaust_ratio: researchMode ? primaryMaxAmExhaust : 1.9,
            primary_skip_pos_gex_pin: researchMode ? primarySkipPosGexPin : true,
            primary_pos_gex_min_b: 1.0,
            bonus_exit_mode: researchMode ? bonusExit : "HTC",
            bonus_skip_quarter_end: researchMode ? bonusSkipQE : true,
            bonus_skip_fomc: researchMode ? bonusSkipFomc : true,
            bonus_max_spread_pct: researchMode ? bonusMaxSpread : 10.0,
            bonus_max_iv_vix_ratio: researchMode ? bonusMaxIvVix : 1.8,
            bonus_skip_neg_gex_up_month: researchMode ? bonusSkipNegGexUpMo : true,
            bonus_up_month_mtd_pct: 1.5,
            allow_non_month_end: researchMode ? allowNonME : false,
          }),
        });
        if (!res.ok) {
          const txt = await res.text();
          throw new Error(txt || `HTTP ${res.status}`);
        }
        const json = (await res.json()) as LongStrangleSimResponse;
        setSim(json);
        setFrameIdx(Math.max(0, json.frames.length - 1));
      } catch (e) {
        setError(e instanceof Error ? e.message : "Simulation failed");
      } finally {
        setLoading(false);
      }
    },
    [
      researchMode,
      trancheMode,
      structureMode,
      primaryExit,
      primarySkipFomc,
      primarySkipDecYearEnd,
      primaryMaxAmExhaust,
      primarySkipPosGexPin,
      bonusExit,
      bonusSkipQE,
      bonusSkipFomc,
      bonusMaxSpread,
      bonusMaxIvVix,
      bonusSkipNegGexUpMo,
      allowNonME,
    ]
  );

  useEffect(() => {
    if (selectedDate) {
      runSim(selectedDate);
    }
  }, [selectedDate, runSim]);

  useEffect(() => {
    if (!playing || !sim || sim.frames.length === 0) return;
    const ms = Math.max(40, Math.round(1000 / speed));
    const id = setInterval(() => {
      setFrameIdx((prev) => {
        if (prev >= sim.frames.length - 1) {
          setPlaying(false);
          return prev;
        }
        return prev + 1;
      });
    }, ms);
    return () => clearInterval(id);
  }, [playing, speed, sim]);

  const currentFrame = sim && sim.frames.length > 0 ? sim.frames[Math.min(frameIdx, sim.frames.length - 1)] : null;

  // Compact SVG Intraday MTM Curve
  const svgChart = useMemo(() => {
    if (!sim || sim.frames.length < 2) return null;
    const W = 720;
    const H = 180;
    const padX = 46;
    const padY = 18;
    const vals = sim.frames.map((f) => f.combined_pnl_nat);
    const minV = Math.min(0, ...vals);
    const maxV = Math.max(100, ...vals);
    const span = Math.max(1, maxV - minV);
    const toX = (i: number) => padX + (i / (sim.frames.length - 1)) * (W - padX * 2);
    const toY = (v: number) => H - padY - ((v - minV) / span) * (H - padY * 2);
    const zeroY = toY(0);
    const pts = sim.frames
      .slice(0, frameIdx + 1)
      .map((f, i) => `${toX(i).toFixed(1)},${toY(f.combined_pnl_nat).toFixed(1)}`)
      .join(" ");
    const curX = toX(frameIdx);
    const curY = toY(vals[Math.min(frameIdx, vals.length - 1)]);
    return { W, H, padX, zeroY, pts, curX, curY, minV, maxV };
  }, [sim, frameIdx]);

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 p-4 sm:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <FastForward className="h-5 w-5 text-sky-400" />
            <h1 className="text-xl font-bold tracking-tight">
              Simulated Long Strangles (Month-End)
            </h1>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            1-minute 10:15–15:00 CST replay of Plan 2C Primary (10:30, Non-Dec NYE + AM Exhaust &lt;1.9× + +200% TP + BE Ratchet) &amp; Bonus (14:45 Non-QE · IV≤1.8× · No Neg-GEX Up-Mo) · Pure replay (zero emails)
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link
            href="/long-strangles"
            className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-1.5 text-xs font-medium text-emerald-300 hover:bg-emerald-500/20"
          >
            <Radio className="h-3.5 w-3.5" /> Live Desk
          </Link>
          <Link
            href="/historical-long-strangles"
            className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-300 hover:bg-amber-500/20"
          >
            <History className="h-3.5 w-3.5" /> 5Y History
          </Link>
        </div>
      </div>

      {/* Controls Bar */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-xs font-medium text-slate-300">Month-End Date:</label>
            <select
              value={selectedDate}
              onChange={(e) => setSelectedDate(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-slate-100"
            >
              {(researchMode && allowNonME ? allDates : monthEndDates).map((d) => (
                <option key={d} value={d}>
                  {d}
                </option>
              ))}
            </select>

            {/* Quick-jump Month-End pills */}
            <div className="hidden md:flex items-center gap-1">
              {monthEndDates.slice(0, 6).map((d) => (
                <button
                  key={d}
                  type="button"
                  onClick={() => setSelectedDate(d)}
                  className={`rounded px-2 py-1 text-[11px] font-mono border ${
                    selectedDate === d
                      ? "border-violet-500/60 bg-violet-500/20 text-violet-200"
                      : "border-slate-800 bg-slate-950/70 text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {d}
                </button>
              ))}
            </div>
          </div>

          <button
            type="button"
            onClick={() => setResearchMode((v) => !v)}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium ${
              researchMode
                ? "border-amber-500/50 bg-amber-500/15 text-amber-200"
                : "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
            }`}
          >
            {researchMode ? <SlidersHorizontal className="h-3.5 w-3.5" /> : <ShieldCheck className="h-3.5 w-3.5" />}
            {researchMode ? "Research Mode (Custom)" : "Live Parity Lock (Plan 2C: Non-Dec NYE + AM <1.9× + GEX/Vol Guards)"}
          </button>
        </div>

        {researchMode && (
          <div className="grid grid-cols-2 sm:grid-cols-6 gap-2 pt-2 border-t border-slate-800 text-xs">
            <select
              value={trancheMode}
              onChange={(e) => setTrancheMode(e.target.value as LongStrangleTrancheMode)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value="BOTH">Both Tranches</option>
              <option value="PRIMARY_1030">Primary 10:30 Only</option>
              <option value="BONUS_1445">Bonus 14:45 Only</option>
            </select>
            <select
              value={structureMode}
              onChange={(e) => setStructureMode(e.target.value as LongStrangleStructureMode)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value="STRANGLE_25D">25Δ Strangle</option>
              <option value="STRANGLE_15D">15Δ Strangle</option>
              <option value="STRADDLE">ATM Straddle</option>
            </select>
            <select
              value={primaryExit}
              onChange={(e) => setPrimaryExit(e.target.value as LongStranglePrimaryExitMode)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value="TP_200_BE">10:30: +200% TP + BE</option>
              <option value="TP_200">10:30: +200% TP Only</option>
              <option value="HTC">10:30: Hold Close</option>
              <option value="TP_100">10:30: +100% TP</option>
              <option value="TR_50_25">10:30: Trail 50/25</option>
            </select>
            <select
              value={bonusExit}
              onChange={(e) => setBonusExit(e.target.value as LongStrangleBonusExitMode)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value="HTC">14:45: Hold Close</option>
              <option value="TR_50_25">14:45: Trail 50/25</option>
              <option value="TP_100">14:45: +100% TP</option>
            </select>
            <select
              value={bonusMaxSpread}
              onChange={(e) => setBonusMaxSpread(Number(e.target.value))}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value={10}>14:45 Sprd ≤10%</option>
              <option value={12}>14:45 Sprd ≤12%</option>
              <option value={0}>14:45 Sprd OFF</option>
            </select>
            <select
              value={bonusMaxIvVix}
              onChange={(e) => setBonusMaxIvVix(Number(e.target.value))}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value={1.8}>14:45 IV/VIX ≤1.8×</option>
              <option value={1.6}>14:45 IV/VIX ≤1.6×</option>
              <option value={0}>14:45 IV/VIX OFF</option>
            </select>
            <select
              value={primaryMaxAmExhaust}
              onChange={(e) => setPrimaryMaxAmExhaust(Number(e.target.value))}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1"
            >
              <option value={1.9}>10:30 AM &lt;1.9× EM</option>
              <option value={1.75}>10:30 AM &lt;1.75× EM</option>
              <option value={0}>10:30 AM Exhaust OFF</option>
            </select>
            <label className="inline-flex items-center gap-1.5 text-slate-300 px-1">
              <input
                type="checkbox"
                checked={primarySkipDecYearEnd}
                onChange={(e) => setPrimarySkipDecYearEnd(e.target.checked)}
              />
              10:30 Skip Dec NYE
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300 px-1">
              <input
                type="checkbox"
                checked={primarySkipFomc}
                onChange={(e) => setPrimarySkipFomc(e.target.checked)}
              />
              10:30 No-FOMC
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300 px-1">
              <input
                type="checkbox"
                checked={primarySkipPosGexPin}
                onChange={(e) => setPrimarySkipPosGexPin(e.target.checked)}
              />
              10:30 No +GEX Pin
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300 px-1">
              <input
                type="checkbox"
                checked={bonusSkipQE}
                onChange={(e) => setBonusSkipQE(e.target.checked)}
              />
              14:45 Non-QE
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300 px-1">
              <input
                type="checkbox"
                checked={bonusSkipFomc}
                onChange={(e) => setBonusSkipFomc(e.target.checked)}
              />
              14:45 No-FOMC
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300 px-1">
              <input
                type="checkbox"
                checked={bonusSkipNegGexUpMo}
                onChange={(e) => setBonusSkipNegGexUpMo(e.target.checked)}
              />
              14:45 No -GEX Up-Mo
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-300 px-1">
              <input
                type="checkbox"
                checked={allowNonME}
                onChange={(e) => setAllowNonME(e.target.checked)}
              />
              Allow Non-ME
            </label>
          </div>
        )}
      </div>

      {loading && (
        <div className="flex items-center justify-center py-12 text-slate-400 text-sm gap-2">
          <Loader2 className="h-4 w-4 animate-spin" /> Loading 1-minute replay...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-950/30 p-4 text-xs text-rose-200">
          {error}
        </div>
      )}

      {sim && currentFrame && (
        <>
          {/* Playback Controls + Telemetry */}
          <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    if (frameIdx >= sim.frames.length - 1) setFrameIdx(0);
                    setPlaying((p) => !p);
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/50 bg-sky-500/15 px-3 py-1.5 text-xs font-semibold text-sky-200 hover:bg-sky-500/25"
                >
                  {playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                  {playing ? "Pause" : "Replay"}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setPlaying(false);
                    setFrameIdx(0);
                  }}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
                >
                  <RotateCcw className="h-3.5 w-3.5" /> Reset
                </button>
                <div className="flex items-center gap-1">
                  {[2, 5, 10, 30].map((sp) => (
                    <button
                      key={sp}
                      type="button"
                      onClick={() => setSpeed(sp)}
                      className={`rounded px-2 py-1 text-[11px] font-mono border ${
                        speed === sp
                          ? "border-sky-500/50 bg-sky-500/20 text-sky-200"
                          : "border-slate-800 bg-slate-950 text-slate-400"
                      }`}
                    >
                      {sp}x
                    </button>
                  ))}
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-4 text-xs font-mono">
                <span>
                  <span className="text-slate-500">Time:</span>{" "}
                  <strong className="text-slate-100">{currentFrame.time_cst} CST</strong>
                </span>
                <span>
                  <span className="text-slate-500">SPX:</span>{" "}
                  <strong className="text-slate-100">{currentFrame.spot.toFixed(2)}</strong>
                </span>
                <span>
                  <span className="text-slate-500">Day Range:</span>{" "}
                  <strong className="text-slate-200">{sim.day_range_pct.toFixed(2)}%</strong>
                </span>
                <span>
                  <span className="text-slate-500">Combined Nat:</span>{" "}
                  <strong
                    className={
                      currentFrame.combined_pnl_nat >= 0 ? "text-emerald-300" : "text-rose-300"
                    }
                  >
                    {fmtDollar(currentFrame.combined_pnl_nat, true)}
                  </strong>
                </span>
                <span className="rounded-full border border-slate-700 bg-slate-800 px-2 py-0.5 text-[10px] text-slate-300">
                  {sim.is_quarter_end ? "Quarter-End" : sim.is_month_end ? "Non-QE Month-End" : "Non-Month-End"}
                </span>
              </div>
            </div>

            <input
              type="range"
              min={0}
              max={Math.max(0, sim.frames.length - 1)}
              value={frameIdx}
              onChange={(e) => {
                setPlaying(false);
                setFrameIdx(Number(e.target.value));
              }}
              className="w-full accent-violet-400"
            />

            {svgChart && (
              <div className="overflow-x-auto">
                <svg viewBox={`0 0 ${svgChart.W} ${svgChart.H}`} className="w-full h-44">
                  <line
                    x1={svgChart.padX}
                    x2={svgChart.W - svgChart.padX}
                    y1={svgChart.zeroY}
                    y2={svgChart.zeroY}
                    stroke="#334155"
                    strokeDasharray="4 4"
                  />
                  <polyline
                    fill="none"
                    stroke="#a78bfa"
                    strokeWidth="2.2"
                    points={svgChart.pts}
                  />
                  <circle cx={svgChart.curX} cy={svgChart.curY} r="4" fill="#34d399" />
                  <text x={6} y={20} fill="#94a3b8" fontSize="10">
                    {fmtDollar(svgChart.maxV, true)}
                  </text>
                  <text x={6} y={svgChart.H - 8} fill="#94a3b8" fontSize="10">
                    {fmtDollar(svgChart.minV, true)}
                  </text>
                </svg>
              </div>
            )}
          </div>

          {/* Dual Tranche Live Replay Position Cards */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <SimPositionCard pos={currentFrame.primary_pos} />
            <SimPositionCard pos={currentFrame.bonus_pos} />
          </div>
        </>
      )}
    </div>
  );
}
