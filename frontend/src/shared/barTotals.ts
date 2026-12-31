// Writes each bar's total above it (stacked series count as one bar), so no bar has to be read
// off the axis. The chart's value axis needs `grace` to leave room for the tallest bar's number.

import { Chart as ChartJs, type Plugin } from "chart.js";

export const barTotals: Plugin<"bar"> = {
  id: "barTotals",
  afterDatasetsDraw(chart) {
    // Per column: the sum of the shown series and the top of the stack.
    const columns: Array<{ x: number; top: number; total: number }> = [];
    chart.data.datasets.forEach((dataset, datasetIndex) => {
      if (!chart.isDatasetVisible(datasetIndex)) {
        return;
      }
      chart.getDatasetMeta(datasetIndex).data.forEach((bar, index) => {
        const point = dataset.data[index];
        const value = typeof point === "number" ? point : (point as unknown as { y: number }).y;
        const column = columns[index] ?? { x: bar.x, top: bar.y, total: 0 };
        columns[index] = { x: column.x, top: Math.min(column.top, bar.y), total: column.total + value };
      });
    });

    const { ctx } = chart;
    ctx.save();
    ctx.font = `bold ${ChartJs.defaults.font.size}px ${ChartJs.defaults.font.family}`;
    ctx.fillStyle = chart.options.color as string;
    ctx.textAlign = "center";
    ctx.textBaseline = "bottom";
    for (const { x, top, total } of columns) {
      if (total > 0) {
        ctx.fillText(total.toLocaleString("en-US"), x, top - 2);
      }
    }
    ctx.restore();
  },
};
