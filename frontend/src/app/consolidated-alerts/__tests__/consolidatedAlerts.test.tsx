import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ConsolidatedLiveAlertsPage from "../page";
import type { ConsolidatedLiveAlertsResponse } from "@/types/market";

const MOCK_RESPONSE: ConsolidatedLiveAlertsResponse = {
  session_date: "2026-12-07",
  timestamp: "2026-12-07T18:05:00+00:00",
  time_cst: "12:05:00 CST",
  ticker_filter: "ALL",
  spot: 7401.25,
  net_gex: 18_500_000_000,
  vix: 17.2,
  vix1d: 11.4,
  is_live_feed: true,
  desks: [
    {
      strategy_id: "LIVE_ALERTS",
      label: "Live Alerts",
      window_label: "08:30–15:00 CST",
      href: "/live-alerts",
      status: "FIRED",
      status_text: "OPEN (1)",
      detail: "1 open · 1 total today",
      fired_count: 1,
      active_count: 1,
    },
    {
      strategy_id: "GAMMA_FLIP",
      label: "Gamma-Flip Cross",
      window_label: "08:55–11:00 CST",
      href: "/gamma-flip",
      status: "PRE_ARMED",
      status_text: "PRE-ARMED (2.8 pts)",
      detail: "Approaching Flip 7398 (LONG_CALL)",
      fired_count: 0,
      active_count: 0,
    },
    {
      strategy_id: "MIDDAY_BUTTERFLY",
      label: "Midday Butterfly",
      window_label: "12:00–12:15 CST",
      href: "/midday-butterfly",
      status: "FIRED",
      status_text: "FIRED",
      detail: "ATM 7400 (20w) · 12:01:00 CST",
      fired_count: 1,
      active_count: 1,
    },
    {
      strategy_id: "WALL_BREAK",
      label: "Wall-Break",
      window_label: "12:30–14:30 CST",
      href: "/wall-break",
      status: "WAIT",
      status_text: "T-25m",
      detail: "GEX +$18.5B · CW 7420 / PW 7375",
      fired_count: 0,
      active_count: 0,
    },
    {
      strategy_id: "LAST_30_MINS",
      label: "Last 30 Mins",
      window_label: "14:30–14:32 CST",
      href: "/last-30-mins",
      status: "WAIT",
      status_text: "T-145m",
      detail: "GEX +$18.5B · Wall INTACT",
      fired_count: 0,
      active_count: 0,
    },
    {
      strategy_id: "POST_MOC",
      label: "Post-MOC 14:51",
      window_label: "14:51–14:53 CST",
      href: "/predicted-close",
      status: "WAIT",
      status_text: "T-166m",
      detail: "Locks 14:49 baseline · fires 14:51 ≥ ±3.5 pts",
      fired_count: 0,
      active_count: 0,
    },
  ],
  alerts: [
    {
      uid: "midday_butterfly:2026-12-07",
      strategy_id: "MIDDAY_BUTTERFLY",
      strategy_label: "Midday Butterfly",
      strategy_href: "/midday-butterfly",
      session_date: "2026-12-07",
      triggered_at: "2026-12-07T18:01:00+00:00",
      triggered_time_cst: "12:01:00 CST",
      ticker: "SPX",
      direction: "NEUTRAL",
      structure_label: "20-Wide ATM Iron Butterfly",
      status: "ACTIVE",
      status_detail: "Hold to 15:00 CST Cash Settle",
      spot_at_trigger: 7401.2,
      headline: "IRON FLY 7380P / 7400P+C / 7420C",
      order_ticket_text: "IRON BUTTERFLY 1x SPX BUY 7380P / SELL 7400P+C / BUY 7420C @ $12.60 Limit Credit",
      order_side: "CREDIT",
      robinhood_strategy_name: "Short Iron Butterfly",
      entry_price_label: "$12.60 Limit Credit (Nat $12.40)",
      max_risk_label: "$745 / ct (Max +$1,255)",
      exit_rule_label: "BE 7387.4–7412.6 · Hold to 15:00 CST",
      exit_price_label: null,
      live_pnl: null,
      live_pnl_pct: null,
      legs: [
        { action: "BUY", option_type: "PUT", strike: 7380, role: "Lower protective put wing" },
        { action: "SELL", option_type: "PUT", strike: 7400, role: "ATM short put body" },
        { action: "SELL", option_type: "CALL", strike: 7400, role: "ATM short call body" },
        { action: "BUY", option_type: "CALL", strike: 7420, role: "Upper protective call wing" },
      ],
      context_tags: ["SPX 7401.20", "GEX +$18.5B"],
    },
    {
      uid: "live_alerts:101",
      strategy_id: "LIVE_ALERTS",
      strategy_label: "Live Alerts",
      strategy_href: "/live-alerts",
      session_date: "2026-12-07",
      triggered_at: "2026-12-07T15:45:00+00:00",
      triggered_time_cst: "09:45:00 CST",
      ticker: "SPX",
      direction: "NEUTRAL",
      structure_label: "10-Wide Iron Condor",
      status: "OPEN",
      status_detail: "Hold to 15:00 CST Cash Settle",
      spot_at_trigger: 7652.5,
      headline: "SPX IC · 7615/7605P · 7690/7700C",
      order_ticket_text: "IRON CONDOR 1x SPX BUY 7605P / SELL 7615P • SELL 7690C / BUY 7700C @ $2.45 Credit",
      order_side: "CREDIT",
      robinhood_strategy_name: "Short Iron Condor",
      entry_price_label: "$2.45 Credit",
      max_risk_label: "$755 / ct",
      exit_rule_label: "Hold to 15:00 CST Cash Settle",
      exit_price_label: null,
      live_pnl: null,
      live_pnl_pct: null,
      legs: [
        { action: "BUY", option_type: "PUT", strike: 7605, role: "Lower protective put wing" },
        { action: "SELL", option_type: "PUT", strike: 7615, role: "Short put (inner floor)" },
        { action: "SELL", option_type: "CALL", strike: 7690, role: "Short call (inner ceiling)" },
        { action: "BUY", option_type: "CALL", strike: 7700, role: "Upper protective call wing" },
      ],
      context_tags: ["SPX 7652.50", "POS_GEX"],
    },
  ],
  summary: {
    total_fired: 2,
    active_count: 2,
    closed_count: 0,
    realized_or_settled_pnl: 0,
    by_strategy: {
      LIVE_ALERTS: 1,
      GAMMA_FLIP: 0,
      MIDDAY_BUTTERFLY: 1,
      WALL_BREAK: 0,
      LAST_30_MINS: 0,
      POST_MOC: 0,
    },
  },
};

