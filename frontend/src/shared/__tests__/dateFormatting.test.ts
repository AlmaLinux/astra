import { describe, expect, it } from "vitest";

import {
  formatMembershipTimestamp,
  formatPreciseDateTime,
  formatRelativeAgo,
  formatUtcDate,
  formatUtcDateTime,
  formatUtcDateTime12h,
  shiftIsoDay,
} from "../dateFormatting";

function expectedLocalTimestamp(value: string): string {
  const parsed = new Date(value);
  const year = String(parsed.getFullYear());
  const month = String(parsed.getMonth() + 1).padStart(2, "0");
  const day = String(parsed.getDate()).padStart(2, "0");
  const hour = String(parsed.getHours()).padStart(2, "0");
  const minute = String(parsed.getMinutes()).padStart(2, "0");
  const timezoneOffsetMinutes = -parsed.getTimezoneOffset();
  const offsetSign = timezoneOffsetMinutes >= 0 ? "+" : "-";
  const absoluteOffsetMinutes = Math.abs(timezoneOffsetMinutes);
  const offsetHours = String(Math.floor(absoluteOffsetMinutes / 60)).padStart(2, "0");
  const offsetMinutes = String(absoluteOffsetMinutes % 60).padStart(2, "0");

  return `${year}-${month}-${day} ${hour}:${minute} UTC${offsetSign}${offsetHours}:${offsetMinutes}`;
}

describe("formatUtcDateTime", () => {
  it("converts any offset to UTC before labelling the time UTC", () => {
    expect(formatUtcDateTime("2026-04-01T01:30:00+02:00")).toBe("2026-03-31 23:30 UTC");
    expect(formatUtcDateTime("2026-04-01T12:30:00Z")).toBe("2026-04-01 12:30 UTC");
  });

  it("includes seconds on request", () => {
    expect(formatUtcDateTime("2026-04-01T12:30:45.123-05:00", { seconds: true })).toBe("2026-04-01 17:30:45 UTC");
  });

  it("returns an empty string for missing or invalid values", () => {
    expect(formatUtcDateTime("not-a-date")).toBe("");
    expect(formatUtcDateTime(null)).toBe("");
  });
});

describe("formatMembershipTimestamp", () => {
  it("matches the membership request timestamp format with an explicit UTC offset", () => {
    expect(formatMembershipTimestamp("2026-04-26T10:00:00+00:00")).toBe(expectedLocalTimestamp("2026-04-26T10:00:00+00:00"));
  });

  it("returns an empty string for invalid values", () => {
    expect(formatMembershipTimestamp("not-a-date")).toBe("");
    expect(formatMembershipTimestamp(null)).toBe("");
  });
});

describe("formatUtcDate", () => {
  it("formats the UTC calendar date as short month, day, comma, year", () => {
    expect(formatUtcDate("2026-03-06T23:00:00Z")).toBe("Mar 6, 2026");
    expect(formatUtcDate("2026-03-07T00:30:00+02:00")).toBe("Mar 6, 2026");
    expect(formatUtcDate("2026-11-18")).toBe("Nov 18, 2026");
  });

  it("returns an empty string for invalid values", () => {
    expect(formatUtcDate("not-a-date")).toBe("");
    expect(formatUtcDate(null)).toBe("");
  });
});

describe("formatPreciseDateTime", () => {
  it("uses the shared date style in the viewer's timezone", () => {
    expect(formatPreciseDateTime("2026-03-06T23:30:00Z", "Europe/Paris")).toBe("Mar 7, 2026 00:30 (Europe/Paris)");
  });
});

describe("formatUtcDateTime12h", () => {
  it("uses the shared date style with a 12-hour UTC time", () => {
    expect(formatUtcDateTime12h("2026-03-06T14:05:00Z")).toBe("Mar 6, 2026, 2:05 p.m.");
    expect(formatUtcDateTime12h("2026-03-06T00:00:00Z")).toBe("Mar 6, 2026, midnight");
    expect(formatUtcDateTime12h("2026-03-06T12:00:00Z")).toBe("Mar 6, 2026, noon");
    expect(formatUtcDateTime12h(null)).toBe("");
  });
});

describe("shiftIsoDay", () => {
  it("moves an ISO day across month and year boundaries", () => {
    expect(shiftIsoDay("2026-03-01", -1)).toBe("2026-02-28");
    expect(shiftIsoDay("2026-12-31", 1)).toBe("2027-01-01");
    expect(shiftIsoDay("2026-03-06", 0)).toBe("2026-03-06");
  });

  it("returns an empty string for anything but a real ISO day", () => {
    expect(shiftIsoDay("2026-02-30", 0)).toBe("");
    expect(shiftIsoDay("2026-2-3", 0)).toBe("");
    expect(shiftIsoDay("oct", 1)).toBe("");
  });
});

describe("formatRelativeAgo", () => {
  const now = Date.parse("2026-03-06T12:00:00Z");

  it("counts whole minutes, hours, or days with the right plural", () => {
    expect(formatRelativeAgo("2026-03-06T11:59:30Z", now)).toBe("1 minute ago");
    expect(formatRelativeAgo("2026-03-06T10:00:00Z", now)).toBe("2 hours ago");
    expect(formatRelativeAgo("2026-03-05T12:00:00Z", now)).toBe("1 day ago");
  });

  it("returns an empty string for invalid values", () => {
    expect(formatRelativeAgo(null, now)).toBe("");
    expect(formatRelativeAgo("not-a-date", now)).toBe("");
  });
});
