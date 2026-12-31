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

/** "Mar 6, 2026, 14:05 UTC", or "Mar 6, 2026, 14:05:09 UTC" with seconds: where the hour matters. */
export function formatUtcDateTime(value: string | null | undefined, options: { seconds?: boolean } = {}): string {
  const parsed = parseDate(value);
  if (parsed === null) {
    return "";
  }
  const time = parsed.toISOString().slice(11, options.seconds ? 19 : 16);
  return `${dateLabel(parsed, "UTC")}, ${time} UTC`;
}

/** As formatUtcDateTime, but only for an instant still ahead: "" once it has passed. */
export function formatUpcomingUtcDateTime(value: string | null | undefined): string {
  const parsed = parseDate(value);
  return parsed && parsed.getTime() > Date.now() ? formatUtcDateTime(value) : "";
}

/** "Mar 6, 2026", the UTC calendar date (an ISO day such as "2026-03-06" is that day). */
export function formatUtcDate(value: string | null | undefined): string {
  const parsed = parseDate(value);
  return parsed ? dateLabel(parsed, "UTC") : "";
}

/** "Mar 6, 2026, 14:05 (Europe/Paris)", in the viewer's timezone. */
export function formatPreciseDateTime(value: string | null, timezoneName: string): string {
  const parsed = parseDate(value);
  if (!parsed) {
    return "";
  }

  const parts = dateTimeParts(parsed, timezoneName, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  return `${dateLabel(parsed, timezoneName)}, ${partValue(parts, "hour")}:${partValue(parts, "minute")} (${safeTimeZone(timezoneName)})`;
}

/**
 * "11:00 your time (Europe/Berlin)": an instant in the browser's zone, with the date when that is
 * another day there than in UTC. Takes an ISO timestamp with its offset, or the UTC value of a
 * datetime-local input, which has none. "" for no value, or where the clock reads as in UTC.
 */
export function localTimeNote(utcValue: string, timeZone = new Intl.DateTimeFormat().resolvedOptions().timeZone): string {
  // Without a designator, Date would read the input's value as local time.
  const parsed = parseDate(/(Z|[+-]\d{2}:\d{2})$/.test(utcValue) ? utcValue : utcValue && `${utcValue}Z`);
  if (!parsed) {
    return "";
  }
  const clock = (zone: string) => {
    const parts = dateTimeParts(parsed, zone, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    return { day: dateLabel(parsed, zone), time: `${partValue(parts, "hour")}:${partValue(parts, "minute")}` };
  };
  const utc = clock("UTC");
  const local = clock(timeZone);
  if (local.day === utc.day) {
    return local.time === utc.time ? "" : `${local.time} your time (${timeZone})`;
  }
  return `${local.day}, ${local.time} your time (${timeZone})`;
}

/** localTimeNote for both ends of a window, each named; an end with nothing to add is left out. */
export function localWindowNotes(start: string, end: string, timeZone?: string): string[] {
  return [["Start", start], ["End", end]].flatMap(([name, value]) => {
    const note = localTimeNote(value, timeZone);
    return note ? [`${name}: ${note}`] : [];
  });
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

/** "Friday, March 6, 2026": a day's name where the date is all a screen reader gets. */
export function formatUtcFullDate(day: string): string {
  return new Intl.DateTimeFormat("en-US", { dateStyle: "full", timeZone: "UTC" }).format(new Date(day));
}

/** "March 2026", for an ISO month ("2026-03") or a day in it. */
export function formatUtcMonth(value: string): string {
  return new Intl.DateTimeFormat("en-US", { month: "long", year: "numeric", timeZone: "UTC" }).format(new Date(value));
}

const MONTH_NAMES = [
  "january", "february", "march", "april", "may", "june",
  "july", "august", "september", "october", "november", "december",
];

/** The ISO day of a date typed as "2026-03-06", "Mar 6, 2026" or "March 6 2026"; "" for anything else. */
export function parseTypedDay(text: string): string {
  const typed = text.trim().toLowerCase();
  const named = /^([a-z]{3,})\.? +(\d{1,2}),? +(\d{4})$/.exec(typed);
  let day = typed;
  if (named) {
    // An unknown name gives month 0, which no day has.
    const month = MONTH_NAMES.findIndex((name) => name.startsWith(named[1])) + 1;
    day = `${named[3]}-${String(month).padStart(2, "0")}-${named[2].padStart(2, "0")}`;
  }
  // Years below 1000 are typing slips.
  return day.startsWith("0") ? "" : shiftIsoDay(day, 0);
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
