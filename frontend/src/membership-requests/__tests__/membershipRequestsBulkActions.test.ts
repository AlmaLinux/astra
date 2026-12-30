import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import MembershipRequestsPage from "../MembershipRequestsPage.vue";
import type { BulkActionResponse, MembershipRequestsBootstrap } from "../types";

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

const SCOPES = [
  { scope: "pending", ids: [11, 12] },
  { scope: "on_hold", ids: [21, 22] },
] as const;

type Scope = (typeof SCOPES)[number]["scope"];

const ANSWER: BulkActionResponse = {
  approved: 0,
  rejected: 0,
  ignored: 0,
  failures: 0,
  group_sync_failures: 0,
  already_in_target: 0,
  skipped_discounted: [],
};

function row(requestId: number, status: Scope) {
  return {
    request_id: requestId,
    status,
    requested_at: "2026-04-20T12:00:00+00:00",
    on_hold_since: status === "on_hold" ? "2026-04-20T12:00:00+00:00" : null,
    target: { kind: "user", username: `user${requestId}`, full_name: `User ${requestId}`, deleted: false },
    requested_by: { show: false, username: "", full_name: "", deleted: false },
    membership_type: { id: "individual", code: "individual", name: "Individual", category: "individual" },
    is_renewal: false,
    dues: null,
    responses: [],
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

// `answers` are given to the bulk posts in order.
async function mountPage(...answers: Array<() => Response | Promise<Response>>) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
    const url = String(input);
    if (url === bootstrap.bulkUrl) {
      return answers.shift()!();
    }
    const { scope, ids } = SCOPES[url.startsWith(bootstrap.onHoldApiUrl) ? 1 : 0];
    return json({ pagination: { count: ids.length, page: 1, num_pages: 1, page_size: 25 }, data: ids.map((id) => row(id, scope)) });
  });
  vi.stubGlobal("fetch", fetchMock);
  const wrapper = mount(MembershipRequestsPage, { props: { bootstrap }, global: { stubs: { MembershipNotesCard: true } } });
  await flushPromises();
  const posts = () => fetchMock.mock.calls
    .filter(([url]) => String(url) === bootstrap.bulkUrl)
    .map(([, init]) => JSON.parse(String(init?.body)));
  return { wrapper, posts };
}

function section(wrapper: VueWrapper, scope: Scope) {
  return wrapper.get(`[data-requests-section="${scope}"]`);
}

async function apply(wrapper: VueWrapper, scope: Scope, action: string, ids: readonly number[]): Promise<void> {
  for (const id of ids) {
    await section(wrapper, scope).get(`input[name="selected"][type="checkbox"][value="${id}"]`).setValue(true);
  }
  await section(wrapper, scope).get('select[name="bulk_action"]').setValue(action);
  await section(wrapper, scope).get("form").trigger("submit");
  await flushPromises();
}

async function confirmIgnore(wrapper: VueWrapper): Promise<void> {
  await wrapper.get('[data-test="bulk-ignore-confirm"]').trigger("click");
  await flushPromises();
}

function successMessages(wrapper: VueWrapper): string[] {
  return wrapper.findAll('.alert-success[role="status"]').map((alert) => alert.text());
}

