import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { apiFetch, buildWsUrl, normalizeServerUrl } from "@/api/client";
import type {
  CandleBar,
  CandleInterval,
  ConnectionStatus,
  ConsolidatedLiveAlertsResponse,
  EngineHealth,
  MarketStatePayload,
  TickerSymbol,
  TrackedPosition,
} from "@/types/market";

const STORAGE_SERVER_URL = "zero_dte_mobile_server_url_v1";
const STORAGE_API_KEY = "zero_dte_mobile_api_key_v1";
const STORAGE_PUSH_TOKEN = "zero_dte_mobile_push_token_v1";

interface AppContextValue {
  serverUrl: string;
  apiKey: string;
  pushToken: string | null;
  setServerConfig: (url: string, key: string) => Promise<void>;
  setPushToken: (token: string | null) => Promise<void>;
  ticker: TickerSymbol;
  setTicker: (t: TickerSymbol) => void;
  interval: CandleInterval;
  setInterval: (iv: CandleInterval) => void;
  marketState: MarketStatePayload | null;
  candles: CandleBar[];
  positions: TrackedPosition[];
  consolidated: ConsolidatedLiveAlertsResponse | null;
  health: EngineHealth | null;
  status: ConnectionStatus;
  lastError: string | null;
  refreshNow: () => Promise<void>;
}

const AppContext = createContext<AppContextValue | null>(null);

export function AppProvider({ children }: { children: React.ReactNode }) {
  const [hydrated, setHydrated] = useState(false);
  const [serverUrl, setServerUrl] = useState("http://localhost:8000");
  const [apiKey, setApiKey] = useState("");
  const [pushToken, setPushTokenState] = useState<string | null>(null);

  const [ticker, setTicker] = useState<TickerSymbol>("SPX");
  const [interval, setInterval] = useState<CandleInterval>("1m");

  const [marketState, setMarketState] = useState<MarketStatePayload | null>(null);
  const [candles, setCandles] = useState<CandleBar[]>([]);
  const [positions, setPositions] = useState<TrackedPosition[]>([]);
  const [consolidated, setConsolidated] = useState<ConsolidatedLiveAlertsResponse | null>(null);
  const [health, setHealth] = useState<EngineHealth | null>(null);
  const [status, setStatus] = useState<ConnectionStatus>("connecting");
  const [lastError, setLastError] = useState<string | null>(null);

  const intervalRef = useRef<CandleInterval>(interval);
  intervalRef.current = interval;

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const [savedUrl, savedKey, savedTok] = await Promise.all([
          AsyncStorage.getItem(STORAGE_SERVER_URL),
          AsyncStorage.getItem(STORAGE_API_KEY),
          AsyncStorage.getItem(STORAGE_PUSH_TOKEN),
        ]);
        if (!active) return;
        if (savedUrl) setServerUrl(normalizeServerUrl(savedUrl));
        if (savedKey) setApiKey(savedKey);
        if (savedTok) setPushTokenState(savedTok);
      } finally {
        if (active) setHydrated(true);
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  const setServerConfig = useCallback(async (url: string, key: string) => {
    const clean = normalizeServerUrl(url);
    const cleanKey = key.trim();
    setServerUrl(clean);
    setApiKey(cleanKey);
    await Promise.all([
      AsyncStorage.setItem(STORAGE_SERVER_URL, clean),
      AsyncStorage.setItem(STORAGE_API_KEY, cleanKey),
    ]);
  }, []);

  const setPushToken = useCallback(async (token: string | null) => {
    setPushTokenState(token);
    if (token) {
      await AsyncStorage.setItem(STORAGE_PUSH_TOKEN, token);
    } else {
      await AsyncStorage.removeItem(STORAGE_PUSH_TOKEN);
    }
  }, []);

  const fetchCandles = useCallback(async () => {
    if (!hydrated) return;
    try {
      const data = await apiFetch<CandleBar[]>(
        serverUrl,
        `/api/candles/${ticker}?interval=${interval}`,
        { apiKey }
      );
      setCandles(data);
    } catch {
      // Transient startup/network errors handled by status indicator
    }
  }, [hydrated, serverUrl, apiKey, ticker, interval]);

  const refreshNow = useCallback(async () => {
    if (!hydrated) return;
    try {
      const [h, pos, cons] = await Promise.all([
        apiFetch<EngineHealth>(serverUrl, "/api/health", { apiKey }),
        apiFetch<TrackedPosition[]>(serverUrl, "/api/positions?limit=25", { apiKey }),
        apiFetch<ConsolidatedLiveAlertsResponse>(
          serverUrl,
          "/api/consolidated-live-alerts?ticker=ALL",
          { apiKey }
        ),
      ]);
      setHealth(h);
      setPositions(pos);
      setConsolidated(cons);
      setLastError(null);
    } catch (err) {
      setLastError(err instanceof Error ? err.message : "Unable to reach backend");
    }
  }, [hydrated, serverUrl, apiKey]);

  useEffect(() => {
    if (!hydrated) return;
    fetchCandles();
  }, [hydrated, fetchCandles]);

  useEffect(() => {
    if (!hydrated) return;
    refreshNow();
    const timer = globalThis.setInterval(refreshNow, 5000);
    return () => globalThis.clearInterval(timer);
  }, [hydrated, refreshNow]);

  useEffect(() => {
    if (!hydrated) return;
    let ws: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let attempt = 0;
    let disposed = false;

    const connect = () => {
      if (disposed) return;
      setStatus(attempt === 0 ? "connecting" : "reconnecting");
      try {
        const wsUrl = buildWsUrl(serverUrl, `/ws/market-state?ticker=${ticker}`);
        ws = new WebSocket(wsUrl);
      } catch {
        scheduleReconnect();
        return;
      }

      ws.onopen = () => {
        attempt = 0;
        setStatus("connected");
        setLastError(null);
      };

      ws.onmessage = (event) => {
        try {
          const payload = JSON.parse(String(event.data)) as MarketStatePayload;
          setMarketState(payload);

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
                  ...last,
                  high: Math.max(last.high, payload.spot),
                  low: Math.min(last.low, payload.spot),
                  close: payload.spot,
                };
                return [...prev.slice(0, -1), updated];
              }
              if (barTime > last.time) {
                return [
                  ...prev.slice(-179),
                  {
                    time: barTime,
                    open: payload.spot,
                    high: payload.spot,
                    low: payload.spot,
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

      ws.onerror = () => {
        ws?.close();
      };

      ws.onclose = () => {
        if (!disposed) {
          scheduleReconnect();
        }
      };
    };

    const scheduleReconnect = () => {
      if (disposed) return;
      attempt += 1;
      setStatus("reconnecting");
      const delay = Math.min(1000 * Math.pow(1.6, attempt), 10000);
      reconnectTimer = setTimeout(connect, delay);
    };

    connect();
    return () => {
      disposed = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      ws?.close();
    };
  }, [hydrated, serverUrl, ticker]);

  const value = useMemo<AppContextValue>(
    () => ({
      serverUrl,
      apiKey,
      pushToken,
      setServerConfig,
      setPushToken,
      ticker,
      setTicker,
      interval,
      setInterval,
      marketState,
      candles,
      positions,
      consolidated,
      health,
      status,
      lastError,
      refreshNow,
    }),
    [
      serverUrl,
      apiKey,
      pushToken,
      setServerConfig,
      setPushToken,
      ticker,
      interval,
      marketState,
      candles,
      positions,
      consolidated,
      health,
      status,
      lastError,
      refreshNow,
    ]
  );

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}

export function useAppContext(): AppContextValue {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error("useAppContext must be used inside AppProvider");
  return ctx;
}
