import { afterEach, describe, expect, it, vi } from "vitest";

import { mountOrganizationsPage } from "../../entrypoints/organizations";
import { buildRoot } from "../../__tests__/helpers";

describe("mountOrganizationsPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("mounts when required organizations bootstrap data exists", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ my_organization: null, my_organization_create_url: "/organizations/create/", can_manage_memberships: false, sponsor_card: { q: "", items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 24 } }, mirror_card: { q: "", items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 24 } } }))),
    );

    const root = buildRoot("data-organizations-root", {
      "data-organizations-api-url": "/api/v1/organizations",
      "data-organizations-create-url": "/organizations/create/",
    });

    const app = mountOrganizationsPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-organizations-vue-root]"))?.not.toBeNull();
  });

  it("does not mount when required organizations bootstrap data is missing", () => {
    const root = buildRoot("data-organizations-root", {});

    const app = mountOrganizationsPage(root);

    expect(app).toBeNull();
    expect(root.innerHTML).toBe("");
  });
});
