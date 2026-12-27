// The page reloads a queue after every action. What the committee has open or half typed on the
// other requests must survive that.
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

function row(requestId: number): MembershipRequestRow {
  return {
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
  };
}

function queue(rows: MembershipRequestRow[], page = 1, count = rows.length): Response {
  return new Response(JSON.stringify({
    data: rows,
    pagination: { count, page, num_pages: Math.max(1, Math.ceil(count / 2)), page_size: 2 },
  }));
}

/** Answers the pending queue only when the test says so; everything else at once. */
function stubServer() {
  const gets: string[] = [];
  const posts: unknown[] = [];
  const pendingAnswers: Array<(response: Response) => void> = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input).split("?")[0]!;
    if (init?.method === "POST") {
      posts.push(init.body instanceof FormData ? Object.fromEntries(init.body.entries()) : JSON.parse(String(init.body)));
      return new Response(JSON.stringify({ ok: true }));
    }
    gets.push(url);
    if (url === bootstrap.pendingApiUrl) {
      return new Promise<Response>((resolve) => pendingAnswers.push(resolve));
    }
    if (url === bootstrap.onHoldApiUrl) {
      return queue([]);
    }
    if (url.endsWith("/summary")) {
      return new Response(JSON.stringify({ note_count: 0, approvals: 0, disapprovals: 0, current_user_vote: null }));
    }
    return new Response(JSON.stringify({ groups: [], avatar_urls: {} }));
  }));

  async function answerPending(response: Response): Promise<void> {
    pendingAnswers.shift()!(response);
    await flushPromises();
  }
  return { gets, posts, pendingAnswers, answerPending };
}

async function mountPage(server: ReturnType<typeof stubServer>, first = queue([row(1), row(2)])) {
  const wrapper = mount(MembershipRequestsPage, { props: { bootstrap } });
  await flushPromises();
  await server.answerPending(first);
  return wrapper;
}

function requestBlock(wrapper: VueWrapper, requestId: number): DOMWrapper<Element> | undefined {
  return wrapper.findAll("tbody tr, [data-membership-request]")
    .find((node) => node.find(`input[type="checkbox"][value="${requestId}"]`).exists());
}

async function approve(wrapper: VueWrapper, requestId: number): Promise<void> {
  await requestBlock(wrapper, requestId)!.get('button[title="Approve this request"]').trigger("click");
  await wrapper.findAll(".modal-footer button").at(-1)!.trigger("click");
  await flushPromises();
}

describe("MembershipRequestsPage reloading a queue", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    window.history.replaceState({}, "", "/");
  });

  it("keeps the other requests' open notes and typed text", async () => {
    const server = stubServer();
    const wrapper = await mountPage(server);
    await requestBlock(wrapper, 2)!.get('[data-membership-notes-toggle="2"]').trigger("click");
    await flushPromises();
    const typed = requestBlock(wrapper, 2)!.get<HTMLTextAreaElement>('textarea[name="message"]');
    await typed.setValue("Half a thought");

    await approve(wrapper, 1);

    function expectUntouched(): void {
      const textarea = requestBlock(wrapper, 2)!.get<HTMLTextAreaElement>('textarea[name="message"]');
      expect(textarea.element).toBe(typed.element);
      expect(textarea.element.value).toBe("Half a thought");
    }
    expect(server.pendingAnswers).toHaveLength(1);
    expectUntouched();

    await server.answerPending(queue([row(2)]));

    expectUntouched();
    expect(requestBlock(wrapper, 1)).toBeUndefined();
    expect(server.gets.filter((url) => url.endsWith("/2/summary"))).toHaveLength(1);
  });

  it("replaces the requests with the error when the reload fails", async () => {
    const server = stubServer();
    const wrapper = await mountPage(server);

    await approve(wrapper, 1);
    await server.answerPending(new Response(JSON.stringify({ error: "nope" }), { status: 500 }));

    expect(requestBlock(wrapper, 2)).toBeUndefined();
    expect(wrapper.text()).toContain("Failed to load membership requests.");
  });

  it("shows loading, not an empty queue, until the first answer", async () => {
    const server = stubServer();
    const wrapper = mount(MembershipRequestsPage, { props: { bootstrap } });
    await wrapper.vm.$nextTick();

    expect(wrapper.text()).toContain("Loading");
    expect(wrapper.text()).not.toContain("No pending requests.");

    await flushPromises();
    await server.answerPending(queue([]));
    expect(wrapper.text()).toContain("No pending requests.");
  });

  it("never applies a bulk action to a request that left the screen with a page change", async () => {
    const server = stubServer();
    const wrapper = await mountPage(server, queue([row(1), row(2)], 1, 3));
    await requestBlock(wrapper, 1)!.get('input[name="selected"]').setValue(true);

    await wrapper.get('a.page-link[aria-label="Next"]').trigger("click");
    await flushPromises();

    // The old requests stay until the answer, unticked; one can still be ticked meanwhile.
    const old = requestBlock(wrapper, 2)!.get<HTMLInputElement>('input[name="selected"]');
    expect(wrapper.findAll<HTMLInputElement>('input[name="selected"]').some((input) => input.element.checked)).toBe(false);
    await old.setValue(true);
    await server.answerPending(queue([row(3)], 2, 3));

    const form = wrapper.findAll("form").find((candidate) => candidate.find('select[name="bulk_action"]').exists())!;
    await form.get('select[name="bulk_action"]').setValue("reject");
    await form.trigger("submit");
    await flushPromises();
    expect(server.posts).toEqual([]);
  });
});
