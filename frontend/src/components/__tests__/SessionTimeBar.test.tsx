import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { SessionTimeBar } from "@/components/SessionTimeBar";
import { formatDurationHeld, getCstSessionProgressPct } from "@/lib/timezone";
import type { LiveAlertRecord } from "@/types/market";

afterEach(() => {
  cleanup();
});

describe("timezone timeline & duration helpers", () => {
  it("maps CST timestamps to clamped [0, 100] percentages across 08:30 AM – 03:00 PM CST", () => {
    // 2026-11-23 is Standard Time (CST = UTC-6)
    expect(getCstSessionProgressPct("2026-11-23T14:00:00Z")).toBe(0); // 08:00 CST -> clamped 0
    expect(getCstSessionProgressPct("2026-11-23T14:30:00Z")).toBe(0); // 08:30 CST -> 0%
    expect(getCstSessionProgressPct("2026-11-23T17:45:00Z")).toBe(50); // 11:45 CST -> 50%
    expect(getCstSessionProgressPct("2026-11-23T21:00:00Z")).toBe(100); // 15:00 CST -> 100%
    expect(getCstSessionProgressPct("2026-11-23T22:00:00Z")).toBe(100); // 16:00 CST -> clamped 100
    expect(getCstSessionProgressPct(null)).toBeNull();
  });

  it("formats Time Held cleanly across seconds, minutes, and hours", () => {
    expect(formatDurationHeld(null, "2026-11-23T15:00:00Z")).toBe("—");
    expect(formatDurationHeld("2026-11-23T15:00:00Z", "2026-11-23T15:00:00Z")).toBe("0s");
    expect(formatDurationHeld("2026-11-23T15:00:00Z", "2026-11-23T15:00:45Z")).toBe("45s");
    expect(formatDurationHeld("2026-11-23T15:00:00Z", "2026-11-23T15:05:00Z")).toBe("5m");
    expect(formatDurationHeld("2026-11-23T15:00:00Z", "2026-11-23T15:05:12Z")).toBe("5m 12s");
    expect(formatDurationHeld("2026-11-23T15:00:00Z", "2026-11-23T16:15:00Z")).toBe("1h 15m");
    expect(formatDurationHeld("2026-11-23T15:00:00Z", "2026-11-23T16:15:09Z")).toBe("1h 15m 09s");
  });
});

describe("SessionTimeBar", () => {
  it("renders CST axis labels, green entry dots, red exit dots, and hover tooltips", () => {
    const alerts: LiveAlertRecord[] = [
      {
        id: 1,
        trade_date: "2026-11-23",
        triggered_at: "2026-11-23T15:35:00Z", // 09:35 CST (~16.67%)
        ticker: "SPX",
        strategy: "LONG_CALL",
        contract: "SPX 6005 C",
        expiration: "2026-11-23",
        strike: 6005,
        delta: 0.3,
        macro_regime: "TREND_VOLATILE",
        sub_regime: "NEG_GEX + CALM_CONTANGO",
        ticker_price_at_alert: 5985.4,
        entry_price: 4.0,
        take_profit: 6.0,
        stop_loss: 2.6,
        exit_price: 6.0,
        exit_spot: 6012.0,
        profit_loss: 2.0,
        profit_loss_pct: 50.0,
        profit_loss_contract: 200.0,
        exit_reason: "TAKE_PROFIT",
        closed_at: "2026-11-23T17:45:00Z", // 11:45 CST (50%)
        conviction_score: 84,
        signal_reasons: ["EMA9/21/50"],
        panic_mode: false,
        status: "CLOSED",
      },
      {
        id: 2,
        trade_date: "2026-11-23",
        triggered_at: "2026-11-23T18:30:00Z", // 12:30 CST (~61.54%)
        ticker: "SPY",
        strategy: "LONG_PUT",
        contract: "SPY 595 P",
        expiration: "2026-11-23",
        strike: 595,
        delta: -0.29,
        macro_regime: "MEAN_REVERSION",
        sub_regime: "POS_GEX + CALM_CONTANGO",
        ticker_price_at_alert: 598.1,
        entry_price: 2.2,
        take_profit: 3.3,
        stop_loss: 1.43,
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
    ];

    const { container } = render(
      <SessionTimeBar
        currentTimestamp="2026-11-23T19:22:30Z"
        currentTimeCst="13:22:30 CST"
        alerts={alerts}
      />
    );

    expect(screen.getByText("08:30 AM")).toBeInTheDocument();
    expect(screen.getByText("03:00 PM CST")).toBeInTheDocument();
    expect(screen.getByText("13:22:30 CST")).toBeInTheDocument();

    const entryDots = container.querySelectorAll('[data-marker="entry"]');
    const exitDots = container.querySelectorAll('[data-marker="exit"]');
    expect(entryDots).toHaveLength(2);
    expect(exitDots).toHaveLength(1);

    // Closed exit marker at 11:45 CST sits at 50%
    expect((exitDots[0].parentElement as HTMLElement).style.left).toBe("50%");

    // Hovering red exit dot reveals rich tooltip
    fireEvent.mouseEnter(exitDots[0]);
    const tooltip = screen.getByRole("tooltip");
    expect(tooltip.textContent).toContain("SPX 6005 C");
    expect(tooltip.textContent).toContain("TAKE_PROFIT");
    expect(tooltip.textContent).toContain("2h 10m");
    expect(tooltip.textContent).toContain("+$2.00");
  });
});
