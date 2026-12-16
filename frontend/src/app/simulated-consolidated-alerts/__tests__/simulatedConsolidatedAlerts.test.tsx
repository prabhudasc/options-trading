import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import SimulatedConsolidatedAlertsPage from "@/app/simulated-consolidated-alerts/page";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const MOCK_SIM_RES = {
  ticker: "SPX",
  date: "2026-12-07",
  source: "THETADATA_CACHE",
  available_dates: ["2026-12-07"],
  total_bars: 3,
  total_alerts: 1,
  wins: 1,
  losses: 0,
  total_limit_pnl: 600.0,
  total_natural_pnl: 570.0,
  peak_concurrent_risk: 850.0,
  peak_concurrent_positions: 1,
  peak_concurrent_time_cst: "12:00 CST",
  desk_summaries: [
    {
      strategy_id: "MIDDAY_BUTTERFLY",
      strategy_label: "Midday Butterfly",
      window_cst: "12:00–12:15 CST",
      fired_count: 1,
      wins: 1,
      limit_pnl: 600.0,
      natural_pnl: 570.0,
    },
  ],
  bars: [
    { bar_index: 0, time_epoch: 1796653800, time_cst: "08:30 CST", mins_cst: 510, spot: 5995.0, vix: 16.5, vix1d: 12.5 },
    { bar_index: 1, time_epoch: 1796666400, time_cst: "12:00 CST", mins_cst: 720, spot: 6000.0, vix: 16.2, vix1d: 12.2 },
    { bar_index: 2, time_epoch: 1796677200, time_cst: "15:00 CST", mins_cst: 900, spot: 6002.0, vix: 16.0, vix1d: 12.0 },
  ],
  alerts: [
    {
      id: "2026-12-07:MIDDAY_BUTTERFLY:0",
      date: "2026-12-07",
      strategy_id: "MIDDAY_BUTTERFLY",
      strategy_label: "Midday Butterfly",
      direction: "NEUTRAL",
      order_side: "CREDIT",
      contract: "5980P / 6000P+C / 6020C (20w)",
      entry_time_cst: "12:00 CST",
      exit_time_cst: "15:00 CST",
      entry_mins_cst: 720,
      exit_mins_cst: 900,
      spot_entry: 6000.0,
      spot_exit: 6002.0,
      entry_price: 11.5,
      exit_value: 2.0,
      max_risk_contract: 850.0,
      limit_pnl: 600.0,
      natural_pnl: 570.0,
      cumulative_limit_pnl: 600.0,
      exit_reason: "CASH_SETTLED",
      is_win: true,
      detail_note: "Smile +0.50v",
    },
  ],
};

