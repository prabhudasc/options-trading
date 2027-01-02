import * as XLSX from "xlsx-js-style";
import type {
  MilestonePhaseMetrics,
  MilestoneSimTrade,
  MilestoneUnlockState,
} from "@/lib/milestoneSimulator";
import type { ConsolidatedHistoricalTrade } from "@/types/market";

export interface ExcelTradeRow extends ConsolidatedHistoricalTrade {
  monthly_balance_nat?: number;
  cumulative_balance_nat?: number;
}

export interface ExportTradesExcelOptions {
  filenamePrefix: string;
  startDate?: string;
  endDate?: string;
  trades: ExcelTradeRow[];
  includeBalanceColumns?: boolean;
}

const HEADER_FILL = { patternType: "solid" as const, fgColor: { rgb: "1E293B" } };
const DAY_EVEN_FILL = { patternType: "solid" as const, fgColor: { rgb: "FFFFFF" } };
const DAY_ODD_FILL = { patternType: "solid" as const, fgColor: { rgb: "E8F1FA" } };
const SUBTLE_BORDER = { style: "thin" as const, color: { rgb: "CBD5E1" } };
const DAY_SEP_BORDER = { style: "medium" as const, color: { rgb: "94A3B8" } };

const CURRENCY_FMT = "$#,##0.00;-$#,##0.00;$0.00";
const CURRENCY_WHOLE_FMT = "$#,##0;-$#,##0;$0";

const CURRENCY_HEADERS = new Set([
  "Max Risk ($)",
  "Limit P&L ($)",
  "Natural P&L ($)",
  "Monthly Balance ($)",
  "Cumulative Balance ($)",
]);

const CURRENCY_WHOLE_HEADERS = new Set(["Avg Risk ($)", "Max Risk ($)"]);
const PNL_COLOR_HEADERS = new Set(["Limit P&L ($)", "Natural P&L ($)", "Result"]);

/** Guard against CSV/Excel formula injection (CWE-1236) on untrusted or user-supplied text cells. */
function sanitizeCellText(value: unknown): string {
  const s = String(value ?? "");
  if (!s) return "";
  const trimmed = s.replace(/^[\t\r\n]+/, "");
  if (/^[=+\-@\t\r]/.test(s) || /^[=+\-@]/.test(trimmed)) {
    return `'${s}`;
  }
  return s;
}

function safeNum(v: unknown, decimals = 2): number {
  const n = Number(v);
  if (!Number.isFinite(n)) return 0;
  return Number(n.toFixed(decimals));
}

function sanitizeRows<T extends Record<string, string | number>>(rows: T[]): T[] {
  return rows.map((row) => {
    const clean: Record<string, string | number> = {};
    for (const [k, v] of Object.entries(row)) {
      clean[k] = typeof v === "string" ? sanitizeCellText(v) : Number.isFinite(v) ? v : 0;
    }
    return clean as T;
  });
}

function styleHeaderRow(ws: XLSX.WorkSheet, headers: string[]): void {
  for (let c = 0; c < headers.length; c++) {
    const ref = XLSX.utils.encode_cell({ r: 0, c });
    const cell = ws[ref];
    if (!cell) continue;
    cell.s = {
      fill: HEADER_FILL,
      font: { name: "Calibri", sz: 10, bold: true, color: { rgb: "FFFFFF" } },
      alignment: { vertical: "center", horizontal: "left" },
      border: {
        bottom: { style: "medium", color: { rgb: "0F172A" } },
      },
    };
  }
}

function styleSimpleTable(ws: XLSX.WorkSheet, headers: string[], rowCount: number): void {
  styleHeaderRow(ws, headers);
  for (let r = 1; r <= rowCount; r++) {
    const fill = r % 2 === 1 ? DAY_EVEN_FILL : DAY_ODD_FILL;
    for (let c = 0; c < headers.length; c++) {
      const ref = XLSX.utils.encode_cell({ r, c });
      const cell = ws[ref];
      if (!cell) continue;
      const h = headers[c];
      const val = cell.v;

      let textColor = "0F172A";
      let bold = false;
      if (PNL_COLOR_HEADERS.has(h) && typeof val === "number") {
        textColor = val > 0 ? "047857" : val < 0 ? "B91C1C" : "334155";
        bold = true;
      }

      const numFmt =
        CURRENCY_WHOLE_HEADERS.has(h)
          ? CURRENCY_WHOLE_FMT
          : CURRENCY_HEADERS.has(h)
          ? CURRENCY_FMT
          : undefined;

      cell.s = {
        fill,
        font: { name: "Calibri", sz: 10, bold, color: { rgb: textColor } },
        border: {
          top: SUBTLE_BORDER,
          bottom: SUBTLE_BORDER,
          left: SUBTLE_BORDER,
          right: SUBTLE_BORDER,
        },
        ...(numFmt ? { numFmt } : {}),
      };
    }
  }
}

