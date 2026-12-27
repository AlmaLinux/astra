import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import MembershipRequestActionModal from "../components/MembershipRequestActionModal.vue";
import MembershipRequestsPage from "../MembershipRequestsPage.vue";
import type { MembershipRequestsBootstrap } from "../types";

const bootstrap: MembershipRequestsBootstrap = {
  clearFilterUrl: "/membership/requests/",
  pendingApiUrl: "/api/v1/membership/requests/pending",
  onHoldApiUrl: "/api/v1/membership/requests/on-hold",
  pendingPageSize: 25,
  onHoldPageSize: 10,
  bulkUrl: "/api/v1/membership/requests/bulk",
  approveTemplate: "/membership/requests/__request_id__/approve/",
  approveOnHoldTemplate: "/api/v1/membership/request/__request_id__/approve-on-hold",
  rejectTemplate: "/membership/requests/__request_id__/reject/",
  requestInfoTemplate: "/membership/requests/__request_id__/rfi/",
  ignoreTemplate: "/membership/requests/__request_id__/ignore/",
  noteAddTemplate: "/membership/requests/__request_id__/notes/add/",
  noteSummaryTemplate: "/api/v1/membership/notes/__request_id__/summary",
  noteDetailTemplate: "/api/v1/membership/notes/__request_id__",
  canSetDues: false,
};

