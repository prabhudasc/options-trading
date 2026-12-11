import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LiveLast10MinsPage from "../page";
import type { Last10mLiveResponse } from "@/types/market";

const MOCK_LIVE: Last10mLiveResponse = {
  ticker: "SPX",
  timestamp: "2026-12-08T20:51:05+00:00",
  time_cst: "14:51:05 CST",
  session_date: "2026-12-08",
  source: "LIVE_FEED",
  readiness: "ACTIONABLE",
  headline: "MOC BUY WAVE (+5.50 pts) → BULL PUT 7260/7250P (10w)",
  subheadline: "Option A passed • 3.0× SL $5.70 • Hold 9m to 15:00 CST cash settle.",
  minutes_to_trigger: 0,
  spot: 7260.5,
  vix: 17.5,
  vix1d: 14.2,
  is_contango: true,
  is_month_end: false,
  spot_1449: 7255.0,
  spot_1451: 7260.5,
  moc_shock_pts: 5.5,
  shock_threshold_pts: 3.5,
  gates: [
    { key: "month_end", label: "Not Month-End Rebalance", status: "PASS", value: "Normal Day", detail: "Clear" },
    { key: "contango", label: "VIX Term Structure (VIX1D < VIX)", status: "PASS", value: "14.2 vs 17.5", detail: "Contango" },
    { key: "clock", label: "14:49 Base → 14:51 Trigger", status: "PASS", value: "14:51:05 CST", detail: "Active" },
    { key: "shock", label: "|14:51 − 14:49 Shock| ≥ ±3.5 pts", status: "PASS", value: "+5.50 pts", detail: "Buy wave" },
  ],
  signal: {
    status: "SIGNAL_FIRED",
    session_date: "2026-12-08",
    triggered_time_cst: "14:51:05 CST",
    spot_1449: 7255.0,
    spot_1451: 7260.5,
    moc_shock_pts: 5.5,
    shock_threshold_pts: 3.5,
    direction: "BULL_PUT_SPREAD",
    right: "P",
    expiration: "2026-12-08",
    short_strike: 7260,
    long_strike: 7250,
    wing_width: 10,
    credit_mid: 2.0,
    credit_limit: 1.9,
    credit_natural: 1.8,
    net_credit_contract: 187.4,
    max_risk_contract: 812.6,
    breakeven: 7258.1,
    catastrophe_sl_debit: 5.7,
    catastrophe_sl_note: "3.0× SL @ $5.70",
    order_ticket_text: "POST-MOC BULL PUT 1x SPX 2026-12-08 • SELL 7260P / BUY 7250P (10-Wide) @ $1.90 Limit Credit",
    headline: "MOC BUY WAVE (+5.50 pts) → BULL PUT 7260/7250P (10w)",
    detail: "Hold 9m to 15:00 CST.",
    settled_spot: null,
    settled_limit_pnl: null,
    settled_natural_pnl: null,
    is_win: null,
    conservative_otm: {
      label: "CONSERVATIVE (+5pt OTM)",
      otm_cushion_pts: 5,
      short_strike: 7255,
      long_strike: 7245,
      wing_width: 10,
      credit_mid: 1.0,
      credit_limit: 0.95,
      credit_natural: 0.85,
      net_credit_contract: 92.4,
      max_risk_contract: 907.6,
      breakeven: 7254.05,
      order_ticket_text: "POST-MOC CONSERVATIVE (+5pt OTM) BULL PUT 1x SPX 2026-12-08 • SELL 7255P / BUY 7245P @ $0.95 Limit",
      settled_limit_pnl: null,
      settled_natural_pnl: null,
      is_win: null,
    },
  },
  triggered_alert: null,
  webhooks_configured: true,
};

describe("LiveLast10MinsPage", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockResolvedValue({ ok: true, json: async () => MOCK_LIVE });
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it("renders live Post-MOC shock telemetry, Primary ATM + Conservative +5pt OTM cards, and 2-leg checklist", async () => {
    render(<LiveLast10MinsPage />);

    await waitFor(() => {
      expect(screen.getByTestId("l10-shock-val")).toBeInTheDocument();
    });

    expect(screen.getByTestId("l10-readiness-badge")).toHaveTextContent("ACTIONABLE");
    expect(screen.getByTestId("l10-shock-val")).toHaveTextContent("+5.50 pts");
    expect(screen.getByTestId("l10-primary-card")).toHaveTextContent("BULL PUT SPREAD 7260/7250P");
    expect(screen.getByTestId("l10-alt-card")).toHaveTextContent("BULL PUT 7255/7245P");

    fireEvent.click(screen.getByTestId("l10-primary-legs-toggle"));
    const checklist = screen.getByTestId("l10-primary-rh-checklist");
    expect(checklist).toHaveTextContent("Bull Put Credit Spread");
    expect(checklist).toHaveTextContent("NET CREDIT");
    expect(checklist).toHaveTextContent("7260");
    expect(checklist).toHaveTextContent("7250");
  });
});
