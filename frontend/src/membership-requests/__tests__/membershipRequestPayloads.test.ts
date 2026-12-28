// What the queue page sends to the server, and when: the committee approves and rejects real
// memberships from here, so these bodies must not change with the page's layout.
import { flushPromises, mount, type DOMWrapper, type VueWrapper } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import MembershipRequestsPage from "../MembershipRequestsPage.vue";
import type { MembershipRequestRow, MembershipRequestsBootstrap } from "../types";

const bootstrap: MembershipRequestsBootstrap = {
  clearFilterUrl: "/membership/requests/",
  pendingApiUrl: "/api/v1/membership/requests/pending",
  onHoldApiUrl: "/api/v1/membership/requests/on-hold",
  pendingPageSize: 2,
  onHoldPageSize: 2,
  bulkUrl: "/api/v1/membership/requests/bulk",
  approveTemplate: "/api/v1/membership/request/__request_id__/approve",
  approveOnHoldTemplate: "/api/v1/membership/request/__request_id__/approve-on-hold",
  rejectTemplate: "/api/v1/membership/request/__request_id__/reject",
  requestInfoTemplate: "/api/v1/membership/request/__request_id__/rfi",
  ignoreTemplate: "/api/v1/membership/request/__request_id__/ignore",
  sendMailUrl: "/email-tools/send-mail/",
  noteAddTemplate: "/api/v1/membership/notes/__request_id__/add",
  noteSummaryTemplate: "/api/v1/membership/notes/__request_id__/summary",
  noteDetailTemplate: "/api/v1/membership/notes/__request_id__",
  canSetDues: false,
};

function row(requestId: number, status: "pending" | "on_hold"): MembershipRequestRow {
  return {
    request_id: requestId,
    status,
    requested_at: "2026-04-21T12:00:00+00:00",
    on_hold_since: status === "on_hold" ? "2026-04-22T12:00:00+00:00" : null,
    target: { kind: "user", username: `user${requestId}`, full_name: `User ${requestId}`, deleted: false },
    requested_by: { show: false, username: "", full_name: "", deleted: false },
    membership_type: { id: "individual", code: "individual", name: "Individual", category: "individual" },
    is_renewal: false,
    dues: null,
    responses: [{ question: "Contributions", answer_text: "Docs", segments: [{ kind: "text", text: "Docs" }] }],
  };
}

const PENDING_PAGES: Record<string, MembershipRequestRow[]> = {
  "1": [row(101, "pending"), row(102, "pending")],
  "2": [row(103, "pending")],
};
const ON_HOLD_ROWS = [row(201, "on_hold"), row(202, "on_hold")];

interface Post {
  url: string;
  body: unknown;
}

function stubServer() {
  const posts: Post[] = [];
  const gets: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === "POST") {
      const body = init.body;
      posts.push({ url, body: body instanceof FormData ? Object.fromEntries(body.entries()) : JSON.parse(String(body)) });
      return new Response(JSON.stringify({
        ok: true, approved: 0, rejected: 0, ignored: 0, failures: 0, group_sync_failures: 0, already_in_target: 0, skipped_discounted: [],
      }));
    }
    gets.push(url);
    const page = new URL(url, "http://testserver").searchParams.get("page") ?? "1";
    if (url.startsWith(bootstrap.pendingApiUrl)) {
      return new Response(JSON.stringify({
        data: PENDING_PAGES[page],
        pagination: { count: 3, page: Number(page), num_pages: 2, page_size: 2 },
      }));
    }
    if (url.startsWith(bootstrap.onHoldApiUrl)) {
      return new Response(JSON.stringify({ data: ON_HOLD_ROWS, pagination: { count: 2, page: 1, num_pages: 1, page_size: 2 } }));
    }
    return new Response(JSON.stringify({ note_count: 0, approvals: 0, disapprovals: 0, current_user_vote: null }));
  }));
  return { posts, gets };
}

async function mountPage(options: { notes?: boolean } = {}): Promise<VueWrapper> {
  const wrapper = mount(MembershipRequestsPage, {
    props: { bootstrap },
    global: { stubs: options.notes ? {} : { MembershipNotesCard: true } },
  });
  await flushPromises();
  return wrapper;
}

function checkbox(wrapper: VueWrapper, requestId: number) {
  return wrapper.get<HTMLInputElement>(`input[type="checkbox"][name="selected"][value="${requestId}"]`);
}

// The row (or card) that holds one request.
function requestBlock(wrapper: VueWrapper, requestId: number): DOMWrapper<Element> {
  const block = wrapper.findAll("tbody tr, [data-membership-request]")
    .find((node) => node.find(`input[type="checkbox"][value="${requestId}"]`).exists());
  if (!block) {
    throw new Error(`No block for request ${requestId}`);
  }
  return block;
}

// 0 is the pending section, 1 the on-hold one.
function bulkForm(wrapper: VueWrapper, section: 0 | 1) {
  return wrapper.findAll("form").filter((form) => form.find('select[name="bulk_action"]').exists())[section]!;
}

async function applyBulk(wrapper: VueWrapper, section: 0 | 1, action: string): Promise<void> {
  await bulkForm(wrapper, section).get('select[name="bulk_action"]').setValue(action);
  await bulkForm(wrapper, section).trigger("submit");
  await flushPromises();
}

