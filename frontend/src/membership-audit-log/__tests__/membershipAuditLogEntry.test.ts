import { afterEach, describe, expect, it, vi } from "vitest";

import { mountMembershipAuditLogPage } from "../../entrypoints/membershipAuditLog";
import { buildRoot } from "../../__tests__/helpers";

describe("mountMembershipAuditLogPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("mounts when required audit-log bootstrap data exists", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ data: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 25 } }))),
    );

    const root = buildRoot("data-membership-audit-log-root", {
      "data-membership-audit-log-api-url": "/api/v1/membership/audit-log",
      "data-membership-audit-log-page-size": "50",
      "data-membership-audit-log-initial-q": "",
      "data-membership-audit-log-initial-username": "",
      "data-membership-audit-log-initial-organization": "",
    });

    const app = mountMembershipAuditLogPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-membership-audit-log-vue-root]"))?.not.toBeNull();
  });

  it("does not mount when required bootstrap data is missing", () => {
    const root = buildRoot("data-membership-audit-log-root", {
      "data-membership-audit-log-page-size": "50",
    });

    const app = mountMembershipAuditLogPage(root);

    expect(app).toBeNull();
    expect(root.innerHTML).toBe("");
  });

  it("does not mount when page-size bootstrap data is missing", () => {
    const root = buildRoot("data-membership-audit-log-root", {
      "data-membership-audit-log-api-url": "/api/v1/membership/audit-log",
    });

    const app = mountMembershipAuditLogPage(root);

    expect(app).toBeNull();
    expect(root.innerHTML).toBe("");
  });
});
