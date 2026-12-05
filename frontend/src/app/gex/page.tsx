"use client";

import { useEffect, useMemo, useState } from "react";
import { BarChart3, Flame, Gauge, Layers } from "lucide-react";
import { GexProfilePanel } from "@/components/GexProfilePanel";
import { IntradayGexTimelineChart } from "@/components/IntradayGexTimelineChart";
import { useMarketStreamContext } from "@/context/MarketStreamContext";
import { formatCstClock, getTodayCstDate } from "@/lib/timezone";
import type { GexHistoryPoint, GexHistoryResponse, GexHistorySource } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function formatDollarGex(val: number): string {
  const abs = Math.abs(val);
  const sign = val >= 0 ? "+" : "-";
  if (abs >= 1_000_000_000) return `${sign}$${(abs / 1_000_000_000).toFixed(2)}B`;
  if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(1)}M`;
  return `${sign}$${(abs / 1_000).toFixed(0)}K`;
}

export default function GexVolatilityPage() {
  const { ticker, marketState } = useMarketStreamContext();
  const gex = marketState?.gex ?? null;
  const spot = marketState?.spot ?? 0;

  const todayCst = useMemo(() => getTodayCstDate(), []);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [availableDates, setAvailableDates] = useState<string[]>([]);
  const [historySource, setHistorySource] = useState<GexHistorySource>("EMPTY");
  const [historyPoints, setHistoryPoints] = useState<GexHistoryPoint[]>([]);
  const [historyLoading, setHistoryLoading] = useState<boolean>(true);
  const [historyError, setHistoryError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setHistoryLoading(true);
    setHistoryError(null);
    const params = new URLSearchParams({ ticker });
    if (selectedDate) {
      params.set("date", selectedDate);
    }
    fetch(`${API_BASE}/api/gex/history?${params.toString()}`)
      .then(async (res) => {
        if (!res.ok) throw new Error(`Failed to load GEX history (HTTP ${res.status})`);
        return (await res.json()) as GexHistoryResponse;
      })
      .then((data) => {
        if (cancelled) return;
        setAvailableDates(data.available_dates);
        setHistorySource(data.source);
        setHistoryPoints(data.points);
        if (!selectedDate && data.date) {
          setSelectedDate(data.date);
        }
      })
      .catch((err) => {
        if (cancelled) return;
        setHistoryError(err instanceof Error ? err.message : "Failed to load GEX history.");
      })
      .finally(() => {
        if (!cancelled) setHistoryLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [ticker, selectedDate]);

  // Append live WebSocket GEX ticks onto today's timeline so the curve updates in real time
  useEffect(() => {
    if (!marketState || !marketState.gex || marketState.gex.profile.length === 0) return;
    if (marketState.ticker.toUpperCase() !== ticker.toUpperCase()) return;
    if (selectedDate && selectedDate !== todayCst) return;

    const tsEpoch = Math.floor(new Date(marketState.timestamp).getTime() / 1000);
    if (!Number.isFinite(tsEpoch) || tsEpoch <= 0) return;
    const minEpoch = Math.floor(tsEpoch / 60) * 60;

    const livePt: GexHistoryPoint = {
      time: minEpoch,
      time_cst: formatCstClock(marketState.timestamp, false),
      spot: Number(marketState.spot.toFixed(2)),
      net_gex: marketState.gex.net_gex,
      call_wall: marketState.gex.call_wall,
      put_wall: marketState.gex.put_wall,
      gamma_flip: marketState.gex.gamma_flip,
      expected_move: marketState.gex.expected_move,
      vix: marketState.vix,
      vix1d: marketState.vix1d,
      regime: marketState.regime,
    };

    setHistoryPoints((prev) => {
      if (prev.length === 0) return [livePt];
      const last = prev[prev.length - 1];
      if (minEpoch < last.time) return prev;
      if (minEpoch === last.time) {
        const next = prev.slice(0, -1);
        next.push(livePt);
        return next;
      }
      return [...prev, livePt];
    });
  }, [marketState, ticker, selectedDate, todayCst]);

  const callDist = gex ? gex.call_wall - spot : 0;
  const putDist = gex ? spot - gex.put_wall : 0;
  const flipDist = gex ? spot - gex.gamma_flip : 0;
  const emUpper = gex ? spot + gex.expected_move : 0;
  const emLower = gex ? spot - gex.expected_move : 0;
  const volSpread = marketState ? marketState.vix - marketState.vix1d : 0;

  const topPositive = gex
    ? [...gex.profile].filter((p) => p.net_gex > 0).sort((a, b) => b.net_gex - a.net_gex).slice(0, 6)
    : [];
  const topNegative = gex
    ? [...gex.profile].filter((p) => p.net_gex < 0).sort((a, b) => a.net_gex - b.net_gex).slice(0, 6)
    : [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-base font-bold tracking-wider text-white uppercase">
            {ticker} Dealer GEX &amp; Volatility Microstructure
          </h1>
          <p className="text-xs text-slate-400">
            Vectorized Polars gamma exposure profile, pin magnets, and VIX term-structure regime diagnostics
          </p>
        </div>
      </div>

      {/* Microstructure KPI Cards */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span className="uppercase tracking-wider font-semibold">Call Wall Resistance</span>
            <Layers className="h-4 w-4 text-emerald-400" />
          </div>
          <div className="font-mono-num mt-2 text-2xl font-bold text-emerald-400">
            {gex ? gex.call_wall.toFixed(1) : "--"}
          </div>
          <div className="font-mono-num mt-1 text-[11px] text-slate-400">
            {gex && spot > 0
              ? `${callDist >= 0 ? "+" : ""}${callDist.toFixed(1)} pts (${((callDist / spot) * 100).toFixed(2)}% from spot)`
              : "Awaiting tick"}
          </div>
        </div>

        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span className="uppercase tracking-wider font-semibold">Put Wall Support</span>
            <Layers className="h-4 w-4 text-rose-400" />
          </div>
          <div className="font-mono-num mt-2 text-2xl font-bold text-rose-400">
            {gex ? gex.put_wall.toFixed(1) : "--"}
          </div>
          <div className="font-mono-num mt-1 text-[11px] text-slate-400">
            {gex && spot > 0
              ? `-${putDist.toFixed(1)} pts (-${((putDist / spot) * 100).toFixed(2)}% below spot)`
              : "Awaiting tick"}
          </div>
        </div>

        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span className="uppercase tracking-wider font-semibold">Gamma Flip Pivot</span>
            <Flame className="h-4 w-4 text-amber-400" />
          </div>
          <div className="font-mono-num mt-2 text-2xl font-bold text-amber-400">
            {gex ? gex.gamma_flip.toFixed(2) : "--"}
          </div>
          <div className="font-mono-num mt-1 text-[11px] text-slate-400">
            {gex
              ? `Spot is ${flipDist >= 0 ? "+" : ""}${flipDist.toFixed(1)} pts ${
                  flipDist >= 0 ? "above" : "below"
                } flip`
              : "Awaiting tick"}
          </div>
        </div>

        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span className="uppercase tracking-wider font-semibold">Intraday Expected Move</span>
            <Gauge className="h-4 w-4 text-sky-400" />
          </div>
          <div className="font-mono-num mt-2 text-2xl font-bold text-sky-400">
            {gex ? `±${gex.expected_move.toFixed(2)}` : "--"}
          </div>
          <div className="font-mono-num mt-1 text-[11px] text-slate-400">
            {gex ? `Range ${emLower.toFixed(1)} – ${emUpper.toFixed(1)}` : "ATM Straddle Mid"}
          </div>
        </div>
      </div>

      {/* Intraday GEX Shift Timeline (Spot + CW + PW + γ Flip + Net GEX) */}
      <IntradayGexTimelineChart
        ticker={ticker}
        selectedDate={selectedDate || todayCst}
        availableDates={availableDates}
        source={historySource}
        points={historyPoints}
        loading={historyLoading}
        error={historyError}
        onSelectDate={(d) => setSelectedDate(d)}
      />

      {/* Main Content: Expanded Strike GEX Profile + Top Magnets & Vol Structure */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="lg:col-span-7">
          <GexProfilePanel marketState={marketState} expanded />
        </div>

        <div className="lg:col-span-5 flex flex-col gap-4">
          {/* Volatility Regime Card */}
          <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-3">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <BarChart3 className="h-4 w-4 text-sky-400" />
                <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
                  Volatility Term Structure &amp; Regime Gate
                </h2>
              </div>
              <span
                className={`rounded px-2 py-0.5 text-[10px] font-bold uppercase ${
                  marketState?.regime === "MEAN_REVERSION"
                    ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/40"
                    : "bg-rose-500/15 text-rose-300 border border-rose-500/40"
                }`}
              >
                {marketState?.regime ?? "LOADING"}
              </span>
            </div>

            <div className="grid grid-cols-3 gap-2.5 font-mono-num">
              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">VIX (30D)</div>
                <div className="mt-1 text-lg font-bold text-white">
                  {marketState ? marketState.vix.toFixed(2) : "--"}
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">VIX1D (1D)</div>
                <div className="mt-1 text-lg font-bold text-white">
                  {marketState ? marketState.vix1d.toFixed(2) : "--"}
                </div>
              </div>
              <div className="rounded border border-slate-800 bg-[#070b11] p-3">
                <div className="text-[10px] text-slate-500 uppercase">Spread</div>
                <div
                  className={`mt-1 text-lg font-bold ${
                    volSpread > 0 ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {marketState ? `${volSpread >= 0 ? "+" : ""}${volSpread.toFixed(2)}` : "--"}
                </div>
              </div>
            </div>

            <p className="text-xs text-slate-400 leading-relaxed">
              Credit spreads are strictly permitted only in{" "}
              <strong className="text-emerald-300">MEAN_REVERSION</strong> (positive dealer Net GEX{" "}
              <strong className="text-slate-200">&gt; 0</strong> AND{" "}
              <strong className="text-slate-200">VIX1D &lt; VIX</strong> contango).
            </p>
          </section>

          {/* Top Positive & Negative Gamma Magnets */}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 flex-1">
            <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
              <div className="border-b border-slate-800/80 px-3.5 py-2 text-[11px] font-bold tracking-wider text-emerald-300 uppercase">
                Top Positive GEX Pins
              </div>
              <div className="divide-y divide-slate-800/60 font-mono-num text-xs">
                {topPositive.length === 0 ? (
                  <div className="p-4 text-center text-slate-500">None</div>
                ) : (
                  topPositive.map((pt) => (
                    <div key={pt.strike} className="flex items-center justify-between px-3.5 py-2">
                      <span className="font-semibold text-slate-200">{pt.strike.toFixed(1)}</span>
                      <span className="text-emerald-400">{formatDollarGex(pt.net_gex)}</span>
                    </div>
                  ))
                )}
              </div>
            </section>

            <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
              <div className="border-b border-slate-800/80 px-3.5 py-2 text-[11px] font-bold tracking-wider text-rose-300 uppercase">
                Top Negative GEX Accelerants
              </div>
              <div className="divide-y divide-slate-800/60 font-mono-num text-xs">
                {topNegative.length === 0 ? (
                  <div className="p-4 text-center text-slate-500">None</div>
                ) : (
                  topNegative.map((pt) => (
                    <div key={pt.strike} className="flex items-center justify-between px-3.5 py-2">
                      <span className="font-semibold text-slate-200">{pt.strike.toFixed(1)}</span>
                      <span className="text-rose-400">{formatDollarGex(pt.net_gex)}</span>
                    </div>
                  ))
                )}
              </div>
            </section>
          </div>
        </div>
      </div>
    </div>
  );
}
