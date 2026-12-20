import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import { seriesColor } from "../../shared/chartPalette";
import ElectionsTurnoutReportPage from "../ElectionsTurnoutReportPage.vue";
import type { ElectionsTurnoutReportBootstrap } from "../types";

const bootstrap: ElectionsTurnoutReportBootstrap = {
  apiUrl: "/api/v1/elections/reports/turnout/detail",
  electionsUrl: "/elections/",
};

describe("ElectionsTurnoutReportPage", () => {
  afterEach(() => {
    delete (window as Window & { Chart?: unknown }).Chart;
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
    // A `function`, not an arrow: the page calls it with `new`.
    const chartMock = vi.fn(function () { return { destroy: vi.fn() }; });
    (window as Window & { Chart?: new (...args: unknown[]) => object }).Chart = chartMock as never;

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

  it("renders the empty state and skips chart construction when no elections are available", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          rows: [],
        }),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    // A `function`, not an arrow: the page calls it with `new`.
    const chartMock = vi.fn(function () { return { destroy: vi.fn() }; });
    (window as Window & { Chart?: new (...args: unknown[]) => object }).Chart = chartMock as never;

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