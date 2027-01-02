import { Platform } from "react-native";
import * as Device from "expo-device";
import * as Notifications from "expo-notifications";
import Constants from "expo-constants";
import { apiFetch } from "./client";

Notifications.setNotificationHandler({
  handleNotification: async () => ({
    shouldShowAlert: true,
    shouldShowBanner: true,
    shouldShowList: true,
    shouldPlaySound: true,
    shouldSetBadge: false,
  }),
});

export interface PushRegistrationResult {
  ok: boolean;
  token?: string;
  message: string;
}

export async function registerDeviceForExpoPush(
  serverUrl: string,
  apiKey?: string
): Promise<PushRegistrationResult> {
  if (!Device.isDevice) {
    return {
      ok: false,
      message: "Push notifications require a physical iOS or Android device (not a simulator).",
    };
  }

  const isExpoGo =
    Constants.executionEnvironment === "storeClient" ||
    Constants.appOwnership === "expo";

  if (Platform.OS === "android") {
    try {
      await Notifications.setNotificationChannelAsync("trading-alerts", {
        name: "0DTE Trading Alerts",
        importance: Notifications.AndroidImportance.MAX,
        lightColor: "#10b981",
      });
    } catch {
      // Android Expo Go (SDK 53+) removed remote push channel support; continue to check token availability
    }
  }

  const { status: existingStatus } = await Notifications.getPermissionsAsync();
  let finalStatus = existingStatus;
  if (existingStatus !== "granted") {
    const { status } = await Notifications.requestPermissionsAsync();
    finalStatus = status;
  }
  if (finalStatus !== "granted") {
    return {
      ok: false,
      message: "Notification permission was denied on this device.",
    };
  }

  const projectId =
    Constants?.expoConfig?.extra?.eas?.projectId ??
    Constants?.easConfig?.projectId;

  let token: string;
  try {
    const tokenResp = await Notifications.getExpoPushTokenAsync(
      projectId ? { projectId } : undefined
    );
    token = tokenResp.data;
  } catch (err) {
    if (Platform.OS === "android" && isExpoGo) {
      return {
        ok: false,
        message:
          "Android Expo Go (SDK 53+) no longer supports remote push notifications. All live screens & alerts work in Expo Go, and to enable Android lock-screen push notifications you just need a free Expo Development Build (.apk).",
      };
    }
    const detail = err instanceof Error ? err.message : String(err);
    return {
      ok: false,
      message: `Unable to obtain Expo push token: ${detail}`,
    };
  }

  await apiFetch(serverUrl, "/api/mobile/push-token", {
    method: "POST",
    apiKey,
    body: {
      token,
      platform: Platform.OS,
      device_name: Device.deviceName || Device.modelName || Platform.OS,
    },
  });

  return {
    ok: true,
    token,
    message: "Device registered for live mobile push alerts.",
  };
}

export async function unregisterDeviceForExpoPush(
  serverUrl: string,
  token: string,
  apiKey?: string
): Promise<void> {
  await apiFetch(serverUrl, "/api/mobile/push-token/unregister", {
    method: "POST",
    apiKey,
    body: { token },
  });
}
