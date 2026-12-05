import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LiveMiddayButterflyPage from "@/app/midday-butterfly/page";
import { MIDDAY_BUTTERFLY_STORAGE_KEY } from "@/components/MiddayButterflyControlsBar";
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
  alt_width_recommendation: {
    strategy: "IRON_BUTTERFLY",
    expiration: "2026-12-07",
    center_strike: 6000,
    long_call_strike: 6015,
    long_put_strike: 5985,
    wing_width: 15,
    short_call_bid: 6.9,
    short_call_ask: 7.1,
    short_call_mid: 7.0,
    short_put_bid: 6.9,
    short_put_ask: 7.1,
    short_put_mid: 7.0,
    long_call_bid: 1.7,
    long_call_ask: 1.8,
    long_call_mid: 1.75,
    long_put_bid: 1.7,
    long_put_ask: 1.8,
    long_put_mid: 1.75,
    credit_mid: 10.5,
    credit_limit: 10.35,
    credit_natural: 10.2,
    net_credit_contract: 1029.8,
    max_risk_contract: 470.2,
    reward_to_risk: 2.19,
    lower_breakeven: 5989.65,
    upper_breakeven: 6010.35,
    profit_zone_pts: 20.7,
    order_ticket_text: "IRON BUTTERFLY 15-Wide",
  },
  webhooks_configured: true,
  triggered_alert: null,
};

describe("LiveMiddayButterflyPage", () => {
  it("registers Live, Simulated, and Historical Midday Butterfly under Live Desk", () => {
    const liveDesk = NAV_SECTIONS.find((sec) => sec.title === "Live Desk");
    const items = liveDesk?.items ?? [];
    const liveIdx = items.findIndex((i) => i.href === "/midday-butterfly");
    const simIdx = items.findIndex((i) => i.href === "/simulated-midday-butterfly");
    const histIdx = items.findIndex((i) => i.href === "/historical-midday-butterfly");
    expect(liveIdx).toBeGreaterThanOrEqual(0);
    expect(simIdx).toBe(liveIdx + 1);
    expect(histIdx).toBe(simIdx + 1);
    expect(items[liveIdx].label).toBe("Live Midday Butterfly");
    expect(items[simIdx].label).toBe("Simulated Midday Butterfly");
    expect(items[histIdx].label).toBe("Historical Midday Butterfly");
  });

  it("renders live readiness, 4-leg butterfly ticket, and syncs 15-Wide switch to localStorage", async () => {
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

    expect(screen.getByText("5980P / 6000P+C / 6020C")).toBeInTheDocument();
    expect(screen.getByText("$11.85")).toBeInTheDocument();
    expect(screen.getByText(/Switch to 15-Wide/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Switch to 15-Wide/i }));
    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(([u]) => String(u).includes("wing_width=15"))
      ).toBe(true);
    });
    const stored = JSON.parse(window.localStorage.getItem(MIDDAY_BUTTERFLY_STORAGE_KEY) || "{}");
    expect(stored.wingWidth).toBe(15);
  });
});
