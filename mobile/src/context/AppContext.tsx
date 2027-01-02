import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { AppState, type AppStateStatus, Platform } from "react-native";
import AsyncStorage from "@react-native-async-storage/async-storage";
import * as SecureStore from "expo-secure-store";
import {
  apiFetch,
  appendWsTicket,
  buildWsUrl,
  fetchWsTicket,
  normalizeServerUrl,
} from "@/api/client";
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

async function readSecureApiKey(): Promise<string> {
  if (Platform.OS !== "web") {
    try {
      const secureVal = await SecureStore.getItemAsync(STORAGE_API_KEY);
      if (secureVal) {
        // Clean up any legacy plaintext copy in AsyncStorage
        AsyncStorage.removeItem(STORAGE_API_KEY).catch(() => {});
        return secureVal;
      }
      const legacyVal = await AsyncStorage.getItem(STORAGE_API_KEY);
      if (legacyVal) {
        await SecureStore.setItemAsync(STORAGE_API_KEY, legacyVal);
        await AsyncStorage.removeItem(STORAGE_API_KEY);
        return legacyVal;
      }
      return "";
    } catch {
      // Fallback below if SecureStore is unavailable on this runtime
    }
  }
  return (await AsyncStorage.getItem(STORAGE_API_KEY)) ?? "";
}

async function writeSecureApiKey(key: string): Promise<void> {
  if (Platform.OS !== "web") {
    try {
      if (key) {
        await SecureStore.setItemAsync(STORAGE_API_KEY, key);
      } else {
        await SecureStore.deleteItemAsync(STORAGE_API_KEY);
      }
      await AsyncStorage.removeItem(STORAGE_API_KEY);
      return;
    } catch {
      // Fallback below if SecureStore is unavailable on this runtime
    }
  }
  if (key) {
    await AsyncStorage.setItem(STORAGE_API_KEY, key);
  } else {
    await AsyncStorage.removeItem(STORAGE_API_KEY);
  }
}

interface AppContextValue {
  hydrated: boolean;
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
  refreshNow: (override?: { serverUrl?: string; apiKey?: string }) => Promise<void>;
}

const AppContext = createContext<AppContextValue | null>(null);

