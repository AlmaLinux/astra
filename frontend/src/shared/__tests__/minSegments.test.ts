import { describe, expect, it } from "vitest";

import { minSegments } from "../minSegments";

interface Bar {
  x: number;
  y: number;
  base: number;
  height: number;
  options: { borderWidth: number | { top: number } };
}

/**
 * The bars of a chart whose value axis gives one unit `unit` pixels above or below 300, with a
 * gap of 2px on every segment that has another on it. Columns are given bottom to top.
 */
function drawn(columns: number[][], unit: number): Bar[][] {
  const series = columns[0].length;
  const datasets = Array.from({ length: series }, (_, index) => columns.map((values) => values[index]));
  const bars = datasets.map((values, index) =>
    values.map((value, column): Bar => {
      const below = columns[column].slice(0, index).reduce((sum, each) => sum + each, 0);
      const above = columns[column].slice(index + 1).some((each) => each !== 0);
      const base = 300 - below * unit;
      return {
        x: 100 * column,
        base,
        y: base - value * unit,
        height: Math.abs(value * unit),
        options: { borderWidth: { top: above ? 2 : 0 } },
      };
    }),
  );
  const chart = {
    data: { datasets: datasets.map((data) => ({ data })) },
    getDatasetMeta: (index: number) => ({ data: bars[index] }),
    isDatasetVisible: () => true,
  };
  (minSegments.afterDatasetsUpdate as (chart: unknown) => void)(chart);
  return columns.map((_, column) => bars.map((each) => each[column]));
}

/** The pixels of its own colour each segment with a value shows. */
function coloured(column: Bar[]): number[] {
  return column
    .filter((bar) => bar.base !== bar.y)
    .map((bar) => Math.abs(bar.base - bar.y) - (bar.options.borderWidth as { top: number }).top);
}

/** Every segment starts where the one below it ends. */
function expectStacked(column: Bar[]): void {
  const shown = column.filter((bar) => bar.base !== bar.y);
  shown.slice(1).forEach((bar, index) => expect(bar.base).toBe(shown[index].y));
}

describe("minSegments", () => {
  it.each([[[96, 1]], [[95, 2]], [[1, 96]], [[96, 1, 0, 0]], [[50, 1, 45, 1]]])(
    "shows every value of %j, taking the room from the large ones",
    (values) => {
      const [column] = drawn([values], 1.9);

      for (const pixels of coloured(column)) {
        expect(pixels).toBeGreaterThanOrEqual(3);
      }
      expectStacked(column);
      const top = column.filter((bar) => bar.base !== bar.y).at(-1)!.y;
      expect(Math.abs(top - (300 - 97 * 1.9))).toBeLessThanOrEqual(0.5);
    },
  );

  it.each([[[1, 1, 1, 1]], [[1, 1]], [[1]]])("lets a column too small for %j grow", (values) => {
    const [column] = drawn([values], 1.9);

    expect(coloured(column)).toEqual(values.map(() => 3));
    expectStacked(column);
  });

  it("leaves bars with room, and what has no value, as they are", () => {
    const [column, empty] = drawn([[10, 20], [0, 0]], 2);

    expect(column.map(({ base, y }) => [base, y])).toEqual([[300, 280], [280, 240]]);
    expect(empty.map(({ base, y }) => base - y)).toEqual([0, 0]);
  });

  it("grows a small bar below the line downwards", () => {
    const [column] = drawn([[-1]], 0.5);

    expect(column.map(({ base, y }) => [base, y])).toEqual([[300, 303]]);
  });
});
