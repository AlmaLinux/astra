import { flushPromises, mount } from "@vue/test-utils";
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
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
    window.history.replaceState({}, "", "/");
  });

  function mountOnHold(rows: MembershipRequestRow[], props: Record<string, unknown> = {}) {
    return mount(OnHoldRequestsSection, {
      props: { bootstrap, rows, count: rows.length, currentPage: 1, pageSize: 10, isLoading: false, error: "", ...props },
      global: { stubs: { MembershipNotesCard: true } },
    });
  }

  it("heads the section with its count and labels its select-all", () => {
    const wrapper = mountOnHold([row]);

    expect(wrapper.get("h2").text()).toMatch(/^On hold\s*1$/);
    const selectAll = wrapper.get<HTMLInputElement>('input.request-checkbox--on-hold:not([name="selected"])');
    expect(wrapper.get(`label[for="${selectAll.attributes("id")}"]`).text()).toBe("Select all on hold");
  });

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

  it("shows loading only without cards, and failure in their place", () => {
    expect(mountOnHold([], { isLoading: true }).text()).toContain("Loading on-hold requests...");
    expect(mountOnHold([], { error: "Failed to load membership requests." }).text()).toContain("Failed to load membership requests.");
  });

  it("offers the accept bulk action alongside reject and ignore", () => {
    const options = mountOnHold([row]).findAll('select[name="bulk_action"] option').slice(1);

    expect(options.map((option) => [option.attributes("value"), option.text()])).toEqual([
      ["accept", "Accept"],
      ["reject", "Reject"],
      ["ignore", "Ignore"],
    ]);
  });

  it("emits an approve-on-hold bulk intent instead of posting the accept action to the bulk endpoint", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ok: true })));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mountOnHold([row]);

    await wrapper.get<HTMLInputElement>('input[name="selected"][type="checkbox"][value="88"]').setValue(true);
    await wrapper.get('select[name="bulk_action"]').setValue("accept");
    await wrapper.get('form input[name="bulk_scope"]').trigger("submit");
    await flushPromises();

    expect(fetchMock).not.toHaveBeenCalled();
    expect(wrapper.emitted("bulk-approve-on-hold")).toEqual([[{ requestIds: [88] }]]);
  });
});
