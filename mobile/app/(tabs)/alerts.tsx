import React, { useMemo, useState } from "react";
import {
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { formatPnl } from "@/api/client";
import { useAppContext } from "@/context/AppContext";
import { COLORS } from "@/theme";
import {
  FIVE_K_STRATEGY_IDS,
  isLongStranglePrimary1030Alert,
  isVerticalV1Alert,
  THREE_K_STRATEGY_IDS,
} from "@/types/market";

type AlertFilter = "ALL" | "3K" | "5K";

export default function LiveAlertsScreen() {
  const { consolidated, refreshNow } = useAppContext();
  const [filter, setFilter] = useState<AlertFilter>("ALL");
  const [refreshing, setRefreshing] = useState(false);

  const onRefresh = async () => {
    setRefreshing(true);
    await refreshNow();
    setRefreshing(false);
  };

  const alerts = useMemo(() => {
    const all = consolidated?.alerts ?? [];
    if (filter === "3K") {
      return all.filter(
        (a) =>
          THREE_K_STRATEGY_IDS.has(a.strategy_id) &&
          !isVerticalV1Alert(a) &&
          !isLongStranglePrimary1030Alert(a)
      );
    }
    if (filter === "5K") {
      return all.filter((a) => FIVE_K_STRATEGY_IDS.has(a.strategy_id) && !isVerticalV1Alert(a));
    }
    return all;
  }, [consolidated, filter]);

  return (
    <ScrollView
      style={styles.screen}
      contentContainerStyle={styles.content}
      refreshControl={
        <RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={COLORS.emerald} />
      }
    >
      {/* Filter Pills */}
      <View style={styles.filterRow}>
        {(
          [
            { key: "ALL", label: "All Desks" },
            { key: "3K", label: "3K Challenge" },
            { key: "5K", label: "5K Challenge" },
          ] as const
        ).map((item) => (
          <Pressable
            key={item.key}
            onPress={() => setFilter(item.key)}
            style={[styles.pill, filter === item.key && styles.pillActive]}
          >
            <Text style={[styles.pillText, filter === item.key && styles.pillTextActive]}>
              {item.label}
            </Text>
          </Pressable>
        ))}
      </View>

      {/* Summary Strip */}
      <View style={styles.summaryRow}>
        <View style={styles.summaryBox}>
          <Text style={styles.summaryLabel}>FIRED</Text>
          <Text style={styles.summaryVal}>{alerts.length}</Text>
        </View>
        <View style={styles.summaryBox}>
          <Text style={styles.summaryLabel}>ACTIVE</Text>
          <Text style={[styles.summaryVal, { color: COLORS.emerald }]}>
            {alerts.filter((a) => a.status === "OPEN" || a.status === "ACTIVE").length}
          </Text>
        </View>
        <View style={styles.summaryBox}>
          <Text style={styles.summaryLabel}>SESSION</Text>
          <Text style={styles.summaryDate}>{consolidated?.session_date ?? "—"}</Text>
        </View>
      </View>

      {/* Alert Feed */}
      {alerts.length === 0 ? (
        <View style={styles.emptyCard}>
          <Text style={styles.emptyTitle}>No Alerts Yet</Text>
          <Text style={styles.emptySub}>
            Live signals matching this filter will appear here in real time and trigger Expo Push Notifications on your phone.
          </Text>
        </View>
      ) : (
        alerts.map((al) => (
          <View key={al.uid} style={styles.card}>
            <View style={styles.cardTop}>
              <Text style={styles.stratTag}>{al.strategy_label}</Text>
              <Text style={styles.timeTag}>{al.triggered_time_cst} CST</Text>
            </View>
            <Text style={styles.headline}>{al.headline}</Text>
            <View style={styles.metaRow}>
              <Text style={styles.metaText}>
                {al.ticker} · {al.order_side} · {al.entry_price_label}
              </Text>
              <Text
                style={[
                  styles.pnl,
                  {
                    color:
                      al.live_pnl === null
                        ? COLORS.textMuted
                        : al.live_pnl >= 0
                        ? COLORS.emerald
                        : COLORS.rose,
                  },
                ]}
              >
                {formatPnl(al.live_pnl)}
              </Text>
            </View>
            <Text style={styles.statusDetail}>{al.status} · {al.status_detail}</Text>
          </View>
        ))
      )}
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: COLORS.bg },
  content: { padding: 12, gap: 12, paddingBottom: 28 },
  filterRow: { flexDirection: "row", gap: 8 },
  pill: {
    flex: 1,
    paddingVertical: 8,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: COLORS.border,
    backgroundColor: COLORS.surface,
    alignItems: "center",
  },
  pillActive: { borderColor: COLORS.emeraldBorder, backgroundColor: COLORS.emeraldBg },
  pillText: { color: COLORS.textMuted, fontSize: 12, fontWeight: "700" },
  pillTextActive: { color: COLORS.emerald },
  summaryRow: { flexDirection: "row", gap: 8 },
  summaryBox: {
    flex: 1,
    backgroundColor: COLORS.surface,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: COLORS.border,
    padding: 10,
    alignItems: "center",
  },
  summaryLabel: { color: COLORS.textMuted, fontSize: 10, fontWeight: "700" },
  summaryVal: { color: COLORS.text, fontSize: 18, fontWeight: "800", fontFamily: "monospace" },
  summaryDate: { color: COLORS.sky, fontSize: 12, fontWeight: "700", fontFamily: "monospace", marginTop: 4 },
  emptyCard: {
    backgroundColor: COLORS.surface,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: COLORS.border,
    padding: 20,
    alignItems: "center",
    gap: 6,
  },
  emptyTitle: { color: COLORS.text, fontSize: 15, fontWeight: "700" },
  emptySub: { color: COLORS.textMuted, fontSize: 12, textAlign: "center", lineHeight: 18 },
  card: {
    backgroundColor: COLORS.surface,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: COLORS.border,
    padding: 14,
    gap: 6,
  },
  cardTop: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  stratTag: { color: COLORS.sky, fontSize: 12, fontWeight: "700" },
  timeTag: { color: COLORS.textMuted, fontSize: 11, fontFamily: "monospace" },
  headline: { color: COLORS.emerald, fontSize: 14, fontWeight: "800", fontFamily: "monospace" },
  metaRow: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  metaText: { color: COLORS.textSecondary, fontSize: 12 },
  pnl: { fontSize: 13, fontWeight: "800", fontFamily: "monospace" },
  statusDetail: { color: COLORS.textMuted, fontSize: 11 },
});
