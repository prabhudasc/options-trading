import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import HistoricalMiddayButterflyPage from "@/app/historical-midday-butterfly/page";
import { MIDDAY_BUTTERFLY_STORAGE_KEY } from "@/components/MiddayButterflyControlsBar";

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const MOCK_FLY_BT = {
  ticker: "SPX",
  start_date: "2024-12-02",
  end_date: "2026-12-03",
  available_start_date: "2024-12-02",
  available_end_date: "2026-12-03",
  wing_width: 20,
  entry_time_cst: "12:00",
  require_pos_gex: true,
  require_contango: true,
  summary: {
    total_days_scanned: 498,
    total_trades: 261,
    skipped_days: 237,
    wins: 155,
    losses: 106,
    win_rate_pct: 59.4,
    avg_credit_limit: 11.47,
    avg_credit_natural: 11.18,
    avg_max_risk_contract: 858,
    total_limit_pnl: 33513,
    total_natural_pnl: 30606,
    avg_trade_limit_pnl: 128.4,
    profit_factor: 1.56,
    max_drawdown: -3182,
    t_stat: 3.09,
    sharpe_ratio: 2.18,
    green_months: 19,
    total_months: 25,
    max_consecutive_losses: 5,
  },
  quarterly: [
    { period: "2026Q4", trades: 28, wins: 19, limit_pnl: 6933, natural_pnl: 6600 },
  ],
  monthly: [
    { period: "2026-11", trades: 12, wins: 8, limit_pnl: 3100, natural_pnl: 2950 },
    { period: "2026-12", trades: 2, wins: 2, limit_pnl: 1400, natural_pnl: 1350 },
  ],
  equity_curve: [
    {
      date: "2026-12-02",
      daily_limit_pnl: 700,
      cumulative_limit_pnl: 32813,
      cumulative_natural_pnl: 29930,
      strategy: null,
      is_win: true,
    },
    {
      date: "2026-12-03",
      daily_limit_pnl: 700,
      cumulative_limit_pnl: 33513,
      cumulative_natural_pnl: 30606,
      strategy: null,
      is_win: true,
    },
  ],
  trades: [
    {
      date: "2026-12-03",
      entry_time_cst: "12:00 CST",
      spot_entry: 6001.5,
      settle_spot: 6005.0,
      move_pts: 3.5,
      net_gex: 450000000,
      vix: 15.8,
      vix1d: 12.4,
      center_strike: 6000,
      long_put_strike: 5980,
      long_call_strike: 6020,
      wing_width: 20,
      credit_mid: 11.8,
      credit_limit: 11.6,
      credit_natural: 11.4,
      max_risk_contract: 845,
      payout: 5.0,
      limit_pnl: 654.8,
      natural_pnl: 634.8,
      cumulative_limit_pnl: 33513,
      is_win: true,
      max_loss: false,
    },
    {
      date: "2026-11-24",
      entry_time_cst: "12:00 CST",
      spot_entry: 5950.25,
      settle_spot: 5952.0,
      move_pts: 1.75,
      net_gex: 380000000,
      vix: 16.0,
      vix1d: 13.1,
      center_strike: 5950,
      long_put_strike: 5930,
      long_call_strike: 5970,
      wing_width: 20,
      credit_mid: 11.5,
      credit_limit: 11.3,
      credit_natural: 11.1,
      max_risk_contract: 875,
      payout: 2.0,
      limit_pnl: 924.8,
      natural_pnl: 904.8,
      cumulative_limit_pnl: 32113,
      is_win: true,
      max_loss: false,
    },
  ],
};

describe("HistoricalMiddayButterflyPage", () => {
  it("defaults strictly to Live Rules Parity ignoring stale localStorage, unlocks Research Mode bounded to 11:45–12:45 CST, and resets cleanly", async () => {
    // Seed stale non-Live localStorage to prove Historical ignores it on load
    window.localStorage.setItem(
      MIDDAY_BUTTERFLY_STORAGE_KEY,
      JSON.stringify({ wingWidth: 15, entryTime: "12:30", requirePosGex: false })
    );

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/midday-butterfly/backtest") && init?.method === "POST") {
        return { ok: true, json: async () => MOCK_FLY_BT };
      }
      throw new Error(`Unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<HistoricalMiddayButterflyPage />);

    await waitFor(() => {
      expect(screen.getByText("59.4%")).toBeInTheDocument();
    });

    // Initial POST strictly matches Live 20-Wide 12:00-12:15 POS_GEX + Contango playbook
    const firstBody = JSON.parse(String(fetchMock.mock.calls[0][1]?.body || "{}"));
    expect(firstBody.wing_width).toBe(20);
    expect(firstBody.entry_time_cst).toBe("12:00");
    expect(firstBody.require_pos_gex).toBe(true);
    expect(firstBody.require_contango).toBe(true);
    expect(firstBody.skip_wednesday).toBe(true);
    expect(firstBody.skip_thursday).toBe(true);
    expect(firstBody.skip_month_end).toBe(true);
    expect(firstBody.skip_extended_hod_rally).toBe(true);
    expect(firstBody.require_inside_0dte_walls).toBe(true);
    expect(firstBody.skip_steep_wing_smile).toBe(true);
    expect(firstBody.skip_low_vix_hod_creep).toBe(true);

    expect(screen.getByText(/Live Rules Parity Locked/i)).toBeInTheDocument();
    expect(screen.queryByLabelText("Butterfly entry time CST")).not.toBeInTheDocument();

    expect(screen.getAllByText("+$33,513").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("Spot Price")).toBeInTheDocument();
    expect(screen.getByText("6001.50")).toBeInTheDocument();
    expect(screen.getByText("5950.25")).toBeInTheDocument();

    // Monthly click-to-filter isolates 2026-11
    expect(screen.getByText(/Monthly P&L Breakdown/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /2026-11/i }));
    expect(screen.getByText("5950.25")).toBeInTheDocument();
    expect(screen.queryByText("6001.50")).not.toBeInTheDocument();

    // Unlock Research Mode -> entry times strictly bounded to 11:45–12:45 CST (no 13:00!)
    fireEvent.click(screen.getByRole("button", { name: /Unlock Research Mode/i }));
    const entrySelect = screen.getByLabelText("Butterfly entry time CST") as HTMLSelectElement;
    expect(Array.from(entrySelect.options).map((o) => o.value)).toEqual([
      "11:45",
      "12:00",
      "12:15",
      "12:30",
      "12:45",
    ]);

    fireEvent.click(screen.getByRole("button", { name: "15-Wide (~$515 risk)" }));
    await waitFor(() => {
      const lastBody = JSON.parse(
        String(fetchMock.mock.calls[fetchMock.mock.calls.length - 1][1]?.body || "{}")
      );
      expect(lastBody.wing_width).toBe(15);
    });

    // Click Lock to Live Rules -> snaps back to locked 20-Wide 12:00 CST Live Parity
    fireEvent.click(screen.getByRole("button", { name: /Lock to Live Rules/i }));
    expect(screen.getByText(/Live Rules Parity Locked/i)).toBeInTheDocument();
    await waitFor(() => {
      const resetBody = JSON.parse(
        String(fetchMock.mock.calls[fetchMock.mock.calls.length - 1][1]?.body || "{}")
      );
      expect(resetBody.wing_width).toBe(20);
      expect(resetBody.entry_time_cst).toBe("12:00");
    });
  });
});
