// Chart.js's defaults (tick, legend and title colour, grid lines, slice borders) are light-only.
// The page's `<html data-bs-theme>` always holds the resolved mode, also for the OS-driven "auto"
// choice, so watching that attribute is the one signal that covers every way the theme changes.

export interface ChartThemeColors {
  text: string;
  grid: string;
  surface: string;
}

// A page has one Chart.js, so these stay tiny; one observer serves them all.
const installed = new Set<ChartConstructor>();
let observer: MutationObserver | null = null;
const listeners = new Set<() => void>();

function cssVariable(name: string): string {
  return window.getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

export function readChartThemeColors(): ChartThemeColors {
  return {
    text: cssVariable("--bs-body-color"),
    grid: cssVariable("--bs-border-color"),
    surface: cssVariable("--bs-body-bg"),
  };
}

function applyDefaults(chart: ChartConstructor): void {
  const { defaults } = chart;
  if (!defaults) {
    return;
  }
  const { text, grid, surface } = readChartThemeColors();
  defaults.color = text;
  defaults.borderColor = grid;
  // Doughnut slices are separated by a white border by default, a bright ring on the dark card.
  if (defaults.elements?.arc) {
    defaults.elements.arc.borderColor = surface;
  }
}

/**
 * Subscribe to a theme change; the listener runs before live charts update, so it can adjust
 * options a chart does not inherit from the defaults. Returns the unsubscribe function.
 */
export function onChartThemeChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Applies the theme to Chart.js's defaults and keeps them, and every live chart, in step with it. */
export function installChartTheme(chart: ChartConstructor): void {
  if (installed.has(chart)) {
    return;
  }
  installed.add(chart);
  applyDefaults(chart);
  observer ??= createObserver();
}

function createObserver(): MutationObserver {
  // Chart.js 4 re-resolves options on update(), so the new defaults reach options a chart does not set itself.
  const watcher = new MutationObserver(() => {
    for (const listener of listeners) {
      listener();
    }
    for (const chart of installed) {
      applyDefaults(chart);
      for (const instance of Object.values(chart.instances ?? {})) {
        instance.update();
      }
    }
  });
  watcher.observe(document.documentElement, { attributes: true, attributeFilter: ["data-bs-theme"] });
  return watcher;
}
