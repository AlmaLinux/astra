import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import { expectBroughtIntoView, watchScroll } from "../../shared/__tests__/confirmationSupport";
import InvitationsTable from "../components/InvitationsTable.vue";
import type { AccountInvitationRow, AccountInvitationsBootstrap } from "../types";

const bootstrap: AccountInvitationsBootstrap = {
  pendingApiUrl: "/api/v1/account/invitations/pending",
  acceptedApiUrl: "/api/v1/account/invitations/accepted",
  refreshApiUrl: "/api/v1/account/invitations/refresh",
  resendApiUrl: "/api/v1/account/invitations/__invitation_id__/resend",
  dismissApiUrl: "/api/v1/account/invitations/__invitation_id__/dismiss",
  bulkApiUrl: "/api/v1/account/invitations/bulk",
  mailProgressApiUrl: "/api/v1/mail-progress?kind=invitation_resend",
  pageSize: 50,
};

const row: AccountInvitationRow = {
  invitation_id: 10,
  email: "alice@example.com",
  full_name: "Alice",
  note: "",
  invited_by_username: "bob",
  invited_at: "2026-04-20T10:00:00",
  send_count: 1,
  last_sent_at: "2026-04-20T10:00:00",
  status: "pending",
  organization_id: 33,
  organization_name: "Example Org",
};

const acceptedRow: AccountInvitationRow = {
  invitation_id: 20,
  email: "accepted@example.com",
  full_name: "Accepted User",
  note: "Accepted note",
  invited_by_username: "bob",
  invited_at: "2026-04-20T10:00:00",
  send_count: 1,
  last_sent_at: "2026-04-20T10:00:00",
  status: "accepted",
  organization_id: 44,
  organization_name: "Accepted Org",
  accepted_at: "2026-04-21T12:00:00",
  accepted_username: "accepteduser",
  freeipa_matched_usernames: ["accepteduser"],
};

