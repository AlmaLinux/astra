// Time axes for the membership stats charts. Importing this module registers them on the shared Chart:
// "time" (with its luxon adapter) and "timestack", which formats ticks for humans.

import { TimeScale } from "chart.js";
import "chartjs-adapter-luxon";
import "chartjs-scale-timestack";
import type { TimestackScaleOptions } from "chartjs-scale-timestack";

import { Chart } from "./chart";

declare module "chart.js" {
  // The package only adds its scale to ScaleTypeRegistry, but line and bar charts accept the cartesian ones.
  interface CartesianScaleTypeRegistry {
    timestack: { options: TimestackScaleOptions };
  }
}

Chart.register(TimeScale);
