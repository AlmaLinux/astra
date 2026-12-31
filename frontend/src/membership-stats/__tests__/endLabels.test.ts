import { describe, expect, it, vi } from "vitest";

import { endLabels, spreadLabels } from "../endLabels";

/** What the plugin writes on a chart 500px wide whose plot ends at 404, a letter being 7px. */
function names(datasets: [string, number][]): string[] {
  const written: string[] = [];
  const chart = {
    width: 500,
    chartArea: { top: 0, right: 404, bottom: 200 },
    scales: { y: { getPixelForValue: () => 200 } },
    data: { datasets: datasets.map(([label, value]) => ({ label, data: [value] })) },
    getDatasetMeta: (index: number) => ({ data: [{ y: 100 - 40 * index }] }),
    options: { color: "#000" },
    ctx: {
      save: vi.fn(),
      restore: vi.fn(),
      measureText: (text: string) => ({ width: 7 * [...text].length }),
      fillText: (text: string) => written.push(text),
    },
  };
  (endLabels.afterDatasetsDraw as (chart: unknown) => void)(chart);
  return written;
}

describe("endLabels", () => {
  it("shortens a name that would run past the chart's edge, and keeps its number", () => {
    // 86px are left beside the plot: twelve letters.
    expect(names([["Platinum Strategic Founding Partnership", 1], ["Gold", 1200], ["Infrastructure", 1200]]))
      .toEqual(["Platinum… 1", "Gold 1,200", "Infra… 1,200"]);
  });
});

describe("spreadLabels", () => {
  it("leaves labels with room where they are", () => {
    expect(spreadLabels([150, 90, 20], 16, 0, 200)).toEqual([150, 90, 20]);
  });

  it("moves crowded labels apart, keeping their order, without leaving the plot", () => {
    // From the bottom of the stack up: the last two sit on top of each other at the plot's top.
    const spread = spreadLabels([120, 40, 12, 10], 16, 8, 200);

    expect(spread).toEqual([120, 40, 24, 8]);
  });

  it("starts above the plot's bottom edge", () => {
    expect(spreadLabels([199, 198], 16, 0, 200)).toEqual([199, 183]);
  });
});
