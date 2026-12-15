import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Last10mSimResponse } from "@/types/market";

vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams("date=2026-12-11"),
}));

import SimulatedLast10MinsPage from "../page";

const MOCK_SIM_2026_12_11: Last10mSimResponse = {
  ticker: "SPX",
  date: "2026-12-11",
  source: "THETADATA_CACHE",
  available_dates: ["2026-12-11", "2026-12-08"],
  wing_width: 10,
  shock_threshold_pts: 3.5,
  otm_cushion_pts: 0,
  skip_month_end: true,
  require_contango: true,
  require_counter_day_trend: true,
  min_moc_bar_pts: 1.5,
  side_mode: "BOTH",
  is_month_end: false,
  day_open: 7275.0,
  total_frames: 2,
  entry_frame_index: 1,
  triggered: true,
  direction: "BULL_PUT_SPREAD",
  spot_1449: 7255.0,
  spot_1451: 7260.5,
  moc_shock_pts: 5.5,
  final_settle_spot: 7263.0,
  final_limit_pnl: 187.4,
  final_natural_pnl: 177.4,
  frames: [
    {
      bar_index: 0,
      time_epoch: 1797021600,
      time_cst: "14:40 CST",
      readiness: "READY_BEFORE_WINDOW",
      headline: "Waiting for 14:49 baseline lock",
      spot: 7255.0,
      vix: 17.5,
      vix1d: 14.0,
      is_contango: true,
      spot_1449: null,
      live_shock_pts: null,
      gates: [],
      signal: null,
      position: null,
    },
    {
      bar_index: 1,
      time_epoch: 1797022260,
      time_cst: "14:51 CST",
      readiness: "ACTIONABLE",
      headline: "MOC BUY WAVE (+5.50 pts) → BULL PUT 7260/7250P (10w)",
      spot: 7260.5,
      vix: 17.5,
      vix1d: 14.0,
      is_contango: true,
      spot_1449: 7255.0,
      live_shock_pts: 5.5,
      gates: [],
      signal: null,
      position: null,
    },
  ],
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("SimulatedLast10MinsPage Play-to-fetch ThetaData", () => {
  it("shows uncached notice without auto-fetching, then fetches once with fetch_if_missing=true on Play and starts playback", async () => {
    const postPayloads: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/last10m/simulate/dates")) {
        return {
          ok: true,
          json: async () => ({
            available_dates: ["2026-12-08"],
            latest_date: "2026-12-08",
          }),
        };
      }
      if (url.includes("/api/last10m/simulate") && init?.method === "POST") {
        const body = JSON.parse(String(init.body || "{}")) as Record<string, unknown>;
        postPayloads.push(body);
        return {
          ok: true,
          json: async () => MOCK_SIM_2026_12_11,
        };
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<SimulatedLast10MinsPage />);

    // Notice renders for uncached date 2026-12-11 and no simulate POST fires automatically
    await waitFor(() => {
      expect(screen.getByText(/No local cache for/i)).toHaveTextContent(
        /No local cache for 2026-12-11/i
      );
    });
    expect(postPayloads).toHaveLength(0);

    // Clicking Play triggers a single POST with fetch_if_missing: true and starts playback
    fireEvent.click(screen.getByRole("button", { name: /Play/i }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Pause/i })).toBeInTheDocument();
    });

    expect(postPayloads).toHaveLength(1);
    expect(postPayloads[0]).toMatchObject({
      ticker: "SPX",
      date: "2026-12-11",
      fetch_if_missing: true,
    });
    expect(screen.getByText(/14:40 CST/)).toBeInTheDocument();
  });
});
