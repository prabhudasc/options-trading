import type { ChallengeProfile, ChallengeProfileId } from "@/lib/challengeProfiles";
import type { ConsolidatedHistoricalTrade, ConsolidatedStrategyId } from "@/types/market";

export type PnlBasis = "NATURAL" | "LIMIT";

export interface MilestoneTierDef {
  id: string;
  amount: number;
  label: string;
  shortBadge: string;
  ruleSummary: string;
  maxConcurrent: number;
  /** Target contracts for a given desk rank (1..6) when progressive scaling is off (or base floor). */
  targetContractsForRank: (rank: number) => number;
}

export interface MilestoneUnlockState {
  tier: MilestoneTierDef;
  unlocked: boolean;
  firstUnlockedDate: string | null;
  firstUnlockedTradeIndex: number | null;
  tradingDaysToUnlock: number | null;
  equityAtFirstUnlock: number | null;
  unlockCount: number;
}

export interface MilestoneSimTrade {
  seq: number;
  trade: ConsolidatedHistoricalTrade;
  rank: number;
  tierId: string;
  tierBadge: string;
  status: "TAKEN" | "BLOCKED_CAP" | "BLOCKED_SLOTS";
  contracts: number;
  scaledRisk: number;
  scaledPnl: number;
  fixed1ctPnl: number;
  balanceBefore: number;
  balanceAfter: number;
  fixedBalanceAfter: number;
  unlockedMilestoneLabel: string | null;
  steppedDownToLabel: string | null;
}

export interface MilestoneEquityPoint {
  seq: number;
  date: string;
  scaledEquity: number;
  fixedEquity: number;
  tierBadge: string;
  unlockedLabel: string | null;
}

export interface MilestoneSimSummary {
  startBalance: number;
  endBalance: number;
  netPnl: number;
  returnPct: number;
  maxDdUsd: number;
  maxDdPct: number;
  takenCount: number;
  blockedCount: number;
  wins: number;
  winRatePct: number;
  profitFactor: number;
  fixedEndBalance: number;
  fixedNetPnl: number;
  fixedReturnPct: number;
  fixedMaxDdUsd: number;
  fixedMaxDdPct: number;
  fixedTakenCount: number;
  peakContracts: number;
  totalTradingDays: number;
  finalTierBadge: string;
}

export interface MilestonePhaseMetrics {
  tierId: string;
  tierLabel: string;
  tierShortBadge: string;
  triggerAmount: number;
  unlocked: boolean;
  firstUnlockedDate: string | null;
  tradesTaken: number;
  tradesBlocked: number;
  wins: number;
  winRatePct: number;
  netPnl: number;
  avgContracts: number;
  tradingDaysSpent: number;
  stepDownCount: number;
}

export interface MilestoneSimResult {
  tiers: MilestoneTierDef[];
  unlocks: MilestoneUnlockState[];
  phaseBreakdown: MilestonePhaseMetrics[];
  trades: MilestoneSimTrade[];
  equityCurve: MilestoneEquityPoint[];
  summary: MilestoneSimSummary;
}

export interface MilestoneSimOptions {
  profile: ChallengeProfile;
  trades: ConsolidatedHistoricalTrade[];
  startBalance: number;
  deployPct: number; // e.g. 60
  pnlBasis: PnlBasis;
  progressiveScaling: boolean;
  maxContractsCap: number;
  startDate?: string;
  endDate?: string;
}

