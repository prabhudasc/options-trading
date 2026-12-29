import * as XLSX from "xlsx-js-style";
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
  const tradeRows = trades.map((t) => {
    const base: Record<string, string | number> = {
      Date: t.date,
      Strategy: t.strategy_label || t.strategy_id,
      Direction: t.direction,
      Side: t.order_side,
      "Entry (CST)": t.entry_time_cst,
      "Exit (CST)": t.exit_time_cst,
      Contract: t.contract,
      "Spot Entry": Number(t.spot_entry.toFixed(2)),
      "Spot Exit": Number(t.spot_exit.toFixed(2)),
      "Entry Price": Number(t.entry_price.toFixed(2)),
      "Exit Value": Number(t.exit_value.toFixed(2)),
      "Max Risk ($)": Number(t.max_risk_contract.toFixed(2)),
      "Limit P&L ($)": Number(t.limit_pnl.toFixed(2)),
      "Natural P&L ($)": Number(t.natural_pnl.toFixed(2)),
      "Exit Reason": t.exit_reason,
      Result: t.natural_pnl > 0 ? "WIN" : "LOSS",
    };
    if (includeBalanceColumns) {
      base["Monthly Balance ($)"] =
        t.monthly_balance_nat !== undefined ? Number(t.monthly_balance_nat.toFixed(2)) : "";
      base["Cumulative Balance ($)"] =
        t.cumulative_balance_nat !== undefined ? Number(t.cumulative_balance_nat.toFixed(2)) : "";
    }
    base["Notes"] = t.detail_note || "";
    return base;
  });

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
  const stratRows = Array.from(stratMap.values())
    .sort((a, b) => b.nat - a.nat)
    .map((s) => ({
      Strategy: s.label,
      Trades: s.n,
      Wins: s.wins,
      "Win Rate (%)": Number(((s.wins / s.n) * 100).toFixed(1)),
      "Natural P&L ($)": Number(s.nat.toFixed(2)),
      "Limit P&L ($)": Number(s.lim.toFixed(2)),
      "Profit Factor": s.gl > 0 ? Number((s.gp / s.gl).toFixed(2)) : s.gp > 0 ? 99.9 : 0,
      "Avg Risk ($)": Number((s.sumRisk / s.n).toFixed(0)),
      "Max Risk ($)": Number(s.maxRisk.toFixed(0)),
    }));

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
