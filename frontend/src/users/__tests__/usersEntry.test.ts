import { afterEach, describe, expect, it, vi } from "vitest";

import { mountUsersPage } from "../../entrypoints/users";
import { buildRoot } from "../../__tests__/helpers";

describe("mountUsersPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("mounts when required users bootstrap data exists", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ users: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 28 } }))),
    );

    const root = buildRoot("data-users-root", {
      "data-users-api-url": "/api/v1/users",
    });

    const app = mountUsersPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-users-vue-root]"))?.not.toBeNull();
  });

  it("does not mount when users bootstrap data is missing", () => {
    const root = buildRoot("data-users-root", {});

    const app = mountUsersPage(root);

    expect(app).toBeNull();
    expect(root.innerHTML).toBe("");
  });
});