describe("MembershipRequestsPage bulk actions", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  describe.each(SCOPES)("in the $scope queue", ({ scope, ids }) => {
    it("asks before ignoring, then posts the selection and says what went through", async () => {
      const { wrapper, posts } = await mountPage(() => json({ ...ANSWER, ignored: 2 }));

      await apply(wrapper, scope, "ignore", ids);

      expect(posts()).toEqual([]);
      expect(wrapper.get(".modal-title").text()).toBe("Ignore 2 requests");
      expect(wrapper.get(".modal-body").text()).toBe(
        "Ignore 2 requests? This does not approve the memberships, nor does it notify the users.",
      );

      await confirmIgnore(wrapper);

      expect(posts()).toEqual([{ bulk_action: "ignore", bulk_scope: scope, selected: ids }]);
      expect(wrapper.find(".modal").exists()).toBe(false);
      expect(section(wrapper, scope).get('.alert-success[role="status"]').text()).toBe("Ignored 2 requests.");
      expect(successMessages(wrapper)).toHaveLength(1);
    });

    it("asks for a single request too, in the singular", async () => {
      const { wrapper } = await mountPage(() => json({ ...ANSWER, ignored: 1 }));

      await apply(wrapper, scope, "ignore", ids.slice(0, 1));

      expect(wrapper.get(".modal-body").text()).toBe(
        "Ignore 1 request? This does not approve the membership, nor does it notify the user.",
      );

      await confirmIgnore(wrapper);

      expect(successMessages(wrapper)).toEqual(["Ignored 1 request."]);
    });

    it("posts nothing on Cancel and keeps the selection and the action", async () => {
      const { wrapper, posts } = await mountPage();
      await apply(wrapper, scope, "ignore", ids);

      await wrapper.findAll(".modal-footer button").find((button) => button.text() === "Cancel")!.trigger("click");

      expect(wrapper.find(".modal").exists()).toBe(false);
      expect(posts()).toEqual([]);
      expect(section(wrapper, scope).text()).toContain("Selected: 2");
      expect(section(wrapper, scope).get<HTMLSelectElement>('select[name="bulk_action"]').element.value).toBe("ignore");
    });

    it("keeps a server error in the dialog, without a success message", async () => {
      const { wrapper } = await mountPage(() => json({ ok: false, error: "Boom." }, 500));
      await apply(wrapper, scope, "ignore", ids);

      await confirmIgnore(wrapper);

      expect(wrapper.get(".modal-body").text()).toContain("Boom.");
      expect(successMessages(wrapper)).toEqual([]);
    });

    it("rejects without asking and says what went through", async () => {
      const { wrapper, posts } = await mountPage(() => json({ ...ANSWER, rejected: 2 }));

      await apply(wrapper, scope, "reject", ids);

      expect(posts()).toEqual([{ bulk_action: "reject", bulk_scope: scope, selected: ids }]);
      expect(successMessages(wrapper)).toEqual(["Rejected 2 requests."]);
    });

    it("gives the warning only when part of the selection did not go through", async () => {
      const { wrapper } = await mountPage(() => json({ ...ANSWER, rejected: 1, failures: 1 }));

      await apply(wrapper, scope, "reject", ids);

      expect(section(wrapper, scope).text()).toContain("Rejected 1 of 2; 1 failed.");
      expect(successMessages(wrapper)).toEqual([]);
    });
  });

  // The server leaves out, without counting it, a request that has since left the queue.
  it("claims no success when the server acted on fewer requests than were selected", async () => {
    const { wrapper } = await mountPage(() => json({ ...ANSWER, rejected: 1 }));

    await apply(wrapper, "pending", "reject", [11, 12]);

    expect(successMessages(wrapper)).toEqual([]);
  });

  it("says when a pending approval went through", async () => {
    const { wrapper } = await mountPage(() => json({ ...ANSWER, approved: 1 }));

    await apply(wrapper, "pending", "accept", [11]);

    expect(successMessages(wrapper)).toEqual(["Approved 1 request."]);
  });

  it("says when an on-hold approval, justified in its dialog, went through", async () => {
    const { wrapper } = await mountPage(() => json({ ...ANSWER, approved: 2 }));
    await apply(wrapper, "on_hold", "accept", [21, 22]);

    await wrapper.get("#membership-request-action-text").setValue("Reviewed the answer.");
    await wrapper.get(".modal .btn.btn-primary").trigger("click");
    await flushPromises();

    expect(section(wrapper, "on_hold").get('.alert-success[role="status"]').text()).toBe("Approved 2 requests.");
  });

  it("drops the message when the next bulk action starts, in either queue", async () => {
    let finish = (_response: Response): void => {};
    const { wrapper } = await mountPage(
      () => json({ ...ANSWER, rejected: 1 }),
      () => new Promise<Response>((resolve) => { finish = resolve; }),
    );
    await apply(wrapper, "pending", "reject", [11]);
    expect(successMessages(wrapper)).toEqual(["Rejected 1 request."]);

    await apply(wrapper, "on_hold", "reject", [21]);

    expect(successMessages(wrapper)).toEqual([]);
    finish(json({ ...ANSWER, rejected: 1 }));
    await flushPromises();
    expect(successMessages(wrapper)).toEqual(["Rejected 1 request."]);
  });
});
