import React from "react";
import { StyleSheet, Text, View } from "react-native";
import Svg, { Circle, Line, Polyline, Rect, Text as SvgText } from "react-native-svg";
import { COLORS } from "@/theme";
import type { CandleBar } from "@/types/market";

interface PriceWallChartProps {
  candles: CandleBar[];
  spot: number;
  callWall: number;
  putWall: number;
  gammaFlip: number;
  width?: number;
  height?: number;
}

export function PriceWallChart({
  candles,
  spot,
  callWall,
  putWall,
  gammaFlip,
  width = 340,
  height = 200,
}: PriceWallChartProps) {
  const recent = candles.slice(-80);
  if (recent.length === 0 && spot <= 0) {
    return (
      <View style={[styles.emptyBox, { height }]}>
        <Text style={styles.emptyText}>Waiting for live price bars...</Text>
      </View>
    );
  }

  const padTop = 14;
  const padBottom = 18;
  const padLeft = 8;
  const padRight = 56;
  const plotW = Math.max(100, width - padLeft - padRight);
  const plotH = Math.max(80, height - padTop - padBottom);

  const vals: number[] = [];
  for (const c of recent) {
    vals.push(c.high, c.low);
  }
  if (spot > 0) vals.push(spot);
  if (callWall > 0 && Math.abs(callWall - spot) < spot * 0.04) vals.push(callWall);
  if (putWall > 0 && Math.abs(putWall - spot) < spot * 0.04) vals.push(putWall);
  if (gammaFlip > 0 && Math.abs(gammaFlip - spot) < spot * 0.04) vals.push(gammaFlip);

  const rawMin = Math.min(...vals);
  const rawMax = Math.max(...vals);
  const spread = Math.max(rawMax - rawMin, 2);
  const minVal = rawMin - spread * 0.1;
  const maxVal = rawMax + spread * 0.1;

  const yFor = (price: number) =>
    padTop + ((maxVal - price) / (maxVal - minVal)) * plotH;

  const xFor = (idx: number) =>
    recent.length <= 1
      ? padLeft + plotW / 2
      : padLeft + (idx / (recent.length - 1)) * plotW;

  const polyPoints = recent.map((c, idx) => `${xFor(idx).toFixed(1)},${yFor(c.close).toFixed(1)}`).join(" ");
  const lastPrice = recent.length > 0 ? recent[recent.length - 1].close : spot;
  const firstPrice = recent.length > 0 ? recent[0].open : spot;
  const lineColor = lastPrice >= firstPrice ? COLORS.emerald : COLORS.rose;

  const levelLines = [
    { label: "CW", price: callWall, color: COLORS.emerald },
    { label: "GF", price: gammaFlip, color: COLORS.amber },
    { label: "PW", price: putWall, color: COLORS.rose },
  ].filter((lv) => lv.price >= minVal && lv.price <= maxVal);

  return (
    <View style={styles.container}>
      <Svg width="100%" height={height} viewBox={`0 0 ${width} ${height}`}>
        {/* Subtle grid */}
        {[0.25, 0.5, 0.75].map((frac) => {
          const y = padTop + plotH * frac;
          return (
            <Line
              key={frac}
              x1={padLeft}
              y1={y}
              x2={padLeft + plotW}
              y2={y}
              stroke={COLORS.border}
              strokeWidth={1}
              strokeDasharray="3,4"
            />
          );
        })}

        {/* Dealer level lines */}
        {levelLines.map((lv) => {
          const y = yFor(lv.price);
          return (
            <React.Fragment key={lv.label}>
              <Line
                x1={padLeft}
                y1={y}
                x2={padLeft + plotW}
                y2={y}
                stroke={lv.color}
                strokeWidth={1.2}
                strokeDasharray="5,3"
                opacity={0.85}
              />
              <SvgText
                x={padLeft + plotW + 4}
                y={y + 3}
                fill={lv.color}
                fontSize={9}
                fontWeight="700"
              >
                {`${lv.label} ${lv.price.toFixed(0)}`}
              </SvgText>
            </React.Fragment>
          );
        })}

        {/* Compact candlesticks if <= 60 bars, else crisp line */}
        {recent.length <= 60
          ? recent.map((c, idx) => {
              const x = xFor(idx);
              const barW = Math.max(2, Math.min(5, plotW / Math.max(recent.length, 10) - 1.5));
              const isUp = c.close >= c.open;
              const col = isUp ? COLORS.emerald : COLORS.rose;
              const topY = yFor(Math.max(c.open, c.close));
              const botY = yFor(Math.min(c.open, c.close));
              return (
                <React.Fragment key={c.time}>
                  <Line
                    x1={x}
                    y1={yFor(c.high)}
                    x2={x}
                    y2={yFor(c.low)}
                    stroke={col}
                    strokeWidth={1}
                  />
                  <Rect
                    x={x - barW / 2}
                    y={topY}
                    width={barW}
                    height={Math.max(1.5, botY - topY)}
                    fill={col}
                    rx={0.5}
                  />
                </React.Fragment>
              );
            })
          : (
            <Polyline
              points={polyPoints}
              fill="none"
              stroke={lineColor}
              strokeWidth={2}
            />
          )}

        {/* Live spot marker */}
        {spot > 0 && recent.length > 0 && (
          <Circle
            cx={xFor(recent.length - 1)}
            cy={yFor(lastPrice)}
            r={3.5}
            fill={COLORS.sky}
            stroke={COLORS.bg}
            strokeWidth={1.5}
          />
        )}
      </Svg>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    width: "100%",
    overflow: "hidden",
  },
  emptyBox: {
    alignItems: "center",
    justifyContent: "center",
    borderRadius: 8,
    backgroundColor: COLORS.bg,
  },
  emptyText: {
    color: COLORS.textMuted,
    fontSize: 12,
  },
});
