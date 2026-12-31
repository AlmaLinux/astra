// What the page's Chart.js charts share. Legends, tips and hovering are the page's own.

import type { ChartOptions } from "chart.js";

export interface Series {
  label: string;
  color: string;
  data: number[];
}

/**
 * Month labels below every chart. A phone has room for every third one, more columns than
 * twelve for about four.
 */
function xTicks(labels: string[], phone: boolean) {
  if (!phone) {
    return { maxRotation: 0, autoSkip: true, autoSkipPadding: 8 };
  }
  const step = Math.max(3, Math.ceil(labels.length / 4));
  return {
    maxRotation: 0,
    autoSkip: false,
    callback: (_value: string | number, index: number) => (index % step ? "" : labels[index]),
  };
}

export function chartOptions(
  labels: string[],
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
      x: { stacked, offset: bars, grid: { display: false }, border: { display: false }, ticks: xTicks(labels, phone) },
      y: { stacked, beginAtZero: true, border: { display: false }, ticks: { precision: 0, maxTicksLimit: 5 } },
    },
  };
}
