import { describe, expect, it } from "vitest";

import type { RenewalsPayload, TodayPayload } from "../payloads";
import {
  applicantLine,
  bucketLabels,
  bucketTitle,
  committeeLine,
  duration,
  endingLine,
  importedLine,
  levelName,
  membersLine,
  percent,
  rangeWords,
  renewalsSentence,
  sinceHeading,
} from "../words";
import { renewalsInJune2027, renewalsPayload } from "./mockupPayloads";

describe("tile lines", () => {
  it.each([
    [294, 286, "8 more than 30 days ago"],
    [283, 286, "3 fewer than 30 days ago"],
    [286, 286, "As many as 30 days ago"],
    [4286, 3000, "1,286 more than 30 days ago"],
  ])("compares %i members with %i a month ago", (total, before, line) => {
    expect(membersLine({ total, total_30_days_ago: before })).toBe(line);
  });

  it.each([
    [{ count: 33, over_14_days: 12, oldest_days: 41 }, "12 for more than 2 weeks, the oldest for 41 days"],
    [{ count: 3, over_14_days: 0, oldest_days: 9 }, "The oldest for 9 days"],
    [{ count: 1, over_14_days: 0, oldest_days: 1 }, "The oldest for 1 day"],
    [{ count: 0, over_14_days: 0, oldest_days: null }, "Nobody is waiting"],
    [{ count: 1, over_14_days: 0, oldest_days: 0 }, "The oldest since today"],
  ] satisfies [TodayPayload["waiting_for_committee"], string][])("says how long requests wait: %j", (waiting, line) => {
    expect(committeeLine(waiting)).toBe(line);
  });

  it.each([
    [[], "Nobody was asked"],
    [[0], "Asked today"],
    [[1], "Asked 1 day ago"],
    [[5], "Asked 5 days ago"],
    [[5, 19], "Asked 5 and 19 days ago"],
    [[0, 19], "Asked today and 19 days ago"],
    [[0, 0], "Asked today"],
    [[5, 5, 5], "Asked 5 days ago"],
    [[5, 9, 41], "Asked 5 to 41 days ago"],
    [[0, 9, 41], "Asked today to 41 days ago"],
    [[0, 0, 1], "Asked today to 1 day ago"],
  ])("says when the applicants were asked: %j", (days, line) => {
    expect(applicantLine(days)).toBe(line);
  });

  it.each([
    [101, 14, "14 have asked to renew, 87 haven't"],
    [2, 1, "1 has asked to renew, 1 hasn't"],
    [7, 7, "All have asked to renew"],
    [7, 0, "Nobody has asked to renew yet"],
    [0, 0, null],
  ])("says who of %i ending has asked to renew (%i)", (count, renewal_requested, line) => {
    expect(endingLine({ days: 90, count, renewal_requested })).toBe(line);
  });
});

function renewals(totals: number[], usual: number | null): RenewalsPayload {
  return {
    ...renewalsPayload,
    usual_decisions_per_month: usual,
    months: renewalsPayload.months.map((month, index) => ({
      ...month,
      asked: 0,
      not_yet: totals[index] ?? 0,
    })),
  };
}

