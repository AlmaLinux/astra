import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

describe("shared Chart.js module", () => {
  beforeEach(() => {
    vi.resetModules();
    document.documentElement.style.setProperty("--bs-body-color", "#212529");
    document.documentElement.style.setProperty("--bs-border-color", "#dee2e6");
    document.documentElement.style.setProperty("--bs-body-bg", "#ffffff");
  });

  afterEach(() => {
    document.documentElement.removeAttribute("style");
  });

  it("hands out a themed Chart with the controllers the plain chart pages draw", async () => {
    const { Chart } = await import("../chart");

    for (const controller of ["bar", "line"]) {
      expect(Chart.registry.controllers.get(controller)).toBeDefined();
    }
    expect(Chart.defaults.color).toBe("#212529");
    expect(Chart.defaults.borderColor).toBe("#dee2e6");
  });

  it("gives the axes of a chart that is already drawn the new theme's colours", async () => {
    const { Chart } = await import("../chart");
    // jsdom has no canvas: every drawing call does nothing.
    const canvas = document.createElement("canvas");
    const context = new Proxy({ canvas }, {
      get: (target, name) => (name === "canvas" ? target.canvas : () => ({ width: 0 })),
    }) as unknown as CanvasRenderingContext2D;
    vi.spyOn(canvas, "getContext").mockReturnValue(context);
    const chart = new Chart(canvas, {
      type: "bar",
      data: { labels: ["a"], datasets: [{ data: [1] }] },
      options: { responsive: false, animation: false },
    });

    document.documentElement.style.setProperty("--bs-body-color", "#dee2e6");
    document.documentElement.style.setProperty("--bs-border-color", "#2b4a63");
    document.documentElement.setAttribute("data-bs-theme", "dark");

    const axis = (id: string) => chart.scales[id].options as unknown as { ticks: { color: string }; grid: { color: string } };
    await vi.waitFor(() => expect(axis("y").ticks.color).toBe("#dee2e6"));
    expect(axis("x").grid.color).toBe("#2b4a63");
    chart.destroy();
    document.documentElement.removeAttribute("data-bs-theme");
  });

  it("registers the sankey controller only with the sankey chart builder", async () => {
    const { Chart } = await import("../chart");
    expect(Chart.registry.controllers.get("sankey")).toBeUndefined();

    await import("../sankeyChart");

    expect(Chart.registry.controllers.get("sankey")).toBeDefined();
  });
});
