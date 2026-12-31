// What the page's Chart.js charts share. Legends, tips and hovering are the page's own.

import { Chart as ChartJs, type ChartOptions, type Scale } from "chart.js";

import type { PeriodPayload } from "./payloads";
import { bucketLabels } from "./words";

export interface Series {
  label: string;
  color: string;
  data: number[];
}

/** The labels under a time axis. */
export interface TimeAxis {
  // One per bucket, "" for those left out when every `step`th is written.
  at: (step: number) => string[];
  // Whether a bucket is a month: months are left out in steps that fit a year.
  months: boolean;
}

/** The axis of a chart over time. */
export function bucketAxis(
  data: Pick<PeriodPayload, "bucket" | "buckets"> | null,
  { bars = false }: { bars?: boolean } = {},
): TimeAxis {
  return {
    at: (step) => (data ? bucketLabels(data, { bars, step }) : []),
    months: data?.bucket === "month",
  };
}

// The least room between two labels.
const GAP = 8;
// A phone writes every third month of a year, however much room there is.
const PHONE_MONTH_STEP = 3;

/** Every `step`th label, as few left out as keeps neighbours apart. */
function thinned(axis: TimeAxis, phone: boolean, bars: boolean, scale: Scale): string[] {
  const all = axis.at(1);
  const count = all.length;
  // Bars stand in the middle of bands of their own, lines run from edge to edge.
  const spacing = scale.width / Math.max(bars ? count : count - 1, 1);
  const steps = axis.months
    ? [1, 2, 3, 4, 6, ...Array.from({ length: Math.ceil(count / 12) }, (_, index) => 12 * (index + 1))]
    : Array.from({ length: count }, (_, index) => index + 1);
  const least = phone && axis.months ? PHONE_MONTH_STEP : 1;

  const { ctx } = scale;
  ctx.save();
  ctx.font = `${ChartJs.defaults.font.size}px ${ChartJs.defaults.font.family}`;
  const fits = (labels: string[]): boolean => {
    let last: { index: number; width: number } | null = null;
    return labels.every((label, index) => {
      if (!label) {
        return true;
      }
      const width = ctx.measureText(label).width;
      const apart = !last || (last.width + width) / 2 + GAP <= (index - last.index) * spacing;
      last = { index, width };
      // The chart makes room for the last bucket's label only.
      const inside = index === count - 1 || (index + (bars ? 0.5 : 0)) * spacing + width / 2 <= scale.width;
      return apart && inside;
    });
  };
  let labels = all;
  for (const step of steps) {
    if (step >= least) {
      labels = axis.at(step);
      if (fits(labels)) {
        break;
      }
    }
  }
  ctx.restore();
  return labels;
}

function xTicks(axis: TimeAxis, phone: boolean, bars: boolean) {
  let labels: string[] = [];
  return {
    maxRotation: 0,
    autoSkip: false,
    // Asked for every bucket in turn, again whenever the chart's width changes.
    callback(this: Scale, _value: string | number, index: number): string {
      if (index === 0) {
        labels = thinned(axis, phone, bars, this);
      }
      return labels[index];
    },
  };
}

export function chartOptions(
  axis: TimeAxis,
  phone: boolean,
  { stacked = false, bars = false }: { stacked?: boolean; bars?: boolean } = {},
): ChartOptions {
  return {
    responsive: true,
    maintainAspectRatio: false,
    animation: false,
    events: [],
    plugins: { legend: { display: false }, tooltip: { enabled: false } },
    scales: {
      x: { stacked, offset: bars, grid: { display: false }, border: { display: false }, ticks: xTicks(axis, phone, bars) },
      y: { stacked, beginAtZero: true, border: { display: false }, ticks: { precision: 0, maxTicksLimit: 5 } },
    },
  };
}
