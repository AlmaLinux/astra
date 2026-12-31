import { describe, expect, it } from "vitest";

import { periodSummary } from "../periodSummary";

describe("periodSummary", () => {
  const summary = periodSummary(0.47);

  it("estimates the requests and warns below 90 days", () => {
    expect(summary(60)).toBe("60 days, about 28 requests. Periods this short mostly show chance.");
    expect(summary(89)).toBe("89 days, about 42 requests. Periods this short mostly show chance.");
    expect(summary(90)).toBe("90 days, about 42 requests.");
  });

  it("uses the singular for one day and one request", () => {
    expect(periodSummary(1)(1)).toBe("1 day, about 1 request. Periods this short mostly show chance.");
  });

  it("writes large numbers with commas", () => {
    expect(periodSummary(2)(1461)).toBe("1,461 days, about 2,922 requests.");
  });

  it("says only the days without the rate", () => {
    expect(periodSummary(null)(60)).toBe("60 days. Periods this short mostly show chance.");
    expect(periodSummary(null)(365)).toBe("365 days.");
  });
});