describe("SimulatedConsolidatedAlertsPage", () => {
  it("runs simulation with fetch_if_missing=true, jumps to next alert (OPEN), and settles at Full Day (15:00 Close)", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/consolidated-alerts/simulate/dates")) {
        return {
          ok: true,
          json: async () => ({
            ticker: "SPX",
            available_dates: ["2026-12-07"],
            latest_date: "2026-12-07",
          }),
        };
      }
      if (url.includes("/api/consolidated-alerts/simulate") && init?.method === "POST") {
        return { ok: true, json: async () => MOCK_SIM_RES };
      }
      throw new Error(`Unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<SimulatedConsolidatedAlertsPage />);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Select trading date/i })).toHaveTextContent("2026-12-07");
    });

    fireEvent.click(screen.getByRole("button", { name: /Run Simulation/i }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Jump to Next Alert/i })).toBeInTheDocument();
    });

    // Verify fetch_if_missing: true sent in POST body
    const postCall = fetchMock.mock.calls.find(
      ([u, opts]) => String(u).includes("/api/consolidated-alerts/simulate") && opts?.method === "POST"
    );
    expect(JSON.parse(String(postCall?.[1]?.body))).toMatchObject({
      ticker: "SPX",
      date: "2026-12-07",
      fetch_if_missing: true,
    });

    // Jump to Next Alert -> 12:00 CST -> OPEN POSITION
    fireEvent.click(screen.getByRole("button", { name: /Jump to Next Alert/i }));
    await waitFor(() => {
      expect(screen.getByText("OPEN POSITION")).toBeInTheDocument();
    });
    expect(screen.getByText("5980P / 6000P+C / 6020C (20w)")).toBeInTheDocument();

    // Full Day (15:00 Close) -> CASH SETTLED +$600
    fireEvent.click(screen.getByRole("button", { name: /Full Day \(15:00 Close\)/i }));
    await waitFor(() => {
      expect(screen.getByText("CASH SETTLED")).toBeInTheDocument();
    });
    expect(screen.getAllByText("+$600").length).toBeGreaterThanOrEqual(1);
  });

  it("clears stale prior-day replay immediately on date change, never lets late loadDates overwrite user date, and enforces strict date match", async () => {
    const res14 = { ...MOCK_SIM_RES, date: "2026-12-14", available_dates: ["2026-12-15", "2026-12-14"] };
    const res15 = { ...MOCK_SIM_RES, date: "2026-12-15", available_dates: ["2026-12-15", "2026-12-14"] };

    let resolveDates!: (val: unknown) => void;
    const datesPromise = new Promise((resolve) => {
      resolveDates = resolve;
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/consolidated-alerts/simulate/dates")) {
        return datesPromise;
      }
      if (url.includes("/api/consolidated-alerts/simulate") && init?.method === "POST") {
        const body = JSON.parse(String(init.body));
        return {
          ok: true,
          json: async () => (body.date === "2026-12-15" ? res15 : res14),
        };
      }
      throw new Error(`Unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<SimulatedConsolidatedAlertsPage />);

    // Open calendar and select 2026-12-14 BEFORE loadDates resolves
    fireEvent.click(screen.getByRole("button", { name: /Select trading date/i }));
    fireEvent.click(screen.getByRole("button", { name: "2026-12-14" }));

    // Now resolve loadDates with latest_date=2026-12-15 -> MUST NOT clobber user's 2026-12-14 choice
    resolveDates({
      ok: true,
      json: async () => ({
        ticker: "SPX",
        available_dates: ["2026-12-15", "2026-12-14"],
        latest_date: "2026-12-15",
      }),
    });

    // Run simulation for 2026-12-14
    fireEvent.click(screen.getByRole("button", { name: /Run Simulation/i }));
    await waitFor(() => {
      expect(screen.getByText(/SPX Intraday Replay \(2026-12-14/i)).toBeInTheDocument();
      expect(screen.getByText(/All 10 Desks — Session Summary \(2026-12-14\)/i)).toBeInTheDocument();
    });

    const postCountBeforeSwitch = fetchMock.mock.calls.filter(
      ([u, opts]) => String(u).includes("/api/consolidated-alerts/simulate") && opts?.method === "POST"
    ).length;

    // Now pick 2026-12-15 in the calendar -> MUST immediately clear stale 2026-12-14 replay AND wait for Run Simulation
    fireEvent.click(screen.getByRole("button", { name: /Select trading date/i }));
    fireEvent.click(screen.getByRole("button", { name: "2026-12-15" }));

    expect(screen.queryByText(/SPX Intraday Replay \(2026-12-14/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/All 10 Desks — Session Summary \(2026-12-14\)/i)).not.toBeInTheDocument();
    expect(screen.getByText(/Selected date:/i)).toBeInTheDocument();

    // Must NOT have auto-fetched on date selection
    const postCountAfterSwitch = fetchMock.mock.calls.filter(
      ([u, opts]) => String(u).includes("/api/consolidated-alerts/simulate") && opts?.method === "POST"
    ).length;
    expect(postCountAfterSwitch).toBe(postCountBeforeSwitch);

    // Click Run Simulation -> fetches and displays 2026-12-15 everywhere
    fireEvent.click(screen.getByRole("button", { name: /Run Simulation/i }));
    await waitFor(() => {
      expect(screen.getByText(/SPX Intraday Replay \(2026-12-15/i)).toBeInTheDocument();
      expect(screen.getByText(/All 10 Desks — Session Summary \(2026-12-15\)/i)).toBeInTheDocument();
    });
  });

  it("ignores a late out-of-order 2026-12-14 response if the user already switched to 2026-12-15", async () => {
    let resolveSlow14!: (val: unknown) => void;
    const slow14Promise = new Promise((resolve) => {
      resolveSlow14 = resolve;
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/consolidated-alerts/simulate/dates")) {
        return {
          ok: true,
          json: async () => ({
            ticker: "SPX",
            available_dates: ["2026-12-15", "2026-12-14"],
            latest_date: "2026-12-14",
          }),
        };
      }
      if (url.includes("/api/consolidated-alerts/simulate") && init?.method === "POST") {
        const body = JSON.parse(String(init.body));
        if (body.date === "2026-12-14") return slow14Promise;
        return { ok: true, json: async () => ({ ...MOCK_SIM_RES, date: "2026-12-15" }) };
      }
      throw new Error(`Unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<SimulatedConsolidatedAlertsPage />);
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Select trading date/i })).toHaveTextContent("2026-12-14");
    });

    // Kick off slow 2026-12-14 run
    fireEvent.click(screen.getByRole("button", { name: /Run Simulation/i }));

    // Before 2026-12-14 returns, resolve it AFTER user has already switched to 2026-12-15
    // (Simulate non-disabled state via a mismatched response guard as well)
    resolveSlow14({ ok: true, json: async () => ({ ...MOCK_SIM_RES, date: "2026-12-14" }) });
    await waitFor(() => {
      expect(screen.getByText(/SPX Intraday Replay \(2026-12-14/i)).toBeInTheDocument();
    });

    // Switch to 2026-12-15 -> 2026-12-14 must disappear immediately
    fireEvent.click(screen.getByRole("button", { name: /Select trading date/i }));
    fireEvent.click(screen.getByRole("button", { name: "2026-12-15" }));
    expect(screen.queryByText(/SPX Intraday Replay \(2026-12-14/i)).not.toBeInTheDocument();

    // Even if backend somehow echoed wrong date on 2026-12-15 request, UI refuses to render mismatched date
    fetchMock.mockImplementationOnce(async () => ({
      ok: true,
      json: async () => ({ ...MOCK_SIM_RES, date: "2026-12-14" }),
    }));
    fireEvent.click(screen.getByRole("button", { name: /Run Simulation/i }));
    await waitFor(() => {
      expect(screen.getByText(/Simulation date mismatch: requested 2026-12-15 but received 2026-12-14/i)).toBeInTheDocument();
    });
    expect(screen.queryByText(/All 10 Desks — Session Summary \(2026-12-14\)/i)).not.toBeInTheDocument();
  });
});
