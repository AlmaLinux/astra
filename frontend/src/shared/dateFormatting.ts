// Formatters for the ISO 8601 timestamps the API sends. Each returns "" for a missing or unparseable value.

import { plural } from "./plural";

export function parseDate(value: string | null | undefined): Date | null {
  if (!value) {
    return null;
  }
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

/** A configured timezone name, falling back to UTC when none is set. */
export function safeTimeZone(timezoneName: string): string {
  return String(timezoneName || "").trim() || "UTC";
}

export function dateTimeParts(
  value: Date,
  timezoneName: string,
  options: Intl.DateTimeFormatOptions,
  locale = "en-US",
): Intl.DateTimeFormatPart[] {
  return new Intl.DateTimeFormat(locale, { ...options, timeZone: safeTimeZone(timezoneName) }).formatToParts(value);
}

export function partValue(parts: Intl.DateTimeFormatPart[], type: Intl.DateTimeFormatPartTypes): string {
  return parts.find((part) => part.type === type)?.value || "";
}

/** "Mar 6, 2026": the UI's one calendar-date style. */
function dateLabel(value: Date, timezoneName: string): string {
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    timeZone: safeTimeZone(timezoneName),
  }).format(value);
}

function formatUtcOffset(value: Date): string {
  const timezoneOffsetMinutes = -value.getTimezoneOffset();
  const offsetSign = timezoneOffsetMinutes >= 0 ? "+" : "-";
  const absoluteOffsetMinutes = Math.abs(timezoneOffsetMinutes);
  const offsetHours = String(Math.floor(absoluteOffsetMinutes / 60)).padStart(2, "0");
  const offsetMinutes = String(absoluteOffsetMinutes % 60).padStart(2, "0");

  return `UTC${offsetSign}${offsetHours}:${offsetMinutes}`;
}

/** "2026-04-01 12:30 UTC", or "2026-04-01 12:30:45 UTC" with seconds; the instant is converted to UTC first. */
export function formatUtcDateTime(value: string | null | undefined, options: { seconds?: boolean } = {}): string {
  const parsed = parseDate(value);
  if (parsed === null) {
    return "";
  }
  return `${parsed.toISOString().replace("T", " ").slice(0, options.seconds ? 19 : 16)} UTC`;
}

/** "Mar 6, 2026", the UTC calendar date (an ISO day such as "2026-03-06" is that day). */
export function formatUtcDate(value: string | null | undefined): string {
  const parsed = parseDate(value);
  return parsed ? dateLabel(parsed, "UTC") : "";
}

/** "Mar 6, 2026 14:05 (Europe/Paris)", in the viewer's timezone. */
export function formatPreciseDateTime(value: string | null, timezoneName: string): string {
  const parsed = parseDate(value);
  if (!parsed) {
    return "";
  }

  const parts = dateTimeParts(parsed, timezoneName, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  return `${dateLabel(parsed, timezoneName)} ${partValue(parts, "hour")}:${partValue(parts, "minute")} (${safeTimeZone(timezoneName)})`;
}

/** The ISO day ("2026-03-06") `days` days after `day`; "" unless `day` is a real ISO day. */
export function shiftIsoDay(day: string, days: number): string {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) {
    return "";
  }
  const parsed = new Date(`${day}T00:00:00Z`);
  // Date rolls impossible days over ("2026-02-30" becomes March 2) instead of rejecting them.
  if (Number.isNaN(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== day) {
    return "";
  }
  parsed.setUTCDate(parsed.getUTCDate() + days);
  return parsed.toISOString().slice(0, 10);
}

/** "5 minutes ago", "1 hour ago", "3 days ago": whole units, at least 1. */
export function formatRelativeAgo(value: string | null, nowMs: number = Date.now()): string {
  const parsed = parseDate(value);
  if (!parsed) {
    return "";
  }
  const diffMs = Math.max(0, nowMs - parsed.getTime());
  const minuteMs = 60 * 1000;
  const hourMs = 60 * minuteMs;
  const dayMs = 24 * hourMs;
  const [count, unit] = diffMs < hourMs
    ? [Math.floor(diffMs / minuteMs), "minute"]
    : diffMs < dayMs
      ? [Math.floor(diffMs / hourMs), "hour"]
      : [Math.floor(diffMs / dayMs), "day"];
  const shown = Math.max(1, count);
  return `${shown} ${plural(shown, unit)} ago`;
}

/** "2026-04-26 12:00 UTC+02:00", in the browser's timezone with its offset. */
export function formatMembershipTimestamp(value: string | null): string {
  const parsed = parseDate(value);
  if (!parsed) {
    return "";
  }

  const year = String(parsed.getFullYear());
  const month = String(parsed.getMonth() + 1).padStart(2, "0");
  const day = String(parsed.getDate()).padStart(2, "0");
  const hour = String(parsed.getHours()).padStart(2, "0");
  const minute = String(parsed.getMinutes()).padStart(2, "0");

  return `${year}-${month}-${day} ${hour}:${minute} ${formatUtcOffset(parsed)}`;
}

/** "Monday 14:05:09", the current time in the given timezone. */
export function formatFixedCurrentTime(date: Date, timezoneName: string): string {
  const parts = dateTimeParts(date, timezoneName, {
    weekday: "long",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  });

  return `${partValue(parts, "weekday")} ${partValue(parts, "hour")}:${partValue(parts, "minute")}:${partValue(parts, "second")}`;
}

/** "2026-03-06", the UTC date as an <input type="date"> value. */
export function formatDateInputValue(value: string | null): string {
  const parsed = parseDate(value);
  if (!parsed) {
    return "";
  }

  return parsed.toISOString().slice(0, 10);
}

/** "Mar 6, 2026, 2:05 p.m." in UTC, with "midnight" and "noon" (Django's time style). */
export function formatUtcDateTime12h(value: string | null): string {
  const parsed = parseDate(value);
  if (!parsed) {
    return "";
  }

  const hour24 = parsed.getUTCHours();
  const minute = parsed.getUTCMinutes();

  let timeLabel = "";
  if (hour24 === 0 && minute === 0) {
    timeLabel = "midnight";
  } else if (hour24 === 12 && minute === 0) {
    timeLabel = "noon";
  } else {
    const hour12 = hour24 % 12 || 12;
    const minuteLabel = minute === 0 ? "" : `:${String(minute).padStart(2, "0")}`;
    const period = hour24 < 12 ? "a.m." : "p.m.";
    timeLabel = `${hour12}${minuteLabel} ${period}`;
  }

  return `${dateLabel(parsed, "UTC")}, ${timeLabel}`;
}
