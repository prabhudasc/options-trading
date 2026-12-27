import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LiveMiddayButterflyPage from "@/app/midday-butterfly/page";
import { NAV_SECTIONS } from "@/config/navigation";

vi.mock("@/context/MarketStreamContext", () => ({
  useMarketStreamContext: () => ({
    ticker: "SPX",
    marketState: null,
    candles: [],
    positions: [],
    alerts: [],
    health: null,
    status: "connected",
  }),
}));

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const MOCK_FLY_LIVE = {
  ticker: "SPX",
  timestamp: "2026-12-07T18:01:00Z",
  time_cst: "12:01:00 CST",
  session_date: "2026-12-07",
  source: "LIVE_FEED",
  readiness: "ACTIONABLE",
  headline: "ACTIONABLE — Sell 20-Wide ATM Iron Butterfly",
  subheadline: "POS_GEX + Contango aligned at 12:00 CST. Hold to 15:00 CST European cash settlement.",
  entry_time_cst: "12:00",
  minutes_to_entry: -1,
  spot: 6001.2,
  net_gex: 510000000,
  call_wall: 6025.0,
  put_wall: 5975.0,
  gamma_flip: 5990.0,
  expected_move: 22.0,
  vix: 15.6,
  vix1d: 12.1,
  is_pos_gex: true,
  is_contango: true,
  gates: [
    {
      key: "clock",
      label: "Midday Entry Window",
      status: "PASS",
      value: "12:01 CST",
      detail: "Inside 12:00–12:05 CST window.",
    },
    {
      key: "gex",
      label: "Positive Dealer Gamma",
      status: "PASS",
      value: "POS GEX (+$510.0M)",
      detail: "Long-gamma dealers dampen afternoon moves.",
    },
  ],
  recommendation: {
    strategy: "IRON_BUTTERFLY",
    expiration: "2026-12-07",
    center_strike: 6000,
    long_call_strike: 6020,
    long_put_strike: 5980,
    wing_width: 20,
    short_call_bid: 6.9,
    short_call_ask: 7.1,
    short_call_mid: 7.0,
    short_put_bid: 6.9,
    short_put_ask: 7.1,
    short_put_mid: 7.0,
    long_call_bid: 0.95,
    long_call_ask: 1.05,
    long_call_mid: 1.0,
    long_put_bid: 0.95,
    long_put_ask: 1.05,
    long_put_mid: 1.0,
    credit_mid: 12.0,
    credit_limit: 11.85,
    credit_natural: 11.7,
    net_credit_contract: 1179.8,
    max_risk_contract: 820.2,
    reward_to_risk: 1.44,
    lower_breakeven: 5988.15,
    upper_breakeven: 6011.85,
    profit_zone_pts: 23.7,
    order_ticket_text: "IRON BUTTERFLY 1x SPX 2026-12-07 • BUY 5980P / SELL 6000P + SELL 6000C / BUY 6020C (20-Wide) @ $11.85 Limit Credit",
  },
  alt_width_recommendation: null,
  webhooks_configured: true,
  triggered_alert: {
    alert_id: 91,
    session_date: "2026-12-07",
    triggered_at: "2026-12-07T18:01:00Z",
    triggered_time_cst: "12:01:00 CST",
    ticker: "SPX",
    spot_at_trigger: 6001.2,
    net_gex: 510000000,
    vix: 15.6,
    vix1d: 12.1,
    primary_20w: {
      strategy: "IRON_BUTTERFLY",
      expiration: "2026-12-07",
      center_strike: 6000,
      long_call_strike: 6020,
      long_put_strike: 5980,
      wing_width: 20,
      short_call_bid: 6.9,
      short_call_ask: 7.1,
      short_call_mid: 7.0,
      short_put_bid: 6.9,
      short_put_ask: 7.1,
      short_put_mid: 7.0,
      long_call_bid: 0.95,
      long_call_ask: 1.05,
      long_call_mid: 1.0,
      long_put_bid: 0.95,
      long_put_ask: 1.05,
      long_put_mid: 1.0,
      credit_mid: 12.0,
      credit_limit: 11.85,
      credit_natural: 11.7,
      net_credit_contract: 1179.8,
      max_risk_contract: 820.2,
      reward_to_risk: 1.44,
      lower_breakeven: 5988.15,
      upper_breakeven: 6011.85,
      profit_zone_pts: 23.7,
      order_ticket_text: "IRON BUTTERFLY 20-Wide",
    },
    alt_15w: null,
    webhook_dispatched: true,
    settled_spot: null,
    settled_limit_pnl: null,
  },
};

