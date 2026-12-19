import { afterEach, describe, expect, it, vi } from "vitest";

import { mountMembershipRequestsPage } from "../../entrypoints/membershipRequests";
import { readMembershipRequestsBootstrap } from "../types";
import { buildRoot } from "../../__tests__/helpers";

describe("mountMembershipRequestsPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("mounts into the server-authored root when required bootstrap data is present", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/pending")) {
          return new Response(JSON.stringify({ data: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 25 } }));
        }
        return new Response(JSON.stringify({ data: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 25 } }));
      }),
    );

    const root = buildRoot("data-membership-requests-root", {
      "data-membership-requests-pending-api-url": "/api/v1/membership/requests/pending",
      "data-membership-requests-on-hold-api-url": "/api/v1/membership/requests/on-hold",
      "data-membership-requests-bulk-url": "/api/v1/membership/requests/bulk",
      "data-membership-requests-clear-filter-url": "/membership/requests/",
      "data-membership-request-approve-template": "/membership/requests/__request_id__/approve/",
      "data-membership-request-approve-on-hold-template": "/membership/requests/__request_id__/approve-on-hold/",
      "data-membership-request-reject-template": "/membership/requests/__request_id__/reject/",
      "data-membership-request-rfi-template": "/membership/requests/__request_id__/rfi/",
      "data-membership-request-ignore-template": "/membership/requests/__request_id__/ignore/",
      "data-membership-request-note-add-template": "/membership/requests/__request_id__/notes/add/",
      "data-membership-request-note-summary-template": "/api/v1/membership/notes/__request_id__/summary",
      "data-membership-request-note-detail-template": "/api/v1/membership/notes/__request_id__",
      "data-membership-requests-can-send-mail": "true",
    });

    const app = mountMembershipRequestsPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-membership-requests-vue-root]"))?.not.toBeNull();
  });

  it("reads the Send Mail URL that custom-email actions open", () => {
    const root = buildRoot("data-membership-requests-root", {
      "data-membership-requests-pending-api-url": "/api/v1/membership/requests/pending",
      "data-membership-requests-on-hold-api-url": "/api/v1/membership/requests/on-hold",
      "data-membership-requests-bulk-url": "/api/v1/membership/requests/bulk",
      "data-membership-requests-clear-filter-url": "/membership/requests/",
      "data-membership-request-approve-template": "/api/v1/membership/request/__request_id__/approve",
      "data-membership-request-approve-on-hold-template": "/api/v1/membership/request/__request_id__/approve-on-hold",
      "data-membership-request-reject-template": "/api/v1/membership/request/__request_id__/reject",
      "data-membership-request-rfi-template": "/api/v1/membership/request/__request_id__/rfi",
      "data-membership-request-ignore-template": "/api/v1/membership/request/__request_id__/ignore",
      "data-membership-request-note-add-template": "/membership/requests/__request_id__/notes/add/",
      "data-membership-request-note-summary-template": "/api/v1/membership/notes/__request_id__/summary",
      "data-membership-request-note-detail-template": "/api/v1/membership/notes/__request_id__",
      "data-membership-requests-send-mail-url": "/email-tools/send-mail/",
      "data-membership-requests-can-send-mail": "true",
    });

    expect(readMembershipRequestsBootstrap(root)?.sendMailUrl).toBe("/email-tools/send-mail/");
  });

  it("drops the Send Mail URL without permission to send mail", () => {
    const root = buildRoot("data-membership-requests-root", {
      "data-membership-requests-pending-api-url": "/api/v1/membership/requests/pending",
      "data-membership-requests-on-hold-api-url": "/api/v1/membership/requests/on-hold",
      "data-membership-requests-bulk-url": "/api/v1/membership/requests/bulk",
      "data-membership-requests-clear-filter-url": "/membership/requests/",
      "data-membership-request-approve-template": "/api/v1/membership/request/__request_id__/approve",
      "data-membership-request-approve-on-hold-template": "/api/v1/membership/request/__request_id__/approve-on-hold",
      "data-membership-request-reject-template": "/api/v1/membership/request/__request_id__/reject",
      "data-membership-request-rfi-template": "/api/v1/membership/request/__request_id__/rfi",
      "data-membership-request-ignore-template": "/api/v1/membership/request/__request_id__/ignore",
      "data-membership-request-note-add-template": "/membership/requests/__request_id__/notes/add/",
      "data-membership-request-note-summary-template": "/api/v1/membership/notes/__request_id__/summary",
      "data-membership-request-note-detail-template": "/api/v1/membership/notes/__request_id__",
      "data-membership-requests-send-mail-url": "/email-tools/send-mail/",
      "data-membership-requests-can-send-mail": "false",
    });

    expect(readMembershipRequestsBootstrap(root)?.sendMailUrl).toBeUndefined();
  });

  it("leaves the page inert when required bootstrap data is missing", () => {
    const root = buildRoot("data-membership-requests-root", {
      "data-membership-requests-on-hold-api-url": "/api/v1/membership/requests/on-hold",
    });

    const app = mountMembershipRequestsPage(root);

    expect(app).toBeNull();
    expect(root.innerHTML).toBe("");
  });
});