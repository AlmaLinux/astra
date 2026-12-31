// Names the bands of a stacked area chart at their right ends: "Mirror 74". The chart needs
// `layout.padding.right` for the room; a name too long for it is shortened.

import { Chart as ChartJs, type Plugin } from "chart.js";

const LINE_HEIGHT = 16;

/**
 * Label positions, given from the bottom of the stack to its top (so from high pixel values to
 * low), moved apart by at least `gap` and kept between `top` and `bottom`.
 */
export function spreadLabels(wanted: number[], gap: number, top: number, bottom: number): number[] {
  const placed: number[] = [];
  wanted.forEach((y, index) => {
    placed.push(Math.min(y, index ? placed[index - 1] - gap : bottom));
  });
  // Those pushed past the top push the ones below them down again.
  for (let index = placed.length - 1; index >= 0; index--) {
    placed[index] = Math.max(placed[index], index === placed.length - 1 ? top : placed[index + 1] + gap);
  }
  return placed;
}

/** "Platinum… 1" where "Platinum Strategic 1" is wider than `room`; the number is always whole. */
function fitted(ctx: CanvasRenderingContext2D, name: string, value: string, room: number): string {
  let text = `${name} ${value}`;
  for (let length = name.length - 1; length > 0 && ctx.measureText(text).width > room; length--) {
    text = `${name.slice(0, length).trimEnd()}… ${value}`;
  }
  return text;
}

export const endLabels: Plugin<"line"> = {
  id: "endLabels",
  afterDatasetsDraw(chart) {
    let below = chart.scales.y.getPixelForValue(0);
    const labels: { name: string; value: string; y: number }[] = [];
    chart.data.datasets.forEach((dataset, datasetIndex) => {
      const last = chart.getDatasetMeta(datasetIndex).data.at(-1);
      const value = (dataset.data as number[]).at(-1);
      if (last && value) {
        labels.push({ name: dataset.label ?? "", value: value.toLocaleString("en-US"), y: (last.y + below) / 2 });
      }
      below = last?.y ?? below;
    });

    const { ctx, chartArea } = chart;
    const places = spreadLabels(labels.map(({ y }) => y), LINE_HEIGHT, chartArea.top, chartArea.bottom);
    ctx.save();
    ctx.font = `bold ${ChartJs.defaults.font.size}px ${ChartJs.defaults.font.family}`;
    ctx.fillStyle = chart.options.color as string;
    ctx.textBaseline = "middle";
    const left = chartArea.right + 10;
    labels.forEach(({ name, value }, index) =>
      ctx.fillText(fitted(ctx, name, value, chart.width - left), left, places[index]),
    );
    ctx.restore();
  },
};
