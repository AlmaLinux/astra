import { afterEach, describe, expect, it, vi } from "vitest";

import { mountMembershipRequestDetailPage } from "../../entrypoints/membershipRequestDetail";
import { readMembershipRequestDetailBootstrap } from "../types";

function buildRoot(attributes: Record<string, string>): HTMLDivElement {
  const root = document.createElement("div");
  root.setAttribute("data-membership-request-detail-root", "");
  for (const [key, value] of Object.entries(attributes)) {
    root.setAttribute(key, value);
  }
  document.body.appendChild(root);
  return root;
}

const shellAttributes = {
  "data-membership-request-detail-api-url": "/api/v1/membership/requests/42/detail",
  "data-membership-request-detail-page-title": "Membership Request #42",
  "data-membership-request-detail-back-link-url": "/membership/requests/",
  "data-membership-request-detail-back-link-label": "Back to requests",
};

describe("mountMembershipRequestDetailPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("mounts into the thin-shell root when the detail API bootstrap is present", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({
        viewer: {
          mode: "committee",
        },
        request: {
          id: 42,
          status: "pending",
          requested_at: "2026-04-26T10:00:00+00:00",
          requested_by: { show: false, username: "", full_name: "", deleted: false },
          requested_for: { show: false, kind: "user", name: "", full_name: "", username: "", organization_id: null, deleted: false },
          membership_type: { name: "Mirror" },
          responses: [],
        },
        committee: {
          reopen: { show: false },
          actions: {
            can_request_info: false,
            show_on_hold_approve: false,
          },
        },
      }))),
    );

    const root = buildRoot(shellAttributes);

    const app = mountMembershipRequestDetailPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-membership-request-detail-vue-root]"))?.not.toBeNull();
  });

  it("stays inert when the detail API bootstrap is absent", () => {
    const root = buildRoot({});

    const app = mountMembershipRequestDetailPage(root);

    expect(app).toBeNull();
    expect(root.innerHTML).toBe("");
  });

  it("reads the Send Mail and resubmit URLs the page posts and navigates with", () => {
    const root = buildRoot({
      ...shellAttributes,
      "data-membership-request-detail-send-mail-url": "/email-tools/send-mail/",
      "data-membership-request-detail-resubmit-url": "/api/v1/membership/request/42/resubmit",
    });

    expect(readMembershipRequestDetailBootstrap(root)).toMatchObject({
      sendMailUrl: "/email-tools/send-mail/",
      resubmitUrl: "/api/v1/membership/request/42/resubmit",
    });
  });
});
