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
// A chart copies the axes' defaults when it is created, so a new theme would not reach them.
// Functions are asked again at every update.
Chart.defaults.scale.ticks.color = () => Chart.defaults.color as string;
Chart.defaults.scale.grid.color = () => Chart.defaults.borderColor as string;

export { Chart };
