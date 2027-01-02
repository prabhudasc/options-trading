import type {
  ConsolidatedHistoricalTrade,
  ConsolidatedStrategyId,
  Last30mEquityPoint,
  Last30mPeriodPnl,
} from "@/types/market";
import type { ChallengeProfileId } from "@/lib/challengeProfiles";

export type AlpacaInstrument = "SPXW" | "XSP";

export type AlpacaBlockCode =
  | "BLOCKED_DESK_DISABLED"
  | "BLOCKED_MAX_RISK_PER_TRADE"
  | "BLOCKED_WIDE_SPREAD"
  | "BLOCKED_DAILY_LOSS_BREAKER"
  | "BLOCKED_MAX_CONCURRENT"
  | "BLOCKED_MAX_DEPLOYED_CAPITAL";

export interface AlpacaDeskOverride {
  qty?: number;
  instrument_override?: AlpacaInstrument | null;
}

export interface AlpacaGuardrailsParams {
  starting_capital_usd: number;
  max_deployed_pct: number;
  max_risk_per_trade_usd: number;
  max_daily_loss_usd: number;
  max_concurrent_positions: number;
  max_spread_pct: number;
  max_slippage_pct_of_spread: number;
  walk_step_seconds: number;
  walk_ttl_seconds: number;
  urgent_exit_max_retries: number;
  resting_tp_enabled: boolean;
  default_instrument: AlpacaInstrument;
  default_qty: number;
  enabled_desks: string[];
  desk_overrides: Record<string, AlpacaDeskOverride>;
}

export interface AlpacaEvaluatedTrade extends ConsolidatedHistoricalTrade {
  execution_status: "EXECUTED" | "BLOCKED";
  block_code: AlpacaBlockCode | null;
  block_detail: string | null;
  applied_instrument: AlpacaInstrument;
  applied_qty: number;
  scaled_risk_usd: number;
  scaled_limit_pnl: number;
  scaled_natural_pnl: number;
  alpaca_pnl: number;
  implied_spread_pct: number;
  equity_at_entry: number;
  deployed_risk_at_entry: number;
  deployed_cap_at_entry: number;
  monthly_balance_alpaca: number;
  cumulative_balance_alpaca: number;
  is_month_first_trade: boolean;
}

export interface GuardrailFunnelRow {
  code: AlpacaBlockCode;
  label: string;
  blocked_count: number;
  blocked_wins: number;
  blocked_losses: number;
  /** Sum of PnL of blocked trades (negative means guardrail saved you money; positive means missed profit). */
  blocked_net_pnl: number;
}

export interface ReplaySummaryMetrics {
  trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  breakeven_wr_pct: number;
  total_pnl: number;
  total_limit_pnl: number;
  total_natural_pnl: number;
  expectancy: number;
  profit_factor: number;
  max_drawdown: number;
  peak_concurrent_risk: number;
  peak_concurrent_pos: number;
  final_equity: number;
  final_roi_pct: number;
  worst_loss: number;
}

export interface AlpacaStrategyAttributionRow {
  strategy_id: ConsolidatedStrategyId;
  executed: number;
  blocked: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  alpaca_pnl: number;
  limit_pnl: number;
  natural_pnl: number;
  pf: number;
  max_dd: number;
  avg_risk: number;
  share_pct: number;
}

export interface AlpacaGuardrailReplayResult {
  allEvaluated: AlpacaEvaluatedTrade[];
  executedTrades: AlpacaEvaluatedTrade[];
  blockedTrades: AlpacaEvaluatedTrade[];
  funnel: GuardrailFunnelRow[];
  guardrailed: ReplaySummaryMetrics;
  unconstrained: ReplaySummaryMetrics;
  equityCurve: Last30mEquityPoint[];
  monthlyPnl: Last30mPeriodPnl[];
  yearlyPnl: Last30mPeriodPnl[];
  attribution: AlpacaStrategyAttributionRow[];
}

export const BLOCK_CODE_LABELS: Record<AlpacaBlockCode, string> = {
  BLOCKED_DESK_DISABLED: "Desk Disabled in Routing Matrix",
  BLOCKED_MAX_RISK_PER_TRADE: "Per-Trade Risk Cap",
  BLOCKED_WIDE_SPREAD: "Wide Spread Sanity Cap",
  BLOCKED_DAILY_LOSS_BREAKER: "Daily Loss Circuit Breaker",
  BLOCKED_MAX_CONCURRENT: "Max Concurrent Positions",
  BLOCKED_MAX_DEPLOYED_CAPITAL: "Challenge Ledger Deployed % Cap",
};

