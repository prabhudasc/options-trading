import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import SimulatedLast30MinsPage from "@/app/simulated-last-30-mins/page";
import { NAV_SECTIONS } from "@/config/navigation";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const TICKET_5W = {
  strategy: "BEAR_CALL_SPREAD" as const,
  right: "C" as const,
  expiration: "2026-12-03",
  short_strike: 6020,
  long_strike: 6025,
  wing_width: 5,
  short_delta: 0.21,
  short_bid: 1.5,
  short_ask: 1.6,
  short_mid: 1.55,
  long_bid: 0.35,
  long_ask: 0.45,
  long_mid: 0.4,
  credit_mid: 1.15,
  credit_limit: 1.1,
  credit_natural: 1.05,
  net_credit_contract: 107.4,
  max_risk_contract: 392.6,
  return_on_risk_pct: 27.4,
  breakeven: 6021.1,
  distance_to_short_pts: 8.0,
  wall_level: 6025,
  wall_distance_pts: 13.0,
  order_ticket_text:
    "SELL TO OPEN 1x SPX 2026-12-03 6020C / BUY TO OPEN 1x 6025C @ $1.10 Limit Credit",
};

const MOCK_SIM_RES = {
  ticker: "SPX",
  date: "2026-12-03",
  source: "THETADATA_CACHE",
  available_dates: ["2026-12-03", "2026-12-02"],
  wing_width: 5,
  delta_min: 0.15,
  delta_max: 0.25,
  entry_time_cst: "14:25",
  start_time_cst: "14:00",
  require_gex_alignment: true,
  require_day_direction: true,
  require_wall_intact: true,
  require_contango: false,
  anchor_to_wall: false,
  day_open: 5995.0,
  total_frames: 3,
  entry_frame_index: 1,
  triggered: true,
  settle_spot: 6010.0,
  final_limit_pnl: 107.4,
  final_natural_pnl: 102.4,
  frames: [
    {
      bar_index: 0,
      time_epoch: 1796328000,
      time_cst: "14:00 CST",
      readiness: "READY_BEFORE_WINDOW",
      headline: "ARMED FOR 14:25 CST — Bear Call Spread",
      subheadline: "All structural gates currently PASS (T-25m).",
      minutes_to_entry: 25,
      spot: 6012.0,
      day_open: 5995.0,
      day_change_pts: 17.0,
      day_change_pct: 0.28,
      net_gex: 450000000,
      call_wall: 6025.0,
      put_wall: 5980.0,
      gamma_flip: 5995.0,
      expected_move: 22.0,
      vix: 15.8,
      vix1d: 12.6,
      is_contango: true,
      active_wall_name: "CALL_WALL",
      active_wall_level: 6025.0,
      active_wall_distance_pts: 13.0,
      active_wall_intact: true,
      bias_strategy: "BEAR_CALL_SPREAD",
      gates: [
        { key: "clock", label: "Entry Window", status: "WAIT", value: "T-25m (14:00 CST)", detail: "Opens at 14:25 CST." },
        { key: "wall_intact", label: "Call Wall Intact", status: "PASS", value: "6025.0 (+13.0 pts)", detail: "Intact." },
      ],
      recommendation: TICKET_5W,
      alt_width_recommendation: null,
      position: null,
    },
    {
      bar_index: 1,
      time_epoch: 1796329500,
      time_cst: "14:25 CST",
      readiness: "ACTIONABLE",
      headline: "ACTIONABLE — Filled BEAR CALL SPREAD",
      subheadline: "Filled at 14:25 CST.",
      minutes_to_entry: 0,
      spot: 6012.0,
      day_open: 5995.0,
      day_change_pts: 17.0,
      day_change_pct: 0.28,
      net_gex: 450000000,
      call_wall: 6025.0,
      put_wall: 5980.0,
      gamma_flip: 5995.0,
      expected_move: 22.0,
      vix: 15.8,
      vix1d: 12.6,
      is_contango: true,
      active_wall_name: "CALL_WALL",
      active_wall_level: 6025.0,
      active_wall_distance_pts: 13.0,
      active_wall_intact: true,
      bias_strategy: "BEAR_CALL_SPREAD",
      gates: [
        { key: "clock", label: "Entry Window", status: "PASS", value: "14:25 CST", detail: "Inside window." },
      ],
      recommendation: TICKET_5W,
      alt_width_recommendation: null,
      position: {
        status: "OPEN",
        entry_time_cst: "14:25 CST",
        entry_spot: 6012.0,
        ticket: TICKET_5W,
        current_mark_debit: 1.2,
        unrealized_pnl: -12.6,
        unrealized_pnl_pct_of_max: -11.7,
        peak_unrealized_pnl: -12.6,
        trough_unrealized_pnl: -12.6,
        short_strike_cushion_pts: 8.0,
        in_profit_zone: true,
        dist_to_be_pts: 9.1,
        wall_intact_now: true,
        settled_spot: null,
        settled_payout: null,
        settled_limit_pnl: null,
        settled_natural_pnl: null,
      },
    },
    {
      bar_index: 2,
      time_epoch: 1796331600,
      time_cst: "15:00 CST",
      readiness: "POST_WINDOW",
      headline: "15:00 CST CASH SETTLED — SPX 6010.00",
      subheadline: "Expired worthless OTM.",
      minutes_to_entry: -35,
      spot: 6010.0,
      day_open: 5995.0,
      day_change_pts: 15.0,
      day_change_pct: 0.25,
      net_gex: 460000000,
      call_wall: 6025.0,
      put_wall: 5980.0,
      gamma_flip: 5995.0,
      expected_move: 18.0,
      vix: 15.5,
      vix1d: 12.2,
      is_contango: true,
      active_wall_name: "CALL_WALL",
      active_wall_level: 6025.0,
      active_wall_distance_pts: 15.0,
      active_wall_intact: true,
      bias_strategy: "BEAR_CALL_SPREAD",
      gates: [
        { key: "clock", label: "Entry Window", status: "INFO", value: "15:00 CST", detail: "Settled." },
      ],
      recommendation: TICKET_5W,
      alt_width_recommendation: null,
      position: {
        status: "SETTLED",
        entry_time_cst: "14:25 CST",
        entry_spot: 6012.0,
        ticket: TICKET_5W,
        current_mark_debit: 0.0,
        unrealized_pnl: 107.4,
        unrealized_pnl_pct_of_max: 100.0,
        peak_unrealized_pnl: 107.4,
        trough_unrealized_pnl: -12.6,
        short_strike_cushion_pts: 10.0,
        in_profit_zone: true,
        dist_to_be_pts: 11.1,
        wall_intact_now: true,
        settled_spot: 6010.0,
        settled_payout: 0.0,
        settled_limit_pnl: 107.4,
        settled_natural_pnl: 102.4,
      },
    },
  ],
};

