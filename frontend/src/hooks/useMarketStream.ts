"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type {
  AlertEvent,
  CandleBar,
  CandleInterval,
  EngineHealth,
  MarketStatePayload,
  MockScenario,
  TickerSymbol,
  TrackedPosition,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const WS_BASE = process.env.NEXT_PUBLIC_WS_URL || "ws://localhost:8000/ws/market-state";

export type ConnectionStatus = "connecting" | "connected" | "reconnecting";

export function useMarketStream(ticker: TickerSymbol, interval: CandleInterval) {
  const [marketState, setMarketState] = useState<MarketStatePayload | null>(null);
  const [prevSpot, setPrevSpot] = useState<number | null>(null);
  const [candles, setCandles] = useState<CandleBar[]>([]);
  const [positions, setPositions] = useState<TrackedPosition[]>([]);
  const [alerts, setAlerts] = useState<AlertEvent[]>([]);
  const [health, setHealth] = useState<EngineHealth | null>(null);
  const [status, setStatus] = useState<ConnectionStatus>("connecting");

  const intervalRef = useRef<CandleInterval>(interval);
  intervalRef.current = interval;

  const fetchSideData = useCallback(async () => {
    try {
      const [healthRes, posRes, alertRes] = await Promise.all([
        fetch(`${API_BASE}/api/health`),
        fetch(`${API_BASE}/api/positions?limit=30`),
        fetch(`${API_BASE}/api/alerts?limit=60`),
      ]);
      if (healthRes.ok) setHealth(await healthRes.json());
      if (posRes.ok) setPositions(await posRes.json());
      if (alertRes.ok) setAlerts(await alertRes.json());
    } catch {
      // Backend may be starting up; periodic refresh will recover
    }
  }, []);

  const fetchCandles = useCallback(async (t: TickerSymbol, iv: CandleInterval) => {
    try {
      const res = await fetch(`${API_BASE}/api/candles/${t}?interval=${iv}`);
      if (res.ok) {
        const data: CandleBar[] = await res.json();
        setCandles(data);
      }
    } catch {
      // Ignore transient fetch errors
    }
  }, []);

  // Hydrate candles whenever ticker or timeframe changes
  useEffect(() => {
    fetchCandles(ticker, interval);
  }, [ticker, interval, fetchCandles]);

  // Hydrate & periodically sync positions, alerts, and health
  useEffect(() => {
    fetchSideData();
    const timer = setInterval(fetchSideData, 4000);
    return () => clearInterval(timer);
  }, [fetchSideData]);

  // Native WebSocket connection with exponential backoff reconnect
  useEffect(() => {
    let ws: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let attempt = 0;
    let disposed = false;

    const connect = () => {
      if (disposed) return;
      setStatus(attempt === 0 ? "connecting" : "reconnecting");

      try {
        ws = new WebSocket(`${WS_BASE}?ticker=${ticker}`);
      } catch {
        scheduleReconnect();
        return;
      }

      ws.onopen = () => {
        attempt = 0;
        setStatus("connected");
      };

      ws.onmessage = (event) => {
        try {
          const payload: MarketStatePayload = JSON.parse(event.data);
          setMarketState((prev) => {
            if (prev && prev.ticker === payload.ticker) {
              setPrevSpot(prev.spot);
            } else {
              setPrevSpot(null);
            }
            return payload;
          });

          // Live update the forming 1m/5m candle bar
          const bucketSec = intervalRef.current === "5m" ? 300 : 60;
          const tsSec = Math.floor(new Date(payload.timestamp).getTime() / 1000);
          if (!Number.isNaN(tsSec) && payload.spot > 0) {
            const barTime = Math.floor(tsSec / bucketSec) * bucketSec;
            setCandles((prev) => {
              if (prev.length === 0) {
                return [
                  {
                    time: barTime,
                    open: payload.spot,
                    high: payload.spot,
                    low: payload.spot,
                    close: payload.spot,
                  },
                ];
              }
              const last = prev[prev.length - 1];
              if (last.time === barTime) {
                const updated: CandleBar = {
                  time: last.time,
                  open: last.open,
                  high: Math.max(last.high, payload.spot),
                  low: Math.min(last.low, payload.spot),
                  close: payload.spot,
                };
                return [...prev.slice(0, -1), updated];
              }
              if (barTime > last.time) {
                return [
                  ...prev.slice(-240),
                  {
                    time: barTime,
                    open: last.close,
                    high: Math.max(last.close, payload.spot),
                    low: Math.min(last.close, payload.spot),
                    close: payload.spot,
                  },
                ];
              }
              return prev;
            });
          }
        } catch {
          // Ignore malformed frame
        }
      };

      ws.onclose = () => {
        if (!disposed) scheduleReconnect();
      };

      ws.onerror = () => {
        ws?.close();
      };
    };

    const scheduleReconnect = () => {
      if (disposed) return;
      setStatus("reconnecting");
      const delay = Math.min(10000, 1000 * Math.pow(1.6, attempt));
      attempt += 1;
      reconnectTimer = setTimeout(connect, delay);
    };

    connect();

    return () => {
      disposed = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
        ws.close();
      }
    };
  }, [ticker]);

  const switchMockScenario = useCallback(
    async (scenario: MockScenario) => {
      try {
        const res = await fetch(`${API_BASE}/api/mock/scenario`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ scenario }),
        });
        if (res.ok) {
          await fetchSideData();
        }
      } catch {
        // Ignore
      }
    },
    [fetchSideData]
  );

  const closePosition = useCallback(
    async (positionId: number) => {
      try {
        const res = await fetch(`${API_BASE}/api/positions/${positionId}/close`, {
          method: "POST",
        });
        if (res.ok) {
          await fetchSideData();
        }
      } catch {
        // Ignore
      }
    },
    [fetchSideData]
  );

  return {
    marketState,
    prevSpot,
    candles,
    positions,
    alerts,
    health,
    status,
    switchMockScenario,
    closePosition,
  };
}
