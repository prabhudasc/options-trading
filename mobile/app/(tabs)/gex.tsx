import React, { useCallback, useEffect, useRef, useState } from "react";
import { RefreshControl, ScrollView, StyleSheet, Text, View } from "react-native";
import { apiFetch, formatDollarGex } from "@/api/client";
import { GexBarChart } from "@/components/GexBarChart";
import { GexTimelineChart } from "@/components/GexTimelineChart";
import { useAppContext } from "@/context/AppContext";
import { COLORS } from "@/theme";
import type { GexHistoryPoint, GexHistoryResponse } from "@/types/market";

export default function GexVolatilityScreen() {
  const { hydrated, serverUrl, apiKey, ticker, marketState, refreshNow } = useAppContext();
  const [historyPoints, setHistoryPoints] = useState<GexHistoryPoint[]>([]);
  const [historyDate, setHistoryDate] = useState<string>("");
  const [refreshing, setRefreshing] = useState(false);
  const reqSeqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  const loadHistory = useCallback(async () => {
    if (!hydrated) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const seq = ++reqSeqRef.current;
    try {
      const resp = await apiFetch<GexHistoryResponse>(
        serverUrl,
        `/api/gex/history?ticker=${ticker}`,
        { apiKey, signal: controller.signal }
      );
      if (seq === reqSeqRef.current && !controller.signal.aborted) {
        setHistoryPoints(resp.points ?? []);
        setHistoryDate(resp.date ?? "");
      }
    } catch {
      // Handled silently on transient disconnect or abort
    }
  }, [hydrated, serverUrl, apiKey, ticker]);

  useEffect(() => {
    setHistoryPoints([]);
    setHistoryDate("");
  }, [ticker, serverUrl]);

  useEffect(() => {
    if (!hydrated) return;
    void loadHistory();
    const timer = globalThis.setInterval(() => {
      void loadHistory();
    }, 30_000);
    return () => {
      globalThis.clearInterval(timer);
      abortRef.current?.abort();
    };
  }, [hydrated, loadHistory]);

  const onRefresh = async () => {
    setRefreshing(true);
    await Promise.all([refreshNow(), loadHistory()]);
    setRefreshing(false);
  };

  const gex = marketState?.gex;
  const spot = marketState?.spot ?? 0;
  const vix = marketState?.vix ?? 0;
  const vix1d = marketState?.vix1d ?? 0;
  const ratio = vix > 0 ? vix1d / vix : 0;

  return (
    <ScrollView
      style={styles.screen}
      contentContainerStyle={styles.content}
      refreshControl={
        <RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={COLORS.emerald} />
      }
    >
      {/* KPI Grid */}
      <View style={styles.kpiGrid}>
        <View style={styles.kpiCard}>
          <Text style={styles.kpiLabel}>NET GEX ({ticker})</Text>
          <Text
            style={[
              styles.kpiVal,
              { color: (gex?.net_gex ?? 0) >= 0 ? COLORS.emerald : COLORS.rose },
            ]}
          >
            {gex ? formatDollarGex(gex.net_gex) : "—"}
          </Text>
          <Text style={styles.kpiSub}>
            {(gex?.net_gex ?? 0) >= 0 ? "Positive Gamma (Pin)" : "Negative Gamma (Trend)"}
          </Text>
        </View>

        <View style={styles.kpiCard}>
          <Text style={styles.kpiLabel}>EXPECTED MOVE</Text>
          <Text style={[styles.kpiVal, { color: COLORS.sky }]}>
            {gex ? `±${gex.expected_move.toFixed(1)} pts` : "—"}
          </Text>
          <Text style={styles.kpiSub}>
            {gex && spot > 0
              ? `${(spot - gex.expected_move).toFixed(0)} – ${(spot + gex.expected_move).toFixed(0)}`
              : "0DTE Implied Range"}
          </Text>
        </View>

        <View style={styles.kpiCard}>
          <Text style={styles.kpiLabel}>VIX / VIX1D</Text>
          <Text style={styles.kpiVal}>
            {vix > 0 ? `${vix.toFixed(2)} / ${vix1d.toFixed(2)}` : "—"}
          </Text>
          <Text
            style={[
              styles.kpiSub,
              { color: ratio >= 1.0 ? COLORS.rose : COLORS.emerald },
            ]}
          >
            Ratio {ratio > 0 ? ratio.toFixed(2) : "—"}{" "}
            {ratio >= 1.0 ? "(Backwardation)" : "(Contango)"}
          </Text>
        </View>

        <View style={styles.kpiCard}>
          <Text style={styles.kpiLabel}>WALLS & FLIP</Text>
          <Text style={styles.kpiMono}>
            CW {gex ? gex.call_wall.toFixed(0) : "—"} · PW {gex ? gex.put_wall.toFixed(0) : "—"}
          </Text>
          <Text style={[styles.kpiSub, { color: COLORS.amber }]}>
            Gamma Flip: {gex ? gex.gamma_flip.toFixed(0) : "—"}
          </Text>
        </View>
      </View>

      {/* Full GEX Strike Ladder */}
      <View style={styles.card}>
        <Text style={styles.sectionTitle}>Dealer Gamma Profile by Strike</Text>
        <Text style={styles.sectionSub}>
          Green = positive dealer gamma (dampens moves) · Red = negative gamma (accelerates moves)
        </Text>
        <GexBarChart profile={gex?.profile ?? []} spot={spot} maxBars={16} />
      </View>

      {/* Intraday Net GEX Timeline */}
      <View style={styles.card}>
        <Text style={styles.sectionTitle}>
          Intraday Net GEX Timeline {historyDate ? `(${historyDate})` : ""}
        </Text>
        <GexTimelineChart points={historyPoints} />
      </View>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: COLORS.bg },
  content: { padding: 12, gap: 12, paddingBottom: 28 },
  kpiGrid: { flexDirection: "row", flexWrap: "wrap", gap: 10 },
  kpiCard: {
    width: "48%",
    flexGrow: 1,
    backgroundColor: COLORS.surface,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: COLORS.border,
    padding: 12,
    gap: 4,
  },
  kpiLabel: { color: COLORS.textMuted, fontSize: 10, fontWeight: "700", letterSpacing: 0.6 },
  kpiVal: { color: COLORS.text, fontSize: 17, fontWeight: "800", fontFamily: "monospace" },
  kpiMono: { color: COLORS.text, fontSize: 13, fontWeight: "800", fontFamily: "monospace" },
  kpiSub: { color: COLORS.textSecondary, fontSize: 11 },
  card: {
    backgroundColor: COLORS.surface,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: COLORS.border,
    padding: 14,
    gap: 8,
  },
  sectionTitle: { color: COLORS.text, fontSize: 14, fontWeight: "700" },
  sectionSub: { color: COLORS.textMuted, fontSize: 11 },
});
