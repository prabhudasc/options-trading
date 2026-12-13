import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LiveLast5MinsPage from "../page";
import type { Last5mLiveResponse } from "@/types/market";

const MOCK_LIVE: Last5mLiveResponse = {
  ticker: "SPX",
  timestamp: "2026-12-08T20:56:05+00:00",
  time_cst: "14:56:05 CST",
  session_date: "2026-12-08",
  source: "LIVE_FEED",
  readiness: "ACTIONABLE",
  headline: "FIRE BEAR CALL SPREAD · 7270/7280C @ $0.75 (ACCEL)",
  subheadline: "SELL d-QUOTE WAVE (-4.20 pts in 14:55 bar · ACCEL) — Sell 10-Wide +5pt OTM BEAR CALL SPREAD.",
  minutes_to_trigger: 0,
  spot: 7262.0,
  vix: 17.5,
  vix1d: 14.2,
  is_contango: true,
  is_month_end: false,
  spot_1449: 7270.0,
  spot_1454: 7266.2,
  spot_1456: 7262.0,
  moc_pre_pts: -3.8,
  bar55_pts: -4.2,
  bar55_threshold_pts: 2.0,
  min_credit_limit: 0.2,
  dquote_type: "ACCEL",
  day_open: 7275.0,
  net_gex: 12e9,
  triple_conflict: false,
  triple_conflict_mode: "STEP_OUT_10PT",
  gates: [
    { key: "clock", label: "14:55 d-Quote → 14:56 Trigger", status: "PASS", value: "14:56:05 CST", detail: "Active" },
    { key: "anchor_1454", label: "14:54 Close / 14:55 Open Anchor", status: "PASS", value: "7266.20", detail: "Locked" },
    { key: "bar55", label: "|14:55 d-Quote Bar| ≥ ±2.0 pts", status: "PASS", value: "-4.20 pts", detail: "Sell wave" },
    { key: "min_credit", label: "10w +5pt OTM Credit ≥ $0.20", status: "PASS", value: "$0.75 Lim", detail: "Qualified" },
    { key: "dquote_type", label: "d-Quote Regime Tag (Info)", status: "PASS", value: "ACCEL (MOC -3.8p)", detail: "Accel" },
    { key: "triple_conflict", label: "Triple-Conflict Guard (Opt A)", status: "PASS", value: "CLEAR (+5pt · +12.0B)", detail: "Clear" },
  ],
  signal: {
    status: "SIGNAL_FIRED",
    session_date: "2026-12-08",
    triggered_time_cst: "14:56:05 CST",
    headline: "FIRE BEAR CALL SPREAD · 7270/7280C @ $0.75 (ACCEL)",
    detail: "Hold 4m to 15:00 CST European cash settlement.",
    spot_1449: 7270.0,
    spot_1454: 7266.2,
    spot_1456: 7262.0,
    moc_pre_pts: -3.8,
    bar55_pts: -4.2,
    bar55_threshold_pts: 2.0,
    dquote_type: "ACCEL",
    direction: "BEAR_CALL_SPREAD",
    right: "C",
    expiration: "2026-12-08",
    short_strike: 7270,
    long_strike: 7280,
    wing_width: 10,
    otm_cushion_pts: 5,
    credit_mid: 0.8,
    credit_limit: 0.75,
    credit_natural: 0.65,
    net_credit_contract: 72.4,
    max_risk_contract: 927.6,
    breakeven: 7270.75,
    catastrophe_sl_debit: 2.25,
    order_ticket_text: "LAST 5M d-QUOTE (+5pt OTM) BEAR CALL 1x SPX 2026-12-08 • SELL 7270C / BUY 7280C (10-Wide) @ $0.75 Limit Credit",
    alt_otm0_spread: {
      label: "Alternate · 10-Wide OTM0 (79.9% WR · PF 1.86 · Higher Credit)",
      wing_width: 10,
      otm_cushion_pts: 0,
      short_strike: 7265,
      long_strike: 7275,
      right: "C",
      credit_mid: 1.45,
      credit_limit: 1.38,
      credit_natural: 1.3,
      net_credit_contract: 135.4,
      max_risk_contract: 864.6,
      breakeven: 7266.38,
      order_ticket_text: "LAST 5M d-QUOTE (OTM0) BEAR CALL 1x SPX 2026-12-08 • SELL 7265C / BUY 7275C (10-Wide) @ $1.38 Limit Credit",
    },
    settled_spot: null,
    settled_payout: null,
    settled_limit_pnl: null,
    settled_natural_pnl: null,
  },
  triggered_alert: null,
  webhooks_configured: true,
};

describe("LiveLast5MinsPage", () => {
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

  it("renders live 14:56 d-Quote telemetry, Primary +5pt OTM + Alt OTM0 cards, and Robinhood 2-leg checklist", async () => {
    render(<LiveLast5MinsPage />);

    await waitFor(() => {
      expect(screen.getByTestId("l5-primary-card")).toBeInTheDocument();
    });

    expect(screen.getByTestId("l5-primary-card")).toHaveTextContent("BEAR CALL SPREAD 7270/7280C");
    expect(screen.getByTestId("l5-primary-card")).toHaveTextContent("ACCEL");
    expect(screen.getByTestId("l5-primary-card")).toHaveTextContent("95.5% WR · PF 6.92");
    expect(screen.getByTestId("l5-alt-card")).toHaveTextContent("BEAR CALL 7265/7275C");
    expect(screen.getByText("Triple-Conflict Guard (Opt A)")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("l5-primary-legs-toggle"));
    const checklist = screen.getByTestId("l5-primary-rh-checklist");
    expect(checklist).toHaveTextContent("Bear Call Credit Spread");
    expect(checklist).toHaveTextContent("NET CREDIT");
    expect(checklist).toHaveTextContent("7270");
    expect(checklist).toHaveTextContent("7280");
  });
});
