import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import MembershipRequestRowActions from "../components/MembershipRequestRowActions.vue";
import type { DOMWrapper, VueWrapper } from "@vue/test-utils";

import type { MembershipRequestActionIntent, MembershipRequestRow, MembershipRequestsBootstrap } from "../types";

const bootstrap: MembershipRequestsBootstrap = {
  clearFilterUrl: "/membership/requests/",
  pendingApiUrl: "/api/v1/membership/requests/pending",
  onHoldApiUrl: "/api/v1/membership/requests/on-hold",
  pendingPageSize: 25,
  onHoldPageSize: 10,
  bulkUrl: "/membership/requests/bulk/",
  approveTemplate: "/membership/requests/__request_id__/approve/",
  approveOnHoldTemplate: "/membership/requests/__request_id__/approve-on-hold/",
  rejectTemplate: "/membership/requests/__request_id__/reject/",
  sendMailUrl: "/email-tools/send-mail/",
  requestInfoTemplate: "/membership/requests/__request_id__/rfi/",
  ignoreTemplate: "/membership/requests/__request_id__/ignore/",
  noteAddTemplate: "/membership/requests/__request_id__/notes/add/",
  noteSummaryTemplate: "/api/v1/membership/notes/__request_id__/summary",
  noteDetailTemplate: "/api/v1/membership/notes/__request_id__",
  canSetDues: false,
};

function buildRow(status: "pending" | "on_hold"): MembershipRequestRow {
  return {
    request_id: 51,
    status,
    requested_at: "2026-04-21T12:00:00",
    on_hold_since: status === "on_hold" ? "2026-04-22T10:00:00" : null,
    target: {
      kind: "organization",
      name: "Acme Org",
      organization_id: 42,
      deleted: false,
    },
    requested_by: {
      show: true,
      username: "bob",
      full_name: "Bob Reviewer",
      deleted: false,
    },
    membership_type: {
      id: "sponsor",
      code: "sponsor",
      name: "Sponsor",
      category: "sponsorship",
    },
    is_renewal: false,
    dues: null,
    responses: [],
  };
}

describe("MembershipRequestRowActions", () => {
  function buttonByLabel(wrapper: VueWrapper, label: string): DOMWrapper<Element> {
    const button = wrapper.findAll("button").find((node) => node.text() === label);
    if (!button) {
      throw new Error(`Missing button: ${label}`);
    }
    return button;
  }

  it("offers Ignore in a menu named after its request, and returns focus to the menu after it", async () => {
    const wrapper = mount(MembershipRequestRowActions, {
      props: { row: buildRow("pending"), bootstrap },
      attachTo: document.body,
    });

    const toggle = wrapper.get('button[data-bs-toggle="dropdown"]');
    expect(toggle.attributes("aria-label")).toBe("More actions for request #51");
    expect(toggle.attributes("aria-expanded")).toBe("false");

    const ignore = wrapper.get(".dropdown-menu button.dropdown-item");
    expect(ignore.text()).toBe("Ignore");
    (ignore.element as HTMLElement).focus();
    await ignore.trigger("click");

    // The dialog returns focus to whatever had it; the menu's own item is hidden by then.
    expect(document.activeElement).toBe(toggle.element);
    wrapper.unmount();
  });

  it("emits Vue action payloads for pending-row actions", async () => {
    const wrapper = mount(MembershipRequestRowActions, {
      props: {
        row: buildRow("pending"),
        bootstrap,
      },
    });

    expect(wrapper.attributes("style")).toBeUndefined();

    const approve = buttonByLabel(wrapper, "Approve");
    const reject = buttonByLabel(wrapper, "Reject");
    const rfi = buttonByLabel(wrapper, "Ask for info");
    const ignore = buttonByLabel(wrapper, "Ignore");

    await approve.trigger("click");
    await reject.trigger("click");
    await rfi.trigger("click");
    await ignore.trigger("click");

    const events = wrapper.emitted("open-action") || [];
    expect(events).toHaveLength(4);
    expect(events[0]?.[0]).toMatchObject({
      actionKind: "approve",
      requestStatus: "pending",
      actionUrl: "/membership/requests/51/approve/",
      membershipType: "Sponsor",
      requestTarget: "Acme Org",
    });
    expect(events[1]?.[0]).toMatchObject({
      actionKind: "reject",
      requestStatus: "pending",
      actionUrl: "/membership/requests/51/reject/",
    });
    expect(events[2]?.[0]).toMatchObject({
      actionKind: "rfi",
      requestStatus: "pending",
      actionUrl: "/membership/requests/51/rfi/",
    });
    expect(events[3]?.[0]).toMatchObject({
      actionKind: "ignore",
      requestStatus: "pending",
      actionUrl: "/membership/requests/51/ignore/",
    });
    expect(events[0]?.[0]).toMatchObject({ sendMailUrl: "/email-tools/send-mail/" });
    expect(events[1]?.[0]).toMatchObject({ sendMailUrl: "/email-tools/send-mail/" });
    expect(events[2]?.[0]).toMatchObject({ sendMailUrl: "/email-tools/send-mail/" });
    expect(events[3]?.[0]).not.toHaveProperty("sendMailUrl");

    expect(approve.attributes("title")).toBe("Approve this request");
    expect(approve.attributes("aria-label")).toBe("Approve request #51");
    expect(reject.attributes("title")).toBe("Reject this request");
    expect(reject.attributes("aria-label")).toBe("Reject request #51");
    expect(rfi.attributes("title")).toBe("Request information and put on hold");
    expect(rfi.attributes("aria-label")).toBe("Ask for info on request #51");
    expect(ignore.attributes("title")).toBe("Ignore this request");

    // The dialogs are Vue's: no button opens a Bootstrap modal.
    for (const button of wrapper.findAll("button")) {
      expect(button.attributes("data-bs-target")).toBeUndefined();
    }
  });

  it("emits on-hold approve action payload", async () => {
    const wrapper = mount(MembershipRequestRowActions, {
      props: {
        row: buildRow("on_hold"),
        bootstrap,
      },
    });

    const approve = wrapper.get("button.btn-success");
    await approve.trigger("click");

    const events = wrapper.emitted("open-action") || [];
    expect(events).toHaveLength(1);
    expect(events[0]?.[0]).toMatchObject({
      actionKind: "approve_on_hold",
      requestStatus: "on_hold",
      actionUrl: "/membership/requests/51/approve-on-hold/",
      membershipType: "Sponsor",
      requestTarget: "Acme Org",
    });

    expect(approve.attributes("title")).toBe("Approve this on-hold request with committee override");
    expect(approve.attributes("aria-label")).toBe("Approve request #51");
  });

  it("hands the dues to the approve dialog only for members who may set them", async () => {
    const dues = { default_usd: 20000, current_usd: 0 };
    for (const canSetDues of [true, false]) {
      const wrapper = mount(MembershipRequestRowActions, {
        props: { row: { ...buildRow("pending"), dues }, bootstrap: { ...bootstrap, canSetDues } },
      });

      await buttonByLabel(wrapper, "Approve").trigger("click");

      const intent = wrapper.emitted("open-action")?.[0]?.[0] as MembershipRequestActionIntent;
      expect(intent.dues).toEqual(canSetDues ? dues : undefined);
    }
  });
});
