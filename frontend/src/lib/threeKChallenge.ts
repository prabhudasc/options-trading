import type {
  ConsolidatedAlertItem,
  ConsolidatedHistoricalTrade,
  ConsolidatedStrategyId,
} from "@/types/market";

export const THREE_K_STARTING_CAPITAL = 3000;
export const THREE_K_MAX_DEPLOYED_USD = 1800; // 60% max concurrent risk on $3,000
export const THREE_K_MAX_CONCURRENT = 2;
export const THREE_K_BALANCE_STORAGE_KEY = "zero_dte_3k_challenge_balance_v1";
export const THREE_K_CHIME_STORAGE_KEY = "zero_dte_3k_challenge_chime_v1";

export type ThreeKStrategyId =
  | "VERTICAL_DESK"
  | "MIDDAY_BUTTERFLY"
  | "WALL_BREAK"
  | "LONG_STRANGLE_ME"
  | "GAMMA_FLIP";

/** Ranked 1 (top core engine) -> 5 (regime-specific tactical sleeve). */
export const THREE_K_RANKED_STRATEGIES: ThreeKStrategyId[] = [
  "VERTICAL_DESK",
  "MIDDAY_BUTTERFLY",
  "WALL_BREAK",
  "LONG_STRANGLE_ME",
  "GAMMA_FLIP",
];

export const THREE_K_STRATEGY_SET = new Set<ConsolidatedStrategyId>(THREE_K_RANKED_STRATEGIES);

export interface ThreeKDeskMeta {
  id: ThreeKStrategyId;
  rank: 1 | 2 | 3 | 4 | 5;
  chronoOrder: number;
  shortLabel: string;
  fullLabel: string;
  windowCst: string;
  regimeRole: string;
  skewLabel: string;
  lockout1Y: string;
  statsSummary: string;
  href: string;
  badgeCls: string;
  rankBadgeCls: string;
  dotColor: string;
}

export const THREE_K_DESK_META: Record<ThreeKStrategyId, ThreeKDeskMeta> = {
  VERTICAL_DESK: {
    id: "VERTICAL_DESK",
    rank: 1,
    chronoOrder: 2,
    shortLabel: "Vertical Desk",
    fullLabel: "Vertical Spread Desk (V3+V4 + Bull V1)",
    windowCst: "09:30 / 13:30 CST",
    regimeRole: "All-Weather Core Engine",
    skewLabel: "Balanced",
    lockout1Y: "< 1%",
    statsSummary: "+$42,011 Nat · t=+7.22 · DD -$1,528",
    href: "/vertical-desk",
    badgeCls: "border-emerald-500/45 bg-emerald-500/15 text-emerald-300",
    rankBadgeCls: "border-amber-400/60 bg-amber-500/20 text-amber-200",
    dotColor: "#10b981",
  },
  MIDDAY_BUTTERFLY: {
    id: "MIDDAY_BUTTERFLY",
    rank: 2,
    chronoOrder: 3,
    shortLabel: "Midday Butterfly",
    fullLabel: "Midday Butterfly (Locked Pack M3+)",
    windowCst: "12:00–12:15 CST",
    regimeRole: "POS_GEX Pinning",
    skewLabel: "Positive",
    lockout1Y: "0.86%",
    statsSummary: "+$49,985 Nat · t=+7.58 · PF 4.19 · DD -$1,430",
    href: "/midday-butterfly",
    badgeCls: "border-cyan-500/45 bg-cyan-500/15 text-cyan-300",
    rankBadgeCls: "border-slate-300/50 bg-slate-300/15 text-slate-100",
    dotColor: "#22d3ee",
  },
  WALL_BREAK: {
    id: "WALL_BREAK",
    rank: 3,
    chronoOrder: 4,
    shortLabel: "Wall-Break Debit",
    fullLabel: "Wall-Break Debit (Pack S + VIX1D ≥ 12.5)",
    windowCst: "12:30–14:30 CST",
    regimeRole: "NEG_GEX Trend Counterpart",
    skewLabel: "Positive",
    lockout1Y: "1.49%",
    statsSummary: "+$31,411 Nat · t=+4.85 · DD -$1,878",
    href: "/wall-break",
    badgeCls: "border-amber-500/45 bg-amber-500/15 text-amber-300",
    rankBadgeCls: "border-orange-400/50 bg-orange-500/20 text-orange-200",
    dotColor: "#fbbf24",
  },
  LONG_STRANGLE_ME: {
    id: "LONG_STRANGLE_ME",
    rank: 4,
    chronoOrder: 5,
    shortLabel: "Strangle ME (14:45)",
    fullLabel: "Long Strangles (ME BONUS 14:45 Only)",
    windowCst: "14:45 CST (Month-End)",
    regimeRole: "Month-End Rebalance Spike",
    skewLabel: "Positive",
    lockout1Y: "0.00%",
    statsSummary: "0-Filter PF 2.68 · 0.00% Lockout",
    href: "/long-strangles",
    badgeCls: "border-purple-500/45 bg-purple-500/15 text-purple-300",
    rankBadgeCls: "border-purple-400/50 bg-purple-500/20 text-purple-200",
    dotColor: "#c084fc",
  },
  GAMMA_FLIP: {
    id: "GAMMA_FLIP",
    rank: 5,
    chronoOrder: 1,
    shortLabel: "Gamma-Flip Cross",
    fullLabel: "Gamma-Flip Cross (VIX ≥ 18, ≤50-DMA, $15 Cap)",
    windowCst: "08:55–11:00 CST",
    regimeRole: "Pullback / Bear High-Vol Sniper",
    skewLabel: "Positive",
    lockout1Y: "0.06%",
    statsSummary: "+$14,780 Nat · 88.9% WR · PF 10.31 · ≤50-DMA",
    href: "/gamma-flip",
    badgeCls: "border-violet-500/45 bg-violet-500/15 text-violet-300",
    rankBadgeCls: "border-violet-400/50 bg-violet-500/20 text-violet-200",
    dotColor: "#a78bfa",
  },
};

