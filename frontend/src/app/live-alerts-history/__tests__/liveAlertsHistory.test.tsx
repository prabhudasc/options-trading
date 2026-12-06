import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import LiveAlertsHistoryPage from "@/app/live-alerts-history/page";
import { NAV_SECTIONS } from "@/config/navigation";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("LiveAlertsHistoryPage", () => {
  it("registers Live Alerts History link directly below Simulated Live Alerts with a divider after it", () => {
    const group = NAV_SECTIONS.find((sec) => sec.id === "live-alerts-group");
    expect(group).toBeDefined();
    expect(group?.dividerAfter).toBe(true);
    const items = group?.items ?? [];
    const simIdx = items.findIndex((i) => i.href === "/simulated-live-alerts");
    const histIdx = items.findIndex((i) => i.href === "/live-alerts-history");
    expect(simIdx).toBeGreaterThanOrEqual(0);
    expect(histIdx).toBe(simIdx + 1);
    expect(items[histIdx].fullLabel).toBe("Live Alerts History");
  });

  it("initializes date from SQLite dates endpoint, omits replay controls, and fetches rows only on Run History", async () => {
    const spxAlert = {
      id: 101,
      trade_date: "2026-11-30",
      triggered_at: "2026-11-30T15:10:00Z",
      ticker: "SPX",
      strategy: "LONG_CALL",
      contract: "SPX 6010 C",
      expiration: "2026-11-30",
      strike: 6010,
      delta: 0.31,
      macro_regime: "TREND_VOLATILE",
      sub_regime: "NEG_GEX + CALM_CONTANGO",
      ticker_price_at_alert: 6001.25,
      entry_price: 4.0,
      take_profit: 6.0,
      stop_loss: 2.6,
      exit_price: 6.0,
      exit_spot: 6014.5,
      profit_loss: 2.0,
      profit_loss_pct: 50.0,
      profit_loss_contract: 200.0,
      exit_reason: "TAKE_PROFIT",
      closed_at: "2026-11-30T15:24:00Z",
      conviction_score: 84,
      signal_reasons: ["EMA9/21/50", "Mom +1.5ATR"],
      panic_mode: false,
      status: "CLOSED",
    };

    const spyAlert = {
      id: 102,
      trade_date: "2026-11-30",
      triggered_at: "2026-11-30T15:30:00Z",
      ticker: "SPY",
      strategy: "LONG_PUT",
      contract: "SPY 598 P",
      expiration: "2026-11-30",
      strike: 598,
      delta: -0.29,
      macro_regime: "TREND_VOLATILE",
      sub_regime: "NEG_GEX + CALM_CONTANGO",
      ticker_price_at_alert: 600.1,
      entry_price: 1.5,
      take_profit: 2.25,
      stop_loss: 0.98,
      exit_price: 0.98,
      exit_spot: 601.2,
      profit_loss: -0.52,
      profit_loss_pct: -34.7,
      profit_loss_contract: -52.0,
      exit_reason: "STOP_LOSS",
      closed_at: "2026-11-30T15:40:00Z",
      conviction_score: 76,
      signal_reasons: ["Breakdown"],
      panic_mode: false,
      status: "CLOSED",
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/live-alerts/history/dates")) {
        return {
          ok: true,
          json: async () => ({
            available_dates: ["2026-11-30", "2026-11-28"],
            latest_date: "2026-11-30",
          }),
        };
      }
      if (url.includes("/api/live-alerts/history?") && url.includes("ticker=SPX")) {
        return {
          ok: true,
          json: async () => ({
            session_date: "2026-11-30",
            ticker: "SPX",
            available_dates: ["2026-11-30", "2026-11-28"],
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
            alerts: [spxAlert],
          }),
        };
      }
      if (url.includes("/api/live-alerts/history?") && url.includes("ticker=SPY")) {
        return {
          ok: true,
          json: async () => ({
            session_date: "2026-11-30",
            ticker: "SPY",
            available_dates: ["2026-11-30", "2026-11-28"],
            summary: {
              total_alerts: 1,
              open_alerts: 0,
              closed_alerts: 1,
              wins: 0,
              losses: 1,
              win_rate_pct: 0.0,
              net_pnl: -0.52,
              net_pnl_contract: -52.0,
            },
            alerts: [spyAlert],
          }),
        };
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    });

    vi.stubGlobal("fetch", fetchMock);

    render(<LiveAlertsHistoryPage />);

    // Initial mount loads available dates cleanly and hides replay-only controls
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/api/live-alerts/history/dates"),
        expect.anything()
      );
      expect(screen.getByText(/Latest in DB:/i)).toBeInTheDocument();
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("group", { name: "Resolution" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Replay Speed/i)).not.toBeInTheDocument();
    expect(screen.getByTestId("session-time-bar")).toBeInTheDocument();
    expect(screen.getByText(/Click Run History to load stored live alerts from SQLite/i)).toBeInTheDocument();

    // Click Run History -> queries SQLite history endpoint for SPX on 2026-11-30
    fireEvent.click(screen.getByRole("button", { name: /Run History/i }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/api/live-alerts/history?date=2026-11-30&ticker=SPX"),
        expect.anything()
      );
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

    const spxRow = screen.getByText(/LONG CALL · 6010 C/).closest("tr")!;
    const spxCells = Array.from(spxRow.querySelectorAll("td"));
    expect(spxCells).toHaveLength(12);
    expect(spxCells[9].textContent?.trim()).toBe("$6,014.50");
    expect(spxCells[10].textContent?.trim()).toBe("14m");
    expect(screen.getByText("1W / 0L")).toBeInTheDocument();
    expect(screen.getByText("+$200")).toBeInTheDocument();

    // Switch ticker to SPY and click Run History
    fireEvent.click(screen.getByRole("button", { name: "SPY" }));
    fireEvent.click(screen.getByRole("button", { name: /Run History/i }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/api/live-alerts/history?date=2026-11-30&ticker=SPY"),
        expect.anything()
      );
    });

    expect(await screen.findByText(/LONG PUT · 598 P/)).toBeInTheDocument();
    expect(screen.getByText("0W / 1L")).toBeInTheDocument();
    expect(screen.getByText("-$52")).toBeInTheDocument();
  });
});
