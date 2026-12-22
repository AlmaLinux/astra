import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { seriesColor } from "../../shared/chartPalette";
import DebugSankeyPage from "../DebugSankeyPage.vue";
import type { DebugSankeyBootstrap } from "../types";

// A `function`, not an arrow: the chart builder calls it with `new`. `register` is what the sankey module calls on import.
const chartMock = vi.hoisted(() => Object.assign(vi.fn(function () { return { destroy: vi.fn() }; }), { register: vi.fn() }));
vi.mock("../../shared/chart", () => ({ Chart: chartMock }));

const bootstrap: DebugSankeyBootstrap = {
  flowsJsonId: "debug-sankey-data",
  electedJsonId: "debug-sankey-elected",
  eliminatedJsonId: "debug-sankey-eliminated",
};

function addJsonScript(id: string, payload: unknown): void {
  const script = document.createElement("script");
  script.id = id;
  script.type = "application/json";
  script.textContent = JSON.stringify(payload);
  document.body.appendChild(script);
}

describe("DebugSankeyPage", () => {
  beforeEach(() => {
    chartMock.mockClear();
  });

  afterEach(() => {
    document.body.replaceChildren();
    vi.restoreAllMocks();
  });

  it("renders the debug sankey chart from JSON script bootstrap data", async () => {
    addJsonScript("debug-sankey-data", [{ from: "Voters", to: "Round 1 · Pear", flow: 8 }]);
    addJsonScript("debug-sankey-elected", ["Round 1 · Pear"]);
    addJsonScript("debug-sankey-eliminated", []);
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as CanvasRenderingContext2D);

    const wrapper = mount(DebugSankeyPage, {
      props: { bootstrap },
      attachTo: document.body,
    });

    await wrapper.vm.$nextTick();
    await wrapper.vm.$nextTick();

    expect(wrapper.find("#debug-sankey-chart").exists()).toBe(true);
    expect(wrapper.find("#debug-sankey-chart").attributes()).toMatchObject({
      "aria-label": "Sankey debug view",
      role: "img",
    });
    expect(chartMock).toHaveBeenCalledOnce();
    const chartCalls = chartMock.mock.calls as unknown[][];
    const chartConfig = chartCalls[0]?.[1] as {
      data: { datasets: Array<{ labels: Record<string, string>; colorFrom: (context: unknown) => string; colorTo: (context: unknown) => string }> };
    };
    const dataset = chartConfig.data.datasets[0];
    expect(dataset.labels).toMatchObject({
      Voters: "AlmaLinux\nCommunity\nVoters",
      "Round 1 · Pear": "✓ Pear",
    });
    expect(dataset.colorTo({ raw: { to: "Round 1 · Pear" } })).toBe(seriesColor(0));
  });
});