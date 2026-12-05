import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import SimulatedMiddayButterflyPage from "@/app/simulated-midday-butterfly/page";
import { NAV_SECTIONS } from "@/config/navigation";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const TICKET_15W = {
  strategy: "IRON_BUTTERFLY" as const,
  expiration: "2026-12-03",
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
  order_ticket_text:
    "IRON BUTTERFLY 1x SPX 2026-12-03 • BUY 5985P / SELL 6000P + SELL 6000C / BUY 6015C (15-Wide) @ $10.35 Limit Credit",
};

const MOCK_SIM_RESPONSE = {
  ticker: "SPX",
  date: "2026-12-03",
  source: "THETADATA_CACHE",
  available_dates: ["2026-12-03", "2026-12-02"],
  wing_width: 15,
  entry_time_cst: "12:15",
  start_time_cst: "11:30",
  require_pos_gex: true,
  require_contango: true,
  total_frames: 3,
  entry_frame_index: 1,
  triggered: true,
  settle_spot: 6002.0,
  final_limit_pnl: 829.8,
  final_natural_pnl: 814.8,
  frames: [
    {
      bar_index: 0,
      time_epoch: 1796319000,
      time_cst: "11:30",
      readiness: "READY_BEFORE_WINDOW",
      headline: "READY — Awaiting 12:15 CST Window (T-45m)",
      subheadline: "POS_GEX + Contango aligned ahead of midday entry.",
      minutes_to_entry: 45,
      spot: 5999.5,
      net_gex: 480000000,
      call_wall: 6025,
      put_wall: 5975,
      gamma_flip: 5990,
      expected_move: 21.0,
      vix: 15.8,
      vix1d: 12.2,
      is_pos_gex: true,
      is_contango: true,
      gates: [
        {
          key: "clock",
          label: "Midday Entry Window",
          status: "WAIT",
          value: "11:30 CST (T-45m)",
          detail: "Entry triggers at 12:15 CST.",
        },
        {
          key: "gex",
          label: "Positive Dealer Gamma",
          status: "PASS",
          value: "POS GEX (+$480.0M)",
          detail: "Long-gamma dealers dampen moves.",
        },
      ],
      recommendation: TICKET_15W,
      alt_width_recommendation: null,
      position: null,
    },
    {
      bar_index: 1,
      time_epoch: 1796321700,
      time_cst: "12:15",
      readiness: "ACTIONABLE",
      headline: "ACTIONABLE — Sell 15-Wide ATM Iron Butterfly",
      subheadline: "POS_GEX + Contango aligned at 12:15 CST.",
      minutes_to_entry: 0,
      spot: 6000.2,
      net_gex: 510000000,
      call_wall: 6025,
      put_wall: 5975,
      gamma_flip: 5990,
      expected_move: 20.5,
      vix: 15.6,
      vix1d: 12.1,
      is_pos_gex: true,
      is_contango: true,
      gates: [
        {
          key: "clock",
          label: "Midday Entry Window",
          status: "PASS",
          value: "12:15 CST",
          detail: "Inside 12:15–12:20 CST entry window.",
        },
        {
          key: "gex",
          label: "Positive Dealer Gamma",
          status: "PASS",
          value: "POS GEX (+$510.0M)",
          detail: "Long-gamma dealers dampen moves.",
        },
      ],
      recommendation: TICKET_15W,
      alt_width_recommendation: null,
      position: {
        status: "OPEN",
        entry_time_cst: "12:15",
        entry_spot: 6000.2,
        ticket: TICKET_15W,
        current_mark_debit: 10.5,
        unrealized_pnl: -20.2,
        unrealized_pnl_pct_of_max: -1.96,
        peak_unrealized_pnl: -20.2,
        trough_unrealized_pnl: -20.2,
        in_profit_zone: true,
        dist_to_nearest_be_pts: 10.15,
        settled_spot: null,
        settled_payout: null,
        settled_limit_pnl: null,
        settled_natural_pnl: null,
      },
    },
    {
      bar_index: 2,
      time_epoch: 1796331600,
      time_cst: "15:00",
      readiness: "POST_WINDOW",
      headline: "POST WINDOW — 15:00 CST European Settlement",
      subheadline: "Butterfly settled inside profit zone.",
      minutes_to_entry: -165,
      spot: 6002.0,
      net_gex: 495000000,
      call_wall: 6025,
      put_wall: 5975,
      gamma_flip: 5990,
      expected_move: 18.0,
      vix: 15.4,
      vix1d: 11.9,
      is_pos_gex: true,
      is_contango: true,
      gates: [
        {
          key: "clock",
          label: "Midday Entry Window",
          status: "INFO",
          value: "15:00 CST",
          detail: "Session settled.",
        },
      ],
      recommendation: TICKET_15W,
      alt_width_recommendation: null,
      position: {
        status: "SETTLED",
        entry_time_cst: "12:15",
        entry_spot: 6000.2,
        ticket: TICKET_15W,
        current_mark_debit: 2.0,
        unrealized_pnl: 829.8,
        unrealized_pnl_pct_of_max: 80.58,
        peak_unrealized_pnl: 829.8,
        trough_unrealized_pnl: -20.2,
        in_profit_zone: true,
        dist_to_nearest_be_pts: 8.35,
        settled_spot: 6002.0,
        settled_payout: 2.0,
        settled_limit_pnl: 829.8,
        settled_natural_pnl: 814.8,
      },
    },
  ],
};

