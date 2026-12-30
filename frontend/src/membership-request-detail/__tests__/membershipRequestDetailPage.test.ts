import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { expectBroughtIntoView, watchScroll } from "../../shared/__tests__/confirmationSupport";
import MembershipRequestDetailPage from "../MembershipRequestDetailPage.vue";
import type { MembershipRequestDetailBootstrap } from "../types";

const bootstrap: MembershipRequestDetailBootstrap = {
  apiUrl: "/api/v1/membership/requests/42/detail",
  reopenUrl: "/api/v1/membership/request/42/reopen",
  noteSummaryUrl: "/api/v1/membership/notes/42/summary",
  noteDetailUrl: "/api/v1/membership/notes/42",
  noteAddUrl: "/api/v1/membership/notes/42/add",
  notesCanWrite: true,
  approveUrl: "/api/v1/membership/request/42/approve",
  approveOnHoldUrl: "/api/v1/membership/request/42/approve-on-hold",
  rejectUrl: "/api/v1/membership/request/42/reject",
  rfiUrl: "/api/v1/membership/request/42/rfi",
  ignoreUrl: "/api/v1/membership/request/42/ignore",
  sendMailUrl: "/email-tools/send-mail/",
  rescindUrl: "/api/v1/membership/request/42/rescind",
  resubmitUrl: "/api/v1/membership/request/42/resubmit",
  writeEmailUrl: "/api/v1/membership/request/42/write-email",
};

function headerContact(): HTMLAnchorElement | null {
  return document.querySelector("[data-membership-request-detail-header-actions] a");
}

