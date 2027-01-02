function extractHost(urlOrHost: string): string {
  const withoutScheme = urlOrHost.replace(/^https?:\/\//i, "");
  const authority = withoutScheme.split("/")[0] ?? "";
  if (authority.startsWith("[")) {
    const end = authority.indexOf("]");
    return (end > 0 ? authority.slice(1, end) : authority).toLowerCase();
  }
  return (authority.split(":")[0] ?? "").toLowerCase();
}

export function isLocalOrLanHost(urlOrHost: string): boolean {
  const host = extractHost(urlOrHost);
  if (!host) return false;
  if (host === "localhost" || host === "127.0.0.1" || host === "::1" || host.endsWith(".local")) {
    return true;
  }
  if (/^10\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(host)) return true;
  if (/^192\.168\.\d{1,3}\.\d{1,3}$/.test(host)) return true;
  const m172 = host.match(/^172\.(\d{1,3})\.\d{1,3}\.\d{1,3}$/);
  if (m172) {
    const second = Number(m172[1]);
    if (second >= 16 && second <= 31) return true;
  }
  return false;
}

export function normalizeServerUrl(raw: string): string {
  const trimmed = raw.trim().replace(/\/+$/, "");
  if (!trimmed) return "http://localhost:8000";
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  const isDev = typeof __DEV__ !== "undefined" ? __DEV__ : true;
  const scheme = !isDev && !isLocalOrLanHost(trimmed) ? "https" : "http";
  return `${scheme}://${trimmed}`;
}

export function buildWsUrl(serverUrl: string, path: string): string {
  const clean = normalizeServerUrl(serverUrl);
  const wsBase = clean.replace(/^http/i, "ws");
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  return `${wsBase}${normalizedPath}`;
}

export function appendWsTicket(wsUrl: string, ticket: string | null): string {
  if (!ticket) return wsUrl;
  const sep = wsUrl.includes("?") ? "&" : "?";
  return `${wsUrl}${sep}ticket=${encodeURIComponent(ticket)}`;
}

export async function fetchWsTicket(
  serverUrl: string,
  apiKey?: string,
  signal?: AbortSignal
): Promise<string | null> {
  try {
    const data = await apiFetch<{ ticket?: string | null; auth_required?: boolean }>(
      serverUrl,
      "/api/auth/ws-ticket",
      { method: "POST", apiKey, timeoutMs: 5000, signal }
    );
    return data?.ticket ?? null;
  } catch {
    return null;
  }
}

export async function apiFetch<T>(
  serverUrl: string,
  path: string,
  options?: {
    method?: "GET" | "POST" | "PUT" | "DELETE";
    body?: unknown;
    apiKey?: string;
    timeoutMs?: number;
    signal?: AbortSignal;
  }
): Promise<T> {
  const base = normalizeServerUrl(serverUrl);
  const url = `${base}${path.startsWith("/") ? path : `/${path}`}`;
  const trimmedKey = options?.apiKey?.trim() ?? "";

  if (trimmedKey && /^http:\/\//i.test(base) && !isLocalOrLanHost(base)) {
    throw new Error(
      "Refusing to send API key over unencrypted HTTP to a remote host. Switch Server URL to https://."
    );
  }

  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), options?.timeoutMs ?? 8000);
  const extSignal = options?.signal;
  const onExtAbort = () => controller.abort();
  if (extSignal) {
    if (extSignal.aborted) {
      controller.abort();
    } else {
      extSignal.addEventListener("abort", onExtAbort, { once: true });
    }
  }

  const headers: Record<string, string> = {
    Accept: "application/json",
  };
  if (options?.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (trimmedKey) {
    headers["Authorization"] = `Bearer ${trimmedKey}`;
  }

  try {
    const res = await fetch(url, {
      method: options?.method ?? "GET",
      headers,
      body: options?.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: controller.signal,
    });
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const errBody = await res.json();
        if (typeof errBody?.detail === "string" && errBody.detail.trim()) {
          detail = errBody.detail;
        } else if (Array.isArray(errBody?.detail) && errBody.detail.length > 0) {
          detail = errBody.detail
            .map((d: { loc?: unknown[]; msg?: string }) => {
              const loc = Array.isArray(d?.loc) ? d.loc.join(".") : "";
              return loc ? `${loc}: ${d?.msg ?? "invalid"}` : String(d?.msg ?? "invalid");
            })
            .join("; ");
        }
      } catch {
        // Ignore JSON parse errors on error body
      }
      throw new Error(detail);
    }
    return (await res.json()) as T;
  } finally {
    clearTimeout(timeout);
    if (extSignal) {
      extSignal.removeEventListener("abort", onExtAbort);
    }
  }
}

export function formatDollarGex(val: number): string {
  if (!Number.isFinite(val)) return "$0";
  const abs = Math.abs(val);
  const sign = val >= 0 ? "+" : "-";
  if (abs >= 1_000_000_000) return `${sign}$${(abs / 1_000_000_000).toFixed(2)}B`;
  if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(1)}M`;
  return `${sign}$${(abs / 1_000).toFixed(0)}K`;
}

export function formatPnl(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "—";
  const sign = val >= 0 ? "+" : "-";
  return `${sign}$${Math.abs(val).toFixed(2)}`;
}

export function formatCstTime(iso: string): string {
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleTimeString("en-US", {
      timeZone: "America/Chicago",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    });
  } catch {
    return iso;
  }
}
