// The one place that imports Chart.js, so every chart page gets the same themed constructor.
// Only what the pages draw is registered; the time scales (chartTime.ts) and the sankey
// controller (sankeyChart.ts) are opt-in because they pull in luxon and the sankey plugin.

import {
  ArcElement,
  BarController,
  BarElement,
  CategoryScale,
  Chart,
  DoughnutController,
  Filler,
  Legend,
  LinearScale,
  LineController,
  LineElement,
  PointElement,
  Tooltip,
} from "chart.js";

import { installChartTheme } from "./chartTheme";

Chart.register(
  ArcElement,
  BarController,
  BarElement,
  CategoryScale,
  DoughnutController,
  Filler,
  Legend,
  LinearScale,
  LineController,
  LineElement,
  PointElement,
  Tooltip,
);
installChartTheme(Chart);

export { Chart };
