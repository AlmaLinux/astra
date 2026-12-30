import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import MembershipManageModal from "../MembershipManageModal.vue";

const baseProps = {
  modalId: "manage-gold",
  membershipType: { name: "Gold Sponsor Member", annual_dues_usd: 20000 },
  targetName: "Acme Org",
  targetNoun: "organization name",
  expiresAt: "2026-11-18T23:59:59Z",
  expiresLabel: "Nov 18, 2026",
  updateUrl: "/api/v1/membership/7/update",
  terminateUrl: "/api/v1/membership/7/terminate",
};

function mountModal(props: Partial<typeof baseProps> & { duesUsd?: number | null } = {}) {
  return mount(MembershipManageModal, { props: { ...baseProps, duesUsd: null, ...props } });
}

function saveForm(wrapper: ReturnType<typeof mountModal>) {
  return wrapper.get('[data-manage-form="update"]');
}

function saveButton(wrapper: ReturnType<typeof mountModal>) {
  const button = saveForm(wrapper).get("button[type=submit]");
  return { button, title: () => button.element.parentElement?.getAttribute("title") };
}

function stubFetch(status: number, payload: unknown) {
  const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(payload), { status }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function postedBody(fetchMock: ReturnType<typeof stubFetch>): FormData {
  const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
  return init.body as FormData;
}

async function openTermination(wrapper: ReturnType<typeof mountModal>) {
  await wrapper.get('[data-terminate-action="open"]').trigger("click");
  return wrapper.get('[data-manage-form="terminate"]');
}

describe("MembershipManageModal", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("does not offer an expiration before today in UTC", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    // Already the next day in UTC.
    vi.setSystemTime(new Date("2026-05-02T00:30:00Z"));
    try {
      const wrapper = mountModal();

      expect(saveForm(wrapper).get('input[name="expires_on"]').attributes("min")).toBe("2026-05-02");
    } finally {
      vi.useRealTimers();
    }
  });

  it("edits the expiration and dues, each with its own reason, in one form with one save button", () => {
    const wrapper = mountModal({ duesUsd: 5000 });

    const form = saveForm(wrapper);
    expect(form.get<HTMLInputElement>('input[name="expires_on"]').element.value).toBe("2026-11-18");
    expect(form.get<HTMLInputElement>('input[name="dues_usd"]').element.value).toBe("5000");
    expect(form.findAll("textarea").map((textarea) => textarea.attributes("name"))).toEqual(["expiration_reason", "dues_reason"]);
    expect(form.find('input[name="csrfmiddlewaretoken"]').exists()).toBe(false);
    expect(form.find('input[name="next"]').exists()).toBe(false);
    expect(form.findAll("button[type=submit]").map((button) => button.text())).toEqual(["Save changes"]);
    expect(wrapper.text()).toContain("Manage membership: Gold Sponsor Member for Acme Org");
    expect(wrapper.text()).toContain("Current expiration: Nov 18, 2026");
  });

  it("leaves the dues field empty for a sponsor paying the standard price", () => {
    for (const duesUsd of [null, 20000]) {
      const wrapper = mountModal({ duesUsd });
      expect(wrapper.get<HTMLInputElement>('input[name="dues_usd"]').element.value).toBe("");
    }
  });

  it("only shows the dues field for paid tiers that can have their dues changed", () => {
    const freeTier = mountModal({ membershipType: { name: "Community", annual_dues_usd: 0 }, duesUsd: 0 });
    expect(freeTier.find('input[name="dues_usd"]').exists()).toBe(false);
    expect(freeTier.find('textarea[name="dues_reason"]').exists()).toBe(false);

    // Individual memberships have no dues to waive, so their pages pass no dues.
    const individual = mount(MembershipManageModal, {
      props: { ...baseProps, membershipType: { name: "Individual", annual_dues_usd: 0 } },
    });
    expect(individual.find('input[name="dues_usd"]').exists()).toBe(false);
  });

  it("keeps the save button disabled until something changes", async () => {
    const wrapper = mountModal();
    const save = saveButton(wrapper);

    expect(save.button.attributes("disabled")).toBeDefined();
    expect(save.title()).toBe("Change the expiration date or the dues first.");

    await saveForm(wrapper).get('input[name="expires_on"]').setValue("2027-01-31");
    expect(save.button.attributes("disabled")).toBeUndefined();
    expect(save.title()).toBe("Save the changes to this membership");

    await saveForm(wrapper).get('input[name="expires_on"]').setValue("2026-11-18");
    expect(save.button.attributes("disabled")).toBeDefined();
  });

  it("marks the required controls and posts nothing while one is empty", async () => {
    const fetchMock = stubFetch(200, { ok: true });
    const wrapper = mountModal({ duesUsd: 5000 });
    const form = saveForm(wrapper);

    const label = (text: string) => form.findAll("label").find((candidate) => candidate.text().startsWith(text));
    expect(label("Expiration date")?.text()).toContain("Required");
    expect(label("Reason for the expiration change")?.text()).not.toContain("Required");
    expect(label("Reason for the dues change")?.text()).not.toContain("Required");
    await form.get('input[name="dues_usd"]').setValue("1000");
    expect(label("Reason for the dues change")?.text()).toContain("Required");

    await form.get('input[name="expires_on"]').setValue("");
    await form.trigger("submit");
    await flushPromises();

    expect(fetchMock).not.toHaveBeenCalled();
    expect(form.get('input[name="expires_on"]').classes()).toContain("is-invalid");
    expect(form.get('textarea[name="expiration_reason"]').classes()).not.toContain("is-invalid");
  });

  it("treats typing the standard price as no dues change", async () => {
    const wrapper = mountModal();

    await saveForm(wrapper).get('input[name="dues_usd"]').setValue("20000");

    expect(saveButton(wrapper).title()).toBe("Change the expiration date or the dues first.");
  });

  it("needs a reason for a dues change, but not for an expiration change", async () => {
    const wrapper = mountModal();
    const form = saveForm(wrapper);
    const save = saveButton(wrapper);

    await form.get('input[name="expires_on"]').setValue("2027-01-31");
    expect(form.get("textarea[name=expiration_reason]").attributes("required")).toBeUndefined();
    expect(save.button.attributes("disabled")).toBeUndefined();

    await form.get('input[name="dues_usd"]').setValue("5000");
    expect(form.get("textarea[name=dues_reason]").attributes("required")).toBeDefined();
    expect(save.title()).toBe("Enter a reason for the dues change first.");

    // The expiration change's reason doesn't explain the dues change.
    await form.get("textarea[name=expiration_reason]").setValue("Paid late");
    expect(save.button.attributes("disabled")).toBeDefined();

    await form.get("textarea[name=dues_reason]").setValue("   ");
    expect(save.button.attributes("disabled")).toBeDefined();

    await form.get("textarea[name=dues_reason]").setValue("Hosts our CI runners");
    expect(save.button.attributes("disabled")).toBeUndefined();
    // Typing the reason re-renders the form; the values entered must survive it.
    expect(form.get<HTMLInputElement>('input[name="dues_usd"]').element.value).toBe("5000");
    expect(form.get<HTMLInputElement>('input[name="expires_on"]').element.value).toBe("2027-01-31");
  });

  it("keeps the save button disabled while the dues exceed the standard price", async () => {
    const wrapper = mountModal();
    const form = saveForm(wrapper);

    await form.get('input[name="dues_usd"]').setValue("25000");
    await form.get("textarea[name=dues_reason]").setValue("Typo");

    expect(saveButton(wrapper).button.attributes("disabled")).toBeDefined();
    expect(saveButton(wrapper).title()).toBe("The annual dues can't exceed the standard price of $20,000.");
  });

  it("saves through the API and reports a sponsorship update", async () => {
    const fetchMock = stubFetch(200, { ok: true, changed: true });
    const wrapper = mountModal();
    const form = saveForm(wrapper);

    await form.get('input[name="expires_on"]').setValue("2027-01-31");
    await form.get("textarea[name=expiration_reason]").setValue("Paid late");
    await form.get('input[name="dues_usd"]').setValue("5000");
    await form.get("textarea[name=dues_reason]").setValue("In-kind");
    await form.trigger("submit");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe(baseProps.updateUrl);
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect((init.headers as Record<string, string>)["X-CSRFToken"]).toBe("csrf-token");
    const body = postedBody(fetchMock);
    expect(Object.fromEntries(body.entries())).toEqual({
      expires_on: "2027-01-31",
      expiration_reason: "Paid late",
      dues_usd: "5000",
      dues_reason: "In-kind",
    });
    expect(wrapper.emitted("done")).toEqual([["Sponsorship updated."]]);
  });

  it("reports an individual membership update, or that nothing changed", async () => {
    for (const [changed, message] of [[true, "Membership updated."], [false, "No changes to save."]] as const) {
      const fetchMock = stubFetch(200, { ok: true, changed });
      const wrapper = mount(MembershipManageModal, {
        props: { ...baseProps, membershipType: { name: "Individual", annual_dues_usd: 0 }, targetName: "alice", targetNoun: "username" },
      });

      await saveForm(wrapper).get('input[name="expires_on"]').setValue("2027-01-31");
      await saveForm(wrapper).trigger("submit");
      await flushPromises();

      expect(Object.keys(Object.fromEntries(postedBody(fetchMock).entries()))).toEqual(["expires_on", "expiration_reason"]);
      expect(wrapper.emitted("done")).toEqual([[message]]);
    }
  });

  it("shows the API's field and general errors and stays open", async () => {
    stubFetch(400, { ok: false, errors: { expires_on: ["Expiration date must be today or later."] } });
    const wrapper = mountModal();

    await saveForm(wrapper).get('input[name="expires_on"]').setValue("2027-01-31");
    await saveForm(wrapper).trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("Expiration date must be today or later.");
    expect(wrapper.emitted("done")).toBeUndefined();

    stubFetch(404, { ok: false, error: "That membership has changed or expired since the page was loaded." });
    await saveForm(wrapper).trigger("submit");
    await flushPromises();

    expect(wrapper.get('[role="alert"]').text()).toBe("That membership has changed or expired since the page was loaded.");
    expect(wrapper.text()).not.toContain("Expiration date must be today or later.");
  });

  it("terminates through the API once the target's name is typed", async () => {
    const fetchMock = stubFetch(200, { ok: true });
    const wrapper = mountModal();
    expect(wrapper.find('[data-manage-form="terminate"]').exists()).toBe(false);

    const form = await openTermination(wrapper);
    const terminate = form.get("button[type=submit]");
    expect(terminate.attributes("disabled")).toBeDefined();
    expect(terminate.element.parentElement?.getAttribute("title")).toBe("Type the organization name to confirm first.");

    await form.get('input[name="confirm"]').setValue("acme org");
    expect(terminate.attributes("disabled")).toBeDefined();
    expect(terminate.element.parentElement?.getAttribute("title")).toBe("Give a reason first.");
    await form.get('textarea[name="reason"]').setValue("The mirror has been offline since October.");
    expect(terminate.attributes("disabled")).toBeUndefined();
    expect(terminate.element.parentElement?.getAttribute("title")).toBe("End this membership now");

    await form.trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe(baseProps.terminateUrl);
    expect(Object.fromEntries(postedBody(fetchMock).entries())).toEqual({
      confirm: "acme org",
      reason: "The mirror has been offline since October.",
    });
    expect(wrapper.emitted("done")).toEqual([["Sponsorship terminated."]]);
  });

  it("says what ending does, when, and that no email goes out", async () => {
    const wrapper = mountModal();
    const form = await openTermination(wrapper);

    expect(wrapper.text()).toContain(
      "Acme Org loses the Gold Sponsor Member membership today instead of on Nov 18, 2026. This can't be undone.",
    );
    expect(wrapper.get(".alert-info").text()).toBe("Astra doesn't email Acme Org about this. Let them know yourself.");
    expect(form.text()).toContain("Recorded as a committee note.");
    expect(form.text()).toContain("Type the organization name to confirm");
    expect(form.get("button[type=submit]").text()).toBe("End membership");
  });

  it("says a wrong name does not match once the field is left, and follows the typing after that", async () => {
    const wrapper = mountModal();
    const form = await openTermination(wrapper);
    const input = form.get('input[name="confirm"]');

    await input.setValue("Acme Or");
    expect(input.classes()).not.toContain("is-invalid");
    await input.trigger("focusout");
    expect(input.classes()).toContain("is-invalid");
    expect(input.element.parentElement!.querySelector(".invalid-feedback")!.textContent).toContain("Does not match");

    await input.setValue("acme org");
    expect(input.classes()).not.toContain("is-invalid");
    expect(input.classes()).not.toContain("is-valid");
    await input.setValue("acme");
    expect(input.classes()).toContain("is-invalid");
  });

  it("terminates nothing while the typed name is wrong", async () => {
    const fetchMock = stubFetch(200, { ok: true });
    const wrapper = mountModal();
    const form = await openTermination(wrapper);

    await form.get('input[name="confirm"]').setValue("Acme");
    await form.trigger("submit");
    await flushPromises();

    expect(fetchMock).not.toHaveBeenCalled();
    expect(form.get('input[name="confirm"]').classes()).toContain("is-invalid");
  });

  it("names an individual membership in the termination message", async () => {
    stubFetch(200, { ok: true });
    const wrapper = mount(MembershipManageModal, {
      props: { ...baseProps, membershipType: { name: "Individual", annual_dues_usd: 0 }, targetName: "alice", targetNoun: "username" },
    });
    const form = await openTermination(wrapper);

    await form.get('input[name="confirm"]').setValue("alice");
    await form.get('textarea[name="reason"]').setValue("Asked to leave.");
    await form.trigger("submit");
    await flushPromises();

    expect(wrapper.emitted("done")).toEqual([["Membership terminated."]]);
  });

  it("posts once when the form is submitted again before the answer, and closes on Cancel", async () => {
    const fetchMock = vi.fn(() => new Promise<Response>(() => {}));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mountModal();

    await saveForm(wrapper).get('input[name="expires_on"]').setValue("2027-01-31");
    await saveForm(wrapper).trigger("submit");
    await saveForm(wrapper).trigger("submit");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    await saveForm(wrapper).get('button[title="Close dialog without saving"]').trigger("click");
    expect(wrapper.emitted("close")).toHaveLength(1);
  });

  it("collapses the termination section on cancel and shows a failed termination", async () => {
    const wrapper = mountModal();

    let form = await openTermination(wrapper);
    await form.get('input[name="confirm"]').setValue("acme org");
    await form.get('[data-terminate-action="cancel"]').trigger("click");
    expect(wrapper.find('[data-manage-form="terminate"]').exists()).toBe(false);

    form = await openTermination(wrapper);
    expect(form.get<HTMLInputElement>('input[name="confirm"]').element.value).toBe("");

    stubFetch(500, { ok: false, error: "Failed to remove the FreeIPA group access, so the membership was not terminated." });
    await form.get('input[name="confirm"]').setValue("Acme Org");
    await form.get('textarea[name="reason"]').setValue("Unpaid.");
    await form.trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("Failed to remove the FreeIPA group access, so the membership was not terminated.");
    expect(wrapper.emitted("done")).toBeUndefined();
  });
});
