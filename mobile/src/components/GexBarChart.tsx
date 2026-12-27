import React from "react";
import { StyleSheet, Text, View } from "react-native";
import Svg, { Line, Rect, Text as SvgText } from "react-native-svg";
import { COLORS } from "@/theme";
import type { GexProfilePoint } from "@/types/market";

interface GexBarChartProps {
  profile: GexProfilePoint[];
  spot: number;
  maxBars?: number;
  width?: number;
}

export function GexBarChart({
  profile,
  spot,
  maxBars = 14,
  width = 340,
}: GexBarChartProps) {
  if (!profile || profile.length === 0) {
    return (
      <View style={styles.emptyBox}>
        <Text style={styles.emptyText}>No GEX strike profile loaded yet.</Text>
      </View>
    );
  }

  // Center around spot strike
  const sorted = [...profile].sort((a, b) => a.strike - b.strike);
  let nearestIdx = 0;
  let bestDist = Infinity;
  sorted.forEach((p, idx) => {
    const d = Math.abs(p.strike - spot);
    if (d < bestDist) {
      bestDist = d;
      nearestIdx = idx;
    }
  });

  const half = Math.floor(maxBars / 2);
  let start = Math.max(0, nearestIdx - half);
  let end = Math.min(sorted.length, start + maxBars);
  start = Math.max(0, end - maxBars);
  // Display highest strike at top
  const visible = sorted.slice(start, end).reverse();

  const maxAbs = Math.max(...visible.map((p) => Math.abs(p.net_gex)), 1);
  const rowH = 18;
  const height = visible.length * rowH + 12;
  const labelW = 52;
  const chartW = width - labelW - 12;
  const zeroX = labelW + chartW / 2;

  return (
    <View style={styles.container}>
      <Svg width="100%" height={height} viewBox={`0 0 ${width} ${height}`}>
        <Line
          x1={zeroX}
          y1={4}
          x2={zeroX}
          y2={height - 4}
          stroke={COLORS.borderLight}
          strokeWidth={1}
        />
        {visible.map((pt, idx) => {
          const y = 6 + idx * rowH;
          const isSpot = Math.abs(pt.strike - spot) === bestDist;
          const barLen = (Math.abs(pt.net_gex) / maxAbs) * (chartW / 2 - 4);
          const isPos = pt.net_gex >= 0;
          const barX = isPos ? zeroX : zeroX - barLen;
          const fill = isPos ? COLORS.emerald : COLORS.rose;

          return (
            <React.Fragment key={pt.strike}>
              {isSpot && (
                <Rect
                  x={2}
                  y={y - 1}
                  width={width - 4}
                  height={rowH - 2}
                  fill={COLORS.skyBg}
                  rx={3}
                />
              )}
              <SvgText
                x={6}
                y={y + 11}
                fill={isSpot ? COLORS.sky : COLORS.textSecondary}
                fontSize={10}
                fontWeight={isSpot ? "700" : "500"}
              >
                {pt.strike.toFixed(0)}
              </SvgText>
              <Rect
                x={barX}
                y={y + 3}
                width={Math.max(2, barLen)}
                height={rowH - 8}
                fill={fill}
                rx={2}
                opacity={0.9}
              />
            </React.Fragment>
          );
        })}
      </Svg>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    width: "100%",
  },
  emptyBox: {
    height: 110,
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