export const THREE_K_CHRONO_STRATEGIES: ThreeKStrategyId[] = [
  ...THREE_K_RANKED_STRATEGIES,
].sort((a, b) => THREE_K_DESK_META[a].chronoOrder - THREE_K_DESK_META[b].chronoOrder);

export function isThreeKStrategyId(id: ConsolidatedStrategyId): id is ThreeKStrategyId {
  return THREE_K_STRATEGY_SET.has(id);
}

/**
 * Strict Rank 1–5 Live Alert filter.
 * For Rank #4 (LONG_STRANGLE_ME), strictly allows BONUS 14:45 ONLY and excludes 10:30 Primary.
 */
export function isThreeKLiveAlert(item: ConsolidatedAlertItem): boolean {
  if (!isThreeKStrategyId(item.strategy_id)) return false;
  if (item.strategy_id === "LONG_STRANGLE_ME") {
    const haystack = [
      item.uid,
      item.headline,
      item.structure_label,
      item.status_detail,
      item.triggered_time_cst,
      ...(item.context_tags ?? []),
    ]
      .join(" ")
      .toUpperCase();
    if (haystack.includes("PRIMARY") || haystack.includes("10:30")) {
      return false;
    }
    return haystack.includes("BONUS") || haystack.includes("14:45");
  }
  return true;
}

/**
 * Strict Rank 1–5 Simulated/Historical Trade filter.
 * For Rank #4 (LONG_STRANGLE_ME), strictly allows BONUS_1445 ONLY and excludes PRIMARY_1030.
 */
export function isThreeKHistoricalTrade(tr: ConsolidatedHistoricalTrade): boolean {
  if (!isThreeKStrategyId(tr.strategy_id)) return false;
  if (tr.strategy_id === "LONG_STRANGLE_ME") {
    const idUp = tr.id.toUpperCase();
    if (idUp.includes("PRIMARY")) return false;
    return idUp.includes("BONUS") || tr.entry_mins_cst >= 14 * 60;
  }
  return true;
}

/** Parse dollar risk per contract from a consolidated alert's max_risk_label (e.g. "$520 / ct" -> 520). */
export function parseMaxRiskUsd(label: string | null | undefined): number {
  if (!label) return 0;
  const m = label.match(/\$\s*([\d,]+(?:\.\d+)?)/);
  if (!m) return 0;
  const val = Number(m[1].replaceAll(",", ""));
  return Number.isFinite(val) ? val : 0;
}

export function playThreeKChime(): void {
  if (typeof window === "undefined") return;
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    // Distinct 3-note ascending chime (A5 -> C#6 -> E6) for Rank 1-5 alerts only
    [880, 1108.73, 1318.51].forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, now + idx * 0.11);
      gain.gain.setValueAtTime(0.0001, now + idx * 0.11);
      gain.gain.exponentialRampToValueAtTime(0.15, now + idx * 0.11 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.11 + 0.24);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + idx * 0.11);
      osc.stop(now + idx * 0.11 + 0.26);
    });
    window.setTimeout(() => void ctx.close().catch(() => {}), 800);
  } catch {
    // Ignore WebAudio restrictions
  }
}
