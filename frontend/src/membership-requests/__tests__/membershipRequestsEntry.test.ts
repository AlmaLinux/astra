import { afterEach, describe, expect, it, vi } from "vitest";

import { readMembershipRequestsBootstrap } from "../types";
import { buildRoot } from "../../__tests__/helpers";

describe("mountMembershipRequestsPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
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
});
