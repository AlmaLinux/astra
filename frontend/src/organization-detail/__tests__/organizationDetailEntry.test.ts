import { afterEach, describe, expect, it, vi } from "vitest";

import { mountOrganizationDetailPage } from "../../entrypoints/organizationDetail";

function buildRoot(attributes: Record<string, string>): HTMLDivElement {
  const root = document.createElement("div");
  root.setAttribute("data-organization-detail-root", "");
  for (const [key, value] of Object.entries(attributes)) {
    root.setAttribute(key, value);
  }
  document.body.appendChild(root);
  return root;
}

describe("mountOrganizationDetailPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("mounts when required organization detail bootstrap data exists", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              organization: {
                id: 1,
                name: "Acme Org",
                status: "active",
                website: "",
                logo_url: "",
                memberships: [],
                pending_memberships: [],
                representative: { username: "alice", full_name: "Alice" },
                contact_groups: [],
                address: { street: "", city: "", state: "", postal_code: "", country_code: "" },
                notes: null,
              },
            }),
          ),
      ),
    );

    const root = buildRoot({
      "data-organization-detail-api-url": "/api/v1/organizations/1/detail",
      "data-organization-detail-membership-request-url": "/organization/1/membership/request/",
      "data-organization-detail-membership-history-url": "/membership/log/org/1/",
      "data-organization-detail-membership-update-url-template": "/membership/__membership_id__/update/",
      "data-organization-detail-membership-terminate-url-template": "/membership/__membership_id__/terminate/",
      "data-organization-detail-sponsorship-invoice-regenerate-url-template": "/api/v1/organizations/1/sponsorship/__membership_type_code__/invoice/regenerate",
      // Empty for viewers without the send-mail permission; the page still mounts.
      "data-organization-detail-send-mail-url-template": "",
      "data-organization-detail-membership-notes-summary-url": "/api/v1/membership/notes/aggregate/summary?target_type=org&target=1",
      "data-organization-detail-membership-notes-detail-url": "/api/v1/membership/notes/aggregate?target_type=org&target=1",
      "data-organization-detail-membership-notes-add-url": "/api/v1/membership/notes/aggregate/add",
      "data-organization-detail-membership-notes-can-write": "false",
    });

    const app = mountOrganizationDetailPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-organization-detail-vue-root]"))?.not.toBeNull();
  });
});
