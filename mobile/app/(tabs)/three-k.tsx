import React, { useEffect, useRef, useState } from "react";
import {
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import * as Clipboard from "expo-clipboard";
import { BookOpen, Check, Copy } from "lucide-react-native";
import { formatPnl } from "@/api/client";
import { CheatSheetModal } from "@/components/CheatSheetModal";
import { useAppContext } from "@/context/AppContext";
import { COLORS } from "@/theme";
import {
  isLongStranglePrimary1030Alert,
  isVerticalV1Alert,
  THREE_K_STRATEGY_IDS,
  type ConsolidatedDeskState,
} from "@/types/market";

function deskColor(state: ConsolidatedDeskState): string {
  switch (state) {
    case "FIRED":
    case "ACTIONABLE":
      return COLORS.emerald;
    case "PRE_ARMED":
      return COLORS.amber;
    case "WAIT":
      return COLORS.sky;
    case "STAND_DOWN":
      return COLORS.rose;
    default:
      return COLORS.textMuted;
  }
}

export default function ThreeKChallengeScreen() {
  const { consolidated, refreshNow } = useAppContext();
  const [refreshing, setRefreshing] = useState(false);
  const [cheatOpen, setCheatOpen] = useState(false);
  const [copiedUid, setCopiedUid] = useState<string | null>(null);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    };
  }, []);

  const onRefresh = async () => {
    setRefreshing(true);
    await refreshNow();
    setRefreshing(false);
  };

  const desks = (consolidated?.desks ?? []).filter((d) =>
    THREE_K_STRATEGY_IDS.has(d.strategy_id)
  );
  const alerts = (consolidated?.alerts ?? []).filter(
    (a) =>
      THREE_K_STRATEGY_IDS.has(a.strategy_id) &&
      !isVerticalV1Alert(a) &&
      !isLongStranglePrimary1030Alert(a)
  );

  const copyText = async (uid: string, text: string) => {
    try {
      await Clipboard.setStringAsync(text);
      setCopiedUid(uid);
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
      copyTimerRef.current = setTimeout(
        () => setCopiedUid((prev) => (prev === uid ? null : prev)),
        1800
      );
    } catch {
      // Ignore clipboard permission failure
    }
  };

  return (
    <ScrollView
      style={styles.screen}
      contentContainerStyle={styles.content}
      refreshControl={
        <RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={COLORS.emerald} />
      }
    >
      {/* Header Banner + Cheat Sheet Button */}
      <View style={styles.banner}>
        <View style={{ flex: 1 }}>
          <Text style={styles.bannerTitle}>3K Challenge · Rank #1–#6 Live</Text>
          <Text style={styles.bannerSub}>
            {consolidated
              ? `Session ${consolidated.session_date} · ${alerts.length} signal(s) today`
              : "Connecting to live desk feed..."}
          </Text>
        </View>
        <Pressable onPress={() => setCheatOpen(true)} style={styles.cheatBtn}>
          <BookOpen size={15} color={COLORS.emerald} />
          <Text style={styles.cheatBtnText}>Cheat Sheet</Text>
        </Pressable>
      </View>

      {/* Desk Readiness Grid */}
      <View style={styles.card}>
        <Text style={styles.sectionTitle}>Desk Status (Rank #1–#6)</Text>
        {desks.length === 0 ? (
          <Text style={styles.muted}>No live 3K desk telemetry yet.</Text>
        ) : (
          desks.map((d) => {
            const col = deskColor(d.status);
            return (
              <View key={d.strategy_id} style={styles.deskRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.deskName}>{d.label}</Text>
                  <Text style={styles.deskWindow}>{d.window_label} · {d.detail}</Text>
                </View>
                <View style={[styles.statusBadge, { borderColor: col }]}>
                  <Text style={[styles.statusBadgeText, { color: col }]}>{d.status_text}</Text>
                </View>
              </View>
            );
          })
        )}
      </View>

      {/* Triggered 3K Live Signals */}
      <View style={styles.card}>
        <Text style={styles.sectionTitle}>Today&apos;s 3K Signals ({alerts.length})</Text>
        {alerts.length === 0 ? (
          <Text style={styles.muted}>
            No Rank #1–#5 alerts have fired yet today. You will get a push notification the moment one triggers.
          </Text>
        ) : (
          alerts.map((al) => (
            <View key={al.uid} style={styles.alertCard}>
              <View style={styles.alertTop}>
                <Text style={styles.alertStrat}>{al.strategy_label}</Text>
                <Text style={styles.alertTime}>{al.triggered_time_cst} CST</Text>
              </View>
              <Text style={styles.alertHeadline}>{al.headline}</Text>
              <Text style={styles.alertMeta}>
                {al.order_side} · Entry {al.entry_price_label} · Max Risk {al.max_risk_label}
              </Text>
              <Text style={styles.alertExit}>Exit: {al.exit_rule_label}</Text>

              {al.legs.length > 0 && (
                <View style={styles.legsBox}>
                  {al.legs.map((leg, idx) => (
                    <Text key={`${al.uid}-${idx}`} style={styles.legLine}>
                      {leg.action} {leg.strike}
                      {leg.option_type === "CALL" ? "C" : "P"} ({leg.role})
                    </Text>
                  ))}
                </View>
              )}

              <View style={styles.alertFooter}>
                <Text
                  style={[
                    styles.pnlText,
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
                  P&L: {formatPnl(al.live_pnl)}
                </Text>
                <Pressable
                  onPress={() => copyText(al.uid, al.headline)}
                  style={styles.copyBtn}
                >
                  {copiedUid === al.uid ? (
                    <Check size={14} color={COLORS.emerald} />
                  ) : (
                    <Copy size={14} color={COLORS.sky} />
                  )}
                  <Text style={styles.copyText}>
                    {copiedUid === al.uid ? "Copied" : "Copy Legs"}
                  </Text>
                </Pressable>
              </View>
            </View>
          ))
        )}
      </View>

      <CheatSheetModal visible={cheatOpen} onClose={() => setCheatOpen(false)} />
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: COLORS.bg },
  content: { padding: 12, gap: 12, paddingBottom: 28 },
  banner: {
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    backgroundColor: COLORS.surface,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: COLORS.emeraldBorder,
    padding: 14,
  },
  bannerTitle: { color: COLORS.text, fontSize: 15, fontWeight: "800" },
  bannerSub: { color: COLORS.textSecondary, fontSize: 11, marginTop: 2 },
  cheatBtn: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    paddingHorizontal: 10,
    paddingVertical: 8,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: COLORS.emeraldBorder,
    backgroundColor: COLORS.emeraldBg,
  },
  cheatBtnText: { color: COLORS.emerald, fontSize: 12, fontWeight: "700" },
  card: {
    backgroundColor: COLORS.surface,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: COLORS.border,
    padding: 14,
    gap: 10,
  },
  sectionTitle: { color: COLORS.text, fontSize: 14, fontWeight: "700" },
  muted: { color: COLORS.textMuted, fontSize: 12, lineHeight: 18 },
  deskRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    paddingVertical: 8,
    borderTopWidth: 1,
    borderTopColor: COLORS.border,
  },
  deskName: { color: COLORS.text, fontSize: 13, fontWeight: "700" },
  deskWindow: { color: COLORS.textMuted, fontSize: 11, marginTop: 2 },
  statusBadge: {
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 6,
    borderWidth: 1,
  },
  statusBadgeText: { fontSize: 10, fontWeight: "800" },
  alertCard: {
    backgroundColor: COLORS.bg,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: COLORS.border,
    padding: 12,
    gap: 6,
  },
  alertTop: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  alertStrat: { color: COLORS.sky, fontSize: 12, fontWeight: "700" },
  alertTime: { color: COLORS.textMuted, fontSize: 11, fontFamily: "monospace" },
  alertHeadline: {
    color: COLORS.emerald,
    fontSize: 14,
    fontWeight: "800",
    fontFamily: "monospace",
  },
  alertMeta: { color: COLORS.textSecondary, fontSize: 12 },
  alertExit: { color: COLORS.textMuted, fontSize: 11 },
  legsBox: {
    marginTop: 4,
    padding: 8,
    borderRadius: 6,
    backgroundColor: COLORS.surface,
    gap: 3,
  },
  legLine: { color: COLORS.text, fontSize: 12, fontFamily: "monospace" },
  alertFooter: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginTop: 4,
    paddingTop: 8,
    borderTopWidth: 1,
    borderTopColor: COLORS.border,
  },
  pnlText: { fontSize: 13, fontWeight: "800", fontFamily: "monospace" },
  copyBtn: {
    flexDirection: "row",
    alignItems: "center",
    gap: 5,
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 6,
    borderWidth: 1,
    borderColor: COLORS.borderLight,
    backgroundColor: COLORS.surface,
  },
  copyText: { color: COLORS.text, fontSize: 11, fontWeight: "700" },
});
