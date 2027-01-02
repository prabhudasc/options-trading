"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type {
  AlertEvent,
  CandleBar,
  CandleInterval,
  MarketStatePayload,
  SimControlAction,
  SimFramePayload,
  SimRunDetail,
  SimRunRecord,
  SimSpeed,
  SimStatus,
  TickerSymbol,
  TrackedPosition,
} from "@/types/market";

import { API_BASE, appendWsTicket, fetchWsTicket, getWsOrigin, readApiError } from "@/lib/apiClient";

export function useSimulation() {
  const [runId, setRunId] = useState<number | null>(null);
  const [status, setStatus] = useState<SimStatus>("IDLE");
  const [speed, setSpeed] = useState<SimSpeed>("5x");
  const [barIndex, setBarIndex] = useState<number>(0);
  const [totalBars, setTotalBars] = useState<number>(0);
  const [progressPct, setProgressPct] = useState<number>(0);
  const [error, setError] = useState<string | null>(null);

  const [marketState, setMarketState] = useState<MarketStatePayload | null>(null);
  const [candles, setCandles] = useState<CandleBar[]>([]);
  const [positions, setPositions] = useState<TrackedPosition[]>([]);
  const [alerts, setAlerts] = useState<AlertEvent[]>([]);
  const [activeSummary, setActiveSummary] = useState<SimRunRecord | null>(null);
  const [savedRuns, setSavedRuns] = useState<SimRunRecord[]>([]);

  const wsRef = useRef<WebSocket | null>(null);
  const activeRunIdRef = useRef<number | null>(null);
  const reqAbortRef = useRef<AbortController | null>(null);

  const closeSocket = useCallback(() => {
    if (reqAbortRef.current) {
      reqAbortRef.current.abort();
      reqAbortRef.current = null;
    }
    if (wsRef.current) {
      const old = wsRef.current;
      old.onopen = null;
      old.onmessage = null;
      old.onerror = null;
      old.onclose = null;
      if (old.readyState === WebSocket.OPEN || old.readyState === WebSocket.CONNECTING) {
        old.close();
      }
      wsRef.current = null;
    }
  }, []);

  const refreshRuns = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/simulation/runs?limit=20`);
      if (res.ok) {
        setSavedRuns(await res.json());
      }
    } catch {
      // Ignore transient errors
    }
  }, []);

  useEffect(() => {
    refreshRuns();
    return () => closeSocket();
  }, [refreshRuns, closeSocket]);

  const connectRunSocket = useCallback(
    (targetRunId: number) => {
      closeSocket();
      activeRunIdRef.current = targetRunId;
      const controller = new AbortController();
      reqAbortRef.current = controller;

      void (async () => {
        const ticket = await fetchWsTicket(controller.signal);
        if (controller.signal.aborted || activeRunIdRef.current !== targetRunId) return;

        const ws = new WebSocket(appendWsTicket(`${getWsOrigin()}/ws/simulation/${targetRunId}`, ticket));
        wsRef.current = ws;
        let sawTerminal = false;

        ws.onmessage = (event) => {
          if (wsRef.current !== ws || activeRunIdRef.current !== targetRunId) return;
          try {
            const frame: SimFramePayload = JSON.parse(event.data);
            setStatus(frame.status);
            setSpeed(frame.speed);
            setBarIndex(frame.bar_index);
            setTotalBars(frame.total_bars);
            setProgressPct(frame.progress_pct);
            setMarketState(frame.market_state);
            setPositions(frame.positions);
            setAlerts(frame.alerts);
            setActiveSummary(frame.summary);

            setCandles((prev) => {
              if (prev.length === 0) return [frame.candle];
              const last = prev[prev.length - 1];
              if (last.time === frame.candle.time) {
                return [...prev.slice(0, -1), frame.candle];
              }
              if (frame.candle.time > last.time) {
                return [...prev, frame.candle];
              }
              return prev;
            });

            if (frame.status === "COMPLETED" || frame.status === "ERROR") {
              sawTerminal = true;
              refreshRuns();
              fetch(`${API_BASE}/api/simulation/runs/${targetRunId}`, { signal: controller.signal })
                .then((r) => (r.ok ? r.json() : null))
                .then((detail: SimRunDetail | null) => {
                  if (
                    activeRunIdRef.current === targetRunId &&
                    !controller.signal.aborted &&
                    detail &&
                    detail.candles.length > 0
                  ) {
                    setCandles(detail.candles);
                  }
                })
                .catch(() => {});
            }
          } catch {
            // Ignore malformed frames
          }
        };

        ws.onerror = () => {
          // Handled in onclose
        };

        ws.onclose = (ev) => {
          if (wsRef.current !== ws || activeRunIdRef.current !== targetRunId) return;
          if (!sawTerminal) {
            setStatus("ERROR");
            setError(ev.reason || `Simulation stream disconnected (code ${ev.code}).`);
          }
        };
      })();
    },
    [closeSocket, refreshRuns]
  );

  const startSimulation = useCallback(
    async (params: {
      ticker: TickerSymbol;
      date: string;
      interval: CandleInterval;
      speed: SimSpeed;
    }) => {
      closeSocket();
      setError(null);
      setStatus("LOADING");
      setCandles([]);
      setPositions([]);
      setAlerts([]);
      setMarketState(null);
      setBarIndex(0);
      setTotalBars(0);
      setProgressPct(0);

      try {
        const res = await fetch(`${API_BASE}/api/simulation/start`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(params),
        });

        if (!res.ok) {
          setError(await readApiError(res, `Simulation request failed (HTTP ${res.status})`));
          setStatus("ERROR");
          return;
        }

        const record: SimRunRecord = await res.json();
        setRunId(record.id);
        setActiveSummary(record);
        setTotalBars(record.total_bars);
        setSpeed(params.speed);
        setStatus(record.status);
        connectRunSocket(record.id);
        refreshRuns();
      } catch (err) {
        setError(
          err instanceof Error
            ? `Cannot reach backend API: ${err.message}`
            : "Failed to connect to backend API."
        );
        setStatus("ERROR");
      }
    },
    [closeSocket, connectRunSocket, refreshRuns]
  );

  const controlSimulation = useCallback(
    async (action: SimControlAction, newSpeed?: SimSpeed) => {
      if (runId === null) return;
      setError(null);

      if (action === "reset") {
        setCandles([]);
        setPositions([]);
        setAlerts([]);
        setBarIndex(0);
        setProgressPct(0);
      }

      try {
        const res = await fetch(`${API_BASE}/api/simulation/${runId}/control`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action, speed: newSpeed }),
        });
        if (!res.ok) {
          setError(await readApiError(res, `Control action '${action}' failed (HTTP ${res.status})`));
          return;
        }
        const updated: SimRunRecord = await res.json();
        setActiveSummary(updated);
        setStatus(updated.status);
        if (newSpeed) setSpeed(newSpeed);
        if (action === "instant") setSpeed("INSTANT");
      } catch {
        setError("Failed to send playback control command.");
      }
    },
    [runId]
  );

  const loadSavedRun = useCallback(
    async (targetRunId: number) => {
      closeSocket();
      activeRunIdRef.current = targetRunId;
      const controller = new AbortController();
      reqAbortRef.current = controller;
      setError(null);
      try {
        const res = await fetch(`${API_BASE}/api/simulation/runs/${targetRunId}`, {
          signal: controller.signal,
        });
        if (!res.ok) {
          setError(await readApiError(res, `Failed to load simulation run #${targetRunId} (HTTP ${res.status})`));
          return;
        }
        const detail: SimRunDetail = await res.json();
        if (controller.signal.aborted || activeRunIdRef.current !== targetRunId) return;
        setRunId(detail.summary.id);
        setActiveSummary(detail.summary);
        setStatus(detail.summary.status);
        setBarIndex(detail.summary.completed_bars);
        setTotalBars(detail.summary.total_bars);
        setProgressPct(
          detail.summary.total_bars > 0
            ? Math.round((detail.summary.completed_bars / detail.summary.total_bars) * 1000) / 10
            : 100
        );
        setPositions(detail.positions);
        setAlerts(detail.alerts);
        setCandles(detail.candles);
        setMarketState(detail.latest_state);
      } catch {
        setError("Failed to load saved simulation run.");
      }
    },
    [closeSocket]
  );

  return {
    runId,
    status,
    speed,
    barIndex,
    totalBars,
    progressPct,
    error,
    marketState,
    candles,
    positions,
    alerts,
    activeSummary,
    savedRuns,
    startSimulation,
    controlSimulation,
    loadSavedRun,
    refreshRuns,
  };
}
