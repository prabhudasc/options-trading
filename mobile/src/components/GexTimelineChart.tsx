import React from "react";
import { StyleSheet, Text, View } from "react-native";
import Svg, { Line, Polyline, Text as SvgText } from "react-native-svg";
import { formatDollarGex } from "@/api/client";
import { COLORS } from "@/theme";
import type { GexHistoryPoint } from "@/types/market";

interface GexTimelineChartProps {
  points: GexHistoryPoint[];
  width?: number;
  height?: number;
}

export function GexTimelineChart({
  points,
  width = 340,
  height = 150,
}: GexTimelineChartProps) {
  if (!points || points.length < 2) {
    return (
      <View style={[styles.emptyBox, { height }]}>
        <Text style={styles.emptyText}>Intraday GEX timeline will populate as ticks arrive.</Text>
      </View>
    );
  }

  const padTop = 16;
  const padBottom = 18;
  const padLeft = 8;
  const padRight = 58;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  const vals = points.map((p) => p.net_gex);
  const minVal = Math.min(...vals, 0);
  const maxVal = Math.max(...vals, 0);
  const span = Math.max(maxVal - minVal, 1);

  const yFor = (v: number) => padTop + ((maxVal - v) / span) * plotH;
  const xFor = (idx: number) => padLeft + (idx / (points.length - 1)) * plotW;

  const poly = points
    .map((p, idx) => `${xFor(idx).toFixed(1)},${yFor(p.net_gex).toFixed(1)}`)
    .join(" ");
  const lastVal = points[points.length - 1].net_gex;
  const strokeColor = lastVal >= 0 ? COLORS.emerald : COLORS.rose;
  const zeroY = yFor(0);

  return (
    <View style={styles.container}>
      <Svg width="100%" height={height} viewBox={`0 0 ${width} ${height}`}>
        <Line
          x1={padLeft}
          y1={zeroY}
          x2={padLeft + plotW}
          y2={zeroY}
          stroke={COLORS.borderLight}
          strokeWidth={1}
          strokeDasharray="4,3"
        />
        <SvgText x={padLeft + plotW + 4} y={padTop + 4} fill={COLORS.textMuted} fontSize={9}>
          {formatDollarGex(maxVal)}
        </SvgText>
        <SvgText x={padLeft + plotW + 4} y={zeroY + 3} fill={COLORS.textMuted} fontSize={9}>
          $0
        </SvgText>
        <SvgText x={padLeft + plotW + 4} y={padTop + plotH} fill={COLORS.textMuted} fontSize={9}>
          {formatDollarGex(minVal)}
        </SvgText>
        <Polyline points={poly} fill="none" stroke={strokeColor} strokeWidth={2} />
      </Svg>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    width: "100%",
  },
  emptyBox: {
    alignItems: "center",
    justifyContent: "center",
    borderRadius: 8,
    backgroundColor: COLORS.bg,
    paddingHorizontal: 16,
  },
  emptyText: {
    color: COLORS.textMuted,
    fontSize: 12,
    textAlign: "center",
  },
});
