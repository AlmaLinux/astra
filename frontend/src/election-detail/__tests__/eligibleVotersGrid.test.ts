import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import EligibleVotersGrid from "../EligibleVotersGrid.vue";
import type { ElectionManageUrls } from "../types";

const urls: ElectionManageUrls = {
  extendApiUrl: "/api/v1/elections/1/extend-end",
  concludeApiUrl: "/api/v1/elections/1/conclude",
  autoEndApiUrl: "/api/v1/elections/1/auto-end",
  tallyApiUrl: "/api/v1/elections/1/tally",
  startApiUrl: "/api/v1/elections/1/start",
  startPreviewApiUrl: "/api/v1/elections/1/start-preview",
  startProgressApiUrl: "/api/v1/elections/1/mail-progress?kind=start",
  autoStartApiUrl: "/api/v1/elections/1/auto-start",
  reminderProgressApiUrl: "/api/v1/elections/1/mail-progress?kind=reminder",
  eligibleVotersApiUrl: "/api/v1/elections/1/eligible-voters",
  ineligibleVotersApiUrl: "/api/v1/elections/1/ineligible-voters",
  sendMailCredentialsApiUrl: "/api/v1/elections/1/send-mail-credentials",
  credentialEmailTemplateApiUrl: "/api/v1/elections/1/credential-email-template",
  credentialEmailPreviewUrl: "/elections/1/email/render-preview/",
  templateSaveUrlTemplate: "/api/v1/email-tools/templates/__template_id__/edit",
  templateSaveAsUrl: "/api/v1/email-tools/templates/create",
};

const emptyPagination = {
  count: 0,
  page: 1,
  num_pages: 1,
  page_size: 24,
};

