"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import {
  NAV_SECTIONS,
  isNavHrefActive,
  isSectionActiveNowCst,
  type NavBadgeKey,
  type NavItem,
  type NavItemTone,
  type NavSection,
} from "@/config/navigation";
import { useMarketStreamContext } from "@/context/MarketStreamContext";
import { isThreeKLiveAlert } from "@/lib/threeKChallenge";
import { CHALLENGE_PROFILES, isProfileLiveAlert } from "@/lib/challengeProfiles";
import type { ConsolidatedAlertItem } from "@/types/market";

export const SIDEBAR_GROUPS_STORAGE_KEY = "zero_dte_sidebar_groups_v1";
const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

interface SidebarNavProps {
  collapsed: boolean;
  onToggleCollapse: () => void;
  mobileOpen: boolean;
  onCloseMobile: () => void;
}

const COLLAPSIBLE_SECTION_IDS = NAV_SECTIONS.filter((s) => s.collapsible).map((s) => s.id);

function buildDefaultOpenGroups(pathname: string): Record<string, boolean> {
  const state: Record<string, boolean> = {};
  for (const section of NAV_SECTIONS) {
    if (!section.collapsible) continue;
    const hasActive = section.items.some((item) => isNavHrefActive(pathname, item.href));
    state[section.id] = Boolean(section.defaultOpen) || hasActive;
  }
  return state;
}

function getToneIconClass(tone: NavItemTone | undefined, isActive: boolean): string {
  if (isActive) return "text-sky-400";
  switch (tone) {
    case "live":
      return "text-emerald-400/85 group-hover:text-emerald-300";
    case "simulated":
      return "text-sky-400/80 group-hover:text-sky-300";
    case "historical":
      return "text-amber-400/75 group-hover:text-amber-300";
    default:
      return "text-slate-400 group-hover:text-slate-200";
  }
}

