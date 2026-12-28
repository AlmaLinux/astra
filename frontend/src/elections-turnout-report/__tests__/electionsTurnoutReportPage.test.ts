import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { seriesColor } from "../../shared/chartPalette";
import ElectionsTurnoutReportPage from "../ElectionsTurnoutReportPage.vue";
import type { ElectionsTurnoutReportBootstrap } from "../types";

// A `function`, not an arrow: the page calls it with `new`.
const chartMock = vi.hoisted(() => vi.fn(function () { return { destroy: vi.fn() }; }));
vi.mock("../../shared/chart", () => ({ Chart: chartMock }));

const bootstrap: ElectionsTurnoutReportBootstrap = {
  apiUrl: "/api/v1/elections/reports/turnout/detail",
  electionsUrl: "/elections/",
};

describe("ElectionsTurnoutReportPage", () => {
  beforeEach(() => {
    chartMock.mockClear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads and renders turnout rows", async () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as CanvasRenderingContext2D);
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            rows: [
              {
                election: {
                  id: 1,
                  name: "Board election",
                  status: "open",
                  start_datetime: "2026-04-01T10:00:00+00:00",
                },
                eligible_count: 10,
                eligible_weight: 12,
                participating_count: 5,
                participating_weight: 7,
                turnout_count_pct: 50,
                turnout_weight_pct: 58.33,
                candidates_count: 4,
                seats: 2,
                contest_ratio: 2,
                credentials_issued: true,
              },
              {
                election: {
                  id: 2,
                  name: "Council election",
                  status: "closed",
                  start_datetime: "2026-05-01T09:00:00+00:00",
                },
                eligible_count: 20,
                eligible_weight: 25,
                participating_count: 0,
                participating_weight: 0,
                turnout_count_pct: 0,
                turnout_weight_pct: 0,
                candidates_count: 4,
                seats: 2,
                contest_ratio: 2,
                credentials_issued: false,
              },
            ],
          }),
        ),
      ),
    );

    const wrapper = mount(ElectionsTurnoutReportPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Cross-election turnout comparison");
    expect(wrapper.text()).toContain("Board election");
    expect(wrapper.text()).toContain("Council election");
    expect(wrapper.text()).toContain("Apr 1, 2026");
    expect(wrapper.text()).toContain("May 1, 2026");
    expect(wrapper.find('a[href="/elections/1/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/elections/2/"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("50%");
    expect(wrapper.text()).toContain("58.33%");
    expect(wrapper.text()).toContain("credentials not yet issued");
    expect(chartMock).toHaveBeenCalledOnce();
    const firstChartCall = chartMock.mock.calls[0] as unknown as [unknown, unknown] | undefined;
    expect(firstChartCall?.[1]).toMatchObject({
      data: {
        labels: ["Apr 1, 2026: Board election", "May 1, 2026: Council election"],
        datasets: [
          expect.objectContaining({
            label: "Turnout % (count)",
            data: [50, 0],
            backgroundColor: seriesColor(0),
            borderColor: seriesColor(0),
          }),
          expect.objectContaining({
            label: "Turnout % (weight)",
            data: [58.33, 0],
            backgroundColor: seriesColor(1),
            borderColor: seriesColor(1),
          }),
        ],
      },
    });
  });

  it("shortens the axis labels on a phone-wide chart and names the election in the tooltip", async () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as CanvasRenderingContext2D);
    const row = {
      election: { id: 1, name: "Board election", status: "tallied", start_datetime: "2026-04-01T10:00:00+00:00" },
      eligible_count: 1, eligible_weight: 1, participating_count: 1, participating_weight: 1,
      turnout_count_pct: 100, turnout_weight_pct: 100, candidates_count: 2, seats: 1, contest_ratio: 2, credentials_issued: true,
    };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ rows: [row] }))));

    mount(ElectionsTurnoutReportPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    const config = (chartMock.mock.calls[0] as unknown as [unknown, {
      options: {
        scales: {
          x: { ticks: { callback: (this: unknown, value: number) => string } };
          y: { ticks: { callback: (value: number) => string } };
        };
        plugins: {
          tooltip: {
            callbacks: {
              title: (items: { dataIndex: number }[]) => string[];
              label: (context: { dataset: { label: string }; parsed: { y: number } }) => string;
            };
          };
        };
      };
    }])[1];
    const tick = (width: number) =>
      config.options.scales.x.ticks.callback.call({ chart: { width }, getLabelForValue: () => "Apr 1, 2026: Board election" }, 0);
    expect(tick(320)).toBe("Apr 1, 2026");
    expect(tick(900)).toBe("Apr 1, 2026: Board election");
    expect(config.options.plugins.tooltip.callbacks.title([{ dataIndex: 0 }])).toEqual(["Board election", "Apr 1, 2026"]);
    expect(config.options.plugins.tooltip.callbacks.label({ dataset: { label: "Turnout % (count)" }, parsed: { y: 100 } }))
      .toBe("Turnout % (count): 100%");
    expect(config.options.scales.y.ticks.callback(40)).toBe("40%");
  });

  it("says the report could not be loaded rather than showing an empty one", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "no" }), { status: 500 })));

    const wrapper = mount(ElectionsTurnoutReportPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Unable to load the turnout report right now.");
    expect(wrapper.find("table").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("No non-draft elections");
  });

  it("keeps the table when the browser cannot draw the chart", async () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    const row = {
      election: { id: 1, name: "Board election", status: "tallied", start_datetime: "2026-04-01T10:00:00+00:00" },
      eligible_count: 1, eligible_weight: 1, participating_count: 1, participating_weight: 1,
      turnout_count_pct: 100, turnout_weight_pct: 100, candidates_count: 2, seats: 1, contest_ratio: 2, credentials_issued: true,
    };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ rows: [row] }))));

    const wrapper = mount(ElectionsTurnoutReportPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.find("table").text()).toContain("Board election");
    expect(wrapper.find(".alert-danger").exists()).toBe(false);
    expect(chartMock).not.toHaveBeenCalled();
  });

  it("renders the empty state and skips chart construction when no elections are available", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          rows: [],
        }),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionsTurnoutReportPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("No non-draft elections are available yet.");
    expect(wrapper.find("canvas").exists()).toBe(false);
    expect(chartMock).not.toHaveBeenCalled();
  });
});