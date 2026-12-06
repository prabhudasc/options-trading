import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import LiveAlertsPage from "@/app/live-alerts/page";
import { NAV_SECTIONS } from "@/config/navigation";
import { getTodayCstDate } from "@/lib/timezone";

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

describe("LiveAlertsPage", () => {
  it("registers Live Alerts link under the Live Alerts navigation group", () => {
    const group = NAV_SECTIONS.find((sec) => sec.id === "live-alerts-group");
    expect(group).toBeDefined();
    expect(group?.dividerAfter).toBe(true);
    const item = group?.items.find((i) => i.href === "/live-alerts");
    expect(item?.fullLabel).toBe("Live Alerts");
    expect(item?.label).toBe("Live");
  });

  it("renders exact 8 columns, leaves Exit Price & P/L blank while OPEN, and updates in real time on WS events", async () => {
    const todayStr = getTodayCstDate();
    const statusPayload = {
      active: true,
      session_date: todayStr,
      session_window: "08:30 AM – 03:00 PM CST",
      current_time_cst: "09:42:15 CST",
      feed_mode: "THETADATA_AUTO",
      feed_active: true,
      monitored_tickers: ["SPX"],
      last_poll_at: `${todayStr}T15:42:15Z`,
      last_error: null,
      tickers: {
        SPX: {
          ticker: "SPX",
          spot: 5985.4,
          vix: 16.5,
          vix1d: 13.2,
          net_gex: -1500000000,
          macro_regime: "TREND_VOLATILE",
          sub_regime: "NEG_GEX + CALM_CONTANGO",
          warmup_bars: 24,
          warmup_ready: true,
          greeks_tier: "all",
          updated_at: `${todayStr}T15:42:15Z`,
        },
      },
    };

    const initialOpenAlert = {
      id: 1,
      trade_date: todayStr,
      triggered_at: `${todayStr}T15:35:00Z`,
      ticker: "SPX",
      strategy: "LONG_CALL",
      contract: "SPX 6005 C",
      expiration: todayStr,
      strike: 6005,
      delta: 0.3,
      macro_regime: "TREND_VOLATILE",
      sub_regime: "NEG_GEX + CALM_CONTANGO",
      ticker_price_at_alert: 5985.4,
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
      conviction_score: 84,
      signal_reasons: ["EMA9>21>50", "Mom +1.2ATR"],
      panic_mode: false,
      status: "OPEN",
    };

    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        session_date: todayStr,
        available_dates: [todayStr, "2026-11-20"],
        status: statusPayload,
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
        alerts: [initialOpenAlert],
      }),
    });

    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("WebSocket", MockWebSocket);

    render(<LiveAlertsPage />);

    // Verify all 12 exact table headers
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

    // OPEN alert populates entry fields & Time Held, keeps Exit Price, Exit Time, Ticker Price at Exit & Profit / Loss as '—'
    expect(screen.getByText("$5,985.40")).toBeInTheDocument();
    expect(screen.getByText("$4.00")).toBeInTheDocument();
    const row1 = screen.getByText(/LONG CALL · 6005 C/).closest("tr")!;
    const cells1 = Array.from(row1.querySelectorAll("td"));
    expect(cells1).toHaveLength(12);
    expect(cells1[6].textContent).toContain("CST");
    expect(cells1[7].textContent?.trim()).toBe("—");
    expect(cells1[8].textContent?.trim()).toBe("—");
    expect(cells1[9].textContent?.trim()).toBe("—");
    expect(cells1[10].textContent?.trim()).not.toBe("—");
    expect(cells1[11].textContent?.trim()).toBe("—");

    // Simulate WS alert_created for SPY followed by WS alert_updated closing SPX
    await waitFor(() => expect(MockWebSocket.instances.length).toBeGreaterThan(0));
    const ws = MockWebSocket.instances[0];

    act(() => {
      ws.emitJson({
        type: "snapshot",
        session_date: todayStr,
        available_dates: [todayStr, "2026-11-20"],
        status: statusPayload,
        alerts: [initialOpenAlert],
      });
      ws.emitJson({
        type: "alert_created",
        status: statusPayload,
        alert: {
          id: 2,
          trade_date: todayStr,
          triggered_at: `${todayStr}T15:40:00Z`,
          ticker: "SPX",
          strategy: "LONG_PUT",
          contract: "SPX 5950 P",
          expiration: todayStr,
          strike: 5950,
          delta: -0.29,
          macro_regime: "MEAN_REVERSION",
          sub_regime: "POS_GEX + CALM_CONTANGO",
          ticker_price_at_alert: 5981.0,
          entry_price: 3.2,
          take_profit: 4.8,
          stop_loss: 2.08,
          exit_price: null,
          exit_spot: null,
          profit_loss: null,
          profit_loss_pct: null,
          profit_loss_contract: null,
          exit_reason: null,
          closed_at: null,
          conviction_score: 78,
          signal_reasons: ["VWAP Breakdown"],
          panic_mode: false,
          status: "OPEN",
        },
      });
    });

    expect(await screen.findByText(/LONG PUT · 5950 P/)).toBeInTheDocument();

    // Update SPX alert as CLOSED TP (+50% cap: $6.00, +$2.00)
    act(() => {
      ws.emitJson({
        type: "alert_updated",
        status: statusPayload,
        alert: {
          ...initialOpenAlert,
          exit_price: 6.0,
          exit_spot: 6012.0,
          profit_loss: 2.0,
          profit_loss_pct: 50.0,
          profit_loss_contract: 200.0,
          exit_reason: "TAKE_PROFIT",
          closed_at: `${todayStr}T15:45:00Z`,
          status: "CLOSED",
        },
      });
    });

    const updatedSpxRow = screen.getByText(/LONG CALL · 6005 C/).closest("tr")!;
    const updatedCells = Array.from(updatedSpxRow.querySelectorAll("td"));
    expect(updatedCells[7].textContent).toContain("$6.00");
    expect(updatedCells[7].textContent).toContain("TP");
    expect(updatedCells[8].textContent).toContain("CST");
    expect(updatedCells[9].textContent?.trim()).toBe("$6,012.00");
    expect(updatedCells[10].textContent?.trim()).toBe("10m");
    expect(updatedCells[11].textContent).toContain("+$2.00");
    expect(updatedCells[11].textContent).toContain("+50.0%");

    const timeBar = screen.getByTestId("session-time-bar");
    expect(timeBar.querySelectorAll('[data-marker="entry"]')).toHaveLength(2);
    expect(timeBar.querySelectorAll('[data-marker="exit"]')).toHaveLength(1);

    // Verify SPY ticker filter is absent and SPX filter retains both SPX alerts
    expect(screen.queryByRole("button", { name: "SPY" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "SPX" }));
    expect(screen.getByText(/LONG CALL · 6005 C/)).toBeInTheDocument();
    expect(screen.getByText(/LONG PUT · 5950 P/)).toBeInTheDocument();
  });

  it("renders strategy mode toggle (IRON_CONDOR default) and switches to LONG_OTM + execution mode via REST endpoints", async () => {
    const todayStr = getTodayCstDate();
    let currentStrategy: "IRON_CONDOR" | "LONG_OTM" = "IRON_CONDOR";
    let currentExecution: "HYBRID" | "PURE_1M" | "LIVE_5S" = "HYBRID";
    const makeStatus = () => ({
      active: true,
      session_date: todayStr,
      session_window: "08:30 AM – 03:00 PM CST",
      current_time_cst: "09:42:15 CST",
      feed_mode: "THETADATA_AUTO",
      feed_active: true,
      execution_mode: currentExecution,
      strategy_mode: currentStrategy,
      monitored_tickers: ["SPX"],
      last_poll_at: null,
      last_error: null,
      tickers: {},
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/live-alerts/strategy-mode")) {
        const body = init?.body ? JSON.parse(String(init.body)) : { mode: "LONG_OTM" };
        currentStrategy = body.mode;
        return {
          ok: true,
          json: async () => makeStatus(),
        };
      }
      if (url.includes("/api/live-alerts/execution-mode")) {
        const body = init?.body ? JSON.parse(String(init.body)) : { mode: "PURE_1M" };
        currentExecution = body.mode;
        return {
          ok: true,
          json: async () => makeStatus(),
        };
      }
      return {
        ok: true,
        json: async () => ({
          session_date: todayStr,
          available_dates: [todayStr],
          status: makeStatus(),
          summary: {
            total_alerts: 0,
            open_alerts: 0,
            closed_alerts: 0,
            wins: 0,
            losses: 0,
            win_rate_pct: 0,
            net_pnl: 0,
            net_pnl_contract: 0,
          },
          alerts: [],
        }),
      };
    });

    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("WebSocket", MockWebSocket);

    render(<LiveAlertsPage />);

    // Defaults to IRON_CONDOR with Hold 15:00 CST settlement badge
    const stratGroup = await screen.findByRole("group", { name: "Strategy Mode" });
    expect(stratGroup).toBeInTheDocument();
    const icBtn = screen.getByRole("button", { name: "Iron Condor" });
    const otmBtn = screen.getByRole("button", { name: "Long OTM" });
    expect(icBtn).toHaveAttribute("aria-pressed", "true");
    expect(otmBtn).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByText("Hold 15:00 CST · 10w")).toBeInTheDocument();

    // Switch to Long OTM -> calls POST /api/live-alerts/strategy-mode and reveals 3-way Execution Mode
    fireEvent.click(otmBtn);

    const execGroup = await screen.findByRole("group", { name: "Execution Mode" });
    expect(execGroup).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/api/live-alerts/strategy-mode"),
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ mode: "LONG_OTM" }),
      })
    );
    const hybridBtn = screen.getByRole("button", { name: "Hybrid 1m/5s" });
    const pure1mBtn = screen.getByRole("button", { name: "Pure 1m" });
    const live5sBtn = screen.getByRole("button", { name: "Live 5s" });

    expect(hybridBtn).toHaveAttribute("aria-pressed", "true");
    expect(pure1mBtn).toHaveAttribute("aria-pressed", "false");
    expect(live5sBtn).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(pure1mBtn);

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/api/live-alerts/execution-mode"),
        expect.objectContaining({
          method: "POST",
          body: JSON.stringify({ mode: "PURE_1M" }),
        })
      );
      expect(pure1mBtn).toHaveAttribute("aria-pressed", "true");
      expect(hybridBtn).toHaveAttribute("aria-pressed", "false");
    });
  });
});
