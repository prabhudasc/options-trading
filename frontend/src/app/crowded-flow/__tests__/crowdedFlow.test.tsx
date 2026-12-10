import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LiveCrowdedFlowPage from "../page";
import type { CrowdedFlowLiveResponse } from "@/types/market";

const MOCK_LIVE: CrowdedFlowLiveResponse = {
  ticker: "SPX",
  timestamp: "2026-12-07T18:00:10+00:00",
  time_cst: "12:00:10 CST",
  session_date: "2026-12-07",
  source: "LIVE_FEED",
  readiness: "ACTIONABLE",
  headline: "ACTIONABLE — FADE BEAR CALL SPREAD (+3,250 Δ OFI)",
  subheadline: "Extreme crowded single-leg sweeps detected! Sell 7415/7425C @ $1.10 Lim · Hold to 15:00 CST.",
  window_start_cst: "11:30",
  window_end_cst: "14:15",
  minutes_to_window: 0,
  spot: 7400.25,
  vix: 16.4,
  vix1d: 11.9,
  aggr_ofi_15m: 3250,
  ofi_threshold: 2500,
  kyles_lambda: 4.85,
  amihud: 1.12,
  markout_1m: -0.04,
  atm_net_qi: 0.19,
  atm_mp_edge_abs: 0.028,
  warmup_minutes: 30,
  flow_feed_active: true,
  last_flow_sync_cst: "12:00:08 CST",
  gates: [
    { key: "clock", label: "Entry Window (11:30–14:15 CST)", status: "PASS", value: "12:00:10 CST", detail: "Active" },
    { key: "warmup", label: "OPRA Single-Leg Flow Feed", status: "PASS", value: "30m buffered", detail: "Streaming" },
    { key: "ofi", label: "|15m Aggr Delta OFI| ≥ 2,500", status: "PASS", value: "+3,250 Δ", detail: "Passed" },
    { key: "spread", label: "Liquid 15pt OTM 10-Wide Credit", status: "PASS", value: "$1.10 Lim", detail: "7415/7425C" },
    { key: "lambda", label: "Kyle's Lambda (λ ≤ 8 Pinning)", status: "PASS", value: "λ 4.85", detail: "Calm pinning" },
  ],
  primary_recommendation: {
    label: "STANDARD (15pt OTM · 91.7% WR)",
    direction: "BEAR_CALL_SPREAD",
    right: "C",
    expiration: "2026-12-07",
    otm_distance_pts: 15,
    short_strike: 7415,
    long_strike: 7425,
    wing_width: 10,
    short_bid: 1.7,
    short_ask: 1.8,
    short_mid: 1.75,
    short_delta: 0.15,
    long_bid: 0.55,
    long_ask: 0.65,
    long_mid: 0.6,
    credit_mid: 1.15,
    credit_limit: 1.1,
    credit_natural: 1.05,
    net_credit_contract: 107.4,
    max_risk_contract: 892.6,
    return_on_risk_pct: 12.0,
    breakeven: 7416.1,
    distance_to_short_pts: 14.75,
    order_ticket_text:
      "CROWDED-FLOW FADE BEAR CALL 1x SPX 2026-12-07 • SELL 7415C / BUY 7425C (10-Wide, 15pt OTM) @ $1.10 Limit Credit",
  },
  conservative_alt_recommendation: {
    label: "CONSERVATIVE (20pt OTM · λ ≤ 8 · 96.4% WR)",
    direction: "BEAR_CALL_SPREAD",
    right: "C",
    expiration: "2026-12-07",
    otm_distance_pts: 20,
    short_strike: 7420,
    long_strike: 7430,
    wing_width: 10,
    short_bid: 1.0,
    short_ask: 1.1,
    short_mid: 1.05,
    short_delta: 0.09,
    long_bid: 0.3,
    long_ask: 0.4,
    long_mid: 0.35,
    credit_mid: 0.7,
    credit_limit: 0.65,
    credit_natural: 0.6,
    net_credit_contract: 62.4,
    max_risk_contract: 937.6,
    return_on_risk_pct: 6.7,
    breakeven: 7420.65,
    distance_to_short_pts: 19.75,
    order_ticket_text:
      "CROWDED-FLOW FADE BEAR CALL 1x SPX 2026-12-07 • SELL 7420C / BUY 7430C (10-Wide, 20pt OTM) @ $0.65 Limit Credit",
  },
  triggered_alert: null,
  recent_bars: [
    {
      time_epoch: 1796666400,
      time_cst: "12:00 CST",
      spot: 7400.25,
      aggr_ofi_1m: 280,
      aggr_ofi_15m: 3250,
      sl_ofi_15m: 3600,
      kyles_lambda: 4.85,
      amihud: 1.12,
      markout_1m: -0.04,
      atm_net_qi: 0.19,
      sl_contracts: 950,
      cob_contracts: 380,
    },
  ],
  webhooks_configured: true,
};

describe("LiveCrowdedFlowPage", () => {
  const fetchMock = vi.fn();
  const writeTextMock = vi.fn().mockResolvedValue(undefined);

  beforeEach(() => {
    fetchMock.mockResolvedValue({
      ok: true,
      json: async () => MOCK_LIVE,
    });
    vi.stubGlobal("fetch", fetchMock);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: writeTextMock },
      configurable: true,
    });
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it("renders microstructure telemetry, Primary 15pt OTM + Conservative 20pt OTM cards, copy button, and 2-leg Robinhood checklist", async () => {
    render(<LiveCrowdedFlowPage />);

    await waitFor(() => {
      expect(screen.getByTestId("cf-live-ofi15")).toBeInTheDocument();
    });

    expect(screen.getByTestId("crowded-flow-readiness-badge")).toHaveTextContent("ACTIONABLE");
    expect(screen.getByTestId("cf-live-ofi15")).toHaveTextContent("+3,250");
    expect(screen.getByTestId("cf-live-lambda")).toHaveTextContent("4.85");

    // Both Primary (15pt OTM) and Conservative Alt (20pt OTM) cards rendered
    const primaryCard = screen.getByTestId("cf-primary-card");
    expect(primaryCard).toHaveTextContent("BEAR CALL SPREAD 7415/7425C");
    expect(primaryCard).toHaveTextContent("15pt OTM");

    const altCard = screen.getByTestId("cf-alt-card");
    expect(altCard).toHaveTextContent("BEAR CALL SPREAD 7420/7430C");
    expect(altCard).toHaveTextContent("20pt OTM");

    // Copy Primary Ticket
    fireEvent.click(screen.getByTestId("cf-primary-copy-btn"));
    expect(writeTextMock).toHaveBeenCalledWith(MOCK_LIVE.primary_recommendation?.order_ticket_text);

    // Expand Robinhood 2-Leg Checklist on Primary card
    fireEvent.click(screen.getByTestId("cf-primary-legs-toggle"));
    const checklist = screen.getByTestId("cf-primary-rh-checklist");
    expect(checklist).toHaveTextContent("Bear Call Credit Spread");
    expect(checklist).toHaveTextContent("NET CREDIT");
    expect(checklist).toHaveTextContent("7415");
    expect(checklist).toHaveTextContent("7425");
  });
});