describe("MembershipRequestDetailPage", () => {
  // What membership_request_detail.html renders around the app: the title, and a slot for Contact.
  beforeEach(() => {
    document.body.innerHTML =
      "<h1>Membership request #42</h1><div data-membership-request-detail-header-actions></div>";
  });

  afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  it.each([
    ["loading", () => new Promise<Response>(() => {}), "Loading membership request details..."],
    ["load error", async () => new Response("{}", { status: 500 }), "Unable to load membership request details right now."],
    [
      "loaded",
      async () =>
        new Response(JSON.stringify({
          viewer: { mode: "self_service" },
          request: {
            id: 42,
            status: "pending",
            requested_at: "2026-04-26T10:00:00+00:00",
            requested_by: { show: false, username: "", full_name: "", deleted: false },
            requested_for: { show: false, kind: "user", name: "", full_name: "", username: "", organization_id: null, deleted: false },
            membership_type: { name: "Mirror" },
            responses: [],
          },
        })),
      "Under review",
    ],
  ])("leaves the page's one heading to the shell: %s", async (_state, respond, shown) => {
    vi.stubGlobal("fetch", vi.fn(respond));

    const wrapper = mount(MembershipRequestDetailPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();

    expect(wrapper.text()).toContain(shown);
    expect(document.querySelectorAll("h1")).toHaveLength(1);
  });

  it("renders requested-at with the shared membership timestamp format", async () => {
    const requestedAt = "2026-04-26T10:00:00+00:00";
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            viewer: {
              mode: "committee",
            },
            request: {
              id: 42,
              status: "pending",
              requested_at: requestedAt,
              requested_by: { show: false, username: "", full_name: "", deleted: false },
              requested_for: { show: false, kind: "user", name: "", full_name: "", username: "", organization_id: null, deleted: false },
              membership_type: { name: "Mirror" },
              responses: [],
            },
            committee: {
              reopen: { show: false },
              actions: {
                can_send_mail: true,
                show_on_hold_approve: false,
              },
            },
          }),
        ),
      ),
    );

    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: true,
          MembershipRequestDetailActions: true,
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Requested at");
    expect(wrapper.text()).toContain("Apr 26, 2026, 10:00 UTC");
    expect(wrapper.text()).not.toContain(requestedAt);
  });

  it.each([
    ["rejected", "Rejected on Dec 29, 2026 by regular01"],
    ["ignored", "Ignored on Dec 29, 2026 by regular01"],
  ])("says to the committee when and by whom the request was %s", async (status, shown) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      viewer: { mode: "committee" },
      request: {
        id: 42,
        status,
        requested_at: "2026-12-26T10:00:00+00:00",
        decided_at: "2026-12-29T10:00:00+00:00",
        decided_by_username: "regular01",
        requested_by: { show: false, username: "", full_name: "", deleted: false },
        requested_for: { show: false, kind: "user", name: "", full_name: "", username: "", organization_id: null, deleted: false },
        membership_type: { name: "Mirror" },
        responses: [],
      },
      committee: { reopen: { show: false }, actions: { can_send_mail: true, show_on_hold_approve: false } },
    }))));

    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
      global: { stubs: { MembershipNotesCard: true, MembershipRequestDetailActions: true } },
    });
    await flushPromises();

    expect(wrapper.get('[data-test="request-card"] dd').text()).toBe(shown);
  });

  it("posts to the reopen endpoint with CSRF, refetches detail, and renders warning/deleted markers", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            viewer: {
              mode: "committee",
            },
            request: {
              id: 42,
              status: "ignored",
              requested_at: "2026-04-26T10:00:00+00:00",
              requested_by: { show: true, username: "alice", full_name: "Alice Example", deleted: true },
              requested_for: { show: true, kind: "user", name: "", full_name: "Bob Example", username: "bob", organization_id: null, deleted: true },
              membership_type: { name: "Mirror" },
              responses: [],
            },
            committee: {
              reopen: { show: true },
              compliance_warning: { country_code: "IR", country_label: "Iran" },
              actions: {
                can_send_mail: true,
                show_on_hold_approve: false,
              },
            },
          }),
        ),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true })))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            viewer: {
              mode: "committee",
            },
            request: {
              id: 42,
              status: "pending",
              requested_at: "2026-04-26T10:00:00+00:00",
              requested_by: { show: true, username: "alice", full_name: "Alice Example", deleted: true },
              requested_for: { show: true, kind: "user", name: "", full_name: "Bob Example", username: "bob", organization_id: null, deleted: true },
              membership_type: { name: "Mirror" },
              responses: [],
            },
            committee: {
              reopen: { show: false },
              compliance_warning: { country_code: "IR", country_label: "Iran" },
              actions: {
                can_send_mail: true,
                show_on_hold_approve: false,
              },
            },
          }),
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: {
            template: '<div data-test="notes-card"></div>',
          },
          MembershipRequestDetailActions: {
            template: '<div data-test="actions-card"></div>',
          },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Compliance warning:");
    expect(wrapper.text()).toContain("the declared country of residence, Iran, is on the list of embargoed countries.");
    expect(wrapper.text()).toContain("(deleted)");
    // Their profiles are gone, so the names are not links.
    expect(wrapper.text()).toContain("Alice Example");
    expect(wrapper.find('[data-test="request-card"] a[href^="/user/"]').exists()).toBe(false);

    await wrapper.get('[data-test="reopen-request"]').trigger("click");
    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/membership/request/42/reopen",
      expect.objectContaining({
        method: "POST",
        credentials: "same-origin",
        headers: expect.objectContaining({
          "X-CSRFToken": "csrf-token",
        }),
      }),
    );
    expect(wrapper.text()).toContain("Pending");
  });

  it("surfaces an error when reopen fails", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            viewer: {
              mode: "committee",
            },
            request: {
              id: 42,
              status: "ignored",
              requested_at: "2026-04-26T10:00:00+00:00",
              requested_by: { show: false, username: "", full_name: "", deleted: false },
              requested_for: { show: false, kind: "user", name: "", full_name: "", username: "", organization_id: null, deleted: false },
              membership_type: { name: "Mirror" },
              responses: [],
            },
            committee: {
              reopen: { show: true },
              actions: {
                can_send_mail: false,
                show_on_hold_approve: false,
              },
            },
          }),
        ),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: false }), { status: 500 }));
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipRequestDetailActions: { template: '<div></div>' },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    await wrapper.get('[data-test="reopen-request"]').trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("Unable to reopen membership request right now.");
  });

  it("renders the committee detail surface from the read API and refetches after a committee action", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            viewer: {
              mode: "committee",
            },
            request: {
              id: 42,
              status: "ignored",
              requested_at: "2026-04-26T10:00:00+00:00",
              requested_by: { show: true, username: "alice", full_name: "Alice Example", deleted: false },
              requested_for: { show: true, kind: "user", name: "", full_name: "Bob Example", username: "bob", organization_id: null, deleted: false },
              membership_type: { name: "Mirror" },
              responses: [
                {
                  question: "Domain",
                  answer_text: "mirror.example.org",
                  segments: [{ kind: "link", text: "mirror.example.org", url: "https://mirror.example.org" }],
                },
              ],
            },
            committee: {
              reopen: { show: true },
              actions: {
                can_send_mail: true,
                show_on_hold_approve: false,
              },
            },
          }),
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            viewer: {
              mode: "committee",
            },
            request: {
              id: 42,
              status: "pending",
              requested_at: "2026-04-26T10:00:00+00:00",
              requested_by: { show: true, username: "alice", full_name: "Alice Example", deleted: false },
              requested_for: { show: true, kind: "user", name: "", full_name: "Bob Example", username: "bob", organization_id: null, deleted: false },
              membership_type: { name: "Mirror" },
              responses: [],
            },
            committee: {
              reopen: { show: false },
              actions: {
                can_send_mail: true,
                show_on_hold_approve: false,
              },
            },
          }),
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: {
            template: '<div data-test="notes-card"></div>',
          },
          MembershipRequestDetailActions: {
            template: '<button data-test="action-success" @click="$emit(\'action-success\', { actionKind: \'ignore\' })">action</button>',
          },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Ignored");
    expect(wrapper.text()).toContain("Alice Example");
    expect(wrapper.text()).toContain("Bob Example");
    expect(wrapper.find('a[href="https://mirror.example.org"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="notes-card"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("Reopen");

    await wrapper.get('[data-test="action-success"]').trigger("click");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("uses shell bootstrap for links, labels, note wiring, and action URLs instead of API route fields", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          viewer: {
            mode: "committee",
          },
          request: {
            id: 42,
            status: "pending",
            requested_at: "2026-04-26T10:00:00+00:00",
            requested_by: { show: true, username: "alice", full_name: "Alice Example", deleted: false },
            requested_for: { show: true, kind: "organization", name: "Example Org", full_name: "", username: "", organization_id: 7, deleted: false },
            membership_type: { name: "Mirror" },
            responses: [],
          },
          committee: {
            reopen: { show: true },
            contact: {
              type: "users",
              to: "alice",
              template: "",
              context: { membership_request_id: "42" },
              reply_to: "committee@example.com",
              cc: [],
              action_status: "",
              attachments: [],
            },
            actions: {
              can_send_mail: true,
              show_on_hold_approve: false,
            },
          },
        }),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: {
            template: '<div data-test="notes-card" :data-summary-url="summaryUrl" :data-detail-url="detailUrl" :data-add-url="addUrl" :data-initial-open="String(initialOpen)"></div>',
            props: ["requestId", "summaryUrl", "detailUrl", "addUrl", "canWrite", "initialOpen"],
          },
          MembershipRequestDetailActions: {
            template: '<div data-test="actions-card" :data-approve-url="approveUrl" :data-reject-url="rejectUrl" :data-rfi-url="rfiUrl" :data-ignore-url="ignoreUrl"></div>',
            props: ["approveUrl", "approveOnHoldUrl", "rejectUrl", "rfiUrl", "ignoreUrl", "requestId", "requestStatus", "membershipTypeName", "requestTarget","showOnHoldApprove"],
          },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.find('a[href="/user/alice/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/organization/7/"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("Alice Example (alice)");
    expect(headerContact()?.getAttribute("href")).toBe(
      "/email-tools/send-mail/?type=users&to=alice&template=&membership_request_id=42&reply_to=committee%40example.com",
    );

    const notesCard = wrapper.get('[data-test="notes-card"]');
    expect(notesCard.attributes("data-summary-url")).toBe("/api/v1/membership/notes/42/summary");
    expect(notesCard.attributes("data-detail-url")).toBe("/api/v1/membership/notes/42");
    expect(notesCard.attributes("data-add-url")).toBe("/api/v1/membership/notes/42/add");
    expect(notesCard.attributes("data-initial-open")).toBe("true");

    const actionsCard = wrapper.get('[data-test="actions-card"]');
    expect(actionsCard.attributes("data-approve-url")).toBe("/api/v1/membership/request/42/approve");
    expect(actionsCard.attributes("data-reject-url")).toBe("/api/v1/membership/request/42/reject");
    expect(actionsCard.attributes("data-rfi-url")).toBe("/api/v1/membership/request/42/rfi");
    expect(actionsCard.attributes("data-ignore-url")).toBe("/api/v1/membership/request/42/ignore");
  });

  it("flags in-kind renewals and lets approvers who may set dues review them", async () => {
    for (const canSetDues of [true, false]) {
      vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({
        viewer: { mode: "committee" },
        request: {
          id: 42,
          status: "pending",
          requested_at: "2026-04-26T10:00:00+00:00",
          requested_by: { show: false, username: "", full_name: "", deleted: false },
          requested_for: { show: true, kind: "organization", name: "Acme Org", full_name: "", username: "", organization_id: 3, deleted: false },
          membership_type: { name: "Gold Sponsor Member" },
          responses: [],
        },
        committee: {
          reopen: { show: false },
          compliance_warning: null,
          dues: { default_usd: 20000, current_usd: 0 },
          actions: { can_send_mail: true, show_on_hold_approve: false, can_set_dues: canSetDues },
        },
      }))));

      const wrapper = mount(MembershipRequestDetailPage, {
        props: { bootstrap },
        global: {
          stubs: {
            MembershipNotesCard: { template: "<div />" },
            MembershipRequestDetailActions: { props: ["dues"], template: '<div data-test="actions-card">{{ JSON.stringify(dues) }}</div>' },
          },
        },
      });
      await flushPromises();
      await flushPromises();

      const badge = wrapper.get('[data-test="request-card"] [data-membership-request-dues]');
      expect(badge.text()).toBe("In-kind");
      expect(badge.attributes("title")).toBe("Pays $0 of $20,000");
      expect(wrapper.get('[data-test="actions-card"]').text()).toBe(JSON.stringify(canSetDues ? { default_usd: 20000, current_usd: 0 } : null));
    }
  });

  it("renders self-service organization copy parity for on-hold requests", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          viewer: {
            mode: "self_service",
          },
          request: {
            id: 42,
            status: "on_hold",
            requested_at: "2026-04-26T10:00:00+00:00",
              requested_by: { show: false, username: "", full_name: "", deleted: false },
              requested_for: { show: true, kind: "organization", name: "Example Org", full_name: "", username: "", organization_id: 7, deleted: false },
            membership_type: { name: "Mirror" },
            responses: [],
          },
          self_service: {
            can_resubmit: true,
            can_rescind: true,
            committee_email: "committee@example.com",
            question: null,
            form: {
              fields: [
                { name: "q_domain", label: "Domain name of the mirror", widget: "text", value: "mirror.example.org", required: true, disabled: false, help_text: "", errors: [] },
              ],
              non_field_errors: [],
            },
          },
        }),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    const detailLabels = wrapper.findAll("dt").map((node) => node.text());

    expect(wrapper.text()).toContain("Action required");
    expect(detailLabels).toContain("Organization");
    expect(detailLabels).not.toContain("Requested for");
    expect(wrapper.text()).toContain("Your answer is needed");
    expect(headerContact()).toBeNull();
    expect(wrapper.find('[data-test="committee-card"]').exists()).toBe(false);
  });

  it("renders the requester RFI response form when the requester is also a committee viewer", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          viewer: {
            mode: "committee",
          },
          request: {
            id: 42,
            status: "on_hold",
            requested_at: "2026-04-26T10:00:00+00:00",
            requested_by: { show: true, username: "alice", full_name: "Alice Committee", deleted: false },
            requested_for: { show: false, kind: "user", name: "", full_name: "", username: "", organization_id: null, deleted: false },
            membership_type: { name: "Mirror" },
            responses: [],
          },
          committee: {
            reopen: { show: false },
            actions: {
              can_send_mail: false,
              show_on_hold_approve: true,
            },
          },
          self_service: {
            can_resubmit: true,
            can_rescind: true,
            committee_email: "committee@example.com",
            question: null,
            form: {
              fields: [
                { name: "q_domain", label: "Domain name of the mirror", widget: "text", value: "mirror.example.org", required: true, disabled: false, help_text: "", errors: [] },
              ],
              non_field_errors: [],
            },
          },
        }),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: {
            template: '<div data-test="notes-card"></div>',
          },
          MembershipRequestDetailActions: {
            template: '<div data-test="actions-card"></div>',
          },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.find('[data-test="actions-card"]').exists()).toBe(true);
    expect(wrapper.get('input[name="q_domain"]').element).toBeTruthy();
    expect(wrapper.text()).toContain("Your answer is needed");
  });

  it("resubmits through the API, showing its validation errors, then rereads the detail", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            viewer: {
              mode: "self_service",
            },
            request: {
              id: 42,
              status: "on_hold",
              requested_at: "2026-04-26T10:00:00+00:00",
              requested_by: { show: false, username: "", full_name: "", deleted: false },
              requested_for: { show: false, kind: "user", name: "", full_name: "", username: "", organization_id: null, deleted: false },
              membership_type: { name: "Mirror" },
              responses: [],
            },
            self_service: {
              can_resubmit: true,
              can_rescind: true,
              committee_email: "committee@example.com",
              question: null,
              form: {
                fields: [
                  { name: "q_domain", label: "Domain name of the mirror", widget: "text", value: "mirror.example.org", required: true, disabled: false, help_text: "", errors: [] },
                  { name: "q_pull_request", label: "Please provide a link to your pull request on https://github.com/AlmaLinux/mirrors/", widget: "text", value: "https://github.com/AlmaLinux/mirrors/pull/123", required: true, disabled: false, help_text: "", errors: [] },
                  { name: "q_additional_information", label: "Anything else?", widget: "textarea", value: "Synced daily.", required: false, disabled: false, help_text: "", errors: [] },
                  { name: "answer", label: "Your answer", widget: "textarea", value: "", required: false, disabled: false, help_text: "", errors: [] },
                ],
                non_field_errors: [],
              },
            },
          }),
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            ok: false,
            errors: { q_domain: ["Enter a valid URL."], __all__: ["Please fix the highlighted answers."] },
          }),
          { status: 400 },
        ),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true })))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            viewer: {
              mode: "self_service",
            },
            request: {
              id: 42,
              status: "pending",
              requested_at: "2026-04-26T10:00:00+00:00",
              requested_by: { show: false, username: "", full_name: "", deleted: false },
              requested_for: { show: false, kind: "user", name: "", full_name: "", username: "", organization_id: null, deleted: false },
              membership_type: { name: "Mirror" },
              responses: [],
            },
            self_service: {
              can_resubmit: false,
              can_rescind: true,
              committee_email: "committee@example.com",
              question: null,
              form: null,
            },
          }),
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    await wrapper.get('input[name="q_domain"]').setValue("not a url");
    await wrapper.get('textarea[name="q_additional_information"]').setValue("Now synced hourly.");
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();
    // The question wants an answer.
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await wrapper.get('textarea[name="answer"]').setValue("Yes, it is public.");
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    const [url, init] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(url).toBe("/api/v1/membership/request/42/resubmit");
    expect((init.headers as Record<string, string>)["X-CSRFToken"]).toBe("csrf-token");
    expect(Object.fromEntries((init.body as FormData).entries())).toEqual({
      q_domain: "not a url",
      q_pull_request: "https://github.com/AlmaLinux/mirrors/pull/123",
      q_additional_information: "Now synced hourly.",
      answer: "Yes, it is public.",
    });
    expect(wrapper.text()).toContain("Enter a valid URL.");
    expect(wrapper.get("#q_domain").element.parentElement?.textContent).toContain("Enter a valid URL.");
    expect(wrapper.get("label[for='q_domain']").text()).toBe("Domain name of the mirror *Required");
    expect(wrapper.get('form [role="alert"]').text()).toBe("Please fix the highlighted answers.");

    await wrapper.get('input[name="q_domain"]').setValue("mirror.example.org");
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(wrapper.text()).toContain("Under review");
    expect(wrapper.text()).toContain("Your request has been resubmitted for review.");
  });

  it("shows a refused committee action's custom-email warning after rereading the detail", async () => {
    const fetchMock = vi.fn().mockImplementation(async () => new Response(JSON.stringify({
      viewer: { mode: "committee" },
      request: {
        id: 42,
        status: "pending",
        requested_at: "2026-04-26T10:00:00+00:00",
        requested_by: { show: false, username: "", full_name: "", deleted: false },
        requested_for: { show: false, kind: "organization", name: "Unreachable Org", full_name: "", username: "", organization_id: 7, deleted: false },
        membership_type: { name: "Gold" },
        responses: [],
      },
      committee: { reopen: { show: false }, actions: { can_send_mail: true, show_on_hold_approve: false } },
    })));
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: { template: "<div />" },
          MembershipRequestDetailActions: {
            props: ["sendMailUrl"],
            template: `<button data-test="action-success" :data-send-mail-url="sendMailUrl" @click="$emit('action-success', {
              actionKind: 'reject',
              payload: { ok: true, warning: 'No recipient is available for a custom email.' },
            })">action</button>`,
          },
        },
      },
    });
    await flushPromises();

    expect(wrapper.get('[data-test="action-success"]').attributes("data-send-mail-url")).toBe("/email-tools/send-mail/");
    await wrapper.get('[data-test="action-success"]').trigger("click");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(wrapper.get(".alert-warning").text()).toBe("No recipient is available for a custom email.");
  });

  it.each([
    ["rejected", "Rejected, but regular20 hasn't been told. No email was sent."],
    ["on_hold", "On hold, but regular20 hasn't been told. No email was sent."],
  ])("says that nobody was told of a %s request, and opens its email", async (untold, text) => {
    const sendMail = {
      type: "users",
      to: "regular20",
      template: "membership-request-rejected",
      context: {},
      reply_to: "",
      cc: [],
      action_status: untold,
      attachments: [],
    };
    const fetchMock = vi.fn(async (url: string, _init?: RequestInit) => new Response(JSON.stringify(
      url === bootstrap.writeEmailUrl
        ? { ok: true, send_mail: sendMail }
        : {
            viewer: { mode: "committee" },
            request: {
              id: 42,
              status: untold,
              requested_at: "2026-04-26T10:00:00+00:00",
              requested_by: { show: false, username: "", full_name: "", deleted: false },
              requested_for: { show: true, kind: "user", name: "", full_name: "Regular 20 User", username: "regular20", organization_id: null, deleted: false },
              membership_type: { name: "Mirror" },
              responses: [],
            },
            committee: { reopen: { show: false }, untold_decision: untold, review_counts: null, actions: { can_send_mail: true, show_on_hold_approve: false } },
          },
    )));
    vi.stubGlobal("fetch", fetchMock);
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
      global: { stubs: { MembershipNotesCard: true, MembershipRequestDetailActions: true } },
    });
    await flushPromises();

    const banner = wrapper.get('[data-test="untold-decision"]');
    expect(banner.get("span").text()).toBe(text);

    await banner.get("button").trigger("click");
    await flushPromises();

    expect(assign).toHaveBeenCalledWith(
      `/email-tools/send-mail/?type=users&to=regular20&template=membership-request-rejected&action_status=${untold}`,
    );
    vi.unstubAllGlobals();
  });

  // The API leaves the target out when it is whoever sent the request.
  it("names the sender of their own request where a decision needs a name", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      viewer: { mode: "committee" },
      request: {
        id: 42,
        status: "approved",
        requested_at: "2026-04-26T10:00:00+00:00",
        requested_by: { show: true, username: "regular20", full_name: "Regular 20 User", deleted: false },
        requested_for: { show: false, kind: "user", name: "", full_name: "", username: "", organization_id: null, deleted: false },
        membership_type: { name: "Mirror" },
        responses: [],
      },
      committee: { reopen: { show: false }, untold_decision: "approved", review_counts: null, actions: { can_send_mail: true, show_on_hold_approve: false } },
    }))));
    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: true,
          MembershipRequestDetailActions: {
            props: ["requestTarget", "requestTargetName"],
            template: '<div data-test="actions">{{ requestTarget }} | {{ requestTargetName }}</div>',
          },
        },
      },
    });
    await flushPromises();

    expect(wrapper.get('[data-test="untold-decision"] span').text()).toBe(
      "Approved, but regular20 hasn't been told. No email was sent.",
    );
    expect(wrapper.get('[data-test="actions"]').text()).toBe("Regular 20 User (regular20) | Regular 20 User");
    vi.unstubAllGlobals();
  });

  function selfServicePayload(status: string, canRescind: boolean): Response {
    return new Response(
      JSON.stringify({
        viewer: {
          mode: "self_service",
        },
        request: {
          id: 42,
          status,
          requested_at: "2026-04-26T10:00:00+00:00",
          requested_by: { show: false, username: "", full_name: "", deleted: false },
          requested_for: { show: false, kind: "user", name: "", full_name: "", username: "", organization_id: null, deleted: false },
          membership_type: { name: "Mirror" },
          responses: [],
        },
        self_service: {
          can_resubmit: false,
          can_rescind: canRescind,
          committee_email: "committee@example.com",
          question: null,
          form: null,
        },
      }),
    );
  }

  it.each([
    ["committee", "pending", "Pending"],
    ["committee", "on_hold", "On hold"],
    ["committee", "approved", "Approved"],
    ["committee", "rejected", "Rejected"],
    ["committee", "ignored", "Ignored"],
    ["committee", "rescinded", "Rescinded"],
    ["self_service", "pending", "Under review"],
    ["self_service", "on_hold", "Action required"],
    ["self_service", "approved", "Approved"],
    ["self_service", "rejected", "Rejected"],
    ["self_service", "rescinded", "Withdrawn"],
  ])("tells the %s reader the state %s as %s", async (mode, status, label) => {
    const body = await selfServicePayload(status, false).json();
    body.viewer.mode = mode;
    if (mode === "committee") {
      delete body.self_service;
      body.committee = { reopen: { show: false }, review_counts: null };
    }
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(body))));
    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
      global: { stubs: { MembershipNotesCard: true } },
    });
    await flushPromises();

    expect(wrapper.findAll("dd")[0].text()).toBe(label);
    vi.unstubAllGlobals();
  });

  it("rescinds through the API after confirmation and refetches the detail", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(selfServicePayload("pending", true))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true })))
      .mockResolvedValueOnce(selfServicePayload("rescinded", false));
    vi.stubGlobal("fetch", fetchMock);

    const scroll = watchScroll();
    const wrapper = mount(MembershipRequestDetailPage, {
      attachTo: document.body,
      props: { bootstrap },
    });
    await flushPromises();

    expect(wrapper.find("#rescind-confirm-modal").exists()).toBe(false);
    await wrapper.get('[data-test="rescind-request"]').trigger("click");
    await wrapper.get('#rescind-confirm-modal [data-test="confirm-rescind"]').trigger("click");
    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/membership/request/42/rescind",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({ "X-CSRFToken": "csrf-token" }),
      }),
    );
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(wrapper.text()).toContain("Your request has been withdrawn.");
    expectBroughtIntoView(wrapper.get(".alert-success").element, scroll);
    expect(wrapper.text()).toContain("Withdrawn");
    expect(wrapper.text()).not.toContain("Need to change something?");
    expect(wrapper.find('[data-test="rescind-request"]').exists()).toBe(false);
    expect(wrapper.find("#rescind-confirm-modal").exists()).toBe(false);
  });

  it("shows a waiting request to its sender, who can only withdraw it", async () => {
    const waiting = await selfServicePayload("pending", true).json();
    waiting.request.responses = [{ question: "Contributions", segments: [{ kind: "text", text: "Packaging.", url: "" }] }];
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(waiting))));
    const wrapper = mount(MembershipRequestDetailPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.findAll("dt").map((node) => node.text())).toEqual(["Status", "Requested", "Type", "Contributions"]);
    expect(wrapper.findAll("dd")[0].text()).toBe("Under review");
    expect(wrapper.text()).not.toContain("Request responses");
    expect(wrapper.text()).toContain("Need to change something? Withdraw this request and send a new one.");
    expect(wrapper.find("textarea, input").exists()).toBe(false);

    const button = wrapper.get('[data-test="rescind-request"]');
    expect(button.text()).toBe("Withdraw request");
    await button.trigger("click");
    const dialog = wrapper.get("#rescind-confirm-modal");
    expect(dialog.text()).toContain("Withdraw membership request?");
    expect(dialog.text()).toContain("Are you sure you want to withdraw this membership request? This action cannot be undone.");
    expect(dialog.get('[data-test="confirm-rescind"]').text()).toBe("Withdraw request");
  });

  it("rescinds nothing when the confirmation is closed", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(selfServicePayload("pending", true));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(MembershipRequestDetailPage, { props: { bootstrap } });
    await flushPromises();

    await wrapper.get('[data-test="rescind-request"]').trigger("click");
    await wrapper.get('#rescind-confirm-modal [aria-label="Close"]').trigger("click");

    expect(wrapper.find("#rescind-confirm-modal").exists()).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  async function mountWithQuestion(question: { asked_at: string; email: string; text: string }) {
    const held = await selfServicePayload("on_hold", true).json();
    held.self_service.can_resubmit = true;
    held.self_service.question = question;
    const field = { widget: "textarea", value: "", required: false, disabled: false, help_text: "", errors: [] };
    held.self_service.form = {
      fields: [
        { ...field, name: "q_contributions", label: "Contributions", value: "Packaging." },
        { ...field, name: "q_additional_information", label: "Additional information" },
        { ...field, name: "answer", label: "Your answer" },
      ],
      non_field_errors: [],
    };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(held))));
    const wrapper = mount(MembershipRequestDetailPage, { props: { bootstrap } });
    await flushPromises();
    return wrapper;
  }

  it("puts the committee's question above the answer", async () => {
    const wrapper = await mountWithQuestion({
      asked_at: "2026-04-27T10:00:00+00:00",
      email: "alice@example.com",
      text: "Which <b>packages</b>?",
    });

    const card = wrapper.get('[data-test="question-card"]');
    expect(card.get(".card-header").text()).toBe("Your answer is needed");
    const alert = card.get(".alert-warning");
    expect(alert.text()).toContain("The Membership Committee asked on Apr 27, 2026, by email to alice@example.com:");
    expect(alert.text()).toContain("Which <b>packages</b>?");
    expect(card.get("label[for='answer']").text()).toBe("Your answer *Required");
    const details = card.get("details");
    expect(details.element.open).toBe(false);
    expect(details.get("summary").text()).toBe("Change what you wrote in the request");
    expect(details.findAll("textarea").map((area) => area.attributes("name"))).toEqual(["q_contributions"]);
    expect(card.get('button[type="submit"]').text()).toBe("Send answer");
    expect(card.get('[data-test="rescind-request"]').text()).toBe("Withdraw request");
    expect(wrapper.findAll('[data-test="rescind-request"]')).toHaveLength(1);
    expect(card.text()).toContain("Something unclear? Write to committee@example.com.");
    expect(card.find('a[href="mailto:committee@example.com"]').exists()).toBe(true);
    expect(wrapper.text()).not.toContain("Need to change something?");
  });

  it("points to the email when the question was not kept, and names no unknown address", async () => {
    const wrapper = await mountWithQuestion({ asked_at: "2026-04-27T10:00:00+00:00", email: "", text: "" });

    const alert = wrapper.get('[data-test="question-card"] .alert-warning');
    expect(alert.text()).toContain("The Membership Committee asked on Apr 27, 2026:");
    expect(alert.text()).toContain("The question is in the email we sent you.");
    expect(alert.text()).not.toContain("by email to");
  });

  it("shows the API error when rescinding fails", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(selfServicePayload("pending", true))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: false, error: "This request can no longer be withdrawn." }), { status: 400 }));
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipRequestDetailPage, {
      props: { bootstrap },
    });
    await flushPromises();

    await wrapper.get('[data-test="rescind-request"]').trigger("click");
    await wrapper.get('#rescind-confirm-modal [data-test="confirm-rescind"]').trigger("click");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(wrapper.get(".alert-danger").text()).toBe("This request can no longer be withdrawn.");
    expect(wrapper.find("#rescind-confirm-modal").exists()).toBe(false);
  });
});