describe("LiveMiddayButterflyPage", () => {
  it("registers Live, Simulated, and Historical Midday Butterfly in their own demarcated section", () => {
    const group = NAV_SECTIONS.find((sec) => sec.id === "midday-butterfly-group");
    expect(group).toBeDefined();
    expect(group?.dividerAfter).toBe(true);
    const items = group?.items ?? [];
    expect(items.map((i) => i.href)).toEqual([
      "/midday-butterfly",
      "/simulated-midday-butterfly",
      "/historical-midday-butterfly",
    ]);
    expect(items.map((i) => i.fullLabel)).toEqual([
      "Live Midday Butterfly",
      "Simulated Midday Butterfly",
      "Historical Midday Butterfly",
    ]);
  });

  it("renders strictly locked 20-Wide 12:00–12:15 CST playbook without 15-Wide alternate or editable controls", async () => {
    const audioCtxSpy = vi.fn();
    vi.stubGlobal("AudioContext", audioCtxSpy);

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/midday-butterfly/live")) {
        return { ok: true, json: async () => MOCK_FLY_LIVE };
      }
      throw new Error(`Unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<LiveMiddayButterflyPage />);

    await waitFor(() => {
      expect(screen.getByText(/ACTIONABLE — Sell 20-Wide ATM Iron Butterfly/i)).toBeInTheDocument();
    });

    const banner = screen.getByLabelText("Locked Live Midday Butterfly playbook criteria");
    expect(within(banner).getByText(/Strict Playbook Criteria Locked/i)).toBeInTheDocument();
    expect(within(banner).getByText(/20-Wide Only/i)).toBeInTheDocument();
    expect(within(banner).getByText(/Pack M3/i)).toBeInTheDocument();
    expect(within(banner).getByText(/12:00–12:15 CST/i)).toBeInTheDocument();
    expect(within(banner).getByText(/Hard Cutoff 12:15:00 CST/i)).toBeInTheDocument();

    expect(
      screen.getAllByText("Buy 5980P / Sell 6000P+C / Buy 6020C (20w)").length
    ).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("$11.85").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/20-Wide Midday Butterfly Alert Fired Today/i)).toBeInTheDocument();

    // Strictly NO 15-Wide alternate and NO editable wing/entry controls on Live screen
    expect(screen.queryByText(/Switch to 15-Wide/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Alternate 15-Wide Butterfly/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Butterfly entry time CST")).not.toBeInTheDocument();

    expect(
      fetchMock.mock.calls.some(([u]) => String(u).endsWith("/api/midday-butterfly/live?ticker=SPX"))
    ).toBe(true);
    expect(audioCtxSpy).toHaveBeenCalledTimes(1);
  });

  it("renders Post-Cutoff 12:15:00 CST lockout banner and never chimes without a pre-12:15 triggered_alert", async () => {
    const audioCtxSpy = vi.fn();
    vi.stubGlobal("AudioContext", audioCtxSpy);

    const postCutoff = {
      ...MOCK_FLY_LIVE,
      timestamp: "2026-12-07T18:15:00Z",
      time_cst: "12:15:00 CST",
      readiness: "POST_WINDOW",
      headline: "POST-CUTOFF (12:15 CST) — Alerts Locked",
      subheadline: "Snapshot at 12:15:00 CST is at or past the 12:15:00 CST hard cutoff — no alerts will trigger.",
      triggered_alert: null,
    };

    const fetchMock = vi.fn(async () => ({ ok: true, json: async () => postCutoff }));
    vi.stubGlobal("fetch", fetchMock);

    render(<LiveMiddayButterflyPage />);

    await waitFor(() => {
      expect(screen.getByText(/POST-CUTOFF \(12:15 CST\) — Alerts Locked/i)).toBeInTheDocument();
    });
    expect(screen.getByText(/Post-Cutoff \(12:15:00 CST Locked\):/i)).toBeInTheDocument();
    expect(audioCtxSpy).not.toHaveBeenCalled();
  });
});
