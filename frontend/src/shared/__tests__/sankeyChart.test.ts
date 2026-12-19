import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { seriesColor } from "../chartPalette";
import { installChartTheme } from "../chartTheme";
import { buildSankeyChart } from "../sankeyChart";

function makeCanvas(): HTMLCanvasElement {
  const parent = document.createElement("div");
  const canvas = document.createElement("canvas");
  parent.appendChild(canvas);
  document.body.appendChild(parent);
  return canvas;
}

describe("buildSankeyChart", () => {
  it("removes node tooltip listeners and DOM when the chart is destroyed", () => {
    const canvas = makeCanvas();
    vi.spyOn(canvas, "getContext").mockReturnValue({} as CanvasRenderingContext2D);
    const removeEventListener = vi.spyOn(canvas, "removeEventListener");
    const chartDestroy = vi.fn();
    // A `function`, not an arrow: the chart builder calls it with `new`.
    const chartFactory = vi.fn(function () {
      return {
        canvas,
        destroy: chartDestroy,
        getDatasetMeta: () => ({ controller: { _nodes: new Map(), options: { nodeWidth: 10 } } }),
        scales: {
          x: { getPixelForValue: (value: number) => value },
          y: { getPixelForValue: (value: number) => value },
        },
      };
    });

    const chart = buildSankeyChart(
      chartFactory,
      canvas,
      [{ from: "Voters", to: "Round 1 · alice", flow: 1 }],
      ["Round 1 · alice"],
      [],
    );

    expect(canvas.parentElement?.querySelectorAll("div")).toHaveLength(1);

    chart?.destroy?.();

    expect(removeEventListener).toHaveBeenCalledWith("mousemove", expect.any(Function));
    expect(removeEventListener).toHaveBeenCalledWith("mouseleave", expect.any(Function));
    expect(chartDestroy).toHaveBeenCalledOnce();
    expect(canvas.parentElement?.querySelectorAll("div")).toHaveLength(0);
  });

  describe("theme", () => {
    type Dataset = {
      color: string;
      borderColor: string;
      colorFrom: (context: unknown) => string;
      colorTo: (context: unknown) => string;
    };

    function build() {
      const canvas = makeCanvas();
      vi.spyOn(canvas, "getContext").mockReturnValue({} as CanvasRenderingContext2D);
      // A `function`, not an arrow: the chart builder calls it with `new`.
      const chartFactory = vi.fn(function (_context: unknown, _config: unknown) {
        return { canvas, destroy: vi.fn(), update: vi.fn() };
      });
      installChartTheme(chartFactory as never);
      buildSankeyChart(
        chartFactory as never,
        canvas,
        [
          { from: "Voters", to: "Round 1 · alice", flow: 2 },
          { from: "Voters", to: "Round 1 · bob", flow: 1 },
        ],
        [],
        [],
      );
      const config = chartFactory.mock.calls[0]?.[1] as { data: { datasets: Dataset[] } };
      return { dataset: config.data.datasets[0] as Dataset };
    }

    beforeEach(() => {
      document.documentElement.style.setProperty("--bs-body-color", "#212529");
      document.documentElement.style.setProperty("--bs-border-color", "#dee2e6");
    });

    afterEach(() => {
      document.documentElement.removeAttribute("style");
    });

    it("colours candidates from the shared palette and the voters node and labels from the theme text colour", () => {
      const { dataset } = build();

      expect(dataset.colorTo({ raw: { to: "Round 1 · alice" } })).toBe(seriesColor(0));
      expect(dataset.colorTo({ raw: { to: "Round 1 · bob" } })).toBe(seriesColor(1));
      expect(dataset.colorFrom({ raw: { from: "Voters" } })).toBe("#212529");
      expect(dataset).toMatchObject({ color: "#212529", borderColor: "#dee2e6" });
    });

    it("recolours the labels, border and voters node when the theme changes", async () => {
      const { dataset } = build();

      document.documentElement.style.setProperty("--bs-body-color", "#dee2e6");
      document.documentElement.style.setProperty("--bs-border-color", "#2b4a63");
      document.documentElement.setAttribute("data-bs-theme", "dark");

      await vi.waitFor(() => expect(dataset.color).toBe("#dee2e6"));
      expect(dataset.borderColor).toBe("#2b4a63");
      expect(dataset.colorFrom({ raw: { from: "Voters" } })).toBe("#dee2e6");
      document.documentElement.removeAttribute("data-bs-theme");
    });
  });
});
