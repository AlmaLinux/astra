import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defineComponent, nextTick } from "vue";

import AccountInvitationsPage from "../AccountInvitationsPage.vue";
import type { AccountInvitationsBootstrap } from "../types";

const bootstrap: AccountInvitationsBootstrap = {
  pendingApiUrl: "/api/v1/membership/invitations/pending/detail",
  acceptedApiUrl: "/api/v1/membership/invitations/accepted/detail",
  refreshApiUrl: "/api/v1/membership/invitations/refresh",
  resendApiUrl: "/api/v1/membership/invitations/__invitation_id__/resend",
  dismissApiUrl: "/api/v1/membership/invitations/__invitation_id__/dismiss",
  bulkApiUrl: "/api/v1/membership/invitations/bulk",
  mailProgressApiUrl: "/api/v1/mail-progress?kind=invitation_resend",
  pageSize: 25,
};

const InvitationsTableStub = defineComponent({
  name: "InvitationsTable",
  props: {
    scope: { type: String, required: true },
    buildPageHref: { type: Function, required: true },
  },
  template: '<button type="button" :data-scope="scope" @click="$emit(\'page-change\', scope === \'accepted\' ? 3 : 2)">{{ scope }}</button>',
});

// An empty table many pages long, answering with the page asked for (the server only clamps past the end).
function tablePageResponse(url: unknown): Response {
  const page = Number(new URL(String(url), "http://localhost").searchParams.get("page"));
  return new Response(JSON.stringify({ data: [], pagination: { count: 500, page, num_pages: 20, page_size: 25 } }));
}

describe("AccountInvitationsPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("writes pending_page and accepted_page back to the URL while preserving other params", async () => {
    const historySpy = vi.spyOn(window.history, "replaceState");
    const fetchMock = vi.fn(async (url: unknown) => tablePageResponse(url));
    vi.stubGlobal("fetch", fetchMock);
    window.history.replaceState(null, "", "/membership/invitations/?filter=needs-review&accepted_page=4");

    const wrapper = mount(AccountInvitationsPage, {
      props: { bootstrap },
      global: {
        stubs: {
          InvitationsTable: InvitationsTableStub,
        },
      },
    });

    await flushPromises();
    await flushPromises();

    const buttons = wrapper.findAll("button[data-scope]");
    await buttons[1].trigger("click");
    await nextTick();
    await flushPromises();

    let lastCall = historySpy.mock.calls.at(-1);
    expect(lastCall).toBeDefined();
    expect(String(lastCall?.[2])).toContain("filter=needs-review");
    expect(String(lastCall?.[2])).toContain("pending_page=2");
    expect(String(lastCall?.[2])).toContain("accepted_page=4");

    await buttons[0].trigger("click");
    await nextTick();
    await flushPromises();

    lastCall = historySpy.mock.calls.at(-1);
    expect(String(lastCall?.[2])).toContain("filter=needs-review");
    expect(String(lastCall?.[2])).toContain("pending_page=2");
    expect(String(lastCall?.[2])).toContain("accepted_page=3");
  });

  it("links each table's pages without losing the other table's page", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: unknown) => tablePageResponse(url)));
    window.history.replaceState(null, "", "/membership/invitations/?pending_page=2&accepted_page=4");
    const wrapper = mount(AccountInvitationsPage, {
      props: { bootstrap },
      global: { stubs: { InvitationsTable: InvitationsTableStub } },
    });
    await flushPromises();

    const href = (scope: string, page: number) => {
      const table = wrapper.findAllComponents(InvitationsTableStub).find((stub) => stub.props("scope") === scope)!;
      return (table.props("buildPageHref") as (pageNumber: number) => string)(page);
    };

    expect(href("pending", 3)).toBe("/membership/invitations/?pending_page=3&accepted_page=4");
    expect(href("accepted", 5)).toBe("/membership/invitations/?pending_page=2&accepted_page=5");
  });

  it("turns one table's page from its pagination and says which tables are empty", async () => {
    window.history.replaceState(null, "", "/membership/invitations/");
    vi.stubGlobal("fetch", vi.fn(async (url: unknown) =>
      String(url).includes("/pending/") ? tablePageResponse(url) : emptyTable(),
    ));
    const wrapper = mount(AccountInvitationsPage, { props: { bootstrap } });
    await flushPromises();
    expect(wrapper.text()).toContain("No accepted invitations.");
    expect(wrapper.text()).toContain("No pending invitations.");

    await wrapper.get('a.page-link[aria-label="Next"]').trigger("click");
    await flushPromises();

    expect(window.location.search).toBe("?pending_page=2");
  });

  it("restores pending_page and accepted_page from the URL on mount", async () => {
    const fetchMock = vi.fn(async (url: unknown) => tablePageResponse(url));
    vi.stubGlobal("fetch", fetchMock);
    window.history.replaceState(null, "", "/membership/invitations/?pending_page=2&accepted_page=4");

    mount(AccountInvitationsPage, {
      props: { bootstrap },
      global: {
        stubs: {
          InvitationsTable: InvitationsTableStub,
        },
      },
    });

    await flushPromises();
    await flushPromises();

    const urls = (fetchMock.mock.calls as unknown as Array<[unknown, ...unknown[]]>).map(([url]) => String(url));
    expect(urls.some((url) => url.includes("/pending/detail") && url.includes("page=2&"))).toBe(true);
    expect(urls.some((url) => url.includes("/accepted/detail") && url.includes("page=4&"))).toBe(true);
  });

  function emptyTable(): Response {
    return new Response(JSON.stringify({ data: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 25 } }));
  }

  it.each([
    [{ pending_checked: 3, accepted_checked: 1, updated: 2 }, "Refreshed 3 pending and 1 accepted invitations; updated 2."],
    [{ pending_checked: 0, accepted_checked: 0, updated: 0 }, "No invitations to refresh."],
  ])("refreshes through the API, reports %o, and reloads both tables", async (counts, message) => {
    const fetchMock = vi.fn(async (url: unknown) => {
      if (String(url) === bootstrap.refreshApiUrl) {
        return new Response(JSON.stringify({ ok: true, ...counts }));
      }
      return emptyTable();
    });
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(AccountInvitationsPage, {
      props: { bootstrap },
      global: { stubs: { InvitationsTable: InvitationsTableStub } },
    });
    await flushPromises();
    const callsBeforeRefresh = fetchMock.mock.calls.length;

    await wrapper.get('[data-test="refresh-invitations"]').trigger("click");
    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledWith(
      bootstrap.refreshApiUrl,
      expect.objectContaining({ method: "POST", headers: expect.objectContaining({ "X-CSRFToken": "csrf-token" }) }),
    );
    expect(fetchMock.mock.calls.length).toBe(callsBeforeRefresh + 3);
    expect(wrapper.get(".alert-success").text()).toBe(message);
  });

  it("shows refresh failures instead of only logging them", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: unknown) =>
        String(url) === bootstrap.refreshApiUrl
          ? new Response(JSON.stringify({ ok: false, error: "Failed to refresh invitations" }), { status: 500 })
          : emptyTable(),
      ),
    );
    const wrapper = mount(AccountInvitationsPage, {
      props: { bootstrap },
      global: { stubs: { InvitationsTable: InvitationsTableStub } },
    });
    await flushPromises();

    await wrapper.get('[data-test="refresh-invitations"]').trigger("click");
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Failed to refresh invitations");
  });
});