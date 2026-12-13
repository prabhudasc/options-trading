"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  Database,
  Download,
  History,
  Loader2,
  Play,
} from "lucide-react";
import { SessionTimeBar } from "@/components/SessionTimeBar";
import { TradingDatePicker } from "@/components/TradingDatePicker";
import {
  formatCstClock,
  formatCstFullDateTime,
  formatDurationHeld,
  getTodayCstDate,
} from "@/lib/timezone";
import type {
  BacktestExitReason,
  LiveAlertRecord,
  LiveAlertsHistoryDatesResponse,
  LiveAlertsHistoryResponse,
  LiveAlertsSummary,
  RegimeType,
} from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function formatMacroRegimeBadge(regime: RegimeType) {
  if (regime === "MEAN_REVERSION") {
    return {
      label: "MEAN_REVERSION",
      cls: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
    };
  }
  return {
    label: "TREND_VOLATILE",
    cls: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  };
}

function formatSubRegimeBadge(subRegime: string) {
  const upper = subRegime.toUpperCase();
  if (upper.includes("PANIC")) {
    return "border-rose-500/40 bg-rose-500/15 text-rose-300";
  }
  if (upper.includes("NEG_GEX")) {
    return "border-sky-500/40 bg-sky-500/15 text-sky-300";
  }
  return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
}

function formatExitBadge(reason: BacktestExitReason | null) {
  if (reason === "TAKE_PROFIT") {
    return { label: "TP", cls: "bg-emerald-500/20 text-emerald-300 border-emerald-500/40" };
  }
  if (reason === "TRAILING_STOP") {
    return { label: "TRAIL", cls: "bg-sky-500/20 text-sky-300 border-sky-500/40" };
  }
  if (reason === "TIME_STOP") {
    return { label: "TIME", cls: "bg-amber-500/20 text-amber-300 border-amber-500/40" };
  }
  if (reason === "STOP_LOSS") {
    return { label: "SL", cls: "bg-rose-500/20 text-rose-300 border-rose-500/40" };
  }
  if (reason === "EXPIRATION") {
    return { label: "EXP", cls: "bg-indigo-500/20 text-indigo-300 border-indigo-500/40" };
  }
  return { label: "EOD", cls: "bg-slate-700/60 text-slate-300 border-slate-600" };
}

function csvCell(val: string | number): string {
  const s = String(val);
  if (s.includes(",") || s.includes('"') || s.includes("\n")) {
    return `"${s.replaceAll('"', '""')}"`;
  }
  return s;
}

const EMPTY_SUMMARY: LiveAlertsSummary = {
  total_alerts: 0,
  open_alerts: 0,
  closed_alerts: 0,
  wins: 0,
  losses: 0,
  win_rate_pct: 0,
  net_pnl: 0,
  net_pnl_contract: 0,
};