describe("the sentence above the renewals", () => {
  it("names the two largest months with twice the usual decisions, in calendar order", () => {
    expect(renewalsSentence(renewalsPayload)).toEqual({
      lead: "97 memberships end in March and 87 in May.",
      rest: ["The committee usually decides about 13 requests a month."],
    });
    // Three months qualify; the two largest are named, the earlier one first.
    expect(renewalsSentence(renewals([30, 40, 90], 13))?.lead).toBe("40 memberships end in February and 90 in March.");
  });

  it("names one peak, or the busiest month when there is none", () => {
    expect(renewalsSentence(renewals([0, 0, 26], 13))?.lead).toBe("26 memberships end in March.");
    expect(renewalsSentence(renewals([0, 0, 25, 0, 0, 0, 1], 13))?.lead).toBe(
      "The most memberships end in March: 25.",
    );
    expect(renewalsSentence(renewals([1], 1))).toEqual({
      lead: "The most memberships end in January: 1.",
      rest: ["The committee usually decides about 1 request a month."],
    });
  });

  it("measures against the average month and leaves the committee out while its usual number is unknown", () => {
    // 36 over 12 months: a peak needs 6.
    expect(renewalsSentence(renewals([6, 5, 5, 5, 5, 5, 5], null))).toEqual({
      lead: "6 memberships end in January.",
      rest: [],
    });
    expect(renewalsSentence(renewals([1, 0, 1], null))?.lead).toBe("1 membership ends in January and 1 in March.");
  });

  it("says nothing about a usual number of none, and takes the average month for a peak", () => {
    // 36 over 12 months: a peak needs 6, so the months of 5 are none.
    expect(renewalsSentence(renewals([6, 5, 5, 5, 5, 5, 5], 0))).toEqual({
      lead: "6 memberships end in January.",
      rest: [],
    });
  });

  it("names only the renewals that still wait when nothing is coming and no term has run out renewed or ended", () => {
    const waiting = { ...renewalsInJune2027, ran_out: { renewed: 0, ended: 0, asked: 2, asked_months: ["2027-05"] } };
    const months = waiting.months.map((month) => ({ ...month, asked: month.month === "2027-05" ? 2 : 0, not_yet: 0, renewed: 0, ended: 0 }));

    expect(renewalsSentence({ ...waiting, months })).toEqual({
      lead: "2 May renewals still wait for the committee.",
      rest: [],
    });
  });

  it.each([
    // The twelve months may start in a coming one, and then run past the next of its name.
    [
      [["2027-02", 1], ["2027-11", 40], ["2027-12", 30]],
      "40 memberships end in November and 30 in December 2027.",
    ],
    [[["2027-12", 40]], "40 memberships end in December 2027."],
    [[["2028-01", 40], ["2028-02", 30]], "40 memberships end in January 2028 and 30 in February 2028."],
  ] satisfies [[string, number][], string][])("names the year of a month a year or more ahead: %j", (ending, lead) => {
    const months = ending.map(([month, not_yet]) => ({ month, renewed: 0, ended: 0, asked: 0, not_yet }));

    expect(renewalsSentence({ ...renewalsPayload, today: "2026-12-31", usual_decisions_per_month: 10, months })?.lead)
      .toBe(lead);
  });

  it("names the year of a busiest month a year or more ahead", () => {
    const months = [{ month: "2027-12", renewed: 0, ended: 0, asked: 0, not_yet: 2 }];

    expect(renewalsSentence({ ...renewalsPayload, today: "2026-12-31", months })?.lead)
      .toBe("The most memberships end in December 2027: 2.");
  });

  it("tells the renewal rate once terms have run out", () => {
    expect(renewalsSentence(renewalsInJune2027)).toEqual({
      lead: "82% of the memberships that ended since March were renewed.",
      rest: ["34 members left, and 7 May renewals still wait for the committee."],
    });
  });

  it.each([
    [{ renewed: 1, ended: 1, asked: 0, asked_months: [] }, "1 member left."],
    [{ renewed: 3, ended: 0, asked: 1, asked_months: ["2027-05"] }, "1 May renewal still waits for the committee."],
    [{ renewed: 3, ended: 0, asked: 9, asked_months: ["2027-03", "2027-05"] }, "9 renewals still wait for the committee."],
    [{ renewed: 3, ended: 2, asked: 9, asked_months: ["2027-03", "2027-05"] }, "2 members left, and 9 renewals still wait for the committee."],
  ])("says who left and what waits: %j", (ran_out, part) => {
    expect(renewalsSentence({ ...renewalsInJune2027, ran_out })?.rest).toEqual([part]);
  });

  it("leaves that part out when nobody left or waits, and adds a coming peak", () => {
    const sentence = renewalsSentence({
      ...renewalsInJune2027,
      ran_out: { renewed: 10, ended: 0, asked: 0, asked_months: [] },
      months: renewalsInJune2027.months.map((month) => (month.month === "2027-07" ? { ...month, not_yet: 40 } : month)),
    });

    expect(sentence).toEqual({
      lead: "100% of the memberships that ended since March were renewed.",
      rest: ["52 memberships end in July."],
    });
  });
});

