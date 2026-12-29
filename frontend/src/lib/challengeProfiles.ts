import type {
  ConsolidatedAlertItem,
  ConsolidatedHistoricalTrade,
  ConsolidatedStrategyId,
} from "@/types/market";

export type ChallengeProfileId = "3K" | "5K";

export interface ChallengeDeskMeta {
  id: ConsolidatedStrategyId;
  rank: 1 | 2 | 3 | 4 | 5 | 6;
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

export interface ChallengeMilestone {
  amount: number;
  label: string;
  unlock: string;
}

export interface ChallengeProfile {
  id: ChallengeProfileId;
  name: string;
  shortTag: string;
  capitalShort: string;
  startingCapital: number;
  maxDeployedUsd: number;
  maxDeployedPct: number;
  maxConcurrent: number;
  rankedStrategies: ConsolidatedStrategyId[];
  chronoStrategies: ConsolidatedStrategyId[];
  deskMeta: Record<string, ChallengeDeskMeta>;
  milestones: ChallengeMilestone[];
  storageKeys: {
    balance: string;
    chime: string;
    push: string;
    maxConcurrent: string;
    maxDeployed: string;
  };
  routes: {
    live: string;
    simulated: string;
    historical: string;
  };
  mailConfigKey: "three_k_alerts_mail" | "five_k_alerts_mail";
  mailScopeValue: "THREE_K_CHALLENGE" | "FIVE_K_CHALLENGE";
  mailLabel: string;
  subtitleLive: string;
  subtitleSimulated: string;
  subtitleHistorical: string;
  lockedBadgeLabel: string;
  csvPrefix: string;
  accentTone: "amber" | "emerald";
}

const THREE_K_META: Record<string, ChallengeDeskMeta> = {
  VERTICAL_DESK: {
    id: "VERTICAL_DESK",
    rank: 1,
    chronoOrder: 2,
    shortLabel: "Vertical Desk",
    fullLabel: "Vertical Spread Desk (V3+V4 · 13:30 CST)",
    windowCst: "13:30 CST",
    regimeRole: "All-Weather Core Engine",
    skewLabel: "Balanced",
    lockout1Y: "< 1%",
    statsSummary: "+$41,800 Nat · t=+7.22 · DD -$1,528",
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
    statsSummary: "+$49,445 Nat · t=+7.58 · PF 4.05 · DD -$1,430",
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
  LAST_30_MINS: {
    id: "LAST_30_MINS",
    rank: 4,
    chronoOrder: 5,
    shortLabel: "Last 30 Mins",
    fullLabel: "Last 30 Mins (Pack H-Clean A · 10-Wide)",
    windowCst: "14:30–14:32 CST",
    regimeRole: "Closing-Bell Non-ME Credit",
    skewLabel: "High-WR Credit",
    lockout1Y: "0.30%",
    statsSummary: "+$24,470 Nat · t=+6.49 · DD -$1,106",
    href: "/last-30-mins",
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
  LONG_STRANGLE_ME: {
    id: "LONG_STRANGLE_ME",
    rank: 6,
    chronoOrder: 6,
    shortLabel: "Strangles ME (14:45)",
    fullLabel: "Month-End Strangle (14:45 CST Bonus Tranche Only)",
    windowCst: "14:45 CST (ME)",
    regimeRole: "Month-End Convexity Bonus",
    skewLabel: "Positive",
    lockout1Y: "0.00%",
    statsSummary: "+$16,670 Nat · 83.3% WR · PF 26.87 · DD -$285",
    href: "/long-strangles",
    badgeCls: "border-fuchsia-500/45 bg-fuchsia-500/15 text-fuchsia-300",
    rankBadgeCls: "border-fuchsia-400/50 bg-fuchsia-500/20 text-fuchsia-200",
    dotColor: "#e879f9",
  },
};

const FIVE_K_META: Record<string, ChallengeDeskMeta> = {
  MIDDAY_BUTTERFLY: {
    id: "MIDDAY_BUTTERFLY",
    rank: 1,
    chronoOrder: 3,
    shortLabel: "Midday Butterfly",
    fullLabel: "Midday Butterfly (Locked Pack M3+)",
    windowCst: "12:00–12:15 CST",
    regimeRole: "POS_GEX Pinning Anchor",
    skewLabel: "Positive",
    lockout1Y: "0.00%",
    statsSummary: "+$49,445 Nat · PF 4.05 · DD -$1,430",
    href: "/midday-butterfly",
    badgeCls: "border-cyan-500/45 bg-cyan-500/15 text-cyan-300",
    rankBadgeCls: "border-emerald-400/60 bg-emerald-500/20 text-emerald-200",
    dotColor: "#22d3ee",
  },
  LONG_STRANGLE_ME: {
    id: "LONG_STRANGLE_ME",
    rank: 2,
    chronoOrder: 2,
    shortLabel: "Strangles ME (Full)",
    fullLabel: "Long Strangles ME (10:30 Primary + 14:45 Bonus)",
    windowCst: "10:30 & 14:45 CST (ME)",
    regimeRole: "Month-End Convexity Engine",
    skewLabel: "Positive",
    lockout1Y: "0.20%",
    statsSummary: "+$49,130 Nat · PF 5.88 · 5/5 Yrs Green",
    href: "/long-strangles",
    badgeCls: "border-fuchsia-500/45 bg-fuchsia-500/15 text-fuchsia-300",
    rankBadgeCls: "border-slate-300/50 bg-slate-300/15 text-slate-100",
    dotColor: "#e879f9",
  },
  VERTICAL_DESK: {
    id: "VERTICAL_DESK",
    rank: 3,
    chronoOrder: 1,
    shortLabel: "Vertical Desk",
    fullLabel: "Vertical Spread Desk (V3+V4 · 13:30 CST)",
    windowCst: "13:30 CST",
    regimeRole: "All-Weather Core Compounder",
    skewLabel: "Balanced",
    lockout1Y: "0.00%",
    statsSummary: "+$41,800 Nat · PF 2.52 · DD -$1,528",
    href: "/vertical-desk",
    badgeCls: "border-emerald-500/45 bg-emerald-500/15 text-emerald-300",
    rankBadgeCls: "border-teal-400/50 bg-teal-500/20 text-teal-200",
    dotColor: "#10b981",
  },
  WALL_BREAK: {
    id: "WALL_BREAK",
    rank: 4,
    chronoOrder: 4,
    shortLabel: "Wall-Break Debit",
    fullLabel: "Wall-Break Debit (Pack S + VIX1D ≥ 12.5)",
    windowCst: "12:30–14:30 CST",
    regimeRole: "NEG_GEX Breakdown Hedge",
    skewLabel: "Positive",
    lockout1Y: "0.20%",
    statsSummary: "+$31,411 Nat · PF 2.82 · DD -$1,878",
    href: "/wall-break",
    badgeCls: "border-amber-500/45 bg-amber-500/15 text-amber-300",
    rankBadgeCls: "border-amber-400/50 bg-amber-500/20 text-amber-200",
    dotColor: "#fbbf24",
  },
  LAST_30_MINS: {
    id: "LAST_30_MINS",
    rank: 5,
    chronoOrder: 5,
    shortLabel: "Last 30 Mins",
    fullLabel: "Last 30 Mins (Pack H-Clean A · Non-ME)",
    windowCst: "14:30–14:32 CST",
    regimeRole: "Closing-Bell Non-ME Credit",
    skewLabel: "High-WR Credit",
    lockout1Y: "0.00%",
    statsSummary: "+$24,470 Nat · t=+6.49 · DD -$1,106",
    href: "/last-30-mins",
    badgeCls: "border-purple-500/45 bg-purple-500/15 text-purple-300",
    rankBadgeCls: "border-purple-400/50 bg-purple-500/20 text-purple-200",
    dotColor: "#c084fc",
  },
  MID_MORNING_GEX: {
    id: "MID_MORNING_GEX",
    rank: 6,
    chronoOrder: 1,
    shortLabel: "Mid-Morning GEX",
    fullLabel: "Mid-Morning GEX (10:00 BCS + 10:30 Euro-Close BPS)",
    windowCst: "10:00 & 10:30 CST",
    regimeRole: "Morning Pos-GEX & VIX-Crush Credit",
    skewLabel: "High-WR Credit",
    lockout1Y: "0.00%",
    statsSummary: "+$17,043 Nat · 89.6% WR · 5/5 Green Yrs",
    href: "/mid-morning-gex",
    badgeCls: "border-sky-500/45 bg-sky-500/15 text-sky-300",
    rankBadgeCls: "border-sky-400/50 bg-sky-500/20 text-sky-200",
    dotColor: "#38bdf8",
  },
};

const THREE_K_RANKED: ConsolidatedStrategyId[] = [
  "VERTICAL_DESK",
  "MIDDAY_BUTTERFLY",
  "WALL_BREAK",
  "LAST_30_MINS",
  "GAMMA_FLIP",
  "LONG_STRANGLE_ME",
];

const FIVE_K_RANKED: ConsolidatedStrategyId[] = [
  "MIDDAY_BUTTERFLY",
  "LONG_STRANGLE_ME",
  "VERTICAL_DESK",
  "WALL_BREAK",
  "LAST_30_MINS",
  "MID_MORNING_GEX",
];

export const CHALLENGE_PROFILES: Record<ChallengeProfileId, ChallengeProfile> = {
  "3K": {
    id: "3K",
    name: "3K Challenge",
    shortTag: "3K",
    capitalShort: "$3k",
    startingCapital: 3000,
    maxDeployedUsd: 1800,
    maxDeployedPct: 60,
    maxConcurrent: 2,
    rankedStrategies: THREE_K_RANKED,
    chronoStrategies: [...THREE_K_RANKED].sort(
      (a, b) => THREE_K_META[a].chronoOrder - THREE_K_META[b].chronoOrder
    ),
    deskMeta: THREE_K_META,
    milestones: [
      { amount: 3000, label: "$3k Start", unlock: "1 ct · Rank 1–5 Only" },
      { amount: 5000, label: "$5k Cushion", unlock: "Lockout risk < 0.1%" },
      { amount: 6000, label: "$6k Scale", unlock: "2-ct scaling unlocked on Rank #1–#3" },
      { amount: 10000, label: "$10k Desk", unlock: "2-ct across all 5 + Non-ME Strangle" },
    ],
    storageKeys: {
      balance: "zero_dte_3k_challenge_balance_v1",
      chime: "zero_dte_3k_challenge_chime_v1",
      push: "zero_dte_3k_challenge_push_v1",
      maxConcurrent: "zero_dte_3k_max_concurrent_v1",
      maxDeployed: "zero_dte_3k_max_deployed_usd_v1",
    },
    routes: {
      live: "/3k-challenge",
      simulated: "/simulated-3k-challenge",
      historical: "/historical-3k-challenge",
    },
    mailConfigKey: "three_k_alerts_mail",
    mailScopeValue: "THREE_K_CHALLENGE",
    mailLabel: "3K Challenge Only",
    subtitleLive:
      "Live command cockpit strictly scoped to your 6 audited $3,000 desks (Vertical V3/V4, Midday Butterfly, Wall-Break, Last 30 Mins, Gamma-Flip, ME Strangle 14:45 Bonus).",
    subtitleSimulated:
      "Minute-by-minute chronological replay of your 6 audited $3,000 desks (Vertical V3/V4, Midday Butterfly, Wall-Break Debit, Last 30 Mins, Gamma-Flip Cross, ME Strangle 14:45 Bonus).",
    subtitleHistorical:
      "Strictly aggregates your 6 audited $3,000 desks (Vertical V3/V4, Midday Butterfly, Wall-Break Debit, Last 30 Mins Pack H-Clean A, Gamma-Flip Cross, ME Strangle 14:45 Bonus). All headline KPIs emphasize Natural/Worst-Case fills.",
    lockedBadgeLabel: "Top 6 Locked (1:1 Live · V1 OFF + ME 14:45)",
    csvPrefix: "3k_challenge_historical",
    accentTone: "amber",
  },
  "5K": {
    id: "5K",
    name: "5K Challenge",
    shortTag: "5K",
    capitalShort: "$5k",
    startingCapital: 5000,
    maxDeployedUsd: 3000,
    maxDeployedPct: 60,
    maxConcurrent: 3,
    rankedStrategies: FIVE_K_RANKED,
    chronoStrategies: [...FIVE_K_RANKED].sort(
      (a, b) => FIVE_K_META[a].chronoOrder - FIVE_K_META[b].chronoOrder
    ),
    deskMeta: FIVE_K_META,
    milestones: [
      { amount: 5000, label: "$5k Start", unlock: "1 ct · P1 Top 5 Compounder (≤$3k / 3 pos)" },
      { amount: 7500, label: "$7.5k Buffer", unlock: "Full DD cushion locked (< 0.05% lockout)" },
      { amount: 10000, label: "$10k Scale", unlock: "2-ct scaling unlocked on Rank #1–#3" },
      { amount: 15000, label: "$15k Full 2ct", unlock: "2-ct across all 5 P1 desks" },
      { amount: 25000, label: "$25k Convex", unlock: "Unlocks 1-ct SPX 1DTE Convex Calls V3" },
    ],
    storageKeys: {
      balance: "zero_dte_5k_challenge_balance_v1",
      chime: "zero_dte_5k_challenge_chime_v1",
      push: "zero_dte_5k_challenge_push_v1",
      maxConcurrent: "zero_dte_5k_max_concurrent_v1",
      maxDeployed: "zero_dte_5k_max_deployed_usd_v1",
    },
    routes: {
      live: "/5k-challenge",
      simulated: "/simulated-5k-challenge",
      historical: "/historical-5k-challenge",
    },
    mailConfigKey: "five_k_alerts_mail",
    mailScopeValue: "FIVE_K_CHALLENGE",
    mailLabel: "5K Challenge Only",
    subtitleLive:
      "Live command cockpit strictly scoped to your P1 Top-6 SPX Compounder ($5,000 base · Midday Butterfly, Long Strangles ME Full, Vertical V3/V4, Wall-Break, Last 30 Mins, Mid-Morning GEX).",
    subtitleSimulated:
      "Minute-by-minute chronological replay of your 6 audited $5,000 P1 desks (Midday Butterfly, Long Strangles ME Full, Vertical V3/V4, Wall-Break Debit, Last 30 Mins, Mid-Morning GEX).",
    subtitleHistorical:
      "Strictly aggregates your 6 audited $5,000 P1 desks (Midday Butterfly, Long Strangles ME Full, Vertical V3/V4, Wall-Break Debit, Last 30 Mins, Mid-Morning GEX · 82.9% WR).",
    lockedBadgeLabel: "5K P1 Top 6 Locked (V1 OFF + Mid-AM GEX)",
    csvPrefix: "5k_challenge_historical",
    accentTone: "emerald",
  },
};

export function isProfileStrategy(
  profile: ChallengeProfile,
  id: ConsolidatedStrategyId
): boolean {
  return Boolean(profile.deskMeta[id]);
}

export function isVerticalV1Alert(item: ConsolidatedAlertItem): boolean {
  if (item.strategy_id !== "VERTICAL_DESK") return false;
  const uid = (item.uid || "").toUpperCase();
  const headline = (item.headline || "").toUpperCase();
  const structure = (item.structure_label || "").toUpperCase();
  return (
    uid.includes("V1_") ||
    headline.startsWith("V1 ") ||
    headline.includes("V1 ·") ||
    headline.includes("09:30 BULL CALL DEBIT") ||
    structure.includes("V1")
  );
}

export function isVerticalV1Trade(tr: ConsolidatedHistoricalTrade): boolean {
  if (tr.strategy_id !== "VERTICAL_DESK") return false;
  const id = (tr.id || "").toUpperCase();
  const note = (tr.detail_note || "").toUpperCase();
  return id.includes("V1_") || note.startsWith("V1 ") || note.includes("V1 ·");
}

export function isLongStranglePrimary1030Alert(item: ConsolidatedAlertItem): boolean {
  if (item.strategy_id !== "LONG_STRANGLE_ME") return false;
  const uid = (item.uid || "").toUpperCase();
  const headline = (item.headline || "").toUpperCase();
  const structure = (item.structure_label || "").toUpperCase();
  const timeCst = (item.triggered_time_cst || "").trim();
  if (uid.includes("BONUS") || uid.includes("1445") || structure.includes("14:45")) return false;
  return (
    uid.includes("PRIMARY") ||
    uid.includes("1030") ||
    headline.includes("10:30") ||
    structure.includes("10:30") ||
    timeCst.startsWith("10:")
  );
}

export function isLongStranglePrimary1030Trade(tr: ConsolidatedHistoricalTrade): boolean {
  if (tr.strategy_id !== "LONG_STRANGLE_ME") return false;
  const id = (tr.id || "").toUpperCase();
  const note = (tr.detail_note || "").toUpperCase();
  if (id.includes("BONUS") || id.includes("1445") || note.includes("14:45")) return false;
  return id.includes("PRIMARY") || id.includes("1030") || tr.entry_mins_cst < 13 * 60;
}

export function isProfileLiveAlert(
  profile: ChallengeProfile,
  item: ConsolidatedAlertItem
): boolean {
  if (!isProfileStrategy(profile, item.strategy_id)) return false;
  if (isVerticalV1Alert(item)) return false;
  if (profile.id === "3K" && isLongStranglePrimary1030Alert(item)) return false;
  return true;
}

export function isProfileHistoricalTrade(
  profile: ChallengeProfile,
  tr: ConsolidatedHistoricalTrade
): boolean {
  if (!isProfileStrategy(profile, tr.strategy_id)) return false;
  if (isVerticalV1Trade(tr)) return false;
  if (profile.id === "3K" && isLongStranglePrimary1030Trade(tr)) return false;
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

export function playChallengeChime(): void {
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