describe("EligibleVotersGrid", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  /** Answers both lists with `numPages` pages; every ineligible voter has `details`. */
  function stubLists(details: Record<string, unknown> = {}, numPages = 1) {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), "https://example.test");
      const pagination = { count: 1, page: Number(url.searchParams.get("page") || 1), num_pages: numPages, page_size: 24 };
      const items = [{ username: "bob", full_name: "Bob Example", avatar_url: "" }];
      return new Response(JSON.stringify(url.pathname.endsWith("/eligible-voters")
        ? { eligible_voters: { items, usernames: ["bob"], pending_voter_count: null, pagination } }
        : { ineligible_voters: { items, details_by_username: { bob: details }, pagination } }));
    });
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  async function openCard(wrapper: VueWrapper, index: number): Promise<void> {
    await wrapper.findAll('button[title="Expand or collapse this section"]')[index]!.trigger("click");
    await flushPromises();
  }

  it.each([
    [0, "Unable to load eligible voters right now."],
    [1, "Unable to load ineligible voters right now."],
  ])("says so when the list of card %i cannot be loaded", async (card, message) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "no" }), { status: 500 })));
    const wrapper = mount(EligibleVotersGrid, { props: { urls, electionStatus: "draft" } });

    await openCard(wrapper, card);

    expect(wrapper.text()).toContain(message);
  });

  it.each([
    ["eligible", 0],
    ["ineligible", 1],
  ])("searches and pages the %s voters, keeping both in the page's URL", async (list, card) => {
    window.history.replaceState(null, "", "/elections/1/");
    const fetchMock = stubLists({}, 3);
    const wrapper = mount(EligibleVotersGrid, { props: { urls, electionStatus: "draft" } });
    await openCard(wrapper, card);
    // Collapsing and expanding again does not fetch again.
    await openCard(wrapper, card);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await wrapper.get(`input[name="${list}_q"]`).setValue("  bo ");
    await wrapper.findAll("form")[card]!.trigger("submit");
    await flushPromises();
    expect(String(fetchMock.mock.calls[1]![0])).toBe(`/api/v1/elections/1/${list}-voters?q=bo`);
    expect(window.location.search).toBe(`?${list}_q=bo`);

    const next = wrapper.findAll("a").find((link) => link.attributes("href")?.includes(`${list}_page=2`))!;
    await next.trigger("click");
    await flushPromises();
    expect(String(fetchMock.mock.calls[2]![0])).toBe(`/api/v1/elections/1/${list}-voters?q=bo&page=2`);
    expect(window.location.search).toBe(`?${list}_q=bo&${list}_page=2`);
    window.history.replaceState(null, "", "/");
  });

  it.each([
    ["no_membership", "No qualifying membership or sponsorship found.", "Unknown", "", "Unknown"],
    ["expired", "Membership or sponsorship was not active at the reference date.", "2025-01-02", 400, "Jan 2, 2025"],
  ])("explains why a voter is ineligible: %s", async (reason, text, termStart, daysAtStart, shownStart) => {
    stubLists({ reason, term_start_date: termStart, election_start_date: "2026-02-10", days_at_start: daysAtStart, days_short: "" });
    const wrapper = mount(EligibleVotersGrid, { props: { urls, electionStatus: "draft" } });
    await openCard(wrapper, 1);

    await wrapper.get('a[href="/user/bob/"]').trigger("click");

    expect(wrapper.get(".js-ineligible-reason").text()).toBe(text);
    expect(wrapper.get(".js-ineligible-term-start").text()).toBe(shownStart);
    expect(wrapper.get(".js-ineligible-days-at-start").text()).toBe(String(daysAtStart));
    expect(wrapper.get(".js-ineligible-days-short").text()).toBe("");
    await wrapper.get('button[title="Close voter details"]').trigger("click");
    expect(wrapper.find("#ineligible-voter-modal").exists()).toBe(false);
  });

  it("reloads the ineligible voters it has shown once the election's status changes", async () => {
    const fetchMock = stubLists();
    const wrapper = mount(EligibleVotersGrid, { props: { urls, electionStatus: "draft" } });
    await openCard(wrapper, 1);

    await wrapper.setProps({ electionStatus: "open" });
    await flushPromises();

    expect(fetchMock.mock.calls.map(([url]) => String(url))).toEqual(Array(2).fill("/api/v1/elections/1/ineligible-voters"));
  });

  it("loads filtered eligible voters only after the eligible voters card is opened", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          eligible_voters: {
            items: [
              {
                username: "alice",
                full_name: "Alice Example",
                avatar_url: "/avatars/alice.png",
              },
            ],
            pagination: {
              count: 1,
              page: 1,
              num_pages: 1,
              page_size: 24,
            },
          },
        }),
      }),
    );

    vi.stubGlobal(
      "window",
      Object.assign(window, {
        location: new URL("https://example.test/elections/1/?eligible_q=ali"),
      }),
    );

    const wrapper = mount(EligibleVotersGrid, { props: { urls, electionStatus: "draft" } });
    expect(fetch).not.toHaveBeenCalled();
    // Nobody is emailed about a draft.
    expect(wrapper.find("[data-election-credential-resend-vue-root]").exists()).toBe(false);

    await wrapper.findAll('button[title="Expand or collapse this section"]')[0]!.trigger("click");
    await vi.waitFor(() => expect(wrapper.text()).toContain("alice"));

    expect(fetch).toHaveBeenCalledWith("/api/v1/elections/1/eligible-voters?q=ali", expect.any(Object));
    expect(wrapper.text()).toContain("Alice Example");
  });

  it("hands the pending voter count from the API to the reminder controls", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          eligible_voters: {
            items: [],
            usernames: ["alice", "bob", "carol"],
            pending_voter_count: 2,
            pagination: {
              count: 0,
              page: 1,
              num_pages: 1,
              page_size: 24,
            },
          },
        }),
      }),
    );

    const wrapper = mount(EligibleVotersGrid, { props: { urls, electionStatus: "open" } });

    await wrapper.findAll('button[title="Expand or collapse this section"]')[0]!.trigger("click");

    await vi.waitFor(() => expect(wrapper.get("[data-testid='send-reminder-pending-voters']").text()).toBe("Remind pending voters (2)"));
  });

  it("reloads the voters it has shown once the election's status changes", async () => {
    const pendingCounts = [null, 3];
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      eligible_voters: { items: [], usernames: ["alice", "bob", "carol"], pending_voter_count: pendingCounts.shift(), pagination: emptyPagination },
    })));
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(EligibleVotersGrid, { props: { urls, electionStatus: "draft" } });
    await wrapper.findAll('button[title="Expand or collapse this section"]')[0]!.trigger("click");
    await vi.waitFor(() => expect(wrapper.text()).toContain("No eligible voters."));
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Starting the election takes the roll and issues credentials, so the list and pending count change.
    await wrapper.setProps({ electionStatus: "open" });

    await vi.waitFor(() => expect(wrapper.get("[data-testid='send-reminder-pending-voters']").text()).toBe("Remind pending voters (3)"));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("loads ineligible voters only after the ineligible voters card is opened", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          ineligible_voters: {
            items: [
              {
                username: "bob",
                full_name: "Bob Example",
                avatar_url: "",
              },
            ],
            details_by_username: {
              bob: {
                reason: "too_new",
                term_start_date: "2026-02-10",
                election_start_date: "2026-02-10",
                days_at_start: 0,
                days_short: 30,
              },
            },
            pagination: {
              count: 1,
              page: 1,
              num_pages: 1,
              page_size: 24,
            },
          },
        }),
      }),
    );

    vi.stubGlobal(
      "window",
      Object.assign(window, {
        location: new URL("https://example.test/elections/1/?ineligible_q=bo"),
      }),
    );

    const wrapper = mount(EligibleVotersGrid, { props: { urls, electionStatus: "draft" } });
    expect(fetch).not.toHaveBeenCalled();

    await wrapper.findAll('button[title="Expand or collapse this section"]')[1]!.trigger("click");
    await vi.waitFor(() => expect(wrapper.text()).toContain("Bob Example"));

    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/elections/1/ineligible-voters?q=bo",
      expect.any(Object),
    );
    expect(wrapper.text()).toContain("Bob Example");

    await wrapper.get('a[href="/user/bob/"]').trigger("click");

    expect(wrapper.text()).toContain("Membership or sponsorship is active, but too new at the reference date.");
    expect(wrapper.text()).toContain("30");
    expect(wrapper.get(".js-ineligible-term-start").text()).toBe("Feb 10, 2026");
    expect(wrapper.get(".js-ineligible-election-start").text()).toBe("Feb 10, 2026");
  });
});