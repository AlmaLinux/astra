import { describe, expect, it, vi } from "vitest";

import { barTotals } from "../barTotals";

// The parts of a drawn chart the plugin reads: per dataset, its values and where each bar's top is.
function drawnChart(datasets: Array<{ values: number[]; tops: number[]; hidden?: boolean }>) {
  const written: Array<[string, number, number]> = [];
  const chart = {
    data: { datasets: datasets.map((dataset) => ({ data: dataset.values.map((y, x) => ({ x, y })) })) },
    getDatasetMeta: (index: number) => ({ data: datasets[index].tops.map((y, column) => ({ x: 100 * column, y })) }),
    isDatasetVisible: (index: number) => !datasets[index].hidden,
    options: { color: "#000" },
    ctx: {
      save: vi.fn(),
      restore: vi.fn(),
      fillText: (text: string, x: number, y: number) => written.push([text, x, y]),
    },
  };
  (barTotals.afterDatasetsDraw as (chart: unknown) => void)(chart);
  return written;
}

describe("barTotals", () => {
  it("writes each bar's total above it, and nothing where there is no bar", () => {
    const written = drawnChart([
      { values: [263, 0, 50], tops: [20, 300, 200] },
      { values: [2, 0, 7], tops: [18, 300, 190] },
    ]);

    expect(written.map(([text, x]) => [text, x])).toEqual([["265", 0], ["57", 200]]);
    // Above the top of the stack.
    expect(written[0][2]).toBeLessThan(18);
  });

  it("writes large totals with commas", () => {
    expect(drawnChart([{ values: [1234], tops: [20] }]).map(([text]) => text)).toEqual(["1,234"]);
  });

  it("leaves out the series switched off in the legend", () => {
    const written = drawnChart([
      { values: [263], tops: [20] },
      { values: [2], tops: [300], hidden: true },
    ]);

    expect(written.map(([text]) => text)).toEqual(["263"]);
  });
});
