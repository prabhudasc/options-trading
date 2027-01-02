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

import { API_BASE, appendWsTicket, fetchWsTicket, getWsBaseUrl, readApiError } from "@/lib/apiClient";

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
  const prevStateRef = useRef<MarketStatePayload | null>(null);
  const sideInFlightRef = useRef(false);

  const fetchSideData = useCallback(async (signal?: AbortSignal) => {
    if (sideInFlightRef.current) return;
    sideInFlightRef.current = true;
    try {
      const [healthRes, posRes, alertRes] = await Promise.all([
        fetch(`${API_BASE}/api/health`, { signal }),
        fetch(`${API_BASE}/api/positions?limit=30`, { signal }),
        fetch(`${API_BASE}/api/alerts?limit=60`, { signal }),
      ]);
      if (signal?.aborted) return;
      if (healthRes.ok) setHealth(await healthRes.json());
      if (posRes.ok) setPositions(await posRes.json());
      if (alertRes.ok) setAlerts(await alertRes.json());
    } catch {
      // Backend may be starting up or request aborted; periodic refresh will recover
    } finally {
      sideInFlightRef.current = false;
    }
  }, []);

  const fetchCandles = useCallback(
    async (t: TickerSymbol, iv: CandleInterval, signal?: AbortSignal) => {
      try {
        const res = await fetch(`${API_BASE}/api/candles/${t}?interval=${iv}`, { signal });
        if (res.ok && !signal?.aborted) {
          const data: CandleBar[] = await res.json();
          if (!signal?.aborted) setCandles(data);
        }
      } catch {
        // Ignore transient or aborted fetch errors
      }
    },
    []
  );

  // Hydrate candles whenever ticker or timeframe changes; clear stale ticker bars immediately
  useEffect(() => {
    const controller = new AbortController();
    setCandles([]);
    void fetchCandles(ticker, interval, controller.signal);
    return () => controller.abort();
  }, [ticker, interval, fetchCandles]);

  // Hydrate & periodically sync positions, alerts, and health
  useEffect(() => {
    const controller = new AbortController();
    void fetchSideData(controller.signal);
    const timer = setInterval(() => void fetchSideData(controller.signal), 4000);
    return () => {
      clearInterval(timer);
      controller.abort();
    };
  }, [fetchSideData]);

  // Native WebSocket connection with exponential backoff reconnect & ticket auth
  useEffect(() => {
    let ws: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let attempt = 0;
    let disposed = false;
    const ticketAbort = new AbortController();

    setMarketState(null);
    setPrevSpot(null);
    prevStateRef.current = null;

    const connect = async () => {
      if (disposed) return;
      setStatus(attempt === 0 ? "connecting" : "reconnecting");

      const ticket = await fetchWsTicket(ticketAbort.signal);
      if (disposed) return;

      try {
        const wsUrl = appendWsTicket(`${getWsBaseUrl()}?ticker=${ticker}`, ticket);
        ws = new WebSocket(wsUrl);
      } catch {
        scheduleReconnect();
        return;
      }

      const activeWs = ws;
      activeWs.onopen = () => {
        if (disposed || ws !== activeWs) return;
        attempt = 0;
        setStatus("connected");
      };

      activeWs.onmessage = (event) => {
        if (disposed || ws !== activeWs) return;
        try {
          const payload: MarketStatePayload = JSON.parse(event.data);
          if (payload.ticker?.toUpperCase() !== ticker.toUpperCase()) return;

          const prev = prevStateRef.current;
          prevStateRef.current = payload;
          setPrevSpot(prev && prev.ticker === payload.ticker ? prev.spot : null);
          setMarketState(payload);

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

      activeWs.onclose = () => {
        if (!disposed && ws === activeWs) scheduleReconnect();
      };

      activeWs.onerror = () => {
        if (ws === activeWs) activeWs.close();
      };
    };

    const scheduleReconnect = () => {
      if (disposed) return;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      setStatus("reconnecting");
      const delay = Math.min(10000, 1000 * Math.pow(1.6, attempt));
      attempt += 1;
      reconnectTimer = setTimeout(() => void connect(), delay);
    };

    void connect();

    return () => {
      disposed = true;
      ticketAbort.abort();
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (ws) {
        ws.onopen = null;
        ws.onmessage = null;
        ws.onclose = null;
        ws.onerror = null;
        if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
          ws.close();
        }
        ws = null;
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
      const res = await fetch(`${API_BASE}/api/positions/${positionId}/close`, {
        method: "POST",
      });
      if (!res.ok) {
        throw new Error(await readApiError(res, `Failed to close position #${positionId} (HTTP ${res.status})`));
      }
      await fetchSideData();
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
