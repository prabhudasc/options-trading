"use client";

import { useEffect, useState, type ReactNode } from "react";
import { SidebarNav } from "@/components/SidebarNav";
import { TopStatusBar } from "@/components/TopStatusBar";
import { useMarketStreamContext } from "@/context/MarketStreamContext";

const STORAGE_KEY = "zero-dte-sidebar-collapsed";

export function AppShell({ children }: { children: ReactNode }) {
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);

  const {
    ticker,
    setTicker,
    marketState,
    prevSpot,
    status,
    health,
    switchMockScenario,
  } = useMarketStreamContext();

  useEffect(() => {
    try {
      const saved = window.localStorage.getItem(STORAGE_KEY);
      if (saved === "true") setCollapsed(true);
    } catch {
      // Ignore storage access errors
    }
  }, []);

  const handleToggleCollapse = () => {
    setCollapsed((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem(STORAGE_KEY, String(next));
      } catch {
        // Ignore
      }
      return next;
    });
  };

  return (
    <div className="flex min-h-screen bg-[#070b11] text-slate-100">
      <SidebarNav
        collapsed={collapsed}
        onToggleCollapse={handleToggleCollapse}
        mobileOpen={mobileOpen}
        onCloseMobile={() => setMobileOpen(false)}
      />

      <div className="flex min-w-0 flex-1 flex-col">
        <TopStatusBar
          ticker={ticker}
          onSelectTicker={setTicker}
          marketState={marketState}
          prevSpot={prevSpot}
          status={status}
          health={health}
          onSelectMockScenario={switchMockScenario}
          onOpenMobileMenu={() => setMobileOpen(true)}
        />

        <main className="mx-auto flex w-full max-w-[1680px] flex-1 flex-col gap-4 p-4">
          {children}
        </main>
      </div>
    </div>
  );
}