describe("SimulatedLast30MinsPage", () => {
  it("exposes Simulated Last 30 Mins in the Last 30 Mins navigation group", () => {
    const group = NAV_SECTIONS.find((sec) => sec.id === "last-30-mins-group");
    const simItem = group?.items.find((i) => i.href === "/simulated-last-30-mins");
    expect(simItem).toBeDefined();
    expect(simItem?.fullLabel).toBe("Simulated Last 30 Mins");
  });

  it("renders requested Wing Widths, Target Delta options, 2:25/2:30 Entry CST, and populates Readiness + Recommendation on Run Simulation", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/last30m/simulate/dates")) {
        return {
          ok: true,
          json: async () => ({
            ticker: "SPX",
            available_dates: ["2026-12-03", "2026-12-02"],
            latest_date: "2026-12-03",
          }),
        };
      }
      if (url.includes("/api/last30m/simulate") && init?.method === "POST") {
        return { ok: true, json: async () => MOCK_SIM_RES };
      }
      throw new Error(`Unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<SimulatedLast30MinsPage />);

    // Verify all 3 wing widths
    expect(screen.getByRole("button", { name: "10-Wide (~$1.60–$1.90)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "5-Wide (~$1.10–$1.30)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "15-Wide" })).toBeInTheDocument();

    // Verify Target Delta dropdown has 25–35Δ (Core) and 15–25Δ (Safe)
    const deltaSelect = screen.getByLabelText("Target delta band") as HTMLSelectElement;
    expect(Array.from(deltaSelect.options).map((o) => o.textContent)).toEqual([
      "25–35Δ (Core)",
      "15–25Δ (Safe)",
    ]);

    // Verify Entry CST dropdown has 2:25 PM CST and 2:30 PM CST
    const entrySelect = screen.getByLabelText("Entry CST") as HTMLSelectElement;
    expect(Array.from(entrySelect.options).map((o) => o.textContent)).toEqual([
      "2:25 PM CST",
      "2:30 PM CST",
    ]);

    await waitFor(() => expect(screen.getByText("2026-12-03")).toBeInTheDocument());

    // Switch to 5-Wide, 15-25Δ (Safe), and 2:25 PM CST then Run Simulation
    fireEvent.click(screen.getByRole("button", { name: "5-Wide (~$1.10–$1.30)" }));
    fireEvent.change(deltaSelect, { target: { value: "0.15-0.25" } });
    fireEvent.change(entrySelect, { target: { value: "14:25" } });
    fireEvent.click(screen.getByRole("button", { name: /Run Simulation/i }));

    await waitFor(() => {
      expect(screen.getByText(/ARMED FOR 14:25 CST — Bear Call Spread/i)).toBeInTheDocument();
    });

    const postCall = fetchMock.mock.calls.find(
      ([u, opts]) => String(u).includes("/api/last30m/simulate") && opts?.method === "POST"
    );
    expect(postCall).toBeDefined();
    expect(JSON.parse(String(postCall?.[1]?.body))).toMatchObject({
      ticker: "SPX",
      date: "2026-12-03",
      wing_width: 5,
      delta_min: 0.15,
      delta_max: 0.25,
      entry_time_cst: "14:25",
      start_time_cst: "14:00",
      skip_month_end: true,
      require_rush_guard: true,
      require_min_credit: true,
      require_vix_surge_guard: true,
      require_bc_midday_trend: true,
      require_bc_vol_guard: true,
    });

    // Exact Strike & Credit Recommendation populated
    expect(screen.getByText("SELL 6020C / BUY 6025C")).toBeInTheDocument();
    expect(screen.getByText("$1.10")).toBeInTheDocument();
    expect(
      screen.getByRole("img", { name: /Simulated Last 30 Mins Intraday Spot and PnL Chart/i })
    ).toBeInTheDocument();

    // Jump to Entry -> locks fill & opens position tracker with Short-Strike Cushion
    fireEvent.click(screen.getByRole("button", { name: /Jump to Entry \(14:25\)/i }));
    await waitFor(() => {
      expect(screen.getByText("SIMULATED POSITION OPEN")).toBeInTheDocument();
    });
    expect(screen.getByText("Short-Strike Cushion")).toBeInTheDocument();

    // Jump to 15:00 Settle -> shows settled badge
    fireEvent.click(screen.getByRole("button", { name: /Jump to 15:00 Settle/i }));
    await waitFor(() => {
      expect(screen.getByText("15:00 CST CASH SETTLED")).toBeInTheDocument();
    });
  });
});
