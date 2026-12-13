import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SidebarNav, SIDEBAR_GROUPS_STORAGE_KEY } from "@/components/SidebarNav";
import { ALL_NAV_ITEMS, NAV_SECTIONS } from "@/config/navigation";

let mockPathname = "/";

vi.mock("next/navigation", () => ({
  usePathname: () => mockPathname,
}));

vi.mock("@/context/MarketStreamContext", () => ({
  useMarketStreamContext: () => ({
    ticker: "SPX",
    marketState: null,
    candles: [],
    positions: [],
    alerts: [],
    health: { mock_mode: false, ws_clients: 1 },
    status: "connected",
  }),
}));

beforeEach(() => {
  mockPathname = "/";
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("SidebarNav & NAV_SECTIONS", () => {
  it("orders demarcated groups cleanly, places GEX & Volatility after Live Terminal, and renames Simulation to Simulated Live Terminal", () => {
    expect(NAV_SECTIONS.map((s) => s.id)).toEqual([
      "terminal",
      "live-alerts-group",
      "iron-condor-group",
      "last-30-mins-group",
      "last-10-mins-group",
      "last-5-mins-group",
      "midday-butterfly-group",
      "wall-break-group",
      "gamma-flip-group",
      "crowded-flow-group",
      "replay-backtest-group",
      "execution-risk-group",
      "system",
    ]);

    // Top Terminal section: Live Terminal -> GEX & Volatility -> Consolidated Live Alerts -> Predicted Close Price -> divider
    const terminal = NAV_SECTIONS[0];
    expect(terminal.items.map((i) => i.fullLabel)).toEqual([
      "Live Terminal",
      "GEX & Volatility",
      "Consolidated Live Alerts",
      "SPX Close & Post-MOC",
    ]);
    expect(terminal.dividerAfter).toBe(true);

    // Each strategy section ends with a demarcation line
    for (const id of [
      "live-alerts-group",
      "iron-condor-group",
      "last-30-mins-group",
      "last-10-mins-group",
      "last-5-mins-group",
      "midday-butterfly-group",
      "wall-break-group",
      "gamma-flip-group",
      "crowded-flow-group",
      "replay-backtest-group",
      "execution-risk-group",
    ]) {
      const sec = NAV_SECTIONS.find((s) => s.id === id);
      expect(sec?.dividerAfter).toBe(true);
    }

    // Simulation renamed to Simulated Live Terminal under Replay & Backtest
    const simItem = ALL_NAV_ITEMS.find((i) => i.href === "/simulation");
    expect(simItem?.label).toBe("Simulated Live Terminal");
    expect(simItem?.fullLabel).toBe("Simulated Live Terminal");
  });

  it("starts with strategy groups collapsed on Live Terminal, renders demarcation dividers, and persists manual toggles + Expand/Collapse all", () => {
    const { container } = render(
      <SidebarNav
        collapsed={false}
        onToggleCollapse={vi.fn()}
        mobileOpen={false}
        onCloseMobile={vi.fn()}
      />
    );

    // Core terminal links always visible
    expect(screen.getByRole("link", { name: "Live Terminal" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "GEX & Volatility" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Consolidated Live Alerts" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "SPX Close & Post-MOC" })).toBeInTheDocument();

    // Demarcation lines exist after each demarcated section
    expect(container.querySelector('[data-nav-divider-after="terminal"]')).toBeInTheDocument();
    expect(container.querySelector('[data-nav-divider-after="live-alerts-group"]')).toBeInTheDocument();
    expect(container.querySelector('[data-nav-divider-after="iron-condor-group"]')).toBeInTheDocument();
    expect(container.querySelector('[data-nav-divider-after="last-30-mins-group"]')).toBeInTheDocument();
    expect(container.querySelector('[data-nav-divider-after="last-10-mins-group"]')).toBeInTheDocument();
    expect(container.querySelector('[data-nav-divider-after="last-5-mins-group"]')).toBeInTheDocument();
    expect(container.querySelector('[data-nav-divider-after="midday-butterfly-group"]')).toBeInTheDocument();
    expect(container.querySelector('[data-nav-divider-after="wall-break-group"]')).toBeInTheDocument();
    expect(container.querySelector('[data-nav-divider-after="gamma-flip-group"]')).toBeInTheDocument();
    expect(container.querySelector('[data-nav-divider-after="crowded-flow-group"]')).toBeInTheDocument();

    // Strategy groups collapsed by default -> child links hidden initially
    expect(screen.queryByRole("link", { name: "Live Last 30 Mins" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Simulated Live Terminal" })).not.toBeInTheDocument();

    // Clicking Last 30 Mins expands its 3 concise child links and persists to localStorage
    const l30Btn = screen.getByRole("button", { name: "Last 30 Mins" });
    expect(l30Btn).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(l30Btn);
    expect(l30Btn).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("link", { name: "Live Last 30 Mins" })).toHaveTextContent("Live");
    expect(screen.getByRole("link", { name: "Simulated Last 30 Mins" })).toHaveTextContent("Simulated");
    expect(screen.getByRole("link", { name: "Historical Last 30 Mins" })).toHaveTextContent("Historical");

    const saved = JSON.parse(window.localStorage.getItem(SIDEBAR_GROUPS_STORAGE_KEY) || "{}");
    expect(saved["last-30-mins-group"]).toBe(true);

    // Expand all opens every strategy group including Replay & Backtest -> Simulated Live Terminal
    fireEvent.click(screen.getByRole("button", { name: /Expand all/i }));
    expect(screen.getByRole("link", { name: "Simulated Live Terminal" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Live Midday Butterfly" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Live Wall-Break" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Live Gamma-Flip Cross" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Live Crowded-Flow Fade" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Live Last 10 Mins" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Live Last 5 Mins" })).toBeInTheDocument();

    // Collapse all folds all collapsible groups back
    fireEvent.click(screen.getByRole("button", { name: /Collapse all/i }));
    expect(screen.queryByRole("link", { name: "Simulated Live Terminal" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Live Last 30 Mins" })).not.toBeInTheDocument();
  });

  it("auto-expands the collapsible strategy group containing the active route", () => {
    mockPathname = "/midday-butterfly";

    render(
      <SidebarNav
        collapsed={false}
        onToggleCollapse={vi.fn()}
        mobileOpen={false}
        onCloseMobile={vi.fn()}
      />
    );

    expect(screen.getByRole("button", { name: "Midday Butterfly" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("link", { name: "Live Midday Butterfly" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Wall-Break" })).toHaveAttribute("aria-expanded", "false");
  });
});