export function defaultGuardrailsForProfile(profileId: ChallengeProfileId): AlpacaGuardrailsParams {
  if (profileId === "3K") {
    return {
      starting_capital_usd: 3000,
      max_deployed_pct: 60,
      max_risk_per_trade_usd: 1550,
      max_daily_loss_usd: 750,
      max_concurrent_positions: 2,
      max_spread_pct: 35,
      max_slippage_pct_of_spread: 100,
      walk_step_seconds: 4,
      walk_ttl_seconds: 20,
      urgent_exit_max_retries: 3,
      resting_tp_enabled: true,
      default_instrument: "SPXW",
      default_qty: 1,
      enabled_desks: [
        "VERTICAL_DESK",
        "MIDDAY_BUTTERFLY",
        "WALL_BREAK",
        "LAST_30_MINS",
        "GAMMA_FLIP",
        "LONG_STRANGLE_ME",
      ],
      desk_overrides: {},
    };
  }
  return {
    starting_capital_usd: 5000,
    max_deployed_pct: 60,
    max_risk_per_trade_usd: 1600,
    max_daily_loss_usd: 1200,
    max_concurrent_positions: 3,
    max_spread_pct: 35,
    max_slippage_pct_of_spread: 100,
    walk_step_seconds: 4,
    walk_ttl_seconds: 20,
    urgent_exit_max_retries: 3,
    resting_tp_enabled: true,
    default_instrument: "SPXW",
    default_qty: 1,
    enabled_desks: [
      "MIDDAY_BUTTERFLY",
      "LONG_STRANGLE_ME",
      "VERTICAL_DESK",
      "WALL_BREAK",
      "LAST_30_MINS",
      "MID_MORNING_GEX",
      "GAMMA_FLIP",
    ],
    desk_overrides: {},
  };
}

function resolveSourceTag(strategyId: ConsolidatedStrategyId): string {
  const s = String(strategyId || "").toUpperCase();
  if (s === "LONG_STRANGLES" || s === "LONG_STRANGLE_ME") return "LONG_STRANGLE_ME";
  return s;
}

function computeSummaryMetrics(
  pnls: number[],
  limitPnls: number[],
  natPnls: number[],
  startingCapital: number,
  peakRisk: number,
  peakPos: number
): ReplaySummaryMetrics {
  const n = pnls.length;
  let wins = 0;
  let losses = 0;
  let grossW = 0;
  let grossL = 0;
  let cum = 0;
  let peak = 0;
  let maxDd = 0;
  let worst = 0;
  let totLim = 0;
  let totNat = 0;

  for (let i = 0; i < n; i++) {
    const p = pnls[i];
    totLim += limitPnls[i] ?? 0;
    totNat += natPnls[i] ?? 0;
    if (p > 0) {
      wins += 1;
      grossW += p;
    } else {
      losses += 1;
      grossL += Math.abs(p);
      if (p < worst) worst = p;
    }
    cum += p;
    if (cum > peak) peak = cum;
    const dd = peak - cum;
    if (dd > maxDd) maxDd = dd;
  }

  const avgW = wins > 0 ? grossW / wins : 0;
  const avgL = losses > 0 ? grossL / losses : 0;
  const beWr = avgW + avgL > 0 ? (avgL / (avgW + avgL)) * 100 : 0;
  const pf = grossL > 0 ? grossW / grossL : grossW > 0 ? 99.9 : 0;
  const finalEq = startingCapital + cum;
  const roiPct = startingCapital > 0 ? (cum / startingCapital) * 100 : 0;

  return {
    trades: n,
    wins,
    losses,
    win_rate_pct: n > 0 ? Math.round((wins / n) * 1000) / 10 : 0,
    breakeven_wr_pct: Math.round(beWr * 10) / 10,
    total_pnl: Math.round(cum * 100) / 100,
    total_limit_pnl: Math.round(totLim * 100) / 100,
    total_natural_pnl: Math.round(totNat * 100) / 100,
    expectancy: n > 0 ? Math.round((cum / n) * 100) / 100 : 0,
    profit_factor: Math.round(pf * 100) / 100,
    max_drawdown: Math.round(maxDd * 100) / 100,
    peak_concurrent_risk: Math.round(peakRisk * 100) / 100,
    peak_concurrent_pos: peakPos,
    final_equity: Math.round(finalEq * 100) / 100,
    final_roi_pct: Math.round(roiPct * 10) / 10,
    worst_loss: Math.round(worst * 100) / 100,
  };
}