export default function LiveAlertsHistoryPage() {
  const maxDate = useMemo(() => getTodayCstDate(), []);
  const [tickerInput, setTickerInput] = useState<string>("SPX");
  const [selectedDate, setSelectedDate] = useState<string>(maxDate);
  const [availableDates, setAvailableDates] = useState<string[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [hasRun, setHasRun] = useState<boolean>(false);
  const [loadedQuery, setLoadedQuery] = useState<{ ticker: string; date: string } | null>(null);
  const [summary, setSummary] = useState<LiveAlertsSummary>(EMPTY_SUMMARY);
  const [alerts, setAlerts] = useState<LiveAlertRecord[]>([]);
  const [error, setError] = useState<string | null>(null);

  const userEditedDateRef = useRef<boolean>(false);

  useEffect(() => {
    let active = true;
    const loadAvailableDates = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/live-alerts/history/dates`, {
          cache: "no-store",
        });
        if (!res.ok) return;
        const data: LiveAlertsHistoryDatesResponse = await res.json();
        if (!active) return;
        if (Array.isArray(data.available_dates)) {
          setAvailableDates(data.available_dates);
        }
        if (!userEditedDateRef.current && data.latest_date) {
          setSelectedDate(data.latest_date <= maxDate ? data.latest_date : maxDate);
        }
      } catch {
        // Non-fatal: date picker remains usable with maxDate default
      }
    };
    void loadAvailableDates();
    return () => {
      active = false;
    };
  }, [maxDate]);

  const handleDateChange = (nextDate: string) => {
    userEditedDateRef.current = true;
    setSelectedDate(nextDate);
  };

  const handleRunHistory = async (e: React.FormEvent) => {
    e.preventDefault();
    const ticker = tickerInput.trim().toUpperCase() || "SPX";
    setTickerInput(ticker);
    setError(null);
    setIsLoading(true);

    try {
      const params = new URLSearchParams({
        date: selectedDate,
        ticker,
      });
      const res = await fetch(`${API_BASE}/api/live-alerts/history?${params.toString()}`, {
        cache: "no-store",
      });
      const body = await res.json().catch(() => null);
      if (!res.ok) {
        const detail =
          body && typeof body.detail === "string"
            ? body.detail
            : `Failed to fetch live alerts history (${res.status})`;
        throw new Error(detail);
      }
      const data = body as LiveAlertsHistoryResponse;
      const otmOnly = data.alerts.filter((a) => a.strategy !== "IRON_CONDOR");
      const openCnt = otmOnly.filter((a) => a.status === "OPEN").length;
      const closedList = otmOnly.filter((a) => a.status === "CLOSED" && a.profit_loss !== null);
      const winCnt = closedList.filter((a) => (a.profit_loss ?? 0) > 0).length;
      const lossCnt = closedList.length - winCnt;
      const netPnl = Number(closedList.reduce((acc, a) => acc + (a.profit_loss ?? 0), 0).toFixed(2));
      setAlerts(otmOnly);
      setSummary({
        total_alerts: otmOnly.length,
        open_alerts: openCnt,
        closed_alerts: closedList.length,
        wins: winCnt,
        losses: lossCnt,
        win_rate_pct: closedList.length > 0 ? Number(((winCnt / closedList.length) * 100).toFixed(1)) : 0,
        net_pnl: netPnl,
        net_pnl_contract: Number((netPnl * 100).toFixed(2)),
      });
      if (Array.isArray(data.available_dates)) {
        setAvailableDates(data.available_dates);
      }
      setLoadedQuery({ ticker: data.ticker, date: data.session_date });
      setHasRun(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load live alerts history");
    } finally {
      setIsLoading(false);
    }
  };

  const activeTicker = loadedQuery?.ticker ?? (tickerInput.trim().toUpperCase() || "SPX");
  const activeDate = loadedQuery?.date ?? selectedDate;

  const lastAlertTimestamp = useMemo(() => {
    let latestIso: string | null = null;
    let latestEpoch = 0;
    for (const row of alerts) {
      const candidate = row.closed_at || row.triggered_at;
      const ms = Date.parse(candidate);
      if (Number.isFinite(ms) && ms >= latestEpoch) {
        latestEpoch = ms;
        latestIso = candidate;
      }
    }
    return latestIso;
  }, [alerts]);

  const sessionClockLabel = useMemo(() => {
    if (!hasRun) return "08:30:00 CST";
    if (activeDate < maxDate) return "15:00:00 CST";
    if (lastAlertTimestamp) return formatCstClock(lastAlertTimestamp, true);
    return formatCstClock(new Date().toISOString(), true);
  }, [activeDate, hasRun, lastAlertTimestamp, maxDate]);

  const sessionOverridePct = useMemo(() => {
    if (!hasRun) return 0;
    if (activeDate < maxDate) return 100;
    return null;
  }, [activeDate, hasRun, maxDate]);

  const handleExportCsv = () => {
    if (alerts.length === 0) return;
    const headers = [
      "Date",
      "Ticker",
      "Sub Regime",
      "Macro Regime",
      "Ticker Price at Alert",
      "Entry Price",
      "Entry Time",
      "Exit Price",
      "Exit Time",
      "Ticker Price at Exit",
      "Time Held",
      "Profit / Loss",
    ];
    const rows = alerts.map((a) => {
      const isClosed = a.status === "CLOSED" && a.exit_price !== null;
      return [
        csvCell(formatCstFullDateTime(a.triggered_at)),
        csvCell(`${a.ticker} (${a.contract})`),
        csvCell(a.sub_regime),
        csvCell(a.macro_regime),
        csvCell(a.ticker_price_at_alert.toFixed(2)),
        csvCell(a.entry_price.toFixed(2)),
        csvCell(formatCstClock(a.triggered_at, true)),
        csvCell(isClosed ? (a.exit_price ?? 0).toFixed(2) : ""),
        csvCell(isClosed && a.closed_at ? formatCstClock(a.closed_at, true) : ""),
        csvCell(isClosed && a.exit_spot !== null ? a.exit_spot.toFixed(2) : ""),
        csvCell(formatDurationHeld(a.triggered_at, isClosed ? a.closed_at : a.triggered_at)),
        csvCell(
          isClosed && a.profit_loss !== null && a.profit_loss_pct !== null
            ? `${a.profit_loss >= 0 ? "+" : "-"}$${Math.abs(a.profit_loss).toFixed(2)} (${a.profit_loss_pct >= 0 ? "+" : ""}${a.profit_loss_pct.toFixed(1)}%)`
            : ""
        ),
      ];
    });
    const csv = [headers.join(","), ...rows.map((r) => r.join(","))].join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.setAttribute("download", `live_alerts_history_${activeTicker}_${activeDate}.csv`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <History className="h-4 w-4 text-sky-400" />
            <h1 className="text-base font-bold tracking-wider text-white uppercase">
              Live Alerts History
            </h1>
            <span
              className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono-num text-[10px] font-bold uppercase ${
                isLoading
                  ? "border-sky-500/40 bg-sky-500/15 text-sky-300"
                  : hasRun
                    ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                    : "border-slate-700 bg-slate-800/70 text-slate-300"
              }`}
            >
              <Database className="h-3 w-3" />
              {isLoading ? "LOADING" : hasRun ? "SQLITE ARCHIVE" : "READY"}
            </span>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Daily stored Live Alerts archive (08:30–15:00 CST) · Directly queries persisted OTM Buy Call / Buy Put alerts from SQLite
          </p>
        </div>

        <div className="flex items-center gap-2 font-mono-num text-[11px]">
          <div className="rounded border border-slate-800 bg-[#0b111b] px-2.5 py-1 text-slate-200">
            {activeDate} · {sessionClockLabel}
          </div>
        </div>
      </div>

      {/* Controls Card */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-3">
        <form
          onSubmit={handleRunHistory}
          className="flex flex-wrap items-end justify-between gap-3"
        >
          <div className="flex flex-wrap items-end gap-3">
            {/* Ticker Selector */}
            <div>
              <label
                htmlFor="history-ticker-input"
                className="mb-1 block text-[10px] font-bold tracking-wider text-slate-400 uppercase"
              >
                Ticker
              </label>
              <div className="flex items-center gap-1.5">
                <div className="flex rounded-md border border-slate-800 bg-[#070b11] p-0.5">
                  {(["SPX", "SPY"] as const).map((sym) => (
                    <button
                      key={sym}
                      type="button"
                      disabled={isLoading}
                      onClick={() => setTickerInput(sym)}
                      className={`rounded px-2.5 py-1 font-mono-num text-xs font-bold transition-colors ${
                        tickerInput.trim().toUpperCase() === sym
                          ? "bg-sky-500/20 text-sky-300"
                          : "text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      {sym}
                    </button>
                  ))}
                </div>
                <input
                  id="history-ticker-input"
                  aria-label="Ticker symbol"
                  type="text"
                  value={tickerInput}
                  onChange={(e) => setTickerInput(e.target.value.toUpperCase())}
                  maxLength={10}
                  disabled={isLoading}
                  placeholder="SPX"
                  className="font-mono-num w-24 rounded-md border border-slate-800 bg-[#070b11] px-2.5 py-1.5 text-xs font-bold uppercase text-white placeholder-slate-500 focus:border-sky-500 focus:outline-none disabled:opacity-60"
                />
              </div>
            </div>

            {/* Trading Date Picker */}
            <div>
              <label
                htmlFor="history-date-picker"
                className="mb-1 block text-[10px] font-bold tracking-wider text-slate-400 uppercase"
              >
                Trading Date
              </label>
              <TradingDatePicker
                id="history-date-picker"
                value={selectedDate}
                maxDate={maxDate}
                onChange={handleDateChange}
                disabled={isLoading}
              />
            </div>

            {availableDates.length > 0 && (
              <div className="pb-1 font-mono-num text-[11px] text-slate-400">
                Latest in DB:{" "}
                <button
                  type="button"
                  disabled={isLoading}
                  onClick={() => handleDateChange(availableDates[0])}
                  className="text-sky-300 underline decoration-sky-500/40 underline-offset-2 hover:text-sky-200"
                >
                  {availableDates[0]}
                </button>
              </div>
            )}
          </div>

          {/* Action Buttons */}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="submit"
              disabled={isLoading}
              className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/50 bg-emerald-500/20 px-4 py-1.5 font-mono-num text-xs font-bold text-emerald-200 transition-colors hover:bg-emerald-500/30 disabled:opacity-60"
            >
              {isLoading ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Play className="h-3.5 w-3.5" />
              )}
              {isLoading ? "Loading History..." : "Run History"}
            </button>

            <button
              type="button"
              onClick={handleExportCsv}
              disabled={alerts.length === 0}
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#070b11] px-3 py-1.5 font-mono-num text-xs font-semibold text-slate-300 hover:border-slate-500 hover:text-white disabled:opacity-40"
            >
              <Download className="h-3.5 w-3.5" />
              Export CSV
            </button>
          </div>
        </form>

        <div className="border-t border-slate-800/70 pt-2">
          <SessionTimeBar
            currentTimestamp={lastAlertTimestamp}
            currentTimeCst={sessionClockLabel}
            alerts={alerts}
            overrideProgressPct={sessionOverridePct}
          />
        </div>
      </section>

      {error && (
        <div className="flex items-start gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-200">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
          <span>{error}</span>
        </div>
      )}

      {/* 6 Summary KPI Cards */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Total Alerts
          </div>
          <div className="mt-1 font-mono-num text-lg font-bold text-white">
            {summary.total_alerts}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Open Trades
          </div>
          <div className="mt-1 font-mono-num text-lg font-bold text-sky-300">
            {summary.open_alerts}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Closed (W / L)
          </div>
          <div className="mt-1 font-mono-num text-lg font-bold text-slate-100">
            {summary.wins}W / {summary.losses}L
          </div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Win Rate
          </div>
          <div className="mt-1 font-mono-num text-lg font-bold text-slate-100">
            {summary.win_rate_pct.toFixed(1)}%
          </div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Net P&amp;L ($/sh)
          </div>
          <div
            className={`mt-1 font-mono-num text-lg font-bold ${
              summary.net_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
            }`}
          >
            {summary.net_pnl >= 0 ? "+" : "-"}${Math.abs(summary.net_pnl).toFixed(2)}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Net P&amp;L ($/ct)
          </div>
          <div
            className={`mt-1 font-mono-num text-lg font-bold ${
              summary.net_pnl_contract >= 0 ? "text-emerald-400" : "text-rose-400"
            }`}
          >
            {summary.net_pnl_contract >= 0 ? "+" : "-"}$
            {Math.abs(summary.net_pnl_contract).toFixed(0)}
          </div>
        </div>
      </div>

      {/* Exact 12-Column Alert Blotter */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-2.5">
          <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
            Live Alerts Archive ({activeTicker} · {activeDate})
          </h2>
          <span className="font-mono-num text-[11px] text-slate-400">
            {alerts.length} alert{alerts.length === 1 ? "" : "s"}
          </span>
        </div>

        <div className="overflow-x-auto">
          {alerts.length === 0 ? (
            <div className="flex h-48 flex-col items-center justify-center gap-1.5 px-4 text-center text-xs text-slate-400">
              <div className="font-semibold text-slate-200">
                {isLoading
                  ? `Loading archived live alerts from SQLite for ${tickerInput.trim().toUpperCase() || "SPX"} on ${selectedDate}...`
                  : hasRun
                    ? `No stored Live Alerts found in SQLite for ${activeTicker} on ${activeDate}.`
                    : `Click Run History to load stored live alerts from SQLite for ${tickerInput.trim().toUpperCase() || "SPX"} on ${selectedDate}.`}
              </div>
              <p className="max-w-lg text-slate-500">
                Every live alert triggered during active sessions is archived daily in SQLite with entry, exit, spot prices, and P&amp;L.
              </p>
            </div>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="bg-[#080d15] text-[10px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="px-4 py-2.5">Date</th>
                  <th className="px-4 py-2.5">Ticker</th>
                  <th className="px-4 py-2.5">Sub Regime</th>
                  <th className="px-4 py-2.5">Macro Regime</th>
                  <th className="px-4 py-2.5">Ticker Price at Alert</th>
                  <th className="px-4 py-2.5">Entry Price</th>
                  <th className="px-4 py-2.5">Entry Time</th>
                  <th className="px-4 py-2.5">Exit Price</th>
                  <th className="px-4 py-2.5">Exit Time</th>
                  <th className="px-4 py-2.5">Ticker Price at Exit</th>
                  <th className="px-4 py-2.5">Time Held</th>
                  <th className="px-4 py-2.5 text-right">Profit / Loss</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono-num">
                {alerts.map((row) => {
                  const isOpen = row.status === "OPEN" || row.exit_price === null;
                  const isIc = row.strategy === "IRON_CONDOR";
                  const isCall = row.strategy === "LONG_CALL";
                  const macroBadge = formatMacroRegimeBadge(row.macro_regime);
                  const subCls = formatSubRegimeBadge(row.sub_regime);
                  const exitBadge = formatExitBadge(row.exit_reason);
                  const pnlVal = row.profit_loss ?? 0;
                  const pnlPctVal = row.profit_loss_pct ?? 0;
                  const pnlCtVal = row.profit_loss_contract ?? 0;
                  const isWin = pnlVal >= 0;

                  return (
                    <tr key={row.id} className="transition-colors duration-300 hover:bg-slate-800/25">
                      {/* 1. Date */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        <div className="font-semibold text-slate-100">
                          {formatCstFullDateTime(row.triggered_at)}
                        </div>
                        {isOpen ? (
                          <div className="mt-0.5 inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/15 px-1.5 py-0.2 text-[9px] font-bold uppercase text-sky-300">
                            <span className="h-1.5 w-1.5 rounded-full bg-sky-400 animate-pulse" />
                            OPEN
                          </div>
                        ) : (
                          row.closed_at && (
                            <div className="mt-0.5 text-[10px] text-slate-500">
                              Exit {formatCstClock(row.closed_at, true)}
                            </div>
                          )
                        )}
                      </td>

                      {/* 2. Ticker */}
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-bold text-white">{row.ticker}</span>
                          <span
                            className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${
                              isIc
                                ? "border-indigo-500/40 bg-indigo-500/15 text-indigo-300"
                                : isCall
                                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                                  : "border-rose-500/40 bg-rose-500/15 text-rose-300"
                            }`}
                          >
                            {isIc
                              ? `IRON CONDOR · ${row.contract.replace(/^[A-Z]+\s+/, "")}`
                              : `${isCall ? "LONG CALL" : "LONG PUT"} · ${row.strike} ${isCall ? "C" : "P"}`}
                          </span>
                        </div>
                        {row.signal_reasons.length > 0 && (
                          <div className="mt-0.5 text-[10px] text-slate-400">
                            {row.signal_reasons.join(" · ")}
                          </div>
                        )}
                      </td>

                      {/* 3. Sub Regime */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        <span
                          className={`inline-block rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase ${subCls}`}
                        >
                          {row.sub_regime}
                        </span>
                      </td>

                      {/* 4. Macro Regime */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        <span
                          className={`inline-block rounded border px-1.5 py-0.5 text-[10px] font-bold uppercase ${macroBadge.cls}`}
                        >
                          {macroBadge.label}
                        </span>
                      </td>

                      {/* 5. Ticker Price at Alert */}
                      <td className="px-4 py-3 font-semibold text-slate-100 whitespace-nowrap">
                        ${row.ticker_price_at_alert.toLocaleString("en-US", {
                          minimumFractionDigits: 2,
                          maximumFractionDigits: 2,
                        })}
                      </td>

                      {/* 6. Entry Price */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        <div className="font-semibold text-slate-100">
                          ${row.entry_price.toFixed(2)}
                        </div>
                        <div className="text-[10px] text-slate-500">
                          {isIc
                            ? `Credit · Max Risk $${Math.max(0, row.stop_loss - row.entry_price).toFixed(2)}`
                            : row.take_profit > 0
                              ? `TP $${row.take_profit.toFixed(2)} · SL $${row.stop_loss.toFixed(2)}`
                              : `Trail +45% · SL $${row.stop_loss.toFixed(2)}`}
                        </div>
                      </td>

                      {/* 7. Entry Time */}
                      <td className="px-4 py-3 whitespace-nowrap text-slate-200">
                        {formatCstClock(row.triggered_at, true)}
                      </td>

                      {/* 8. Exit Price */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        {isOpen ? (
                          <span className="text-slate-500">—</span>
                        ) : (
                          <div className="flex items-center gap-1.5">
                            <span className="font-semibold text-white">
                              ${(row.exit_price ?? 0).toFixed(2)}
                            </span>
                            <span
                              className={`rounded border px-1.5 py-0.2 text-[9px] font-bold uppercase ${exitBadge.cls}`}
                            >
                              {exitBadge.label}
                            </span>
                          </div>
                        )}
                      </td>

                      {/* 9. Exit Time */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        {isOpen || !row.closed_at ? (
                          <span className="text-slate-500">—</span>
                        ) : (
                          <span className="text-slate-200">
                            {formatCstClock(row.closed_at, true)}
                          </span>
                        )}
                      </td>

                      {/* 10. Ticker Price at Exit */}
                      <td className="px-4 py-3 font-semibold text-slate-100 whitespace-nowrap">
                        {isOpen || row.exit_spot === null ? (
                          <span className="font-normal text-slate-500">—</span>
                        ) : (
                          `$${row.exit_spot.toLocaleString("en-US", {
                            minimumFractionDigits: 2,
                            maximumFractionDigits: 2,
                          })}`
                        )}
                      </td>

                      {/* 11. Time Held */}
                      <td className="px-4 py-3 whitespace-nowrap">
                        <span
                          className={`font-semibold ${
                            isOpen ? "text-sky-300" : "text-slate-200"
                          }`}
                        >
                          {formatDurationHeld(row.triggered_at, isOpen ? row.triggered_at : row.closed_at)}
                        </span>
                      </td>

                      {/* 12. Profit / Loss */}
                      <td className="px-4 py-3 text-right whitespace-nowrap">
                        {isOpen || row.profit_loss === null ? (
                          <span className="text-slate-500">—</span>
                        ) : (
                          <>
                            <div
                              className={`font-bold ${isWin ? "text-emerald-400" : "text-rose-400"}`}
                            >
                              {pnlVal >= 0 ? "+" : "-"}${Math.abs(pnlVal).toFixed(2)}{" "}
                              <span className="text-[11px] font-medium">
                                ({pnlPctVal >= 0 ? "+" : ""}
                                {pnlPctVal.toFixed(1)}%)
                              </span>
                            </div>
                            <div className="text-[10px] text-slate-400">
                              {pnlCtVal >= 0 ? "+" : "-"}${Math.abs(pnlCtVal).toFixed(0)} / contract
                            </div>
                          </>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </section>
    </div>
  );
}
