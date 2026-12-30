import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { expectBroughtIntoView, watchScroll } from "../../shared/__tests__/confirmationSupport";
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

// 60 waiting and 30 accepted invitations, one row each on screen, answering with the page asked for.
function tableResponse(url: unknown): Response {
  const requested = new URL(String(url), "http://localhost");
  const accepted = requested.pathname.includes("/accepted/");
  const page = Number(requested.searchParams.get("page"));
  const count = accepted ? 30 : 60;
  return new Response(JSON.stringify({
    data: [{
      invitation_id: accepted ? 2 : 1,
      email: accepted ? "accepted@example.com" : "waiting@example.com",
      full_name: "",
      note: "",
      invited_by_username: "committee",
      invited_at: "2026-04-20T10:00:00",
      send_count: 1,
      last_sent_at: "2026-04-20T10:00:00",
      status: accepted ? "accepted" : "pending",
    }],
    pagination: { count, page, num_pages: Math.ceil(count / 25), page_size: 25 },
  }));
}

describe("AccountInvitationsPage", () => {
  let wrapper: VueWrapper | null = null;
  let fetchMock: ReturnType<typeof vi.fn<(url: unknown, init?: RequestInit) => Promise<Response>>>;

  beforeEach(() => {
    document.body.innerHTML = "<div data-account-invitations-header-actions></div>";
    fetchMock = vi.fn(async (url: unknown) => tableResponse(url));
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    wrapper?.unmount();
    wrapper = null;
    document.body.innerHTML = "";
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  async function mountAt(query: string): Promise<VueWrapper> {
    window.history.replaceState(null, "", `/membership/account-invitations/${query}`);
    wrapper = mount(AccountInvitationsPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    return wrapper;
  }

  // The requests made since `from`, as "pending?page=1&page_size=25".
  function requests(from = 0): string[] {
    return fetchMock.mock.calls.slice(from).map(([url]) => String(url).replace(/^.*\/invitations\//, "").replace("/detail", ""));
  }

  function tab(name: string) {
    return wrapper!.findAll(".nav-tabs a").find((link) => link.text().startsWith(name))!;
  }

  it("shows the waiting invitations first, and the accepted ones behind their tab", async () => {
    const page = await mountAt("");

    expect(tab("Waiting").text()).toContain("60");
    expect(tab("Accepted").text()).toContain("30");
    expect(tab("Waiting").attributes("aria-current")).toBe("page");
    expect(page.text()).toContain("waiting@example.com");
    expect(page.text()).not.toContain("accepted@example.com");

    await tab("Accepted").trigger("click");
    await flushPromises();

    expect(page.text()).toContain("accepted@example.com");
    expect(page.text()).not.toContain("waiting@example.com");
    expect(window.location.search).toBe("?tab=accepted");
  });

  it("forgets the selection made in the other tab", async () => {
    const page = await mountAt("");
    await page.get('tbody input[type="checkbox"]').setValue(true);
    expect(page.text()).toContain("Selected: 1");

    await tab("Accepted").trigger("click");
    await tab("Waiting").trigger("click");

    expect(page.text()).not.toContain("Selected:");
  });

  it("restores the tab, the search and the page from the address", async () => {
    const page = await mountAt("?tab=accepted&q=ada&page=2");

    expect(requests()).toContain("accepted?page=2&page_size=25&q=ada");
    // The other tab's count follows the search, from its first page.
    expect(requests()).toContain("pending?page=1&page_size=25&q=ada");
    expect(tab("Accepted").attributes("aria-current")).toBe("page");
    expect(page.get<HTMLInputElement>('input[name="q"]').element.value).toBe("ada");
    expect(window.location.search).toBe("?tab=accepted&q=ada&page=2");
  });

  it("searches both tabs from their first pages and keeps the search in the address", async () => {
    const page = await mountAt("?page=3");
    const before = fetchMock.mock.calls.length;

    await page.get('input[name="q"]').setValue("  ada ");
    await page.get('input[name="q"]').element.closest("form")!.dispatchEvent(new Event("submit", { cancelable: true }));
    await flushPromises();

    expect(requests(before).sort()).toEqual(["accepted?page=1&page_size=25&q=ada", "pending?page=1&page_size=25&q=ada"]);
    expect(window.location.search).toBe("?q=ada");
  });

  it("pages through the shown tab, linking and recording the tab and search", async () => {
    const page = await mountAt("?tab=accepted&q=ada");
    const next = page.get('a.page-link[aria-label="Next"]');
    expect(next.attributes("href")).toBe("/membership/account-invitations/?tab=accepted&q=ada&page=2");

    await next.trigger("click");
    await flushPromises();

    expect(requests().at(-1)).toBe("accepted?page=2&page_size=25&q=ada");
    expect(window.location.search).toBe("?tab=accepted&q=ada&page=2");
  });

  it.each([
    [{ pending_checked: 3, accepted_checked: 1, updated: 2 }, "Checked 3 waiting and 1 accepted invitations; updated 2."],
    [{ pending_checked: 0, accepted_checked: 0, updated: 0 }, "No invitations to check."],
  ])("checks for new accounts, reports %o, and reloads both tabs", async (counts, message) => {
    fetchMock.mockImplementation(async (url: unknown) =>
      String(url) === bootstrap.refreshApiUrl
        ? new Response(JSON.stringify({ ok: true, ...counts }))
        : tableResponse(url));
    const scroll = watchScroll();
    const page = await mountAt("");
    const before = fetchMock.mock.calls.length;

    const button = document.querySelector<HTMLButtonElement>("[data-account-invitations-header-actions] button")!;
    expect(button.textContent?.trim()).toBe("Check for new accounts");
    button.click();
    await flushPromises();

    expect(fetchMock.mock.calls.length).toBe(before + 3);
    expect(page.get(".alert-success").text()).toBe(message);
    expectBroughtIntoView(page.get(".alert-success").element, scroll);
  });

  it("shows why checking for new accounts failed", async () => {
    fetchMock.mockImplementation(async (url: unknown) =>
      String(url) === bootstrap.refreshApiUrl
        ? new Response(JSON.stringify({ ok: false, error: "Failed to refresh invitations" }), { status: 500 })
        : tableResponse(url));
    const page = await mountAt("");

    document.querySelector<HTMLButtonElement>("[data-account-invitations-header-actions] button")!.click();
    await flushPromises();

    expect(page.get(".alert-danger").text()).toBe("Failed to refresh invitations");
  });
});