export function getMilestoneTiers(profileId: ChallengeProfileId): MilestoneTierDef[] {
  if (profileId === "3K") {
    return [
      {
        id: "3K_START",
        amount: 3000,
        label: "$3k Start",
        shortBadge: "$3K · 1ct",
        ruleSummary: "1 ct across Rank #1–#6 · ≤ 2 concurrent pos · ≤ 60% deployed",
        maxConcurrent: 2,
        targetContractsForRank: () => 1,
      },
      {
        id: "5K_CUSHION",
        amount: 5000,
        label: "$5k Cushion",
        shortBadge: "$5K · 1ct+",
        ruleSummary: "1 ct · Lockout < 0.1% · ≤ 3 concurrent pos unlocked (60% = $3k+)",
        maxConcurrent: 3,
        targetContractsForRank: () => 1,
      },
      {
        id: "6K_SCALE",
        amount: 6000,
        label: "$6k Scale",
        shortBadge: "$6K · 2ct R1–3",
        ruleSummary: "2 ct on Rank #1–#3 (Vertical, Midday Fly, Wall-Break) · 1 ct on #4–#6",
        maxConcurrent: 3,
        targetContractsForRank: (rank) => (rank <= 3 ? 2 : 1),
      },
      {
        id: "10K_DESK",
        amount: 10000,
        label: "$10k Desk",
        shortBadge: "$10K · 2ct All",
        ruleSummary: "2 ct across all 6 audited 3K desks (plus progressive scaling if enabled)",
        maxConcurrent: 3,
        targetContractsForRank: () => 2,
      },
    ];
  }

  return [
    {
      id: "5K_START",
      amount: 5000,
      label: "$5k Start",
      shortBadge: "$5K · 1ct",
      ruleSummary: "1 ct across P1 Top-6 · ≤ 3 concurrent pos · ≤ 60% deployed",
      maxConcurrent: 3,
      targetContractsForRank: () => 1,
    },
    {
      id: "7_5K_BUFFER",
      amount: 7500,
      label: "$7.5k Buffer",
      shortBadge: "$7.5K · 1ct+",
      ruleSummary: "1 ct · Full drawdown cushion (< 0.05% lockout risk)",
      maxConcurrent: 3,
      targetContractsForRank: () => 1,
    },
    {
      id: "10K_SCALE",
      amount: 10000,
      label: "$10k Scale",
      shortBadge: "$10K · 2ct R1–3",
      ruleSummary: "2 ct on Rank #1–#3 (Midday Fly, ME Strangle, Vertical) · 1 ct on #4–#6",
      maxConcurrent: 3,
      targetContractsForRank: (rank) => (rank <= 3 ? 2 : 1),
    },
    {
      id: "15K_FULL_2CT",
      amount: 15000,
      label: "$15k Full 2ct",
      shortBadge: "$15K · 2ct All",
      ruleSummary: "2 ct across all 6 P1 desks",
      maxConcurrent: 3,
      targetContractsForRank: () => 2,
    },
    {
      id: "25K_PRO",
      amount: 25000,
      label: "$25k Pro",
      shortBadge: "$25K · 3ct+ All",
      ruleSummary: "3 ct across all 6 P1 desks (plus progressive scaling if enabled)",
      maxConcurrent: 4,
      targetContractsForRank: () => 3,
    },
  ];
}

function activeTierForEquity(tiers: MilestoneTierDef[], equity: number): MilestoneTierDef {
  let active = tiers[0];
  for (const t of tiers) {
    if (equity >= t.amount) {
      active = t;
    }
  }
  return active;
}

function computeTargetContracts(
  profileId: ChallengeProfileId,
  tier: MilestoneTierDef,
  rank: number,
  equity: number,
  progressiveScaling: boolean,
  maxContractsCap: number
): number {
  const baseCts = tier.targetContractsForRank(rank);
  if (!progressiveScaling) {
    return Math.min(maxContractsCap, baseCts);
  }
  if (profileId === "3K") {
    if (equity < 15000) return Math.min(maxContractsCap, baseCts);
    // $15k -> 3ct, $20k -> 4ct, $25k -> 5ct, +1ct per additional $5k
    const prog = 2 + Math.floor((equity - 10000) / 5000);
    return Math.min(maxContractsCap, Math.max(baseCts, prog));
  } else {
    if (equity < 25000) return Math.min(maxContractsCap, baseCts);
    // $25k -> 3ct, $35k -> 4ct, $45k -> 5ct, +1ct per additional $10k
    const prog = 3 + Math.floor((equity - 25000) / 10000);
    return Math.min(maxContractsCap, Math.max(baseCts, prog));
  }
}

