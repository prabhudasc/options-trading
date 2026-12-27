import React, { useState } from "react";
import {
  Modal,
  Pressable,
  SafeAreaView,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { BookOpen, X } from "lucide-react-native";
import { ROBINHOOD_GUIDES, THREE_K_RULES } from "@/data/threeKCheatSheet";
import { COLORS } from "@/theme";

interface CheatSheetModalProps {
  visible: boolean;
  onClose: () => void;
}

export function CheatSheetModal({ visible, onClose }: CheatSheetModalProps) {
  const [tab, setTab] = useState<"rules" | "robinhood">("rules");

  return (
    <Modal visible={visible} animationType="slide" presentationStyle="pageSheet" onRequestClose={onClose}>
      <SafeAreaView style={styles.safe}>
        <View style={styles.header}>
          <View style={styles.headerLeft}>
            <BookOpen size={18} color={COLORS.emerald} />
            <Text style={styles.title}>3K Rules & Robinhood Guide</Text>
          </View>
          <Pressable onPress={onClose} style={styles.closeBtn}>
            <X size={20} color={COLORS.textSecondary} />
          </Pressable>
        </View>

        <View style={styles.segmentRow}>
          <Pressable
            onPress={() => setTab("rules")}
            style={[styles.segmentBtn, tab === "rules" && styles.segmentBtnActive]}
          >
            <Text style={[styles.segmentText, tab === "rules" && styles.segmentTextActive]}>
              3K Entry / Exit Rules
            </Text>
          </Pressable>
          <Pressable
            onPress={() => setTab("robinhood")}
            style={[styles.segmentBtn, tab === "robinhood" && styles.segmentBtnActive]}
          >
            <Text style={[styles.segmentText, tab === "robinhood" && styles.segmentTextActive]}>
              Robinhood Steps
            </Text>
          </Pressable>
        </View>

        <ScrollView contentContainerStyle={styles.scrollContent}>
          {tab === "rules"
            ? THREE_K_RULES.map((row) => (
                <View key={row.strategy} style={styles.card}>
                  <View style={styles.cardTop}>
                    <View style={styles.rankBadge}>
                      <Text style={styles.rankText}>{row.rank}</Text>
                    </View>
                    <Text style={styles.cardTitle}>{row.strategy}</Text>
                    <Text style={styles.sideBadge}>{row.side}</Text>
                  </View>
                  <Text style={styles.metaText}>Entry: {row.entryWindow}</Text>
                  <Text style={styles.metaText}>Exit: {row.exitRule}</Text>
                  <Text style={styles.metaText}>Max Risk (1ct): {row.maxRisk}</Text>
                  <View style={styles.sampleBox}>
                    <Text style={styles.sampleHeading}>Live Alert Format</Text>
                    {row.liveAlertSamples.map((s) => (
                      <Text key={s} style={styles.sampleCode}>
                        {s}
                      </Text>
                    ))}
                  </View>
                </View>
              ))
            : ROBINHOOD_GUIDES.map((g) => (
                <View key={g.title} style={styles.card}>
                  <Text style={styles.cardTitle}>{g.title}</Text>
                  <Text style={styles.subtitle}>{g.subtitle}</Text>
                  {g.steps.map((step, i) => (
                    <Text key={step} style={styles.stepText}>
                      {i + 1}. {step}
                    </Text>
                  ))}
                </View>
              ))}
        </ScrollView>
      </SafeAreaView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  safe: {
    flex: 1,
    backgroundColor: COLORS.bg,
  },
  header: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingHorizontal: 16,
    paddingVertical: 14,
    borderBottomWidth: 1,
    borderBottomColor: COLORS.border,
  },
  headerLeft: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
  },
  title: {
    color: COLORS.text,
    fontSize: 16,
    fontWeight: "700",
  },
  closeBtn: {
    padding: 4,
  },
  segmentRow: {
    flexDirection: "row",
    gap: 8,
    padding: 12,
  },
  segmentBtn: {
    flex: 1,
    paddingVertical: 10,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: COLORS.border,
    backgroundColor: COLORS.surface,
    alignItems: "center",
  },
  segmentBtnActive: {
    borderColor: COLORS.emeraldBorder,
    backgroundColor: COLORS.emeraldBg,
  },
  segmentText: {
    color: COLORS.textMuted,
    fontSize: 13,
    fontWeight: "600",
  },
  segmentTextActive: {
    color: COLORS.emerald,
  },
  scrollContent: {
    padding: 12,
    gap: 12,
    paddingBottom: 36,
  },
  card: {
    backgroundColor: COLORS.surface,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: COLORS.border,
    padding: 14,
    gap: 6,
  },
  cardTop: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    marginBottom: 2,
  },
  rankBadge: {
    backgroundColor: COLORS.emeraldBg,
    borderColor: COLORS.emeraldBorder,
    borderWidth: 1,
    paddingHorizontal: 7,
    paddingVertical: 2,
    borderRadius: 6,
  },
  rankText: {
    color: COLORS.emerald,
    fontSize: 11,
    fontWeight: "700",
  },
  cardTitle: {
    color: COLORS.text,
    fontSize: 15,
    fontWeight: "700",
    flex: 1,
  },
  sideBadge: {
    color: COLORS.sky,
    fontSize: 11,
    fontWeight: "700",
  },
  metaText: {
    color: COLORS.textSecondary,
    fontSize: 12,
  },
  sampleBox: {
    marginTop: 6,
    padding: 10,
    borderRadius: 8,
    backgroundColor: COLORS.bg,
    borderWidth: 1,
    borderColor: COLORS.border,
    gap: 4,
  },
  sampleHeading: {
    color: COLORS.textMuted,
    fontSize: 10,
    fontWeight: "700",
    textTransform: "uppercase",
    letterSpacing: 0.6,
  },
  sampleCode: {
    color: COLORS.emerald,
    fontSize: 12,
    fontFamily: "monospace",
  },
  subtitle: {
    color: COLORS.sky,
    fontSize: 12,
    fontFamily: "monospace",
    marginBottom: 4,
  },
  stepText: {
    color: COLORS.textSecondary,
    fontSize: 13,
    lineHeight: 19,
  },
});