export function AppProvider({ children }: { children: React.ReactNode }) {
  const [hydrated, setHydrated] = useState(false);
  const [isForeground, setIsForeground] = useState<boolean>(
    AppState.currentState === "active"
  );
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
  const serverUrlRef = useRef<string>(serverUrl);
  serverUrlRef.current = serverUrl;
  const candleReqSeqRef = useRef(0);
  const candleAbortRef = useRef<AbortController | null>(null);
  const refreshReqSeqRef = useRef(0);
  const refreshInFlightRef = useRef(false);

  useEffect(() => {
    const sub = AppState.addEventListener("change", (nextState: AppStateStatus) => {
      setIsForeground(nextState === "active");
    });
    return () => sub.remove();
  }, []);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const [savedUrl, savedKey, savedTok] = await Promise.all([
          AsyncStorage.getItem(STORAGE_SERVER_URL),
          readSecureApiKey(),
          AsyncStorage.getItem(STORAGE_PUSH_TOKEN),
        ]);
        if (!active) return;
        if (savedUrl) setServerUrl(normalizeServerUrl(savedUrl));
        if (savedKey) setApiKey(savedKey);
        if (savedTok) setPushTokenState(savedTok);
      } catch {
        // Proceed with defaults if local storage read fails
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
    const urlChanged = clean !== serverUrlRef.current;
    setServerUrl(clean);
    setApiKey(cleanKey);
    const tasks: Promise<unknown>[] = [
      AsyncStorage.setItem(STORAGE_SERVER_URL, clean),
      writeSecureApiKey(cleanKey),
    ];
    if (urlChanged) {
      setPushTokenState(null);
      tasks.push(AsyncStorage.removeItem(STORAGE_PUSH_TOKEN));
    }
    await Promise.all(tasks);
  }, []);

  const setPushToken = useCallback(async (token: string | null) => {
    setPushTokenState(token);
    if (token) {
      await AsyncStorage.setItem(STORAGE_PUSH_TOKEN, token);
    } else {
      await AsyncStorage.removeItem(STORAGE_PUSH_TOKEN);
    }
  }, []);

  // Clear stale chart/quote state immediately when ticker or server changes
  useEffect(() => {
    setMarketState(null);
    setCandles([]);
  }, [ticker, serverUrl]);

  useEffect(() => {
    setCandles([]);
  }, [interval]);

  const fetchCandles = useCallback(async () => {
    if (!hydrated) return;
    candleAbortRef.current?.abort();
    const controller = new AbortController();
    candleAbortRef.current = controller;
    const seq = ++candleReqSeqRef.current;
    try {
      const data = await apiFetch<CandleBar[]>(
        serverUrl,
        `/api/candles/${ticker}?interval=${interval}`,
        { apiKey, signal: controller.signal }
      );
      if (seq === candleReqSeqRef.current && !controller.signal.aborted) {
        setCandles(data);
      }
    } catch {
      // Transient startup/network/abort errors handled by status indicator
    }
  }, [hydrated, serverUrl, apiKey, ticker, interval]);

  const refreshNow = useCallback(
    async (override?: { serverUrl?: string; apiKey?: string }) => {
      if (!hydrated && !override) return;
      const targetUrl = override?.serverUrl ? normalizeServerUrl(override.serverUrl) : serverUrl;
      const targetKey = override?.apiKey !== undefined ? override.apiKey.trim() : apiKey;
      const seq = ++refreshReqSeqRef.current;
      refreshInFlightRef.current = true;
      try {
        const [h, pos, cons] = await Promise.all([
          apiFetch<EngineHealth>(targetUrl, "/api/health", { apiKey: targetKey }),
          apiFetch<TrackedPosition[]>(targetUrl, "/api/positions?limit=25", { apiKey: targetKey }),
          apiFetch<ConsolidatedLiveAlertsResponse>(
            targetUrl,
            "/api/consolidated-live-alerts?ticker=ALL",
            { apiKey: targetKey }
          ),
        ]);
        if (seq === refreshReqSeqRef.current) {
          setHealth(h);
          setPositions(pos);
          setConsolidated(cons);
          setLastError(null);
        }
      } catch (err) {
        if (seq === refreshReqSeqRef.current) {
          setLastError(err instanceof Error ? err.message : "Unable to reach backend");
        }
      } finally {
        refreshInFlightRef.current = false;
      }
    },
    [hydrated, serverUrl, apiKey]
  );

  useEffect(() => {
    if (!hydrated || !isForeground) return;
    fetchCandles();
    return () => {
      candleAbortRef.current?.abort();
    };
  }, [hydrated, isForeground, fetchCandles]);

  // Chained non-overlapping 5s polling that pauses automatically when backgrounded
  useEffect(() => {
    if (!hydrated || !isForeground) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const loop = async () => {
      if (cancelled) return;
      if (!refreshInFlightRef.current) {
        await refreshNow();
      }
      if (!cancelled) {
        timer = setTimeout(loop, 5000);
      }
    };

    loop();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [hydrated, isForeground, refreshNow]);

  useEffect(() => {
    if (!hydrated || !isForeground) {
      if (hydrated && !isForeground) {
        setStatus("reconnecting");
      }
      return;
    }
    let ws: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let ticketAbort: AbortController | null = null;
    let attempt = 0;
    let disposed = false;

    const clearTimer = () => {
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    };

    const scheduleReconnect = () => {
      if (disposed) return;
      clearTimer();
      attempt += 1;
      setStatus("reconnecting");
      const delay = Math.min(1000 * Math.pow(1.6, attempt), 10000);
      reconnectTimer = setTimeout(() => {
        void connect();
      }, delay);
    };

    const connect = async () => {
      if (disposed) return;
      clearTimer();
      setStatus(attempt === 0 ? "connecting" : "reconnecting");
      ticketAbort?.abort();
      ticketAbort = new AbortController();

      let wsUrl = buildWsUrl(serverUrl, `/ws/market-state?ticker=${ticker}`);
      if (apiKey.trim()) {
        const ticket = await fetchWsTicket(serverUrl, apiKey, ticketAbort.signal);
        if (disposed) return;
        wsUrl = appendWsTicket(wsUrl, ticket);
      }

      try {
        const sock = new WebSocket(wsUrl);
        ws = sock;

        sock.onopen = () => {
          if (disposed || ws !== sock) return;
          attempt = 0;
          setStatus("connected");
          setLastError(null);
          void fetchCandles();
        };

        sock.onmessage = (event) => {
          if (disposed || ws !== sock) return;
          try {
            const payload = JSON.parse(String(event.data)) as MarketStatePayload;
            if (payload.ticker && payload.ticker.toUpperCase() !== ticker.toUpperCase()) {
              return;
            }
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

        sock.onerror = () => {
          if (ws === sock) {
            sock.close();
          }
        };

        sock.onclose = () => {
          if (!disposed && ws === sock) {
            scheduleReconnect();
          }
        };
      } catch {
        scheduleReconnect();
      }
    };

    void connect();
    return () => {
      disposed = true;
      clearTimer();
      ticketAbort?.abort();
      if (ws) {
        ws.onopen = null;
        ws.onmessage = null;
        ws.onerror = null;
        ws.onclose = null;
        ws.close();
        ws = null;
      }
    };
  }, [hydrated, isForeground, serverUrl, apiKey, ticker, fetchCandles]);

  const value = useMemo<AppContextValue>(
    () => ({
      hydrated,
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
      hydrated,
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
