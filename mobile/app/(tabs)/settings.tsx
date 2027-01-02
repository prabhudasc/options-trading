import React, { useCallback, useEffect, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  Pressable,
  ScrollView,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  View,
} from "react-native";
import { apiFetch, normalizeServerUrl } from "@/api/client";
import { registerDeviceForExpoPush, unregisterDeviceForExpoPush } from "@/api/notifications";
import { useAppContext } from "@/context/AppContext";
import { COLORS } from "@/theme";
import type { EngineHealth, MobileSettingsResponse } from "@/types/market";

export default function SettingsScreen() {
  const { hydrated, serverUrl, apiKey, pushToken, setServerConfig, setPushToken, refreshNow } =
    useAppContext();

  const [urlInput, setUrlInput] = useState(serverUrl);
  const [keyInput, setKeyInput] = useState(apiKey);
  const [saving, setSaving] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [mobileSettings, setMobileSettings] = useState<MobileSettingsResponse | null>(null);
  const [busyPush, setBusyPush] = useState(false);

  useEffect(() => {
    setUrlInput(serverUrl);
    setKeyInput(apiKey);
  }, [serverUrl, apiKey]);

  const loadBackendSettings = useCallback(
    async (overrideUrl?: string, overrideKey?: string) => {
      if (!hydrated && !overrideUrl) return;
      const targetUrl = overrideUrl ? normalizeServerUrl(overrideUrl) : serverUrl;
      const targetKey = overrideKey !== undefined ? overrideKey.trim() : apiKey;
      try {
        const data = await apiFetch<MobileSettingsResponse>(targetUrl, "/api/mobile/settings", {
          apiKey: targetKey,
        });
        setMobileSettings(data);
      } catch {
        // Backend may not be configured yet
      }
    },
    [hydrated, serverUrl, apiKey]
  );

  useEffect(() => {
    if (!hydrated) return;
    loadBackendSettings();
  }, [hydrated, loadBackendSettings]);

  const handleSaveAndTest = async () => {
    setSaving(true);
    setStatusMsg(null);
    const cleanUrl = normalizeServerUrl(urlInput);
    const cleanKey = keyInput.trim();
    try {
      await setServerConfig(cleanUrl, cleanKey);
      const h = await apiFetch<EngineHealth>(cleanUrl, "/api/health", { apiKey: cleanKey });
      setStatusMsg(
        `Connected! Engine status: ${h.status.toUpperCase()} (${h.mock_mode ? "MOCK" : "LIVE"})`
      );
      await Promise.all([
        refreshNow({ serverUrl: cleanUrl, apiKey: cleanKey }),
        loadBackendSettings(cleanUrl, cleanKey),
      ]);
    } catch (err) {
      setStatusMsg(
        `Connection failed: ${err instanceof Error ? err.message : "Check PC IP & port 8000"}`
      );
    } finally {
      setSaving(false);
    }
  };

  const handleRegisterPush = async () => {
    setBusyPush(true);
    try {
      const res = await registerDeviceForExpoPush(serverUrl, apiKey);
      if (res.ok && res.token) {
        await setPushToken(res.token);
        await loadBackendSettings();
      }
      Alert.alert(res.ok ? "Push Enabled" : "Push Notice", res.message);
    } catch (err) {
      Alert.alert("Registration Failed", err instanceof Error ? err.message : "Unknown error");
    } finally {
      setBusyPush(false);
    }
  };

  const handleUnregisterPush = async () => {
    if (!pushToken) return;
    setBusyPush(true);
    try {
      await unregisterDeviceForExpoPush(serverUrl, pushToken, apiKey);
      await setPushToken(null);
      await loadBackendSettings();
      Alert.alert("Push Disabled", "This device was unregistered from mobile push alerts.");
    } catch (err) {
      Alert.alert("Unregister Failed", err instanceof Error ? err.message : "Unknown error");
    } finally {
      setBusyPush(false);
    }
  };

  const handleTestPush = async () => {
    setBusyPush(true);
    try {
      const res = await apiFetch<{ ok: boolean; message: string }>(
        serverUrl,
        "/api/mobile/test-push",
        { method: "POST", apiKey }
      );
      Alert.alert("Test Push Sent", res.message);
    } catch (err) {
      Alert.alert("Test Push Failed", err instanceof Error ? err.message : "Unknown error");
    } finally {
      setBusyPush(false);
    }
  };

  const toggleMasterPush = async (val: boolean) => {
    try {
      await apiFetch(serverUrl, "/api/mobile/settings", {
        method: "PUT",
        apiKey,
        body: { mobile_push_enabled: val },
      });
      await loadBackendSettings();
    } catch (err) {
      Alert.alert("Update Failed", err instanceof Error ? err.message : "Unknown error");
    }
  };

  const toggleRouting = async (
    field: "three_k_alerts_mail" | "five_k_alerts_mail" | "consolidated_alerts_mail",
    val: boolean
  ) => {
    if (!mobileSettings) return;
    try {
      await apiFetch(serverUrl, "/api/alerts/email-config", {
        method: "PUT",
        apiKey,
        body: { [field]: val },
      });
      await loadBackendSettings();
    } catch (err) {
      Alert.alert("Update Failed", err instanceof Error ? err.message : "Unknown error");
    }
  };

  return (
    <ScrollView style={styles.screen} contentContainerStyle={styles.content}>
      {/* Backend Connection */}
      <View style={styles.card}>
        <Text style={styles.sectionTitle}>Backend Connection (LAN / Cloud)</Text>
        <Text style={styles.helper}>
          On local Wi-Fi, enter your PC&apos;s IP (e.g. http://192.168.1.50:8000). Later, swap to
          your HTTPS cloud domain.
        </Text>

        <Text style={styles.inputLabel}>Server URL</Text>
        <TextInput
          value={urlInput}
          onChangeText={setUrlInput}
          autoCapitalize="none"
          autoCorrect={false}
          placeholder="http://192.168.1.50:8000"
          placeholderTextColor={COLORS.textMuted}
          style={styles.input}
        />

        <Text style={styles.inputLabel}>API Key (Optional — for future Cloud VPS)</Text>
        <TextInput
          value={keyInput}
          onChangeText={setKeyInput}
          autoCapitalize="none"
          autoCorrect={false}
          secureTextEntry
          placeholder="Leave blank on local Wi-Fi"
          placeholderTextColor={COLORS.textMuted}
          style={styles.input}
        />

        <Pressable onPress={handleSaveAndTest} style={styles.primaryBtn} disabled={saving}>
          {saving ? (
            <ActivityIndicator color={COLORS.bg} />
          ) : (
            <Text style={styles.primaryBtnText}>Save & Test Connection</Text>
          )}
        </Pressable>

        {statusMsg ? <Text style={styles.statusMsg}>{statusMsg}</Text> : null}
      </View>

      {/* Mobile Push Notifications */}
      <View style={styles.card}>
        <Text style={styles.sectionTitle}>Expo Push Notifications</Text>
        <Text style={styles.helper}>
          Registered devices: {mobileSettings?.registered_devices ?? 0}
          {pushToken ? " · This device registered" : " · Not registered yet"}
        </Text>

        <View style={styles.switchRow}>
          <View style={{ flex: 1 }}>
            <Text style={styles.switchTitle}>Master Mobile Push</Text>
            <Text style={styles.switchSub}>Send lock-screen alerts alongside Gmail</Text>
          </View>
          <Switch
            value={mobileSettings?.mobile_push_enabled ?? true}
            onValueChange={toggleMasterPush}
            trackColor={{ false: COLORS.border, true: COLORS.emerald }}
            thumbColor={COLORS.text}
          />
        </View>

        <View style={styles.btnRow}>
          <Pressable
            onPress={handleRegisterPush}
            style={[styles.secondaryBtn, { flex: 1 }]}
            disabled={busyPush}
          >
            <Text style={styles.secondaryBtnText}>Register This Phone</Text>
          </Pressable>
          <Pressable
            onPress={handleTestPush}
            style={[styles.secondaryBtn, { flex: 1 }]}
            disabled={busyPush}
          >
            <Text style={styles.secondaryBtnText}>Send Test Push</Text>
          </Pressable>
        </View>
        {pushToken ? (
          <Pressable
            onPress={handleUnregisterPush}
            style={styles.secondaryBtn}
            disabled={busyPush}
          >
            <Text style={[styles.secondaryBtnText, { color: COLORS.rose }]}>
              Unregister This Device
            </Text>
          </Pressable>
        ) : null}
      </View>

      {/* Shared Backend Alert Routing */}
      <View style={styles.card}>
        <Text style={styles.sectionTitle}>Alert Routing (Synced with Backend)</Text>
        <Text style={styles.helper}>
          These toggles control both Gmail and Mobile Push so you manage routing in one place.
        </Text>

        <View style={styles.switchRow}>
          <View style={{ flex: 1 }}>
            <Text style={styles.switchTitle}>3K Challenge Alerts (Rank #1–#5)</Text>
            <Text style={styles.switchSub}>Vertical, Midday Fly, Wall-Break, Last 30m, Gamma-Flip</Text>
          </View>
          <Switch
            value={mobileSettings?.three_k_alerts_mail ?? false}
            onValueChange={(v) => toggleRouting("three_k_alerts_mail", v)}
            trackColor={{ false: COLORS.border, true: COLORS.emerald }}
            thumbColor={COLORS.text}
          />
        </View>

        <View style={styles.switchRow}>
          <View style={{ flex: 1 }}>
            <Text style={styles.switchTitle}>5K Challenge Alerts (P1 Top 5)</Text>
            <Text style={styles.switchSub}>Midday Fly, Strangles ME Full, Vertical, Wall-Break, Last 30m</Text>
          </View>
          <Switch
            value={mobileSettings?.five_k_alerts_mail ?? false}
            onValueChange={(v) => toggleRouting("five_k_alerts_mail", v)}
            trackColor={{ false: COLORS.border, true: COLORS.emerald }}
            thumbColor={COLORS.text}
          />
        </View>

        <View style={styles.switchRow}>
          <View style={{ flex: 1 }}>
            <Text style={styles.switchTitle}>Consolidated Non-3K Desks</Text>
            <Text style={styles.switchSub}>All remaining live strategy desks</Text>
          </View>
          <Switch
            value={mobileSettings?.consolidated_alerts_mail ?? false}
            onValueChange={(v) => toggleRouting("consolidated_alerts_mail", v)}
            trackColor={{ false: COLORS.border, true: COLORS.emerald }}
            thumbColor={COLORS.text}
          />
        </View>
      </View>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: COLORS.bg },
  content: { padding: 12, gap: 12, paddingBottom: 32 },
  card: {
    backgroundColor: COLORS.surface,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: COLORS.border,
    padding: 14,
    gap: 10,
  },
  sectionTitle: { color: COLORS.text, fontSize: 15, fontWeight: "700" },
  helper: { color: COLORS.textMuted, fontSize: 12, lineHeight: 17 },
  inputLabel: { color: COLORS.textSecondary, fontSize: 12, fontWeight: "600", marginTop: 2 },
  input: {
    backgroundColor: COLORS.bg,
    borderWidth: 1,
    borderColor: COLORS.borderLight,
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 10,
    color: COLORS.text,
    fontSize: 13,
    fontFamily: "monospace",
  },
  primaryBtn: {
    backgroundColor: COLORS.emerald,
    borderRadius: 8,
    paddingVertical: 12,
    alignItems: "center",
    marginTop: 4,
  },
  primaryBtnText: { color: COLORS.bg, fontSize: 13, fontWeight: "800" },
  statusMsg: { color: COLORS.sky, fontSize: 12, fontFamily: "monospace" },
  btnRow: { flexDirection: "row", gap: 8 },
  secondaryBtn: {
    borderWidth: 1,
    borderColor: COLORS.emeraldBorder,
    backgroundColor: COLORS.emeraldBg,
    borderRadius: 8,
    paddingVertical: 10,
    alignItems: "center",
  },
  secondaryBtnText: { color: COLORS.emerald, fontSize: 12, fontWeight: "700" },
  switchRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    paddingVertical: 6,
    borderTopWidth: 1,
    borderTopColor: COLORS.border,
  },
  switchTitle: { color: COLORS.text, fontSize: 13, fontWeight: "700" },
  switchSub: { color: COLORS.textMuted, fontSize: 11, marginTop: 2 },
});
