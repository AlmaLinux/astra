import { afterEach, describe, expect, it, vi } from "vitest";

import { mountMembershipSponsorsPage } from "../../entrypoints/membershipSponsors";
import { buildRoot } from "../../__tests__/helpers";

describe("mountMembershipSponsorsPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("mounts when required sponsors bootstrap data exists", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ data: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 25 } }))),
    );

    const root = buildRoot("data-membership-sponsors-root", {
      "data-membership-sponsors-api-url": "/api/v1/membership/sponsors",
      "data-membership-sponsors-page-size": "25",
      "data-membership-sponsors-initial-q": "",
    });

    const app = mountMembershipSponsorsPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-membership-sponsors-vue-root]"))?.not.toBeNull();
  });

  it("does not mount when required bootstrap data is missing", () => {
    const root = buildRoot("data-membership-sponsors-root", {
      "data-membership-sponsors-page-size": "25",
    });

    const app = mountMembershipSponsorsPage(root);

    expect(app).toBeNull();
    expect(root.innerHTML).toBe("");
  });
});
