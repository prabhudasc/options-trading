"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowUpDown,
  Calendar,
  CheckCircle2,
  FileSpreadsheet,
  Filter,
  Layers,
  Loader2,
  Lock,
  Sparkles,
  TrendingUp,
  Trophy,
} from "lucide-react";
import {
  CHALLENGE_PROFILES,
  isProfileHistoricalTrade,
  type ChallengeProfileId,
} from "@/lib/challengeProfiles";
import { exportMilestoneTradesToExcel } from "@/lib/exportExcel";
import {
  runMilestoneSimulation,
  type MilestoneEquityPoint,
  type MilestoneSimTrade,
  type PnlBasis,
} from "@/lib/milestoneSimulator";
import type { ConsolidatedBacktestResponse, ConsolidatedHistoricalTrade } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type RangePreset = "3M" | "6M" | "1Y" | "3Y" | "5Y" | "ALL" | "CUSTOM";
type BlotterFilter = "ALL" | "WINS" | "LOSSES" | "UNLOCKS" | "BLOCKED";

function fmtUsd(val: number, signed = true): string {
  const abs = Math.abs(val).toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  });
  if (!signed) return val < 0 ? `-$${abs}` : `$${abs}`;
  return `${val >= 0 ? "+" : "-"}$${abs}`;
}

function subtractMonthsIso(endIso: string, months: number): string {
  const [y, m, d] = endIso.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1 - months, d));
  return dt.toISOString().slice(0, 10);
}

function MilestoneEquityChart({
  points,
  accentHex,
  milestoneAmounts,
}: {
  points: MilestoneEquityPoint[];
  accentHex: string;
  milestoneAmounts: Array<{ amount: number; label: string }>;
}) {
  if (points.length < 2) {
    return (
      <div className="flex h-56 items-center justify-center rounded-lg border border-slate-800 bg-[#070b11] text-xs text-slate-500">
        No trades in the selected date range to plot an equity curve.
      </div>
    );
  }

  const W = 920;
  const H = 240;
  const padL = 68;
  const padR = 18;
  const padT = 18;
  const padB = 26;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const allVals = points.flatMap((p) => [p.scaledEquity, p.fixedEquity]);
  const minV = Math.min(...allVals);
  const maxV = Math.max(...allVals);
  const span = Math.max(maxV - minV, 500);
  const lo = Math.max(0, minV - span * 0.06);
  const hi = maxV + span * 0.08;

  const xFor = (i: number) => padL + (i / (points.length - 1)) * plotW;
  const yFor = (v: number) => padT + ((hi - v) / (hi - lo)) * plotH;

  const scaledPoly = points
    .map((p, i) => `${xFor(i).toFixed(1)},${yFor(p.scaledEquity).toFixed(1)}`)
    .join(" ");
  const fixedPoly = points
    .map((p, i) => `${xFor(i).toFixed(1)},${yFor(p.fixedEquity).toFixed(1)}`)
    .join(" ");

  const unlockDots = points
    .map((p, i) => ({ p, i }))
    .filter((item) => Boolean(item.p.unlockedLabel));

  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((f) => lo + (hi - lo) * f);

  return (
    <div className="rounded-lg border border-slate-800 bg-[#070b11] p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-[11px]">
        <div className="flex items-center gap-4">
          <span className="inline-flex items-center gap-1.5 font-semibold text-slate-200">
            <span className="inline-block h-2 w-4 rounded-sm" style={{ backgroundColor: accentHex }} />
            Milestone-Scaled Equity
          </span>
          <span className="inline-flex items-center gap-1.5 text-slate-400">
            <span className="inline-block h-0.5 w-4 border-t border-dashed border-slate-400" />
            Fixed 1-Contract Baseline
          </span>
          <span className="inline-flex items-center gap-1.5 text-emerald-300">
            <span className="inline-block h-2.5 w-2.5 rounded-full bg-emerald-400" />
            Milestone Unlock
          </span>
        </div>
        <span className="font-mono-num text-slate-400">
          {points[0].date} → {points[points.length - 1].date}
        </span>
      </div>

      <svg viewBox={`0 0 ${W} ${H}`} className="h-56 w-full">
        {yTicks.map((v, idx) => {
          const y = yFor(v);
          return (
            <g key={idx}>
              <line
                x1={padL}
                y1={y}
                x2={W - padR}
                y2={y}
                stroke="#1e293b"
                strokeWidth="1"
                strokeDasharray="3,4"
              />
              <text
                x={padL - 8}
                y={y + 3}
                textAnchor="end"
                fill="#64748b"
                fontSize="10"
                fontFamily="monospace"
              >
                {v >= 1_000_000
                  ? `$${(v / 1_000_000).toFixed(2)}M`
                  : v >= 1000
                  ? `$${(v / 1000).toFixed(0)}k`
                  : `$${v.toFixed(0)}`}
              </text>
            </g>
          );
        })}

        {/* Milestone horizontal guide lines when visible inside chart scale */}
        {milestoneAmounts
          .filter((m) => m.amount > lo && m.amount < hi)
          .map((m) => {
            const y = yFor(m.amount);
            return (
              <g key={m.label}>
                <line
                  x1={padL}
                  y1={y}
                  x2={W - padR}
                  y2={y}
                  stroke="#10b981"
                  strokeOpacity="0.3"
                  strokeWidth="1"
                  strokeDasharray="4,4"
                />
                <text
                  x={W - padR - 4}
                  y={y - 3}
                  textAnchor="end"
                  fill="#34d399"
                  fontSize="9"
                  fontFamily="monospace"
                >
                  {m.label}
                </text>
              </g>
            );
          })}

        {/* Fixed 1-ct dashed baseline */}
        <polyline
          points={fixedPoly}
          fill="none"
          stroke="#64748b"
          strokeWidth="1.6"
          strokeDasharray="5,4"
        />

        {/* Milestone-scaled equity curve */}
        <polyline points={scaledPoly} fill="none" stroke={accentHex} strokeWidth="2.4" />

        {/* Milestone unlock dots */}
        {unlockDots.map(({ p, i }) => (
          <g key={`${p.seq}-${p.unlockedLabel}`}>
            <circle
              cx={xFor(i)}
              cy={yFor(p.scaledEquity)}
              r="4.5"
              fill="#10b981"
              stroke="#070b11"
              strokeWidth="1.5"
            />
          </g>
        ))}

        {/* X-axis start/mid/end dates */}
        {[0, Math.floor(points.length / 2), points.length - 1].map((idx) => (
          <text
            key={idx}
            x={xFor(idx)}
            y={H - 6}
            textAnchor={idx === 0 ? "start" : idx === points.length - 1 ? "end" : "middle"}
            fill="#64748b"
            fontSize="10"
            fontFamily="monospace"
          >
            {points[idx].date}
          </text>
        ))}
      </svg>
    </div>
  );
}

