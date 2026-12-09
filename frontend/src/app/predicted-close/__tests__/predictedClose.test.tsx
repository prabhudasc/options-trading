import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PredictedClosePricePage from "../page";
import type {
  PredictedCloseDayResponse,
  PredictedCloseHistoryResponse,
} from "@/types/market";

const MOCK_DAY: PredictedCloseDayResponse = {
  ticker: "SPX",
  date: "2026-12-08",
  is_today: true,
  source: "RECORDED_LIVE",
  phase: "SETTLED",
  current_time_cst: "15:55:00 CST",
  minutes_to_window: null,
  available_dates: ["2026-12-08", "2026-12-07"],
  preview: null,
  post_moc: {
    status: "SETTLED",
    session_date: "2026-12-08",
    triggered_time_cst: "14:51 CST",
    spot_1449: 7260.2,
    spot_1451: 7255.4,
    moc_shock_pts: -4.8,
    shock_threshold_pts: 3.5,
    direction: "BEAR_CALL_SPREAD",
    right: "C",
    expiration: "2026-12-08",
    short_strike: 7260,
    long_strike: 7270,
    wing_width: 10,
    credit_mid: 2.05,
    credit_limit: 1.95,
    credit_natural: 1.8,
    net_credit_contract: 192.4,
    max_risk_contract: 807.6,
    breakeven: 7261.95,
    catastrophe_sl_debit: 5.85,
    catastrophe_sl_note: "3.0× Credit Catastrophe SL @ $5.85 mark",
    order_ticket_text:
      "POST-MOC BEAR CALL 1x SPX 2026-12-08 • SELL 7260C / BUY 7270C (10-Wide) @ $1.95 Limit Credit (Nat $1.80, Risk $808, 3.0× SL $5.85) • Hold 9m to 15:00 CST Cash Settle",
    headline: "MOC SELL WAVE (-4.80 pts) → BEAR CALL 7260/7270C (10w)",
    detail: "14:49:00 (7260.20) → 14:51:00 (7255.40) shock passed ±3.5 pt gate • 3.0× SL $5.85 • Hold 9m to 15:00 CST cash settle.",
    settled_spot: 7254.87,
    settled_limit_pnl: 192.4,
    settled_natural_pnl: 177.4,
    is_win: true,
    conservative_otm: {
      label: "CONSERVATIVE (+5pt OTM · 90.0% WR)",
      otm_cushion_pts: 5,
      short_strike: 7265,
      long_strike: 7275,
      wing_width: 10,
      credit_mid: 1.0,
      credit_limit: 0.95,
      credit_natural: 0.85,
      net_credit_contract: 92.4,
      max_risk_contract: 907.6,
      breakeven: 7265.95,
      order_ticket_text:
        "POST-MOC CONSERVATIVE (+5pt OTM) BEAR CALL 1x SPX 2026-12-08 • SELL 7265C / BUY 7275C (10-Wide) @ $0.95 Limit Credit (Nat $0.85, Risk $908) • Hold 9m to 15:00 CST Cash Settle",
      settled_limit_pnl: 92.4,
      settled_natural_pnl: 82.4,
      is_win: true,
    },
  },
  strike_profile: [
    { strike: 7255, net_gex: 612_000_000, role: "MAGNET" },
    { strike: 7260, net_gex: -2_548_000_000, role: "REPELLER" },
    { strike: 7265, net_gex: 543_000_000, role: "MAGNET" },
  ],
  summary: {
    rows_count: 2,
    first_predicted_close: 7259.1,
    latest_predicted_close: 7255.1,
    actual_close: 7254.87,
    first_diff_pts: -4.23,
    first_diff_pct: -0.0583,
    mean_abs_err_pts: 2.23,
    mean_abs_err_pct: 0.0307,
    naive_mean_abs_err_pts: 3.4,
    beat_spot_rate_pct: 100.0,
  },
  rows: [
    {
      time_epoch: 1796762700,
      time_cst: "14:45 CST",
      minutes_to_close: 15,
      spot: 7261.34,
      call_wall: 7255,
      put_wall: 7260,
      gamma_flip: 7264.1,
      net_gex: -810_000_000,
      expected_move: 8.0,
      vix: 21.59,
      vix1d: 19.27,
      primary_magnet_strike: 7255,
      primary_magnet_gex: 612_000_000,
      repeller_strike: 7260,
      repeller_gex: -2_548_000_000,
      predicted_close: 7259.1,
      predicted_low: 7253.9,
      predicted_high: 7264.3,
      gex_pull_pts: -2.24,
      confidence: "MEDIUM",
      actual_close: 7254.87,
      diff_pts: -4.23,
      diff_pct: -0.0583,
      naive_err_pts: 6.47,
      pred_err_pts: 4.23,
      beat_spot: true,
      regime_note: "Repeller at 7260 (below Flip → downward push)",
    },
    {
      time_epoch: 1796763540,
      time_cst: "14:59 CST",
      minutes_to_close: 1,
      spot: 7255.15,
      call_wall: 7255,
      put_wall: 7260,
      gamma_flip: 7264.1,
      net_gex: -600_000_000,
      expected_move: 5.0,
      vix: 21.5,
      vix1d: 19.1,
      primary_magnet_strike: 7255,
      primary_magnet_gex: 612_000_000,
      repeller_strike: 7260,
      repeller_gex: -2_548_000_000,
      predicted_close: 7255.1,
      predicted_low: 7252.6,
      predicted_high: 7257.6,
      gex_pull_pts: -0.05,
      confidence: "MEDIUM",
      actual_close: 7254.87,
      diff_pts: -0.23,
      diff_pct: -0.0032,
      naive_err_pts: 0.28,
      pred_err_pts: 0.23,
      beat_spot: true,
      regime_note: "Balanced dealer gamma near close",
    },
  ],
};