export function SidebarNav({
  collapsed,
  onToggleCollapse,
  mobileOpen,
  onCloseMobile,
}: SidebarNavProps) {
  const pathname = usePathname() || "/";
  const { positions, alerts, marketState, health, status } = useMarketStreamContext();

  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>(() =>
    buildDefaultOpenGroups(pathname)
  );

  // Hydrate persisted accordion state once on client mount, keeping active route's group open
  useEffect(() => {
    try {
      const raw = window.localStorage.getItem(SIDEBAR_GROUPS_STORAGE_KEY);
      if (!raw) return;
      const parsed = JSON.parse(raw) as Record<string, unknown>;
      setOpenGroups((prev) => {
        const next: Record<string, boolean> = { ...prev };
        for (const section of NAV_SECTIONS) {
          if (!section.collapsible) continue;
          const hasActive = section.items.some((item) => isNavHrefActive(pathname, item.href));
          if (typeof parsed[section.id] === "boolean") {
            next[section.id] = Boolean(parsed[section.id]) || hasActive;
          }
        }
        return next;
      });
    } catch {
      // Ignore invalid localStorage state
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Auto-expand whichever collapsible section owns the newly navigated route
  useEffect(() => {
    const activeSection = NAV_SECTIONS.find(
      (section) =>
        section.collapsible && section.items.some((item) => isNavHrefActive(pathname, item.href))
    );
    if (!activeSection) return;
    setOpenGroups((prev) => {
      if (prev[activeSection.id]) return prev;
      const next = { ...prev, [activeSection.id]: true };
      try {
        window.localStorage.setItem(SIDEBAR_GROUPS_STORAGE_KEY, JSON.stringify(next));
      } catch {
        // Ignore storage errors
      }
      return next;
    });
  }, [pathname]);

  const toggleGroup = useCallback((sectionId: string) => {
    setOpenGroups((prev) => {
      const next = { ...prev, [sectionId]: !prev[sectionId] };
      try {
        window.localStorage.setItem(SIDEBAR_GROUPS_STORAGE_KEY, JSON.stringify(next));
      } catch {
        // Ignore storage errors
      }
      return next;
    });
  }, []);

  const allCollapsibleOpen = useMemo(
    () => COLLAPSIBLE_SECTION_IDS.every((id) => Boolean(openGroups[id])),
    [openGroups]
  );

  const toggleAllGroups = useCallback(() => {
    const targetOpen = !allCollapsibleOpen;
    const next: Record<string, boolean> = {};
    for (const id of COLLAPSIBLE_SECTION_IDS) {
      next[id] = targetOpen;
    }
    setOpenGroups(next);
    try {
      window.localStorage.setItem(SIDEBAR_GROUPS_STORAGE_KEY, JSON.stringify(next));
    } catch {
      // Ignore storage errors
    }
  }, [allCollapsibleOpen]);

  const openPositionsCount = positions.filter((p) => p.status === "OPEN").length;
  const alertsCount = alerts.length;
  const breakerActive = marketState?.circuit_breaker.active ?? false;
  const [consolidatedCounts, setConsolidatedCounts] = useState<{ active: number; total: number }>({
    active: 0,
    total: 0,
  });
  const [threeKCounts, setThreeKCounts] = useState<{ active: number; total: number }>({
    active: 0,
    total: 0,
  });
  const [fiveKCounts, setFiveKCounts] = useState<{ active: number; total: number }>({
    active: 0,
    total: 0,
  });
  const [inPredictedCloseWindow, setInPredictedCloseWindow] = useState(false);
  const [cstClock, setCstClock] = useState<{ mins: number; isWeekday: boolean }>({
    mins: -1,
    isWeekday: false,
  });

  useEffect(() => {
    const checkWindow = () => {
      try {
        const parts = new Intl.DateTimeFormat("en-US", {
          timeZone: "America/Chicago",
          weekday: "short",
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
        }).formatToParts(new Date());
        const wd = parts.find((p) => p.type === "weekday")?.value ?? "";
        const isWeekday = wd !== "Sat" && wd !== "Sun";
        const h = Number(parts.find((p) => p.type === "hour")?.value ?? 0);
        const m = Number(parts.find((p) => p.type === "minute")?.value ?? 0);
        const mins = h * 60 + m;
        setCstClock({ mins, isWeekday });
        setInPredictedCloseWindow(isWeekday && mins >= 14 * 60 + 45 && mins < 15 * 60);
      } catch {
        setCstClock({ mins: -1, isWeekday: false });
        setInPredictedCloseWindow(false);
      }
    };
    checkWindow();
    const t = window.setInterval(checkWindow, 30_000);
    return () => window.clearInterval(t);
  }, []);

  useEffect(() => {
    let cancelled = false;
    const pollCounts = async () => {
      if (typeof fetch !== "function") return;
      try {
        const res = await fetch(`${API_BASE}/api/consolidated-live-alerts`);
        if (!res || !res.ok || cancelled) return;
        const data = (await res.json()) as {
          summary?: { active_count?: number; total_fired?: number };
          alerts?: ConsolidatedAlertItem[];
        };
        if (cancelled) return;
        setConsolidatedCounts({
          active: Number(data?.summary?.active_count ?? 0),
          total: Number(data?.summary?.total_fired ?? 0),
        });
        const tkAlerts = (data?.alerts ?? []).filter(isThreeKLiveAlert);
        const tkActive = tkAlerts.filter((a) => a.status === "ACTIVE" || a.status === "OPEN").length;
        setThreeKCounts({ active: tkActive, total: tkAlerts.length });
        const fkAlerts = (data?.alerts ?? []).filter((a) =>
          isProfileLiveAlert(CHALLENGE_PROFILES["5K"], a)
        );
        const fkActive = fkAlerts.filter((a) => a.status === "ACTIVE" || a.status === "OPEN").length;
        setFiveKCounts({ active: fkActive, total: fkAlerts.length });
      } catch {
        // Ignore network errors in sidebar badge poll
      }
    };
    void pollCounts();
    const timer = window.setInterval(() => void pollCounts(), 10_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [alertsCount]);

  const renderBadge = (key?: NavBadgeKey, compact = false) => {
    if (!key) return null;
    if (key === "predictedCloseLive") {
      if (!inPredictedCloseWindow) return null;
      return compact ? (
        <span className="absolute top-1.5 right-1.5 h-2 w-2 rounded-full bg-emerald-400 animate-pulse" />
      ) : (
        <span className="inline-flex items-center gap-1 font-mono-num rounded-full bg-emerald-500/20 px-1.5 py-0.5 text-[9px] font-bold text-emerald-300 border border-emerald-500/40">
          <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse" />
          14:45
        </span>
      );
    }
    if (key === "threeKChallenge") {
      const { active, total } = threeKCounts;
      if (total === 0) return null;
      if (active > 0) {
        return compact ? (
          <span className="absolute top-1.5 right-1.5 h-2 w-2 rounded-full bg-amber-400 animate-pulse" />
        ) : (
          <span
            data-testid="three-k-challenge-badge"
            className="inline-flex items-center gap-1 font-mono-num rounded-full bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-bold text-amber-200 border border-amber-500/45"
          >
            <span className="h-1.5 w-1.5 rounded-full bg-amber-400 animate-pulse" />
            {active}
          </span>
        );
      }
      return compact ? (
        <span className="absolute top-1.5 right-1.5 h-1.5 w-1.5 rounded-full bg-emerald-400" />
      ) : (
        <span
          data-testid="three-k-challenge-badge"
          className="font-mono-num rounded-full bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300 border border-emerald-500/35"
        >
          {total}
        </span>
      );
    }
    if (key === "fiveKChallenge") {
      const { active, total } = fiveKCounts;
      if (total === 0) return null;
      if (active > 0) {
        return compact ? (
          <span className="absolute top-1.5 right-1.5 h-2 w-2 rounded-full bg-emerald-400 animate-pulse" />
        ) : (
          <span
            data-testid="five-k-challenge-badge"
            className="inline-flex items-center gap-1 font-mono-num rounded-full bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-bold text-emerald-200 border border-emerald-500/45"
          >
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse" />
            {active}
          </span>
        );
      }
      return compact ? (
        <span className="absolute top-1.5 right-1.5 h-1.5 w-1.5 rounded-full bg-emerald-400" />
      ) : (
        <span
          data-testid="five-k-challenge-badge"
          className="font-mono-num rounded-full bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300 border border-emerald-500/35"
        >
          {total}
        </span>
      );
    }
    if (key === "consolidatedAlerts") {
      const { active, total } = consolidatedCounts;
      if (total === 0) return null;
      if (active > 0) {
        return compact ? (
          <span className="absolute top-1.5 right-1.5 h-2 w-2 rounded-full bg-emerald-400 animate-pulse" />
        ) : (
          <span
            data-testid="consolidated-alerts-badge"
            className="inline-flex items-center gap-1 font-mono-num rounded-full bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300 border border-emerald-500/40"
          >
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse" />
            {active}
          </span>
        );
      }
      return compact ? (
        <span className="absolute top-1.5 right-1.5 h-1.5 w-1.5 rounded-full bg-sky-400" />
      ) : (
        <span
          data-testid="consolidated-alerts-badge"
          className="font-mono-num rounded-full bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold text-slate-300 border border-slate-700/80"
        >
          {total > 99 ? "99+" : total}
        </span>
      );
    }
    if (key === "openPositions") {
      if (openPositionsCount === 0) return null;
      return compact ? (
        <span className="absolute top-1.5 right-1.5 h-2 w-2 rounded-full bg-emerald-400" />
      ) : (
        <span className="font-mono-num rounded-full bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300 border border-emerald-500/30">
          {openPositionsCount}
        </span>
      );
    }
    if (key === "alertsCount") {
      if (alertsCount === 0) return null;
      return compact ? (
        <span className="absolute top-1.5 right-1.5 h-1.5 w-1.5 rounded-full bg-sky-400" />
      ) : (
        <span className="font-mono-num rounded-full bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold text-slate-300 border border-slate-700/80">
          {alertsCount > 99 ? "99+" : alertsCount}
        </span>
      );
    }
    if (key === "breakerActive") {
      if (!breakerActive) return null;
      return compact ? (
        <span className="absolute top-1.5 right-1.5 h-2 w-2 rounded-full bg-rose-500 animate-pulse" />
      ) : (
        <span className="inline-flex items-center gap-1 rounded-full bg-rose-500/20 px-1.5 py-0.5 text-[9px] font-bold tracking-wider text-rose-300 border border-rose-500/40">
          <span className="h-1.5 w-1.5 rounded-full bg-rose-400 animate-pulse" />
          LOCK
        </span>
      );
    }
    return null;
  };

  const renderCollapsedGroupIndicator = (section: NavSection, hasActive: boolean) => {
    const sectionHasBreaker = section.items.some((i) => i.badgeKey === "breakerActive");
    const sectionHasPositions = section.items.some((i) => i.badgeKey === "openPositions");
    if (sectionHasBreaker && breakerActive) {
      return (
        <span className="inline-flex items-center gap-1 rounded-full bg-rose-500/20 px-1.5 py-0.5 text-[9px] font-bold tracking-wider text-rose-300 border border-rose-500/40">
          <span className="h-1.5 w-1.5 rounded-full bg-rose-400 animate-pulse" />
          LOCK
        </span>
      );
    }
    if (sectionHasPositions && openPositionsCount > 0) {
      return (
        <span className="font-mono-num rounded-full bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300 border border-emerald-500/30">
          {openPositionsCount}
        </span>
      );
    }
    if (hasActive) {
      return <span className="h-1.5 w-1.5 rounded-full bg-sky-400" aria-hidden="true" />;
    }
    return null;
  };

  const renderNavItem = (item: NavItem, isCompact: boolean, isChild: boolean) => {
    const Icon = item.icon;
    const isActive = isNavHrefActive(pathname, item.href);

    return (
      <li key={item.id}>
        <Link
          href={item.href}
          onClick={onCloseMobile}
          aria-label={item.fullLabel}
          title={`${item.fullLabel} — ${item.description}`}
          className={`relative group flex items-center rounded-md transition-colors ${
            isCompact
              ? "justify-center px-2 py-2"
              : isChild
                ? "justify-between gap-2 px-2 py-1.5"
                : "justify-between gap-2.5 px-2.5 py-2"
          } ${
            isActive
              ? "bg-sky-500/15 text-sky-200 ring-1 ring-inset ring-sky-500/30"
              : "text-slate-400 hover:bg-slate-800/60 hover:text-slate-100"
          }`}
        >
          {isActive && (
            <span className="absolute left-0 top-1.5 bottom-1.5 w-0.5 rounded-r bg-sky-400" />
          )}
          <div className="flex items-center gap-2.5 min-w-0">
            <Icon
              className={`${isChild ? "h-3.5 w-3.5" : "h-4 w-4"} shrink-0 ${getToneIconClass(
                item.tone,
                isActive
              )}`}
            />
            {!isCompact && (
              <span className="truncate text-xs font-semibold tracking-wide">
                {item.label}
              </span>
            )}
          </div>
          {renderBadge(item.badgeKey, isCompact)}
        </Link>
      </li>
    );
  };

  const navContent = (isMobileDrawer: boolean) => {
    const isCompact = !isMobileDrawer && collapsed;
    return (
      <div className="flex h-full flex-col bg-[#080d15] border-r border-slate-800/90">
        {/* Brand Header */}
        <div
          className={`flex h-14 items-center border-b border-slate-800/80 px-3 ${
            isCompact ? "justify-center" : "justify-between"
          }`}
        >
          <Link
            href="/"
            onClick={onCloseMobile}
            className="flex items-center gap-2.5 min-w-0"
            title="0DTE / 1DTE Quant Desk"
          >
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-emerald-500/30 bg-emerald-500/10 text-emerald-400">
              <Activity className="h-4 w-4" />
            </div>
            {!isCompact && (
              <div className="truncate">
                <div className="text-xs font-bold tracking-wider text-slate-100 uppercase">
                  0DTE Quant Desk
                </div>
                <div className="font-mono-num text-[10px] text-slate-400">
                  SPX / SPY Engine
                </div>
              </div>
            )}
          </Link>

          {isMobileDrawer ? (
            <button
              onClick={onCloseMobile}
              aria-label="Close navigation menu"
              className="rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white transition-colors"
            >
              <X className="h-4 w-4" />
            </button>
          ) : (
            !isCompact && (
              <button
                onClick={onToggleCollapse}
                aria-label="Collapse sidebar"
                title="Collapse sidebar"
                className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-white transition-colors"
              >
                <ChevronLeft className="h-4 w-4" />
              </button>
            )
          )}
        </div>

        {/* Navigation Sections */}
        <nav className="flex-1 overflow-y-auto px-2 py-2.5" aria-label="Primary navigation">
          {!isCompact && (
            <div className="mb-2 flex items-center justify-between px-2">
              <span className="text-[10px] font-bold tracking-widest text-slate-500 uppercase">
                Navigation
              </span>
              <button
                type="button"
                onClick={toggleAllGroups}
                className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-semibold text-slate-400 hover:bg-slate-800/70 hover:text-slate-200 transition-colors"
                title={allCollapsibleOpen ? "Collapse all strategy groups" : "Expand all strategy groups"}
              >
                {allCollapsibleOpen ? (
                  <>
                    <ChevronsDownUp className="h-3 w-3" />
                    Collapse all
                  </>
                ) : (
                  <>
                    <ChevronsUpDown className="h-3 w-3" />
                    Expand all
                  </>
                )}
              </button>
            </div>
          )}

          {NAV_SECTIONS.map((section) => {
            const hasActive = section.items.some((item) => isNavHrefActive(pathname, item.href));
            const isCollapsible = Boolean(section.collapsible) && !isCompact;
            const isOpen = isCollapsible ? Boolean(openGroups[section.id]) : true;
            const isLiveWindowNow = isSectionActiveNowCst(section, cstClock.mins, cstClock.isWeekday);
            const SectionIcon = section.icon;

            return (
              <div key={section.id} data-nav-section={section.id}>
                {!isCompact && section.phaseHeader && (
                  <div
                    data-nav-phase={section.sessionPhase ?? "TOOLS"}
                    className="mt-2.5 mb-1 px-2.5 text-[10px] font-bold uppercase tracking-widest text-slate-500/90"
                  >
                    {section.phaseHeader}
                  </div>
                )}
                {isCollapsible ? (
                  <div>
                    <button
                      type="button"
                      onClick={() => toggleGroup(section.id)}
                      aria-expanded={isOpen}
                      className={`group flex w-full items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-left transition-colors ${
                        hasActive
                          ? "text-sky-200 bg-sky-500/8 hover:bg-sky-500/12"
                          : isLiveWindowNow
                            ? "text-emerald-200 bg-emerald-500/10 hover:bg-emerald-500/15"
                            : "text-slate-300 hover:bg-slate-800/60 hover:text-white"
                      }`}
                    >
                      <div className="flex items-center gap-2.5 min-w-0">
                        {SectionIcon && (
                          <SectionIcon
                            className={`h-4 w-4 shrink-0 ${
                              hasActive
                                ? "text-sky-400"
                                : isLiveWindowNow
                                  ? "text-emerald-400"
                                  : "text-slate-400 group-hover:text-slate-200"
                            }`}
                          />
                        )}
                        <span className="truncate text-xs font-semibold tracking-wide">
                          {section.title}
                        </span>
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0">
                        {section.timeTag && (
                          <span
                            data-nav-time-tag={section.id}
                            aria-hidden="true"
                            className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-mono-num text-[9px] font-semibold border ${
                              isLiveWindowNow
                                ? "border-emerald-500/50 bg-emerald-500/20 text-emerald-300"
                                : "border-slate-700/80 bg-slate-900/70 text-slate-400"
                            }`}
                          >
                            {isLiveWindowNow && (
                              <span
                                data-nav-live-dot={section.id}
                                className="h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse"
                              />
                            )}
                            {section.timeTag}
                          </span>
                        )}
                        {!isOpen && renderCollapsedGroupIndicator(section, hasActive)}
                        {isOpen ? (
                          <ChevronDown className="h-3.5 w-3.5 text-slate-400" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5 text-slate-500 group-hover:text-slate-300" />
                        )}
                      </div>
                    </button>

                    {isOpen && (
                      <ul className="mt-1 ml-3.5 pl-2.5 border-l border-slate-800/85 space-y-0.5">
                        {section.items.map((item) => renderNavItem(item, false, true))}
                      </ul>
                    )}
                  </div>
                ) : (
                  <div>
                    {!isCompact && section.id !== "terminal" && (
                      <div className="mb-1 px-2.5 text-[10px] font-bold tracking-widest text-slate-500 uppercase">
                        {section.title}
                      </div>
                    )}
                    <ul className="space-y-0.5">
                      {section.items.map((item) => renderNavItem(item, isCompact, false))}
                    </ul>
                  </div>
                )}

                {section.dividerAfter && (
                  <hr
                    className="my-2 border-t border-slate-800/90"
                    data-nav-divider-after={section.id}
                  />
                )}
              </div>
            );
          })}
        </nav>

        {/* Expand button when collapsed */}
        {isCompact && !isMobileDrawer && (
          <div className="flex justify-center border-t border-slate-800/80 py-2">
            <button
              onClick={onToggleCollapse}
              aria-label="Expand sidebar"
              title="Expand sidebar"
              className="rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white transition-colors"
            >
              <ChevronRight className="h-4 w-4" />
            </button>
          </div>
        )}

        {/* Footer Feed Status */}
        <div className="border-t border-slate-800/80 p-3">
          {isCompact ? (
            <div className="flex flex-col items-center gap-1.5" title={`WebSocket: ${status}`}>
              {status === "connected" ? (
                <Wifi className="h-3.5 w-3.5 text-emerald-400" />
              ) : (
                <WifiOff className="h-3.5 w-3.5 text-amber-400" />
              )}
              <span
                className={`font-mono-num text-[9px] font-bold ${
                  health?.mock_mode ? "text-amber-300" : "text-emerald-400"
                }`}
              >
                {health?.mock_mode ? "MOCK" : "LIVE"}
              </span>
            </div>
          ) : (
            <div className="rounded-md border border-slate-800 bg-[#0b111b] px-2.5 py-2 space-y-1">
              <div className="flex items-center justify-between text-[11px]">
                <span className="flex items-center gap-1.5">
                  {status === "connected" ? (
                    <>
                      <Wifi className="h-3 w-3 text-emerald-400" />
                      <span className="font-semibold text-emerald-400">WS LIVE</span>
                    </>
                  ) : (
                    <>
                      <WifiOff className="h-3 w-3 text-amber-400" />
                      <span className="font-semibold text-amber-400 uppercase">{status}</span>
                    </>
                  )}
                </span>
                <span
                  className={`font-mono-num rounded px-1.5 py-0.2 text-[9px] font-bold border ${
                    health?.mock_mode
                      ? "bg-amber-500/15 text-amber-300 border-amber-500/30"
                      : "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
                  }`}
                >
                  {health?.mock_mode ? "MOCK_MODE" : "THETADATA"}
                </span>
              </div>
              <div className="font-mono-num text-[10px] text-slate-500 truncate">
                Polars Engine • {health?.ws_clients ?? 1} client{(health?.ws_clients ?? 1) === 1 ? "" : "s"}
              </div>
            </div>
          )}
        </div>
      </div>
    );
  };

  return (
    <>
      {/* Desktop Sticky Left Rail */}
      <aside
        className={`hidden lg:block shrink-0 sticky top-0 h-screen transition-[width] duration-200 ${
          collapsed ? "w-[68px]" : "w-[240px]"
        }`}
      >
        {navContent(false)}
      </aside>

      {/* Mobile Slide-Over Drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div
            className="fixed inset-0 bg-black/70 backdrop-blur-xs"
            onClick={onCloseMobile}
            aria-hidden="true"
          />
          <div className="relative z-10 w-[260px] max-w-[85vw] h-full shadow-2xl">
            {navContent(true)}
          </div>
        </div>
      )}
    </>
  );
}
