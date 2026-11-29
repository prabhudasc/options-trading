"use client";

import { GexProfilePanel } from "@/components/GexProfilePanel";
import { MainCandlestickChart } from "@/components/MainCandlestickChart";
import { TradeTicketAndAlerts } from "@/components/TradeTicketAndAlerts";
import { useMarketStreamContext } from "@/context/MarketStreamContext";

export default function LiveTerminalPage() {
  const {
    ticker,
    interval,
    setInterval,
    marketState,
    candles,
    positions,
    alerts,
    closePosition,
  } = useMarketStreamContext();

  return (
    <>
      {/* Primary Row: 1m/5m Candlesticks + Side-by-Side Horizontal GEX Profile */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="lg:col-span-8">
          <MainCandlestickChart
            ticker={ticker}
            interval={interval}
            onSelectInterval={setInterval}
            candles={candles}
            marketState={marketState}
          />
        </div>
        <div className="lg:col-span-4">
          <GexProfilePanel marketState={marketState} />
        </div>
      </div>

      {/* Bottom Row: Top Trade Ticket Card + Scrollable Alert Log & Tracked Positions */}
      <TradeTicketAndAlerts
        marketState={marketState}
        positions={positions}
        alerts={alerts}
        onClosePosition={closePosition}
      />
    </>
  );
}
