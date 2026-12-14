// jQuery, select2 and Chart.js are page scripts from the admin theme's statics, not part of the bundle,
// so every lookup tolerates their absence.

import { installChartTheme } from "./chartTheme";

export type Select2Event = { params?: { data?: { id?: unknown; text?: unknown } } };

export interface JQueryElement {
  select2?: (options?: unknown) => void;
  on?: (events: string, handler: (event: Select2Event) => void) => void;
  trigger?: (eventName: string) => void;
  val?: () => unknown;
}

export type JQueryFunction = ((element: Element) => JQueryElement) & { fn?: { select2?: unknown } };

/** The page's jQuery when select2 is loaded on it, else null: the plain <select> then works unenhanced. */
export function select2JQuery(): JQueryFunction | null {
  const globals = window as typeof window & { jQuery?: JQueryFunction; $?: JQueryFunction };
  const jquery = globals.jQuery || globals.$;
  return typeof jquery?.fn?.select2 === "function" ? jquery : null;
}

/**
 * Chart.js's constructor, also when its UMD build exposes it as a {Chart} namespace. It comes
 * themed: every chart goes through here, so the light/dark handling lives in one place.
 */
export function getChartConstructor(): ChartConstructor | null {
  const chartGlobal: unknown = window.Chart;
  const nested = (chartGlobal as { Chart?: unknown } | undefined)?.Chart;
  const chart = typeof chartGlobal === "function" ? chartGlobal : nested;
  if (typeof chart !== "function") {
    return null;
  }
  installChartTheme(chart as ChartConstructor);
  return chart as ChartConstructor;
}