/**
 * Build and download a native multi-sheet styled `.xlsx` workbook:
 *  1. `Trades`           — all filtered trades with alternating day-group colors (#FFFFFF / #E8F1FA)
 *  2. `Strategy Summary` — per-strategy Trades, Wins, WR%, Net Nat/Lim P&L, PF, Avg/Max Risk
 *  3. `Monthly`          — per-month Trades, Wins, WR%, Net Nat/Lim P&L
 */
export function exportTradesToExcel(opts: ExportTradesExcelOptions): void {
  const { filenamePrefix, startDate, endDate, trades, includeBalanceColumns = false } = opts;
  if (!trades || trades.length === 0) return;

  // 1. Trades sheet
  const tradeRows = sanitizeRows(trades.map((t) => {
    const base: Record<string, string | number> = {
      Date: t.date,
      Strategy: t.strategy_label || t.strategy_id,
      Direction: t.direction,
      Side: t.order_side,
      "Entry (CST)": t.entry_time_cst,
      "Exit (CST)": t.exit_time_cst,
      Contract: t.contract,
      "Spot Entry": safeNum(t.spot_entry, 2),
      "Spot Exit": safeNum(t.spot_exit, 2),
      "Entry Price": safeNum(t.entry_price, 2),
      "Exit Value": safeNum(t.exit_value, 2),
      "Max Risk ($)": safeNum(t.max_risk_contract, 2),
      "Limit P&L ($)": safeNum(t.limit_pnl, 2),
      "Natural P&L ($)": safeNum(t.natural_pnl, 2),
      "Exit Reason": t.exit_reason,
      Result: t.natural_pnl > 0 ? "WIN" : "LOSS",
    };
    if (includeBalanceColumns) {
      base["Monthly Balance ($)"] =
        t.monthly_balance_nat !== undefined ? safeNum(t.monthly_balance_nat, 2) : "";
      base["Cumulative Balance ($)"] =
        t.cumulative_balance_nat !== undefined ? safeNum(t.cumulative_balance_nat, 2) : "";
    }
    base["Notes"] = t.detail_note || "";
    return base;
  }));

  // 2. Strategy Summary sheet
  const stratMap = new Map<
    string,
    { label: string; n: number; wins: number; nat: number; lim: number; gp: number; gl: number; sumRisk: number; maxRisk: number }
  >();
  for (const t of trades) {
    const key = t.strategy_id;
    const cur = stratMap.get(key) ?? {
      label: t.strategy_label || key,
      n: 0,
      wins: 0,
      nat: 0,
      lim: 0,
      gp: 0,
      gl: 0,
      sumRisk: 0,
      maxRisk: 0,
    };
    cur.n += 1;
    if (t.natural_pnl > 0) {
      cur.wins += 1;
      cur.gp += t.natural_pnl;
    } else {
      cur.gl += Math.abs(t.natural_pnl);
    }
    cur.nat += t.natural_pnl;
    cur.lim += t.limit_pnl;
    cur.sumRisk += t.max_risk_contract;
    if (t.max_risk_contract > cur.maxRisk) cur.maxRisk = t.max_risk_contract;
    stratMap.set(key, cur);
  }
  const stratRows = sanitizeRows(Array.from(stratMap.values())
    .sort((a, b) => b.nat - a.nat)
    .map((s) => ({
      Strategy: s.label,
      Trades: s.n,
      Wins: s.wins,
      "Win Rate (%)": safeNum((s.wins / s.n) * 100, 1),
      "Natural P&L ($)": safeNum(s.nat, 2),
      "Limit P&L ($)": safeNum(s.lim, 2),
      "Profit Factor": s.gl > 0 ? safeNum(s.gp / s.gl, 2) : s.gp > 0 ? 99.9 : 0,
      "Avg Risk ($)": safeNum(s.sumRisk / s.n, 0),
      "Max Risk ($)": safeNum(s.maxRisk, 0),
    })));

  // 3. Monthly Summary sheet
  const monthMap = new Map<string, { n: number; wins: number; nat: number; lim: number }>();
  for (const t of trades) {
    const ym = t.date.slice(0, 7);
    const cur = monthMap.get(ym) ?? { n: 0, wins: 0, nat: 0, lim: 0 };
    cur.n += 1;
    if (t.natural_pnl > 0) cur.wins += 1;
    cur.nat += t.natural_pnl;
    cur.lim += t.limit_pnl;
    monthMap.set(ym, cur);
  }
  const monthRows = Array.from(monthMap.entries())
    .sort((a, b) => b[0].localeCompare(a[0]))
    .map(([ym, m]) => ({
      Month: ym,
      Trades: m.n,
      Wins: m.wins,
      "Win Rate (%)": Number(((m.wins / m.n) * 100).toFixed(1)),
      "Natural P&L ($)": Number(m.nat.toFixed(2)),
      "Limit P&L ($)": Number(m.lim.toFixed(2)),
    }));

  const wb = XLSX.utils.book_new();

  // Style Trades sheet with alternating day-group background colors
  const tradeHeaders = Object.keys(tradeRows[0]);
  const wsTrades = XLSX.utils.json_to_sheet(tradeRows);
  styleHeaderRow(wsTrades, tradeHeaders);

  let dayBandIndex = 0;
  let prevDate = "";
  for (let i = 0; i < tradeRows.length; i++) {
    const curDate = String(tradeRows[i].Date);
    const isNewDay = i > 0 && curDate !== prevDate;
    if (isNewDay) {
      dayBandIndex += 1;
    }
    prevDate = curDate;

    const fill = dayBandIndex % 2 === 0 ? DAY_EVEN_FILL : DAY_ODD_FILL;
    const r = i + 1;

    for (let c = 0; c < tradeHeaders.length; c++) {
      const ref = XLSX.utils.encode_cell({ r, c });
      const cell = wsTrades[ref];
      if (!cell) continue;
      const h = tradeHeaders[c];
      const val = cell.v;

      let textColor = "0F172A";
      let bold = h === "Date";
      if (h === "Result") {
        textColor = val === "WIN" ? "047857" : "B91C1C";
        bold = true;
      } else if ((h === "Limit P&L ($)" || h === "Natural P&L ($)") && typeof val === "number") {
        textColor = val > 0 ? "047857" : val < 0 ? "B91C1C" : "334155";
        bold = true;
      }

      const numFmt = CURRENCY_HEADERS.has(h) ? CURRENCY_FMT : undefined;

      cell.s = {
        fill,
        font: { name: "Calibri", sz: 10, bold, color: { rgb: textColor } },
        border: {
          top: isNewDay ? DAY_SEP_BORDER : SUBTLE_BORDER,
          bottom: SUBTLE_BORDER,
          left: SUBTLE_BORDER,
          right: SUBTLE_BORDER,
        },
        ...(numFmt ? { numFmt } : {}),
      };
    }
  }

  wsTrades["!cols"] = [
    { wch: 12 }, // Date
    { wch: 22 }, // Strategy
    { wch: 10 }, // Direction
    { wch: 8 },  // Side
    { wch: 12 }, // Entry
    { wch: 12 }, // Exit
    { wch: 42 }, // Contract
    { wch: 11 }, // Spot Entry
    { wch: 11 }, // Spot Exit
    { wch: 11 }, // Entry Price
    { wch: 11 }, // Exit Value
    { wch: 13 }, // Max Risk
    { wch: 14 }, // Limit PnL
    { wch: 15 }, // Natural PnL
    { wch: 16 }, // Exit Reason
    { wch: 8 },  // Result
    ...(includeBalanceColumns ? [{ wch: 18 }, { wch: 20 }] : []),
    { wch: 46 }, // Notes
  ];
  XLSX.utils.book_append_sheet(wb, wsTrades, "Trades");

  // Style Strategy Summary sheet
  const stratHeaders = Object.keys(stratRows[0]);
  const wsStrat = XLSX.utils.json_to_sheet(stratRows);
  styleSimpleTable(wsStrat, stratHeaders, stratRows.length);
  wsStrat["!cols"] = [
    { wch: 24 },
    { wch: 9 },
    { wch: 9 },
    { wch: 13 },
    { wch: 16 },
    { wch: 15 },
    { wch: 14 },
    { wch: 13 },
    { wch: 13 },
  ];
  XLSX.utils.book_append_sheet(wb, wsStrat, "Strategy Summary");

  // Style Monthly sheet
  const monthHeaders = Object.keys(monthRows[0]);
  const wsMonth = XLSX.utils.json_to_sheet(monthRows);
  styleSimpleTable(wsMonth, monthHeaders, monthRows.length);
  wsMonth["!cols"] = [
    { wch: 11 },
    { wch: 9 },
    { wch: 9 },
    { wch: 13 },
    { wch: 16 },
    { wch: 15 },
  ];
  XLSX.utils.book_append_sheet(wb, wsMonth, "Monthly");

  const rangeSuffix =
    startDate && endDate ? `${startDate}_to_${endDate}` : new Date().toISOString().slice(0, 10);
  XLSX.writeFile(wb, `${filenamePrefix}_${rangeSuffix}.xlsx`);
}

