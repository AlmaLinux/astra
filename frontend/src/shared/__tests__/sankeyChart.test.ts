import { NodeElement } from "chartjs-chart-sankey";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { seriesColor } from "../chartPalette";
import { installChartTheme } from "../chartTheme";
import { buildSankeyChart } from "../sankeyChart";

// A `function`, not an arrow: the chart builder calls it with `new`. The statics are what the sankey
// module and the theme touch on the real Chart.
const chartFactory = vi.hoisted(() =>
  Object.assign(
    vi.fn(function (_context: unknown, _config: unknown) {
      return { destroy: vi.fn(), update: vi.fn() };
    }),
    { register: vi.fn(), defaults: { elements: { arc: {} } }, instances: {} },
  ),
);
vi.mock("../chart", () => ({ Chart: chartFactory }));

beforeEach(() => {
  chartFactory.mockClear();
});

function makeCanvas(): HTMLCanvasElement {
  const parent = document.createElement("div");
  const canvas = document.createElement("canvas");
  parent.appendChild(canvas);
  document.body.appendChild(parent);
  return canvas;
}

type BuiltConfig = {
  data: {
    datasets: Array<{
      labels: Record<string, string>;
      priority: Record<string, number>;
      colorTo: (context: unknown) => string;
    }>;
  };
  options: { plugins: { tooltip: { callbacks: { label: (context: unknown) => string } } } };
};

function buildConfig(
  flows: { from: string; to: string; flow: number }[],
  elected: string[] = [],
  eliminated: string[] = [],
): BuiltConfig {
  const canvas = makeCanvas();
  vi.spyOn(canvas, "getContext").mockReturnValue({} as CanvasRenderingContext2D);
  buildSankeyChart(canvas, flows, elected, eliminated);
  return chartFactory.mock.calls[0]?.[1] as BuiltConfig;
}

describe("buildSankeyChart", () => {
  const exhaustingFlows = [
    { from: "Voters", to: "Round 1 · alice", flow: 3 },
    { from: "Voters", to: "Round 1 · bob", flow: 1 },
    { from: "Round 1 · alice", to: "Round 2 · alice", flow: 2 },
    { from: "Round 1 · bob", to: "Round 2 · bob", flow: 1 },
    { from: "Round 1 · alice", to: "Round 2 · No next choice", flow: 1 },
    { from: "Round 2 · alice", to: "Round 3 · alice", flow: 2 },
    { from: "Round 2 · bob", to: "Round 3 · bob", flow: 1 },
    { from: "Round 2 · No next choice", to: "Round 3 · No next choice", flow: 1 },
  ];

  it("gathers the votes with no next choice in a labelled grey band below the candidates", () => {
    const dataset = buildConfig(exhaustingFlows).data.datasets[0];
    const leaving = { raw: exhaustingFlows[4] };
    const staying = { raw: exhaustingFlows[2] };

    for (const round of ["Round 2", "Round 3"]) {
      expect(dataset.priority[`${round} · No next choice`]).toBeGreaterThan(dataset.priority[`${round} · alice`] ?? 0);
      expect(dataset.priority[`${round} · No next choice`]).toBeGreaterThan(dataset.priority[`${round} · bob`] ?? 0);
      expect(dataset.labels[`${round} · No next choice`]).toBe("No next choice");
    }
    // Not a candidate: no series colour, so it never matches one.
    expect(dataset.colorTo(leaving)).toBe("#6c757d");
    expect(dataset.colorTo(staying)).toBe(seriesColor(0));
  });

  it("names the round, the candidate and the votes in the tooltips of nodes and flows", () => {
    const { label } = buildConfig(exhaustingFlows, ["Round 3 · alice"]).options.plugins.tooltip.callbacks;

    const nodeItem = (key: string, inflow: number, outflow: number) => ({
      element: Object.assign(new NodeElement(), { node: { key, in: inflow, out: outflow } }),
    });
    expect(label(nodeItem("Round 3 · alice", 2, 0))).toBe("Round 3 · ✓ alice: 2 votes");
    // A middle round's label is hidden on the chart, but its tooltip still names the candidate.
    expect(label(nodeItem("Round 2 · bob", 1, 1))).toBe("Round 2 · bob: 1 vote");
    expect(label(nodeItem("Round 2 · No next choice", 1, 0))).toBe("Round 2 · No next choice: 1 vote");
    expect(
      label({
        element: {},
        parsed: { _custom: { from: { key: "Round 1 · alice" }, to: { key: "Round 2 · No next choice" }, flow: 1 } },
      }),
    ).toBe("Round 1 · alice → Round 2 · No next choice: 1 vote");
  });

  it("marks who was eliminated and gives transferred fractions of a vote to four places", () => {
    const flow = { from: "Round 1 · bob", to: "Round 2 · alice", flow: 4 / 3 };
    const config = buildConfig([{ from: "Voters", to: flow.from, flow: 2 }, flow], [], ["Round 1 · bob"]);

    expect(config.data.datasets[0].labels["Round 1 · bob"]).toBe("X bob");
    expect(config.data.datasets[0].labels["Round 2 · alice"]).toBe("alice");
    expect(
      config.options.plugins.tooltip.callbacks.label({
        element: {},
        parsed: { _custom: { from: { key: flow.from }, to: { key: flow.to }, flow: flow.flow } },
      }),
    ).toBe("Round 1 · bob → Round 2 · alice: 1.3333 votes");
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
      // The shared module installs the theme on the real Chart; here the mock stands in for it.
      installChartTheme(chartFactory as never);
      buildSankeyChart(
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
