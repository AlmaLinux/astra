import { describe, expect, it } from "vitest";

import { chartOptions } from "../chartConfigs";
import { bucketLabels } from "../words";

// A letter is 6px wide.
const measureText = (label: string) => ({ width: 6 * label.length });

/** The labels written under an axis `width` pixels wide, each with the index of its bucket. */
function written(
  bucket: "day" | "week" | "month",
  starts: string[],
  width: number,
  { phone = false, bars = false }: { phone?: boolean; bars?: boolean } = {},
): [number, string][] {
  const buckets = starts.map((start) => ({ start }) as never);
  const options = chartOptions(
    { at: (step) => bucketLabels({ bucket, buckets }, { bars, step }), months: bucket === "month" },
    phone,
    { bars },
  );
  const scale = { width, ctx: { save() {}, restore() {}, measureText } };
  const callback = (options.scales!.x!.ticks as unknown as { callback: (value: number, index: number) => string }).callback;
  return starts
    .map((_, index): [number, string] => [index, callback.call(scale, index, index)])
    .filter(([, label]) => label);
}

/** `count` months from `year`-`month`. */
function months(year: number, month: number, count: number): string[] {
  return Array.from({ length: count }, (_, index) =>
    new Date(Date.UTC(year, month - 1 + index, 1)).toISOString().slice(0, 10));
}

function weeks(first: string, count: number): string[] {
  return Array.from({ length: count }, (_, index) =>
    new Date(Date.parse(first) + index * 7 * 86_400_000).toISOString().slice(0, 10));
}

const labels = (ticks: [number, string][]) => ticks.map(([, label]) => label);

describe("the labels under a time axis", () => {
  it("keeps every third month of a year on a phone, with each year where it begins to show", () => {
    expect(labels(written("month", months(2026, 9, 12), 320, { phone: true }))).toEqual(["Sep 26", "Dec", "Mar 27", "Jun"]);
  });

  it("writes every month where there is room", () => {
    expect(written("month", months(2026, 9, 12), 900)).toHaveLength(12);
  });

  it.each([13, 30, 54, 96])("leaves out %i months in even steps of a year, and names every year shown", (count) => {
    for (const width of [280, 450, 700, 1000]) {
      for (const bars of [false, true]) {
        const starts = months(2019, 7, count);
        const ticks = written("month", starts, width, { bars });
        const step = ticks[1][0] - ticks[0][0];
        expect([1, 2, 3, 4, 6, 12, 24, 36, 48]).toContain(step);
        expect(ticks.map(([index]) => index)).toEqual(ticks.map((_, position) => position * step));
        let year = "";
        for (const [index, label] of ticks) {
          const its = starts[index].slice(2, 4);
          expect(label.endsWith(` ${its}`), `${label} at ${width}`).toBe(its !== year);
          year = its;
        }
        // Neighbours don't touch.
        const spacing = width / (bars ? count : count - 1);
        ticks.slice(1).forEach(([index, label], position) => {
          const [before, previous] = ticks[position];
          expect((index - before) * spacing).toBeGreaterThan(3 * (label.length + previous.length));
        });
      }
    }
  });

  it.each(["day", "week"] as const)("shows the year of a %s period that crosses New Year", (bucket) => {
    const starts = bucket === "week"
      ? weeks("2026-10-05", 20)
      : Array.from({ length: 30 }, (_, index) =>
          new Date(Date.UTC(2026, 11, 17 + index)).toISOString().slice(0, 10));
    const ticks = written(bucket, starts, 400);
    const dated = ticks.filter(([, label]) => /, \d{4}$/.test(label));

    expect(dated.map(([index]) => index)).toEqual([0, ticks.find(([index]) => starts[index] >= "2027")![0]]);
    expect(dated.map(([, label]) => label.slice(-4))).toEqual(["2026", "2027"]);
  });

  it("writes no label that would run past the end of the axis", () => {
    // The thirtieth of every seventh day would stand 1/29 of the axis from its end.
    const starts = Array.from({ length: 30 }, (_, index) =>
      new Date(Date.UTC(2026, 11, 15 + index)).toISOString().slice(0, 10));

    for (const bars of [false, true]) {
      for (const [index, label] of written("day", starts, 260, { bars })) {
        const centre = bars ? (index + 0.5) * (260 / 30) : index * (260 / 29);
        // The last bucket's own label is given room by the chart.
        if (index < 29) {
          expect(centre + measureText(label).width / 2, label).toBeLessThanOrEqual(260);
        }
      }
    }
  });

  it("writes no year on the days of one year", () => {
    expect(labels(written("week", weeks("2026-10-05", 8), 900)).join(" ")).not.toContain("2026");
  });
});
