import React from "react";
import {
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { formatDollarGex, formatPnl } from "@/api/client";
import { GexBarChart } from "@/components/GexBarChart";
import { PriceWallChart } from "@/components/PriceWallChart";
import { useAppContext } from "@/context/AppContext";
import { COLORS } from "@/theme";

export default function LiveTerminalScreen() {
  const {
    ticker,
    setTicker,
    interval,
    setInterval,
    marketState,
    candles,
    positions,
    status,
    lastError,
    refreshNow,
  } = useAppContext();

  const [refreshing, setRefreshing] = React.useState(false);
  const onRefresh = async () => {
    setRefreshing(true);
    await refreshNow();
    setRefreshing(false);
  };

  const spot = marketState?.spot ?? 0;
  const gex = marketState?.gex;
  const ticket = marketState?.active_ticket;
  const openPositions = positions.filter((p) => p.status === "OPEN");

  return (
    <ScrollView
      style={styles.screen}
      contentContainerStyle={styles.content}
      refreshControl={
        <RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={COLORS.emerald} />
      }
    >
      {/* Top Controls Row */}
      <View style={styles.topBar}>
        <View style={styles.pillGroup}>
          {(["SPX", "SPY"] as const).map((t) => (
            <Pressable
              key={t}
              onPress={() => setTicker(t)}
              style={[styles.pill, ticker === t && styles.pillActive]}
            >
              <Text style={[styles.pillText, ticker === t && styles.pillTextActive]}>{t}</Text>
            </Pressable>
          ))}
        </View>

        <View style={styles.pillGroup}>
          {(["1m", "5m"] as const).map((iv) => (
            <Pressable
              key={iv}
              onPress={() => setInterval(iv)}
              style={[styles.pill, interval === iv && styles.pillActive]}
            >
              <Text style={[styles.pillText, interval === iv && styles.pillTextActive]}>{iv}</Text>
            </Pressable>
          ))}
        </View>

        <View
          style={[
            styles.statusDotPill,
            status === "connected" ? styles.statusOk : styles.statusWarn,
          ]}
        >
          <Text
            style={[
              styles.statusText,
              { color: status === "connected" ? COLORS.emerald : COLORS.amber },
            ]}
          >
            {status === "connected" ? "LIVE" : status.toUpperCase()}
          </Text>
        </View>
      </View>

      {lastError ? (
        <View style={styles.errorBanner}>
          <Text style={styles.errorText}>Backend unreachable: {lastError}</Text>
          <Text style={styles.errorSub}>Set your PC LAN IP in the Settings tab.</Text>
        </View>
      ) : null}

      {/* Spot & Regime Header Card */}
      <View style={styles.card}>
        <View style={styles.spotRow}>
          <View>
            <Text style={styles.label}>{ticker} SPOT</Text>
            <Text style={styles.spotValue}>{spot > 0 ? spot.toFixed(2) : "—"}</Text>
          </View>
          <View style={styles.regimeCol}>
            <View
              style={[
                styles.regimeBadge,
                marketState?.regime === "MEAN_REVERSION"
                  ? styles.regimeCalm
                  : styles.regimeTrend,
              ]}
            >
              <Text
                style={[
                  styles.regimeText,
                  {
                    color:
                      marketState?.regime === "MEAN_REVERSION"
                        ? COLORS.emerald
                        : COLORS.amber,
                  },
                ]}
              >
                {marketState?.regime?.replace("_", " ") ?? "WAITING"}
              </Text>
            </View>
            <Text style={styles.subMeta}>
              VIX {marketState ? marketState.vix.toFixed(2) : "—"} · VIX1D{" "}
              {marketState ? marketState.vix1d.toFixed(2) : "—"}
            </Text>
          </View>
        </View>

        {/* Key Dealer Levels Strip */}
        <View style={styles.levelsRow}>
          <View style={styles.levelItem}>
            <Text style={styles.levelLabel}>CALL WALL</Text>
            <Text style={[styles.levelVal, { color: COLORS.emerald }]}>
              {gex ? gex.call_wall.toFixed(0) : "—"}
            </Text>
          </View>
          <View style={styles.levelItem}>
            <Text style={styles.levelLabel}>GAMMA FLIP</Text>
            <Text style={[styles.levelVal, { color: COLORS.amber }]}>
              {gex ? gex.gamma_flip.toFixed(0) : "—"}
            </Text>
          </View>
          <View style={styles.levelItem}>
            <Text style={styles.levelLabel}>PUT WALL</Text>
            <Text style={[styles.levelVal, { color: COLORS.rose }]}>
              {gex ? gex.put_wall.toFixed(0) : "—"}
            </Text>
          </View>
          <View style={styles.levelItem}>
            <Text style={styles.levelLabel}>NET GEX</Text>
            <Text
              style={[
                styles.levelVal,
                { color: (gex?.net_gex ?? 0) >= 0 ? COLORS.emerald : COLORS.rose },
              ]}
            >
              {gex ? formatDollarGex(gex.net_gex) : "—"}
            </Text>
          </View>
        </View>
      </View>

      {/* Price + Dealer Walls Chart */}
      <View style={styles.card}>
        <Text style={styles.sectionTitle}>
          Intraday Price & Dealer Walls ({interval})
        </Text>
        <PriceWallChart
          candles={candles}
          spot={spot}
          callWall={gex?.call_wall ?? 0}
          putWall={gex?.put_wall ?? 0}
          gammaFlip={gex?.gamma_flip ?? 0}
        />
      </View>

      {/* Compact GEX Profile */}
      <View style={styles.card}>
        <Text style={styles.sectionTitle}>Dealer GEX Profile (Near Spot)</Text>
        <GexBarChart profile={gex?.profile ?? []} spot={spot} maxBars={10} />
      </View>

      {/* Active Trade Ticket */}
      <View style={styles.card}>
        <Text style={styles.sectionTitle}>Active Trade Ticket</Text>
        {ticket ? (
          <View style={styles.ticketBody}>
            <View style={styles.ticketRow}>
              <Text style={styles.ticketStrategy}>{ticket.strategy.replace(/_/g, " ")}</Text>
              <Text
                style={[
                  styles.ticketStatus,
                  {
                    color:
                      ticket.status === "ACTIONABLE"
                        ? COLORS.emerald
                        : ticket.status === "BLOCKED"
                        ? COLORS.rose
                        : COLORS.amber,
                  },
                ]}
              >
                {ticket.status}
              </Text>
            </View>
            <Text style={styles.ticketMono}>
              Short {ticket.short_strike} / Long {ticket.long_strike} · Exp {ticket.expiration}
            </Text>
            <Text style={styles.ticketMeta}>
              Credit ${ticket.credit.toFixed(2)} · Max Risk ${ticket.max_risk.toFixed(2)} · TP $
              {ticket.take_profit.toFixed(2)}
            </Text>
          </View>
        ) : (
          <Text style={styles.muted}>No active trade ticket right now.</Text>
        )}
      </View>

      {/* Open Positions */}
      <View style={styles.card}>
        <Text style={styles.sectionTitle}>Open Positions ({openPositions.length})</Text>
        {openPositions.length === 0 ? (
          <Text style={styles.muted}>No open tracked positions.</Text>
        ) : (
          openPositions.map((pos) => (
            <View key={pos.id} style={styles.posRow}>
              <View style={{ flex: 1 }}>
                <Text style={styles.posTitle}>
                  {pos.ticker} {pos.strategy.replace(/_/g, " ")}
                </Text>
                <Text style={styles.posSub}>
                  {pos.short_strike}/{pos.long_strike} · Entry ${pos.entry_credit.toFixed(2)}
                </Text>
              </View>
              <Text
                style={[
                  styles.posPnl,
                  { color: pos.unrealized_pnl >= 0 ? COLORS.emerald : COLORS.rose },
                ]}
              >
                {formatPnl(pos.unrealized_pnl)}
              </Text>
            </View>
          ))
        )}
      </View>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: COLORS.bg },
  content: { padding: 12, gap: 12, paddingBottom: 28 },
  topBar: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", gap: 8 },
  pillGroup: { flexDirection: "row", gap: 6 },
  pill: {
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: COLORS.border,
    backgroundColor: COLORS.surface,
  },
  pillActive: { borderColor: COLORS.emeraldBorder, backgroundColor: COLORS.emeraldBg },
  pillText: { color: COLORS.textMuted, fontSize: 12, fontWeight: "700" },
  pillTextActive: { color: COLORS.emerald },
  statusDotPill: { paddingHorizontal: 10, paddingVertical: 5, borderRadius: 99, borderWidth: 1 },
  statusOk: { borderColor: COLORS.emeraldBorder, backgroundColor: COLORS.emeraldBg },
  statusWarn: { borderColor: COLORS.amberBorder, backgroundColor: COLORS.amberBg },
  statusText: { fontSize: 10, fontWeight: "800", letterSpacing: 0.6 },
  errorBanner: {
    backgroundColor: COLORS.roseBg,
    borderColor: COLORS.roseBorder,
    borderWidth: 1,
    borderRadius: 10,
    padding: 12,
    gap: 2,
  },
  errorText: { color: COLORS.rose, fontSize: 12, fontWeight: "700" },
  errorSub: { color: COLORS.textSecondary, fontSize: 11 },
  card: {
    backgroundColor: COLORS.surface,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: COLORS.border,
    padding: 14,
    gap: 10,
  },
  spotRow: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  label: { color: COLORS.textMuted, fontSize: 11, fontWeight: "700", letterSpacing: 0.6 },
  spotValue: { color: COLORS.text, fontSize: 28, fontWeight: "800", fontFamily: "monospace" },
  regimeCol: { alignItems: "flex-end", gap: 6 },
  regimeBadge: { paddingHorizontal: 10, paddingVertical: 4, borderRadius: 6, borderWidth: 1 },
  regimeCalm: { borderColor: COLORS.emeraldBorder, backgroundColor: COLORS.emeraldBg },
  regimeTrend: { borderColor: COLORS.amberBorder, backgroundColor: COLORS.amberBg },
  regimeText: { fontSize: 11, fontWeight: "800" },
  subMeta: { color: COLORS.textSecondary, fontSize: 11, fontFamily: "monospace" },
  levelsRow: {
    flexDirection: "row",
    justifyContent: "space-between",
    paddingTop: 10,
    borderTopWidth: 1,
    borderTopColor: COLORS.border,
  },
  levelItem: { alignItems: "center", flex: 1 },
  levelLabel: { color: COLORS.textMuted, fontSize: 9, fontWeight: "700" },
  levelVal: { fontSize: 13, fontWeight: "800", fontFamily: "monospace", marginTop: 2 },
  sectionTitle: { color: COLORS.text, fontSize: 14, fontWeight: "700" },
  ticketBody: { gap: 4 },
  ticketRow: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  ticketStrategy: { color: COLORS.text, fontSize: 14, fontWeight: "700" },
  ticketStatus: { fontSize: 11, fontWeight: "800" },
  ticketMono: { color: COLORS.sky, fontSize: 12, fontFamily: "monospace" },
  ticketMeta: { color: COLORS.textSecondary, fontSize: 12 },
  muted: { color: COLORS.textMuted, fontSize: 12 },
  posRow: {
    flexDirection: "row",
    alignItems: "center",
    paddingVertical: 8,
    borderTopWidth: 1,
    borderTopColor: COLORS.border,
  },
  posTitle: { color: COLORS.text, fontSize: 13, fontWeight: "700" },
  posSub: { color: COLORS.textSecondary, fontSize: 11, fontFamily: "monospace" },
  posPnl: { fontSize: 14, fontWeight: "800", fontFamily: "monospace" },
});
