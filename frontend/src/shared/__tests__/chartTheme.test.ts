import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { getChartConstructor } from "../browserGlobals";
import { installChartTheme, onChartThemeChange, readChartThemeColors } from "../chartTheme";

const LIGHT = { "--bs-body-color": "#212529", "--bs-border-color": "#dee2e6", "--bs-body-bg": "#ffffff" };
const DARK = { "--bs-body-color": "#dee2e6", "--bs-border-color": "#2b4a63", "--bs-body-bg": "#082336" };

function setTheme(mode: "light" | "dark", variables: Record<string, string>): void {
  for (const [name, value] of Object.entries(variables)) {
    document.documentElement.style.setProperty(name, value);
  }
  document.documentElement.setAttribute("data-bs-theme", mode);
}

function makeChart(instanceCount = 2) {
  const updates = Array.from({ length: instanceCount }, () => vi.fn());
  const chart = Object.assign(vi.fn(), {
    defaults: { color: "#666", borderColor: "rgba(0,0,0,0.1)", elements: { arc: { borderColor: "#fff" } } },
    instances: Object.fromEntries(updates.map((update, index) => [String(index), { update }])),
  });
  return { chart: chart as unknown as ChartConstructor, defaults: chart.defaults, updates };
}

describe("chart theme", () => {
  beforeEach(() => {
    setTheme("light", LIGHT);
  });

  afterEach(() => {
    document.documentElement.removeAttribute("data-bs-theme");
    document.documentElement.removeAttribute("style");
    vi.unstubAllGlobals();
  });

  it("reads the text, grid and surface colours from the page's CSS variables", () => {
    expect(readChartThemeColors()).toEqual({ text: "#212529", grid: "#dee2e6", surface: "#ffffff" });
  });

  it("sets the Chart.js defaults when installed", () => {
    const { chart, defaults } = makeChart();

    installChartTheme(chart);

    expect(defaults).toMatchObject({ color: "#212529", borderColor: "#dee2e6" });
    expect(defaults.elements.arc.borderColor).toBe("#ffffff");
  });

  it("updates the defaults and every live chart when data-bs-theme changes", async () => {
    const { chart, defaults, updates } = makeChart();
    installChartTheme(chart);

    setTheme("dark", DARK);
    await vi.waitFor(() => expect(defaults.color).toBe("#dee2e6"));

    expect(defaults.borderColor).toBe("#2b4a63");
    expect(defaults.elements.arc.borderColor).toBe("#082336");
    for (const update of updates) {
      expect(update).toHaveBeenCalledOnce();
    }
  });

  it("observes the page once however often the same Chart is installed", async () => {
    const { chart, updates } = makeChart(1);
    installChartTheme(chart);
    installChartTheme(chart);

    setTheme("dark", DARK);
    await vi.waitFor(() => expect(updates[0]).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(updates[0]).toHaveBeenCalledOnce();
  });

  it("tells listeners about a theme change until they unsubscribe", async () => {
    const { chart } = makeChart(0);
    installChartTheme(chart);
    const kept = vi.fn();
    const dropped = vi.fn();
    onChartThemeChange(kept);
    onChartThemeChange(dropped)();

    setTheme("dark", DARK);
    await vi.waitFor(() => expect(kept).toHaveBeenCalledOnce());

    expect(dropped).not.toHaveBeenCalled();
  });

  it("tolerates a Chart without defaults or instances", () => {
    expect(() => installChartTheme(vi.fn() as unknown as ChartConstructor)).not.toThrow();
  });

  it("themes the Chart that getChartConstructor hands out", () => {
    const { chart, defaults } = makeChart();
    vi.stubGlobal("Chart", chart);

    expect(getChartConstructor()).toBe(chart);

    expect(defaults.color).toBe("#212529");
  });
});