describe("MembershipRequestsPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads pending and on-hold tables from the existing queue endpoints", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/v1/membership/requests/pending")) {
        return new Response(
          JSON.stringify({
            pagination: { count: 1, page: 1, num_pages: 1, page_size: 25 },
            pending_filter: {
              selected: "all",
              options: [
                { value: "all", count: 1 },
                { value: "renewals", count: 0 },
              ],
            },
            data: [
              {
                request_id: 10,
                status: "pending",
                requested_at: "2026-04-21T12:00:00+00:00",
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
                is_renewal: false,
                responses: [],
              },
            ],
          }),
        );
      }

      return new Response(
        JSON.stringify({
          pagination: { count: 1, page: 1, num_pages: 1, page_size: 25 },
          data: [
            {
              request_id: 11,
              status: "on_hold",
              requested_at: "2026-04-20T12:00:00+00:00",
              on_hold_since: "2026-04-20T12:00:00+00:00",
              target: {
                kind: "organization",
                name: "Acme Org",
                organization_id: 42,
                deleted: false,
              },
              requested_by: {
                show: true,
                username: "bob",
                full_name: "Bob Reviewer",
                deleted: false,
              },
              membership_type: {
                id: "sponsor",
                code: "sponsor",
                name: "Sponsor",
                category: "sponsorship",
              },
              is_renewal: true,
              responses: [],
            },
          ],
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipRequestsPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(fetchMock.mock.calls[0]?.[0]).toContain("queue_filter=all");
    expect(fetchMock.mock.calls[0]?.[0]).toContain("page_size=25");
    expect(fetchMock.mock.calls[1]?.[0]).toContain("page_size=10");
    expect(wrapper.findAll("h2").map((heading) => heading.text().replace(/\s+/g, " "))).toEqual(["Pending 1", "On hold 1"]);
    expect(wrapper.text()).toContain("Alice Example (alice)");
    expect(wrapper.text()).toContain("Acme Org");
    expect(wrapper.text()).toContain("Requested by: Bob Reviewer (bob)");
    expect(wrapper.findAll("#requests-filter option").map((option) => option.text())).toEqual(["All (1)", "Renewals (0)"]);
    expect(wrapper.text()).toContain("Approve");
    expect(wrapper.text()).toContain("Reject");
    expect(wrapper.find('a[href="/organization/42/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/user/bob/"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("Select all pending");
    expect(wrapper.text()).toContain("Select all on hold");
  });

  it("renders inline table errors instead of failing the route when queue loads fail", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        const label = url.includes("pending") ? "pending" : "on-hold";
        return new Response(JSON.stringify({ error: `Failed to load ${label}.` }), { status: 503 });
      }),
    );

    const wrapper = mount(MembershipRequestsPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Failed to load membership requests.");
    expect(wrapper.text()).toContain("On hold");
  });

  it("starts every request's notes closed and loads only the ones that are opened", async () => {
    const requestRow = (requestId: number) => ({
      request_id: requestId,
      status: "pending",
      requested_at: "2026-04-21T12:00:00+00:00",
      on_hold_since: null,
      target: { kind: "user", username: `user${requestId}`, full_name: `User ${requestId}`, deleted: false },
      requested_by: { show: false, username: "", full_name: "", deleted: false },
      membership_type: { id: "individual", code: "individual", name: "Individual", category: "individual" },
      is_renewal: false,
      dues: null,
      responses: [],
    });
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith(bootstrap.pendingApiUrl)) {
        return new Response(JSON.stringify({ data: [requestRow(1), requestRow(2)], pagination: { count: 2, page: 1, num_pages: 1, page_size: 25 } }));
      }
      if (url.startsWith(bootstrap.onHoldApiUrl)) {
        return new Response(JSON.stringify({ data: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 10 } }));
      }
      if (url.endsWith("/summary")) {
        return new Response(JSON.stringify({ note_count: 0, approvals: 0, disapprovals: 0, current_user_vote: null }));
      }
      return new Response(JSON.stringify({ groups: [], avatar_urls: {} }));
    });
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(MembershipRequestsPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.findAll("[data-membership-notes-messages]")).toHaveLength(0);

    await wrapper.get('[data-membership-request="1"] [data-membership-notes-toggle="1"]').trigger("click");
    await flushPromises();

    expect(wrapper.findAll("[data-membership-notes-messages]")).toHaveLength(1);
    const notesLoaded = fetchMock.mock.calls.map(([url]) => String(url).split("?")[0]).filter((url) => /\/notes\/\d+$/.test(url!));
    expect(notesLoaded).toEqual(["/api/v1/membership/notes/1"]);
  });

  it("warns when an action taken for a custom email has nobody to email", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ data: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 25 } })));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(MembershipRequestsPage, { props: { bootstrap } });
    await flushPromises();
    const loadsBefore = fetchMock.mock.calls.length;

    wrapper.getComponent(MembershipRequestActionModal).vm.$emit("success", {
      actionKind: "reject",
      requestStatus: "pending",
      payload: { ok: true, warning: "No recipient is available for a custom email." },
    });
    await flushPromises();

    expect(fetchMock.mock.calls.length).toBeGreaterThan(loadsBefore);
    expect(wrapper.get('[data-test="membership-requests-action-warning"]').text()).toBe("No recipient is available for a custom email.");
  });

  it("refetches the pending table when the queue filter changes", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/v1/membership/requests/pending") && url.includes("queue_filter=renewals")) {
        return new Response(
          JSON.stringify({
            pagination: { count: 0, page: 1, num_pages: 1, page_size: 25 },
            pending_filter: {
              selected: "renewals",
              options: [
                { value: "all", count: 1 },
                { value: "renewals", count: 0 },
              ],
            },
            data: [],
          }),
        );
      }

      if (url.startsWith("/api/v1/membership/requests/pending")) {
        return new Response(
          JSON.stringify({
            pagination: { count: 1, page: 1, num_pages: 1, page_size: 25 },
            pending_filter: {
              selected: "all",
              options: [
                { value: "all", count: 1 },
                { value: "renewals", count: 0 },
              ],
            },
            data: [],
          }),
        );
      }

      return new Response(
        JSON.stringify({ data: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 25 } }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipRequestsPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    await wrapper.get('select[name="filter"]').setValue("renewals");
    await flushPromises();
    await flushPromises();

    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("queue_filter=renewals"))).toBe(true);
  });

  it("approves on-hold requests with one bulk POST and reports what failed after reloading the table", async () => {
    const onHoldRows = [11, 12].map((requestId) => ({
      request_id: requestId,
      status: "on_hold",
      requested_at: "2026-04-20T12:00:00+00:00",
      on_hold_since: "2026-04-20T12:00:00+00:00",
      target: {
        kind: "organization" as const,
        name: `Acme Org ${requestId}`,
        organization_id: requestId,
        deleted: false,
      },
      requested_by: {
        show: true,
        username: "bob",
        full_name: "Bob Reviewer",
        deleted: false,
      },
      membership_type: {
        id: "sponsor",
        code: "sponsor",
        name: "Sponsor",
        category: "sponsorship",
      },
      is_renewal: false,
      responses: [],
    }));

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.startsWith("/api/v1/membership/requests/pending")) {
        return new Response(
          JSON.stringify({
            pagination: { count: 0, page: 1, num_pages: 1, page_size: 25 },
            pending_filter: {
              selected: "all",
              options: [
                { value: "all", count: 0 },
                { value: "renewals", count: 0 },
              ],
            },
            data: [],
          }),
        );
      }

      if (url.startsWith("/api/v1/membership/requests/on-hold")) {
        return new Response(
          JSON.stringify({
            pagination: { count: onHoldRows.length, page: 1, num_pages: 1, page_size: 25 },
            data: onHoldRows,
          }),
        );
      }

      if (url === bootstrap.bulkUrl) {
        return new Response(
          JSON.stringify({
            ok: true,
            approved: 1,
            failures: 1,
            group_sync_failures: 0,
            already_in_target: 0,
            skipped_discounted: [],
          }),
          { status: 200 },
        );
      }

      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipRequestsPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: true,
        },
      },
    });

    await flushPromises();
    await flushPromises();

    await wrapper.get<HTMLInputElement>('input[type="checkbox"][name="selected"][value="11"]').setValue(true);
    await wrapper.get<HTMLInputElement>('input[type="checkbox"][name="selected"][value="12"]').setValue(true);
    await wrapper.findAll('select[name="bulk_action"]')[1]!.setValue("accept");
    const onHoldBulkForm = wrapper.findAll("form").find((form) => form.find('input[name="bulk_scope"][value="on_hold"]').exists());
    expect(onHoldBulkForm).toBeTruthy();
    await onHoldBulkForm!.trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("Committee override justification:");

    await wrapper.get("#membership-request-action-text").setValue("Committee approved after reviewing the response.");
    await wrapper.get('.modal .btn.btn-success').trigger("click");
    await flushPromises();
    await flushPromises();

    const bulkCalls = fetchMock.mock.calls.filter(([url]) => String(url) === bootstrap.bulkUrl);
    expect(bulkCalls).toHaveLength(1);
    expect(JSON.parse(String(bulkCalls[0]![1]?.body))).toEqual({
      bulk_scope: "on_hold",
      bulk_action: "approve",
      selected: [11, 12],
      justification: "Committee approved after reviewing the response.",
    });
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("approve-on-hold"))).toBe(false);

    const onHoldLoads = fetchMock.mock.calls.filter(([url]) => String(url).startsWith(bootstrap.onHoldApiUrl));
    expect(onHoldLoads.length).toBeGreaterThanOrEqual(2);
    expect(wrapper.get('[data-test="membership-requests-action-warning"]').text()).toContain("Approved 1 of 2; 1 failed");
  });
});