export function runMilestoneSimulation(opts: MilestoneSimOptions): MilestoneSimResult {
  const {
    profile,
    trades,
    startBalance,
    deployPct,
    pnlBasis,
    progressiveScaling,
    maxContractsCap,
    startDate,
    endDate,
  } = opts;

  const tiers = getMilestoneTiers(profile.id);
  const deployFrac = Math.max(0.1, Math.min(1.0, deployPct / 100));

  const scoped = trades
    .filter((t) => {
      if (startDate && t.date < startDate) return false;
      if (endDate && t.date > endDate) return false;
      return true;
    })
    .sort(
      (a, b) =>
        a.date.localeCompare(b.date) ||
        a.entry_mins_cst - b.entry_mins_cst ||
        (profile.deskMeta[a.strategy_id]?.rank ?? 9) - (profile.deskMeta[b.strategy_id]?.rank ?? 9) ||
        a.id.localeCompare(b.id)
    );

  const unlocks: MilestoneUnlockState[] = tiers.map((tier) => ({
    tier,
    unlocked: startBalance >= tier.amount,
    firstUnlockedDate: startBalance >= tier.amount ? (scoped[0]?.date ?? null) : null,
    firstUnlockedTradeIndex: startBalance >= tier.amount ? 0 : null,
    tradingDaysToUnlock: startBalance >= tier.amount ? 0 : null,
    equityAtFirstUnlock: startBalance >= tier.amount ? startBalance : null,
    unlockCount: startBalance >= tier.amount ? 1 : 0,
  }));

  let equity = startBalance;
  let peakEq = startBalance;
  let maxDdUsd = 0;
  let maxDdPct = 0;

  let fixedEquity = startBalance;
  let fixedPeak = startBalance;
  let fixedMaxDdUsd = 0;
  let fixedMaxDdPct = 0;
  let fixedTaken = 0;

  let takenCount = 0;
  let blockedCount = 0;
  let wins = 0;
  let grossProfit = 0;
  let grossLoss = 0;
  let peakContracts = 0;

  let prevTier = activeTierForEquity(tiers, equity);
  const seenDays = new Set<string>();

  const phaseAcc = new Map<
    string,
    {
      tradesTaken: number;
      tradesBlocked: number;
      wins: number;
      netPnl: number;
      totalContracts: number;
      daysSet: Set<string>;
      stepDownCount: number;
    }
  >();
  for (const t of tiers) {
    phaseAcc.set(t.id, {
      tradesTaken: 0,
      tradesBlocked: 0,
      wins: 0,
      netPnl: 0,
      totalContracts: 0,
      daysSet: new Set<string>(),
      stepDownCount: 0,
    });
  }

  const outTrades: MilestoneSimTrade[] = [];
  const equityCurve: MilestoneEquityPoint[] = [];

  if (scoped.length > 0) {
    equityCurve.push({
      seq: 0,
      date: scoped[0].date,
      scaledEquity: Math.round(startBalance * 100) / 100,
      fixedEquity: Math.round(startBalance * 100) / 100,
      tierBadge: prevTier.shortBadge,
      unlockedLabel: null,
    });
  }

  // Group by date so intraday open positions settle cleanly at exit_mins_cst
  const byDay = new Map<string, ConsolidatedHistoricalTrade[]>();
  for (const t of scoped) {
    const arr = byDay.get(t.date);
    if (arr) arr.push(t);
    else byDay.set(t.date, [t]);
  }

  let seq = 0;
  const sortedDates = Array.from(byDay.keys()).sort();

  for (const d of sortedDates) {
    seenDays.add(d);
    const dayTrades = byDay.get(d)!;

    interface OpenScaledPos {
      exitMins: number;
      risk: number;
      pnl: number;
      tradeSeqIdx: number;
    }
    interface OpenFixedPos {
      exitMins: number;
      risk: number;
      pnl: number;
    }
    let openScaled: OpenScaledPos[] = [];
    let openFixed: OpenFixedPos[] = [];

    const settleScaled = (pos: OpenScaledPos) => {
      equity += pos.pnl;
      if (equity > peakEq) peakEq = equity;
      const ddUsd = equity - peakEq;
      const ddPct = peakEq > 0 ? (ddUsd / peakEq) * 100 : 0;
      if (ddUsd < maxDdUsd) maxDdUsd = ddUsd;
      if (ddPct < maxDdPct) maxDdPct = ddPct;

      const row = outTrades[pos.tradeSeqIdx];
      if (row) {
        row.balanceAfter = Math.round(equity * 100) / 100;
      }

      const nextTier = activeTierForEquity(tiers, equity);
      let unlockedLabel: string | null = null;
      let steppedDownLabel: string | null = null;

      if (nextTier.amount > prevTier.amount) {
        unlockedLabel = nextTier.label;
        const uState = unlocks.find((u) => u.tier.id === nextTier.id);
        if (uState) {
          uState.unlockCount += 1;
          if (!uState.unlocked) {
            uState.unlocked = true;
            uState.firstUnlockedDate = d;
            uState.firstUnlockedTradeIndex = row ? row.seq : seq;
            uState.tradingDaysToUnlock = seenDays.size;
            uState.equityAtFirstUnlock = Math.round(equity * 100) / 100;
          }
        }
        // Also mark any intermediate skipped tiers if a big winner jumped two tiers at once
        for (const u of unlocks) {
          if (!u.unlocked && equity >= u.tier.amount) {
            u.unlocked = true;
            u.firstUnlockedDate = d;
            u.firstUnlockedTradeIndex = row ? row.seq : seq;
            u.tradingDaysToUnlock = seenDays.size;
            u.equityAtFirstUnlock = Math.round(equity * 100) / 100;
            u.unlockCount = Math.max(1, u.unlockCount);
          }
        }
      } else if (nextTier.amount < prevTier.amount) {
        steppedDownLabel = nextTier.label;
        const pAcc = phaseAcc.get(prevTier.id);
        if (pAcc) pAcc.stepDownCount += 1;
      }
      prevTier = nextTier;

      if (row) {
        row.unlockedMilestoneLabel = unlockedLabel;
        row.steppedDownToLabel = steppedDownLabel;
        row.fixedBalanceAfter = Math.round(fixedEquity * 100) / 100;
      }

      equityCurve.push({
        seq: row ? row.seq : seq,
        date: d,
        scaledEquity: Math.round(equity * 100) / 100,
        fixedEquity: Math.round(fixedEquity * 100) / 100,
        tierBadge: nextTier.shortBadge,
        unlockedLabel,
      });
    };

    const settleFixed = (pos: OpenFixedPos) => {
      fixedEquity += pos.pnl;
      if (fixedEquity > fixedPeak) fixedPeak = fixedEquity;
      const ddUsd = fixedEquity - fixedPeak;
      const ddPct = fixedPeak > 0 ? (ddUsd / fixedPeak) * 100 : 0;
      if (ddUsd < fixedMaxDdUsd) fixedMaxDdUsd = ddUsd;
      if (ddPct < fixedMaxDdPct) fixedMaxDdPct = ddPct;
    };

    for (const t of dayTrades) {
      // Settle any positions exiting at or before t.entry_mins_cst in chronological exitMins order
      const dueFixed: OpenFixedPos[] = [];
      const stillFixed: OpenFixedPos[] = [];
      for (const fp of openFixed) {
        if (fp.exitMins <= t.entry_mins_cst) dueFixed.push(fp);
        else stillFixed.push(fp);
      }
      openFixed = stillFixed;

      const dueScaled: OpenScaledPos[] = [];
      const stillScaled: OpenScaledPos[] = [];
      for (const sp of openScaled) {
        if (sp.exitMins <= t.entry_mins_cst) dueScaled.push(sp);
        else stillScaled.push(sp);
      }
      openScaled = stillScaled;

      dueFixed.sort((a, b) => a.exitMins - b.exitMins);
      dueScaled.sort((a, b) => a.exitMins - b.exitMins);
      let fi = 0;
      let si = 0;
      while (fi < dueFixed.length || si < dueScaled.length) {
        if (fi < dueFixed.length && (si >= dueScaled.length || dueFixed[fi].exitMins <= dueScaled[si].exitMins)) {
          settleFixed(dueFixed[fi++]);
        } else {
          settleScaled(dueScaled[si++]);
        }
      }

      const rawUnitPnl = pnlBasis === "NATURAL" ? t.natural_pnl : t.limit_pnl;
      const unitPnl = Number.isFinite(rawUnitPnl) ? rawUnitPnl : 0;
      const unitRisk = Number.isFinite(t.max_risk_contract) ? Math.max(1, t.max_risk_contract) : 1;
      const rank = profile.deskMeta[t.strategy_id as ConsolidatedStrategyId]?.rank ?? 6;

      // Fixed 1-ct baseline concurrency check
      const fixedOpenRisk = openFixed.reduce((s, x) => s + x.risk, 0);
      const fixedBudget = Math.max(0, fixedEquity * deployFrac - fixedOpenRisk);
      const fixedMaxSlots = profile.maxConcurrent;
      if (openFixed.length < fixedMaxSlots && unitRisk <= fixedBudget + 1e-6) {
        fixedTaken += 1;
        openFixed.push({
          exitMins: Math.max(t.entry_mins_cst + 1, t.exit_mins_cst),
          risk: unitRisk,
          pnl: unitPnl,
        });
      }

      // Milestone-scaled decision using current dynamic tier
      const curTier = activeTierForEquity(tiers, equity);
      const openRisk = openScaled.reduce((s, x) => s + x.risk, 0);
      const availBudget = Math.max(0, equity * deployFrac - openRisk);
      const targetCts = computeTargetContracts(
        profile.id,
        curTier,
        rank,
        equity,
        progressiveScaling,
        maxContractsCap
      );
      const affordableCts = Math.floor(availBudget / unitRisk);
      const chosenCts = Math.min(targetCts, affordableCts);

      seq += 1;
      const idx = outTrades.length;
      const curPhase = phaseAcc.get(curTier.id);
      if (curPhase) curPhase.daysSet.add(d);

      if (openScaled.length >= curTier.maxConcurrent) {
        blockedCount += 1;
        if (curPhase) curPhase.tradesBlocked += 1;
        outTrades.push({
          seq,
          trade: t,
          rank,
          tierId: curTier.id,
          tierBadge: curTier.shortBadge,
          status: "BLOCKED_SLOTS",
          contracts: 0,
          scaledRisk: 0,
          scaledPnl: 0,
          fixed1ctPnl: unitPnl,
          balanceBefore: Math.round(equity * 100) / 100,
          balanceAfter: Math.round(equity * 100) / 100,
          fixedBalanceAfter: Math.round(fixedEquity * 100) / 100,
          unlockedMilestoneLabel: null,
          steppedDownToLabel: null,
        });
        continue;
      }

      if (!Number.isFinite(chosenCts) || chosenCts < 1) {
        blockedCount += 1;
        if (curPhase) curPhase.tradesBlocked += 1;
        outTrades.push({
          seq,
          trade: t,
          rank,
          tierId: curTier.id,
          tierBadge: curTier.shortBadge,
          status: "BLOCKED_CAP",
          contracts: 0,
          scaledRisk: 0,
          scaledPnl: 0,
          fixed1ctPnl: unitPnl,
          balanceBefore: Math.round(equity * 100) / 100,
          balanceAfter: Math.round(equity * 100) / 100,
          fixedBalanceAfter: Math.round(fixedEquity * 100) / 100,
          unlockedMilestoneLabel: null,
          steppedDownToLabel: null,
        });
        continue;
      }

      const scaledRisk = Math.round(unitRisk * chosenCts * 100) / 100;
      const scaledPnl = Math.round(unitPnl * chosenCts * 100) / 100;
      const topTierPrefix = profile.id === "3K" ? "$10K+" : "$25K+";
      const dynamicTierBadge =
        progressiveScaling && chosenCts > curTier.targetContractsForRank(rank)
          ? `${topTierPrefix} · ${chosenCts}ct`
          : curTier.shortBadge;
      takenCount += 1;
      if (curPhase) {
        curPhase.tradesTaken += 1;
        curPhase.totalContracts += chosenCts;
        curPhase.netPnl += scaledPnl;
        if (scaledPnl > 0) curPhase.wins += 1;
      }
      if (chosenCts > peakContracts) peakContracts = chosenCts;
      if (scaledPnl > 0) {
        wins += 1;
        grossProfit += scaledPnl;
      } else {
        grossLoss += Math.abs(scaledPnl);
      }

      outTrades.push({
        seq,
        trade: t,
        rank,
        tierId: curTier.id,
        tierBadge: dynamicTierBadge,
        status: "TAKEN",
        contracts: chosenCts,
        scaledRisk,
        scaledPnl,
        fixed1ctPnl: unitPnl,
        balanceBefore: Math.round(equity * 100) / 100,
        balanceAfter: Math.round((equity + scaledPnl) * 100) / 100,
        fixedBalanceAfter: Math.round(fixedEquity * 100) / 100,
        unlockedMilestoneLabel: null,
        steppedDownToLabel: null,
      });

      openScaled.push({
        exitMins: Math.max(t.entry_mins_cst + 1, t.exit_mins_cst),
        risk: scaledRisk,
        pnl: scaledPnl,
        tradeSeqIdx: idx,
      });
    }

    // Settle all EOD positions chronologically (interleaving fixed & scaled by exitMins)
    openFixed.sort((a, b) => a.exitMins - b.exitMins);
    openScaled.sort((a, b) => a.exitMins - b.exitMins);
    let eFi = 0;
    let eSi = 0;
    while (eFi < openFixed.length || eSi < openScaled.length) {
      if (eFi < openFixed.length && (eSi >= openScaled.length || openFixed[eFi].exitMins <= openScaled[eSi].exitMins)) {
        settleFixed(openFixed[eFi++]);
      } else {
        settleScaled(openScaled[eSi++]);
      }
    }
  }

  const netPnl = equity - startBalance;
  const fixedNetPnl = fixedEquity - startBalance;

  const phaseBreakdown: MilestonePhaseMetrics[] = tiers.map((tier) => {
    const acc = phaseAcc.get(tier.id)!;
    const u = unlocks.find((x) => x.tier.id === tier.id);
    return {
      tierId: tier.id,
      tierLabel: tier.label,
      tierShortBadge: tier.shortBadge,
      triggerAmount: tier.amount,
      unlocked: u?.unlocked ?? false,
      firstUnlockedDate: u?.firstUnlockedDate ?? null,
      tradesTaken: acc.tradesTaken,
      tradesBlocked: acc.tradesBlocked,
      wins: acc.wins,
      winRatePct:
        acc.tradesTaken > 0 ? Math.round((acc.wins / acc.tradesTaken) * 1000) / 10 : 0,
      netPnl: Math.round(acc.netPnl * 100) / 100,
      avgContracts:
        acc.tradesTaken > 0 ? Math.round((acc.totalContracts / acc.tradesTaken) * 100) / 100 : 0,
      tradingDaysSpent: acc.daysSet.size,
      stepDownCount: acc.stepDownCount,
    };
  });

  return {
    tiers,
    unlocks,
    phaseBreakdown,
    trades: outTrades,
    equityCurve,
    summary: {
      startBalance,
      endBalance: Math.round(equity * 100) / 100,
      netPnl: Math.round(netPnl * 100) / 100,
      returnPct: startBalance > 0 ? Math.round((netPnl / startBalance) * 1000) / 10 : 0,
      maxDdUsd: Math.round(maxDdUsd * 100) / 100,
      maxDdPct: Math.round(maxDdPct * 10) / 10,
      takenCount,
      blockedCount,
      wins,
      winRatePct: takenCount > 0 ? Math.round((wins / takenCount) * 1000) / 10 : 0,
      profitFactor: grossLoss > 0 ? Math.round((grossProfit / grossLoss) * 100) / 100 : grossProfit > 0 ? 99.9 : 0,
      fixedEndBalance: Math.round(fixedEquity * 100) / 100,
      fixedNetPnl: Math.round(fixedNetPnl * 100) / 100,
      fixedReturnPct: startBalance > 0 ? Math.round((fixedNetPnl / startBalance) * 1000) / 10 : 0,
      fixedMaxDdUsd: Math.round(fixedMaxDdUsd * 100) / 100,
      fixedMaxDdPct: Math.round(fixedMaxDdPct * 10) / 10,
      fixedTakenCount: fixedTaken,
      peakContracts,
      totalTradingDays: seenDays.size,
      finalTierBadge: (() => {
        const endTier = activeTierForEquity(tiers, equity);
        const endCts = computeTargetContracts(
          profile.id,
          endTier,
          1,
          equity,
          progressiveScaling,
          maxContractsCap
        );
        if (progressiveScaling && endCts > endTier.targetContractsForRank(1)) {
          return `${profile.id === "3K" ? "$10K+" : "$25K+"} · ${endCts}ct`;
        }
        return endTier.shortBadge;
      })(),
    },
  };
}
