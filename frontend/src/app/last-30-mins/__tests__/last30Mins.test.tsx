import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LiveLast30MinsPage from "@/app/last-30-mins/page";
import { LAST30M_CONFIG_STORAGE_KEY } from "@/components/Last30mControlsBar";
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

const MOCK_LIVE_RESPONSE = {
  ticker: "SPX",
  timestamp: "2026-12-04T20:31:00Z",
  time_cst: "14:31:00 CST",
  session_date: "2026-12-04",
  source: "LIVE_FEED",
  readiness: "ACTIONABLE",
  headline: "ACTIONABLE — Sell BEAR CALL SPREAD",
  subheadline: "All gates aligned inside 14:30 CST window. Hold to 15:00 CST European cash settlement.",
  entry_time_cst: "14:30",
  minutes_to_entry: -1,
  spot: 6012.5,
  day_open: 5995.0,
  day_change_pts: 17.5,
  day_change_pct: 0.29,
  net_gex: 420000000,
  call_wall: 6025.0,
  put_wall: 5980.0,
  gamma_flip: 5998.0,
  expected_move: 24.5,
  vix: 15.8,
  vix1d: 12.6,
  is_contango: true,
  active_wall_name: "CALL_WALL",
  active_wall_level: 6025.0,
  active_wall_distance_pts: 12.5,
  active_wall_intact: true,
  bias_strategy: "BEAR_CALL_SPREAD",
  gates: [
    {
      key: "clock",
      label: "Entry Window",
      status: "PASS",
      value: "14:31 CST",
      detail: "Inside 14:30–14:35 CST execution window.",
    },
    {
      key: "wall_intact",
      label: "Call Wall Intact",
      status: "PASS",
      value: "6025.0 (+12.5 pts)",
      detail: "Spot has NOT breached Call Wall.",
    },
  ],
  recommendation: {
    strategy: "BEAR_CALL_SPREAD",
    right: "C",
    expiration: "2026-12-04",
    short_strike: 6020,
    long_strike: 6030,
    wing_width: 10,
    short_delta: 0.31,
    short_bid: 2.15,
    short_ask: 2.3,
    short_mid: 2.22,
    long_bid: 0.45,
    long_ask: 0.55,
    long_mid: 0.5,
    credit_mid: 1.72,
    credit_limit: 1.66,
    credit_natural: 1.6,
    net_credit_contract: 163.4,
    max_risk_contract: 836.6,
    return_on_risk_pct: 19.5,
    breakeven: 6021.66,
    distance_to_short_pts: 7.5,
    wall_level: 6025,
    wall_distance_pts: 12.5,
    order_ticket_text:
      "SELL TO OPEN 1x SPX 2026-12-04 6020C / BUY TO OPEN 1x 6030C @ $1.66 Limit Credit (Nat $1.60) • Hold to 15:00 CST Cash Settle",
  },
  alt_width_recommendation: {
    strategy: "BEAR_CALL_SPREAD",
    right: "C",
    expiration: "2026-12-04",
    short_strike: 6020,
    long_strike: 6025,
    wing_width: 5,
    short_delta: 0.31,
    short_bid: 2.15,
    short_ask: 2.3,
    short_mid: 2.22,
    long_bid: 0.95,
    long_ask: 1.05,
    long_mid: 1.0,
    credit_mid: 1.22,
    credit_limit: 1.16,
    credit_natural: 1.1,
    net_credit_contract: 113.4,
    max_risk_contract: 386.6,
    return_on_risk_pct: 29.3,
    breakeven: 6021.16,
    distance_to_short_pts: 7.5,
    wall_level: 6025,
    wall_distance_pts: 12.5,
    order_ticket_text:
      "SELL TO OPEN 1x SPX 2026-12-04 6020C / BUY TO OPEN 1x 6025C @ $1.16 Limit Credit (Nat $1.10) • Hold to 15:00 CST Cash Settle",
  },
  webhooks_configured: true,
  triggered_alert: {
    alert_id: 77,
    session_date: "2026-12-04",
    triggered_at: "2026-12-04T20:30:15Z",
    triggered_time_cst: "14:30:15 CST",
    ticker: "SPX",
    strategy: "BEAR_CALL_SPREAD",
    spot_at_trigger: 6012.5,
    day_open: 5995.0,
    day_change_pts: 17.5,
    net_gex: 420000000,
    wall_level: 6025.0,
    wall_distance_pts: 12.5,
    primary_10w: {
      strategy: "BEAR_CALL_SPREAD",
      right: "C",
      expiration: "2026-12-04",
      short_strike: 6020,
      long_strike: 6030,
      wing_width: 10,
      short_delta: 0.31,
      short_bid: 2.15,
      short_ask: 2.3,
      short_mid: 2.22,
      long_bid: 0.45,
      long_ask: 0.55,
      long_mid: 0.5,
      credit_mid: 1.72,
      credit_limit: 1.66,
      credit_natural: 1.6,
      net_credit_contract: 163.4,
      max_risk_contract: 836.6,
      return_on_risk_pct: 19.5,
      breakeven: 6021.66,
      distance_to_short_pts: 7.5,
      wall_level: 6025,
      wall_distance_pts: 12.5,
      order_ticket_text: "SELL 6020C / BUY 6030C",
    },
    alt_5w: {
      strategy: "BEAR_CALL_SPREAD",
      right: "C",
      expiration: "2026-12-04",
      short_strike: 6020,
      long_strike: 6025,
      wing_width: 5,
      short_delta: 0.31,
      short_bid: 2.15,
      short_ask: 2.3,
      short_mid: 2.22,
      long_bid: 0.95,
      long_ask: 1.05,
      long_mid: 1.0,
      credit_mid: 1.22,
      credit_limit: 1.16,
      credit_natural: 1.1,
      net_credit_contract: 113.4,
      max_risk_contract: 386.6,
      return_on_risk_pct: 29.3,
      breakeven: 6021.16,
      distance_to_short_pts: 7.5,
      wall_level: 6025,
      wall_distance_pts: 12.5,
      order_ticket_text: "SELL 6020C / BUY 6025C",
    },
    webhook_dispatched: true,
    settled_spot: null,
    settled_limit_pnl: null,
  },
};

