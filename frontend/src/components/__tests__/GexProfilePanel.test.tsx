import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { GexProfilePanel } from "@/components/GexProfilePanel";
import { IntradayGexTimelineChart } from "@/components/IntradayGexTimelineChart";
import type { GexHistoryPoint, MarketStatePayload } from "@/types/market";

function makeState(overrides?: Partial<MarketStatePayload["gex"]> & { timestamp?: string; ticker?: string; spot?: number }): MarketStatePayload {
  return {
    timestamp: overrides?.timestamp ?? "2026-12-04T14:35:00Z", // 08:35 CST
    ticker: overrides?.ticker ?? "SPX",
    spot: overrides?.spot ?? 7325.0,
    vix: 18.0,
    vix1d: 13.0,
    regime: "MEAN_REVERSION",
    gex: {
      net_gex: overrides?.net_gex ?? 1_500_000_000,
      call_wall: overrides?.call_wall ?? 7380,
      put_wall: overrides?.put_wall ?? 7260,
      gamma_flip: overrides?.gamma_flip ?? 7310.0,
      expected_move: overrides?.expected_move ?? 32.5,
      profile: overrides?.profile ?? [
        { strike: 7260, net_gex: -400_000_000 },
        { strike: 7325, net_gex: 200_000_000 },
        { strike: 7380, net_gex: 600_000_000 },
      ],
    },
    active_ticket: null,
    circuit_breaker: { active: false, reason: null },
  };
}

describe("GexProfilePanel Intraday Shift Tracker", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it("captures opening baseline, persists to localStorage, tracks live deltas, and re-pins on Pin Now", () => {
    const opening = makeState();
    const { rerender } = render(<GexProfilePanel marketState={opening} />);

    // Opening baseline captured at 08:35 CST -> all deltas flat initially
    expect(screen.getByText(/Baseline: 08:35 CST/i)).toBeTruthy();
    expect(screen.getByTestId("net-gex-delta").textContent).toBe("Δ $0");
    expect(screen.getByTestId("call-wall-delta").textContent).toBe("—");
    expect(screen.getByTestId("put-wall-delta").textContent).toBe("—");
    expect(screen.getByTestId("gamma-flip-delta").textContent).toBe("—");
    expect(window.localStorage.getItem("gex_baseline_v1:SPX:2026-12-04")).not.toBeNull();

    // Live GEX shifts later in the session (10:15 CST)
    const shifted = makeState({
      timestamp: "2026-12-04T16:15:00Z", // 10:15 CST
      net_gex: 1_920_000_000, // +$420.0M
      call_wall: 7395,        // +15
      put_wall: 7250,         // -10
      gamma_flip: 7318.5,     // +8.5
    });
    rerender(<GexProfilePanel marketState={shifted} />);

    expect(screen.getByTestId("net-gex-delta").textContent).toBe("Δ +$420.0M");
    expect(screen.getByTestId("call-wall-delta").textContent).toBe("↑ +15");
    expect(screen.getByTestId("put-wall-delta").textContent).toBe("↓ -10");
    expect(screen.getByTestId("gamma-flip-delta").textContent).toBe("↑ +8.5");
    expect(screen.getByTestId("gex-net-sparkline")).toBeTruthy();

    // Clicking Pin Now re-anchors baseline to 10:15 CST and zeroes all deltas
    fireEvent.click(screen.getByRole("button", { name: /Pin Now/i }));
    expect(screen.getByText(/Baseline: 10:15 CST/i)).toBeTruthy();
    expect(screen.getByTestId("net-gex-delta").textContent).toBe("Δ $0");
    expect(screen.getByTestId("call-wall-delta").textContent).toBe("—");
    expect(screen.getByTestId("put-wall-delta").textContent).toBe("—");
    expect(screen.getByTestId("gamma-flip-delta").textContent).toBe("—");
  });

  it("hydrates existing localStorage baseline across remounts for the same ticker and CST date", () => {
    window.localStorage.setItem(
      "gex_baseline_v1:SPX:2026-12-04",
      JSON.stringify({
        ticker: "SPX",
        dateCst: "2026-12-04",
        capturedAt: "2026-12-04T14:30:00Z", // 08:30 CST
        net_gex: 1_000_000_000,
        call_wall: 7360,
        put_wall: 7260,
        gamma_flip: 7300.0,
      })
    );

    render(
      <GexProfilePanel
        marketState={makeState({
          timestamp: "2026-12-04T17:00:00Z", // 11:00 CST
          net_gex: 750_000_000, // -$250.0M
          call_wall: 7370,      // +10
          put_wall: 7275,       // +15
          gamma_flip: 7295.5,   // -4.5
        })}
      />
    );

    expect(screen.getByText(/Baseline: 08:30 CST/i)).toBeTruthy();
    expect(screen.getByTestId("net-gex-delta").textContent).toBe("Δ -$250.0M");
    expect(screen.getByTestId("call-wall-delta").textContent).toBe("↑ +10");
    expect(screen.getByTestId("put-wall-delta").textContent).toBe("↑ +15");
    expect(screen.getByTestId("gamma-flip-delta").textContent).toBe("↓ -4.5");

    // Guide toggle opens and closes the 4-pattern GEX shift cheat-sheet
    expect(screen.queryByTestId("gex-shift-guide")).toBeNull();
    const guideBtn = screen.getByRole("button", { name: /Toggle GEX shift guide/i });
    fireEvent.click(guideBtn);
    expect(screen.getByTestId("gex-shift-guide").textContent).toContain("Pinning day");
    expect(screen.getByTestId("gex-shift-guide").textContent).toContain("Bullish melt-up");
    fireEvent.click(guideBtn);
    expect(screen.queryByTestId("gex-shift-guide")).toBeNull();
  });

  it("renders IntradayGexTimelineChart readout, shifts, and date selection", () => {
    const onSelectDate = vi.fn();
    const pts: GexHistoryPoint[] = [
      {
        time: 1796394600,
        time_cst: "08:30 CST",
        spot: 7349.54,
        net_gex: -4_420_000_000,
        call_wall: 7450,
        put_wall: 7350,
        gamma_flip: 7354.9,
        expected_move: 50.5,
        vix: 19.0,
        vix1d: 14.0,
        regime: "TREND_VOLATILE",
      },
      {
        time: 1796416200,
        time_cst: "14:30 CST",
        spot: 7296.73,
        net_gex: -15_230_000_000,
        call_wall: 7375,
        put_wall: 7300,
        gamma_flip: 7329.4,
        expected_move: 12.7,
        vix: 19.5,
        vix1d: 15.0,
        regime: "TREND_VOLATILE",
      },
    ];

    render(
      <IntradayGexTimelineChart
        ticker="SPX"
        selectedDate="2026-12-04"
        availableDates={["2026-12-04", "2026-12-03"]}
        source="RECORDED_LIVE"
        points={pts}
        loading={false}
        error={null}
        onSelectDate={onSelectDate}
      />
    );

    const readout = screen.getByTestId("gex-timeline-readout").textContent ?? "";
    expect(readout).toContain("14:30 CST");
    expect(readout).toContain("7296.73");
    expect(readout).toContain("7375");
    expect(readout).toContain("-75");
    expect(readout).toContain("7300");
    expect(readout).toContain("-50");

    fireEvent.click(screen.getByRole("button", { name: "12-03" }));
    expect(onSelectDate).toHaveBeenCalledWith("2026-12-03");
  });
});
