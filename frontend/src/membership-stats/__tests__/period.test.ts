import { describe, expect, it } from "vitest";

import { parsePeriod, periodLabel, periodQuery } from "../period";

describe("the period in the page's address", () => {
  it.each(["", "?days=90", "?days=all", "?from=2026-11-02&to=2026-12-31", "?from=2026-12-31&to=2026-12-31"])(
    "reads back what it writes: %j",
    (query) => {
      expect(periodQuery(parsePeriod(query))).toBe(query);
    },
  );

  it.each([
    "?days=30",
    "?days=180",
    "?days=365",
    "?days=bogus",
    "?from=2026-11-02",
    "?to=2026-11-02",
    "?from=2026-12-31&to=2026-11-02",
    "?from=2026-02-30&to=2026-03-02",
    "?from=Nov+2,+2026&to=2026-12-31",
  ])("shows 12 months for %j", (query) => {
    expect(parsePeriod(query)).toEqual({ days: "365" });
  });

  it("writes the dates on the button, with both years only when they differ", () => {
    expect(periodLabel("2026-11-02", "2026-12-31")).toBe("Nov 2 to Dec 31, 2026");
    expect(periodLabel("2025-11-02", "2026-01-05")).toBe("Nov 2, 2025 to Jan 5, 2026");
  });
});