describe("other words", () => {
  it.each([
    [1, "1 hour"],
    [47, "47 hours"],
    [48, "2 days"],
    [216, "9 days"],
    [503, "21 days"],
    [504, "3 weeks"],
    [672, "4 weeks"],
    [144, "6 days"],
    // The hours are whole ones, so none means under one.
    [0, "1 hour"],
  ])("writes %i hours as %s", (hours, words) => {
    expect(duration(hours)).toBe(words);
  });

  it.each([
    [11, 97, "11%"],
    [860, 4357, "20%"],
    [1, 1000, "less than 1%"],
    [0, 97, "0%"],
    [0, 0, "0%"],
    [97, 97, "100%"],
  ])("writes %i of %i as %s", (part, total, words) => {
    expect(percent(part, total)).toBe(words);
  });

  it.each([
    [200, ["2026-03", "2026-05"], "Without the 200 members imported in March and May."],
    [1, ["2025-11"], "Without the 1 member imported in November 2025."],
    [3, ["2025-11", "2025-12"], "Without the 3 members imported in November and December 2025."],
    [1200, ["2025-12", "2026-01", "2026-03"], "Without the 1,200 members imported in December 2025, January and March."],
    [0, [], null],
  ])("says how many imports the chart leaves out: %i", (count, months, line) => {
    expect(importedLine({ count, months }, "2026-12-31")).toBe(line);
  });

  it.each([
    [5, ["2026-03", "2026-05"], "Without the 5 sponsors imported in March and May."],
    [1, ["2026-03"], "Without the 1 sponsor imported in March."],
    [2, ["2025-11"], "Without the 2 sponsors imported in November 2025."],
    [0, [], null],
  ])("says the same of imported sponsors: %i", (count, months, line) => {
    expect(importedLine({ count, months }, "2026-12-31", "sponsor")).toBe(line);
  });

  it.each([
    ["month", "365", "2026-03-01", "2026-12-31", "Joined and left since March"],
    ["month", "365", "2025-07-01", "2026-12-31", "Joined and left since July 2025"],
    ["week", "90", "2026-11-02", "2026-12-31", "Joined and left since Nov 2"],
    ["day", "custom", "2025-12-20", "2026-12-31", "Joined and left since Dec 20, 2025"],
    ["month", "all", "2025-03-01", "2026-12-31", "Joined and left since the start"],
    // A period that ends in the past does not run "since" its first day.
    ["week", "custom", "2026-03-02", "2026-05-31", "Joined and left"],
  ] as const)("heads the levels' changes (%s, %s, from %s)", (bucket, preset, from, to, heading) => {
    expect(sinceHeading({ bucket, from, to }, preset, "2026-12-31")).toBe(heading);
  });

  it.each([
    ["month", "2026-04-01", "April 2026", "End of April 2026"],
    ["week", "2026-11-02", "Week of Nov 2, 2026", "End of the week of Nov 2, 2026"],
    ["day", "2026-11-02", "Nov 2, 2026", "End of Nov 2, 2026"],
  ] as const)("titles a %s bucket", (bucket, start, during, end) => {
    expect(bucketTitle(bucket, start)).toBe(during);
    expect(bucketTitle(bucket, start, { end: true })).toBe(end);
  });
});

describe("month labels under bars", () => {
  const months = (...starts: string[]) => ({ bucket: "month" as const, buckets: starts.map((start) => ({ start }) as never) });

  it("carry no year within one year, and one where a year begins otherwise", () => {
    expect(bucketLabels(months("2026-03-01", "2026-04-01"), { bars: true })).toEqual(["Mar", "Apr"]);
    expect(bucketLabels(months("2025-12-01", "2026-01-01"), { bars: true })).toEqual(["Dec 25", "Jan 26"]);
    expect(bucketLabels(months("2026-03-01", "2026-04-01"))).toEqual(["Mar 26", "Apr"]);
  });
});

describe("chart summaries", () => {
  it.each([
    ["month", "2026-03-01", "2026-12-31", "March to December 2026", "in December"],
    ["month", "2025-11-01", "2026-02-28", "November 2025 to February 2026", "in February"],
    ["month", "2026-12-01", "2026-12-31", "December 2026", "in December"],
    ["week", "2026-10-03", "2026-12-31", "Oct 3 to Dec 31, 2026", "on Dec 31"],
  ] as const)("name the range of %s buckets from %s to %s", (bucket, from, to, span, at) => {
    expect(rangeWords(bucket, from, to)).toEqual({ span, at });
  });

  it("call a sponsor level by its name alone", () => {
    expect(["Platinum Sponsor", "Friends of Alma"].map(levelName)).toEqual(["Platinum", "Friends of Alma"]);
  });
});