export function exportMilestoneTradesToExcel(opts: {
  filenamePrefix: string;
  startDate?: string;
  endDate?: string;
  rows: MilestoneSimTrade[];
  unlocks: MilestoneUnlockState[];
  phaseBreakdown?: MilestonePhaseMetrics[];
}): void {
  const { filenamePrefix, startDate, endDate, rows, unlocks, phaseBreakdown } = opts;
  if (!rows || rows.length === 0) return;

  const tradeRows = sanitizeRows(rows.map((r) => ({
    "#": r.seq,
    Date: r.trade.date,
    "Milestone Tier": r.tierBadge,
    "Unlock Event": r.unlockedMilestoneLabel
      ? `UNLOCKED ${r.unlockedMilestoneLabel}`
      : r.steppedDownToLabel
      ? `STEPPED DOWN → ${r.steppedDownToLabel}`
      : "",
    Strategy: r.trade.strategy_label || r.trade.strategy_id,
    Rank: `#${r.rank}`,
    "Entry (CST)": r.trade.entry_time_cst,
    "Exit (CST)": r.trade.exit_time_cst,
    Contract: r.trade.contract,
    Status: r.status,
    Contracts: r.contracts,
    "Scaled Risk ($)": safeNum(r.scaledRisk, 2),
    "Scaled P&L ($)": safeNum(r.scaledPnl, 2),
    "Running Balance ($)": safeNum(r.balanceAfter, 2),
    "Fixed 1ct Balance ($)": safeNum(r.fixedBalanceAfter, 2),
  })));

  const phaseById = new Map((phaseBreakdown ?? []).map((p) => [p.tierId, p]));
  const milestoneRows = sanitizeRows(unlocks.map((u) => {
    const p = phaseById.get(u.tier.id);
    return {
      Milestone: u.tier.label,
      "Equity Trigger ($)": u.tier.amount,
      Status: u.unlocked ? "UNLOCKED" : "LOCKED",
      "First Unlocked Date": u.firstUnlockedDate ?? "—",
      "Days to Unlock": u.tradingDaysToUnlock ?? "—",
      "Trades Taken": p ? p.tradesTaken : 0,
      "Blocked": p ? p.tradesBlocked : 0,
      "Win Rate (%)": p ? `${safeNum(p.winRatePct, 1).toFixed(1)}%` : "0.0%",
      "Avg Contracts": p ? p.avgContracts : 0,
      "Tier P&L ($)": p ? safeNum(p.netPnl, 2) : 0,
      "Days Spent": p ? p.tradingDaysSpent : 0,
      "Step-Downs": p ? p.stepDownCount : 0,
      Rule: u.tier.ruleSummary,
    };
  }));

  const wb = XLSX.utils.book_new();
  const tradeHeaders = Object.keys(tradeRows[0]);
  const wsTrades = XLSX.utils.json_to_sheet(tradeRows);
  styleHeaderRow(wsTrades, tradeHeaders);

  const msCurrencyCols = new Set([
    "Scaled Risk ($)",
    "Scaled P&L ($)",
    "Running Balance ($)",
    "Fixed 1ct Balance ($)",
  ]);

  let dayBandIndex = 0;
  let prevDate = "";
  for (let i = 0; i < tradeRows.length; i++) {
    const curDate = String(tradeRows[i].Date);
    const isNewDay = i > 0 && curDate !== prevDate;
    if (isNewDay) dayBandIndex += 1;
    prevDate = curDate;

    const fill = dayBandIndex % 2 === 0 ? DAY_EVEN_FILL : DAY_ODD_FILL;
    const rowNum = i + 1;

    for (let c = 0; c < tradeHeaders.length; c++) {
      const ref = XLSX.utils.encode_cell({ r: rowNum, c });
      const cell = wsTrades[ref];
      if (!cell) continue;
      const h = tradeHeaders[c];
      const val = cell.v;

      let textColor = "0F172A";
      let bold = h === "Date" || h === "Milestone Tier";
      if (h === "Scaled P&L ($)" && typeof val === "number") {
        textColor = val > 0 ? "047857" : val < 0 ? "B91C1C" : "64748B";
        bold = true;
      } else if (h === "Unlock Event" && typeof val === "string" && val.startsWith("UNLOCKED")) {
        textColor = "047857";
        bold = true;
      } else if (h === "Status" && typeof val === "string" && val.startsWith("BLOCKED")) {
        textColor = "B45309";
        bold = true;
      }

      cell.s = {
        fill,
        font: { name: "Calibri", sz: 10, bold, color: { rgb: textColor } },
        border: {
          top: isNewDay ? DAY_SEP_BORDER : SUBTLE_BORDER,
          bottom: SUBTLE_BORDER,
          left: SUBTLE_BORDER,
          right: SUBTLE_BORDER,
        },
        ...(msCurrencyCols.has(h) ? { numFmt: CURRENCY_FMT } : {}),
      };
    }
  }

  wsTrades["!cols"] = [
    { wch: 6 },
    { wch: 12 },
    { wch: 16 },
    { wch: 24 },
    { wch: 22 },
    { wch: 6 },
    { wch: 12 },
    { wch: 12 },
    { wch: 42 },
    { wch: 14 },
    { wch: 10 },
    { wch: 15 },
    { wch: 15 },
    { wch: 18 },
    { wch: 18 },
  ];
  XLSX.utils.book_append_sheet(wb, wsTrades, "Milestone Trades");

  if (milestoneRows.length > 0) {
    const msHeaders = Object.keys(milestoneRows[0]);
    const wsMs = XLSX.utils.json_to_sheet(milestoneRows);
    styleSimpleTable(wsMs, msHeaders, milestoneRows.length);
    wsMs["!cols"] = [
      { wch: 16 },
      { wch: 18 },
      { wch: 12 },
      { wch: 18 },
      { wch: 14 },
      { wch: 13 },
      { wch: 10 },
      { wch: 13 },
      { wch: 14 },
      { wch: 15 },
      { wch: 12 },
      { wch: 12 },
      { wch: 52 },
    ];
    XLSX.utils.book_append_sheet(wb, wsMs, "Milestones Summary");
  }

  const rangeSuffix =
    startDate && endDate ? `${startDate}_to_${endDate}` : new Date().toISOString().slice(0, 10);
  XLSX.writeFile(wb, `${filenamePrefix}_milestones_${rangeSuffix}.xlsx`);
}

