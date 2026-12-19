import { afterEach, describe, expect, it, vi } from "vitest";

import { mountGroupsPage } from "../../entrypoints/groups";
import { buildRoot } from "../../__tests__/helpers";

describe("mountGroupsPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("mounts when required groups bootstrap data exists", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ q: "", items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } }))),
    );

    const root = buildRoot("data-groups-root", {
      "data-groups-api-url": "/api/v1/groups",
    });

    const app = mountGroupsPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-groups-vue-root]")).not.toBeNull();
  });

  it("does not mount when required groups bootstrap data is missing", () => {
    const root = buildRoot("data-groups-root", {});

    const app = mountGroupsPage(root);

    expect(app).toBeNull();
    expect(root.innerHTML).toBe("");
  });
});
