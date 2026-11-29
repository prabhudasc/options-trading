"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  ChevronLeft,
  ChevronRight,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import { NAV_SECTIONS, type NavBadgeKey } from "@/config/navigation";
import { useMarketStreamContext } from "@/context/MarketStreamContext";

interface SidebarNavProps {
  collapsed: boolean;
  onToggleCollapse: () => void;
  mobileOpen: boolean;
  onCloseMobile: () => void;
}

export function SidebarNav({
  collapsed,
  onToggleCollapse,
  mobileOpen,
  onCloseMobile,
}: SidebarNavProps) {
  const pathname = usePathname();
  const { positions, alerts, marketState, health, status } = useMarketStreamContext();

  const openPositionsCount = positions.filter((p) => p.status === "OPEN").length;
  const alertsCount = alerts.length;
  const breakerActive = marketState?.circuit_breaker.active ?? false;

  const renderBadge = (key?: NavBadgeKey, compact = false) => {
    if (!key) return null;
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
        <nav className="flex-1 overflow-y-auto px-2 py-3 space-y-5" aria-label="Primary navigation">
          {NAV_SECTIONS.map((section) => (
            <div key={section.title}>
              {!isCompact && (
                <div className="mb-1.5 px-2.5 text-[10px] font-bold tracking-widest text-slate-500 uppercase">
                  {section.title}
                </div>
              )}
              <ul className="space-y-1">
                {section.items.map((item) => {
                  const Icon = item.icon;
                  const isActive =
                    item.href === "/"
                      ? pathname === "/"
                      : pathname === item.href || pathname.startsWith(`${item.href}/`);

                  return (
                    <li key={item.id}>
                      <Link
                        href={item.href}
                        onClick={onCloseMobile}
                        title={isCompact ? `${item.label} — ${item.description}` : item.description}
                        className={`relative group flex items-center rounded-md transition-colors ${
                          isCompact
                            ? "justify-center px-2 py-2.5"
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
                            className={`h-4 w-4 shrink-0 ${
                              isActive
                                ? "text-sky-400"
                                : "text-slate-400 group-hover:text-slate-200"
                            }`}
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
                })}
              </ul>
            </div>
          ))}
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