function computePeakRiskSimple(
  items: Array<{ date: string; entry_mins_cst: number; exit_mins_cst: number; risk: number }>
): { peakRisk: number; peakPos: number } {
  const byDay = new Map<string, Array<[number, number, number, number]>>();
  for (const t of items) {
    const arr = byDay.get(t.date) ?? [];
    // Order exits (type 0) before entries (type 1) at the same minute so consecutive trades don't overlap
    arr.push([Math.max(t.entry_mins_cst, t.exit_mins_cst), 0, -t.risk, -1]);
    arr.push([t.entry_mins_cst, 1, t.risk, 1]);
    byDay.set(t.date, arr);
  }
  let peakRisk = 0;
  let peakPos = 0;
  for (const evs of byDay.values()) {
    evs.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    let r = 0;
    let p = 0;
    for (const [, , dr, dp] of evs) {
      r = Math.max(0, r + dr);
      p = Math.max(0, p + dp);
      if (r > peakRisk) peakRisk = r;
      if (p > peakPos) peakPos = p;
    }
  }
  return { peakRisk, peakPos };
}

export function runAlpacaGuardrailReplay(
  rawTrades: ConsolidatedHistoricalTrade[],
  params: AlpacaGuardrailsParams,
  ledgerMode: "MONTHLY_RESET" | "CUMULATIVE"
): AlpacaGuardrailReplayResult {
  const sorted = [...rawTrades].sort(
    (a, b) =>
      a.date.localeCompare(b.date) ||
      a.entry_mins_cst - b.entry_mins_cst ||
      a.id.localeCompare(b.id)
  );

  const enabledSet = new Set(params.enabled_desks.map((d) => d.trim().toUpperCase()));
  const slipFrac = Math.min(1, Math.max(0, params.max_slippage_pct_of_spread / 100));
  const startCap = Math.max(100, Number(params.starting_capital_usd) || 3000);

  let cumEquity = startCap;
  let monthEquity = startCap;
  let curMonth = "";
  let curDate = "";
  let dayRealizedPnl = 0;

  interface ActiveOpen {
    exit_mins_cst: number;
    risk: number;
    pnl: number;
  }
  let activeOpen: ActiveOpen[] = [];

  const flushClosedBefore = (timeMins: number, flushAll = false) => {
    const stillOpen: ActiveOpen[] = [];
    for (const pos of activeOpen) {
      if (flushAll || pos.exit_mins_cst <= timeMins) {
        dayRealizedPnl += pos.pnl;
        cumEquity += pos.pnl;
        monthEquity += pos.pnl;
      } else {
        stillOpen.push(pos);
      }
    }
    activeOpen = stillOpen;
  };

  const allEvaluated: AlpacaEvaluatedTrade[] = [];
  const executedTrades: AlpacaEvaluatedTrade[] = [];
  const blockedTrades: AlpacaEvaluatedTrade[] = [];

  const unconstrainedPnls: number[] = [];
  const unconstrainedLimPnls: number[] = [];
  const unconstrainedNatPnls: number[] = [];
  const unconstrainedRiskItems: Array<{
    date: string;
    entry_mins_cst: number;
    exit_mins_cst: number;
    risk: number;
  }> = [];

  const funnelMap = new Map<
    AlpacaBlockCode,
    { count: number; wins: number; losses: number; net: number }
  >();
  for (const code of Object.keys(BLOCK_CODE_LABELS) as AlpacaBlockCode[]) {
    funnelMap.set(code, { count: 0, wins: 0, losses: 0, net: 0 });
  }

  let peakExecutedRisk = 0;
  let peakExecutedPos = 0;
  let monthExecutedSeen = false;

  const safeMaxRiskPerTrade = Number.isFinite(params.max_risk_per_trade_usd) ? params.max_risk_per_trade_usd : 1600;
  const safeMaxSpreadPct = Number.isFinite(params.max_spread_pct) ? params.max_spread_pct : 35;
  const safeMaxDailyLoss = Number.isFinite(params.max_daily_loss_usd) ? Math.abs(params.max_daily_loss_usd) : 1200;
  const safeMaxConcurrent = Number.isFinite(params.max_concurrent_positions) ? params.max_concurrent_positions : 3;
  const safeMaxDeployedPct = Number.isFinite(params.max_deployed_pct) ? params.max_deployed_pct : 60;
  const safeSlipFrac = Number.isFinite(slipFrac) ? slipFrac : 0;

  for (const t of sorted) {
    // Day rollover: settle all remaining intraday positions from prior session
    if (t.date !== curDate) {
      flushClosedBefore(9999, true);
      curDate = t.date;
      dayRealizedPnl = 0;
    }

    const ym = t.date.slice(0, 7);
    if (ym !== curMonth) {
      curMonth = ym;
      monthEquity = startCap;
      monthExecutedSeen = false;
    }
    const isMonthFirst = !monthExecutedSeen;

    // Settle any same-day positions that exited at or before this entry minute
    flushClosedBefore(t.entry_mins_cst, false);

    const srcTag = resolveSourceTag(t.strategy_id);
    const ov = params.desk_overrides[srcTag];
    const inst: AlpacaInstrument = ov?.instrument_override ?? params.default_instrument;
    const rawQty = ov?.qty ?? params.default_qty ?? 1;
    const qty = Number.isFinite(rawQty) ? Math.max(1, Math.round(rawQty)) : 1;
    const instScale = inst === "XSP" ? 0.1 : 1.0;

    const scaledRisk = Math.round(Math.max(0, Number.isFinite(t.max_risk_contract) ? t.max_risk_contract : 0) * instScale * qty * 100) / 100;
    const scaledLim = Math.round((Number.isFinite(t.limit_pnl) ? t.limit_pnl : 0) * instScale * qty * 100) / 100;
    const scaledNat = Math.round((Number.isFinite(t.natural_pnl) ? t.natural_pnl : 0) * instScale * qty * 100) / 100;
    const alpacaPnl = Math.round((scaledLim + (scaledNat - scaledLim) * safeSlipFrac) * 100) / 100;

    // Implied spread width as % of entry option notional (scaled for XSP 1/10th floor)
    const entryNotional = Math.max(50 * instScale * qty, Math.abs(t.entry_price || 0) * 100 * instScale * qty);
    const spreadGapUsd = Math.abs(scaledLim - scaledNat) * 2;
    const impliedSpreadPct = Math.round((spreadGapUsd / entryNotional) * 1000) / 10;

    // Track unconstrained baseline (all profile trades at chosen instrument/qty/slippage)
    unconstrainedPnls.push(alpacaPnl);
    unconstrainedLimPnls.push(scaledLim);
    unconstrainedNatPnls.push(scaledNat);
    unconstrainedRiskItems.push({
      date: t.date,
      entry_mins_cst: t.entry_mins_cst,
      exit_mins_cst: t.exit_mins_cst,
      risk: scaledRisk,
    });

    const activeEquity = ledgerMode === "MONTHLY_RESET" ? Math.max(0, monthEquity) : Math.max(0, cumEquity);
    const deployedCap = Math.round(activeEquity * (safeMaxDeployedPct / 100) * 100) / 100;
    const currentDeployedRisk = activeOpen.reduce((acc, p) => acc + p.risk, 0);

    let blockCode: AlpacaBlockCode | null = null;
    let blockDetail: string | null = null;

    if (!enabledSet.has(srcTag)) {
      blockCode = "BLOCKED_DESK_DISABLED";
      blockDetail = `${srcTag} disabled in Alpaca desk routing matrix`;
    } else if (scaledRisk > safeMaxRiskPerTrade + 1e-6) {
      blockCode = "BLOCKED_MAX_RISK_PER_TRADE";
      blockDetail = `Risk $${Math.round(scaledRisk)} > $${Math.round(safeMaxRiskPerTrade)} cap`;
    } else if (safeMaxSpreadPct < 100 && impliedSpreadPct > safeMaxSpreadPct) {
      blockCode = "BLOCKED_WIDE_SPREAD";
      blockDetail = `Implied spread ${impliedSpreadPct.toFixed(1)}% > ${safeMaxSpreadPct.toFixed(0)}% cap`;
    } else if (dayRealizedPnl <= -safeMaxDailyLoss) {
      blockCode = "BLOCKED_DAILY_LOSS_BREAKER";
      blockDetail = `Daily P&L $${Math.round(dayRealizedPnl)} hit -$${Math.round(safeMaxDailyLoss)} stop`;
    } else if (activeOpen.length >= safeMaxConcurrent) {
      blockCode = "BLOCKED_MAX_CONCURRENT";
      blockDetail = `${activeOpen.length} open >= ${safeMaxConcurrent} max concurrent`;
    } else if (currentDeployedRisk + scaledRisk > deployedCap + 1e-6) {
      blockCode = "BLOCKED_MAX_DEPLOYED_CAPITAL";
      blockDetail = `Deployed $${Math.round(currentDeployedRisk + scaledRisk)} > ${safeMaxDeployedPct}% cap ($${Math.round(deployedCap)})`;
    }

    if (blockCode !== null) {
      const fRow = funnelMap.get(blockCode)!;
      fRow.count += 1;
      if (alpacaPnl > 0) fRow.wins += 1;
      else fRow.losses += 1;
      fRow.net += alpacaPnl;

      const blockedRec: AlpacaEvaluatedTrade = {
        ...t,
        execution_status: "BLOCKED",
        block_code: blockCode,
        block_detail: blockDetail,
        applied_instrument: inst,
        applied_qty: qty,
        scaled_risk_usd: scaledRisk,
        scaled_limit_pnl: scaledLim,
        scaled_natural_pnl: scaledNat,
        alpaca_pnl: alpacaPnl,
        implied_spread_pct: impliedSpreadPct,
        equity_at_entry: Math.round(activeEquity * 100) / 100,
        deployed_risk_at_entry: Math.round(currentDeployedRisk * 100) / 100,
        deployed_cap_at_entry: deployedCap,
        monthly_balance_alpaca: Math.round(monthEquity * 100) / 100,
        cumulative_balance_alpaca: Math.round(cumEquity * 100) / 100,
        is_month_first_trade: false,
      };
      allEvaluated.push(blockedRec);
      blockedTrades.push(blockedRec);
      continue;
    }

    // Trade executes: add to active intraday open list
    monthExecutedSeen = true;
    activeOpen.push({
      exit_mins_cst: Math.max(t.entry_mins_cst, t.exit_mins_cst),
      risk: scaledRisk,
      pnl: alpacaPnl,
    });
    const newDeployed = currentDeployedRisk + scaledRisk;
    if (newDeployed > peakExecutedRisk) peakExecutedRisk = newDeployed;
    if (activeOpen.length > peakExecutedPos) peakExecutedPos = activeOpen.length;

    const projMonthBal = monthEquity + activeOpen.reduce((a, p) => a + p.pnl, 0);
    const projCumBal = cumEquity + activeOpen.reduce((a, p) => a + p.pnl, 0);

    const execRec: AlpacaEvaluatedTrade = {
      ...t,
      execution_status: "EXECUTED",
      block_code: null,
      block_detail: null,
      applied_instrument: inst,
      applied_qty: qty,
      scaled_risk_usd: scaledRisk,
      scaled_limit_pnl: scaledLim,
      scaled_natural_pnl: scaledNat,
      alpaca_pnl: alpacaPnl,
      implied_spread_pct: impliedSpreadPct,
      equity_at_entry: Math.round(activeEquity * 100) / 100,
      deployed_risk_at_entry: Math.round(newDeployed * 100) / 100,
      deployed_cap_at_entry: deployedCap,
      monthly_balance_alpaca: Math.round(projMonthBal * 100) / 100,
      cumulative_balance_alpaca: Math.round(projCumBal * 100) / 100,
      is_month_first_trade: isMonthFirst,
    };
    allEvaluated.push(execRec);
    executedTrades.push(execRec);
  }

  // Final flush at end of dataset
  flushClosedBefore(9999, true);

  const uncPeak = computePeakRiskSimple(unconstrainedRiskItems);
  const unconstrained = computeSummaryMetrics(
    unconstrainedPnls,
    unconstrainedLimPnls,
    unconstrainedNatPnls,
    startCap,
    uncPeak.peakRisk,
    uncPeak.peakPos
  );
  const guardrailed = computeSummaryMetrics(
    executedTrades.map((t) => t.alpaca_pnl),
    executedTrades.map((t) => t.scaled_limit_pnl),
    executedTrades.map((t) => t.scaled_natural_pnl),
    startCap,
    peakExecutedRisk,
    peakExecutedPos
  );

  // Build daily equity curve + monthly & yearly breakdown from executed trades
  const byDay = new Map<string, { lim: number; alp: number }>();
  const byMonth = new Map<string, { trades: number; wins: number; lim: number; alp: number }>();
  const byYear = new Map<string, { trades: number; wins: number; lim: number; alp: number }>();

  for (const t of executedTrades) {
    const dRec = byDay.get(t.date) ?? { lim: 0, alp: 0 };
    dRec.lim += t.scaled_limit_pnl;
    dRec.alp += t.alpaca_pnl;
    byDay.set(t.date, dRec);

    const ym = t.date.slice(0, 7);
    const mRec = byMonth.get(ym) ?? { trades: 0, wins: 0, lim: 0, alp: 0 };
    mRec.trades += 1;
    if (t.alpaca_pnl > 0) mRec.wins += 1;
    mRec.lim += t.scaled_limit_pnl;
    mRec.alp += t.alpaca_pnl;
    byMonth.set(ym, mRec);

    const yr = t.date.slice(0, 4);
    const yRec = byYear.get(yr) ?? { trades: 0, wins: 0, lim: 0, alp: 0 };
    yRec.trades += 1;
    if (t.alpaca_pnl > 0) yRec.wins += 1;
    yRec.lim += t.scaled_limit_pnl;
    yRec.alp += t.alpaca_pnl;
    byYear.set(yr, yRec);
  }

  let runLim = 0;
  let runAlp = 0;
  const equityCurve: Last30mEquityPoint[] = Array.from(byDay.entries())
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([date, v]) => {
      runLim += v.lim;
      runAlp += v.alp;
      return {
        date,
        cumulative_limit_pnl: Math.round(runLim * 100) / 100,
        cumulative_natural_pnl: Math.round(runAlp * 100) / 100,
        daily_limit_pnl: Math.round(v.alp * 100) / 100,
        strategy: null,
        is_win: v.alp >= 0,
      };
    });

  const monthlyPnl: Last30mPeriodPnl[] = Array.from(byMonth.entries())
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([period, v]) => ({
      period,
      trades: v.trades,
      wins: v.wins,
      limit_pnl: Math.round(v.lim * 100) / 100,
      natural_pnl: Math.round(v.alp * 100) / 100,
    }));

  const yearlyPnl: Last30mPeriodPnl[] = Array.from(byYear.entries())
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([period, v]) => ({
      period,
      trades: v.trades,
      wins: v.wins,
      limit_pnl: Math.round(v.lim * 100) / 100,
      natural_pnl: Math.round(v.alp * 100) / 100,
    }));

  // Strategy Attribution
  const attrMap = new Map<
    ConsolidatedStrategyId,
    { exec: AlpacaEvaluatedTrade[]; blocked: number }
  >();
  for (const t of allEvaluated) {
    const cur = attrMap.get(t.strategy_id) ?? { exec: [], blocked: 0 };
    if (t.execution_status === "EXECUTED") cur.exec.push(t);
    else cur.blocked += 1;
    attrMap.set(t.strategy_id, cur);
  }
  const totAlpAbs = Math.max(1, Math.abs(guardrailed.total_pnl));
  const attribution: AlpacaStrategyAttributionRow[] = Array.from(attrMap.entries())
    .map(([sid, grp]) => {
      const m = computeSummaryMetrics(
        grp.exec.map((x) => x.alpaca_pnl),
        grp.exec.map((x) => x.scaled_limit_pnl),
        grp.exec.map((x) => x.scaled_natural_pnl),
        0,
        0,
        0
      );
      const avgRisk =
        grp.exec.length > 0
          ? grp.exec.reduce((a, x) => a + x.scaled_risk_usd, 0) / grp.exec.length
          : 0;
      return {
        strategy_id: sid,
        executed: grp.exec.length,
        blocked: grp.blocked,
        wins: m.wins,
        losses: m.losses,
        win_rate_pct: m.win_rate_pct,
        alpaca_pnl: m.total_pnl,
        limit_pnl: m.total_limit_pnl,
        natural_pnl: m.total_natural_pnl,
        pf: m.profit_factor,
        max_dd: m.max_drawdown,
        avg_risk: Math.round(avgRisk),
        share_pct:
          guardrailed.total_pnl !== 0
            ? Math.round((m.total_pnl / totAlpAbs) * 1000) / 10
            : 0,
      };
    })
    .sort((a, b) => b.alpaca_pnl - a.alpaca_pnl);

  const funnel: GuardrailFunnelRow[] = (Object.keys(BLOCK_CODE_LABELS) as AlpacaBlockCode[]).map(
    (code) => {
      const r = funnelMap.get(code)!;
      return {
        code,
        label: BLOCK_CODE_LABELS[code],
        blocked_count: r.count,
        blocked_wins: r.wins,
        blocked_losses: r.losses,
        blocked_net_pnl: Math.round(r.net * 100) / 100,
      };
    }
  );

  return {
    allEvaluated,
    executedTrades,
    blockedTrades,
    funnel,
    guardrailed,
    unconstrained,
    equityCurve,
    monthlyPnl,
    yearlyPnl,
    attribution,
  };
}
