import type { LucideIcon } from "lucide-react";
import {
  Activity,
  ArrowLeftRight,
  BarChart3,
  Bell,
  BellRing,
  Briefcase,
  CalendarRange,
  Clock,
  Crosshair,
  FastForward,
  Flame,
  History,
  Layers,
  LineChart,
  PlayCircle,
  Radio,
  Settings,
  ShieldAlert,
  Target,
  Timer,
  TrendingUp,
  Waves,
  Zap,
} from "lucide-react";

export type NavBadgeKey =
  | "openPositions"
  | "alertsCount"
  | "breakerActive"
  | "consolidatedAlerts"
  | "predictedCloseLive";
export type NavItemTone = "live" | "simulated" | "historical" | "default";
export type NavSessionPhase = "MORNING" | "MIDDAY" | "CLOSING_BELL";

export interface NavItem {
  id: string;
  /** Concise label shown inside the sidebar list (e.g. "Live", "Simulated", "Historical"). */
  label: string;
  /** Unambiguous full screen name used for tooltips, aria-labels, and compact icon-rail titles. */
  fullLabel: string;
  shortLabel: string;
  href: string;
  icon: LucideIcon;
  description: string;
  tone?: NavItemTone;
  badgeKey?: NavBadgeKey;
}

export interface NavSection {
  id: string;
  title: string;
  icon?: LucideIcon;
  collapsible?: boolean;
  defaultOpen?: boolean;
  dividerAfter?: boolean;
  /** Session phase divider rendered right above the first strategy group in that phase. */
  sessionPhase?: NavSessionPhase;
  phaseHeader?: string;
  /** Compact CST start-time badge displayed on the group header (e.g. "08:55", "14:51"). */
  timeTag?: string;
  /** Minute-of-day CST intervals [startMin, endMin) when this desk is actively live. */
  activeWindowsCst?: [number, number][];
  items: NavItem[];
}

/**
 * Return true when the current Chicago (CST/CDT) weekday minute-of-day falls inside
 * any active live trigger window configured on the given navigation section.
 */
export function isSectionActiveNowCst(
  section: NavSection,
  cstMinutes: number,
  isWeekday: boolean
): boolean {
  if (!isWeekday || !section.activeWindowsCst || section.activeWindowsCst.length === 0) {
    return false;
  }
  return section.activeWindowsCst.some(
    ([startMin, endMin]) => cstMinutes >= startMin && cstMinutes < endMin
  );
}

/**
 * Central left-navigation registry.
 * Strategy groups are ordered chronologically as the 0DTE trading day progresses
 * from 08:30 AM CST to 03:00 PM CST (Morning -> Midday -> Closing Bell).
 */