const MOCK_HISTORY: PredictedCloseHistoryResponse = {
  ticker: "SPX",
  range_key: "3M",
  start_date: "2026-12-07",
  end_date: "2026-12-08",
  summary: {
    total_days: 2,
    mean_abs_err_pts: 3.1,
    median_abs_err_pts: 3.1,
    mean_abs_err_pct: 0.042,
    naive_mean_abs_err_pts: 4.5,
    edge_vs_spot_pts: 1.4,
    within_5pts_pct: 100.0,
    within_10pts_pct: 100.0,
    in_range_pct: 100.0,
    beat_spot_pct: 100.0,
    direction_accuracy_pct: 100.0,
    direction_sample_size: 2,
  },
  rows: [
    {
      date: "2026-12-08",
      spot_1445: 7261.34,
      call_wall: 7255,
      put_wall: 7260,
      gamma_flip: 7264.1,
      net_gex: -810_000_000,
      primary_magnet_strike: 7255,
      predicted_close: 7259.1,
      predicted_low: 7253.9,
      predicted_high: 7264.3,
      actual_close: 7254.87,
      diff_pts: -4.23,
      diff_pct: -0.0583,
      abs_err_pts: 4.23,
      abs_err_pct: 0.0583,
      naive_err_pts: 6.47,
      beat_spot: true,
      in_predicted_range: true,
      confidence: "MEDIUM",
    },
    {
      date: "2026-12-07",
      spot_1445: 7301.0,
      call_wall: 7305,
      put_wall: 7290,
      gamma_flip: 7295.0,
      net_gex: 4_500_000_000,
      primary_magnet_strike: 7305,
      predicted_close: 7303.0,
      predicted_low: 7298.0,
      predicted_high: 7308.0,
      actual_close: 7304.97,
      diff_pts: 1.97,
      diff_pct: 0.027,
      abs_err_pts: 1.97,
      abs_err_pct: 0.027,
      naive_err_pts: 3.97,
      beat_spot: true,
      in_predicted_range: true,
      confidence: "HIGH",
    },
  ],
};

describe("PredictedClosePricePage", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockImplementation(async (url: RequestInfo | URL) => {
      const s = String(url);
      if (s.includes("/api/predicted-close/history")) {
        return { ok: true, json: async () => MOCK_HISTORY };
      }
      return { ok: true, json: async () => MOCK_DAY };
    });
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it("renders 14:45–15:00 CST minute table, spotlight KPIs, and drills into a date from the multi-day scorecard", async () => {
    render(<PredictedClosePricePage />);

    await waitFor(() => {
      expect(screen.getByTestId("predicted-close-minute-table")).toBeInTheDocument();
    });

    // Verify spotlight KPIs & required columns
    expect(screen.getByTestId("hero-predicted-close")).toHaveTextContent("7259.10");
    expect(screen.getByTestId("hero-actual-close")).toHaveTextContent("7254.87");
    expect(screen.getByTestId("hero-diff-pct")).toHaveTextContent("-0.058%");

    // Verify 14:51 CST Post-MOC Signal Card, 3.0x SL, settled P&L, and expandable 2-leg Robinhood checklist
    expect(screen.getByTestId("post-moc-signal-card")).toBeInTheDocument();
    expect(screen.getByTestId("post-moc-shock-value")).toHaveTextContent("-4.80 pts");
    expect(screen.getByTestId("post-moc-settled-pnl")).toHaveTextContent("+$192.4 Lim");
    expect(screen.getByTestId("post-moc-sl-level")).toHaveTextContent("SL $5.85");
    fireEvent.click(screen.getByTestId("post-moc-legs-toggle"));
    const rhChecklist = screen.getByTestId("post-moc-rh-checklist");
    expect(rhChecklist).toHaveTextContent("Bear Call Credit Spread");
    expect(rhChecklist).toHaveTextContent("7260");
    expect(rhChecklist).toHaveTextContent("7270");

    // Verify Conservative +5pt OTM Cushion alternate sub-card & its 2-leg checklist
    expect(screen.getByTestId("post-moc-conservative-card")).toBeInTheDocument();
    expect(screen.getByTestId("post-moc-otm-settled-pnl")).toHaveTextContent("+$92.4 Lim");
    fireEvent.click(screen.getByTestId("post-moc-otm-legs-toggle"));
    const otmChecklist = screen.getByTestId("post-moc-otm-rh-checklist");
    expect(otmChecklist).toHaveTextContent("7265");
    expect(otmChecklist).toHaveTextContent("7275");

    const minuteTable = screen.getByTestId("predicted-close-minute-table");
    expect(minuteTable).toHaveTextContent("Predicted Close Spot Price");
    expect(minuteTable).toHaveTextContent("Actual Close Spot Price");
    expect(minuteTable).toHaveTextContent("% Diff (Actual vs Predicted)");
    expect(minuteTable).toHaveTextContent("14:45 CST");
    expect(minuteTable).toHaveTextContent("14:59 CST");

    // Clicking historical row 2026-12-07 fetches that date
    const histTable = screen.getByTestId("predicted-close-history-table");
    fireEvent.click(histTable.querySelector("tbody tr:nth-child(2)") as HTMLTableRowElement);
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/api/predicted-close?ticker=SPX&date=2026-12-07"),
        expect.anything()
      );
    });

    // Switching history range to 1Y fetches ?range=1Y
    fireEvent.click(screen.getByRole("button", { name: "1Y" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/api/predicted-close/history?ticker=SPX&range=1Y"),
        expect.anything()
      );
    });
  });
});