describe("InvitationsTable", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("renders pending invitations with tbody-based loading/error states", async () => {
    const wrapper = mount(InvitationsTable, {
      props: {
        bootstrap,
        rows: [],
        count: 0,
        currentPage: 1,
        isLoading: true,
        error: null,
        scope: "pending",
        buildPageHref: (page: number) => `?page=${page}`,
      },
    });

    expect(wrapper.find("tbody td").text()).toContain("Loading waiting invitations...");

    await wrapper.setProps({ isLoading: false, error: "Failed to load invitations." });
    expect(wrapper.find("tbody td").text()).toContain("Failed to load invitations.");
    expect(wrapper.find(".alert.alert-danger").exists()).toBe(false);
  });

  it("uses inline errors instead of alert dialogs for bulk-action validation", async () => {
    const alertSpy = vi.spyOn(window, "alert").mockImplementation(() => undefined);

    const wrapper = mount(InvitationsTable, {
      props: {
        bootstrap,
        rows: [row],
        count: 1,
        currentPage: 1,
        isLoading: false,
        error: null,
        scope: "pending",
        buildPageHref: (page: number) => `?page=${page}`,
      },
    });

    await wrapper.find("form").trigger("submit");

    expect(alertSpy).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain("Please select an action and at least one invitation.");

    alertSpy.mockRestore();
  });

  it("submits the pending bulk action as JSON with scope and selected ids", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify({ ok: true }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(InvitationsTable, {
      props: {
        bootstrap,
        rows: [row],
        count: 1,
        currentPage: 1,
        isLoading: false,
        error: null,
        scope: "pending",
        buildPageHref: (page: number) => `?page=${page}`,
      },
    });

    await wrapper.get<HTMLInputElement>('tbody input[type="checkbox"][name="selected"][value="10"]').setValue(true);
    await wrapper.get('select[name="bulk_action"]').setValue("resend");
    await wrapper.get("form#bulk-invitations-pending-form").trigger("submit");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [requestUrl, requestInit] = fetchMock.mock.calls[0] ?? [];
    expect(requestUrl).toBe(bootstrap.bulkApiUrl);
    expect(requestInit).toMatchObject({
      method: "POST",
      credentials: "same-origin",
      headers: expect.objectContaining({
        "X-CSRFToken": "csrf-token",
        Accept: "application/json",
        "Content-Type": "application/json",
      }),
    });
    expect(JSON.parse(String(requestInit?.body))).toEqual({
      bulk_action: "resend",
      bulk_scope: "pending",
      selected: [10],
    });
  });

  it("confirms a resend with the green line, in view, however often it is pressed", async () => {
    const fetchMock = vi.fn(async (_url: string) => new Response(JSON.stringify({ ok: true, result: "queued" }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const scroll = watchScroll();

    const wrapper = mount(InvitationsTable, {
      attachTo: document.body,
      props: {
        bootstrap,
        rows: [row],
        count: 1,
        currentPage: 1,
        isLoading: false,
        error: null,
        scope: "pending",
        buildPageHref: (page: number) => `?page=${page}`,
      },
    });

    await wrapper.get('form.d-inline').trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/v1/account/invitations/10/resend");
    const line = wrapper.get(".alert-success").element;
    expect(line.textContent?.trim()).toBe("Invitation resent to alice@example.com");
    expectBroughtIntoView(line, scroll);
    expect(wrapper.emitted("bulk-success")).toHaveLength(1);

    await wrapper.get('form.d-inline').trigger("submit");
    await flushPromises();
    const again = wrapper.get(".alert-success").element;
    expectBroughtIntoView(again, scroll);
    expect(again).not.toBe(line);
    wrapper.unmount();
  });

  it("says a resend was skipped when the invitation turns out to be accepted", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: true, result: "accepted" }), { status: 200 })));

    const wrapper = mount(InvitationsTable, {
      props: {
        bootstrap,
        rows: [row],
        count: 1,
        currentPage: 1,
        isLoading: false,
        error: null,
        scope: "pending",
        buildPageHref: (page: number) => `?page=${page}`,
      },
    });

    await wrapper.get('form.d-inline').trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("alice@example.com already has an account; the invitation is now accepted.");
    expect(wrapper.text()).not.toContain("Invitation resent");
    // The row moved to the accepted table, so the page must reload.
    expect(wrapper.emitted("bulk-success")).toHaveLength(1);
  });

  function mountTable(rows: AccountInvitationRow[], scope: "pending" | "accepted" = "pending", attachTo?: Element) {
    return mount(InvitationsTable, {
      attachTo,
      props: {
        bootstrap,
        rows,
        count: rows.length,
        currentPage: 1,
        isLoading: false,
        error: null,
        scope,
        buildPageHref: (page: number) => `?page=${page}`,
      },
    });
  }

  async function confirmDismiss(wrapper: ReturnType<typeof mountTable>): Promise<void> {
    await wrapper.get('[data-test="confirm-dismiss"]').trigger("click");
    await flushPromises();
  }

  it("asks before dismissing one invitation, and posts nothing when cancelled", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mountTable([{ ...row, organization_id: undefined, organization_name: undefined }]);

    await wrapper.get('[data-test="dismiss-invitation"]').trigger("click");
    const modal = wrapper.get(".modal");
    expect(modal.text()).toContain("Dismiss the invitation for Alice?");
    expect(modal.text()).toContain("still work for registering and signing in");
    expect(modal.text()).not.toContain("claim");
    await modal.findAll("button").find((button) => button.text() === "Cancel")!.trigger("click");

    expect(wrapper.find(".modal").exists()).toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("dismisses one invitation once confirmed, and says whose", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify({ ok: true })));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mountTable([row], "pending", document.body);

    await wrapper.get('[data-test="dismiss-invitation"]').trigger("click");
    // Dismissing doesn't withdraw an organization's claim link.
    expect(wrapper.get(".modal").text()).toContain("The link to claim Example Org keeps working.");
    await confirmDismiss(wrapper);

    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/v1/account/invitations/10/dismiss");
    expect(fetchMock.mock.calls[0]?.[1]?.method).toBe("POST");
    expect(wrapper.find(".modal").exists()).toBe(false);
    // The pressed button goes with its row, so the line that says it takes the focus.
    expect(document.activeElement?.textContent?.trim()).toBe("Invitation for Alice dismissed.");
    expect(wrapper.emitted("bulk-success")).toHaveLength(1);
    wrapper.unmount();
  });

  it("says that an accepted invitation's link has already stopped counting", async () => {
    const wrapper = mountTable([acceptedRow], "accepted");

    await wrapper.get('[data-test="dismiss-invitation"]').trigger("click");

    expect(wrapper.get(".modal").text()).toContain("stopped counting when the invitation was accepted");
    expect(wrapper.get(".modal").text()).not.toContain("still work");
  });

  it("asks before a bulk dismissal, then dismisses only the selected rows of the shown tab", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify({ ok: true, dismissed: 2 })));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mountTable(
      [10, 11, 12].map((invitation_id) => ({ ...acceptedRow, invitation_id })),
      "accepted",
    );
    for (const id of [10, 12]) {
      await wrapper.get(`tbody input[type="checkbox"][value="${id}"]`).setValue(true);
    }
    await wrapper.get('select[name="bulk_action"]').setValue("dismiss");
    await wrapper.get("form#bulk-invitations-accepted-form").trigger("submit");

    expect(wrapper.get(".modal").text()).toContain("Dismiss 2 invitations?");
    expect(fetchMock).not.toHaveBeenCalled();
    await confirmDismiss(wrapper);

    expect(JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body))).toEqual({
      bulk_action: "dismiss",
      bulk_scope: "accepted",
      selected: [10, 12],
    });
    expect(wrapper.text()).toContain("2 invitations dismissed.");
  });

  it("keeps the dismissal's dialog open with the reason it was refused", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Permission denied." }), { status: 403 })));
    const wrapper = mountTable([row]);

    await wrapper.get('[data-test="dismiss-invitation"]').trigger("click");
    await confirmDismiss(wrapper);

    expect(wrapper.get(".modal").text()).toContain("Permission denied.");
    expect(wrapper.text()).not.toContain("dismissed.");
    expect(wrapper.emitted("bulk-success")).toBeUndefined();
  });

  it("shows when each invitation went out, and how often it was resent", () => {
    const wrapper = mountTable([
      { ...row, invitation_id: 1, send_count: 1 },
      { ...row, invitation_id: 2, send_count: 2 },
      { ...row, invitation_id: 3, send_count: 4 },
      { ...row, invitation_id: 4, send_count: 0, last_sent_at: null },
    ]);

    const sent = wrapper.findAll("tbody tr").map((tr) => tr.get("[data-sent]").text());

    expect(sent).toEqual(["Apr 20, 2026", "Apr 20, 2026, resent once", "Apr 20, 2026, resent 3 times", "Not sent"]);
    // On a phone the label stands before the date, and "Sent Not sent" reads as nonsense.
    expect(wrapper.findAll("[data-sent]").map((cell) => cell.attributes("data-stack-label"))).toEqual(["Sent", "Sent", "Sent", undefined]);
  });

  it.each([
    ["a resend", async (wrapper: ReturnType<typeof mountTable>) => {
      await wrapper.get('button[title="Resend invitation email"]').trigger("submit");
    }],
    ["a bulk action", async (wrapper: ReturnType<typeof mountTable>) => {
      await wrapper.get('tbody input[type="checkbox"][value="10"]').setValue(true);
      await wrapper.get('select[name="bulk_action"]').setValue("resend");
      await wrapper.get("form#bulk-invitations-pending-form").trigger("submit");
    }],
  ])("shows why %s was refused, without claiming success", async (_name, act) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Too many attempts." }), { status: 429 })));
    const wrapper = mountTable([row]);

    await act(wrapper);
    await flushPromises();

    expect(wrapper.text()).toContain("Too many attempts.");
    expect(wrapper.find(".alert-success").exists()).toBe(false);
    expect(wrapper.emitted("bulk-success")).toBeUndefined();
  });

  it("links every account that matches an accepted invitation, and the one that used it", () => {
    const wrapper = mountTable(
      [{ ...acceptedRow, accepted_username: "amy", freeipa_matched_usernames: ["amy", "amy2"] }],
      "accepted",
    );

    expect(wrapper.get("tbody td:nth-child(2)").text()).toContain("Account amy");
    expect(wrapper.get("tbody td:nth-child(2)").text()).toContain("Also matches amy2");
    expect(wrapper.findAll("tbody a[href^='/user/']").map((link) => link.attributes("href"))).toEqual([
      "/user/amy/",
      "/user/amy2/",
    ]);
  });

  it("closes the resend dialog and reports what was queued once its record expires", async () => {
    vi.useFakeTimers();
    const running = {
      state: "running" as const,
      total: 2, processed: 1, emailed: 1, skipped: 0, failures: 0,
      delivered: 0, pending_delivery: 0, delivery_failed: 0, message: "",
    };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => new Response(JSON.stringify(
      url === bootstrap.bulkApiUrl ? { ok: true, mail_progress: running } : { mail_progress: null },
    ))));
    const wrapper = mountTable([row]);
    await wrapper.get('tbody input[type="checkbox"][value="10"]').setValue(true);
    await wrapper.get('select[name="bulk_action"]').setValue("resend");
    await wrapper.get("form#bulk-invitations-pending-form").trigger("submit");
    await flushPromises();

    await vi.advanceTimersByTimeAsync(1000);
    await flushPromises();

    expect(wrapper.find(".modal").exists()).toBe(false);
    expect(wrapper.text()).toContain("Queued 1 invitation for resending");
    vi.useRealTimers();
  });

  it("shows an inline success message after a bulk action succeeds", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ok: true, dismissed: 1 }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(InvitationsTable, {
      props: {
        bootstrap,
        rows: [acceptedRow],
        count: 1,
        currentPage: 1,
        isLoading: false,
        error: null,
        scope: "accepted",
        buildPageHref: (page: number) => `?page=${page}`,
      },
    });

    await wrapper.get<HTMLInputElement>('tbody input[type="checkbox"][name="selected"][value="20"]').setValue(true);
    await wrapper.get('select[name="bulk_action"]').setValue("dismiss");
    await wrapper.get("form#bulk-invitations-accepted-form").trigger("submit");
    await confirmDismiss(wrapper);

    // One selected row is named, like a row's own button.
    expect(wrapper.text()).toContain("Invitation for Accepted User dismissed.");
  });

  it("follows the background run when resending invitations in bulk", async () => {
    const running = {
      state: "running" as const,
      total: 40, processed: 10, emailed: 10, skipped: 0, failures: 0,
      delivered: 0, pending_delivery: 0, delivery_failed: 0, message: "",
    };
    const fetchMock = vi.fn(async () => new Response(
      JSON.stringify({ ok: true, message: "Resending 40 invitation(s)", mail_progress: running }),
      { status: 200 },
    ));
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(InvitationsTable, {
      props: {
        bootstrap,
        rows: [row],
        count: 1,
        currentPage: 1,
        isLoading: false,
        error: null,
        scope: "pending",
        buildPageHref: (page: number) => `?page=${page}`,
      },
    });

    await wrapper.get<HTMLInputElement>('tbody input[type="checkbox"][name="selected"][value="10"]').setValue(true);
    await wrapper.get('select[name="bulk_action"]').setValue("resend");
    await wrapper.get("form#bulk-invitations-pending-form").trigger("submit");
    await new Promise((resolve) => { setTimeout(resolve, 20); });
    await flushPromises();

    expect(fetchMock).toHaveBeenCalled();
    expect(wrapper.get(".modal-title").text()).toBe("Resending invitations...");
    expect(wrapper.get("[data-mail-progress-counts]").text()).toContain("10 of 40");
  });

  it("reports the invitations a bulk resend failed to queue", async () => {
    const done = {
      state: "done" as const,
      total: 40, processed: 40, emailed: 37, skipped: 0, failures: 3,
      delivered: 30, pending_delivery: 4, delivery_failed: 3, message: "",
    };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(
      JSON.stringify({ ok: true, message: "Resending 40 invitation(s)", mail_progress: done }),
      { status: 200 },
    )));

    const wrapper = mount(InvitationsTable, {
      props: {
        bootstrap,
        rows: [row],
        count: 1,
        currentPage: 1,
        isLoading: false,
        error: null,
        scope: "pending",
        buildPageHref: (page: number) => `?page=${page}`,
      },
    });

    await wrapper.get<HTMLInputElement>('tbody input[type="checkbox"][name="selected"][value="10"]').setValue(true);
    await wrapper.get('select[name="bulk_action"]').setValue("resend");
    await wrapper.get("form#bulk-invitations-pending-form").trigger("submit");
    await flushPromises();
    await wrapper.get("[data-mail-progress-continue]").trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("Queued 37 invitations for resending (30 delivered · 4 waiting for delivery)");
    expect(wrapper.text()).toContain("Failed to queue 3 emails.");
    expect(wrapper.text()).toContain("3 queued emails could not be delivered and will not be retried.");
  });
});
