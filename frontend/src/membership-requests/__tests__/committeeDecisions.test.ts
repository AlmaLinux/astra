import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import MembershipRequestActionModal from "../components/MembershipRequestActionModal.vue";
import MembershipRequestsPage from "../MembershipRequestsPage.vue";
import { noteActionLabel } from "../noteActions";
import { bulkResultSuccess, bulkResultWarning, type MembershipRequestActionIntent, type MembershipRequestsBootstrap } from "../types";

const bootstrap: MembershipRequestsBootstrap = {
  clearFilterUrl: "/membership/requests/",
  pendingApiUrl: "/api/v1/membership/requests/pending",
  onHoldApiUrl: "/api/v1/membership/requests/on-hold",
  pendingPageSize: 25,
  onHoldPageSize: 10,
  bulkUrl: "/api/v1/membership/requests/bulk",
  approveTemplate: "/api/v1/membership/request/__request_id__/approve",
  approveOnHoldTemplate: "/api/v1/membership/request/__request_id__/approve-on-hold",
  rejectTemplate: "/api/v1/membership/request/__request_id__/reject",
  requestInfoTemplate: "/api/v1/membership/request/__request_id__/rfi",
  ignoreTemplate: "/api/v1/membership/request/__request_id__/ignore",
  noteAddTemplate: "/api/v1/membership/notes/__request_id__/add",
  noteSummaryTemplate: "/api/v1/membership/notes/__request_id__/summary",
  noteDetailTemplate: "/api/v1/membership/notes/__request_id__",
  canSetDues: false,
};

function row(requestId: number, embargoedCountryCode: string | null) {
  return {
    request_id: requestId,
    status: "pending",
    requested_at: "2026-04-21T12:00:00+00:00",
    on_hold_since: null,
    target: { kind: "user", username: "regular06", full_name: "Regular 06 User", deleted: false },
    requested_by: { show: false, username: "", full_name: "", deleted: false },
    membership_type: { id: "mirror", code: "mirror", name: "Mirror", category: "mirror" },
    is_renewal: false,
    dues: null,
    embargoed_country_code: embargoedCountryCode,
    responses: [],
  };
}

function queue(rows: unknown[]) {
  return {
    pagination: { count: rows.length, page: 1, num_pages: 1, page_size: 25 },
    pending_filter: { selected: "all", options: [{ value: "all", count: rows.length }] },
    data: rows,
  };
}

const embargoed: MembershipRequestActionIntent = {
  requestId: 15548,
  requestStatus: "pending",
  actionKind: "approve",
  actionUrl: "/api/v1/membership/request/15548/approve",
  requestTarget: "regular06",
  requestTargetLabel: "Regular 06 User (regular06)",
  requestTargetName: "Regular 06 User",
  membershipType: "Mirror",
  embargoedCountryCode: "CU",
  sendMailUrl: "/email-tools/send-mail/",
};

function button(wrapper: ReturnType<typeof mount>, text: string) {
  return wrapper.findAll("button").find((candidate) => candidate.text() === text)!;
}

