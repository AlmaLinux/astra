import { afterEach, describe, expect, it, vi } from "vitest";

import { mountElectionsTurnoutReportPage } from "../../entrypoints/electionsTurnoutReport";
import { buildRoot } from "../../__tests__/helpers";

describe("mountElectionsTurnoutReportPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("mounts when required turnout report bootstrap data exists", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as CanvasRenderingContext2D);
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            rows: [],
          }),
        ),
      ),
    );
    (window as Window & { Chart?: new (...args: unknown[]) => object }).Chart = vi.fn(function () { return { destroy: vi.fn() }; }) as never;

    const root = buildRoot("data-elections-turnout-report-root", {
      "data-elections-turnout-report-api-url": "/api/v1/elections/reports/turnout/detail",
      "data-elections-turnout-report-elections-url": "/elections/",
    });

    const app = mountElectionsTurnoutReportPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-elections-turnout-report-vue-root]")).not.toBeNull();
  });

  it("does not mount when required turnout report bootstrap data is missing", () => {
    const root = buildRoot("data-elections-turnout-report-root", {});

    const app = mountElectionsTurnoutReportPage(root);

    expect(app).toBeNull();
    expect(root.innerHTML).toBe("");
  });
});