export function ChallengeMilestonesView({ profileId }: { profileId: ChallengeProfileId }) {
  const profile = CHALLENGE_PROFILES[profileId];
  const isEmerald = profile.accentTone === "emerald";
  const accentHex = isEmerald ? "#10b981" : "#f59e0b";

  const [rawTrades, setRawTrades] = useState<ConsolidatedHistoricalTrade[]>([]);
  const [availStart, setAvailStart] = useState<string>("");
  const [availEnd, setAvailEnd] = useState<string>("");
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  // Date range & simulation parameters
  const [rangePreset, setRangePreset] = useState<RangePreset>("5Y");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [startBalance, setStartBalance] = useState<number>(profile.startingCapital);
  const [deployPct, setDeployPct] = useState<number>(profile.maxDeployedPct);
  const [pnlBasis, setPnlBasis] = useState<PnlBasis>("NATURAL");
  const [progressiveScaling, setProgressiveScaling] = useState<boolean>(true);
  const [maxContractsCap, setMaxContractsCap] = useState<number>(5);

  // Blotter controls
  const [selectedTierId, setSelectedTierId] = useState<string>("ALL");
  const [blotterFilter, setBlotterFilter] = useState<BlotterFilter>("ALL");
  const [sortOrder, setSortOrder] = useState<"ASC" | "DESC">("ASC");
  const [showAllRows, setShowAllRows] = useState<boolean>(false);
  const abortRef = useRef<AbortController | null>(null);

  const fetchHistory = useCallback(async () => {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/consolidated-alerts/backtest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: ctrl.signal,
        body: JSON.stringify({
          ticker: "SPX",
          start_date: null,
          end_date: null,
          strategies: profile.rankedStrategies,
        }),
      });
      if (!res.ok) {
        throw new Error(`Backtest HTTP ${res.status}`);
      }
      const data = (await res.json()) as ConsolidatedBacktestResponse;
      if (ctrl.signal.aborted) return;
      const filtered = data.trades.filter((t) => isProfileHistoricalTrade(profile, t));
      const minD = data.available_start_date || data.start_date || "";
      const maxD = data.available_end_date || data.end_date || "";
      setRawTrades(filtered);
      setAvailStart(minD);
      setAvailEnd(maxD);
      setStartDate(minD);
      setEndDate(maxD);
    } catch (err) {
      if (ctrl.signal.aborted) return;
      setError(err instanceof Error ? err.message : "Failed to load historical trades");
    } finally {
      if (abortRef.current === ctrl) setLoading(false);
    }
  }, [profile]);

  useEffect(() => {
    void fetchHistory();
    return () => abortRef.current?.abort();
  }, [fetchHistory]);

  const applyPreset = useCallback(
    (preset: RangePreset) => {
      setRangePreset(preset);
      if (!availEnd) return;
      if (preset === "ALL" || preset === "5Y") {
        setStartDate(availStart);
        setEndDate(availEnd);
        return;
      }
      const months =
        preset === "3M" ? 3 : preset === "6M" ? 6 : preset === "1Y" ? 12 : 36;
      const sub = subtractMonthsIso(availEnd, months);
      setStartDate(availStart && sub < availStart ? availStart : sub);
      setEndDate(availEnd);
    },
    [availStart, availEnd]
  );

  const sim = useMemo(() => {
    return runMilestoneSimulation({
      profile,
      trades: rawTrades,
      startBalance: Math.max(500, startBalance),
      deployPct,
      pnlBasis,
      progressiveScaling,
      maxContractsCap,
      startDate: startDate || undefined,
      endDate: endDate || undefined,
    });
  }, [
    profile,
    rawTrades,
    startBalance,
    deployPct,
    pnlBasis,
    progressiveScaling,
    maxContractsCap,
    startDate,
    endDate,
  ]);

  const endBalance = sim.summary.endBalance;
  const fixedEndBalance = sim.summary.fixedEndBalance;

  const unlockCards = useMemo(() => {
    return sim.unlocks.map((u) => ({
      ...u,
      isCurrentActive:
        endBalance >= u.tier.amount &&
        !sim.tiers.some((other) => other.amount > u.tier.amount && endBalance >= other.amount),
    }));
  }, [sim.unlocks, sim.tiers, endBalance]);

  const tierTradeCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const r of sim.trades) {
      counts.set(r.tierId, (counts.get(r.tierId) ?? 0) + 1);
    }
    return counts;
  }, [sim.trades]);

  const filteredBlotter: MilestoneSimTrade[] = useMemo(() => {
    const base = sim.trades.filter((r) => {
      if (selectedTierId !== "ALL" && r.tierId !== selectedTierId) return false;
      if (blotterFilter === "WINS") return r.status === "TAKEN" && r.scaledPnl > 0;
      if (blotterFilter === "LOSSES") return r.status === "TAKEN" && r.scaledPnl <= 0;
      if (blotterFilter === "UNLOCKS")
        return Boolean(r.unlockedMilestoneLabel || r.steppedDownToLabel);
      if (blotterFilter === "BLOCKED") return r.status !== "TAKEN";
      return true;
    });
    return sortOrder === "ASC" ? base : [...base].reverse();
  }, [sim.trades, selectedTierId, blotterFilter, sortOrder]);

  const visibleBlotter = showAllRows ? filteredBlotter : filteredBlotter.slice(0, 120);
  const selectedTierObj =
    selectedTierId === "ALL" ? null : sim.tiers.find((t) => t.id === selectedTierId) ?? null;

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0b111b] p-4">
        <div>
          <div className="flex items-center gap-2">
            <Trophy className={`h-5 w-5 ${isEmerald ? "text-emerald-400" : "text-amber-400"}`} />
            <h1 className="text-lg font-bold text-white">
              {profile.name} — Historical Milestones
            </h1>
            <span
              className={`rounded-full border px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider ${
                isEmerald
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  : "border-amber-500/40 bg-amber-500/15 text-amber-300"
              }`}
            >
              Dynamic Step-Down · {pnlBasis} Fills
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Full historical milestone progression for your {profile.capitalShort} account ({startDate || availStart || "2022"} → {endDate || availEnd || "2026"}), with dynamic contract scaling, intraday concurrency guardrails, and phase-by-phase breakdown.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href={profile.routes.live}
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 text-xs font-semibold text-slate-300 hover:border-slate-500 hover:text-white"
          >
            Live Desk
          </Link>
          <Link
            href={profile.routes.historical}
            className="rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 text-xs font-semibold text-slate-300 hover:border-slate-500 hover:text-white"
          >
            Historical 1ct
          </Link>
        </div>
      </div>

      {/* Date Picker & Parameters Bar */}
      <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          {/* Date Picker + Quick Range Presets */}
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <div className="flex items-center gap-1.5 rounded-md border border-slate-800 bg-[#070b11] px-2.5 py-1 text-[11px] text-slate-400">
              <Calendar className="h-3.5 w-3.5 text-slate-500" />
              <input
                type="date"
                value={startDate}
                min={availStart || undefined}
                max={endDate || availEnd || undefined}
                onChange={(e) => {
                  setStartDate(e.target.value);
                  setRangePreset("CUSTOM");
                }}
                className="bg-transparent font-mono-num font-semibold text-white outline-none [color-scheme:dark]"
                aria-label="Start date"
              />
              <span className="text-slate-600">→</span>
              <input
                type="date"
                value={endDate}
                min={startDate || availStart || undefined}
                max={availEnd || undefined}
                onChange={(e) => {
                  setEndDate(e.target.value);
                  setRangePreset("CUSTOM");
                }}
                className="bg-transparent font-mono-num font-semibold text-white outline-none [color-scheme:dark]"
                aria-label="End date"
              />
            </div>

            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {(["3M", "6M", "1Y", "3Y", "5Y", "ALL"] as RangePreset[]).map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => applyPreset(p)}
                  className={`rounded px-2 py-1 font-bold ${
                    rangePreset === p
                      ? isEmerald
                        ? "bg-emerald-500/20 text-emerald-300"
                        : "bg-amber-500/20 text-amber-300"
                      : "text-slate-400 hover:text-white"
                  }`}
                >
                  {p}
                </button>
              ))}
            </div>
          </div>

          {/* Capital & Scaling Controls */}
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <label className="flex items-center gap-1.5 rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-[11px] text-slate-400">
              Start $
              <input
                type="number"
                min={1000}
                step={500}
                value={startBalance}
                onChange={(e) =>
                  setStartBalance(Math.max(1000, Number(e.target.value) || profile.startingCapital))
                }
                className="w-16 bg-transparent font-mono-num font-bold text-white outline-none"
              />
            </label>

            <label className="flex items-center gap-1.5 rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-[11px] text-slate-400">
              Max Deploy %
              <input
                type="number"
                min={20}
                max={100}
                step={5}
                value={deployPct}
                onChange={(e) =>
                  setDeployPct(Math.max(20, Math.min(100, Number(e.target.value) || 60)))
                }
                className="w-10 bg-transparent font-mono-num font-bold text-white outline-none"
              />
            </label>

            <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
              {(["NATURAL", "LIMIT"] as PnlBasis[]).map((b) => (
                <button
                  key={b}
                  type="button"
                  onClick={() => setPnlBasis(b)}
                  className={`rounded px-2 py-1 font-semibold ${
                    pnlBasis === b ? "bg-sky-500/20 text-sky-300" : "text-slate-400 hover:text-white"
                  }`}
                >
                  {b === "NATURAL" ? "Natural" : "Limit"}
                </button>
              ))}
            </div>

            <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-slate-800 bg-[#070b11] px-2.5 py-1 text-[11px] font-semibold text-slate-300">
              <input
                type="checkbox"
                checked={progressiveScaling}
                onChange={(e) => setProgressiveScaling(e.target.checked)}
                className="accent-emerald-500"
              />
              Auto-Scale &gt; {profileId === "3K" ? "$10k" : "$25k"}
            </label>

            {progressiveScaling && (
              <label className="flex items-center gap-1 rounded-md border border-slate-800 bg-[#070b11] px-2 py-1 text-[11px] text-slate-400">
                Cap
                <select
                  value={maxContractsCap}
                  onChange={(e) => setMaxContractsCap(Number(e.target.value))}
                  className="bg-[#070b11] font-mono-num font-bold text-emerald-300 outline-none"
                >
                  {[2, 3, 5, 10, 15, 25].map((c) => (
                    <option key={c} value={c}>
                      {c}ct
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
        </div>
      </div>

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-slate-800 bg-[#0b111b] py-12 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
          Loading 5-year {profile.name} history...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          {error}
        </div>
      )}

      {!loading && !error && (
        <>
          {/* Milestone Unlock Cards (click any card to filter the Trade Blotter) */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-5">
            {unlockCards.map((u) => {
              const unlocked = u.unlocked;
              const isSelected = selectedTierId === u.tier.id;
              return (
                <button
                  key={u.tier.id}
                  type="button"
                  onClick={() =>
                    setSelectedTierId((prev) => (prev === u.tier.id ? "ALL" : u.tier.id))
                  }
                  className={`cursor-pointer rounded-xl border p-3.5 text-left transition-all ${
                    isSelected
                      ? "border-sky-400 bg-sky-500/15 ring-2 ring-sky-400/60"
                      : u.isCurrentActive
                      ? isEmerald
                        ? "border-emerald-400/70 bg-emerald-500/15 shadow-lg shadow-emerald-950/40 hover:border-sky-400/70"
                        : "border-amber-400/70 bg-amber-500/15 shadow-lg shadow-amber-950/40 hover:border-sky-400/70"
                      : unlocked
                      ? "border-emerald-500/35 bg-[#0b111b] hover:border-sky-400/60"
                      : "border-slate-800 bg-[#0b111b]/70 opacity-65 hover:opacity-90"
                  }`}
                  title={`Click to filter blotter by ${u.tier.label}`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-bold text-white">{u.tier.label}</span>
                    {isSelected ? (
                      <span className="inline-flex items-center gap-1 rounded-full bg-sky-500/25 px-2 py-0.5 text-[10px] font-bold text-sky-200">
                        <Filter className="h-3 w-3" />
                        FILTERED
                      </span>
                    ) : unlocked ? (
                      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/20 px-2 py-0.5 text-[10px] font-bold text-emerald-300">
                        <CheckCircle2 className="h-3 w-3" />
                        {u.isCurrentActive ? "ACTIVE" : "UNLOCKED"}
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 rounded-full bg-slate-800 px-2 py-0.5 text-[10px] font-bold text-slate-400">
                        <Lock className="h-3 w-3" />
                        LOCKED
                      </span>
                    )}
                  </div>

                  <p className="mt-1.5 text-[11px] leading-snug text-slate-300">
                    {u.tier.ruleSummary}
                  </p>

                  <div className="mt-2.5 flex items-center justify-between border-t border-slate-800/80 pt-2 font-mono-num text-[10px] text-slate-400">
                    <span>
                      {unlocked && u.firstUnlockedDate ? `Hit ${u.firstUnlockedDate}` : "Awaiting trigger"}
                    </span>
                    <span className="font-bold text-slate-200">
                      {unlocked && u.tradingDaysToUnlock !== null
                        ? `${u.tradingDaysToUnlock}d`
                        : fmtUsd(u.tier.amount, false)}
                    </span>
                  </div>
                </button>
              );
            })}
          </div>

          {/* Side-by-Side Comparison KPI Strip */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                Milestone Balance
              </div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-emerald-400">
                {fmtUsd(endBalance, false)}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                Net {fmtUsd(sim.summary.netPnl)} ({sim.summary.returnPct.toFixed(0)}%)
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                Fixed 1-ct Balance
              </div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-slate-200">
                {fmtUsd(fixedEndBalance, false)}
              </div>
              <div className="font-mono-num text-[11px] text-emerald-300">
                Boost {fmtUsd(endBalance - fixedEndBalance)}
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                Win Rate / PF
              </div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-white">
                {sim.summary.winRatePct.toFixed(1)}%
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                PF {sim.summary.profitFactor.toFixed(2)} · Peak {sim.summary.peakContracts}ct
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                Scaled Max DD
              </div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-rose-400">
                {sim.summary.maxDdPct.toFixed(1)}%
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                {fmtUsd(sim.summary.maxDdUsd)} (1ct: {sim.summary.fixedMaxDdPct.toFixed(1)}%)
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                Trades Taken / Blk
              </div>
              <div className="mt-1 font-mono-num text-xl font-extrabold text-sky-300">
                {sim.summary.takenCount}
              </div>
              <div className="font-mono-num text-[11px] text-amber-300">
                {sim.summary.blockedCount} guardrail-blocked
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-3">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                Ending Tier
              </div>
              <div className="mt-1 flex items-center gap-1.5 text-base font-extrabold text-emerald-300">
                <TrendingUp className="h-4 w-4" />
                {sim.summary.finalTierBadge}
              </div>
              <div className="font-mono-num text-[11px] text-slate-400">
                {sim.summary.totalTradingDays} trading days
              </div>
            </div>
          </div>

          {/* Dual Equity Curve */}
          <MilestoneEquityChart
            points={sim.equityCurve}
            accentHex={accentHex}
            milestoneAmounts={sim.tiers.map((t) => ({ amount: t.amount, label: t.label }))}
          />

          {/* Phase-by-Phase Milestone Breakdown Table */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
                <Layers className="h-4 w-4 text-sky-400" />
                <span>Phase-by-Phase Milestone Breakdown</span>
              </div>
              <span className="text-[11px] text-slate-400">
                Trades, win rate, P&amp;L, days spent, and dynamic step-downs inside each milestone tier
              </span>
            </div>

            <div className="overflow-x-auto rounded-lg border border-slate-800/90">
              <table className="w-full text-left font-mono-num text-xs">
                <thead className="border-b border-slate-800 bg-[#070b11] text-[10px] uppercase tracking-wider text-slate-400">
                  <tr>
                    <th className="px-3 py-2">Milestone Tier</th>
                    <th className="px-3 py-2">First Unlocked</th>
                    <th className="px-3 py-2 text-right">Trades Taken</th>
                    <th className="px-3 py-2 text-right">Blocked</th>
                    <th className="px-3 py-2 text-right">Win Rate</th>
                    <th className="px-3 py-2 text-right">Avg Size</th>
                    <th className="px-3 py-2 text-right">Tier Net P&amp;L</th>
                    <th className="px-3 py-2 text-right">Days Spent</th>
                    <th className="px-3 py-2 text-right">Step-Downs</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {sim.phaseBreakdown.map((ph) => {
                    const isSelected = selectedTierId === ph.tierId;
                    return (
                      <tr
                        key={ph.tierId}
                        onClick={() =>
                          setSelectedTierId((prev) => (prev === ph.tierId ? "ALL" : ph.tierId))
                        }
                        className={`cursor-pointer transition-colors ${
                          isSelected ? "bg-sky-500/15" : "hover:bg-slate-800/35"
                        }`}
                        title={`Click to filter blotter by ${ph.tierLabel}`}
                      >
                        <td className="px-3 py-2 whitespace-nowrap">
                          <span className="font-bold text-white">{ph.tierLabel}</span>
                          <span className="ml-2 rounded border border-slate-700 bg-[#070b11] px-1.5 py-0.5 text-[10px] text-slate-300">
                            {ph.tierShortBadge}
                          </span>
                          {isSelected && (
                            <span className="ml-1.5 rounded bg-sky-500/25 px-1.5 py-0.5 text-[10px] font-bold text-sky-300">
                              Filtered
                            </span>
                          )}
                        </td>
                        <td className="px-3 py-2 whitespace-nowrap text-slate-300">
                          {ph.unlocked && ph.firstUnlockedDate ? (
                            <span className="text-emerald-300">{ph.firstUnlockedDate}</span>
                          ) : (
                            <span className="text-slate-500">Locked</span>
                          )}
                        </td>
                        <td className="px-3 py-2 text-right font-semibold text-white">
                          {ph.tradesTaken}
                        </td>
                        <td className="px-3 py-2 text-right text-amber-300">
                          {ph.tradesBlocked}
                        </td>
                        <td className="px-3 py-2 text-right text-slate-200">
                          {ph.tradesTaken > 0 ? `${ph.winRatePct.toFixed(1)}%` : "—"}
                        </td>
                        <td className="px-3 py-2 text-right text-sky-300">
                          {ph.tradesTaken > 0 ? `${ph.avgContracts.toFixed(2)}ct` : "—"}
                        </td>
                        <td
                          className={`px-3 py-2 text-right font-bold ${
                            ph.netPnl > 0
                              ? "text-emerald-400"
                              : ph.netPnl < 0
                              ? "text-rose-400"
                              : "text-slate-400"
                          }`}
                        >
                          {ph.tradesTaken > 0 ? fmtUsd(ph.netPnl) : "—"}
                        </td>
                        <td className="px-3 py-2 text-right text-slate-300">
                          {ph.tradingDaysSpent}d
                        </td>
                        <td className="px-3 py-2 text-right">
                          {ph.stepDownCount > 0 ? (
                            <span className="rounded bg-amber-500/15 px-1.5 py-0.5 font-bold text-amber-300">
                              {ph.stepDownCount}
                            </span>
                          ) : (
                            <span className="text-slate-500">0</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>

          {/* Historical Milestone Trade Blotter */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111b] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
                <Sparkles className="h-4 w-4 text-emerald-400" />
                <span>
                  Historical Milestone Trade Blotter ({filteredBlotter.length} rows
                  {selectedTierObj ? ` · ${selectedTierObj.label}` : ""})
                </span>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => setSortOrder((o) => (o === "ASC" ? "DESC" : "ASC"))}
                  className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1 text-[11px] font-semibold text-slate-300 hover:border-slate-500 hover:text-white"
                  title="Toggle chronological sort order"
                >
                  <ArrowUpDown className="h-3.5 w-3.5 text-sky-400" />
                  {sortOrder === "ASC" ? "Oldest → Newest" : "Newest → Oldest"}
                </button>

                <button
                  type="button"
                  disabled={filteredBlotter.length === 0}
                  onClick={() =>
                    exportMilestoneTradesToExcel({
                      filenamePrefix: selectedTierObj
                        ? `${profile.csvPrefix}_${selectedTierObj.id.toLowerCase()}`
                        : profile.csvPrefix,
                      startDate: startDate || availStart,
                      endDate: endDate || availEnd,
                      rows:
                        sortOrder === "ASC"
                          ? filteredBlotter
                          : [...filteredBlotter].reverse(),
                      unlocks: sim.unlocks,
                      phaseBreakdown: sim.phaseBreakdown,
                    })
                  }
                  className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/25 disabled:opacity-40"
                >
                  <FileSpreadsheet className="h-3.5 w-3.5" />
                  {selectedTierObj || blotterFilter !== "ALL"
                    ? `Export Excel (${filteredBlotter.length})`
                    : "Export to Excel"}
                </button>

                <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5 text-[11px]">
                  {(
                    [
                      { k: "ALL", lbl: "All" },
                      { k: "WINS", lbl: "Wins" },
                      { k: "LOSSES", lbl: "Losses" },
                      { k: "UNLOCKS", lbl: "Unlocks" },
                      { k: "BLOCKED", lbl: "Blocked" },
                    ] as Array<{ k: BlotterFilter; lbl: string }>
                  ).map((f) => (
                    <button
                      key={f.k}
                      type="button"
                      onClick={() => setBlotterFilter(f.k)}
                      className={`rounded px-2 py-0.5 font-semibold ${
                        blotterFilter === f.k
                          ? "bg-sky-500/20 text-sky-300"
                          : "text-slate-400 hover:text-white"
                      }`}
                    >
                      {f.lbl}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {/* Milestone Tier Filter Pills */}
            <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-800/70 pt-2.5 text-[11px]">
              <span className="inline-flex items-center gap-1 pr-1 font-semibold uppercase tracking-wider text-slate-400">
                <Filter className="h-3 w-3 text-slate-500" />
                Milestone:
              </span>
              <button
                type="button"
                onClick={() => setSelectedTierId("ALL")}
                className={`rounded-md border px-2.5 py-1 font-semibold transition-colors ${
                  selectedTierId === "ALL"
                    ? "border-sky-500/50 bg-sky-500/20 text-sky-200"
                    : "border-slate-800 bg-[#070b11] text-slate-400 hover:border-slate-600 hover:text-white"
                }`}
              >
                All Tiers ({sim.trades.length})
              </button>
              {sim.tiers.map((tier) => {
                const cnt = tierTradeCounts.get(tier.id) ?? 0;
                const active = selectedTierId === tier.id;
                return (
                  <button
                    key={tier.id}
                    type="button"
                    onClick={() =>
                      setSelectedTierId((prev) => (prev === tier.id ? "ALL" : tier.id))
                    }
                    className={`rounded-md border px-2.5 py-1 font-semibold transition-colors ${
                      active
                        ? "border-sky-500/50 bg-sky-500/20 text-sky-200"
                        : "border-slate-800 bg-[#070b11] text-slate-300 hover:border-slate-600 hover:text-white"
                    }`}
                  >
                    {tier.label}{" "}
                    <span className="font-mono-num text-[10px] text-slate-400">({cnt})</span>
                  </button>
                );
              })}
            </div>

            <div className="overflow-x-auto rounded-lg border border-slate-800/90">
              <table className="w-full text-left font-mono-num text-xs">
                <thead className="border-b border-slate-800 bg-[#070b11] text-[10px] uppercase tracking-wider text-slate-400">
                  <tr>
                    <th className="px-2.5 py-2">#</th>
                    <th className="px-2.5 py-2">Date</th>
                    <th className="px-2.5 py-2">Milestone Tier</th>
                    <th className="px-2.5 py-2">Strategy</th>
                    <th className="px-2.5 py-2">Contract</th>
                    <th className="px-2.5 py-2 text-center">Size</th>
                    <th className="px-2.5 py-2 text-right">Scaled Risk</th>
                    <th className="px-2.5 py-2 text-right">Scaled P&amp;L</th>
                    <th className="px-2.5 py-2 text-right">Balance</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {visibleBlotter.map((r) => {
                    const meta = profile.deskMeta[r.trade.strategy_id];
                    const isBlocked = r.status !== "TAKEN";
                    return (
                      <tr
                        key={r.seq}
                        className={
                          r.unlockedMilestoneLabel
                            ? "bg-emerald-500/10"
                            : isBlocked
                            ? "bg-amber-500/5 opacity-70"
                            : "hover:bg-slate-800/30"
                        }
                      >
                        <td className="px-2.5 py-2 text-slate-500">{r.seq}</td>
                        <td className="px-2.5 py-2 whitespace-nowrap text-slate-200">
                          {r.trade.date}
                          <div className="text-[10px] text-slate-500">{r.trade.entry_time_cst}</div>
                        </td>
                        <td className="px-2.5 py-2 whitespace-nowrap">
                          <span className="inline-block rounded border border-slate-700 bg-[#070b11] px-1.5 py-0.5 text-[10px] font-bold text-slate-200">
                            {r.tierBadge}
                          </span>
                          {r.unlockedMilestoneLabel && (
                            <div className="mt-0.5 text-[10px] font-bold text-emerald-300">
                              ★ UNLOCKED {r.unlockedMilestoneLabel}
                            </div>
                          )}
                          {r.steppedDownToLabel && (
                            <div className="mt-0.5 text-[10px] font-bold text-amber-300">
                              ↓ Step-down → {r.steppedDownToLabel}
                            </div>
                          )}
                        </td>
                        <td className="px-2.5 py-2 whitespace-nowrap">
                          <span
                            className={`inline-block rounded border px-2 py-0.5 text-[10px] font-bold ${
                              meta?.badgeCls ?? "border-slate-700 bg-slate-800 text-slate-300"
                            }`}
                          >
                            #{r.rank} {meta?.shortLabel ?? r.trade.strategy_label}
                          </span>
                        </td>
                        <td className="px-2.5 py-2 text-slate-200">{r.trade.contract}</td>
                        <td className="px-2.5 py-2 text-center">
                          {isBlocked ? (
                            <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-bold text-amber-300">
                              {r.status === "BLOCKED_SLOTS" ? "SLOTS" : "CAP"}
                            </span>
                          ) : (
                            <span className="font-bold text-sky-300">{r.contracts}ct</span>
                          )}
                        </td>
                        <td className="px-2.5 py-2 text-right text-slate-300">
                          {isBlocked ? "—" : fmtUsd(r.scaledRisk, false)}
                        </td>
                        <td
                          className={`px-2.5 py-2 text-right font-bold ${
                            isBlocked
                              ? "text-slate-500"
                              : r.scaledPnl > 0
                              ? "text-emerald-400"
                              : "text-rose-400"
                          }`}
                        >
                          {isBlocked ? "BLOCKED" : fmtUsd(r.scaledPnl)}
                        </td>
                        <td className="px-2.5 py-2 text-right font-bold text-white">
                          {fmtUsd(r.balanceAfter, false)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {filteredBlotter.length > 120 && (
              <div className="flex justify-center pt-1">
                <button
                  type="button"
                  onClick={() => setShowAllRows((s) => !s)}
                  className="rounded-md border border-slate-700 bg-[#070b11] px-3 py-1 text-xs font-semibold text-slate-300 hover:text-white"
                >
                  {showAllRows
                    ? sortOrder === "ASC"
                      ? "Show First 120 Rows"
                      : "Show Latest 120 Rows"
                    : `Show All ${filteredBlotter.length} Rows`}
                </button>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
