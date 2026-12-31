// The one place that imports Chart.js, so every chart page gets the same themed constructor.
// Only what the pages draw is registered; the sankey controller (sankeyChart.ts) is opt-in
// because it pulls in the sankey plugin.

import {
  BarController,
  BarElement,
  CategoryScale,
  Chart,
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
  BarController,
  BarElement,
  CategoryScale,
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