export function exportOpeningBellScalpToExcel(opts: {
  instrument: "SPX" | "XSP";
  deltaTier: number;
  trades: Array<{
    date: string;
    side: "CALL" | "PUT";
    instrument: "SPX" | "XSP";
    contract: string;
    entry_time_cst: string;
    exit_time_cst: string;
    hold_mins: number;
    spot_entry: number;
    vix: number;
    ker: number;
    entry_ask: number;
    entry_outlay_usd: number;
    exit_bid: number;
    option_a_pnl: number;
    option_a_exit_reason: string;
    option_b_pnl: number;
    option_b_exit_reason: string;
    delay1m_pnl: number;
  }>;
}): void {
  const { instrument, deltaTier, trades } = opts;
  if (!trades || trades.length === 0) return;

  const sorted = [...trades].sort((a, b) => a.date.localeCompare(b.date));

  const tradeRows = sanitizeRows(sorted.map((t) => ({
    Date: t.date,
    Instrument: t.instrument,
    Side: `LONG ${t.side}`,
    Contract: t.contract,
    "Entry (CST)": t.entry_time_cst,
    "Exit (CST)": t.exit_time_cst,
    "Hold (m)": t.hold_mins,
    "Spot Entry": safeNum(t.spot_entry, 2),
    VIX: safeNum(t.vix, 2),
    KER: safeNum(t.ker, 2),
    "Entry Ask ($)": safeNum(t.entry_ask, 2),
    "Outlay ($)": safeNum(t.entry_outlay_usd, 2),
    "Exit Bid ($)": safeNum(t.exit_bid, 2),
    "Option A P&L ($)": safeNum(t.option_a_pnl, 2),
    "Option A Exit": t.option_a_exit_reason,
    "Option B P&L ($)": safeNum(t.option_b_pnl, 2),
    "Option B Exit": t.option_b_exit_reason,
    "+1m Delay P&L ($)": safeNum(t.delay1m_pnl, 2),
  })));

  const yearMap = new Map<
    string,
    { n: number; calls: number; puts: number; aWins: number; aPnl: number; bWins: number; bPnl: number }
  >();
  for (const t of sorted) {
    const yr = t.date.slice(0, 4);
    const cur = yearMap.get(yr) ?? { n: 0, calls: 0, puts: 0, aWins: 0, aPnl: 0, bWins: 0, bPnl: 0 };
    cur.n += 1;
    if (t.side === "CALL") cur.calls += 1;
    else cur.puts += 1;
    if (t.option_a_pnl > 0) cur.aWins += 1;
    if (t.option_b_pnl > 0) cur.bWins += 1;
    cur.aPnl += t.option_a_pnl;
    cur.bPnl += t.option_b_pnl;
    yearMap.set(yr, cur);
  }
  const annualRows = Array.from(yearMap.entries())
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([yr, y]) => ({
      Year: yr,
      Trades: y.n,
      "Long Calls": y.calls,
      "Long Puts": y.puts,
      "Option A WR (%)": Number(((y.aWins / y.n) * 100).toFixed(1)),
      "Option A Net P&L ($)": Number(y.aPnl.toFixed(2)),
      "Option B WR (%)": Number(((y.bWins / y.n) * 100).toFixed(1)),
      "Option B Net P&L ($)": Number(y.bPnl.toFixed(2)),
    }));

  const wb = XLSX.utils.book_new();
  const tradeHeaders = Object.keys(tradeRows[0]);
  const wsTrades = XLSX.utils.json_to_sheet(tradeRows);
  styleHeaderRow(wsTrades, tradeHeaders);

  const scalpCurrencyCols = new Set([
    "Entry Ask ($)",
    "Outlay ($)",
    "Exit Bid ($)",
    "Option A P&L ($)",
    "Option B P&L ($)",
    "+1m Delay P&L ($)",
  ]);
  const scalpPnlCols = new Set(["Option A P&L ($)", "Option B P&L ($)", "+1m Delay P&L ($)"]);

  let dayBandIndex = 0;
  let prevDate = "";
  for (let i = 0; i < tradeRows.length; i++) {
    const curDate = String(tradeRows[i].Date);
    const isNewDay = i > 0 && curDate !== prevDate;
    if (isNewDay) dayBandIndex += 1;
    prevDate = curDate;

    const fill = dayBandIndex % 2 === 0 ? DAY_EVEN_FILL : DAY_ODD_FILL;
    const r = i + 1;

    for (let c = 0; c < tradeHeaders.length; c++) {
      const ref = XLSX.utils.encode_cell({ r, c });
      const cell = wsTrades[ref];
      if (!cell) continue;
      const h = tradeHeaders[c];
      const val = cell.v;

      let textColor = "0F172A";
      let bold = h === "Date" || h === "Side";
      if (scalpPnlCols.has(h) && typeof val === "number") {
        textColor = val > 0 ? "047857" : val < 0 ? "B91C1C" : "334155";
        bold = true;
      } else if (h === "Side" && typeof val === "string") {
        textColor = val.includes("CALL") ? "047857" : "B91C1C";
      }

      cell.s = {
        fill,
        font: { name: "Calibri", sz: 10, bold, color: { rgb: textColor } },
        border: {
          top: isNewDay ? DAY_SEP_BORDER : SUBTLE_BORDER,
          bottom: SUBTLE_BORDER,
          left: SUBTLE_BORDER,
          right: SUBTLE_BORDER,
        },
        ...(scalpCurrencyCols.has(h) ? { numFmt: CURRENCY_FMT } : {}),
      };
    }
  }

  wsTrades["!cols"] = [
    { wch: 12 }, // Date
    { wch: 10 }, // Instrument
    { wch: 11 }, // Side
    { wch: 24 }, // Contract
    { wch: 12 }, // Entry
    { wch: 12 }, // Exit
    { wch: 9 },  // Hold
    { wch: 11 }, // Spot
    { wch: 8 },  // VIX
    { wch: 8 },  // KER
    { wch: 13 }, // Entry Ask
    { wch: 13 }, // Outlay
    { wch: 12 }, // Exit Bid
    { wch: 16 }, // Option A PnL
    { wch: 16 }, // Option A Exit
    { wch: 16 }, // Option B PnL
    { wch: 16 }, // Option B Exit
    { wch: 16 }, // +1m Delay PnL
  ];
  XLSX.utils.book_append_sheet(wb, wsTrades, "0830 Opening Scalp");

  const annualHeaders = Object.keys(annualRows[0]);
  const wsAnnual = XLSX.utils.json_to_sheet(annualRows);
  styleHeaderRow(wsAnnual, annualHeaders);
  for (let r = 1; r <= annualRows.length; r++) {
    const fill = r % 2 === 1 ? DAY_EVEN_FILL : DAY_ODD_FILL;
    for (let c = 0; c < annualHeaders.length; c++) {
      const ref = XLSX.utils.encode_cell({ r, c });
      const cell = wsAnnual[ref];
      if (!cell) continue;
      const h = annualHeaders[c];
      const val = cell.v;
      const isPnl = h.includes("Net P&L ($)");
      let textColor = "0F172A";
      let bold = h === "Year";
      if (isPnl && typeof val === "number") {
        textColor = val > 0 ? "047857" : val < 0 ? "B91C1C" : "334155";
        bold = true;
      }
      cell.s = {
        fill,
        font: { name: "Calibri", sz: 10, bold, color: { rgb: textColor } },
        border: {
          top: SUBTLE_BORDER,
          bottom: SUBTLE_BORDER,
          left: SUBTLE_BORDER,
          right: SUBTLE_BORDER,
        },
        ...(isPnl ? { numFmt: CURRENCY_FMT } : {}),
      };
    }
  }
  wsAnnual["!cols"] = [
    { wch: 8 },
    { wch: 9 },
    { wch: 11 },
    { wch: 11 },
    { wch: 15 },
    { wch: 18 },
    { wch: 15 },
    { wch: 18 },
  ];
  XLSX.utils.book_append_sheet(wb, wsAnnual, "Annual Option A vs B");

  const startDate = sorted[0].date;
  const endDate = sorted[sorted.length - 1].date;
  XLSX.writeFile(
    wb,
    `opening_bell_scalp_${instrument.toLowerCase()}_${deltaTier}d_${startDate}_to_${endDate}.xlsx`
  );
}

