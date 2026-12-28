import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import MembershipRequestActionModal from "../components/MembershipRequestActionModal.vue";
import type { MembershipRequestActionIntent } from "../types";

const rejectAction: MembershipRequestActionIntent = {
  requestId: 42,
  requestStatus: "pending",
  actionKind: "reject",
  actionUrl: "/api/v1/membership/request/42/reject",
  requestTarget: "alice",
  membershipType: "Individual",
};

describe("MembershipRequestActionModal", () => {
  it("copies the selected reject preset into the textarea", async () => {
    const wrapper = mount(MembershipRequestActionModal, {
      props: {
        action: rejectAction,
      },
    });

    const preset = wrapper.get("#membership-request-action-preset");
    const textarea = wrapper.get("#membership-request-action-text");

    expect(wrapper.text()).toContain("No answer to our question");
    expect(wrapper.text()).toContain("Embargoed country");
    expect(wrapper.get("label[for='membership-request-action-preset']").text()).toBe("Quick responses");
    expect(wrapper.find("label[for='membership-request-action-text']").exists()).toBe(true);

    await preset.setValue(
      "This decision is due to legal requirements that currently prevent the AlmaLinux OS Foundation from approving applications from certain countries.",
    );

    expect((textarea.element as HTMLTextAreaElement).value).toBe(
      "This decision is due to legal requirements that currently prevent the AlmaLinux OS Foundation from approving applications from certain countries.",
    );
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  function buttonByText(wrapper: ReturnType<typeof mount>, text: string) {
    return wrapper.findAll("button").find((button) => button.text() === text);
  }

  // Blocked actions stay disabled, with the reason as the tooltip on the button's wrapper.
  function expectBlocked(wrapper: ReturnType<typeof mount>, text: string, reason: string): void {
    const button = buttonByText(wrapper, text)!;
    expect(button.attributes("disabled")).toBeDefined();
    expect(button.element.parentElement?.getAttribute("title")).toBe(reason);
  }

  function expectEnabled(wrapper: ReturnType<typeof mount>, text: string): void {
    expect(buttonByText(wrapper, text)!.attributes("disabled")).toBeUndefined();
  }

  it("keeps an on-hold override disabled until the committee justifies it", async () => {
    const wrapper = mount(MembershipRequestActionModal, {
      props: {
        action: { ...rejectAction, requestStatus: "on_hold", actionKind: "approve_on_hold", actionUrl: "/api/v1/membership/request/42/approve-on-hold" },
      },
    });

    expectBlocked(wrapper, "Approve", "Enter a justification for the override first.");
    await wrapper.get("#membership-request-action-text").setValue("   ");
    expectBlocked(wrapper, "Approve", "Enter a justification for the override first.");

    await wrapper.get("#membership-request-action-text").setValue("Sponsor confirmed by phone");
    expectEnabled(wrapper, "Approve");
    expect(wrapper.find('[role="alert"]').exists()).toBe(false);
  });

  // The action API's answer to a custom-email action: what Send Mail needs to write it.
  const sendMail = {
    type: "users",
    to: "alice",
    template: "membership-request-rejected",
    context: { membership_type: "Individual", rejection_reason: "Not eligible" },
    reply_to: "committee@example.com",
    cc: ["billing@example.com", "rep@example.com"],
    action_status: "rejected",
    attachments: ["tok-1", "tok-2"],
  };

  function stubCustomEmailAction(payload: object) {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(payload)));
    vi.stubGlobal("fetch", fetchMock);
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    return { fetchMock, assign };
  }

  it("acts through the API without the standard email, then opens Send Mail pre-filled", async () => {
    const { fetchMock, assign } = stubCustomEmailAction({ ok: true, send_mail: sendMail });
    const wrapper = mount(MembershipRequestActionModal, {
      props: {
        action: { ...rejectAction, sendMailUrl: "/email-tools/send-mail/" },
      },
    });

    await wrapper.get("#membership-request-action-text").setValue("  Not eligible  ");
    await buttonByText(wrapper, "Reject with custom email")!.trigger("click");
    await flushPromises();

    expect(wrapper.find("form").exists()).toBe(false);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/membership/request/42/reject");
    expect((init.headers as Record<string, string>)["X-CSRFToken"]).toBe("csrf-token");
    expect(Object.fromEntries((init.body as FormData).entries())).toEqual({ reason: "Not eligible", custom_email: "1" });

    const sendMailLink = new URL(assign.mock.calls[0][0] as string, "http://localhost");
    expect(sendMailLink.pathname).toBe("/email-tools/send-mail/");
    expect([...sendMailLink.searchParams.entries()]).toEqual([
      ["type", "users"],
      ["to", "alice"],
      ["template", "membership-request-rejected"],
      ["membership_type", "Individual"],
      ["rejection_reason", "Not eligible"],
      ["reply_to", "committee@example.com"],
      ["action_status", "rejected"],
      ["cc", "billing@example.com, rep@example.com"],
      ["attachment", "tok-1"],
      ["attachment", "tok-2"],
    ]);
    expect(wrapper.emitted("success")).toBeUndefined();
  });

  it("finishes a bulk on-hold approval whose requests were all approved meanwhile", async () => {
    const fetchMock = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            ok: true,
            approved: 0,
            rejected: 0,
            ignored: 0,
            failures: 0,
            group_sync_failures: 0,
            already_in_target: 2,
            skipped_discounted: [],
          }),
        ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(MembershipRequestActionModal, {
      props: {
        action: {
          ...rejectAction,
          requestStatus: "on_hold",
          actionKind: "approve_on_hold",
          actionUrl: "/api/v1/membership/requests/bulk",
          bulkRequestIds: [7, 9],
        },
      },
    });

    await wrapper.get("#membership-request-action-text").setValue("Verified");
    await wrapper.get(".btn.btn-success").trigger("click");
    await flushPromises();

    const [success] = wrapper.emitted("success")![0] as [{ payload: { warning: string } }];
    expect(success.payload.warning).toBe("Approved 0 of 2; 2 already approved.");
    expect(wrapper.find("button[disabled]").exists()).toBe(false);
  });

  it("reports the action done when no custom email can follow", async () => {
    const { assign } = stubCustomEmailAction({
      ok: true,
      message: "Rejected request for Unreachable Org.",
      warning: "No recipient is available for a custom email.",
    });
    const wrapper = mount(MembershipRequestActionModal, {
      props: {
        action: { ...rejectAction, sendMailUrl: "/email-tools/send-mail/" },
      },
    });

    await buttonByText(wrapper, "Reject with custom email")!.trigger("click");
    await flushPromises();

    expect(assign).not.toHaveBeenCalled();
    expect(wrapper.emitted("success")?.[0]?.[0]).toMatchObject({
      actionKind: "reject",
      payload: { warning: "No recipient is available for a custom email." },
    });
    expect(wrapper.emitted("close")).toHaveLength(1);
  });

  it("shows a refused custom-email action", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Request not found." }), { status: 404 }));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(MembershipRequestActionModal, {
      props: {
        action: { ...rejectAction, sendMailUrl: "/email-tools/send-mail/" },
      },
    });

    await buttonByText(wrapper, "Reject with custom email")!.trigger("click");
    await flushPromises();

    expect(wrapper.get('[role="alert"]').text()).toBe("Request not found.");
    expect(wrapper.emitted("close")).toBeUndefined();
  });

  it.each([
    ["approve_on_hold", "Approve Individual request", "Approve", "justification", "Vouched for"],
    ["reject", "Reject Individual request", "Reject", "reason", "Vouched for"],
    ["rfi", "Request information for Individual request", "Send question", "rfi_message", "Vouched for"],
    ["ignore", "Ignore Individual request", "Ignore", "", ""],
  ] as const)("sends a %s action with its own field", async (actionKind, title, button, field, text) => {
    const { fetchMock } = stubCustomEmailAction({ ok: true });
    const wrapper = mount(MembershipRequestActionModal, { props: { action: { ...rejectAction, actionKind } } });
    expect(wrapper.get(".modal-title").text()).toBe(title);
    if (field) {
      await wrapper.get("#membership-request-action-text").setValue(text);
    } else {
      expect(wrapper.find("textarea").exists()).toBe(false);
      expect(wrapper.text()).toContain("does not approve the membership, nor does it notify the user");
    }

    await buttonByText(wrapper, button)!.trigger("click");
    await flushPromises();

    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(Object.fromEntries((init.body as FormData).entries())).toEqual(field ? { [field]: text } : {});
    expect(wrapper.emitted("success")?.[0]?.[0]).toMatchObject({ actionKind });
  });

  it.each([".modal-footer .btn-secondary", ".modal-header button"])("closes from %s without sending anything", async (selector) => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(MembershipRequestActionModal, { props: { action: rejectAction } });

    await wrapper.get(selector).trigger("click");

    expect(wrapper.emitted("close")).toHaveLength(1);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each<[string, Partial<MembershipRequestActionIntent>]>([
    ["one request", {}],
    ["a bulk approval", { actionKind: "approve_on_hold", bulkRequestIds: [7, 9] }],
  ])("stays open with the server's reason when %s is refused", async (_name, overrides) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Already decided." }), { status: 400 })));
    const wrapper = mount(MembershipRequestActionModal, { props: { action: { ...rejectAction, ...overrides } } });

    await wrapper.get("#membership-request-action-text").setValue("Verified");
    await wrapper.findAll(".modal-footer button").at(-1)!.trigger("click");
    await flushPromises();

    expect(wrapper.get('[role="alert"]').text()).toBe("Already decided.");
    expect(wrapper.emitted("success")).toBeUndefined();
    expect(wrapper.emitted("close")).toBeUndefined();
    expect(wrapper.find(".modal-footer button[disabled]").exists()).toBe(false);
  });

  it("cannot be dismissed while the action is being sent", async () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));
    const wrapper = mount(MembershipRequestActionModal, { props: { action: rejectAction } });

    await buttonByText(wrapper, "Reject")!.trigger("click");
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await wrapper.get(".modal").trigger("click");

    expect(wrapper.emitted("close")).toBeUndefined();
    expect(wrapper.find('[aria-label="Close"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("requires the question for the standard email but not for a custom one", async () => {
    const { fetchMock } = stubCustomEmailAction({ ok: true, send_mail: { ...sendMail, cc: [], attachments: [] } });
    const wrapper = mount(MembershipRequestActionModal, {
      props: {
        action: { ...rejectAction, actionKind: "rfi", sendMailUrl: "/email-tools/send-mail/" },
      },
    });

    // The standard email needs something to ask; a custom email is written in Send Mail.
    expectBlocked(wrapper, "Send question", "Enter your question first.");
    expectEnabled(wrapper, "Send question with custom email");
    await wrapper.get("#membership-request-action-text").setValue("Please share your mirror URL.");
    expectEnabled(wrapper, "Send question");

    // Submitting disables every button, so the custom-email path is checked last.
    await wrapper.get("#membership-request-action-text").setValue("");
    await buttonByText(wrapper, "Send question with custom email")!.trigger("click");
    await flushPromises();
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(Object.fromEntries((init.body as FormData).entries())).toEqual({ custom_email: "1" });
  });

  it("asks for the bare question or reason only where the text goes into an email", () => {
    const hintFor = (actionKind: MembershipRequestActionIntent["actionKind"]) => {
      const wrapper = mount(MembershipRequestActionModal, { props: { action: { ...rejectAction, actionKind } } });
      const hintId = wrapper.get("#membership-request-action-text").attributes("aria-describedby");
      return hintId ? wrapper.get(`#${hintId}`).text() : "";
    };

    expect(hintFor("rfi")).toMatch(/^Write only the question\..*already has a greeting.*signature/);
    expect(hintFor("reject")).toMatch(/^Write only the reason\..*already has a greeting.*signature/);
    // An override's justification stays in the audit trail.
    expect(hintFor("approve_on_hold")).toBe("");
  });

  it("offers no custom email without a Send Mail URL or for bulk actions", () => {
    for (const action of [rejectAction, { ...rejectAction, sendMailUrl: "/email-tools/send-mail/", bulkRequestIds: [1, 2, 3] }]) {
      const wrapper = mount(MembershipRequestActionModal, { props: { action } });
      expect(wrapper.text()).not.toContain("with custom email");
    }
  });

  describe("dues at approval", () => {
    const approveAction: MembershipRequestActionIntent = {
      requestId: 7,
      requestStatus: "pending",
      actionKind: "approve",
      actionUrl: "/api/v1/membership/request/7/approve",
      requestTarget: "Acme Org",
      membershipType: "Gold Sponsor Member",
      sendMailUrl: "/email-tools/send-mail/",
      dues: { default_usd: 20000, current_usd: 5000 },
    };

    function mockApproveFetch() {
      const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify({ ok: true })));
      vi.stubGlobal("fetch", fetchMock);
      return fetchMock;
    }

    function sentBody(fetchMock: ReturnType<typeof mockApproveFetch>): FormData {
      return fetchMock.mock.calls[0]?.[1]?.body as FormData;
    }

    it("keeps a renewal's in-kind discount unless the committee changes it", async () => {
      const fetchMock = mockApproveFetch();
      const wrapper = mount(MembershipRequestActionModal, { props: { action: approveAction } });

      expect(wrapper.text()).toContain("Pays $5,000 of $20,000 under an in-kind agreement");
      expect((wrapper.get("#membership-request-action-dues").element as HTMLInputElement).value).toBe("5000");

      await buttonByText(wrapper, "Approve")!.trigger("click");
      await new Promise((resolve) => setTimeout(resolve, 0));

      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(sentBody(fetchMock).has("dues_usd")).toBe(false);
    });

    it("requires a reason when the committee changes the dues", async () => {
      const fetchMock = mockApproveFetch();
      const wrapper = mount(MembershipRequestActionModal, {
        props: { action: { ...approveAction, dues: { default_usd: 20000, current_usd: null } } },
      });

      expect((wrapper.get("#membership-request-action-dues").element as HTMLInputElement).value).toBe("");
      await wrapper.get("#membership-request-action-dues").setValue("0");
      expectBlocked(wrapper, "Approve", "Give a reason for the dues change first.");

      await wrapper.get("#membership-request-action-dues-reason").setValue("Mirror bandwidth in kind");
      await buttonByText(wrapper, "Approve")!.trigger("click");
      await new Promise((resolve) => setTimeout(resolve, 0));

      expect(sentBody(fetchMock).get("dues_usd")).toBe("0");
      expect(sentBody(fetchMock).get("dues_reason")).toBe("Mirror bandwidth in kind");
    });

    it("carries changed dues through a custom-email approval", async () => {
      const fetchMock = mockApproveFetch();
      vi.stubGlobal("location", { ...window.location, assign: vi.fn() });
      const wrapper = mount(MembershipRequestActionModal, { props: { action: approveAction } });

      await wrapper.get("#membership-request-action-dues").setValue("20000");
      await wrapper.get("#membership-request-action-dues-reason").setValue("In-kind agreement ended");
      await buttonByText(wrapper, "Approve with custom email")!.trigger("click");
      await flushPromises();

      expect(Object.fromEntries(sentBody(fetchMock).entries())).toEqual({
        dues_usd: "20000",
        dues_reason: "In-kind agreement ended",
        custom_email: "1",
      });
    });

    it("charges the standard price when the committee empties a renewal's discounted dues", async () => {
      const fetchMock = mockApproveFetch();
      const wrapper = mount(MembershipRequestActionModal, { props: { action: approveAction } });

      await wrapper.get("#membership-request-action-dues").setValue("");
      expectBlocked(wrapper, "Approve", "Give a reason for the dues change first.");

      await wrapper.get("#membership-request-action-dues-reason").setValue("In-kind agreement ended");
      await buttonByText(wrapper, "Approve")!.trigger("click");
      await new Promise((resolve) => setTimeout(resolve, 0));

      expect(sentBody(fetchMock).get("dues_usd")).toBe("20000");
    });

    it("refuses dues above the standard price before contacting the server", async () => {
      const wrapper = mount(MembershipRequestActionModal, { props: { action: approveAction } });

      await wrapper.get("#membership-request-action-dues").setValue("25000");
      await wrapper.get("#membership-request-action-dues-reason").setValue("Typo");

      expectBlocked(wrapper, "Approve", "The annual dues can't exceed the standard price of $20,000.");
      expectBlocked(wrapper, "Approve with custom email", "The annual dues can't exceed the standard price of $20,000.");
    });

    it("has no dues field for approvers who cannot set dues", () => {
      const { dues: _dues, ...withoutDues } = approveAction;
      const wrapper = mount(MembershipRequestActionModal, { props: { action: withoutDues } });

      expect(wrapper.find("#membership-request-action-dues").exists()).toBe(false);
    });
  });
});
