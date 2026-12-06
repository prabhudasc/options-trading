import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LiveLast30MinsPage from "@/app/last-30-mins/page";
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
  alt_width_recommendation: null,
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
    alt_5w: null,
    webhook_dispatched: true,
    settled_spot: null,
    settled_limit_pnl: null,
  },
};

describe("LiveLast30MinsPage", () => {
  it("registers Live, Simulated, and Historical Last 30 Mins sequentially under Live Desk", () => {
    const liveDesk = NAV_SECTIONS.find((sec) => sec.title === "Live Desk");
    expect(liveDesk).toBeDefined();
    const items = liveDesk?.items ?? [];
    const liveIdx = items.findIndex((i) => i.href === "/last-30-mins");
    const simIdx = items.findIndex((i) => i.href === "/simulated-last-30-mins");
    const histIdx = items.findIndex((i) => i.href === "/historical-last-30-mins");
    expect(liveIdx).toBeGreaterThanOrEqual(0);
    expect(simIdx).toBe(liveIdx + 1);
    expect(histIdx).toBe(simIdx + 1);
    expect(items[liveIdx].label).toBe("Live Last 30 Mins");
    expect(items[simIdx].label).toBe("Simulated Last 30 Mins");
    expect(items[histIdx].label).toBe("Historical Last 30 Mins");
  });

  it("renders strictly locked 10-Wide Strategy H criteria without 5-Wide alternate or editable Historical overrides", async () => {
    const audioCtxSpy = vi.fn();
    vi.stubGlobal("AudioContext", audioCtxSpy);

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

    // Strict locked criteria strip renders clearly
    const criteriaBanner = screen.getByLabelText("Locked Live Last 30 Mins alert criteria");
    expect(within(criteriaBanner).getByText(/Strict Alert Criteria Locked/i)).toBeInTheDocument();
    expect(within(criteriaBanner).getByText(/25–35Δ Strategy H/i)).toBeInTheDocument();
    expect(within(criteriaBanner).getByText(/10-Wide Only/i)).toBeInTheDocument();
    expect(within(criteriaBanner).getByText(/Hard Cutoff 14:35:00 CST/i)).toBeInTheDocument();
    expect(within(criteriaBanner).getByText(/Hold to 15:00 CST Cash Settle/i)).toBeInTheDocument();

    // Exact 10-Wide ticket + Today's Triggered Alert card render
    expect(screen.getAllByText(/SELL 6020C \/ BUY 6030C/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("$1.66").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/10-Wide Strategy H Alert Fired Today/i)).toBeInTheDocument();
    expect(screen.getByText(/Gmail \/ Webhook Sent/i)).toBeInTheDocument();

    // Strictly NO 5-Wide alternate and NO editable controls bar on Live screen
    expect(screen.queryByText(/Alternate 5-Wide Ticket/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Switch to 5-Wide/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Entry time CST")).not.toBeInTheDocument();

    // Clean locked endpoint call (no historical query overrides) & no backtest call
    expect(
      fetchMock.mock.calls.some(([u]) => String(u).endsWith("/api/last30m/live?ticker=SPX"))
    ).toBe(true);
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("/api/last30m/backtest"))).toBe(false);

    // Chime fired once for valid pre-14:35:00 CST live backend alert
    expect(audioCtxSpy).toHaveBeenCalledTimes(1);
  });

  it("renders Post-Cutoff 14:35:00 CST lockout banner and never plays alert chime without a pre-14:35 triggered_alert", async () => {
    const audioCtxSpy = vi.fn();
    vi.stubGlobal("AudioContext", audioCtxSpy);

    const postCutoffPayload = {
      ...MOCK_LIVE_RESPONSE,
      timestamp: "2026-12-04T20:35:00Z",
      time_cst: "14:35:00 CST",
      readiness: "POST_WINDOW",
      headline: "POST-CUTOFF (14:35 CST) — Alerts Locked",
      subheadline:
        "Snapshot at 14:35:00 CST is at or past the 14:35:00 CST hard cutoff — no alerts will trigger.",
      triggered_alert: null,
    };

    const fetchMock = vi.fn(async () => ({
      ok: true,
      json: async () => postCutoffPayload,
    }));
    vi.stubGlobal("fetch", fetchMock);

    render(<LiveLast30MinsPage />);

    await waitFor(() => {
      expect(screen.getByText(/POST-CUTOFF \(14:35 CST\) — Alerts Locked/i)).toBeInTheDocument();
    });

    expect(screen.getByText(/Post-Cutoff \(14:35:00 CST Locked\):/i)).toBeInTheDocument();
    expect(audioCtxSpy).not.toHaveBeenCalled();
  });
});