export function exportVwapThetaToExcel(opts: {
  instrument: "SPX" | "XSP";
  widthPts: number;
  deltaTier: number;
  guardrailMode?: string;
  exitMode?: string;
  trades: Array<{
    date: string;
    tranche_label: string;
    side: "BULL_PUT" | "BEAR_CALL";
    instrument: "SPX" | "XSP";
    entry_time_cst: string;
    exit_time_cst: string;
    exit_reason?: string;
    contract: string;
    spot_entry: number;
    vwap_entry: number;
    spot_settle: number;
    vix: number;
    dvix_open?: number;
    vwap_slope_15m?: number;
    credit_nat: number;
    credit_cob: number;
    max_risk_usd: number;
    natural_pnl: number;
    limit_pnl: number;
    delay1m_pnl: number;
    won: boolean;
  }>;
}): void {
  const { instrument, widthPts, deltaTier, guardrailMode, exitMode, trades } = opts;
  if (!trades || trades.length === 0) return;

  const sorted = [...trades].sort((a, b) =>
    a.date === b.date ? a.entry_time_cst.localeCompare(b.entry_time_cst) : a.date.localeCompare(b.date)
  );

  const tradeRows = sanitizeRows(sorted.map((t) => ({
    Date: t.date,
    Tranche: t.tranche_label,
    Side: t.side === "BULL_PUT" ? "BULL PUT" : "BEAR CALL",
    Instrument: t.instrument,
    "Entry (CST)": t.entry_time_cst,
    "Exit (CST)": t.exit_time_cst,
    "Exit Rule": t.exit_reason ?? "15:00 Cash Settle",
    Contract: t.contract,
    "Spot Entry": safeNum(t.spot_entry, 2),
    "VWAP Entry": safeNum(t.vwap_entry, 2),
    "Exit / Settle Spot": safeNum(t.spot_settle, 2),
    "15m VWAP Slope": safeNum(t.vwap_slope_15m ?? 0, 2),
    "ΔVIX vs Open": safeNum(t.dvix_open ?? 0, 2),
    VIX: safeNum(t.vix, 2),
    "Nat Credit ($)": safeNum(t.credit_nat, 2),
    "COB Credit ($)": safeNum(t.credit_cob, 2),
    "Max Risk ($)": safeNum(t.max_risk_usd, 2),
    "Strict Nat P&L ($)": safeNum(t.natural_pnl, 2),
    "COB Limit P&L ($)": safeNum(t.limit_pnl, 2),
    "+1m Delay P&L ($)": safeNum(t.delay1m_pnl, 2),
    Result: t.won ? "WIN" : "LOSS",
  })));

  const yearMap = new Map<string, { n: number; wins: number; nat: number; cob: number }>();
  for (const t of sorted) {
    const yr = t.date.slice(0, 4);
    const cur = yearMap.get(yr) ?? { n: 0, wins: 0, nat: 0, cob: 0 };
    cur.n += 1;
    if (t.won) cur.wins += 1;
    cur.nat += t.natural_pnl;
    cur.cob += t.limit_pnl;
    yearMap.set(yr, cur);
  }
  const annualRows = Array.from(yearMap.entries())
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([yr, y]) => ({
      Year: yr,
      Trades: y.n,
      Wins: y.wins,
      "Win Rate (%)": Number(((y.wins / y.n) * 100).toFixed(1)),
      "Strict Nat P&L ($)": Number(y.nat.toFixed(2)),
      "COB Limit P&L ($)": Number(y.cob.toFixed(2)),
    }));

  const wb = XLSX.utils.book_new();
  const tradeHeaders = Object.keys(tradeRows[0]);
  const wsTrades = XLSX.utils.json_to_sheet(tradeRows);
  styleHeaderRow(wsTrades, tradeHeaders);

  const vtCurrencyCols = new Set([
    "Nat Credit ($)",
    "COB Credit ($)",
    "Max Risk ($)",
    "Strict Nat P&L ($)",
    "COB Limit P&L ($)",
    "+1m Delay P&L ($)",
  ]);
  const vtPnlCols = new Set(["Strict Nat P&L ($)", "COB Limit P&L ($)", "+1m Delay P&L ($)"]);

  let dayBandIndex = 0;
  let prevDate = "";
  for (let i = 0; i < tradeRows.length; i++) {
    const curDate = String(tradeRows[i].Date);
    const isNewDay = i > 0 && curDate !== prevDate;
    if (isNewDay) dayBandIndex += 1;
    prevDate = curDate;

    const fill = dayBandIndex % 2 === 0 ? DAY_EVEN_FILL : DAY_ODD_FILL;
    const r = i + 1;

    for (let c = 0; c < tradeHeaders.length; c++) {
      const ref = XLSX.utils.encode_cell({ r, c });
      const cell = wsTrades[ref];
      if (!cell) continue;
      const h = tradeHeaders[c];
      const val = cell.v;

      let textColor = "0F172A";
      let bold = h === "Date" || h === "Side";
      if (vtPnlCols.has(h) && typeof val === "number") {
        textColor = val > 0 ? "047857" : val < 0 ? "B91C1C" : "334155";
        bold = true;
      } else if (h === "Result") {
        textColor = val === "WIN" ? "047857" : "B91C1C";
        bold = true;
      } else if (h === "Side" && typeof val === "string") {
        textColor = val.includes("PUT") ? "047857" : "B91C1C";
      }

      cell.s = {
        fill,
        font: { name: "Calibri", sz: 10, bold, color: { rgb: textColor } },
        border: {
          top: isNewDay ? DAY_SEP_BORDER : SUBTLE_BORDER,
          bottom: SUBTLE_BORDER,
          left: SUBTLE_BORDER,
          right: SUBTLE_BORDER,
        },
        ...(vtCurrencyCols.has(h) ? { numFmt: CURRENCY_FMT } : {}),
      };
    }
  }

  wsTrades["!cols"] = [
    { wch: 12 },
    { wch: 24 },
    { wch: 11 },
    { wch: 10 },
    { wch: 12 },
    { wch: 12 },
    { wch: 18 },
    { wch: 34 },
    { wch: 11 },
    { wch: 11 },
    { wch: 14 },
    { wch: 14 },
    { wch: 12 },
    { wch: 8 },
    { wch: 13 },
    { wch: 13 },
    { wch: 13 },
    { wch: 16 },
    { wch: 16 },
    { wch: 16 },
    { wch: 8 },
  ];
  XLSX.utils.book_append_sheet(wb, wsTrades, "VWAP Theta Trades");

  const annualHeaders = Object.keys(annualRows[0]);
  const wsAnnual = XLSX.utils.json_to_sheet(annualRows);
  styleHeaderRow(wsAnnual, annualHeaders);
  for (let r = 1; r <= annualRows.length; r++) {
    const fill = r % 2 === 1 ? DAY_EVEN_FILL : DAY_ODD_FILL;
    for (let c = 0; c < annualHeaders.length; c++) {
      const ref = XLSX.utils.encode_cell({ r, c });
      const cell = wsAnnual[ref];
      if (!cell) continue;
      const h = annualHeaders[c];
      const val = cell.v;
      const isPnl = h.includes("P&L ($)");
      let textColor = "0F172A";
      let bold = h === "Year";
      if (isPnl && typeof val === "number") {
        textColor = val > 0 ? "047857" : val < 0 ? "B91C1C" : "334155";
        bold = true;
      }
      cell.s = {
        fill,
        font: { name: "Calibri", sz: 10, bold, color: { rgb: textColor } },
        border: {
          top: SUBTLE_BORDER,
          bottom: SUBTLE_BORDER,
          left: SUBTLE_BORDER,
          right: SUBTLE_BORDER,
        },
        ...(isPnl ? { numFmt: CURRENCY_FMT } : {}),
      };
    }
  }
  wsAnnual["!cols"] = [
    { wch: 8 },
    { wch: 9 },
    { wch: 9 },
    { wch: 14 },
    { wch: 18 },
    { wch: 18 },
  ];
  XLSX.utils.book_append_sheet(wb, wsAnnual, "Annual Summary");

  const startDate = sorted[0].date;
  const endDate = sorted[sorted.length - 1].date;
  const gmTag = (guardrailMode || "core").toLowerCase();
  const emTag =
    exitMode === "THESIS_DEATH_STOP"
      ? "_stop_neggex"
      : exitMode === "DEEP_BREACH_8PT"
      ? "_stop8pt"
      : "";
  XLSX.writeFile(
    wb,
    `vwap_theta_${instrument.toLowerCase()}_${deltaTier}d_${widthPts}w_${gmTag}${emTag}_${startDate}_to_${endDate}.xlsx`
  );
}

