import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import MembershipAuditLogPage from "../MembershipAuditLogPage.vue";
import type { MembershipAuditLogBootstrap } from "../types";

const bootstrap: MembershipAuditLogBootstrap = {
  apiUrl: "/api/v1/membership/audit-log/detail",
  pageSize: 50,
  initialQ: "",
  initialUsername: "",
  initialOrganization: "",
};

describe("MembershipAuditLogPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads and renders audit log rows with request response details", async () => {
    const createdAt = "2026-04-23T12:00:00+00:00";
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          pagination: { count: 1, page: 1, num_pages: 1, page_size: 25 },
          data: [
            {
              log_id: 10,
              created_at: createdAt,
              actor_username: "reviewer",
              target: {
                kind: "user",
                id: null,
                name: "alice",
                deleted: false,
              },
              membership_name: "Individual",
              action: "requested",
              expires_at: null,
              request: {
                request_id: 7,
                responses: [
                  {
                    question: "Contributions",
                    answer_text: "Patch submissions",
                    segments: [{ kind: "text", text: "Patch submissions" }],
                  },
                ],
              },
            },
          ],
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipAuditLogPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalled();
    expect(wrapper.text()).toContain("reviewer");
    expect(wrapper.text()).toContain("alice");
    expect(wrapper.text()).toContain("Individual");
    expect(wrapper.text()).toContain("Request sent");
    expect(wrapper.text()).toContain("Apr 23, 2026, 12:00 UTC");
    expect(wrapper.text()).not.toContain("Thu, 23 Apr 2026 12:00:00 +0000");
    expect(wrapper.text()).toContain("Request responses");
    expect(wrapper.text()).toContain("Contributions");
    expect(wrapper.text()).toContain("Patch submissions");
    expect(wrapper.find('a[href="/membership/request/7/"]').exists()).toBe(true);
  });

  it("shows only the details relevant to each action", async () => {
    const base = {
      created_at: "2026-10-18T10:00:00+00:00",
      actor_username: "committee",
      target: { kind: "organization", id: 3, name: "CERN",deleted: false },
      membership_name: "Gold Sponsor",
      expires_at: "2027-01-12T23:59:59+00:00",
      request: { request_id: 194, responses: [] },
      invoice: null,
      representative: null,
      reason: null,
      previous_expires_at: null,
      dues: null,
      termination_reason_category: null,
    };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      pagination: { count: 7, page: 1, num_pages: 1, page_size: 25 },
      data: [
        { ...base, log_id: 1, action: "approved" },
        { ...base, log_id: 2, action: "expiry_changed", previous_expires_at: "2026-11-18T23:59:59+00:00" },
        { ...base, log_id: 3, action: "dues_changed", dues: { old_usd: 20000, new_usd: 5000, default_usd: 20000 } },
        { ...base, log_id: 4, action: "rejected", reason: "Not a sponsor" },
        { ...base, log_id: 5, action: "on_hold", reason: "Which products?" },
        { ...base, log_id: 6, action: "terminated", request: null, termination_reason_category: "privacy" },
        { ...base, log_id: 7, action: "expired" },
      ],
    }))));

    const wrapper = mount(MembershipAuditLogPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    const rowText = wrapper.findAll("tbody tr").map((row) => row.text());
    expect(rowText).toHaveLength(7);
    expect(rowText[6]).toContain("Expired");
    expect(rowText.some((text) => text.includes("Request responses"))).toBe(false);
    expect(rowText[1]).toContain("Nov 18, 2026 → Jan 12, 2027");
    expect(rowText[2]).toContain("$20,000 → $5,000");
    expect(rowText[3]).toContain("Not a sponsor");
    expect(rowText[4]).toContain("Which products?");
    expect(rowText[4]).toContain("Information requested");
    expect(rowText[5]).toContain("Privacy");
    // Each detail belongs to its own row only.
    expect(rowText[0]).not.toMatch(/→|\$|Not a sponsor|Privacy/);
  });

  it("reads a request's entry as an event, and one added by hand by today's word", async () => {
    const actions = ["requested", "on_hold", "resubmitted", "approved", "rejected", "ignored", "reopened", "rescinded"];
    const entry = {
      created_at: "2026-10-18T10:00:00+00:00",
      actor_username: "committee",
      target: { kind: "user", id: null, name: "alice", deleted: false },
      membership_name: "Individual",
      expires_at: null,
      invoice: null,
      representative: null,
      reason: null,
      previous_expires_at: null,
      dues: null,
      termination_reason_category: null,
    };
    const data = [
      ...actions.map((action) => ({ ...entry, action, request: { request_id: 4, responses: [] } })),
      { ...entry, action: "approved", request: null },
    ].map((row, index) => ({ ...row, log_id: index + 1 }));
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      pagination: { count: data.length, page: 1, num_pages: 1, page_size: 25 },
      data,
    }))));

    const wrapper = mount(MembershipAuditLogPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    expect(wrapper.findAll("tbody tr td.stack-title").map((cell) => cell.text())).toEqual([
      "Request sent",
      "Information requested",
      "Information sent",
      "Request approved",
      "Request rejected",
      "Request ignored",
      "Request reopened",
      "Request withdrawn",
      "Approved",
    ]);
  });

  it("labels invoice renders and links the stored PDF", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      pagination: { count: 2, page: 1, num_pages: 1, page_size: 25 },
      data: [
        {
          log_id: 13,
          created_at: "2026-10-18T10:00:00+00:00",
          actor_username: "rep1",
          target: { kind: "organization", id: 3, name: "CERN",deleted: false },
          membership_name: "Platinum Sponsor",
          action: "invoice_regenerated",
          expires_at: null,
          request: { request_id: 194, responses: [] },
          invoice: { number: "0003-2027-370275", organization_id: 3, available: true },
        },
        {
          log_id: 12,
          created_at: "2026-10-17T10:00:00+00:00",
          actor_username: "-",
          target: { kind: "organization", id: null, name: "Gone Corp",deleted: true },
          membership_name: "Platinum Sponsor",
          action: "invoice_generated",
          expires_at: null,
          request: null,
          // The organization was deleted, so its PDF can no longer be reached.
          invoice: { number: "0004-2026-111111", organization_id: null, available: false },
        },
      ],
    }))));

    const wrapper = mount(MembershipAuditLogPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Invoice regenerated");
    expect(wrapper.text()).toContain("Invoice generated");
    const link = wrapper.find('a[href="/organization/3/invoice/0003-2027-370275/"]');
    expect(link.exists()).toBe(true);
    expect(link.text()).toContain("0003-2027-370275");
    expect(wrapper.text()).toContain("0004-2026-111111");
    expect(wrapper.findAll('a[href*="/invoice/"]')).toHaveLength(1);
    const deletedTarget = wrapper.findAll("tbody tr")[1]!.findAll("td")[2]!;
    expect(deletedTarget.text()).toBe("Gone Corp (deleted)");
    expect(deletedTarget.find("a").exists()).toBe(false);
  });

  it("turns the page and keeps it in the address", async () => {
    window.history.replaceState(null, "", "/membership/log/");
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const page = Number(new URL(String(input), "http://localhost").searchParams.get("page"));
      return new Response(JSON.stringify({
        pagination: { count: 60, page, num_pages: 2, page_size: 50 },
        data: [{
          log_id: page,
          created_at: "2026-10-18T10:00:00+00:00",
          actor_username: `reviewer${page}`,
          target: { kind: "user", id: null, name: "alice", deleted: false },
          membership_name: "Individual",
          action: "ignored",
          expires_at: null,
          request: null,
          invoice: null,
          representative: null,
          reason: null,
          previous_expires_at: null,
          dues: null,
          termination_reason_category: null,
        }],
      }));
    });
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(MembershipAuditLogPage, { props: { bootstrap } });
    await flushPromises();

    await wrapper.get('a.page-link[aria-label="Next"]').trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("reviewer2");
    expect(window.location.search).toBe("?page=2");
  });

  it("says that the log cannot be loaded", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>Server Error</html>", { status: 500 })));

    const wrapper = mount(MembershipAuditLogPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.text()).toContain("Failed to load membership audit log.");
    expect(wrapper.text()).not.toContain("No audit log entries.");
  });

  it("shows who a representative change replaced", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      pagination: { count: 1, page: 1, num_pages: 1, page_size: 25 },
      data: [{
        log_id: 14,
        created_at: "2026-10-18T10:00:00+00:00",
        actor_username: "committee",
        target: { kind: "organization", id: 3, name: "CERN",deleted: false },
        membership_name: "Platinum Sponsor",
        action: "representative_changed",
        expires_at: null,
        request: null,
        invoice: null,
        representative: { old: "carol", new: "bob" },
      }],
    }))));

    const wrapper = mount(MembershipAuditLogPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Representative changed");
    expect(wrapper.text()).toContain("carol → bob");
    expect(wrapper.find('a[href="/user/carol/"]').text()).toBe("carol");
    expect(wrapper.find('a[href="/user/bob/"]').text()).toBe("bob");
  });

  it("links the actor to their profile unless it is the system", async () => {
    const row = {
      created_at: "2026-10-18T10:00:00+00:00",
      target: { kind: "organization", id: 3, name: "CERN",deleted: false },
      membership_name: "Platinum Sponsor",
      action: "ignored",
      expires_at: null,
      request: null,
      invoice: null,
      representative: null,
      reason: null,
      previous_expires_at: null,
      dues: null,
      termination_reason_category: null,
    };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      pagination: { count: 3, page: 1, num_pages: 1, page_size: 25 },
      data: [
        { ...row, log_id: 1, actor_username: "reviewer" },
        { ...row, log_id: 2, actor_username: "-" },
        // Older rows name the system "system".
        { ...row, log_id: 3, actor_username: "system" },
      ],
    }))));

    const wrapper = mount(MembershipAuditLogPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    const whoCells = wrapper.findAll("tbody tr").map((tr) => tr.findAll("td")[1]);
    expect(whoCells.map((cell) => cell.find("a").exists() ? cell.find("a").attributes("href") : cell.text())).toEqual([
      "/user/reviewer/",
      "-",
      "system",
    ]);
  });

  it("does not link a missing representative", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      pagination: { count: 1, page: 1, num_pages: 1, page_size: 25 },
      data: [{
        log_id: 15,
        created_at: "2026-10-18T10:00:00+00:00",
        actor_username: "bob",
        target: { kind: "organization", id: 3, name: "CERN",deleted: false },
        membership_name: "Platinum Sponsor",
        action: "representative_changed",
        expires_at: null,
        request: null,
        invoice: null,
        // The organization was just claimed: nobody represented it before.
        representative: { old: "", new: "bob" },
        reason: null,
        previous_expires_at: null,
        dues: null,
        termination_reason_category: null,
      }],
    }))));

    const wrapper = mount(MembershipAuditLogPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("(none) → bob");
    const actionCell = wrapper.findAll("tbody tr td")[4];
    expect(actionCell.findAll('a[href^="/user/"]').map((link) => link.text())).toEqual(["bob"]);
  });

  it("renders canonical request-response link segments as anchors", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        return new Response(
          JSON.stringify({
            pagination: { count: 1, page: 1, num_pages: 1, page_size: 25 },
            data: [
              {
                log_id: 11,
                created_at: "2026-04-23T12:00:00+00:00",
                actor_username: "reviewer",
                target: {
                  kind: "user",
                  id: null,
                  name: "alice",
                  deleted: false,
                },
                membership_name: "Individual",
                action: "requested",
                expires_at: null,
                request: {
                  request_id: 8,
                  responses: [
                    {
                      question: "Portfolio",
                      answer_text: "Profile: https://example.com/work",
                      segments: [
                        { kind: "text", text: "Profile: " },
                        { kind: "link", text: "https://example.com/work", url: "https://example.com/work" },
                      ],
                    },
                  ],
                },
              },
            ],
          }),
        );
      }),
    );

    const wrapper = mount(MembershipAuditLogPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    const responseLink = wrapper.find('a[href="https://example.com/work"]');
    expect(responseLink.exists()).toBe(true);
    expect(responseLink.text()).toBe("https://example.com/work");
    expect(wrapper.text()).toContain("Profile:");
  });

  it("sends q to API and keeps username/organization filters in page URL", async () => {
    const historySpy = vi.spyOn(window.history, "replaceState");
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        return new Response(
          JSON.stringify({
            pagination: { count: 0, page: 1, num_pages: 1, page_size: 25 },
            data: [],
            echoedUrl: url,
          }),
        );
      }),
    );

    const wrapper = mount(MembershipAuditLogPage, {
      props: {
        bootstrap: {
          ...bootstrap,
          initialUsername: "alice",
          initialOrganization: "42",
        },
      },
    });

    await flushPromises();
    await flushPromises();

    await wrapper.get('input[name="q"]').setValue("reviewer");
    await wrapper.get('form[data-audit-log-search-form]').trigger("submit");
    await flushPromises();
    await flushPromises();

    const fetchCalls = (global.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map(([url]) => String(url));
    expect(fetchCalls.some((url) => url.includes("q=reviewer"))).toBe(true);
    expect(historySpy).toHaveBeenCalled();
    const lastCall = historySpy.mock.calls.at(-1);
    expect(String(lastCall?.[2])).toContain("q=reviewer");
    expect(String(lastCall?.[2])).toContain("username=alice");
    expect(String(lastCall?.[2])).toContain("organization=42");
  });

  it.each([
    [true, "Nothing found for 'Regular 32'. Searched names, usernames and organizations.", false],
    [false, "Nothing found for 'Regular 32'. Searched usernames and organizations.", true],
  ])("says what a fruitless search looked at (names searched: %s)", async (namesSearched, message, warns) => {
    window.history.replaceState(null, "", "/membership/log/?q=Regular+32");
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      pagination: { count: 0, page: 1, num_pages: 1, page_size: 50 },
      data: [],
      names_searched: namesSearched,
    }))));

    const wrapper = mount(MembershipAuditLogPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.get("tbody").text()).toBe(message);
    expect(wrapper.text().includes("Names can't be searched right now")).toBe(warns);
    expect(wrapper.get('input[name="q"]').attributes("aria-label")).toBe("Search name, username or organization");
  });

  it("shows clear button when q exists and clears search while preserving filters", async () => {
    const historySpy = vi.spyOn(window.history, "replaceState");
    window.history.replaceState(null, "", "/membership/log/?q=alice&username=alice&organization=42");
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      return new Response(
        JSON.stringify({
          pagination: { count: 0, page: 1, num_pages: 1, page_size: 25 },
          data: [],
          echoedUrl: url,
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipAuditLogPage, {
      props: {
        bootstrap: {
          ...bootstrap,
          initialQ: "alice",
          initialUsername: "alice",
          initialOrganization: "42",
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.find('button[aria-label="Clear search"]').exists()).toBe(true);

    await wrapper.get('button[aria-label="Clear search"]').trigger("click");
    await flushPromises();
    await flushPromises();

    const fetchCalls = fetchMock.mock.calls.map(([url]) => String(url));
    expect(fetchCalls.some((url) => url.includes("q=alice"))).toBe(true);
    expect(fetchCalls.some((url) => !url.includes("q=alice") && url.includes("username=alice") && url.includes("organization=42"))).toBe(true);

    const lastCall = historySpy.mock.calls.at(-1);
    expect(String(lastCall?.[2])).not.toContain("q=alice");
    expect(String(lastCall?.[2])).toContain("username=alice");
    expect(String(lastCall?.[2])).toContain("organization=42");
  });
});
