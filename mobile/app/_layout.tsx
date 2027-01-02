import React, { useEffect, useRef } from "react";
import { Stack, useRouter } from "expo-router";
import { StatusBar } from "expo-status-bar";
import * as Notifications from "expo-notifications";
import { AppProvider } from "@/context/AppContext";
import { COLORS } from "@/theme";
import { THREE_K_STRATEGY_IDS } from "@/types/market";

function NotificationRouterBridge() {
  const router = useRouter();
  const lastHandledIdRef = useRef<string | null>(null);

  useEffect(() => {
    const routeResponse = (response: Notifications.NotificationResponse | null) => {
      if (!response) return;
      const reqId = response.notification.request.identifier;
      if (reqId && lastHandledIdRef.current === reqId) return;
      lastHandledIdRef.current = reqId ?? null;
      const data = response.notification.request.content.data as Record<string, unknown> | undefined;
      const sourceTag = String(data?.source_tag ?? "").toUpperCase();
      if (THREE_K_STRATEGY_IDS.has(sourceTag)) {
        router.push("/(tabs)/three-k");
      } else {
        router.push("/(tabs)/alerts");
      }
    };

    // Handle cold-start notification tap before listener attached
    Notifications.getLastNotificationResponseAsync()
      .then((resp) => routeResponse(resp))
      .catch(() => {});

    const sub = Notifications.addNotificationResponseReceivedListener((response) => {
      routeResponse(response);
    });
    return () => sub.remove();
  }, [router]);

  return null;
}

export default function RootLayout() {
  return (
    <AppProvider>
      <StatusBar style="light" />
      <NotificationRouterBridge />
      <Stack
        screenOptions={{
          headerShown: false,
          contentStyle: { backgroundColor: COLORS.bg },
        }}
      >
        <Stack.Screen name="(tabs)" />
      </Stack>
    </AppProvider>
  );
}
