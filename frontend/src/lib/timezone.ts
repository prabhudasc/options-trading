export const DISPLAY_TIMEZONE = "America/Chicago";
export const DISPLAY_TZ_LABEL = "CST";

const AXIS_TIME_FORMATTER = new Intl.DateTimeFormat("en-US", {
  timeZone: DISPLAY_TIMEZONE,
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

const CLOCK_SECONDS_FORMATTER = new Intl.DateTimeFormat("en-US", {
  timeZone: DISPLAY_TIMEZONE,
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

const DATETIME_SECONDS_FORMATTER = new Intl.DateTimeFormat("en-US", {
  timeZone: DISPLAY_TIMEZONE,
  month: "short",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

const DATETIME_MIN_FORMATTER = new Intl.DateTimeFormat("en-US", {
  timeZone: DISPLAY_TIMEZONE,
  month: "short",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

const TZ_SHORT_FORMATTER = new Intl.DateTimeFormat("en-US", {
  timeZone: DISPLAY_TIMEZONE,
  timeZoneName: "short",
});

function tzLabelForDate(dt: Date): string {
  const part = TZ_SHORT_FORMATTER.formatToParts(dt).find((p) => p.type === "timeZoneName");
  return part?.value || DISPLAY_TZ_LABEL;
}

export function formatCstAxisTime(epochSec: number): string {
  if (!Number.isFinite(epochSec) || epochSec <= 0) return "--:--";
  return AXIS_TIME_FORMATTER.format(new Date(epochSec * 1000));
}

export function formatCstClock(
  isoOrEpoch: string | number | null | undefined,
  withSeconds = true
): string {
  if (isoOrEpoch === null || isoOrEpoch === undefined || isoOrEpoch === "") {
    return withSeconds ? `--:--:-- ${DISPLAY_TZ_LABEL}` : `--:-- ${DISPLAY_TZ_LABEL}`;
  }
  const dt = typeof isoOrEpoch === "number" ? new Date(isoOrEpoch * 1000) : new Date(isoOrEpoch);
  if (Number.isNaN(dt.getTime())) {
    return withSeconds ? `--:--:-- ${DISPLAY_TZ_LABEL}` : `--:-- ${DISPLAY_TZ_LABEL}`;
  }
  const formatted = withSeconds
    ? CLOCK_SECONDS_FORMATTER.format(dt)
    : AXIS_TIME_FORMATTER.format(dt);
  return `${formatted} ${tzLabelForDate(dt)}`;
}

export function formatCstDateTime(
  iso: string | null | undefined,
  withSeconds = true
): string {
  if (!iso) return `—`;
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) {
    return String(iso);
  }
  const formatted = withSeconds
    ? DATETIME_SECONDS_FORMATTER.format(dt)
    : DATETIME_MIN_FORMATTER.format(dt);
  return `${formatted} ${tzLabelForDate(dt)}`;
}

export function formatTradeTimeCst(
  epochSec: number | undefined,
  fallbackStr: string
): string {
  if (typeof epochSec === "number" && Number.isFinite(epochSec) && epochSec > 0) {
    const dt = new Date(epochSec * 1000);
    return `${AXIS_TIME_FORMATTER.format(dt)} ${tzLabelForDate(dt)}`;
  }
  const m = fallbackStr.trim().match(/^(\d{1,2}):(\d{2})(?::(\d{2}))?\s*ET$/i);
  if (m) {
    const hh = (Number(m[1]) + 23) % 24;
    const mm = m[2];
    const ss = m[3] ? `:${m[3]}` : "";
    return `${String(hh).padStart(2, "0")}:${mm}${ss} ${DISPLAY_TZ_LABEL}`;
  }
  return fallbackStr;
}

const FULL_DATETIME_PARTS_FORMATTER = new Intl.DateTimeFormat("en-US", {
  timeZone: DISPLAY_TIMEZONE,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

export function getTodayCstDate(): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: DISPLAY_TIMEZONE,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

export function formatCstFullDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) {
    return String(iso);
  }
  const parts = Object.fromEntries(
    FULL_DATETIME_PARTS_FORMATTER.formatToParts(dt)
      .filter((p) => p.type !== "literal")
      .map((p) => [p.type, p.value])
  );
  const hour = parts.hour === "24" ? "00" : parts.hour;
  return `${parts.year}-${parts.month}-${parts.day} ${hour}:${parts.minute}:${parts.second} ${DISPLAY_TZ_LABEL}`;
}

export const SESSION_START_SEC_CST = 8 * 3600 + 30 * 60;
export const SESSION_END_SEC_CST = 15 * 3600;
export const SESSION_SPAN_SEC_CST = SESSION_END_SEC_CST - SESSION_START_SEC_CST;

export function getCstSessionProgressPct(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) {
    return null;
  }
  const parts = Object.fromEntries(
    FULL_DATETIME_PARTS_FORMATTER.formatToParts(dt)
      .filter((p) => p.type !== "literal")
      .map((p) => [p.type, p.value])
  );
  const rawHour = Number(parts.hour);
  const hour = rawHour === 24 ? 0 : rawHour;
  const minute = Number(parts.minute);
  const second = Number(parts.second);
  if (!Number.isFinite(hour) || !Number.isFinite(minute) || !Number.isFinite(second)) {
    return null;
  }
  const secOfDay = hour * 3600 + minute * 60 + second;
  const rawPct = ((secOfDay - SESSION_START_SEC_CST) / SESSION_SPAN_SEC_CST) * 100;
  return Math.min(100, Math.max(0, Number(rawPct.toFixed(2))));
}

export function formatDurationHeld(
  startIso: string | null | undefined,
  endIso: string | null | undefined
): string {
  if (!startIso || !endIso) return "—";
  const startMs = new Date(startIso).getTime();
  const endMs = new Date(endIso).getTime();
  if (Number.isNaN(startMs) || Number.isNaN(endMs)) {
    return "—";
  }
  const totalSec = Math.max(0, Math.round((endMs - startMs) / 1000));
  if (totalSec < 60) {
    return `${totalSec}s`;
  }
  const hours = Math.floor(totalSec / 3600);
  const mins = Math.floor((totalSec % 3600) / 60);
  const secs = totalSec % 60;
  if (hours === 0) {
    return secs === 0 ? `${mins}m` : `${mins}m ${String(secs).padStart(2, "0")}s`;
  }
  if (secs === 0) {
    return `${hours}h ${String(mins).padStart(2, "0")}m`;
  }
  return `${hours}h ${String(mins).padStart(2, "0")}m ${String(secs).padStart(2, "0")}s`;
}
