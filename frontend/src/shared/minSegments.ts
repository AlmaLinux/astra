// Keeps every value of a vertical bar chart visible: each segment shows at least a few pixels of
// its own colour, besides the gap its top border draws. The room comes from the largest segments of
// the column, so that the column still ends at its value; only a column too small for that grows.

import type { Plugin } from "chart.js";

const VISIBLE = 3;

interface Segment {
  x: number;
  y: number;
  base: number;
  height: number;
  options: { borderWidth?: number | { top?: number } };
}

export const minSegments: Plugin<"bar"> = {
  id: "minSegments",
  afterDatasetsUpdate(chart) {
    // The segments of each column from the line outwards, above and below it apart.
    const columns = new Map<string, Segment[]>();
    chart.data.datasets.forEach((dataset, datasetIndex) => {
      if (!chart.isDatasetVisible(datasetIndex)) {
        return;
      }
      (chart.getDatasetMeta(datasetIndex).data as unknown as Segment[]).forEach((segment, index) => {
        const value = dataset.data[index] as number;
        if (value) {
          const key = `${segment.x}:${Math.sign(value)}`;
          columns.set(key, [...(columns.get(key) ?? []), segment]);
        }
      });
    });

    for (const [key, segments] of columns) {
      // Pixel rows grow downwards.
      const direction = key.endsWith(":-1") ? 1 : -1;
      const least = segments.map(({ options: { borderWidth } }) =>
        VISIBLE + (typeof borderWidth === "object" ? borderWidth.top ?? 0 : 0),
      );
      const natural = segments.map(({ base, y }) => Math.abs(base - y));
      const sizes = natural.map((size, index) => Math.max(size, least[index]));
      let excess = sizes.reduce((sum, size, index) => sum + size - natural[index], 0);
      const spare = (index: number): number => sizes[index] - least[index];
      const largestFirst = [...sizes.keys()].sort((a, b) => spare(b) - spare(a));
      for (const index of largestFirst) {
        const taken = Math.min(excess, spare(index));
        sizes[index] -= taken;
        excess -= taken;
      }

      // Whole pixels, so that a thin segment is not smeared over two rows.
      let end = segments[0].base;
      let from = Math.round(end);
      segments.forEach((segment, index) => {
        end += direction * sizes[index];
        const to = Math.round(end);
        Object.assign(segment, { base: from, y: to, height: Math.abs(to - from) });
        from = to;
      });
    }
  },
};
