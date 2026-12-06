import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import SimulatedLiveAlertsPage from "@/app/simulated-live-alerts/page";
import { NAV_SECTIONS } from "@/config/navigation";

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  url: string;
  readyState = 1;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(url: string) {
    this.url = url;
    MockWebSocket.instances.push(this);
    queueMicrotask(() => {
      this.onopen?.();
    });
  }

  emitJson(payload: unknown) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }

  close() {
    this.readyState = 3;
    this.onclose?.();
  }
}

afterEach(() => {
  cleanup();
  MockWebSocket.instances = [];
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("SimulatedLiveAlertsPage", () => {
  it("registers Simulated Live Alerts link under the Live Alerts navigation group", () => {
    const group = NAV_SECTIONS.find((sec) => sec.id === "live-alerts-group");
    expect(group).toBeDefined();
    const item = group?.items.find((i) => i.href === "/simulated-live-alerts");
    expect(item?.fullLabel).toBe("Simulated Live Alerts");
    expect(item?.label).toBe("Simulated");
  });

  it("supports speed selection, starts replay, and updates alert rows from OPEN to CLOSED in real time", async () => {
    const startResponse = {
      session_id: "sim12345",
      ticker: "SPX",
      sim_date: "2026-11-23",
      status: "RUNNING",
      speed: "5x",
      bar_index: 0,
      total_bars: 30,
      progress_pct: 0,
      current_time_cst: "09:05:00 CST",
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/simulated-live-alerts/start")) {
        return {
          ok: true,
          json: async () => startResponse,
        };
      }
      if (url.endsWith("/api/simulated-live-alerts/sim12345/control")) {
        return {
          ok: true,
          json: async () => ({ ...startResponse, speed: "15x", bar_index: 5 }),
        };
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    });

    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("WebSocket", MockWebSocket);

    render(<SimulatedLiveAlertsPage />);

    // Verify all 3 replay resolutions (5s default) and all 4 replay speeds exist
    for (const res of ["5s", "15s", "1m"]) {
      expect(screen.getByRole("button", { name: res })).toBeInTheDocument();
    }
    for (const spd of ["1x", "5x", "15x", "60x"]) {
      expect(screen.getByRole("button", { name: spd })).toBeInTheDocument();
    }

    // Select 15s resolution, then start simulation and assert request payload includes resolution: "15s"
    fireEvent.click(screen.getByRole("button", { name: "15s" }));
    fireEvent.click(screen.getByRole("button", { name: /Start Simulation/i }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/api/simulated-live-alerts/start"),
        expect.objectContaining({
          method: "POST",
          body: expect.stringContaining('"resolution":"15s"'),
        })
      );
      expect(MockWebSocket.instances.length).toBeGreaterThan(0);
    });

    const ws = MockWebSocket.instances[0];
    expect(ws.url).toContain("/ws/simulated-live-alerts/sim12345");

    const openAlert = {
      id: 1,
      trade_date: "2026-11-23",
      triggered_at: "2026-11-23T15:25:00Z",
      ticker: "SPX",
      strategy: "LONG_CALL",
      contract: "SPX 6005 C",
      expiration: "2026-11-23",
      strike: 6005,
      delta: 0.3,
      macro_regime: "TREND_VOLATILE",
      sub_regime: "NEG_GEX + CALM_CONTANGO",
      ticker_price_at_alert: 5995.0,
      entry_price: 4.0,
      take_profit: 6.0,
      stop_loss: 2.6,
      exit_price: null,
      exit_spot: null,
      profit_loss: null,
      profit_loss_pct: null,
      profit_loss_contract: null,
      exit_reason: null,
      closed_at: null,
      conviction_score: 82,
      signal_reasons: ["EMA9/21/50", "Mom +1.5ATR"],
      panic_mode: false,
      status: "OPEN",
    };

    const telemetry = {
      ticker: "SPX",
      spot: 5995.0,
      vix: 17.0,
      vix1d: 13.5,
      net_gex: -1200000000,
      macro_regime: "TREND_VOLATILE",
      sub_regime: "NEG_GEX + CALM_CONTANGO",
      warmup_bars: 21,
      warmup_ready: true,
      greeks_tier: "historical",
      updated_at: "2026-11-23T15:25:00Z",
    };

    // 1. Emit alert_created -> table shows all 11 headers, OPEN row with Exit Price/Exit Time/P&L blank '—', live-counting Time Held
    act(() => {
      ws.emitJson({
        session_id: "sim12345",
        ticker: "SPX",
        sim_date: "2026-11-23",
        status: "RUNNING",
        speed: "5x",
        bar_index: 21,
        total_bars: 30,
        progress_pct: 70.0,
        current_time_cst: "09:25:00 CST",
        current_timestamp: "2026-11-23T15:25:00Z",
        event_type: "alert_created",
        changed_alert_id: 1,
        error_message: null,
        telemetry,
        summary: {
          total_alerts: 1,
          open_alerts: 1,
          closed_alerts: 0,
          wins: 0,
          losses: 0,
          win_rate_pct: 0,
          net_pnl: 0,
          net_pnl_contract: 0,
        },
        alerts: [openAlert],
      });
    });

    for (const col of [
      "Date",
      "Ticker",
      "Sub Regime",
      "Macro Regime",
      "Ticker Price at Alert",
      "Entry Price",
      "Entry Time",
      "Exit Price",
      "Exit Time",
      "Ticker Price at Exit",
      "Time Held",
      "Profit / Loss",
    ]) {
      expect(await screen.findByRole("columnheader", { name: col })).toBeInTheDocument();
    }

    const row = screen.getByText(/LONG CALL · 6005 C/).closest("tr")!;
    const cells = Array.from(row.querySelectorAll("td"));
    expect(cells).toHaveLength(12);
    expect(cells[6].textContent?.trim()).toBe("09:25:00 CST");
    expect(cells[7].textContent?.trim()).toBe("—");
    expect(cells[8].textContent?.trim()).toBe("—");
    expect(cells[9].textContent?.trim()).toBe("—");
    expect(cells[10].textContent?.trim()).toBe("0s");
    expect(cells[11].textContent?.trim()).toBe("—");

    // 1b. Emit a tick 3 minutes later while still OPEN -> Time Held counts live to 3m
    act(() => {
      ws.emitJson({
        session_id: "sim12345",
        ticker: "SPX",
        sim_date: "2026-11-23",
        status: "RUNNING",
        speed: "5x",
        bar_index: 24,
        total_bars: 30,
        progress_pct: 80.0,
        current_time_cst: "09:28:00 CST",
        current_timestamp: "2026-11-23T15:28:00Z",
        event_type: "tick",
        changed_alert_id: null,
        error_message: null,
        telemetry,
        summary: {
          total_alerts: 1,
          open_alerts: 1,
          closed_alerts: 0,
          wins: 0,
          losses: 0,
          win_rate_pct: 0,
          net_pnl: 0,
          net_pnl_contract: 0,
        },
        alerts: [openAlert],
      });
    });
    expect(Array.from(row.querySelectorAll("td"))[10].textContent?.trim()).toBe("3m");

    // 2. Click 15x while running -> sends control request with action=play and speed=15x
    fireEvent.click(screen.getByRole("button", { name: "15x" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/api/simulated-live-alerts/sim12345/control"),
        expect.objectContaining({
          method: "POST",
          body: JSON.stringify({ action: "play", speed: "15x" }),
        })
      );
    });

    // 3. Emit alert_updated -> Exit Price, Exit Time, locked Time Held & Profit / Loss auto-populate in place + SessionTimeBar markers
    act(() => {
      ws.emitJson({
        session_id: "sim12345",
        ticker: "SPX",
        sim_date: "2026-11-23",
        status: "COMPLETED",
        speed: "15x",
        bar_index: 30,
        total_bars: 30,
        progress_pct: 100.0,
        current_time_cst: "09:34:00 CST",
        current_timestamp: "2026-11-23T15:34:00Z",
        event_type: "alert_updated",
        changed_alert_id: 1,
        error_message: null,
        telemetry: { ...telemetry, spot: 6012.0 },
        summary: {
          total_alerts: 1,
          open_alerts: 0,
          closed_alerts: 1,
          wins: 1,
          losses: 0,
          win_rate_pct: 100.0,
          net_pnl: 2.0,
          net_pnl_contract: 200.0,
        },
        alerts: [
          {
            ...openAlert,
            exit_price: 6.0,
            exit_spot: 6012.0,
            profit_loss: 2.0,
            profit_loss_pct: 50.0,
            profit_loss_contract: 200.0,
            exit_reason: "TAKE_PROFIT",
            closed_at: "2026-11-23T15:30:00Z",
            status: "CLOSED",
          },
        ],
      });
    });

    const updatedRow = screen.getByText(/LONG CALL · 6005 C/).closest("tr")!;
    const updatedCells = Array.from(updatedRow.querySelectorAll("td"));
    expect(updatedCells[7].textContent).toContain("$6.00");
    expect(updatedCells[7].textContent).toContain("TP");
    expect(updatedCells[8].textContent?.trim()).toBe("09:30:00 CST");
    expect(updatedCells[9].textContent?.trim()).toBe("$6,012.00");
    expect(updatedCells[10].textContent?.trim()).toBe("5m");
    expect(updatedCells[11].textContent).toContain("+$2.00");
    expect(updatedCells[11].textContent).toContain("+50.0%");

    const timeBar = screen.getByTestId("session-time-bar");
    expect(timeBar.querySelectorAll('[data-marker="entry"]')).toHaveLength(1);
    expect(timeBar.querySelectorAll('[data-marker="exit"]')).toHaveLength(1);
  });

  it("displays 5s RECORDED LIVE indicator when session uses recorded live ticks", async () => {
    const startResponse = {
      session_id: "rec999",
      ticker: "SPX",
      sim_date: "2026-11-23",
      status: "RUNNING",
      speed: "5x",
      resolution: "5s",
      data_source: "RECORDED_LIVE",
      bar_index: 0,
      total_bars: 10,
      progress_pct: 0,
      current_time_cst: "09:05:00 CST",
    };

    const fetchMock = vi.fn(async () => ({
      ok: true,
      json: async () => startResponse,
    }));
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("WebSocket", MockWebSocket);

    render(<SimulatedLiveAlertsPage />);
    fireEvent.click(screen.getByRole("button", { name: /Start Simulation/i }));

    expect(await screen.findByText("5s · RECORDED LIVE")).toBeInTheDocument();
  });
});