describe("SimulatedMiddayButterflyPage", () => {
  it("exposes Simulated Midday Butterfly in navigation", () => {
    const liveDesk = NAV_SECTIONS.find((sec) => sec.title === "Live Desk");
    const simItem = liveDesk?.items.find((i) => i.href === "/simulated-midday-butterfly");
    expect(simItem).toBeDefined();
    expect(simItem?.label).toBe("Simulated Midday Butterfly");
  });

  it("renders all 4 wing widths, 12:00/12:15 Entry CST options, and populates Readiness + Ticket on Run Simulation", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/midday-butterfly/simulate/dates")) {
        return {
          ok: true,
          json: async () => ({
            ticker: "SPX",
            available_dates: ["2026-12-03", "2026-12-02"],
            latest_date: "2026-12-03",
          }),
        };
      }
      if (url.includes("/api/midday-butterfly/simulate") && init?.method === "POST") {
        return { ok: true, json: async () => MOCK_SIM_RESPONSE };
      }
      throw new Error(`Unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<SimulatedMiddayButterflyPage />);

    // Verify all 4 requested wing width labels are rendered
    expect(screen.getByRole("button", { name: "20-Wide (~$850 risk • Core)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "15-Wide (~$515 risk)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "25-Wide (~$1,240 risk)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "10-Wide (~$250 risk)" })).toBeInTheDocument();

    // Verify Entry CST dropdown has exactly 12:00 PM CST and 12:15 PM CST
    const entrySelect = screen.getByLabelText("Entry CST") as HTMLSelectElement;
    const optionTexts = Array.from(entrySelect.options).map((o) => o.textContent);
    expect(optionTexts).toEqual(["12:00 PM CST", "12:15 PM CST"]);

    // Wait for available dates hydration
    await waitFor(() => {
      expect(screen.getByText("2026-12-03")).toBeInTheDocument();
    });

    // Switch to 15-Wide and 12:15 PM CST then click Run Simulation
    fireEvent.click(screen.getByRole("button", { name: "15-Wide (~$515 risk)" }));
    fireEvent.change(entrySelect, { target: { value: "12:15" } });
    fireEvent.click(screen.getByRole("button", { name: /Run Simulation/i }));

    await waitFor(() => {
      expect(
        screen.getByText(/READY — Awaiting 12:15 CST Window/i)
      ).toBeInTheDocument();
    });

    // Confirm POST request payload
    const postCall = fetchMock.mock.calls.find(
      ([u, opts]) => String(u).includes("/api/midday-butterfly/simulate") && opts?.method === "POST"
    );
    expect(postCall).toBeDefined();
    const sentBody = JSON.parse(String(postCall?.[1]?.body));
    expect(sentBody).toMatchObject({
      ticker: "SPX",
      date: "2026-12-03",
      wing_width: 15,
      entry_time_cst: "12:15",
      start_time_cst: "11:30",
    });

    // Exact 4-Leg Ticket populated
    expect(screen.getByText("5985P / 6000P+C / 6015C")).toBeInTheDocument();
    expect(screen.getByText("$10.35")).toBeInTheDocument();
    expect(
      screen.getByRole("img", { name: /Simulated Midday Butterfly Intraday Spot and PnL Chart/i })
    ).toBeInTheDocument();

    // Jump to Entry -> locks fill & opens position tracker
    fireEvent.click(screen.getByRole("button", { name: /Jump to Entry \(12:15\)/i }));
    await waitFor(() => {
      expect(screen.getByText(/SIMULATED POSITION OPEN/i)).toBeInTheDocument();
    });
    expect(screen.getByText(/LOCKED FILL @ 12:15/i)).toBeInTheDocument();

    // Jump to 15:00 Settle -> shows settled banner & +$830
    fireEvent.click(screen.getByRole("button", { name: /Jump to 15:00 Settle/i }));
    await waitFor(() => {
      expect(screen.getByText(/15:00 CST CASH SETTLED/i)).toBeInTheDocument();
    });
    expect(screen.getByText("Settled Limit P&L")).toBeInTheDocument();
  });
});
