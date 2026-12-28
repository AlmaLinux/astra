import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import OnHoldRequestsSection from "../components/OnHoldRequestsSection.vue";
import type { MembershipRequestRow, MembershipRequestsBootstrap } from "../types";

const bootstrap: MembershipRequestsBootstrap = {
  clearFilterUrl: "/membership/requests/",
  pendingApiUrl: "/api/v1/membership/requests/pending",
  onHoldApiUrl: "/api/v1/membership/requests/on-hold",
  pendingPageSize: 25,
  onHoldPageSize: 10,
  bulkUrl: "/membership/requests/bulk/",
  approveTemplate: "/membership/requests/__request_id__/approve/",
  approveOnHoldTemplate: "/membership/requests/__request_id__/approve-on-hold/",
  rejectTemplate: "/membership/requests/__request_id__/reject/",
  requestInfoTemplate: "/membership/requests/__request_id__/rfi/",
  ignoreTemplate: "/membership/requests/__request_id__/ignore/",
  noteAddTemplate: "/membership/requests/__request_id__/notes/add/",
  noteSummaryTemplate: "/api/v1/membership/notes/__request_id__/summary",
  noteDetailTemplate: "/api/v1/membership/notes/__request_id__",
  canSetDues: false,
};

const row: MembershipRequestRow = {
  request_id: 88,
  status: "on_hold",
  requested_at: "2026-04-20T08:30:00+00:00",
  on_hold_since: "2026-04-21T12:00:00+00:00",
  target: { kind: "organization", name: "Acme Org", organization_id: 42, deleted: false },
  requested_by: { show: true, username: "carol", full_name: "Carol Example", deleted: false },
  membership_type: { id: "sponsor", code: "sponsor", name: "Sponsor", category: "sponsorship" },
  is_renewal: true,
  dues: { default_usd: 20000, current_usd: 5000 },
  responses: [],
};

describe("OnHoldRequestsSection", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-04-22T12:00:00+00:00"));
    window.history.replaceState({}, "", "/membership/requests/?filter=renewals&pending_page=6");
  });

  afterEach(() => {
    vi.useRealTimers();
    window.history.replaceState({}, "", "/");
  });

  function mountOnHold(rows: MembershipRequestRow[], props: Record<string, unknown> = {}) {
    return mount(OnHoldRequestsSection, {
      props: { bootstrap, rows, count: rows.length, currentPage: 1, pageSize: 10, isLoading: false, error: "", ...props },
      global: { stubs: { MembershipNotesCard: true } },
    });
  }

  it("shows how long a request has been on hold, its marks, and no way to ask again", () => {
    const card = mountOnHold([row]).get('[data-membership-request="88"]');

    expect(card.get('.card-header a[href="/organization/42/"]').text()).toBe("Acme Org");
    expect(card.text()).toContain("Requested by: Carol Example (carol)");
    expect(card.text()).toContain("Renewal");
    expect(card.get('[data-membership-request-dues="88"]').text()).toBe("In-kind");
    const answers = card.get("[data-membership-request-answers]");
    expect(answers.text()).toContain("On hold since");
    expect(answers.text()).toContain("Apr 21, 2026 (1 day ago)");
    expect(card.findAll("button").map((button) => button.text())).not.toContain("Ask for info");
  });

  it("links every page, keeping the filter and the pending page", () => {
    const wrapper = mountOnHold([row], { count: 60, currentPage: 3 });

    expect(wrapper.findAll(".pagination a.page-link").map((link) => [link.text(), link.attributes("href")])).toEqual([
      ["«", "/membership/requests/?filter=renewals&pending_page=6&on_hold_page=2"],
      ["1", "/membership/requests/?filter=renewals&pending_page=6"],
      ["2", "/membership/requests/?filter=renewals&pending_page=6&on_hold_page=2"],
      ["3", "/membership/requests/?filter=renewals&pending_page=6&on_hold_page=3"],
      ["4", "/membership/requests/?filter=renewals&pending_page=6&on_hold_page=4"],
      ["5", "/membership/requests/?filter=renewals&pending_page=6&on_hold_page=5"],
      ["6", "/membership/requests/?filter=renewals&pending_page=6&on_hold_page=6"],
      ["»", "/membership/requests/?filter=renewals&pending_page=6&on_hold_page=4"],
    ]);
  });
});
