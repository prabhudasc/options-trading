/**
 * Shared frontend API client utilities:
 * - Same-origin Next.js server-side proxy (`/api/backend`) hides server-only `API_AUTH_KEY`
 *   from the browser bundle and enforces same-origin CSRF checks on mutating requests.
 * - Safe FastAPI error extraction handles both string `detail` and HTTP 422 `detail` arrays.
 * - Short-lived WebSocket ticket minting for authenticated WS streams.
 */

export const API_BASE =
  (typeof process !== "undefined" && process.env.NEXT_PUBLIC_API_URL) || "/api/backend";

export function getWsBaseUrl(): string {
  const configured =
    typeof process !== "undefined" ? process.env.NEXT_PUBLIC_WS_URL : undefined;
  if (configured && configured.trim()) {
    return configured.trim();
  }
  if (typeof window !== "undefined") {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const host = window.location.hostname || "localhost";
    return `${proto}//${host}:8000/ws/market-state`;
  }
  return "ws://localhost:8000/ws/market-state";
}

export function getWsOrigin(): string {
  return getWsBaseUrl().replace(/\/ws\/market-state\/?$/i, "").replace(/\/+$/, "");
}

export async function readApiError(res: Response, fallback: string): Promise<string> {
  const body = await res.json().catch(() => null);
  if (body && typeof body === "object") {
    const detail = (body as { detail?: unknown; message?: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) {
      return detail;
    }
    if (Array.isArray(detail) && detail.length > 0) {
      return detail
        .map((item) => {
          if (typeof item === "string") return item;
          if (item && typeof item === "object") {
            const obj = item as { msg?: string; loc?: unknown[] };
            const loc = Array.isArray(obj.loc) ? `${obj.loc.join(".")}: ` : "";
            return `${loc}${obj.msg || JSON.stringify(obj)}`;
          }
          return String(item);
        })
        .join("; ");
    }
    const msg = (body as { message?: unknown }).message;
    if (typeof msg === "string" && msg.trim()) {
      return msg;
    }
  }
  return fallback;
}

export async function fetchWsTicket(signal?: AbortSignal): Promise<string> {
  try {
    const res = await fetch(`${API_BASE}/api/auth/ws-ticket`, {
      method: "POST",
      signal,
    });
    if (!res.ok) return "";
    const data = (await res.json().catch(() => null)) as { ticket?: string } | null;
    return typeof data?.ticket === "string" ? data.ticket : "";
  } catch {
    return "";
  }
}

export function appendWsTicket(wsUrl: string, ticket: string): string {
  if (!ticket) return wsUrl;
  const sep = wsUrl.includes("?") ? "&" : "?";
  return `${wsUrl}${sep}ticket=${encodeURIComponent(ticket)}`;
}
