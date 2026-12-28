import React from "react";
import { Pressable } from "react-native";
import { Tabs, usePathname, useRouter } from "expo-router";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { Activity, BarChart3, BellRing, Settings, Trophy } from "lucide-react-native";
import { COLORS } from "@/theme";

export default function TabsLayout() {
  const insets = useSafeAreaInsets();
  const router = useRouter();
  const pathname = usePathname();
  const isSettings = pathname === "/settings";
  const bottomPad = Math.max(insets.bottom, 10);

  return (
    <Tabs
      screenOptions={{
        headerStyle: {
          backgroundColor: COLORS.surface,
        },
        headerTintColor: COLORS.text,
        headerTitleStyle: {
          fontWeight: "700",
          fontSize: 16,
        },
        headerShadowVisible: false,
        headerRight: () => (
          <Pressable
            onPress={() => router.push(isSettings ? "/(tabs)" : "/(tabs)/settings")}
            accessibilityLabel="Mobile Settings"
            hitSlop={10}
            style={{
              marginRight: 14,
              padding: 7,
              borderRadius: 8,
              borderWidth: 1,
              borderColor: isSettings ? COLORS.emeraldBorder : COLORS.border,
              backgroundColor: isSettings ? COLORS.emeraldBg : COLORS.bg,
            }}
          >
            <Settings
              size={18}
              color={isSettings ? COLORS.emerald : COLORS.textSecondary}
            />
          </Pressable>
        ),
        tabBarStyle: {
          backgroundColor: COLORS.surface,
          borderTopColor: COLORS.border,
          borderTopWidth: 1,
          height: 56 + bottomPad,
          paddingBottom: bottomPad,
          paddingTop: 6,
        },
        tabBarActiveTintColor: COLORS.emerald,
        tabBarInactiveTintColor: COLORS.textMuted,
        tabBarLabelStyle: {
          fontSize: 11,
          fontWeight: "600",
        },
      }}
    >
      <Tabs.Screen
        name="index"
        options={{
          title: "Live Terminal",
          tabBarLabel: "Terminal",
          tabBarIcon: ({ color, size }) => <Activity size={size} color={color} />,
        }}
      />
      <Tabs.Screen
        name="gex"
        options={{
          title: "GEX & Volatility",
          tabBarLabel: "GEX & Vol",
          tabBarIcon: ({ color, size }) => <BarChart3 size={size} color={color} />,
        }}
      />
      <Tabs.Screen
        name="three-k"
        options={{
          title: "3K Challenge",
          tabBarLabel: "3K Live",
          tabBarIcon: ({ color, size }) => <Trophy size={size} color={color} />,
        }}
      />
      <Tabs.Screen
        name="alerts"
        options={{
          title: "Live Alerts",
          tabBarLabel: "Alerts",
          tabBarIcon: ({ color, size }) => <BellRing size={size} color={color} />,
        }}
      />
      <Tabs.Screen
        name="settings"
        options={{
          title: "Mobile Settings",
          href: null,
        }}
      />
    </Tabs>
  );
}
