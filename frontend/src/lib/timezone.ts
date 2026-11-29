export const DISPLAY_TIMEZONE = "America/Chicago";
export const DISPLAY_TZ_LABEL = "CST";

const AXIS_TIME_FORMATTER = new Intl.DateTimeFormat("en-US", {
  timeZone: DISPLAY_TIMEZONE,
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const CLOCK_SECONDS_FORMATTER = new Intl.DateTimeFormat("en-US", {
  timeZone: DISPLAY_TIMEZONE,
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const DATETIME_SECONDS_FORMATTER = new Intl.DateTimeFormat("en-US", {
  timeZone: DISPLAY_TIMEZONE,
  month: "short",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const DATETIME_MIN_FORMATTER = new Intl.DateTimeFormat("en-US", {
  timeZone: DISPLAY_TIMEZONE,
  month: "short",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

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
  return `${formatted} ${DISPLAY_TZ_LABEL}`;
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
  return `${formatted} ${DISPLAY_TZ_LABEL}`;
}

export function formatTradeTimeCst(
  epochSec: number | undefined,
  fallbackStr: string
): string {
  if (typeof epochSec === "number" && Number.isFinite(epochSec) && epochSec > 0) {
    return `${formatCstAxisTime(epochSec)} ${DISPLAY_TZ_LABEL}`;
  }
  return fallbackStr.replace(/\s+ET$/, ` ${DISPLAY_TZ_LABEL}`);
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
