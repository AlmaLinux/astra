import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import MembershipRequestDetailActions from "../components/MembershipRequestDetailActions.vue";

describe("MembershipRequestDetailActions", () => {
  it("renders pending actions, opens a Vue modal, and emits action-success", async () => {
    const wrapper = mount(MembershipRequestDetailActions, {
      props: {
        requestId: 42,
        requestStatus: "pending",
        membershipTypeName: "Sponsor",
        requestTarget: "sponsor@example.com",
        approveUrl: "/api/v1/membership/request/42/approve",
        approveOnHoldUrl: "/api/v1/membership/request/42/approve-on-hold",
        rejectUrl: "/api/v1/membership/request/42/reject",
        rfiUrl: "/api/v1/membership/request/42/rfi",
        ignoreUrl: "/api/v1/membership/request/42/ignore",
        showOnHoldApprove: false,
      },
      global: {
        stubs: {
          MembershipRequestActionModal: {
            props: ["action"],
            template: '<button class="fake-success" @click="$emit(\'success\', { actionKind: action.actionKind, requestStatus: action.requestStatus })">ok</button>',
          },
        },
      },
    });

    expect(wrapper.text()).toContain("Approve");
    expect(wrapper.text()).toContain("Reject");
    expect(wrapper.text()).toContain("Ask for info");
    expect(wrapper.text()).toContain("Ignore");

    await wrapper.get("button.btn-success").trigger("click");
    await wrapper.get("button.fake-success").trigger("click");

    const events = wrapper.emitted("action-success") || [];
    expect(events).toHaveLength(1);
    expect(events[0]?.[0]).toMatchObject({ actionKind: "approve", requestStatus: "pending" });
  });

  it.each([
    ["pending", "Approve this request", "Approve Sponsor request", true, "/api/v1/membership/request/42/approve"],
    ["on_hold", "Approve this on-hold request with committee override", "Approve Sponsor request", false, "/api/v1/membership/request/42/approve-on-hold"],
  ])("sends the approval of a %s request to its own endpoint, with dues only when pending", async (requestStatus, title, dialog, hasDues, url) => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify({ ok: true })));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(MembershipRequestDetailActions, {
      props: {
        requestId: 42,
        requestStatus,
        membershipTypeName: "Sponsor",
        requestTarget: "Acme",
        approveUrl: "/api/v1/membership/request/42/approve",
        approveOnHoldUrl: "/api/v1/membership/request/42/approve-on-hold",
        rejectUrl: "/api/v1/membership/request/42/reject",
        rfiUrl: "/api/v1/membership/request/42/rfi",
        ignoreUrl: "/api/v1/membership/request/42/ignore",
        showOnHoldApprove: true,
        dues: { default_usd: 20000, current_usd: null },
      },
    });

    await wrapper.get(`button[title="${title}"]`).trigger("click");
    expect(wrapper.get(".modal-title").text()).toBe(dialog);
    expect(wrapper.find("#membership-request-action-dues").exists()).toBe(hasDues);
    if (!hasDues) {
      await wrapper.get("#membership-request-action-text").setValue("Sponsor confirmed");
    }
    await wrapper.findAll(".modal-footer button").at(-1)!.trigger("click");
    await flushPromises();

    expect(fetchMock.mock.calls[0]![0]).toBe(url);
  });

  it("renders on-hold approve button only when override is enabled", () => {
    const disabledWrapper = mount(MembershipRequestDetailActions, {
      props: {
        requestId: 42,
        requestStatus: "on_hold",
        membershipTypeName: "Sponsor",
        requestTarget: "sponsor@example.com",
        approveUrl: "/api/v1/membership/request/42/approve",
        approveOnHoldUrl: "/api/v1/membership/request/42/approve-on-hold",
        rejectUrl: "/api/v1/membership/request/42/reject",
        rfiUrl: "/api/v1/membership/request/42/rfi",
        ignoreUrl: "/api/v1/membership/request/42/ignore",
        showOnHoldApprove: false,
      },
      global: {
        stubs: {
          MembershipRequestActionModal: true,
        },
      },
    });

    expect(disabledWrapper.find("button.btn-success").exists()).toBe(false);

    const enabledWrapper = mount(MembershipRequestDetailActions, {
      props: {
        requestId: 42,
        requestStatus: "on_hold",
        membershipTypeName: "Sponsor",
        requestTarget: "sponsor@example.com",
        approveUrl: "/api/v1/membership/request/42/approve",
        approveOnHoldUrl: "/api/v1/membership/request/42/approve-on-hold",
        rejectUrl: "/api/v1/membership/request/42/reject",
        rfiUrl: "/api/v1/membership/request/42/rfi",
        ignoreUrl: "/api/v1/membership/request/42/ignore",
        showOnHoldApprove: true,
      },
      global: {
        stubs: {
          MembershipRequestActionModal: true,
        },
      },
    });

    expect(enabledWrapper.find("button.btn-success").exists()).toBe(true);
  });

  it("offers a custom email, through Send Mail, for each email-sending action", async () => {
    const wrapper = mount(MembershipRequestDetailActions, {
      props: {
        requestId: 42,
        requestStatus: "pending",
        membershipTypeName: "Sponsor",
        requestTarget: "sponsor@example.com",
        approveUrl: "/api/v1/membership/request/42/approve",
        approveOnHoldUrl: "/api/v1/membership/request/42/approve-on-hold",
        rejectUrl: "/api/v1/membership/request/42/reject",
        rfiUrl: "/api/v1/membership/request/42/rfi",
        ignoreUrl: "/api/v1/membership/request/42/ignore",
        sendMailUrl: "/email-tools/send-mail/",
        showOnHoldApprove: false,
      },
      global: {
        stubs: {
          MembershipRequestActionModal: {
            props: ["action"],
            template: '<div class="modal-stub">{{ action ? action.sendMailUrl || "none" : "" }}</div>',
          },
        },
      },
    });

    const expected: Array<[string, string]> = [
      ["Approve", "/email-tools/send-mail/"],
      ["Reject", "/email-tools/send-mail/"],
      ["Ask for info", "/email-tools/send-mail/"],
      ["Ignore", "none"],
    ];
    for (const [label, url] of expected) {
      await wrapper.findAll("button").find((button) => button.text() === label)!.trigger("click");
      expect(wrapper.get(".modal-stub").text()).toBe(url);
    }
  });
});
