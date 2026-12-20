import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import { expectedLocalTimestamp } from "../../__tests__/helpers";
import PendingRequestsTable from "../components/PendingRequestsTable.vue";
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
  requested_at: "2026-04-21T12:00:00",
  on_hold_since: null,
  target: {
    kind: "user",
    full_name: "Alice Example",
    username: "alice",
    deleted: false,
  },
  requested_by: {
    show: true,
    username: "bob",
    full_name: "Bob Reviewer",
    deleted: false,
  },
  membership_type: {
    id: "individual",
    code: "individual",
    name: "Individual",
    category: "individual",
  },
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

describe("PendingRequestsTable", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.replaceState({}, "", "/");
  });

  function rowCells(wrapper: ReturnType<typeof mount>) {
    return wrapper.get("tbody tr").findAll("td");
  }

  it("renders response answers as text and link segments as anchors", () => {
    const wrapper = mount(PendingRequestsTable, {
      props: {
        bootstrap,
        rows: [{
          ...row,
          responses: [
            { question: "Why?", answer_text: "<b>Docs</b>", segments: [{ kind: "text", text: "<b>Docs</b>" }] },
            {
              question: "Domain",
              answer_text: "mirror.example.org",
              segments: [{ kind: "link", text: "mirror.example.org", url: "https://mirror.example.org" }],
            },
          ],
        }],
        count: 1,
        filterOptions,
        selectedFilter: "all",
        currentPage: 1,
        pageSize: 25,
        isLoading: false,
        error: "",
      },
      global: { stubs: { MembershipNotesCard: true } },
    });

    expect(wrapper.find("details b").exists()).toBe(false);
    expect(wrapper.get("details").text()).toContain("<b>Docs</b>");
    expect(wrapper.get('details a[href="https://mirror.example.org"]').text()).toBe("mirror.example.org");
  });

  it("renders legacy request metadata, response placement, requester linking, and anchor pagination", () => {
    window.history.replaceState({}, "", "/membership/requests/?filter=renewals&on_hold_page=3");

    const wrapper = mount(PendingRequestsTable, {
      props: {
        bootstrap,
        rows: [row],
        count: 300,
        filterOptions,
        selectedFilter: "renewals",
        currentPage: 6,
        pageSize: 25,
        isLoading: false,
        error: "",
      },
      global: {
        stubs: {
          MembershipNotesCard: {
            template: '<div data-membership-notes-card-stub="true"></div>',
          },
        },
      },
    });

    const bodyCells = rowCells(wrapper);
    const requestCell = bodyCells[1];
    const requestedForCell = bodyCells[2];
    const typeCell = bodyCells[3];

    expect(requestCell?.classes()).toEqual(expect.arrayContaining(["align-top", "text-muted", "text-nowrap"]));
    expect(requestCell?.attributes("style")).toContain("width: 1%;");
    expect(requestCell?.html()).toContain("<br>");
    expect(requestCell?.text()).toContain(expectedLocalTimestamp(row.requested_at));
    expect(requestedForCell?.find('a[href="/user/alice/"]').text()).toContain("Alice Example (alice)");
    expect(requestedForCell?.text()).toContain("Requested by: Bob Reviewer (bob)");
    expect(requestedForCell?.find('a[href="/user/bob/"]').text()).toBe("Bob Reviewer (bob)");
    expect(requestedForCell?.find(".mt-1").exists()).toBe(false);
    expect(requestedForCell?.find(".mt-2 [data-membership-notes-card-stub='true']").exists()).toBe(true);
    expect(requestedForCell?.text()).not.toContain("Why do you want to renew?");
    expect(typeCell?.text()).toContain("Individual");
    expect(typeCell?.text()).toContain("Renewal");
    expect(typeCell?.find("details").attributes("open")).toBeDefined();
    expect(typeCell?.find("summary").text()).toBe("Request responses");
    expect(typeCell?.find("[style='white-space: pre-wrap;']").exists()).toBe(true);
    expect(typeCell?.text()).toContain("Still contributing.");
    expect(wrapper.find(".membership-request-actions.membership-request-actions--list").exists()).toBe(true);
    expect(wrapper.find(".badge.text-bg-primary").text()).toContain("Renewal");
    // Nothing is checked yet, so Apply explains what is missing.
    expect(wrapper.get('button[type="submit"].btn.btn-outline-secondary').element.parentElement?.getAttribute("title")).toBe("Select one or more rows first.");
    expect(wrapper.findAll(".pagination .page-link").map((link) => link.text())).toEqual([
      "«",
      "1",
      "…",
      "4",
      "5",
      "6",
      "7",
      "8",
      "…",
      "12",
      "»",
    ]);
    expect(wrapper.findAll(".pagination a.page-link").map((link) => ({
      text: link.text(),
      href: link.attributes("href"),
      ariaLabel: link.attributes("aria-label") || "",
    }))).toEqual([
      { text: "«", href: "/membership/requests/?filter=renewals&pending_page=5&on_hold_page=3", ariaLabel: "Previous" },
      { text: "1", href: "/membership/requests/?filter=renewals&on_hold_page=3", ariaLabel: "" },
      { text: "4", href: "/membership/requests/?filter=renewals&pending_page=4&on_hold_page=3", ariaLabel: "" },
      { text: "5", href: "/membership/requests/?filter=renewals&pending_page=5&on_hold_page=3", ariaLabel: "" },
      { text: "6", href: "/membership/requests/?filter=renewals&pending_page=6&on_hold_page=3", ariaLabel: "" },
      { text: "7", href: "/membership/requests/?filter=renewals&pending_page=7&on_hold_page=3", ariaLabel: "" },
      { text: "8", href: "/membership/requests/?filter=renewals&pending_page=8&on_hold_page=3", ariaLabel: "" },
      { text: "12", href: "/membership/requests/?filter=renewals&pending_page=12&on_hold_page=3", ariaLabel: "" },
      { text: "»", href: "/membership/requests/?filter=renewals&pending_page=7&on_hold_page=3", ariaLabel: "Next" },
    ]);
  });

  it("labels a requester whose full name is the username once", () => {
    // The backend falls back to full_name = username for users without a display name.
    const wrapper = mount(PendingRequestsTable, {
      props: {
        bootstrap,
        rows: [{ ...row, requested_by: { show: true, username: "bob", full_name: "bob", deleted: false } }],
        count: 1,
        filterOptions,
        selectedFilter: "all",
        currentPage: 1,
        pageSize: 25,
        isLoading: false,
        error: "",
      },
      global: { stubs: { MembershipNotesCard: true } },
    });

    expect(rowCells(wrapper)[2]?.get('a[href="/user/bob/"]').text()).toBe("bob");
  });

  it("restores the filtered empty-state clear-filter affordance", () => {
    const wrapper = mount(PendingRequestsTable, {
      props: {
        bootstrap,
        rows: [],
        count: 0,
        filterOptions,
        selectedFilter: "renewals",
        currentPage: 1,
        pageSize: 25,
        isLoading: false,
        error: "",
      },
      global: {
        stubs: {
          MembershipNotesCard: true,
        },
      },
    });

    expect(wrapper.text()).toContain("No requests match this filter.");
    expect(wrapper.find('a[href="/membership/requests/"]').text()).toContain("Clear filter");
  });

  it("matches the legacy deleted-target rule and keeps deleted organizations unlinked", () => {
    const wrapper = mount(PendingRequestsTable, {
      props: {
        bootstrap,
        rows: [{
          ...row,
          target: {
            kind: "organization",
            name: "Former Org",
            organization_id: 77,
            deleted: true,
          },
        }],
        count: 1,
        filterOptions,
        selectedFilter: "all",
        currentPage: 1,
        pageSize: 25,
        isLoading: false,
        error: "",
      },
      global: {
        stubs: {
          MembershipNotesCard: true,
        },
      },
    });

    const requestedForCell = rowCells(wrapper)[2];
    expect(requestedForCell?.find('a[href="/organization/77/"]').exists()).toBe(false);
    expect(requestedForCell?.text()).toContain("Former Org");
    expect(requestedForCell?.text()).toContain("(deleted)");
  });

  it("renders loading and error states inside tbody rows", () => {
    const loadingWrapper = mount(PendingRequestsTable, {
      props: {
        bootstrap,
        rows: [],
        count: 0,
        filterOptions,
        selectedFilter: "all",
        currentPage: 1,
        pageSize: 25,
        isLoading: true,
        error: "",
      },
      global: {
        stubs: {
          MembershipNotesCard: true,
        },
      },
    });

    expect(loadingWrapper.get("tbody td").attributes("colspan")).toBe("5");
    expect(loadingWrapper.get("tbody td").text()).toContain("Loading pending requests...");
    expect(loadingWrapper.find(".alert").exists()).toBe(false);

    const errorWrapper = mount(PendingRequestsTable, {
      props: {
        bootstrap,
        rows: [],
        count: 0,
        filterOptions,
        selectedFilter: "all",
        currentPage: 1,
        pageSize: 25,
        isLoading: false,
        error: "Failed to load membership requests.",
      },
      global: {
        stubs: {
          MembershipNotesCard: true,
        },
      },
    });

    expect(errorWrapper.get("tbody td").text()).toContain("Failed to load membership requests.");
    expect(errorWrapper.find(".alert").exists()).toBe(false);
  });

  it("submits the pending screen bulk JSON payload with the accept alias and selected ids", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify({ ...bulkAnswer, approved: 1 }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(PendingRequestsTable, {
      props: {
        bootstrap,
        rows: [row],
        count: 1,
        filterOptions,
        selectedFilter: "renewals",
        currentPage: 1,
        pageSize: 25,
        isLoading: false,
        error: "",
      },
      global: {
        stubs: {
          MembershipNotesCard: true,
        },
      },
    });

    await wrapper.get<HTMLInputElement>('tbody input[type="checkbox"][name="selected"][value="101"]').setValue(true);
    await wrapper.get('select[name="bulk_action"]').setValue("accept");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [requestUrl, requestInit] = fetchMock.mock.calls[0] ?? [];
    expect(requestUrl).toBe(bootstrap.bulkUrl);
    expect(requestInit).toMatchObject({
      method: "POST",
      credentials: "same-origin",
    });
    expect(JSON.parse(String(requestInit?.body))).toEqual({
      bulk_action: "accept",
      bulk_scope: "pending",
      selected: [101],
    });
  });

  function mountPending(rows: MembershipRequestRow[]) {
    return mount(PendingRequestsTable, {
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
      },
      global: { stubs: { MembershipNotesCard: true } },
    });
  }

  it("flags discounted renewals as in-kind", () => {
    const wrapper = mountPending([{ ...row, dues: { default_usd: 20000, current_usd: 5000 } }]);

    const badge = wrapper.get('[data-membership-request-dues="101"]');
    expect(badge.text()).toBe("In-kind");
    expect(badge.attributes("title")).toBe("Pays $5,000 of $20,000");
    expect(mountPending([{ ...row, dues: { default_usd: 20000, current_usd: null } }]).find("[data-membership-request-dues]").exists()).toBe(false);
  });

  it("keeps Apply disabled, saying what is missing, until rows and an action are chosen", async () => {
    const wrapper = mountPending([row]);
    const apply = wrapper.get('button[type="submit"].btn.btn-outline-secondary');
    const tooltip = () => apply.element.parentElement?.getAttribute("title");

    expect(apply.attributes("disabled")).toBeDefined();
    expect(tooltip()).toBe("Select one or more rows first.");

    await wrapper.get<HTMLInputElement>('tbody input[type="checkbox"][name="selected"][value="101"]').setValue(true);
    expect(apply.attributes("disabled")).toBeDefined();
    expect(tooltip()).toBe("Choose a bulk action first.");

    await wrapper.get('select[name="bulk_action"]').setValue("accept");
    expect(apply.attributes("disabled")).toBeUndefined();
    expect(tooltip()).toBe("Apply selected action to checked requests");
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

    await wrapper.get<HTMLInputElement>('tbody input[type="checkbox"][name="selected"][value="101"]').setValue(true);
    await wrapper.get('select[name="bulk_action"]').setValue(action);
    await wrapper.get("form").trigger("submit");
    await new Promise((resolve) => setTimeout(resolve, 0));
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

    expect(wrapper.find(".alert-danger").exists()).toBe(false);
  });

  it("shows the pending table selected count only for rows checked in the pending table", async () => {
    const wrapper = mount(PendingRequestsTable, {
      props: {
        bootstrap,
        rows: [row, { ...row, request_id: 102, target: { ...row.target, username: "alice2", full_name: "Alice Example Two" } }],
        count: 2,
        filterOptions,
        selectedFilter: "renewals",
        currentPage: 1,
        pageSize: 25,
        isLoading: false,
        error: "",
      },
      global: {
        stubs: {
          MembershipNotesCard: true,
        },
      },
    });

    expect(wrapper.text()).not.toContain("Selected: 1");

    await wrapper.get<HTMLInputElement>('tbody input[type="checkbox"][name="selected"][value="101"]').setValue(true);

    expect(wrapper.text()).toContain("Selected: 1");
    expect(wrapper.text()).not.toContain("Selected: 2");
  });
});