function selectAll(wrapper: VueWrapper, scope: "pending" | "on-hold") {
  return wrapper.get<HTMLInputElement>(`input.request-checkbox--${scope}:not([name="selected"])`);
}

function checkedIds(wrapper: VueWrapper): string[] {
  return wrapper.findAll<HTMLInputElement>('input[type="checkbox"][name="selected"]')
    .filter((input) => input.element.checked)
    .map((input) => input.element.value);
}

describe("MembershipRequestsPage requests sent", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    window.history.replaceState({}, "", "/");
  });

  it.each([
    [101, "Approve this request", "approve", "", {}],
    [101, "Reject this request", "reject", "No thanks.", { reason: "No thanks." }],
    [102, "Request information and put on hold", "rfi", "Which mirror?", { rfi_message: "Which mirror?" }],
    [102, "Ignore this request", "ignore", "", {}],
    [201, "Approve this on-hold request with committee override", "approve-on-hold", "Checked.", { justification: "Checked." }],
    [202, "Reject this request", "reject", "", {}],
    [202, "Ignore this request", "ignore", "", {}],
  ])("sends request %i '%s' to its own endpoint", async (requestId, title, path, message, body) => {
    const { posts } = stubServer();
    const wrapper = await mountPage();

    await requestBlock(wrapper, requestId).get(`button[title="${title}"]`).trigger("click");
    if (message) {
      await wrapper.get("#membership-request-action-text").setValue(message);
    }
    await wrapper.findAll(".modal-footer button").at(-1)!.trigger("click");
    await flushPromises();

    expect(posts).toEqual([{ url: `/api/v1/membership/request/${requestId}/${path}`, body }]);
  });

  it.each(["pending", "on_hold"])("bulk rejects and ignores only the %s section's selection", async (scope) => {
    const { posts } = stubServer();
    const wrapper = await mountPage();
    const section = scope === "pending" ? 0 : 1;
    const selected = scope === "pending" ? [102] : [202];

    for (const action of ["reject", "ignore"]) {
      await checkbox(wrapper, 102).setValue(true);
      await checkbox(wrapper, 202).setValue(true);
      await applyBulk(wrapper, section, action);
      if (action === "ignore") {
        await wrapper.get('[data-test="bulk-ignore-confirm"]').trigger("click");
        await flushPromises();
      }
      expect(posts.at(-1)).toEqual({ url: bootstrap.bulkUrl, body: { bulk_action: action, bulk_scope: scope, selected } });
    }
    expect(posts).toHaveLength(2);
  });

  it("bulk accepts only the pending selection", async () => {
    const { posts } = stubServer();
    const wrapper = await mountPage();
    await checkbox(wrapper, 101).setValue(true);
    await checkbox(wrapper, 201).setValue(true);

    await applyBulk(wrapper, 0, "accept");

    expect(posts).toEqual([{ url: bootstrap.bulkUrl, body: { bulk_action: "accept", bulk_scope: "pending", selected: [101] } }]);
  });

  it("bulk accepts only the on-hold selection, with one justification", async () => {
    const { posts } = stubServer();
    const wrapper = await mountPage();
    await checkbox(wrapper, 101).setValue(true);
    await checkbox(wrapper, 201).setValue(true);
    await checkbox(wrapper, 202).setValue(true);

    await applyBulk(wrapper, 1, "accept");
    await wrapper.get("#membership-request-action-text").setValue("Reviewed.");
    await wrapper.findAll(".modal-footer button").at(-1)!.trigger("click");
    await flushPromises();

    expect(posts).toEqual([{
      url: bootstrap.bulkUrl,
      body: { bulk_scope: "on_hold", bulk_action: "approve", selected: [201, 202], justification: "Reviewed." },
    }]);
  });

  it("selects all of one section's page without touching the other", async () => {
    stubServer();
    const wrapper = await mountPage();

    await selectAll(wrapper, "pending").setValue(true);
    expect(checkedIds(wrapper)).toEqual(["101", "102"]);

    await selectAll(wrapper, "pending").setValue(false);
    await selectAll(wrapper, "on-hold").setValue(true);
    expect(checkedIds(wrapper)).toEqual(["201", "202"]);
  });

  it("clears the selection on a page change, so a bulk action cannot reach the earlier page", async () => {
    const { posts } = stubServer();
    const wrapper = await mountPage();
    await selectAll(wrapper, "pending").setValue(true);

    await wrapper.get('a.page-link[aria-label="Next"]').trigger("click");
    await flushPromises();

    expect(checkedIds(wrapper)).toEqual([]);
    await applyBulk(wrapper, 0, "reject");
    expect(posts).toEqual([]);

    await checkbox(wrapper, 103).setValue(true);
    await applyBulk(wrapper, 0, "reject");
    expect(posts).toEqual([{ url: bootstrap.bulkUrl, body: { bulk_action: "reject", bulk_scope: "pending", selected: [103] } }]);
  });

  it("loads the two queues and each request's note counts, but no notes", async () => {
    const { gets } = stubServer();
    await mountPage({ notes: true });

    expect(gets.map((url) => url.split("?")[0]).sort()).toEqual([
      "/api/v1/membership/notes/101/summary",
      "/api/v1/membership/notes/102/summary",
      "/api/v1/membership/notes/201/summary",
      "/api/v1/membership/notes/202/summary",
      "/api/v1/membership/requests/on-hold",
      "/api/v1/membership/requests/pending",
    ]);
  });
});