export const NAV_SECTIONS: NavSection[] = [
  {
    id: "terminal",
    title: "Terminal",
    collapsible: false,
    defaultOpen: true,
    dividerAfter: true,
    items: [
      {
        id: "terminal",
        label: "Live Terminal",
        fullLabel: "Live Terminal",
        shortLabel: "Terminal",
        href: "/",
        icon: Activity,
        tone: "live",
        description: "Candlesticks, Walls, GEX Profile & Active Trade Ticket",
      },
      {
        id: "gex",
        label: "GEX & Volatility",
        fullLabel: "GEX & Volatility",
        shortLabel: "GEX / Vol",
        href: "/gex",
        icon: BarChart3,
        tone: "default",
        description: "Dealer gamma walls, gamma flip & volatility term structure",
      },
      {
        id: "consolidated-alerts",
        label: "Consolidated Live Alerts",
        fullLabel: "Consolidated Live Alerts",
        shortLabel: "All Alerts",
        href: "/consolidated-alerts",
        icon: BellRing,
        tone: "live",
        badgeKey: "consolidatedAlerts",
        description: "Unified real-time feed of gate-passed alerts across all 10 live strategy desks",
      },
      {
        id: "predicted-close",
        label: "SPX Close & Post-MOC",
        fullLabel: "SPX Close & Post-MOC",
        shortLabel: "Close/MOC",
        href: "/predicted-close",
        icon: Target,
        tone: "live",
        badgeKey: "predictedCloseLive",
        description: "14:45–15:00 CST Dealer GEX close estimator + 14:51 Post-MOC Imbalance Follow desk",
      },
    ],
  },
  {
    id: "consolidated-alerts-group",
    title: "Consolidated Alerts",
    icon: BellRing,
    collapsible: true,
    defaultOpen: false,
    dividerAfter: true,
    items: [
      {
        id: "simulated-consolidated-alerts",
        label: "Simulated",
        fullLabel: "Simulated Consolidated Alerts",
        shortLabel: "Sim All",
        href: "/simulated-consolidated-alerts",
        icon: FastForward,
        tone: "simulated",
        description: "08:30–15:00 CST chronological replay of all alerts across all 10 live strategy desks",
      },
      {
        id: "historical-consolidated-alerts",
        label: "Historical",
        fullLabel: "Historical Consolidated Alerts",
        shortLabel: "Hist All",
        href: "/historical-consolidated-alerts",
        icon: LineChart,
        tone: "historical",
        description: "Multi-year unified portfolio backtest across all 10 live strategy desks with quarterly, monthly & strategy attribution",
      },
    ],
  },
  // ---------------- MORNING (08:30 – 11:30 CST) ----------------
  {
    id: "gamma-flip-group",
    title: "Gamma-Flip Cross",
    icon: ArrowLeftRight,
    collapsible: true,
    defaultOpen: false,
    dividerAfter: true,
    sessionPhase: "MORNING",
    phaseHeader: "Morning · 08:30–11:30 CST",
    timeTag: "08:55",
    activeWindowsCst: [[8 * 60 + 55, 11 * 60]],
    items: [
      {
        id: "gamma-flip",
        label: "Live",
        fullLabel: "Live Gamma-Flip Cross",
        shortLabel: "Live GF",
        href: "/gamma-flip",
        icon: ArrowLeftRight,
        tone: "live",
        description: "Live 45Δ Dealer Gamma-Flip Core Scalp (-35% SL, Trail +40%/20%, +150% TP, 45m Time Stop)",
      },
      {
        id: "simulated-gamma-flip",
        label: "Simulated",
        fullLabel: "Simulated Gamma-Flip Cross",
        shortLabel: "Sim GF",
        href: "/simulated-gamma-flip",
        icon: FastForward,
        tone: "simulated",
        description: "Minute-by-minute replay of Gamma-Flip Core Scalp fill, live trail arming & SL/Trail/TP/45m exit",
      },
      {
        id: "historical-gamma-flip",
        label: "Historical",
        fullLabel: "Historical Gamma-Flip Cross",
        shortLabel: "Hist GF",
        href: "/historical-gamma-flip",
        icon: LineChart,
        tone: "historical",
        description: "5-year (2022–2026) causal backtest for Dealer Gamma-Flip Core Scalp (-35% SL / Trail +40% / +150% TP / 45m)",
      },
    ],
  },
  {
    id: "live-alerts-group",
    title: "Live Alerts",
    icon: Radio,
    collapsible: true,
    defaultOpen: false,
    dividerAfter: true,
    sessionPhase: "MORNING",
    timeTag: "09:05",
    activeWindowsCst: [[9 * 60 + 5, 11 * 60]],
    items: [
      {
        id: "live-alerts",
        label: "Live",
        fullLabel: "Live Alerts",
        shortLabel: "Live Alerts",
        href: "/live-alerts",
        icon: Radio,
        tone: "live",
        description: "Real-time ThetaData Long OTM C6-SL30 alerts during active session (09:05–11:00 CST)",
      },
      {
        id: "simulated-live-alerts",
        label: "Simulated",
        fullLabel: "Simulated Live Alerts",
        shortLabel: "Sim Alerts",
        href: "/simulated-live-alerts",
        icon: FastForward,
        tone: "simulated",
        description: "Replay a historical trading day at 1x–60x to watch Long OTM alerts open and close",
      },
      {
        id: "live-alerts-history",
        label: "History",
        fullLabel: "Live Alerts History",
        shortLabel: "History",
        href: "/live-alerts-history",
        icon: History,
        tone: "historical",
        description: "Query archived daily Long OTM alerts directly from SQLite by date and ticker",
      },
    ],
  },
  {
    id: "iron-condor-group",
    title: "Iron Condor",
    icon: Layers,
    collapsible: true,
    defaultOpen: false,
    dividerAfter: true,
    sessionPhase: "MORNING",
    timeTag: "09:45",
    activeWindowsCst: [
      [9 * 60 + 45, 9 * 60 + 50],
      [12 * 60 + 45, 12 * 60 + 50],
    ],
    items: [
      {
        id: "iron-condor",
        label: "Live",
        fullLabel: "Live Iron Condor",
        shortLabel: "Live IC",
        href: "/iron-condor",
        icon: Layers,
        tone: "live",
        description: "Real-time 2-Tranche 10w Cash-Settled 0DTE Iron Condor desk (09:45 & 12:45 CST)",
      },
      {
        id: "simulated-iron-condor",
        label: "Simulated",
        fullLabel: "Simulated Iron Condor",
        shortLabel: "Sim IC",
        href: "/simulated-iron-condor",
        icon: FastForward,
        tone: "simulated",
        description: "Replay a historical trading day at 1x–60x to watch Iron Condor tranches open and settle",
      },
      {
        id: "historical-iron-condor",
        label: "History",
        fullLabel: "Historical Iron Condor",
        shortLabel: "Hist IC",
        href: "/historical-iron-condor",
        icon: History,
        tone: "historical",
        description: "Multi-year Iron Condor backtest (Morning vs Afternoon) + archived SQLite live IC alerts",
      },
    ],
  },
  {
    id: "long-strangles-group",
    title: "Long Strangles(Month-End)",
    icon: ArrowLeftRight,
    collapsible: true,
    defaultOpen: false,
    dividerAfter: true,
    sessionPhase: "MORNING",
    timeTag: "10:30",
    activeWindowsCst: [
      [10 * 60 + 30, 10 * 60 + 35],
      [14 * 60 + 45, 14 * 60 + 49],
    ],
    items: [
      {
        id: "long-strangles",
        label: "Live",
        fullLabel: "Live Long Strangles (Month-End)",
        shortLabel: "Live Strangle",
        href: "/long-strangles",
        icon: ArrowLeftRight,
        tone: "live",
        description: "Month-End 25Δ Long Strangle desk — Primary 10:30 CST (+200% TP) & Non-QE Bonus 14:45 CST (15m close)",
      },
      {
        id: "simulated-long-strangles",
        label: "Simulated",
        fullLabel: "Simulated Long Strangles (Month-End)",
        shortLabel: "Sim Strangle",
        href: "/simulated-long-strangles",
        icon: FastForward,
        tone: "simulated",
        description: "Minute-by-minute 10:15–15:00 CST replay of Month-End 25Δ Long Strangles (Primary + Bonus tranches)",
      },
      {
        id: "historical-long-strangles",
        label: "History",
        fullLabel: "Historical Long Strangles (Month-End)",
        shortLabel: "Hist Strangle",
        href: "/historical-long-strangles",
        icon: History,
        tone: "historical",
        description: "5-Year Month-End Long Strangle backtest (Primary 10:30 vs Non-QE Bonus 14:45, Natural & Mid fills)",
      },
    ],
  },
  // ---------------- MIDDAY (11:30 – 14:30 CST) ----------------
  {
    id: "crowded-flow-group",
    title: "Crowded-Flow Fade",
    icon: Waves,
    collapsible: true,
    defaultOpen: false,
    dividerAfter: true,
    sessionPhase: "MIDDAY",
    phaseHeader: "Midday · 11:30–14:30 CST",
    timeTag: "11:30",
    activeWindowsCst: [[11 * 60 + 30, 14 * 60 + 15]],
    items: [
      {
        id: "crowded-flow",
        label: "Live",
        fullLabel: "Live Crowded-Flow Fade",
        shortLabel: "Live CF",
        href: "/crowded-flow",
        icon: Waves,
        tone: "live",
        description: "Live 11:30–14:15 CST OPRA Single-Leg Sweep Exhaustion Fade (15pt OTM 10-Wide Credit Spread, 91.7% WR)",
      },
      {
        id: "simulated-crowded-flow",
        label: "Simulated",
        fullLabel: "Simulated Crowded-Flow Fade",
        shortLabel: "Sim CF",
        href: "/simulated-crowded-flow",
        icon: FastForward,
        tone: "simulated",
        description: "Minute-by-minute OPRA single-leg OFI & Kyle's Lambda replay for Crowded-Flow Fade 10-Wide Credit Spread",
      },
      {
        id: "historical-crowded-flow",
        label: "Historical",
        fullLabel: "Historical Crowded-Flow Fade",
        shortLabel: "Hist CF",
        href: "/historical-crowded-flow",
        icon: LineChart,
        tone: "historical",
        description: "Multi-regime OPRA trade_quote backtest + FADE vs FOLLOW placebo proof for Crowded-Flow Fade",
      },
    ],
  },
  {
    id: "midday-butterfly-group",
    title: "Midday Butterfly",
    icon: Crosshair,
    collapsible: true,
    defaultOpen: false,
    dividerAfter: true,
    sessionPhase: "MIDDAY",
    timeTag: "12:00",
    activeWindowsCst: [[12 * 60, 12 * 60 + 15]],
    items: [
      {
        id: "midday-butterfly",
        label: "Live",
        fullLabel: "Live Midday Butterfly",
        shortLabel: "Live Fly",
        href: "/midday-butterfly",
        icon: Crosshair,
        tone: "live",
        description: "Live 12:00 CST POS_GEX + Contango ATM Iron Butterfly (20w/15w) readiness & order desk",
      },
      {
        id: "simulated-midday-butterfly",
        label: "Simulated",
        fullLabel: "Simulated Midday Butterfly",
        shortLabel: "Sim Fly",
        href: "/simulated-midday-butterfly",
        icon: FastForward,
        tone: "simulated",
        description: "Minute-by-minute replay of Live Midday Butterfly readiness, 4-leg fill & afternoon MTM P&L",
      },
      {
        id: "historical-midday-butterfly",
        label: "Historical",
        fullLabel: "Historical Midday Butterfly",
        shortLabel: "Hist Fly",
        href: "/historical-midday-butterfly",
        icon: TrendingUp,
        tone: "historical",
        description: "2-year historical backtest for 11:45–13:00 CST POS_GEX ATM Iron Butterflies",
      },
    ],
  },
  {
    id: "wall-break-group",
    title: "Wall-Break",
    icon: Zap,
    collapsible: true,
    defaultOpen: false,
    dividerAfter: true,
    sessionPhase: "MIDDAY",
    timeTag: "12:30",
    activeWindowsCst: [[12 * 60 + 30, 14 * 60 + 30]],
    items: [
      {
        id: "wall-break",
        label: "Live",
        fullLabel: "Live Wall-Break",
        shortLabel: "Live WB",
        href: "/wall-break",
        icon: Zap,
        tone: "live",
        description: "Live 12:30–14:30 CST NEG_GEX Wall-Break Debit Vertical desk with 5 protective gates",
      },
      {
        id: "simulated-wall-break",
        label: "Simulated",
        fullLabel: "Simulated Wall-Break",
        shortLabel: "Sim WB",
        href: "/simulated-wall-break",
        icon: FastForward,
        tone: "simulated",
        description: "Minute-by-minute replay of Dynamic NEG_GEX Wall-Break triggers, 2-leg fill & MTM P&L",
      },
      {
        id: "historical-wall-break",
        label: "Historical",
        fullLabel: "Historical Wall-Break",
        shortLabel: "Hist WB",
        href: "/historical-wall-break",
        icon: TrendingUp,
        tone: "historical",
        description: "Multi-year historical backtest for Dynamic NEG_GEX Wall-Break Debit Verticals",
      },
    ],
  },
  // ---------------- CLOSING BELL (14:30 – 15:00 CST) ----------------
  {
    id: "last-30-mins-group",
    title: "Last 30 Mins",
    icon: Timer,
    collapsible: true,
    defaultOpen: false,
    dividerAfter: true,
    sessionPhase: "CLOSING_BELL",
    phaseHeader: "Closing Bell · 14:30–15:00 CST",
    timeTag: "14:30",
    activeWindowsCst: [[14 * 60 + 30, 14 * 60 + 35]],
    items: [
      {
        id: "last-30-mins",
        label: "Live",
        fullLabel: "Live Last 30 Mins",
        shortLabel: "Live 30m",
        href: "/last-30-mins",
        icon: Timer,
        tone: "live",
        description: "Strict 10-Wide 25–35Δ Strategy H readiness tracker (14:30–14:32 CST, cutoff 14:33)",
      },
      {
        id: "simulated-last-30-mins",
        label: "Simulated",
        fullLabel: "Simulated Last 30 Mins",
        shortLabel: "Sim 30m",
        href: "/simulated-last-30-mins",
        icon: FastForward,
        tone: "simulated",
        description: "Minute-by-minute replay of Live Last 30 Mins readiness, credit spread fill & MTM P&L",
      },
      {
        id: "historical-last-30-mins",
        label: "Historical",
        fullLabel: "Historical Last 30 Mins",
        shortLabel: "Hist 30m",
        href: "/historical-last-30-mins",
        icon: LineChart,
        tone: "historical",
        description: "Built-in 5-year historical backtest for 14:15–14:32 CST GEX Wall-Intact credit spreads",
      },
    ],
  },
  {
    id: "last-10-mins-group",
    title: "Last 10 Mins",
    icon: Flame,
    collapsible: true,
    defaultOpen: false,
    dividerAfter: true,
    sessionPhase: "CLOSING_BELL",
    timeTag: "14:51",
    activeWindowsCst: [[14 * 60 + 51, 14 * 60 + 53]],
    items: [
      {
        id: "last-10-mins",
        label: "Live",
        fullLabel: "Live Last 10 Mins",
        shortLabel: "Live 10m",
        href: "/last-10-mins",
        icon: Flame,
        tone: "live",
        description: "Live 14:51 CST Post-MOC Imbalance Follow desk (Option A: Skip Month-End + VIX Contango)",
      },
      {
        id: "simulated-last-10-mins",
        label: "Simulated",
        fullLabel: "Simulated Last 10 Mins",
        shortLabel: "Sim 10m",
        href: "/simulated-last-10-mins",
        icon: FastForward,
        tone: "simulated",
        description: "Minute-by-minute 14:40–15:00 CST replay of Post-MOC shock, credit spread fill & MTM P&L",
      },
      {
        id: "historical-last-10-mins",
        label: "History",
        fullLabel: "Historical Last 10 Mins",
        shortLabel: "Hist 10m",
        href: "/historical-last-10-mins",
        icon: LineChart,
        tone: "historical",
        description: "5-year (2022–2026) historical backtest for 14:51 CST Post-MOC Imbalance Follow credit spreads",
      },
    ],
  },
  {
    id: "last-5-mins-group",
    title: "Last 5 Mins",
    icon: Clock,
    collapsible: true,
    defaultOpen: false,
    dividerAfter: true,
    sessionPhase: "CLOSING_BELL",
    timeTag: "14:56",
    activeWindowsCst: [[14 * 60 + 56, 14 * 60 + 58]],
    items: [
      {
        id: "last-5-mins",
        label: "Live",
        fullLabel: "Live Last 5 Mins",
        shortLabel: "Live 5m",
        href: "/last-5-mins",
        icon: Clock,
        tone: "live",
        description: "Live 14:56 CST d-Quote Follow desk (10-Wide +5pt OTM Credit Spread, Option A ±2.0p, 95.5% WR, PF 6.92)",
      },
      {
        id: "simulated-last-5-mins",
        label: "Simulated",
        fullLabel: "Simulated Last 5 Mins",
        shortLabel: "Sim 5m",
        href: "/simulated-last-5-mins",
        icon: FastForward,
        tone: "simulated",
        description: "Minute-by-minute 14:45–15:00 CST replay of 14:55 d-Quote bar, credit spread fill & MTM P&L",
      },
      {
        id: "historical-last-5-mins",
        label: "Historical",
        fullLabel: "Historical Last 5 Mins",
        shortLabel: "Hist 5m",
        href: "/historical-last-5-mins",
        icon: LineChart,
        tone: "historical",
        description: "5-year (2022–2026) historical backtest for 14:56 CST d-Quote Follow credit spreads",
      },
    ],
  },
  // ---------------- UTILITIES & SYSTEM ----------------
  {
    id: "replay-backtest-group",
    title: "Replay & Backtest",
    icon: PlayCircle,
    collapsible: true,
    defaultOpen: false,
    dividerAfter: true,
    phaseHeader: "Tools & Risk",
    items: [
      {
        id: "simulation",
        label: "Simulated Live Terminal",
        fullLabel: "Simulated Live Terminal",
        shortLabel: "Sim Term",
        href: "/simulation",
        icon: PlayCircle,
        tone: "simulated",
        description: "ThetaData historical intraday market replay & strategy simulation",
      },
      {
        id: "backtest",
        label: "OTM Backtest",
        fullLabel: "OTM Backtest",
        shortLabel: "Backtest",
        href: "/backtest",
        icon: Zap,
        tone: "historical",
        description: "Focused SPX/SPY OTM Buy Call & Buy Put historical backtester",
      },
      {
        id: "backtest-range",
        label: "Weekly/Monthly OTM Backtest",
        fullLabel: "Weekly/Monthly OTM Backtest",
        shortLabel: "Range BT",
        href: "/backtest-range",
        icon: CalendarRange,
        tone: "historical",
        description: "Multi-day daily, weekly & monthly OTM Call/Put P&L and regime backtester",
      },
    ],
  },
  {
    id: "execution-risk-group",
    title: "Execution & Risk",
    icon: Briefcase,
    collapsible: true,
    defaultOpen: false,
    dividerAfter: true,
    items: [
      {
        id: "positions",
        label: "Positions & Exits",
        fullLabel: "Positions & Exits",
        shortLabel: "Positions",
        href: "/positions",
        icon: Briefcase,
        tone: "default",
        description: "Tracked paper spreads with 50% TP & 2x SL mechanical monitor",
        badgeKey: "openPositions",
      },
      {
        id: "alerts",
        label: "Alert & Ticket Log",
        fullLabel: "Alert & Ticket Log",
        shortLabel: "Alerts",
        href: "/alerts",
        icon: Bell,
        tone: "default",
        description: "Chronological SQLite log of fired trade tickets and exits",
        badgeKey: "alertsCount",
      },
      {
        id: "risk",
        label: "Risk & Blackouts",
        fullLabel: "Risk & Blackouts",
        shortLabel: "Risk",
        href: "/risk",
        icon: ShieldAlert,
        tone: "default",
        description: "Circuit breakers, opening lockout & macro blackout calendar",
        badgeKey: "breakerActive",
      },
    ],
  },
  {
    id: "system",
    title: "System",
    collapsible: false,
    defaultOpen: true,
    dividerAfter: false,
    items: [
      {
        id: "settings",
        label: "System & Feeds",
        fullLabel: "System & Feeds",
        shortLabel: "System",
        href: "/settings",
        icon: Settings,
        tone: "default",
        description: "Engine health, ThetaData / Mock controls & webhook status",
      },
    ],
  },
];

export const ALL_NAV_ITEMS: NavItem[] = NAV_SECTIONS.flatMap((section) => section.items);

export function isNavHrefActive(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}
