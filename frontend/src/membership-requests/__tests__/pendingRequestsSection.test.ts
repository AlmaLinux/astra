import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import PendingRequestsSection from "../components/PendingRequestsSection.vue";
import type { MembershipRequestRow, MembershipRequestsBootstrap, PendingFilterOption } from "../types";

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

const filterOptions: PendingFilterOption[] = [
  { value: "all", count: 2 },
  { value: "renewals", count: 1 },
];

const row: MembershipRequestRow = {
  request_id: 101,
  status: "pending",
  requested_at: "2026-04-21T12:00:00+00:00",
  on_hold_since: null,
  target: { kind: "user", full_name: "Alice Example", username: "alice", deleted: false },
  requested_by: { show: true, username: "bob", full_name: "Bob Reviewer", deleted: false },
  membership_type: { id: "individual", code: "individual", name: "Individual", category: "individual" },
  is_renewal: true,
  dues: null,
  responses: [
    {
      question: "Why do you want to renew?",
      answer_text: "Because I am still active.\nStill contributing.",
      segments: [{ kind: "text", text: "Because I am still active.\nStill contributing." }],
    },
  ],
};

describe("PendingRequestsSection", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    window.history.replaceState({}, "", "/");
  });

  function mountPending(rows: MembershipRequestRow[], props: Record<string, unknown> = {}) {
    return mount(PendingRequestsSection, {
      props: {
        bootstrap,
        rows,
        count: rows.length,
        filterOptions,
        selectedFilter: "all",
        currentPage: 1,
        pageSize: 25,
        isLoading: false,
        error: "",
        ...props,
      },
      global: { stubs: { MembershipNotesCard: { template: '<div data-notes-stub="true"></div>' } } },
    });
  }

  function card(wrapper: ReturnType<typeof mountPending>, requestId = 101) {
    return wrapper.get(`[data-membership-request="${requestId}"]`);
  }

  it("heads the section with its count and labels its select-all", () => {
    const wrapper = mountPending([row], { count: 19 });

    expect(wrapper.get("h2").text()).toMatch(/^Pending\s*19$/);
    const selectAll = wrapper.get<HTMLInputElement>('input.request-checkbox--pending:not([name="selected"])');
    expect(wrapper.get(`label[for="${selectAll.attributes("id")}"]`).text()).toBe("Select all pending");
  });

  it("shows who, what and when in the card header, with the answers always open beside the notes", () => {
    const wrapper = mountPending([row]);
    const header = card(wrapper).get(".card-header");

    expect(header.get('a[href="/user/alice/"]').text()).toBe("Alice Example (alice)");
    expect(header.text()).toContain("Individual");
    expect(header.text()).toContain("Requested by: Bob Reviewer (bob)");
    expect(header.get('a[href="/user/bob/"]').text()).toBe("Bob Reviewer (bob)");
    const link = header.get('a[aria-label="Request #101"]');
    expect(link.text()).toBe("#101");
    expect(link.attributes("href")).toContain("101");
    expect(header.text()).toContain("Apr 21, 2026");

    const answers = card(wrapper).get("[data-membership-request-answers]");
    expect(answers.text()).toContain("Why do you want to renew?");
    expect(answers.get("[style='white-space: pre-wrap;']").text()).toBe("Because I am still active.\nStill contributing.");
    expect(wrapper.find("details").exists()).toBe(false);
    expect(card(wrapper).find("[data-membership-request-notes] [data-notes-stub]").exists()).toBe(true);
  });

  it("renders response answers as text and link segments as anchors", () => {
    const wrapper = mountPending([{
      ...row,
      responses: [
        { question: "Why?", answer_text: "<b>Docs</b>", segments: [{ kind: "text", text: "<b>Docs</b>" }] },
        {
          question: "Domain",
          answer_text: "mirror.example.org",
          segments: [{ kind: "link", text: "mirror.example.org", url: "https://mirror.example.org" }],
        },
        { question: "Anything else?", answer_text: "", segments: [] },
      ],
    }]);
    const answers = card(wrapper).get("[data-membership-request-answers]");

    expect(answers.find("b").exists()).toBe(false);
    expect(answers.text()).toContain("<b>Docs</b>");
    expect(answers.get('a[href="https://mirror.example.org"]').text()).toBe("mirror.example.org");
    expect(answers.text()).toContain("Anything else?");
  });

  it("leaves no empty column for a request without answers", () => {
    const wrapper = mountPending([{ ...row, responses: [] }]);

    expect(card(wrapper).find("[data-membership-request-answers]").exists()).toBe(false);
    expect(card(wrapper).find("[data-membership-request-notes]").exists()).toBe(true);
  });

  it("marks renewals and discounted renewals", () => {
    const wrapper = mountPending([{ ...row, dues: { default_usd: 20000, current_usd: 5000 } }]);

    expect(card(wrapper).get(".badge.text-bg-primary").text()).toBe("Renewal");
    const badge = wrapper.get('[data-membership-request-dues="101"]');
    expect(badge.text()).toBe("In-kind");
    expect(badge.attributes("title")).toBe("Pays $5,000 of $20,000");

    const plain = mountPending([{ ...row, is_renewal: false, dues: { default_usd: 20000, current_usd: null } }]);
    expect(plain.find("[data-membership-request-dues]").exists()).toBe(false);
    expect(plain.find(".badge.text-bg-primary").exists()).toBe(false);
  });

  it("keeps a deleted organization unlinked and says it is deleted", () => {
    const wrapper = mountPending([{ ...row, target: { kind: "organization", name: "Former Org", organization_id: 77, deleted: true } }]);
    const header = card(wrapper).get(".card-header");

    expect(header.find('a[href="/organization/77/"]').exists()).toBe(false);
    expect(header.text()).toMatch(/Former Org\s*\(deleted\)/);
  });

  it("labels a requester whose full name is the username once", () => {
    // The backend falls back to full_name = username for users without a display name.
    const wrapper = mountPending([{ ...row, requested_by: { show: true, username: "bob", full_name: "bob", deleted: false } }]);

    expect(card(wrapper).get('a[href="/user/bob/"]').text()).toBe("bob");
  });

  it("links every page, keeping the filter and the on-hold page", () => {
    window.history.replaceState({}, "", "/membership/requests/?filter=renewals&on_hold_page=3");
    const wrapper = mountPending([row], { count: 300, selectedFilter: "renewals", currentPage: 6 });

    expect(wrapper.findAll(".pagination a.page-link").map((link) => [link.text(), link.attributes("href")])).toEqual([
      ["«", "/membership/requests/?filter=renewals&pending_page=5&on_hold_page=3"],
      ["1", "/membership/requests/?filter=renewals&on_hold_page=3"],
      ["4", "/membership/requests/?filter=renewals&pending_page=4&on_hold_page=3"],
      ["5", "/membership/requests/?filter=renewals&pending_page=5&on_hold_page=3"],
      ["6", "/membership/requests/?filter=renewals&pending_page=6&on_hold_page=3"],
      ["7", "/membership/requests/?filter=renewals&pending_page=7&on_hold_page=3"],
      ["8", "/membership/requests/?filter=renewals&pending_page=8&on_hold_page=3"],
      ["12", "/membership/requests/?filter=renewals&pending_page=12&on_hold_page=3"],
      ["»", "/membership/requests/?filter=renewals&pending_page=7&on_hold_page=3"],
    ]);
  });

  it("offers to clear a filter that matches nothing", () => {
    const wrapper = mountPending([], { selectedFilter: "renewals" });

    expect(wrapper.text()).toContain("No requests match this filter.");
    expect(wrapper.find('a[href="/membership/requests/"]').text()).toContain("Clear filter");
  });

  it("shows loading only without cards, and failure in their place", () => {
    expect(mountPending([], { isLoading: true }).text()).toContain("Loading pending requests...");

    const reloading = mountPending([row], { isLoading: true });
    expect(reloading.text()).not.toContain("Loading pending requests...");
    expect(reloading.find("[data-membership-request]").exists()).toBe(true);
    expect(reloading.get("section").attributes("aria-busy")).toBe("true");

    const failed = mountPending([], { error: "Failed to load membership requests." });
    expect(failed.text()).toContain("Failed to load membership requests.");
    expect(failed.text()).not.toContain("No pending requests.");
  });

  it("keeps Apply disabled, saying what is missing, until requests and an action are chosen", async () => {
    const wrapper = mountPending([row]);
    const apply = wrapper.get('button[type="submit"]');
    const tooltip = () => apply.element.parentElement?.getAttribute("title");

    expect(apply.attributes("disabled")).toBeDefined();
    expect(tooltip()).toBe("Select one or more rows first.");

    await wrapper.get<HTMLInputElement>('input[name="selected"][type="checkbox"][value="101"]').setValue(true);
    expect(apply.attributes("disabled")).toBeDefined();
    expect(tooltip()).toBe("Choose a bulk action first.");

    await wrapper.get('select[name="bulk_action"]').setValue("accept");
    expect(apply.attributes("disabled")).toBeUndefined();
    expect(tooltip()).toBe("Apply selected action to checked requests");
  });

  it("counts the selected requests", async () => {
    const wrapper = mountPending([row, { ...row, request_id: 102 }]);
    expect(wrapper.text()).not.toContain("Selected:");

    await wrapper.get<HTMLInputElement>('input[name="selected"][type="checkbox"][value="101"]').setValue(true);

    expect(wrapper.text()).toContain("Selected: 1");
  });

  const bulkAnswer = {
    ok: true,
    approved: 0,
    rejected: 0,
    ignored: 0,
    failures: 0,
    group_sync_failures: 0,
    already_in_target: 0,
    skipped_discounted: [] as number[],
  };

  async function bulkApplyOnOneRow(action: string, answer: Record<string, unknown>) {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(answer))));
    const wrapper = mountPending([row]);

    await wrapper.get<HTMLInputElement>('input[name="selected"][type="checkbox"][value="101"]').setValue(true);
    await wrapper.get('select[name="bulk_action"]').setValue(action);
    await wrapper.get("form").trigger("submit");
    if (action === "ignore") {
      await wrapper.get('[data-test="bulk-ignore-confirm"]').trigger("click");
    }
    await flushPromises();
    return wrapper;
  }

  it("explains which requests bulk approval left for individual review", async () => {
    const wrapper = await bulkApplyOnOneRow("accept", { ...bulkAnswer, skipped_discounted: [101] });

    expect(wrapper.text()).toContain("Approved 0 of 1; skipped 1 discounted renewal (#101)");
  });

  it("reports the requests a pending bulk action failed on", async () => {
    for (const [action, answer, expected] of [
      ["accept", { ...bulkAnswer, failures: 1 }, "Approved 0 of 1; 1 failed."],
      ["reject", { ...bulkAnswer, failures: 1 }, "Rejected 0 of 1; 1 failed."],
      ["ignore", { ...bulkAnswer, ignored: 1, failures: 1 }, "Ignored 1 of 1; 1 failed."],
    ] as const) {
      const wrapper = await bulkApplyOnOneRow(action, answer);
      expect(wrapper.text(), action).toContain(expected);
    }
  });

  it("is silent when the whole bulk action went through", async () => {
    const wrapper = await bulkApplyOnOneRow("accept", { ...bulkAnswer, approved: 1 });

    expect(wrapper.find(".text-danger").exists()).toBe(false);
  });
});
