import type { LucideIcon } from "lucide-react";
import {
  Activity,
  BarChart3,
  Bell,
  Briefcase,
  CalendarRange,
  Crosshair,
  FastForward,
  History,
  LineChart,
  PlayCircle,
  Radio,
  Settings,
  ShieldAlert,
  Timer,
  TrendingUp,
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
        id: "last-30-mins",
        label: "Live Last 30 Mins",
        shortLabel: "Live 30m",
        href: "/last-30-mins",
        icon: Timer,
        description: "Live 14:30 CST GEX Wall-Intact readiness tracker & exact 25–35Δ credit spread ticket",
      },
      {
        id: "simulated-last-30-mins",
        label: "Simulated Last 30 Mins",
        shortLabel: "Sim 30m",
        href: "/simulated-last-30-mins",
        icon: FastForward,
        description: "Minute-by-minute replay of Live Last 30 Mins readiness, credit spread fill & MTM P&L",
      },
      {
        id: "historical-last-30-mins",
        label: "Historical Last 30 Mins",
        shortLabel: "Hist 30m",
        href: "/historical-last-30-mins",
        icon: LineChart,
        description: "Built-in 2-year historical backtest for 14:15–14:35 CST GEX Wall-Intact credit spreads",
      },
      {
        id: "midday-butterfly",
        label: "Live Midday Butterfly",
        shortLabel: "Live Fly",
        href: "/midday-butterfly",
        icon: Crosshair,
        description: "Live 12:00 CST POS_GEX + Contango ATM Iron Butterfly (20w/15w) readiness & order desk",
      },
      {
        id: "simulated-midday-butterfly",
        label: "Simulated Midday Butterfly",
        shortLabel: "Sim Fly",
        href: "/simulated-midday-butterfly",
        icon: FastForward,
        description: "Minute-by-minute replay of Live Midday Butterfly readiness, 4-leg fill & afternoon MTM P&L",
      },
      {
        id: "historical-midday-butterfly",
        label: "Historical Midday Butterfly",
        shortLabel: "Hist Fly",
        href: "/historical-midday-butterfly",
        icon: TrendingUp,
        description: "2-year historical backtest for 11:45–13:00 CST POS_GEX ATM Iron Butterflies",
      },
      {
        id: "wall-break",
        label: "Live Wall-Break",
        shortLabel: "Live WB",
        href: "/wall-break",
        icon: Zap,
        description: "Live 12:30–14:30 CST NEG_GEX Wall-Break Debit Vertical desk with 5 protective gates",
      },
      {
        id: "simulated-wall-break",
        label: "Simulated Wall-Break",
        shortLabel: "Sim WB",
        href: "/simulated-wall-break",
        icon: FastForward,
        description: "Minute-by-minute replay of Dynamic NEG_GEX Wall-Break triggers, 2-leg fill & MTM P&L",
      },
      {
        id: "historical-wall-break",
        label: "Historical Wall-Break",
        shortLabel: "Hist WB",
        href: "/historical-wall-break",
        icon: TrendingUp,
        description: "Multi-year historical backtest for Dynamic NEG_GEX Wall-Break Debit Verticals",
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