describe("ConsolidatedLiveAlertsPage", () => {
  const fetchMock = vi.fn();
  const writeTextMock = vi.fn().mockResolvedValue(undefined);

  beforeEach(() => {
    fetchMock.mockResolvedValue({
      ok: true,
      json: async () => MOCK_RESPONSE,
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("WebSocket", undefined);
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

  it("renders the 5-desk readiness strip, active execution cards, Robinhood leg checklist, and strategy filtering", async () => {
    render(<ConsolidatedLiveAlertsPage />);

    await waitFor(() => {
      expect(screen.getByTestId("desk-card-MIDDAY_BUTTERFLY")).toBeInTheDocument();
    });

    // All 6 desks rendered in readiness strip
    expect(screen.getByTestId("desk-card-LIVE_ALERTS")).toBeInTheDocument();
    expect(screen.getByTestId("desk-card-GAMMA_FLIP")).toHaveTextContent("PRE-ARMED (2.8 pts)");
    expect(screen.getByTestId("desk-card-WALL_BREAK")).toBeInTheDocument();
    expect(screen.getByTestId("desk-card-LAST_30_MINS")).toBeInTheDocument();
    expect(screen.getByTestId("desk-card-POST_MOC")).toHaveTextContent("T-166m");

    // Both active cards visible
    expect(screen.getByTestId("active-card-midday_butterfly:2026-12-07")).toBeInTheDocument();
    expect(screen.getByTestId("active-card-live_alerts:101")).toBeInTheDocument();

    // Expand Robinhood Leg Checklist on the Iron Butterfly card
    const butterflyCard = screen.getByTestId("active-card-midday_butterfly:2026-12-07");
    fireEvent.click(butterflyCard.querySelector("button:nth-of-type(2)") as HTMLButtonElement);

    const checklist = screen.getByTestId("leg-checklist-midday_butterfly:2026-12-07");
    expect(checklist).toHaveTextContent("Short Iron Butterfly");
    expect(checklist).toHaveTextContent("NET CREDIT");
    expect(checklist).toHaveTextContent("7380");
    expect(checklist).toHaveTextContent("7400");
    expect(checklist).toHaveTextContent("7420");

    // Copy Ticket copies exact string
    fireEvent.click(butterflyCard.querySelector("button:nth-of-type(1)") as HTMLButtonElement);
    expect(writeTextMock).toHaveBeenCalledWith(MOCK_RESPONSE.alerts[0].order_ticket_text);

    // All 3 external-desk link locations (Radar icons, Active Cards 'Open Desk', Blotter Actions icons) open in a new tab
    const allLinks = screen.getAllByRole("link");
    expect(allLinks.length).toBeGreaterThanOrEqual(10); // 6 radar + 2 cards + 2 blotter rows
    for (const link of allLinks) {
      expect(link).toHaveAttribute("target", "_blank");
      expect(link).toHaveAttribute("rel", "noopener noreferrer");
    }

    // Click Midday Butterfly desk card to filter feed strictly to Midday Butterfly
    fireEvent.click(screen.getByTestId("desk-card-MIDDAY_BUTTERFLY"));
    expect(screen.getByTestId("active-card-midday_butterfly:2026-12-07")).toBeInTheDocument();
    expect(screen.queryByTestId("active-card-live_alerts:101")).not.toBeInTheDocument();

    // Switching ticker filter to SPY queries backend with ticker=SPY
    fireEvent.click(screen.getByRole("button", { name: "SPY" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/api/consolidated-live-alerts?ticker=SPY")
      );
    });
  });
});
