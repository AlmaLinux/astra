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

  it("registers the sankey controller only with the sankey chart builder", async () => {
    const { Chart } = await import("../chart");
    expect(Chart.registry.controllers.get("sankey")).toBeUndefined();

    await import("../sankeyChart");

    expect(Chart.registry.controllers.get("sankey")).toBeDefined();
  });
});