export interface LongOtmExcelTrade {
  date: string;
  direction: string;
  setup_label: string;
  contract: string;
  entry_time_cst: string;
  exit_time_cst: string;
  exit_reason: string;
  spot_entry: number;
  spot_exit: number;
  entry_price: number;
  exit_value: number;
  max_risk_usd: number;
  natural_pnl: number;
  limit_pnl: number;
  conviction_score: number;
  won: boolean;
}

export function exportLongOtmToExcel(opts: {
  instrument: string;
  guardrailMode: string;
  trades: LongOtmExcelTrade[];
}): void {
  const { instrument, guardrailMode, trades } = opts;
  if (!trades.length) return;
  const sorted = [...trades].sort((a, b) => a.date.localeCompare(b.date));
  let cumNat = 0;
  let cumCob = 0;
  const rows = sanitizeRows(sorted.map((t, idx) => {
    cumNat += t.natural_pnl;
    cumCob += t.limit_pnl;
    return {
      "#": idx + 1,
      Date: t.date,
      Direction: t.direction,
      Setup: t.setup_label,
      Contract: t.contract,
      "Entry CST": t.entry_time_cst,
      "Exit CST": t.exit_time_cst,
      "Exit Reason": t.exit_reason,
      "Spot Entry": safeNum(t.spot_entry, 2),
      "Spot Exit": safeNum(t.spot_exit, 2),
      "Entry Px ($)": safeNum(t.entry_price, 2),
      "Exit Px ($)": safeNum(t.exit_value, 2),
      "Max Risk ($)": safeNum(t.max_risk_usd, 2),
      "Conviction": t.conviction_score,
      "Strict Nat P&L ($)": safeNum(t.natural_pnl, 2),
      "Limit P&L ($)": safeNum(t.limit_pnl, 2),
      "Cum Nat P&L ($)": Math.round(cumNat * 100) / 100,
      "Cum Limit P&L ($)": Math.round(cumCob * 100) / 100,
      Result: t.won ? "WIN" : "LOSS",
    };
  }));
  const wb = XLSX.utils.book_new();
  const ws = XLSX.utils.json_to_sheet(rows);
  XLSX.utils.book_append_sheet(wb, ws, "Long OTM Trades");
  const startDate = sorted[0].date;
  const endDate = sorted[sorted.length - 1].date;
  XLSX.writeFile(
    wb,
    `long_otm_${instrument.toLowerCase()}_${guardrailMode.toLowerCase()}_${startDate}_to_${endDate}.xlsx`
  );
}
