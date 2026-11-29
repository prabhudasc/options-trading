"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { useMarketStream, type ConnectionStatus } from "@/hooks/useMarketStream";
import type {
  AlertEvent,
  BlackoutWindow,
  CandleBar,
  CandleInterval,
  EngineHealth,
  EngineRiskConfig,
  MarketStatePayload,
  MockScenario,
  TickerSymbol,
  TrackedPosition,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

interface MarketStreamContextValue {
  ticker: TickerSymbol;
  setTicker: (t: TickerSymbol) => void;
  interval: CandleInterval;
  setInterval: (iv: CandleInterval) => void;
  marketState: MarketStatePayload | null;
  prevSpot: number | null;
  candles: CandleBar[];
  positions: TrackedPosition[];
  alerts: AlertEvent[];
  health: EngineHealth | null;
  status: ConnectionStatus;
  blackouts: BlackoutWindow[];
  engineConfig: EngineRiskConfig | null;
  switchMockScenario: (scenario: MockScenario) => Promise<void>;
  closePosition: (positionId: number) => Promise<void>;
  refreshStaticData: () => Promise<void>;
}

const MarketStreamContext = createContext<MarketStreamContextValue | null>(null);

export function MarketStreamProvider({ children }: { children: ReactNode }) {
  const [ticker, setTicker] = useState<TickerSymbol>("SPX");
  const [interval, setInterval] = useState<CandleInterval>("1m");
  const [blackouts, setBlackouts] = useState<BlackoutWindow[]>([]);
  const [engineConfig, setEngineConfig] = useState<EngineRiskConfig | null>(null);

  const stream = useMarketStream(ticker, interval);

  const refreshStaticData = useCallback(async () => {
    try {
      const [blackoutsRes, configRes] = await Promise.all([
        fetch(`${API_BASE}/api/blackouts`),
        fetch(`${API_BASE}/api/config`),
      ]);
      if (blackoutsRes.ok) setBlackouts(await blackoutsRes.json());
      if (configRes.ok) setEngineConfig(await configRes.json());
    } catch {
      // Ignore transient startup network errors
    }
  }, []);

  useEffect(() => {
    refreshStaticData();
    const timer = window.setInterval(refreshStaticData, 30000);
    return () => window.clearInterval(timer);
  }, [refreshStaticData]);

  const value = useMemo<MarketStreamContextValue>(
    () => ({
      ticker,
      setTicker,
      interval,
      setInterval,
      marketState: stream.marketState,
      prevSpot: stream.prevSpot,
      candles: stream.candles,
      positions: stream.positions,
      alerts: stream.alerts,
      health: stream.health,
      status: stream.status,
      blackouts,
      engineConfig,
      switchMockScenario: stream.switchMockScenario,
      closePosition: stream.closePosition,
      refreshStaticData,
    }),
    [
      ticker,
      interval,
      stream.marketState,
      stream.prevSpot,
      stream.candles,
      stream.positions,
      stream.alerts,
      stream.health,
      stream.status,
      stream.switchMockScenario,
      stream.closePosition,
      blackouts,
      engineConfig,
      refreshStaticData,
    ]
  );

  return <MarketStreamContext.Provider value={value}>{children}</MarketStreamContext.Provider>;
}

export function useMarketStreamContext(): MarketStreamContextValue {
  const ctx = useContext(MarketStreamContext);
  if (!ctx) {
    throw new Error("useMarketStreamContext must be used inside MarketStreamProvider");
  }
  return ctx;
}
