import { afterEach, describe, expect, it, vi } from "vitest";

import {
  formatPreciseDateTime,
  formatRelativeAgo,
  formatUtcDate,
  formatUtcDateTime,
  localTimeNote,
  localWindowNotes,
  parseTypedDay,
  shiftIsoDay,
} from "../dateFormatting";

describe("formatUtcDateTime", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("uses the shared date style with a 24-hour time and the zone", () => {
    expect(formatUtcDateTime("2026-12-27T12:28:59Z")).toBe("Dec 27, 2026, 12:28 UTC");
    expect(formatUtcDateTime("2026-03-06T14:05:00Z")).toBe("Mar 6, 2026, 14:05 UTC");
    expect(formatUtcDateTime("2026-03-06T00:00:00Z")).toBe("Mar 6, 2026, 00:00 UTC");
    expect(formatUtcDateTime("2026-03-06T12:00:00Z")).toBe("Mar 6, 2026, 12:00 UTC");
  });

  it("shows the UTC day and time, whatever the browser's zone", () => {
    // UTC+14: the browser is already on April 2.
    vi.stubEnv("TZ", "Pacific/Kiritimati");
    expect(new Date("2026-04-01T12:30:00Z").getDate()).toBe(2);

    expect(formatUtcDateTime("2026-04-01T12:30:00Z")).toBe("Apr 1, 2026, 12:30 UTC");
    expect(formatUtcDateTime("2026-04-01T01:30:00+02:00")).toBe("Mar 31, 2026, 23:30 UTC");
  });

  it("includes seconds on request", () => {
    expect(formatUtcDateTime("2026-04-01T12:30:45.123-05:00", { seconds: true })).toBe("Apr 1, 2026, 17:30:45 UTC");
  });

  it("returns an empty string for missing or invalid values", () => {
    expect(formatUtcDateTime("not-a-date")).toBe("");
    expect(formatUtcDateTime("")).toBe("");
    expect(formatUtcDateTime(null)).toBe("");
    expect(formatUtcDateTime(undefined)).toBe("");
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
    expect(formatPreciseDateTime("2026-03-06T23:30:00Z", "Europe/Paris")).toBe("Mar 7, 2026, 00:30 (Europe/Paris)");
    expect(formatPreciseDateTime(null, "Europe/Paris")).toBe("");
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

describe("parseTypedDay", () => {
  it("reads the ISO form and the form the UI shows", () => {
    expect(parseTypedDay("2026-11-02")).toBe("2026-11-02");
    expect(parseTypedDay("Nov 2, 2026")).toBe("2026-11-02");
    expect(parseTypedDay("  november 2 2026 ")).toBe("2026-11-02");
    expect(parseTypedDay("Sept. 30, 2026")).toBe("2026-09-30");
    expect(parseTypedDay("Feb 29, 2028")).toBe("2028-02-29");
  });

  it("refuses days that don't exist and anything else", () => {
    for (const text of ["", "soon", "Feb 29, 2027", "2027-02-29", "Nov 31, 2026", "No 2, 2026", "Novem 2, 26",
      "Nov 2", "11/02/2026", "2026-11-2", "Movember 2, 2026"]) {
      expect(parseTypedDay(text), text).toBe("");
    }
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

describe("localTimeNote", () => {
  it("says the time of a UTC input value in the given zone", () => {
    expect(localTimeNote("2026-12-31T10:00", "Europe/Berlin")).toBe("11:00 your time (Europe/Berlin)");
  });

  it("adds the date when it is another day there", () => {
    expect(localTimeNote("2026-12-31T10:00", "Pacific/Kiritimati")).toBe("Jan 1, 2027, 00:00 your time (Pacific/Kiritimati)");
    expect(localTimeNote("2027-01-01T05:00", "Pacific/Pago_Pago")).toBe("Dec 31, 2026, 18:00 your time (Pacific/Pago_Pago)");
  });

  it("reads the API's timestamps by their own offset", () => {
    expect(localTimeNote("2026-12-31T10:00:00+00:00", "Europe/Berlin")).toBe("11:00 your time (Europe/Berlin)");
    expect(localTimeNote("2026-12-31T12:00:00.123456+02:00", "Europe/Berlin")).toBe("11:00 your time (Europe/Berlin)");
    expect(localTimeNote("2026-12-31T10:00:00Z", "Europe/Berlin")).toBe("11:00 your time (Europe/Berlin)");
  });

  it("names the two ends of a window, leaving out one that reads as in UTC", () => {
    expect(localWindowNotes("2027-03-01T10:00:00+00:00", "2027-04-01T10:00:00+00:00", "Europe/Berlin")).toEqual([
      "Start: 11:00 your time (Europe/Berlin)",
      "End: 12:00 your time (Europe/Berlin)",
    ]);
    expect(localWindowNotes("2027-03-01T10:00:00+00:00", "2027-04-01T10:00:00+00:00", "Europe/London")).toEqual([
      "End: 11:00 your time (Europe/London)",
    ]);
  });

  it("follows the zone's summer time change", () => {
    expect(localTimeNote("2027-03-28T00:30", "Europe/Berlin")).toBe("01:30 your time (Europe/Berlin)");
    expect(localTimeNote("2027-03-28T01:30", "Europe/Berlin")).toBe("03:30 your time (Europe/Berlin)");
  });

  it("says nothing where the clock reads as in UTC", () => {
    expect(localTimeNote("2026-12-31T10:00", "UTC")).toBe("");
    expect(localTimeNote("2027-01-15T10:00", "Europe/London")).toBe("");
    expect(localTimeNote("2027-07-15T10:00", "Europe/London")).toBe("11:00 your time (Europe/London)");
    expect(localTimeNote("", "Europe/Berlin")).toBe("");
  });
});