describe("LiveLast30MinsPage", () => {
  it("registers Live Last 30 Mins and Historical Last 30 Mins sequentially under Live Desk", () => {
    const liveDesk = NAV_SECTIONS.find((sec) => sec.title === "Live Desk");
    expect(liveDesk).toBeDefined();
    const items = liveDesk?.items ?? [];
    const liveIdx = items.findIndex((i) => i.href === "/last-30-mins");
    const histIdx = items.findIndex((i) => i.href === "/historical-last-30-mins");
    expect(liveIdx).toBeGreaterThanOrEqual(0);
    expect(histIdx).toBe(liveIdx + 1);
    expect(items[liveIdx].label).toBe("Live Last 30 Mins");
    expect(items[histIdx].label).toBe("Historical Last 30 Mins");
  });

  it("renders live readiness + recommendation without running historical backtest, and syncs presets to localStorage", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/last30m/live")) {
        return { ok: true, json: async () => MOCK_LIVE_RESPONSE };
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<LiveLast30MinsPage />);

    await waitFor(() => {
      expect(screen.getByText(/ACTIONABLE — Sell BEAR CALL SPREAD/i)).toBeInTheDocument();
    });

    // Exact strike & credit recommendation card + Today's Triggered Alert card render
    expect(screen.getAllByText(/SELL 6020C \/ BUY 6030C/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("$1.66").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/14:30 CST Alert Fired Today/i)).toBeInTheDocument();
    expect(screen.getByText(/Gmail \/ Webhook Sent/i)).toBeInTheDocument();
    expect(screen.getByText(/Alternate 5-Wide Ticket/i)).toBeInTheDocument();
    expect(screen.getByText(/Switch to 5-Wide/i)).toBeInTheDocument();

    // Must NOT call historical backtest endpoint from Live page
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("/api/last30m/backtest"))).toBe(false);

    // Switching to 5-Wide and 14:25 CST persists synced config to localStorage
    fireEvent.click(screen.getByRole("button", { name: "5-Wide (~$1.10–$1.30)" }));
    const entrySelect = screen.getByLabelText("Entry time CST") as HTMLSelectElement;
    expect(entrySelect.value).toBe("14:30");
    fireEvent.change(entrySelect, { target: { value: "14:25" } });

    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(
          ([u]) =>
            String(u).includes("/api/last30m/live") &&
            String(u).includes("wing_width=5") &&
            String(u).includes("entry_time_cst=14%3A25")
        )
      ).toBe(true);
    });

    const stored = JSON.parse(window.localStorage.getItem(LAST30M_CONFIG_STORAGE_KEY) || "{}");
    expect(stored.wingWidth).toBe(5);
    expect(stored.entryTime).toBe("14:25");
  });
});