function stubFetch(respond: (url: string) => unknown) {
  const fetchMock = vi.fn(async (url: string, _init?: RequestInit) => new Response(JSON.stringify(respond(url))));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("committee decisions", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
  });

  it.each(["Approve", "Approve and write email"])("asks to check an embargo before %s", async (label) => {
    const fetchMock = stubFetch(() => ({ ok: true }));
    const wrapper = mount(MembershipRequestActionModal, { props: { action: embargoed } });

    expect(wrapper.get(".alert-warning").text()).toBe(
      "Compliance warning: the declared country of residence, Cuba, is on the list of embargoed countries.",
    );
    expect(wrapper.text()).toContain("Approve the Mirror request #15548 from Regular 06 User (regular06)?");
    expect(button(wrapper, label).attributes("disabled")).toBeDefined();

    await wrapper.get('input[type="checkbox"]').setValue(true);
    expect(wrapper.get("label.form-check-label").text()).toBe("I have checked this with the committee");
    await button(wrapper, label).trigger("click");
    await flushPromises();

    const body = fetchMock.mock.calls[0]![1]!.body as FormData;
    expect(body.get("embargo_confirmed")).toBe("1");
  });

  it("asks about the embargo again for the next request, and not at all to reject", async () => {
    const wrapper = mount(MembershipRequestActionModal, { props: { action: embargoed } });
    await wrapper.get('input[type="checkbox"]').setValue(true);

    await wrapper.setProps({ action: { ...embargoed, requestId: 15549 } });
    expect(button(wrapper, "Approve").attributes("disabled")).toBeDefined();

    await wrapper.setProps({ action: { ...embargoed, actionKind: "reject" } });
    expect(wrapper.find('input[type="checkbox"]').exists()).toBe(false);
    expect(button(wrapper, "Reject").attributes("disabled")).toBeUndefined();
  });

  it("names who a bulk approval skipped, and why", () => {
    const result = {
      approved: 2,
      rejected: 0,
      ignored: 0,
      failures: 0,
      group_sync_failures: 0,
      already_in_target: 0,
      skipped_discounted: [],
      skipped_embargoed: [7],
      skipped_country_unknown: [] as number[],
    };
    const names = { 7: "Regular 06 User", 9: "Acme Org" };

    expect(bulkResultWarning("approve", 3, result, names)).toBe(
      "2 approved. 1 skipped: Regular 06 User (embargoed country). Decide it on its own.",
    );
    expect(bulkResultSuccess("approve", 3, result)).toBe("");
    expect(bulkResultWarning("approve", 4, { ...result, failures: 1, skipped_country_unknown: [9] }, names)).toBe(
      "Approved 2 of 4; 1 failed. 2 skipped: Regular 06 User (embargoed country), Acme Org (country couldn't be read). Decide them on their own.",
    );
  });

  it("badges an embargoed request and says what was decided, with the menu following", async () => {
    document.body.innerHTML =
      '<span data-review-badge="sidebar" class="badge text-bg-danger">2</span><div id="app"></div>';
    let rows = [row(15574, "CU"), row(15575, null)];
    stubFetch((url) => {
      if (url.endsWith("/approve")) {
        rows = [row(15575, null)];
        return { ok: true, message: "Approved request for regular06.", email_queued: true };
      }
      return url.startsWith(bootstrap.pendingApiUrl) ? queue(rows) : queue([]);
    });
    const wrapper = mount(MembershipRequestsPage, {
      props: { bootstrap },
      attachTo: "#app",
      global: { stubs: { MembershipNotesCard: true } },
    });
    await flushPromises();

    const card = wrapper.get('[data-membership-request="15574"]');
    expect(card.get(".badge.text-bg-warning").text()).toBe("Embargoed country");
    expect(wrapper.get('[data-membership-request="15575"]').text()).not.toContain("Embargoed country");

    await card.get('button[aria-label="Approve request #15574"]').trigger("click");
    await wrapper.get('input[type="checkbox"].embargo-check').setValue(true);
    await wrapper.get('[role="dialog"] button.btn-success').trigger("click");
    await flushPromises();

    const notice = wrapper.get('[data-test="decision-notice"]');
    expect(notice.text()).toContain("Approved the Mirror request from Regular 06 User. An email is on its way.");
    expect(notice.get("a").text()).toBe("View request #15574");
    expect(document.activeElement).toBe(notice.element);
    expect(notice.element.closest('[role="status"]')).not.toBeNull();
    expect(document.querySelector('[data-review-badge="sidebar"]')!.textContent).toBe("1");
  });

  it.each([
    ["reject", "Rejected the Mirror request from Regular 06 User.", "An email is on its way.", { email_queued: true }],
    ["rfi", "Asked for info on the Mirror request from Regular 06 User.", "No email was sent.", { email_queued: false }],
    ["ignore", "Ignored the Mirror request from Regular 06 User.", "No email goes out.", {}],
    ["approve", "Request for regular06 is already approved.", "", { message: "Request for regular06 is already approved." }],
  ])("words a %s", async (actionKind, lead, rest, payload) => {
    const { decisionNotice } = await import("../types");

    const notice = decisionNotice({
      action: { ...embargoed, actionKind: actionKind as MembershipRequestActionIntent["actionKind"] },
      payload,
    });

    expect([notice?.lead, notice?.text]).toEqual([lead, rest]);
  });

  it("words the note of an approval that was checked against the embargo", () => {
    expect(noteActionLabel({ type: "request_approved", embargoed_country: "CU" })).toBe(
      "Request approved, embargoed country checked with the committee (Cuba)",
    );
  });
});
