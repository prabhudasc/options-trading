import type { LucideIcon } from "lucide-react";
import {
  Activity,
  BarChart3,
  Bell,
  Briefcase,
  CalendarRange,
  FastForward,
  History,
  PlayCircle,
  Radio,
  Settings,
  ShieldAlert,
  Zap,
} from "lucide-react";

export type NavBadgeKey = "openPositions" | "alertsCount" | "breakerActive";

export interface NavItem {
  id: string;
  label: string;
  shortLabel: string;
  href: string;
  icon: LucideIcon;
  description: string;
  badgeKey?: NavBadgeKey;
}

export interface NavSection {
  title: string;
  items: NavItem[];
}

/**
 * Central left-navigation registry.
 * To add a new screen in the future, append an item here and create `src/app/<href>/page.tsx`.
 */
export const NAV_SECTIONS: NavSection[] = [
  {
    title: "Live Desk",
    items: [
      {
        id: "terminal",
        label: "Live Terminal",
        shortLabel: "Terminal",
        href: "/",
        icon: Activity,
        description: "Candlesticks, Walls, GEX Profile & Active Trade Ticket",
      },
      {
        id: "live-alerts",
        label: "Live Alerts",
        shortLabel: "Live Alerts",
        href: "/live-alerts",
        icon: Radio,
        description: "Real-time ThetaData OTM alerts during active session (08:30–15:00 CST)",
      },
      {
        id: "simulated-live-alerts",
        label: "Simulated Live Alerts",
        shortLabel: "Sim Alerts",
        href: "/simulated-live-alerts",
        icon: FastForward,
        description: "Replay a historical trading day at 1x–60x to watch Live Alerts open and close",
      },
      {
        id: "live-alerts-history",
        label: "Live Alerts History",
        shortLabel: "History",
        href: "/live-alerts-history",
        icon: History,
        description: "Query archived daily Live Alerts directly from SQLite by date and ticker",
      },
      {
        id: "gex",
        label: "GEX & Volatility",
        shortLabel: "GEX / Vol",
        href: "/gex",
        icon: BarChart3,
        description: "Dealer gamma walls, gamma flip & volatility term structure",
      },
      {
        id: "simulation",
        label: "Simulation",
        shortLabel: "Simulation",
        href: "/simulation",
        icon: PlayCircle,
        description: "ThetaData historical intraday market replay & strategy simulation",
      },
      {
        id: "backtest",
        label: "OTM Backtest",
        shortLabel: "Backtest",
        href: "/backtest",
        icon: Zap,
        description: "Focused SPX/SPY OTM Buy Call & Buy Put historical backtester",
      },
      {
        id: "backtest-range",
        label: "Weekly/Monthly OTM Backtest",
        shortLabel: "Range BT",
        href: "/backtest-range",
        icon: CalendarRange,
        description: "Multi-day daily, weekly & monthly OTM Call/Put P&L and regime backtester",
      },
    ],
  },
  {
    title: "Execution & Risk",
    items: [
      {
        id: "positions",
        label: "Positions & Exits",
        shortLabel: "Positions",
        href: "/positions",
        icon: Briefcase,
        description: "Tracked paper spreads with 50% TP & 2x SL mechanical monitor",
        badgeKey: "openPositions",
      },
      {
        id: "alerts",
        label: "Alert & Ticket Log",
        shortLabel: "Alerts",
        href: "/alerts",
        icon: Bell,
        description: "Chronological SQLite log of fired trade tickets and exits",
        badgeKey: "alertsCount",
      },
      {
        id: "risk",
        label: "Risk & Blackouts",
        shortLabel: "Risk",
        href: "/risk",
        icon: ShieldAlert,
        description: "Circuit breakers, opening lockout & macro blackout calendar",
        badgeKey: "breakerActive",
      },
    ],
  },
  {
    title: "System",
    items: [
      {
        id: "settings",
        label: "System & Feeds",
        shortLabel: "System",
        href: "/settings",
        icon: Settings,
        description: "Engine health, ThetaData / Mock controls & webhook status",
      },
    ],
  },
];
