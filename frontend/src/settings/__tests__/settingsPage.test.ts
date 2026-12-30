import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, onTestFinished, vi } from "vitest";

import { expectBroughtIntoView, watchScroll } from "../../shared/__tests__/confirmationSupport";
import SettingsPage from "../SettingsPage.vue";
import SettingsTabs from "../SettingsTabs.vue";
import type { SettingsBootstrap, SettingsField, SettingsForm, SettingsPayload } from "../types";

function field(name: string, widget: SettingsField["widget"], extra: Partial<SettingsField> = {}): SettingsField {
  return { name, id: `id_${name}`, widget, value: "", required: false, disabled: false, errors: [], attrs: { class: "form-control" }, ...extra };
}

function form(fields: SettingsField[] = []): SettingsForm {
  return { isBound: false, nonFieldErrors: [], fields };
}

function socialsWith(...fields: SettingsField[]): SettingsPayload["socials"] {
  return { form: form(fields), chatDefaults: { mattermostServer: "chat.almalinux.org", mattermostTeam: "almalinux", ircServer: "irc.libera.chat", matrixServer: "matrix.org" } };
}

function buildPayload(): SettingsPayload {
  return {
    activeTab: "emails",
    tabs: ["profile", "emails", "socials", "keys", "security", "privacy", "membership"],
    profile: { form: form([field("givenname", "text", { value: "Alice" })]), avatarUrl: "https://example.com/avatar.png", avatarProvider: "libravatar", avatarIsPrivate: false, highlight: "", username: "alice", fullName: "Alice User" },
    socials: socialsWith(),
    emails: { form: form([field("mail", "email", { value: "alice@example.org", required: true }), field("fasRHBZEmail", "email")]), emailIsBlacklisted: true, pending: [] },
    keys: { form: form() },
    security: { usingOtp: false, password: { form: form([field("current_password", "password"), field("new_password", "password"), field("confirm_new_password", "password")]) }, otpAdd: { form: form([field("description", "text", { id: "id_add-description" }), field("password", "password", { id: "id_add-password" })]) }, otpConfirm: { form: form([field("code", "text", { id: "id_confirm-code" })]) }, otpTokenAction: { form: form([field("password", "password", { id: "id_password" }), field("otp", "text", { id: "id_otp" })]) }, otpTokens: [] },
    privacy: { form: form([field("fasIsPrivate", "checkbox", { attrs: { class: "form-check-input" }, checked: false })]), accountDeletionForm: null, activeDeletionRequest: null, privacyWarnings: [], reasonRetentionDays: 30 },
    membership: { reasonRetentionDays: 30, activeMemberships: [], history: [] },
  };
}

// The detail API's raw (snake_case) payload, returned when the page refetches after a successful submit.
const detailApiPayload = {
  active_tab: "profile",
  tabs: ["profile", "emails", "socials", "keys", "security", "privacy", "membership"],
  profile: { form: apiForm() },
  socials: {
    form: apiForm(),
    chat_defaults: { mattermost_server: "chat.almalinux.org", mattermost_team: "almalinux", irc_server: "irc.libera.chat", matrix_server: "matrix.org" },
  },
  emails: { form: apiForm(), email_is_blacklisted: false, pending: [] as Array<{ attr: string; address: string }> },
  keys: { form: { is_bound: false, non_field_errors: [], fields: [] } },
  security: {
    using_otp: true,
    password: { form: { is_bound: false, non_field_errors: [], fields: [] } },
    otp_add: { form: { is_bound: false, non_field_errors: [], fields: [] } },
    otp_confirm: { form: { is_bound: false, non_field_errors: [], fields: [] } },
    otp_token_action: { form: { is_bound: false, non_field_errors: [], fields: [] } },
    otp_tokens: [
      { description: "Phone", unique_id: "token-9", disabled: false },
      { description: "Key", unique_id: "token-10", disabled: false },
    ],
  },
  privacy: { form: { is_bound: false, non_field_errors: [], fields: [] }, active_deletion_request: { status: "pending_review" }, privacy_warnings: [], reason_retention_days: 30 },
  membership: { reason_retention_days: 30, active_memberships: [], history: [] },
};

const bootstrap: SettingsBootstrap = {
  apiUrl: "/api/v1/settings/detail",
  routeConfig: {
    profileUrl: "/settings/?tab=profile",
    emailsUrl: "/settings/?tab=emails",
    socialsUrl: "/settings/?tab=socials",
    keysUrl: "/settings/?tab=keys",
    securityUrl: "/settings/?tab=security",
    privacyUrl: "/settings/?tab=privacy",
    membershipUrl: "/settings/?tab=membership",
    agreementsUrl: "/settings/?tab=agreements",
    userProfileUrl: "/users/alice/profile/",
    agreementDetailUrlTemplate: "/settings/?tab=agreements&agreement=__agreement_cn__",
    profileSubmitUrl: "/api/v1/settings/profile",
    emailsSubmitUrl: "/api/v1/settings/emails",
    socialsSubmitUrl: "/api/v1/settings/socials",
    keysSubmitUrl: "/api/v1/settings/keys",
    passwordSubmitUrl: "/api/v1/settings/password",
    privacySubmitUrl: "/api/v1/settings/privacy",
    agreementSignUrl: "/api/v1/settings/agreements/sign",
    otpAddUrl: "/api/v1/settings/otp/add",
    otpConfirmUrl: "/api/v1/settings/otp/confirm",
    otpEnableUrl: "/api/v1/settings/otp/enable",
    otpDisableUrl: "/api/v1/settings/otp/disable",
    otpDeleteUrl: "/api/v1/settings/otp/delete",
    otpRenameUrl: "/api/v1/settings/otp/rename",
    avatarUploadUrl: "/api/v1/settings/avatar/upload",
    avatarDeleteUrl: "/api/v1/settings/avatar/delete",
    accountDeletionSubmitUrl: "/api/v1/settings/account-deletion/request",
    accountDeletionCancelUrl: "/api/v1/settings/account-deletion/cancel",
    membershipTerminateUrlTemplate: "/api/v1/settings/membership/__membership_type_code__/terminate",
  },
};

function mountWith(overrides: Partial<SettingsPayload>) {
  return mount(SettingsTabs, {
    props: { bootstrap, payload: { ...buildPayload(), ...overrides } },
    attachTo: document.body,
  });
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function apiField(name: string, widget: SettingsField["widget"], value: string) {
  return { name, id: `id_${name}`, widget, value, required: false, disabled: false, errors: [], attrs: {} };
}

function apiForm(...fields: Array<ReturnType<typeof apiField>>) {
  return { is_bound: false, non_field_errors: [], fields };
}

/** Answer POSTs with the given responses in order, and any GET with `detail`, which a test may change. */
function stubFetch(...postResponses: Array<[unknown, number?]>) {
  const detail = structuredClone(detailApiPayload);
  const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      const [body, status] = postResponses.shift() ?? [{ ok: true }];
      return jsonResponse(body, status);
    }
    return jsonResponse(detail);
  });
  vi.stubGlobal("fetch", fetchMock);
  return Object.assign(fetchMock, { detail });
}

function postedBody(fetchMock: ReturnType<typeof stubFetch>, index = 0): FormData {
  return fetchMock.mock.calls[index][1]?.body as FormData;
}

describe("SettingsPage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
    window.history.replaceState({}, "", "/");
  });

  it("shows a loading state, then the tabs loaded from the detail API for the page's own query string", async () => {
    window.history.replaceState({}, "", "/settings/?tab=security&highlight=country_code");
    const fetchMock = stubFetch();
    const wrapper = mount(SettingsPage, { props: { bootstrap }, attachTo: document.body });

    expect(wrapper.text()).toContain("Loading settings...");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledWith("/api/v1/settings/detail?tab=security&highlight=country_code", expect.anything());
    expect(wrapper.text()).not.toContain("Loading settings...");
    expect(wrapper.get('[data-settings-tab="profile"]').classes()).toContain("active");
    expect(wrapper.text()).toContain("Phone");
  });

  it("shows the detail API's error when the settings cannot be loaded", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({ ok: false, error: "Agreement not found." }, 404)));
    const wrapper = mount(SettingsPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Agreement not found.");
    expect(wrapper.find("[data-settings-page]").exists()).toBe(false);
  });

  it("points the URL at the profile tab when the requested agreements tab is unavailable", async () => {
    window.history.replaceState({}, "", "/settings/?tab=agreements&agreement=cla");
    stubFetch();
    mount(SettingsPage, { props: { bootstrap } });
    await flushPromises();

    expect(`${window.location.pathname}${window.location.search}`).toBe("/settings/?tab=profile");
  });
});

describe("SettingsTabs", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
    window.history.replaceState({}, "", "/");
  });

  it("renders the section list and existing emails warning from the thin-shell payload", () => {
    const wrapper = mountWith({});

    expect(wrapper.text()).toContain("Email delivery problem");
    expect(wrapper.find('[data-settings-tab="emails"]').exists()).toBe(true);
    expect(wrapper.find("form[action]").exists()).toBe(false);
  });

  it("saves the profile through the API, refetches the current tab and reports what FreeIPA refused", async () => {
    const fetchMock = stubFetch([{ ok: true, changed: true, skipped_fields: ["fasPronoun"] }]);
    const wrapper = mountWith({ activeTab: "profile" });

    await wrapper.get('[data-settings-tab-pane="profile"] form').trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/profile");
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ method: "POST", headers: { "X-CSRFToken": "csrf-token" } });
    expect(postedBody(fetchMock).get("givenname")).toBe("Alice");
    expect(fetchMock.mock.calls[1][0]).toMatch(/^\/api\/v1\/settings\/detail\?.*tab=profile/);
    expect(wrapper.text()).toContain("Profile saved.");
    expect(wrapper.text()).toContain("Saved, but 'Pronouns' can't be changed here.");
  });

  it("saves the socials through their own endpoint and reports what FreeIPA refused", async () => {
    const fetchMock = stubFetch([{ ok: true, changed: true, skipped_fields: ["fasGitHubUsername"] }]);
    const wrapper = mountWith({ activeTab: "socials", socials: socialsWith(field("fasGitHubUsername", "text", { value: "alice" })) });

    await wrapper.get('[data-settings-tab-pane="socials"] form').trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/socials");
    expect(postedBody(fetchMock).get("fasGitHubUsername")).toBe("alice");
    expect(fetchMock.mock.calls[1][0]).toMatch(/^\/api\/v1\/settings\/detail\?.*tab=socials/);
    const socials = wrapper.get('[data-settings-tab-pane="socials"]');
    expect(socials.text()).toContain("Socials saved.");
    expect(socials.text()).toContain("Saved, but 'GitHub username' can't be changed here.");
  });

  it("edits the list fields as rows and posts them one entry per line", async () => {
    const fetchMock = stubFetch([{ ok: true, changed: true, skipped_fields: [] }]);
    const wrapper = mountWith({
      activeTab: "socials",
      socials: socialsWith(
        field("fasWebsiteUrl", "textarea", { value: "https://a.example, https://b.example" }),
        field("fasRssUrl", "textarea"),
        field("fasIRCNick", "textarea", { value: "mattermost://alice\nirc://alice" }),
      ),
    });
    const socials = wrapper.get('[data-settings-tab-pane="socials"]');

    expect(socials.findAll<HTMLInputElement>('input[aria-label="Website or blog"]').map((input) => input.element.value)).toEqual([
      "https://a.example",
      "https://b.example",
    ]);
    const nicknames = socials.findAll<HTMLInputElement>('input[aria-label="Chat nicknames"]');
    expect(nicknames[0].attributes("id")).toBe("id_fasIRCNick");
    expect(nicknames.map((input) => input.element.value)).toEqual(["@alice", "alice"]);

    await nicknames[1].setValue("alice:irc.oftc.net");
    await socials.get("form").trigger("submit");
    await flushPromises();

    const body = postedBody(fetchMock);
    expect(String(body.get("fasWebsiteUrl")).replaceAll("\r", "")).toBe("https://a.example\nhttps://b.example");
    expect(body.get("fasRssUrl")).toBe("");
    expect(String(body.get("fasIRCNick")).replaceAll("\r", "")).toBe("mattermost://alice\nirc://irc.oftc.net/alice");
  });

  /** Saves the profile form with `?return=<target>` and gives back what the page handed to `location.assign`. */
  async function saveProfileWithReturn(target: string): Promise<ReturnType<typeof vi.fn>> {
    window.history.replaceState({}, "", `/settings/?tab=profile&highlight=country_code&return=${target}`);
    const assign = vi.fn();
    const originalLocation = window.location;
    Object.defineProperty(window, "location", { configurable: true, value: { ...originalLocation, search: originalLocation.search, origin: originalLocation.origin, assign } });
    stubFetch([{ ok: true, changed: true, skipped_fields: [] }]);
    const wrapper = mountWith({ activeTab: "profile" });

    await wrapper.get('[data-settings-tab-pane="profile"] form').trigger("submit");
    await flushPromises();
    Object.defineProperty(window, "location", { configurable: true, value: originalLocation });
    return assign;
  }

  it("follows a same-site ?return= target after a profile change", async () => {
    const assign = await saveProfileWithReturn("/membership/request/%3Fa=1%23top");

    expect(assign).toHaveBeenCalledTimes(1);
    const destination = new URL(assign.mock.calls[0][0], window.location.origin);
    expect(destination.origin).toBe(window.location.origin);
    expect(`${destination.pathname}${destination.search}${destination.hash}`).toBe("/membership/request/?a=1#top");
  });

  it("goes back to the person's profile for ?return=profile", async () => {
    const assign = await saveProfileWithReturn("profile");

    expect(assign).toHaveBeenCalledWith("/users/alice/profile/");
  });

  it.each(["/.//evil.example/x", "/..//evil.example/x", "/%2e//evil.example/x", "/%5Cevil.example/x"])(
    "never leaves the site for the ?return= target %s",
    async (target) => {
      const assign = await saveProfileWithReturn(target);

      // Whatever is followed must still be on this site once the browser resolves it.
      for (const [destination] of assign.mock.calls) {
        expect(new URL(destination, window.location.origin).origin).toBe(window.location.origin);
      }
    },
  );

  it("shows API field errors on the emails form without refetching", async () => {
    const fetchMock = stubFetch([{ ok: false, errors: { mail: ["Enter a valid email address."] } }, 400]);
    const wrapper = mountWith({});

    await wrapper.get('[data-settings-tab-pane="emails"] form').trigger("submit");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/emails");
    expect(wrapper.find("#id_mail.is-invalid").exists()).toBe(true);
    expect(wrapper.text()).toContain("Enter a valid email address.");
  });

  it("does not post a form the browser's constraint checks reject", async () => {
    const fetchMock = stubFetch();
    const wrapper = mountWith({});

    await wrapper.get("#id_mail").setValue("not-an-email");
    const emailsForm = wrapper.get('[data-settings-tab-pane="emails"] form');
    await emailsForm.trigger("submit");
    await flushPromises();

    expect(fetchMock).not.toHaveBeenCalled();
    expect(wrapper.get("#id_mail").classes()).toContain("is-invalid");
    expect(wrapper.get("#id_fasRHBZEmail").classes()).not.toContain("is-invalid");
  });

  it("marks a field again when its new value is refused too", async () => {
    const refusal: [unknown, number] = [{ ok: false, errors: { mail: ["Enter a valid email address."] } }, 400];
    stubFetch(refusal, refusal);
    const wrapper = mountWith({});
    const emailsForm = wrapper.get('[data-settings-tab-pane="emails"] form');
    await emailsForm.trigger("submit");
    await flushPromises();

    await wrapper.get("#id_mail").setValue("other@example.test");
    expect(wrapper.get("#id_mail").classes()).not.toContain("is-invalid");
    await emailsForm.trigger("submit");
    await flushPromises();

    expect(wrapper.get("#id_mail").classes()).toContain("is-invalid");
  });

  it("reports a pending email validation after saving the emails tab", async () => {
    stubFetch([{ ok: true, changed: false, skipped_fields: [], validation_sent: true }]);
    const wrapper = mountWith({});

    await wrapper.get('[data-settings-tab-pane="emails"] form').trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("We sent you an email to validate your new email address. Please check your inbox.");
  });

  it("shows a request-level API error inside the form that was submitted", async () => {
    stubFetch([{ ok: false, error: "Incorrect current password or OTP." }, 400]);
    const wrapper = mountWith({ activeTab: "security" });

    await wrapper.get('[data-settings-tab-pane="security"] form').trigger("submit");
    await flushPromises();

    expect(wrapper.get('[data-settings-tab-pane="security"] form .alert-danger').text()).toContain("Incorrect current password or OTP.");
  });

  it("changes the password and confirms it", async () => {
    const fetchMock = stubFetch([{ ok: true }]);
    const wrapper = mountWith({ activeTab: "security" });

    await wrapper.get('[data-settings-tab-pane="security"] form').trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/password");
    expect(wrapper.text()).toContain("Password changed.");
  });

  it("adds an OTP token in two steps: the add API returns the secret and QR code, the confirm modal verifies it", async () => {
    const fetchMock = stubFetch(
      [{ ok: true, otp_uri: "otpauth://totp/Phone?secret=SECRET123", otp_qr_png_b64: "UVJEQVRB" }],
      [{ ok: true }],
    );
    const wrapper = mountWith({ activeTab: "security" });

    expect(wrapper.find("#add-token-modal").exists()).toBe(false);
    await wrapper.get('button[title="Add a new OTP token"]').trigger("click");
    const addModal = wrapper.get("#add-token-modal");
    expect(addModal.classes()).toContain("d-block");
    expect(addModal.get('input[name="add-description"]').element.parentElement?.querySelector(".form-text")?.textContent?.trim()).toBe("Optional: helps you identify this token.");
    expect(addModal.get('input[name="add-password"]').element.parentElement?.querySelector(".form-text")?.textContent?.trim()).toBe("Please reauthenticate so we know it is you.");

    await addModal.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/otp/add");
    expect(wrapper.find("#add-token-modal").exists()).toBe(false);
    const confirmModal = wrapper.get("#otp-modal");
    expect(confirmModal.get('img[alt="OTP QR code"]').attributes("src")).toBe("data:image/png;base64,UVJEQVRB");

    await confirmModal.get('input[name="confirm-code"]').setValue("123456");
    await confirmModal.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/settings/otp/confirm");
    const confirmBody = postedBody(fetchMock, 1);
    // The server holds the secret; the client must not be able to name one.
    expect(confirmBody.has("confirm-secret")).toBe(false);
    expect(confirmBody.has("confirm-description")).toBe(false);
    expect(confirmBody.get("confirm-code")).toBe("123456");
    expect(wrapper.find("#otp-modal").exists()).toBe(false);
    expect(wrapper.text()).toContain("The token has been created.");
    expect(wrapper.text()).toContain("Phone");
  });

  it("keeps the OTP confirm modal open with the code error when verification fails", async () => {
    stubFetch(
      [{ ok: true, otp_uri: "otpauth://totp/x", otp_qr_png_b64: "UVI=" }],
      [{ ok: false, errors: { code: ["That code is wrong or has expired. Enter the current one."] } }, 400],
      [{ ok: true, otp_uri: "otpauth://totp/y", otp_qr_png_b64: "UVk=" }],
    );
    const wrapper = mountWith({ activeTab: "security" });

    await wrapper.get('button[title="Add a new OTP token"]').trigger("click");
    await wrapper.get("#add-token-modal form").trigger("submit");
    await flushPromises();
    await wrapper.get("#otp-modal form").trigger("submit");
    await flushPromises();

    expect(wrapper.find("#otp-modal").exists()).toBe(true);
    expect(wrapper.find("#id_confirm-code.is-invalid").exists()).toBe(true);
    expect(wrapper.get("#otp-modal").text()).toContain("That code is wrong or has expired. Enter the current one.");

    // Another enrollment starts clean.
    await wrapper.get('#otp-modal button[aria-label="Close"]').trigger("click");
    await wrapper.get('button[title="Add a new OTP token"]').trigger("click");
    await wrapper.get("#add-token-modal form").trigger("submit");
    await flushPromises();

    expect(wrapper.find("#id_confirm-code.is-invalid").exists()).toBe(false);
    expect(wrapper.get("#otp-modal").text()).not.toContain("That code is wrong");
  });

  it("renames, disables and deletes OTP tokens through their API endpoints", async () => {
    const fetchMock = stubFetch([{ ok: true }], [{ ok: true }], [{ ok: false, error: "Sorry, you cannot delete your last active token." }, 400]);
    const wrapper = mountWith({
      activeTab: "security",
      security: {
        ...buildPayload().security,
        usingOtp: true,
        otpTokens: [
          { description: "Laptop", uniqueId: "token-1", disabled: false },
          { description: "Phone", uniqueId: "token-2", disabled: false },
        ],
      },
    });

    await wrapper.get('button[title="Rename this token"]').trigger("click");
    await wrapper.get('.otp-rename-form input[name="description"]').setValue("Work laptop");
    await wrapper.get(".otp-rename-form").trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/otp/rename");
    expect(postedBody(fetchMock).get("token")).toBe("token-1");
    expect(postedBody(fetchMock).get("description")).toBe("Work laptop");
    expect(wrapper.text()).toContain("OTP token renamed.");

    // Disabling and deleting ask for the password again, in a modal that posts it with the token.
    await wrapper.get('button[title="Disable this token"]').trigger("click");
    expect(fetchMock.mock.calls.some(([url]) => url === "/api/v1/settings/otp/disable")).toBe(false);
    await wrapper.get("#otp-token-action-modal input[name=password]").setValue("secret-pw");
    await wrapper.get("#otp-token-action-modal input[name=otp]").setValue("123456");
    await wrapper.get("#otp-token-action-modal form").trigger("submit");
    await flushPromises();
    const disableCall = fetchMock.mock.calls.findIndex(([url]) => url === "/api/v1/settings/otp/disable");
    expect(postedBody(fetchMock, disableCall).get("token")).toBe("token-9");
    expect(postedBody(fetchMock, disableCall).get("password")).toBe("secret-pw");
    expect(postedBody(fetchMock, disableCall).get("otp")).toBe("123456");
    expect(wrapper.find("#otp-token-action-modal").exists()).toBe(false);
    expect(wrapper.text()).toContain("OTP token disabled.");

    await wrapper.get('button[title="Delete this token"]').trigger("click");
    await wrapper.get("#otp-token-action-modal input[name=password]").setValue("secret-pw");
    await wrapper.get("#otp-token-action-modal form").trigger("submit");
    await flushPromises();
    expect(fetchMock.mock.calls.some(([url]) => url === "/api/v1/settings/otp/delete")).toBe(true);
    // A refused action stays in the modal as its error.
    expect(wrapper.get("#otp-token-action-modal").text()).toContain("Sorry, you cannot delete your last active token.");
  });

  it("posts nothing when the disable or delete confirmation is cancelled", async () => {
    const fetchMock = stubFetch();
    const wrapper = mountWith({
      activeTab: "security",
      security: {
        ...buildPayload().security,
        usingOtp: true,
        otpTokens: [
          { description: "Laptop", uniqueId: "token-1", disabled: false },
          { description: "Phone", uniqueId: "token-2", disabled: false },
        ],
      },
    });

    for (const title of ["Disable this token", "Delete this token"]) {
      await wrapper.get(`button[title="${title}"]`).trigger("click");
      expect(wrapper.find("#otp-token-action-modal").exists()).toBe(true);
      await wrapper.get('#otp-token-action-modal button[title="Close dialog without changing the token"]').trigger("click");
      expect(wrapper.find("#otp-token-action-modal").exists()).toBe(false);
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("offers no disable or delete for the only enabled OTP token", () => {
    const wrapper = mountWith({
      activeTab: "security",
      security: {
        ...buildPayload().security,
        usingOtp: true,
        otpTokens: [
          { description: "Laptop", uniqueId: "token-1", disabled: false },
          { description: "Old phone", uniqueId: "token-2", disabled: true },
        ],
      },
    });

    // The disabled token keeps Enable and Delete; the last enabled one has neither Disable nor Delete.
    expect(wrapper.findAll('button[title="Disable this token"]')).toHaveLength(0);
    expect(wrapper.findAll('button[title="Delete this token"]')).toHaveLength(1);
    expect(wrapper.findAll('button[title="Enable this token"]')).toHaveLength(1);
  });

  it("keeps the OTP token action modal open with the password error when re-authentication fails", async () => {
    stubFetch([{ ok: false, errors: { password: ["Unable to verify your current password."] } }, 400]);
    const wrapper = mountWith({
      activeTab: "security",
      security: { ...buildPayload().security, usingOtp: true, otpTokens: [{ description: "Laptop", uniqueId: "token-1", disabled: true }] },
    });

    await wrapper.get('button[title="Enable this token"]').trigger("click");
    await wrapper.get("#otp-token-action-modal input[name=password]").setValue("wrong");
    await wrapper.get("#otp-token-action-modal form").trigger("submit");
    await flushPromises();

    expect(wrapper.get("#otp-token-action-modal").text()).toContain("Unable to verify your current password.");
  });

  it("names each token's buttons after it, and puts Cancel before the dialog's main button", async () => {
    const wrapper = mountWith({
      activeTab: "security",
      security: {
        ...buildPayload().security,
        usingOtp: true,
        otpTokens: [
          { description: "Laptop", uniqueId: "token-1", disabled: false },
          { description: "", uniqueId: "token-2", disabled: false },
          { description: "Old phone", uniqueId: "token-3", disabled: true },
        ],
      },
    });
    const names = wrapper.findAll("[data-settings-tab-pane=security] .list-group button").map((b) => b.attributes("aria-label"));
    expect(names).toEqual(
      [["Disable", "Laptop"], ["Disable", "token-2"], ["Enable", "Old phone"]].flatMap(([action, name]) =>
        ["Rename", action, "Delete"].map((verb) => `${verb} token ${name}`)),
    );

    await wrapper.get('button[aria-label="Delete token Laptop"]').trigger("click");
    expect(wrapper.findAll("#otp-token-action-modal form button").map((b) => b.text())).toEqual(["Cancel", "Delete"]);
  });

  it("uploads an avatar from a Vue-controlled modal", async () => {
    const fetchMock = stubFetch([{ ok: true }]);
    const wrapper = mountWith({ activeTab: "profile" });

    expect(wrapper.find("#avatar-modal").exists()).toBe(false);
    await wrapper.get('button[title="Update your avatar"]').trigger("click");
    expect(wrapper.get("#avatar-modal").classes()).toContain("d-block");
    // jsdom can't attach a file to the required file input, so let the form pass its constraint checks.
    vi.spyOn(HTMLFormElement.prototype, "checkValidity").mockReturnValue(true);
    await wrapper.get("#avatar-modal form").trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/avatar/upload");
    expect(postedBody(fetchMock).has("avatar")).toBe(true);
    expect(wrapper.find("#avatar-modal").exists()).toBe(false);
    expect(wrapper.text()).toContain("Avatar updated.");
  });

  it("maps the avatar provider code to a label and a link to manage the avatar there", async () => {
    const wrapper = mountWith({
      activeTab: "profile",
      profile: { ...buildPayload().profile, avatarProvider: "libravatar" },
    });

    await wrapper.get('button[title="Update your avatar"]').trigger("click");

    const modal = wrapper.get("#avatar-modal");
    expect(modal.text()).toContain("Libravatar");
    expect(modal.get('a[href="https://www.libravatar.org/"]').text()).toBe("Change it on Libravatar");
    expect(modal.text()).not.toContain("Delete local avatar");
  });

  it("hides the provider link for a private user, whose photo never shows", async () => {
    const wrapper = mountWith({
      activeTab: "profile",
      profile: { ...buildPayload().profile, avatarProvider: "gravatar", avatarIsPrivate: true },
    });

    await wrapper.get('button[title="Update your avatar"]').trigger("click");

    const modal = wrapper.get("#avatar-modal");
    expect(modal.text()).toContain("Gravatar");
    expect(modal.find("a").exists()).toBe(false);
  });

  it("offers deleting a locally uploaded avatar but no provider link", async () => {
    const wrapper = mountWith({
      activeTab: "profile",
      profile: { ...buildPayload().profile, avatarProvider: "local" },
    });

    await wrapper.get('button[title="Update your avatar"]').trigger("click");

    const modal = wrapper.get("#avatar-modal");
    expect(modal.text()).toContain("Delete local avatar");
    expect(modal.find("a").exists()).toBe(false);
  });

  async function openDeletionDialog(wrapper: ReturnType<typeof mountWith>): Promise<void> {
    await wrapper.findAll("button").find((button) => button.text() === "Request deletion...")!.trigger("click");
  }

  it("tells the member's history as events, and keeps today's word for what had no request", () => {
    const history = ["requested", "on_hold", "resubmitted", "approved", "rejected", "rescinded", "approved"].map((action, index) => ({
      membershipTypeName: "Individual",
      createdAt: `2026-01-0${index + 1}T00:00:00Z`,
      action,
      endedByMember: false,
      hasRequest: index < 6,
    }));
    const wrapper = mountWith({ activeTab: "membership", membership: { ...buildPayload().membership, history } });

    expect(wrapper.get('[data-settings-tab-pane="membership"]').findAll(".list-group-item .badge").map((badge) => badge.text())).toEqual([
      "Request sent",
      "We asked you a question",
      "You answered",
      "Request approved",
      "Request rejected",
      "Request withdrawn",
      "Approved",
    ]);
  });

  it("leaves a membership from the dialog and refetches", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-05-04T09:00:00Z"));
    onTestFinished(() => {
      vi.useRealTimers();
    });
    const fetchMock = stubFetch([{ ok: false, errors: { current_password: ["Unable to verify your current password."] } }, 400], [{ ok: true }]);
    const wrapper = mountWith({
      activeTab: "membership",
      membership: {
        reasonRetentionDays: 30,
        activeMemberships: [
          {
            membershipTypeCode: "packager",
            membershipTypeName: "Packager",
            createdAt: "2026-04-01T00:00:00Z",
            expiresAt: "2027-01-15T12:00:00Z",
            terminationForm: form([field("current_password", "password", { id: "id_membership_packager_current_password" })]),
          },
        ],
        history: [],
      },
    });

    expect(wrapper.text()).toContain("Joined Apr 1, 2026. Current term ends Jan 15, 2027.");
    expect(wrapper.find("#leave-membership-modal").exists()).toBe(false);
    await wrapper.get('[data-settings-tab-pane="membership"] button.btn-outline-danger').trigger("click");
    const exitForm = wrapper.get("#leave-membership-modal form");
    await exitForm.trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/membership/packager/terminate");
    expect(wrapper.find("#id_membership_packager_current_password.is-invalid").exists()).toBe(true);

    await exitForm.trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("You left on May 4, 2026.");
    expect(wrapper.text()).toContain("You do not have any active memberships.");
  });

  it("submits and cancels account deletion requests through the API", async () => {
    const fetchMock = stubFetch([{ ok: true, created: true }], [{ ok: true }]);
    const wrapper = mountWith({
      activeTab: "privacy",
      privacy: {
        form: form(),
        activeDeletionRequest: null,
        privacyWarnings: [],
        reasonRetentionDays: 30,
        accountDeletionForm: form([field("reason_category", "select", { value: "privacy", options: [{ value: "privacy", label: "Privacy" }] })]),
      },
    });

    await openDeletionDialog(wrapper);
    await wrapper.get("#delete-account-modal form").trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/account-deletion/request");
    expect(postedBody(fetchMock).get("reason_category")).toBe("privacy");
    expect(wrapper.find("#delete-account-modal").exists()).toBe(false);
    expect(wrapper.text()).toContain("Your account deletion request has been submitted for review.");
    expect(wrapper.text()).toContain("Under review");
    expect(wrapper.text()).not.toContain("Request deletion...");

    await wrapper.get('[data-settings-tab-pane="privacy"] .card.border-danger form').trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls.some(([url]) => url === "/api/v1/settings/account-deletion/cancel")).toBe(true);
    expect(wrapper.text()).toContain("Your account deletion request has been cancelled.");
  });

  it("keeps the privacy checkbox on the form-check contract and saves it", async () => {
    const fetchMock = stubFetch([{ ok: true, changed: true, skipped_fields: [] }]);
    const wrapper = mountWith({ activeTab: "privacy" });

    const checkbox = wrapper.get<HTMLInputElement>("#id_fasIsPrivate");
    expect(checkbox.element.closest("div")?.classList.contains("form-check")).toBe(true);
    expect(wrapper.get('label[for="id_fasIsPrivate"]').classes()).toContain("form-check-label");
    expect(checkbox.element.checked).toBe(false);

    await checkbox.trigger("click");
    await wrapper.get('[data-settings-tab-pane="privacy"] form').trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/privacy");
    expect(postedBody(fetchMock).has("fasIsPrivate")).toBe(true);
    expect(wrapper.text()).toContain("Privacy settings saved.");
  });

  /** The detail API's answer for a viewer with an agreements tab, once `cla` is signed. */
  function withSignedAgreement(detail: typeof detailApiPayload): void {
    Object.assign(detail, {
      tabs: [...detail.tabs, "agreements"],
      agreements: { agreement: null, agreements: [{ cn: "cla", groups: [], fasGroups: [], signed: true, required: false }] },
    });
  }

  it("returns to the agreements list after signing from the agreement detail view", async () => {
    window.history.replaceState({}, "", "/settings/?tab=agreements&agreement=cla");
    const fetchMock = stubFetch([{ ok: true, already_signed: false }]);
    withSignedAgreement(fetchMock.detail);
    const wrapper = mountWith({
      activeTab: "agreements",
      tabs: ["profile", "emails", "socials", "keys", "security", "privacy", "membership", "agreements"],
      agreements: {
        agreement: { cn: "cla", descriptionHtml: "Terms", groups: [], fasGroups: [], signed: false, required: false },
        agreements: [{ cn: "cla", groups: [], fasGroups: [], signed: false, required: false }],
      },
    });

    const scroll = watchScroll();
    await wrapper.get('[data-settings-tab-pane="agreements"] form').trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/agreements/sign");
    expect(postedBody(fetchMock).get("cn")).toBe("cla");
    // The page stays, and says so itself.
    expect(postedBody(fetchMock).get("announce")).toBeNull();
    expect(fetchMock.mock.calls[1][0]).not.toContain("agreement=");
    expect(window.location.search).toBe("?tab=agreements");
    expect(wrapper.text()).toContain("Agreement signed.");
    expectBroughtIntoView(wrapper.get('[data-settings-tab-pane="agreements"] [data-settings-notices]').element, scroll);
  });

  it("asks the next page to say the agreement was signed, when signing moves on", async () => {
    window.history.replaceState({}, "", "/settings/?tab=agreements&agreement=cla&return=profile");
    const assign = vi.fn();
    const originalLocation = window.location;
    Object.defineProperty(window, "location", { configurable: true, value: { ...originalLocation, search: originalLocation.search, origin: originalLocation.origin, assign } });
    onTestFinished(() => {
      Object.defineProperty(window, "location", { configurable: true, value: originalLocation });
    });
    const fetchMock = stubFetch([{ ok: true, already_signed: false }]);
    const wrapper = mountWith({
      activeTab: "agreements",
      tabs: ["profile", "agreements"],
      agreements: {
        agreement: { cn: "cla", descriptionHtml: "Terms", groups: [], fasGroups: [], signed: false, required: false },
        agreements: [{ cn: "cla", groups: [], fasGroups: [], signed: false, required: false }],
      },
    });

    await wrapper.get('[data-settings-tab-pane="agreements"] form').trigger("submit");
    await flushPromises();

    expect(postedBody(fetchMock).get("announce")).toBe("1");
    expect(assign).toHaveBeenCalledWith("/users/alice/profile/");
  });

  it("renders the agreement description as HTML, not literal text", () => {
    const wrapper = mountWith({
      activeTab: "agreements",
      tabs: ["profile", "emails", "keys", "security", "privacy", "membership", "agreements"],
      agreements: {
        agreement: { cn: "cla", descriptionHtml: "<h2>Terms</h2>", groups: [], fasGroups: [], signed: false, required: false },
        agreements: [{ cn: "cla", groups: [], fasGroups: [], signed: false, required: false }],
      },
    });

    expect(wrapper.get("[data-agreement-description] h2").text()).toBe("Terms");
  });

  describe("what people typed", () => {
    function profileWith(...fields: SettingsField[]): SettingsPayload["profile"] {
      return { ...buildPayload().profile, form: form(fields) };
    }

    const savedProfile = () =>
      profileWith(
        field("givenname", "text", { value: "Alice" }),
        field("fasTimezone", "select", { value: "UTC", options: ["UTC", "Madrid"].map((value) => ({ value, label: value })) }),
      );
    const savedSocials = () =>
      socialsWith(field("fasWebsiteUrl", "textarea", { value: "https://a.example" }), field("fasGitHubUsername", "text", { value: "alice" }));

    const refusedTimezone: [unknown, number] = [{ ok: false, errors: { fasTimezone: ["Choose a timezone from the list, such as Europe/Madrid."] } }, 400];

    const profilePane = (wrapper: ReturnType<typeof mountWith>) => wrapper.get('[data-settings-tab-pane="profile"]');
    const socialsPane = (wrapper: ReturnType<typeof mountWith>) => wrapper.get('[data-settings-tab-pane="socials"]');
    const websites = (wrapper: ReturnType<typeof mountWith>) =>
      wrapper.findAll<HTMLInputElement>('input[aria-label="Website or blog"]');
    const dottedTabs = (wrapper: ReturnType<typeof mountWith>) =>
      wrapper.findAll("[data-settings-unsaved]").map((dot) => dot.element.closest("a")?.getAttribute("data-settings-tab"));

    async function submit(wrapper: ReturnType<typeof mountWith>, tab: string): Promise<void> {
      await wrapper.get(`[data-settings-tab-pane="${tab}"] form`).trigger("submit");
      await flushPromises();
    }

    it("keeps every edit when the server refuses a value, and marks only the refused field", async () => {
      stubFetch(refusedTimezone);
      const wrapper = mountWith({ activeTab: "profile", profile: savedProfile() });

      await wrapper.get("#id_givenname").setValue("Robin");
      await wrapper.get("#id_fasTimezone").setValue("Madrid");
      await submit(wrapper, "profile");

      expect(wrapper.get<HTMLInputElement>("#id_givenname").element.value).toBe("Robin");
      expect(wrapper.get<HTMLInputElement>("#id_fasTimezone").element.value).toBe("Madrid");
      expect(profilePane(wrapper).findAll(".is-invalid").map((control) => control.attributes("id"))).toEqual(["id_fasTimezone"]);
      expect(profilePane(wrapper).get("form .alert-danger").text()).toBe("Your changes are not saved yet. Check Timezone below.");
      expect(dottedTabs(wrapper)).toEqual(["profile"]);
    });

    it("marks a refused list field as a whole, and names each refused field of the socials", async () => {
      stubFetch([{ ok: false, errors: { fasWebsiteUrl: ["Enter a valid URL."], fasGitHubUsername: ["Not valid."] } }, 400]);
      const wrapper = mountWith({ activeTab: "socials", socials: savedSocials() });

      await socialsPane(wrapper).get('button[title="Add another website"]').trigger("click");
      await websites(wrapper)[1].setValue("https://b.example");
      await submit(wrapper, "socials");

      expect(websites(wrapper).map((input) => input.element.value)).toEqual(["https://a.example", "https://b.example"]);
      expect(websites(wrapper)[0].classes()).toContain("is-invalid");
      expect(socialsPane(wrapper).get("form .alert-danger").text()).toBe(
        "Your changes are not saved yet. Check Website or blog and GitHub username below.",
      );
      expect(dottedTabs(wrapper)).toEqual(["socials"]);
    });

    const savedKeys = (): SettingsPayload["keys"] => ({
      form: form([field("ipasshpubkey", "textarea", { value: "ssh-ed25519 AAAA one" })]),
    });
    const keyRows = (wrapper: ReturnType<typeof mountWith>) =>
      wrapper.findAll<HTMLTextAreaElement>('textarea[aria-label="SSH public keys"]');

    it("marks only the rows the server refused, and moves the focus to the first of them", async () => {
      stubFetch([{ ok: false, errors: { ipasshpubkey: ["Key 3 isn't an SSH public key."] }, refused_lines: { ipasshpubkey: [2] } }, 400]);
      const wrapper = mountWith({ activeTab: "keys", keys: savedKeys() });
      const add = wrapper.get('button[title="Add another SSH key"]');
      await add.trigger("click");
      // A wrapped key: two lines in one row.
      await keyRows(wrapper)[1].setValue("ssh-ed25519\nAAAA two");
      await add.trigger("click");
      await keyRows(wrapper)[1].setValue("ssh-ed25519 AAAA two");
      await keyRows(wrapper)[2].setValue("my laptop key");
      (document.activeElement as HTMLElement).blur();

      await submit(wrapper, "keys");

      expect(keyRows(wrapper).map((row) => row.classes().includes("is-invalid"))).toEqual([false, false, true]);
      expect(keyRows(wrapper).map((row) => row.attributes("aria-invalid"))).toEqual([undefined, undefined, "true"]);
      expect(document.activeElement).toBe(keyRows(wrapper)[2].element);
    });

    it("counts a row's own lines when finding the refused one, and keeps the mark on it when a row goes", async () => {
      stubFetch([{ ok: false, errors: { ipasshpubkey: ["Refused."] }, refused_lines: { ipasshpubkey: [2] } }, 400]);
      const wrapper = mountWith({ activeTab: "keys", keys: savedKeys() });
      const add = wrapper.get('button[title="Add another SSH key"]');
      await add.trigger("click");
      await keyRows(wrapper)[1].setValue("first half\nsecond half");
      await add.trigger("click");
      await keyRows(wrapper)[2].setValue("fine");

      await submit(wrapper, "keys");

      expect(keyRows(wrapper).map((row) => row.classes().includes("is-invalid"))).toEqual([false, true, false]);
      await wrapper.get('button[aria-label="Remove ssh-ed25519 AAAA one"]').trigger("click");
      expect(keyRows(wrapper).map((row) => row.classes().includes("is-invalid"))).toEqual([true, false]);
    });

    it("moves the focus to the first refused field", async () => {
      stubFetch(refusedTimezone);
      const wrapper = mountWith({ activeTab: "profile", profile: savedProfile() });

      await submit(wrapper, "profile");

      expect(document.activeElement?.id).toBe("id_fasTimezone");
    });

    it("keeps what was typed while a save cannot reach the server", async () => {
      vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("offline"))));
      const wrapper = mountWith({});

      await wrapper.get("#id_mail").setValue("new@example.org");
      await submit(wrapper, "emails");

      expect(wrapper.get<HTMLInputElement>("#id_mail").element.value).toBe("new@example.org");
      expect(dottedTabs(wrapper)).toEqual(["emails"]);
    });

    it("keeps unsaved emails through a privacy save, names them, and forgets the dot once they are saved", async () => {
      stubFetch([{ ok: true, changed: true, skipped_fields: [] }], [{ ok: true, changed: true, skipped_fields: [] }]);
      const wrapper = mountWith({ activeTab: "privacy" });

      await wrapper.get("#id_mail").setValue("new@example.org");
      expect(dottedTabs(wrapper)).toEqual(["emails"]);
      await submit(wrapper, "privacy");

      const privacy = wrapper.get('[data-settings-tab-pane="privacy"]');
      expect(privacy.text()).toContain("Privacy settings saved.");
      expect(privacy.text()).toContain("You have unsaved changes in Emails.");
      expect(wrapper.get<HTMLInputElement>("#id_mail").element.value).toBe("new@example.org");
      expect(dottedTabs(wrapper)).toEqual(["emails"]);

      await wrapper.get('[data-settings-tab="emails"]').trigger("click");
      await submit(wrapper, "emails");

      expect(wrapper.get('[data-settings-tab-pane="emails"]').text()).toContain("Email addresses saved.");
      expect(wrapper.text()).not.toContain("You have unsaved changes");
      expect(dottedTabs(wrapper)).toEqual([]);
    });

    it("counts only what differs from the saved value as unsaved", async () => {
      const wrapper = mountWith({
        activeTab: "profile",
        profile: profileWith(field("givenname", "text", { value: "Alice" })),
        socials: socialsWith(
          field("fasWebsiteUrl", "textarea", { value: "https://a.example, https://b.example" }),
          field("fasIRCNick", "textarea", { value: "alice" }),
        ),
      });
      await flushPromises();
      expect(dottedTabs(wrapper)).toEqual([]);

      await wrapper.get("#id_givenname").setValue("Robin");
      expect(dottedTabs(wrapper)).toEqual(["profile"]);
      await wrapper.get("#id_givenname").setValue("Alice");
      expect(dottedTabs(wrapper)).toEqual([]);

      await websites(wrapper)[0].setValue("https://c.example");
      expect(dottedTabs(wrapper)).toEqual(["socials"]);
      await websites(wrapper)[0].setValue("https://a.example");
      await socialsPane(wrapper).get('button[title="Add another website"]').trigger("click");
      expect(dottedTabs(wrapper)).toEqual([]);

      await wrapper.get("#id_fasIsPrivate").trigger("click");
      expect(dottedTabs(wrapper)).toEqual(["privacy"]);
      await wrapper.get("#id_fasIsPrivate").trigger("click");
      expect(dottedTabs(wrapper)).toEqual([]);
    });

    it("shows the value the server stored, not an unsaved change, after a save that normalises it", async () => {
      stubFetch([{ ok: true, changed: true, skipped_fields: [] }]).detail.emails.form = apiForm(
        apiField("mail", "email", "new@example.org"),
      );
      const wrapper = mountWith({});

      await wrapper.get("#id_mail").setValue("NEW@example.org");
      await submit(wrapper, "emails");

      expect(wrapper.get<HTMLInputElement>("#id_mail").element.value).toBe("new@example.org");
      expect(dottedTabs(wrapper)).toEqual([]);
    });

    it("keeps the page and later edits when the saved section cannot be reloaded", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn(async (_url: string, init?: RequestInit) =>
          init?.method === "POST" ? jsonResponse({ ok: true, changed: true, skipped_fields: [] }) : jsonResponse({ ok: false }, 500),
        ),
      );
      const wrapper = mountWith({});

      await wrapper.get("#id_mail").setValue("new@example.org");
      await submit(wrapper, "emails");

      expect(wrapper.get<HTMLInputElement>("#id_mail").element.value).toBe("new@example.org");
      expect(wrapper.get('[data-settings-tab-pane="emails"]').text()).toContain("Email addresses saved.");
      expect(dottedTabs(wrapper)).toEqual([]);
    });

    it("keeps a half-written deletion request through a privacy save", async () => {
      Object.assign(stubFetch([{ ok: true, changed: true, skipped_fields: [] }]).detail.privacy, {
        active_deletion_request: null,
        account_deletion_form: apiForm(apiField("reason_text", "textarea", "")),
      });
      const wrapper = mountWith({
        activeTab: "privacy",
        privacy: { ...buildPayload().privacy, accountDeletionForm: form([field("reason_text", "textarea")]) },
      });

      const dialogButton = (text: string) => wrapper.findAll("button").find((button) => button.text() === text)!;
      await dialogButton("Request deletion...").trigger("click");
      await wrapper.get("#id_reason_text").setValue("Moving on");
      await dialogButton("Cancel").trigger("click");
      await submit(wrapper, "privacy");
      await dialogButton("Request deletion...").trigger("click");

      expect(wrapper.get<HTMLTextAreaElement>("#id_reason_text").element.value).toBe("Moving on");
    });

    it("keeps unsaved profile edits through an avatar upload made from a dialog without page notices", async () => {
      stubFetch([{ ok: true, changed: true, skipped_fields: [] }], [{ ok: false, error: "Not an image." }, 400], [{ ok: true }]).detail.profile.form =
        apiForm(apiField("givenname", "text", "Alice"));
      const wrapper = mountWith({ activeTab: "profile", profile: profileWith(field("givenname", "text", { value: "Alice" })) });
      await submit(wrapper, "profile");
      await wrapper.get("#id_givenname").setValue("Robin");

      await wrapper.get('button[title="Update your avatar"]').trigger("click");
      expect(wrapper.text()).not.toContain("Profile saved.");
      vi.spyOn(HTMLFormElement.prototype, "checkValidity").mockReturnValue(true);
      await wrapper.get("#avatar-modal form").trigger("submit");
      await flushPromises();
      expect(wrapper.get("#avatar-modal").text()).toContain("Not an image.");
      expect(wrapper.text().split("Not an image.")).toHaveLength(2);

      await wrapper.get("#avatar-modal form").trigger("submit");
      await flushPromises();
      expect(wrapper.get<HTMLInputElement>("#id_givenname").element.value).toBe("Robin");
      expect(wrapper.text()).toContain("Avatar updated.");
    });

    it("clears a saved notice on a submit the browser's checks refuse", async () => {
      const givenname = { ...apiField("givenname", "text", "Alice"), attrs: { required: "" } };
      const fetchMock = stubFetch([{ ok: true, changed: true, skipped_fields: [] }]);
      fetchMock.detail.profile.form = apiForm(givenname);
      const wrapper = mountWith({ activeTab: "profile", profile: profileWith(field("givenname", "text", givenname)) });
      await submit(wrapper, "profile");
      expect(wrapper.find(".alert-success").exists()).toBe(true);

      await wrapper.get("#id_givenname").setValue("");
      await submit(wrapper, "profile");

      expect(wrapper.find(".alert-success").exists()).toBe(false);
      expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
    });

    it("clears the avatar dialog's message on an upload the browser's checks refuse", async () => {
      stubFetch([{ ok: false, error: "Not an image." }, 400]);
      const wrapper = mountWith({ activeTab: "profile" });
      await wrapper.get('button[title="Update your avatar"]').trigger("click");
      const checks = vi.spyOn(HTMLFormElement.prototype, "checkValidity").mockReturnValue(true);
      await wrapper.get("#avatar-modal form").trigger("submit");
      await flushPromises();
      expect(wrapper.get("#avatar-modal").text()).toContain("Not an image.");

      checks.mockReturnValue(false);
      await wrapper.get("#avatar-modal form").trigger("submit");
      await flushPromises();

      expect(wrapper.get("#avatar-modal").text()).not.toContain("Not an image.");
    });

    it("clears a saved notice when the person switches section", async () => {
      stubFetch([{ ok: true, changed: true, skipped_fields: [] }]);
      const wrapper = mountWith({ activeTab: "privacy" });
      await submit(wrapper, "privacy");

      await wrapper.get('[data-settings-tab="emails"]').trigger("click");
      await wrapper.get('[data-settings-tab="privacy"]').trigger("click");

      expect(wrapper.find(".alert-success").exists()).toBe(false);
    });

    it.each([
      ["refused", [{ ok: false, errors: { current_password: ["Unable to verify your current password."] } }, 400]],
      ["accepted", [{ ok: true }]],
    ] as Array<[string, [unknown, number?]]>)("empties the password and code fields after a %s change", async (_outcome, response) => {
      stubFetch(response);
      const wrapper = mountWith({
        activeTab: "security",
        security: {
          ...buildPayload().security,
          usingOtp: true,
          password: {
            form: form([field("current_password", "password"), field("otp", "text"), field("new_password", "password")]),
          },
        },
      });
      const inputs = () => wrapper.findAll<HTMLInputElement>('[data-settings-tab-pane="security"] form input');
      for (const input of inputs()) {
        await input.setValue("123456");
      }
      expect(dottedTabs(wrapper)).toEqual([]);

      await submit(wrapper, "security");

      expect(inputs().map((input) => input.element.value)).toEqual(inputs().map(() => ""));
      expect(dottedTabs(wrapper)).toEqual([]);
    });
  });

  it("explains why an already-signed agreement cannot be signed again", () => {
    const wrapper = mountWith({
      activeTab: "agreements",
      tabs: ["profile", "emails", "keys", "security", "privacy", "membership", "agreements"],
      agreements: {
        agreement: { cn: "cla", descriptionHtml: "Terms", groups: [], fasGroups: [], signed: true, required: false },
        agreements: [{ cn: "cla", groups: [], fasGroups: [], signed: true, required: false }],
      },
    });

    const signed = wrapper.findAll("button").find((button) => button.text() === "Signed")!;
    expect(signed.attributes("disabled")).toBeDefined();
    expect(signed.element.parentElement?.getAttribute("title")).toBe("You have already signed this agreement.");
  });
});

describe("Settings layout", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
    window.history.replaceState({}, "", "/");
  });

  const allTabs = ["profile", "emails", "socials", "keys", "security", "privacy", "agreements", "membership"];
  const signedCla = { agreement: null, agreements: [{ cn: "cla", groups: [], fasGroups: [], signed: true, required: false }] };
  const link = (wrapper: ReturnType<typeof mountWith>, tab: string) => wrapper.get(`[data-settings-tab="${tab}"]`);
  const pane = (wrapper: ReturnType<typeof mountWith>, tab: string) => wrapper.get(`[data-settings-tab-pane="${tab}"]`);
  const currentSections = (wrapper: ReturnType<typeof mountWith>) =>
    wrapper.findAll('[aria-current="page"]').map((entry) => entry.attributes("data-settings-tab"));
  const activePanes = (wrapper: ReturnType<typeof mountWith>) =>
    wrapper.findAll(".tab-pane.active").map((entry) => entry.attributes("data-settings-tab-pane"));
  const menu = (wrapper: ReturnType<typeof mountWith>) => wrapper.get("button[data-settings-menu]");

  it.each(allTabs)("opens the %s section with its link marked as the current page", (tab) => {
    const wrapper = mountWith({ activeTab: tab, tabs: allTabs, agreements: signedCla });

    expect(currentSections(wrapper)).toEqual([tab]);
    expect(activePanes(wrapper)).toEqual([tab]);
    expect(link(wrapper, tab).attributes("href")).toBe(`/settings/?tab=${tab}`);
    expect(wrapper.find('[role="tab"], [role="tablist"], [role="tabpanel"]').exists()).toBe(false);
  });

  it("switches section in place, replacing the history entry, but leaves modified clicks to the browser", async () => {
    window.history.replaceState({}, "", "/settings/?tab=emails&return=profile");
    const push = vi.spyOn(window.history, "pushState");
    const wrapper = mountWith({});

    const modified = new MouseEvent("click", { bubbles: true, cancelable: true, ctrlKey: true });
    link(wrapper, "keys").element.dispatchEvent(modified);
    expect(modified.defaultPrevented).toBe(false);
    expect(currentSections(wrapper)).toEqual(["emails"]);

    await link(wrapper, "keys").trigger("click");
    expect(currentSections(wrapper)).toEqual(["keys"]);
    expect(activePanes(wrapper)).toEqual(["keys"]);
    expect(window.location.search).toBe("?tab=keys&return=profile");
    expect(push).not.toHaveBeenCalled();
  });

  it("offers one menu naming the current section, which closes on a choice or Escape", async () => {
    const wrapper = mountWith({});

    expect(menu(wrapper).text()).toBe("Emails");
    expect(menu(wrapper).attributes("aria-expanded")).toBe("false");
    await menu(wrapper).trigger("click");
    expect(menu(wrapper).attributes("aria-expanded")).toBe("true");

    await link(wrapper, "security").trigger("click");
    expect(menu(wrapper).text()).toBe("Security");
    expect(menu(wrapper).attributes("aria-expanded")).toBe("false");
    // The chosen link is hidden with the menu, so focus must not go with it.
    expect(document.activeElement).toBe(menu(wrapper).element);

    await menu(wrapper).trigger("click");
    await link(wrapper, "socials").trigger("click");
    expect(menu(wrapper).text()).toBe("Socials");
    expect(currentSections(wrapper)).toEqual(["socials"]);
    expect(activePanes(wrapper)).toEqual(["socials"]);

    await menu(wrapper).trigger("click");
    (link(wrapper, "keys").element as HTMLElement).focus();
    await link(wrapper, "keys").trigger("keydown", { key: "Escape" });
    expect(menu(wrapper).attributes("aria-expanded")).toBe("false");
    expect(document.activeElement).toBe(menu(wrapper).element);
  });

  it("says on the closed menu which sections have unsaved changes", async () => {
    const wrapper = mountWith({ activeTab: "privacy" });
    expect(menu(wrapper).text()).toBe("Privacy");

    await wrapper.get("#id_mail").setValue("new@example.org");

    expect(menu(wrapper).get(".visually-hidden").text()).toBe("(unsaved changes in Emails)");
    expect(link(wrapper, "emails").text()).toBe("Emails (unsaved changes)");
  });

  it("shows whose settings these are, with the avatar, and keeps them current after a save", async () => {
    const fetchMock = stubFetch([{ ok: true, changed: true, skipped_fields: [] }]);
    Object.assign(fetchMock.detail.profile, { username: "alice", full_name: "Robin User" });
    const wrapper = mountWith({ activeTab: "profile" });
    const identity = () => wrapper.get("[data-settings-identity]");

    expect(identity().text()).toContain("Alice User");
    expect(identity().text()).toContain("alice");
    expect(identity().get("img").attributes("src")).toBe("https://example.com/avatar.png");

    await pane(wrapper, "profile").get("form").trigger("submit");
    await flushPromises();

    expect(identity().text()).toContain("Robin User");
  });

  it("reports an avatar change made beside another section in that section", async () => {
    stubFetch([{ ok: true }]);
    const wrapper = mountWith({ activeTab: "emails" });
    vi.spyOn(HTMLFormElement.prototype, "checkValidity").mockReturnValue(true);

    await wrapper.get('[data-settings-identity] button[title="Update your avatar"]').trigger("click");
    await wrapper.get("#avatar-modal form").trigger("submit");
    await flushPromises();

    expect(pane(wrapper, "emails").text()).toContain("Avatar updated.");
  });

  it.each([
    [
      "profile",
      "Save profile",
      [
        ["Personal details", ["First name", "Last name", "Pronouns", "Country of residence"]],
        ["Language and time", ["Locale", "Timezone"]],
      ],
    ],
    [
      "socials",
      "Save socials",
      [
        ["Chat", ["Chat nicknames"]],
        ["Websites and code", ["GitHub username", "GitLab username", "Website or blog", "RSS feed"]],
      ],
    ],
  ])("groups the %s section into titled cards with one Save in the last", (tab, save, cards) => {
    const profileNames = ["givenname", "sn", "fasPronoun", "country_code", "fasLocale", "fasTimezone"];
    const socialNames = ["fasIRCNick", "fasGitHubUsername", "fasGitLabUsername", "fasWebsiteUrl", "fasRssUrl"];
    const wrapper = mountWith({
      activeTab: tab,
      profile: { ...buildPayload().profile, form: form(profileNames.map((name) => field(name, "text"))) },
      socials: socialsWith(...socialNames.map((name) => field(name, "text"))),
    });
    const section = pane(wrapper, tab);

    expect(section.findAll("form")).toHaveLength(1);
    expect(section.findAll('button[type="submit"]').map((button) => button.text())).toEqual([save]);
    expect(
      section.findAll(".card").map((card) => [
        card.get(".card-title").text(),
        card.findAll("label.form-label").map((label) => label.text()),
      ]),
    ).toEqual(cards);
    expect(section.findAll(".card").at(-1)!.get(".card-footer").text()).toBe(save);
    expect(pane(wrapper, "profile").text()).toContain("Separate several with commas.");
  });

  it("explains the address format of the chosen chat services only", async () => {
    const wrapper = mountWith({
      activeTab: "socials",
      socials: socialsWith(field("fasIRCNick", "textarea", { value: "mattermost://alice" })),
    });
    const help = () => pane(wrapper, "socials").get("[data-chat-help]").text();

    expect(help()).toBe("Uses chat.almalinux.org, team almalinux. On another server, type @name:server:team.");

    await pane(wrapper, "socials").get('select[aria-label="Chat protocol"]').setValue("irc");
    expect(help()).toBe("Uses irc.libera.chat. On another server, type name:server.");

    await pane(wrapper, "socials").get('button[title="Add another chat nickname"]').trigger("click");
    await pane(wrapper, "socials").findAll('select[aria-label="Chat protocol"]')[1].setValue("matrix");
    expect(help()).toContain("IRC: Uses irc.libera.chat. On another server, type name:server.");
    expect(help()).toContain("Matrix: Uses matrix.org. On another server, type @name:server.");
  });

  it("focuses the country field when the page was opened to fill it in", async () => {
    mountWith({
      activeTab: "profile",
      profile: {
        ...buildPayload().profile,
        highlight: "country_code",
        form: form([field("country_code", "select", { options: [{ value: "", label: "Select a country..." }] })]),
      },
    });
    await flushPromises();

    expect(document.activeElement?.id).toBe("id_country_code");
  });

  it("shows the outcome of a token action in the tokens card, not beside the password", async () => {
    stubFetch([{ ok: true }]);
    const wrapper = mountWith({
      activeTab: "security",
      security: { ...buildPayload().security, otpTokens: [{ description: "Phone", uniqueId: "token-9", disabled: false }] },
    });

    await wrapper.get('button[title="Rename this token"]').trigger("click");
    await wrapper.get(".otp-rename-form").trigger("submit");
    await flushPromises();

    const cards = pane(wrapper, "security").findAll(".card");
    expect(cards[1].text()).toContain("OTP token renamed.");
    expect(cards[0].text()).not.toContain("OTP token renamed.");
  });

  it("adds the agreements entry together with its section when a refresh brings it", async () => {
    Object.assign(stubFetch([{ ok: true, changed: true, skipped_fields: [] }]).detail, {
      tabs: allTabs,
      agreements: { agreement: null, agreements: [{ cn: "cla", groups: [], fasGroups: [], signed: false, required: false }] },
    });
    const wrapper = mountWith({});

    await pane(wrapper, "emails").get("form").trigger("submit");
    await flushPromises();
    await link(wrapper, "agreements").trigger("click");

    expect(activePanes(wrapper)).toEqual(["agreements"]);
    expect(pane(wrapper, "agreements").text()).toContain("cla");
  });

  it("drops the agreements entry and its section together, falling back to the profile", async () => {
    stubFetch([{ ok: true, already_signed: false }]);
    const wrapper = mountWith({
      activeTab: "agreements",
      tabs: allTabs,
      agreements: { agreement: { cn: "cla", descriptionHtml: "Terms", groups: [], fasGroups: [], signed: false, required: false }, agreements: [] },
    });

    await pane(wrapper, "agreements").get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.find('[data-settings-tab="agreements"]').exists()).toBe(false);
    expect(wrapper.find('[data-settings-tab-pane="agreements"]').exists()).toBe(false);
    expect(activePanes(wrapper)).toEqual(["profile"]);
    expect(currentSections(wrapper)).toEqual(["profile"]);
    expect(window.location.search).toBe("?tab=profile");
    expect(pane(wrapper, "profile").text()).toContain("Agreement signed.");
  });
});

describe("Account deletion and leaving a membership", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
    window.history.replaceState({}, "", "/");
  });

  type Wrapper = ReturnType<typeof mountWith>;

  const reasonField = () =>
    field("reason_category", "select", {
      required: true,
      options: [
        { value: "", label: "Choose a reason" },
        { value: "privacy", label: "Privacy" },
      ],
    });

  function privacyWith(warnings: string[] = []): Partial<SettingsPayload> {
    return {
      activeTab: "privacy",
      privacy: {
        ...buildPayload().privacy,
        privacyWarnings: warnings,
        accountDeletionForm: form([
          reasonField(),
          field("reason_text", "textarea"),
          field("acknowledge_retained_data", "checkbox", { required: true, checked: false }),
          field("current_password", "password", { required: true }),
        ]),
      },
    };
  }

  function membershipWith(expiresAt: string): Partial<SettingsPayload> {
    return {
      activeTab: "membership",
      membership: {
        reasonRetentionDays: 30,
        activeMemberships: [
          {
            membershipTypeCode: "mirror",
            membershipTypeName: "Mirror",
            createdAt: "2026-04-01T00:00:00Z",
            expiresAt,
            terminationForm: form([reasonField(), field("reason_text", "textarea"), field("current_password", "password", { required: true })]),
          },
        ],
        history: [],
      },
    };
  }

  function button(wrapper: Wrapper, text: string) {
    return wrapper.findAll("button").find((candidate) => candidate.text() === text)!;
  }

  const dialogs = [
    {
      name: "account deletion",
      tab: "privacy",
      overrides: () => privacyWith(),
      id: "#delete-account-modal",
      open: "Request deletion...",
      dismiss: "Cancel",
      submit: "Submit deletion request",
      url: "/api/v1/settings/account-deletion/request",
    },
    {
      name: "leaving a membership",
      tab: "membership",
      overrides: () => membershipWith("2027-01-10T12:00:00Z"),
      id: "#leave-membership-modal",
      open: "Leave membership",
      dismiss: "Keep membership",
      submit: "Leave membership",
      url: "/api/v1/settings/membership/mirror/terminate",
    },
  ];

  async function fillDialog(wrapper: Wrapper, id: string): Promise<void> {
    const dialog = wrapper.get(id);
    await dialog.get('select[name="reason_category"]').setValue("privacy");
    await dialog.get('textarea[name="reason_text"]').setValue("Moving on");
    await dialog.find('input[name="acknowledge_retained_data"]').exists()
      && await dialog.get('input[name="acknowledge_retained_data"]').setValue(true);
    await dialog.get('input[name="current_password"]').setValue("wrong password");
  }

  const dialogSubmit = (wrapper: Wrapper, id: string) => wrapper.get(`${id} button[type="submit"]`);

  const dottedTabs = (wrapper: Wrapper) =>
    wrapper.findAll("[data-settings-unsaved]").map((dot) => dot.element.closest("a")?.getAttribute("data-settings-tab"));

  it.each(dialogs)("keeps $name in a dialog that starts with no reason chosen", async ({ overrides, id, open }) => {
    const wrapper = mountWith(overrides());

    expect(wrapper.find('select[name="reason_category"]').exists()).toBe(false);
    expect(wrapper.find('input[type="password"][name="current_password"]').element.closest(id)).toBeFalsy();
    await button(wrapper, open).trigger("click");

    const reason = wrapper.get<HTMLSelectElement>(`${id} select[name="reason_category"]`);
    expect(reason.element.value).toBe("");
    expect(reason.element.selectedOptions[0].textContent).toBe("Choose a reason");
    await wrapper.get(`${id} button[aria-label="Close"]`).trigger("click");
    expect(wrapper.find(id).exists()).toBe(false);
    expect(dottedTabs(wrapper)).toEqual([]);
  });

  it.each(dialogs)(
    "posts nothing when the $name dialog is dismissed, and keeps all but the password",
    async ({ tab, overrides, id, open, dismiss }) => {
      const fetchMock = stubFetch();
      const wrapper = mountWith(overrides());
      const ways = [
        () => button(wrapper, dismiss).trigger("click"),
        () => wrapper.get(`${id} button[aria-label="Close"]`).trigger("click"),
        async () => {
          window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
          await flushPromises();
        },
      ];

      await button(wrapper, open).trigger("click");
      await fillDialog(wrapper, id);
      for (const leave of ways) {
        await leave();
        expect(wrapper.find(id).exists()).toBe(false);
        expect(dottedTabs(wrapper)).toEqual([tab]);
        await button(wrapper, open).trigger("click");
        expect(wrapper.get<HTMLSelectElement>(`${id} select[name="reason_category"]`).element.value).toBe("privacy");
        expect(wrapper.get<HTMLTextAreaElement>(`${id} textarea[name="reason_text"]`).element.value).toBe("Moving on");
        expect(wrapper.get<HTMLInputElement>(`${id} input[name="current_password"]`).element.value).toBe("");
      }
      expect(fetchMock).not.toHaveBeenCalled();
    },
  );

  it.each(dialogs)(
    "keeps the $name dialog open after a wrong password, having posted once",
    async ({ overrides, id, open, dismiss, submit, url }) => {
      const fetchMock = stubFetch([{ ok: false, errors: { current_password: ["Unable to verify your current password."] } }, 400]);
      const wrapper = mountWith(overrides());
      await button(wrapper, open).trigger("click");
      await fillDialog(wrapper, id);

      expect(dialogSubmit(wrapper, id).text()).toBe(submit);
      await dialogSubmit(wrapper, id).trigger("click");
      await dialogSubmit(wrapper, id).trigger("click");
      await flushPromises();

      expect(fetchMock.mock.calls.map(([called]) => called)).toEqual([url]);
      expect(postedBody(fetchMock).get("reason_category")).toBe("privacy");
      expect(postedBody(fetchMock).get("current_password")).toBe("wrong password");
      expect(wrapper.get(id).text()).toContain("Unable to verify your current password.");
      expect(wrapper.get<HTMLTextAreaElement>(`${id} textarea[name="reason_text"]`).element.value).toBe("Moving on");
      expect(wrapper.get<HTMLInputElement>(`${id} input[name="current_password"]`).element.value).toBe("");

      // A dialog opened again shows none of the last attempt's messages.
      await button(wrapper, dismiss).trigger("click");
      await button(wrapper, open).trigger("click");
      expect(wrapper.get(id).text()).not.toContain("Unable to verify your current password.");
    },
  );

  it.each(dialogs)("says what is missing under each field of an empty $name request", async ({ overrides, id, open }) => {
    const fetchMock = stubFetch();
    const wrapper = mountWith(overrides());
    await button(wrapper, open).trigger("click");

    await wrapper.get(`${id} form`).trigger("submit");
    await flushPromises();

    const refused = wrapper.findAll(`${id} [aria-invalid="true"]`);
    expect(refused.map((control) => control.attributes("name"))).toEqual(
      wrapper.findAll(`${id} form [required]`).map((control) => control.attributes("name")),
    );
    expect(wrapper.findAll(`${id} .invalid-feedback`).map((message) => message.text())).toEqual(
      refused.map(() => "This field is required."),
    );
    expect(refused.length).toBeGreaterThan(1);
    expect(fetchMock).not.toHaveBeenCalled();
    // An edit that leaves the field empty answers nothing.
    await refused[0].trigger("input");
    expect(wrapper.findAll(`${id} .invalid-feedback`)).toHaveLength(refused.length);

    await fillDialog(wrapper, id);
    await flushPromises();
    expect(wrapper.findAll(`${id} .invalid-feedback, ${id} [aria-invalid]`)).toHaveLength(0);
    await wrapper.get(`${id} form`).trigger("submit");
    await flushPromises();
    expect(fetchMock).toHaveBeenCalled();
  });

  it("moves the manual-review warnings into the deletion dialog", async () => {
    const warning = "Manual review required because you are an organization representative.";
    const wrapper = mountWith(privacyWith([warning]));

    expect(wrapper.text()).not.toContain(warning);
    await button(wrapper, "Request deletion...").trigger("click");

    expect(wrapper.get("#delete-account-modal").text()).toContain(warning);
  });

  it("says who reads the free text, and how long it is kept", async () => {
    const deletion = mountWith(privacyWith());
    await button(deletion, "Request deletion...").trigger("click");
    const leave = mountWith(membershipWith("2027-01-10T12:00:00Z"));
    await button(leave, "Leave membership").trigger("click");

    // A deletion reason may matter for the review, so it is kept until the request closes.
    expect(deletion.get("#delete-account-modal .form-text").text()).toBe(
      "Only Astra administrators can read this. We delete it 30 days after the request is closed.",
    );
    expect(leave.get("#leave-membership-modal .form-text").text()).toBe(
      "Only Astra administrators can read this. We delete it after 30 days.",
    );
  });

  it.each([
    ["2027-01-10T12:00:00Z", "Your Mirror membership ends as soon as you confirm. It would otherwise run until Jan 10, 2027."],
    ["", "Your Mirror membership ends as soon as you confirm."],
  ])("says what leaving does to a term ending %j", async (expiresAt, sentence) => {
    const wrapper = mountWith(membershipWith(expiresAt));
    await button(wrapper, "Leave membership").trigger("click");

    const dialog = wrapper.get("#leave-membership-modal");
    expect(dialog.get(".modal-title").text()).toBe("Leave Mirror membership?");
    expect(dialog.get(".modal-body p").text()).toBe(sentence);
  });
});

describe("Agreements", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
    window.history.replaceState({}, "", "/");
  });

  const tabs = ["profile", "emails", "agreements"];

  const item = (
    cn: string,
    extra: { signed?: boolean; required?: boolean; groups?: string[]; fasGroups?: string[] } = {},
  ) => ({
    cn,
    signed: false,
    required: false,
    groups: [],
    fasGroups: extra.groups ?? [],
    ...extra,
  });

  it("lists each agreement with its state and a way to read it, but none to sign it", () => {
    const wrapper = mountWith({
      activeTab: "agreements",
      tabs,
      agreements: {
        agreement: null,
        agreements: [
          item("done", { signed: true, groups: ["packagers"] }),
          item("optional", { groups: ["infra"] }),
          item("needed", { required: true, groups: ["packagers"] }),
        ],
      },
    });
    const pane = wrapper.get('[data-settings-tab-pane="agreements"]');
    const rows = pane.findAll("li").map((row) => ({
      badge: row.get(".badge").text(),
      tone: row.get(".badge").classes().find((name) => name.startsWith("text-bg-")),
      link: row.get("a.btn").text(),
      href: row.get("a.btn").attributes("href"),
      needed: row.text().includes("Needed for"),
    }));

    expect(rows).toEqual([
      { badge: "Signed", tone: "text-bg-success", link: "View", href: "/settings/?tab=agreements&agreement=done", needed: true },
      { badge: "Not signed", tone: "text-bg-secondary", link: "Read and sign", href: "/settings/?tab=agreements&agreement=optional", needed: true },
      { badge: "Required", tone: "text-bg-danger", link: "Read and sign", href: "/settings/?tab=agreements&agreement=needed", needed: true },
    ]);
    expect(pane.find("form").exists()).toBe(false);
    expect(pane.find("button").exists()).toBe(false);
  });

  it.each(["list", "detail"])("links only the groups that have a page (%s)", (view) => {
    const cla = item("cla", { groups: ["docs", "ipausers"], fasGroups: ["docs"] });
    const wrapper = mountWith({
      activeTab: "agreements",
      tabs,
      agreements: { agreement: view === "detail" ? { ...cla, descriptionHtml: "Terms" } : null, agreements: [cla] },
    });
    const pane = wrapper.get('[data-settings-tab-pane="agreements"]');

    expect(pane.text()).toContain("docs, ipausers");
    expect(pane.findAll('a[href*="group"]').map((link) => link.text())).toEqual(["docs"]);
  });

  it("signs from the agreement's page and returns to where the person came from", async () => {
    window.history.replaceState({}, "", "/settings/?tab=agreements&agreement=cla&return=%2Fmembership%2Frequest%2F");
    const assign = vi.fn();
    const originalLocation = window.location;
    Object.defineProperty(window, "location", { configurable: true, value: { ...originalLocation, search: originalLocation.search, origin: originalLocation.origin, assign } });
    const fetchMock = stubFetch([{ ok: true, already_signed: false }]);
    const wrapper = mountWith({
      activeTab: "agreements",
      tabs,
      agreements: { agreement: { ...item("cla"), descriptionHtml: "Terms" }, agreements: [item("cla")] },
    });

    await wrapper.get('[data-settings-tab-pane="agreements"] form').trigger("submit");
    await flushPromises();
    Object.defineProperty(window, "location", { configurable: true, value: originalLocation });

    expect(postedBody(fetchMock).get("cn")).toBe("cla");
    expect(assign).toHaveBeenCalledWith(new URL("/membership/request/", originalLocation.origin).href);
  });
});

describe("Settings two-factor setup", () => {
  const otpUri = "otpauth://totp/Phone?secret=SECRET123";
  const enrollment = { ok: true, otp_uri: otpUri, otp_qr_png_b64: "UVJEQVRB" };
  const warning = "This turns on two-factor authentication for good. You can replace your authenticator later, but not go back to password only.";

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
    Reflect.deleteProperty(document, "execCommand");
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  /** Open both dialogs in turn; `disabled` describes the tokens the user already has. */
  async function enroll(disabled: boolean[] = []) {
    stubFetch([enrollment]);
    const otpTokens = disabled.map((value, index) => ({ description: `Token ${index}`, uniqueId: `token-${index}`, disabled: value }));
    const wrapper = mountWith({ activeTab: "security", security: { ...buildPayload().security, otpTokens } });
    await wrapper.get('button[title="Add a new OTP token"]').trigger("click");
    const first = {
      title: wrapper.get("#add-token-modal .modal-title").text(),
      warned: wrapper.get("#add-token-modal").text().includes(warning),
    };
    await wrapper.get("#add-token-modal form").trigger("submit");
    await flushPromises();
    return { wrapper, first, modal: wrapper.get("#otp-modal") };
  }

  function copyButton(modal: Awaited<ReturnType<typeof enroll>>["modal"]) {
    return modal.findAll("button").find((button) => button.text() === "Copy setup link")!;
  }

  it("shows the QR code at once, with both steps and no setup link on screen", async () => {
    const { modal, first } = await enroll();

    expect(first.title).toBe("Add an authenticator");
    expect(modal.get(".modal-title").text()).toBe("Add an authenticator");
    expect(modal.get("img").attributes("src")).toBe("data:image/png;base64,UVJEQVRB");
    for (const words of ["1. Scan this code", "Use an authenticator app such as FreeOTP or Aegis.", "Cannot scan it?", "2. Enter the 6-digit code it shows"]) {
      expect(modal.text()).toContain(words);
    }
    expect(modal.text()).not.toContain("Reveal");
    expect(modal.html()).not.toContain("SECRET123");
  });

  it("warns that the first token turns two-factor on for good", async () => {
    const { modal, first } = await enroll();

    expect(first.warned).toBe(true);
    expect(modal.get(".alert-warning").text()).toBe(warning);
    expect(modal.get('button[type="submit"]').text()).toBe("Turn on two-factor");
  });

  // Login asks for a code only while a token is enabled, so disabled ones leave it to be turned on.
  it("warns again when every token the user has is disabled", async () => {
    const { modal, first } = await enroll([true]);

    expect(first.warned).toBe(true);
    expect(modal.get('button[type="submit"]').text()).toBe("Turn on two-factor");
  });

  it("does not warn someone who already has a token", async () => {
    const { wrapper, modal, first } = await enroll([false, true]);

    expect(first.warned).toBe(false);
    expect(wrapper.text()).not.toContain(warning);
    expect(modal.get('button[type="submit"]').text()).toBe("Add authenticator");
  });

  /** Open the confirmation dialog of the first token offering `action`. */
  async function askTokenAction(action: "Enable" | "Disable" | "Delete", disabled: boolean[]) {
    const otpTokens = disabled.map((value, index) => ({ description: `Token ${index}`, uniqueId: `token-${index}`, disabled: value }));
    const wrapper = mountWith({ activeTab: "security", security: { ...buildPayload().security, otpTokens } });
    await wrapper.get(`button[title="${action} this token"]`).trigger("click");
    return wrapper.get("#otp-token-action-modal");
  }

  it("warns that enabling a token while none is enabled turns two-factor on for good", async () => {
    const modal = await askTokenAction("Enable", [true, true]);

    expect(modal.get(".alert-warning").text()).toBe(warning);
  });

  it("asks for the code of the authenticator that would be needed at the next login", async () => {
    const fetchMock = stubFetch([{ ok: false, errors: { otp: ["That code is wrong or has expired. Enter the current one."] } }, 400]);
    const security = { ...buildPayload().security, otpTokens: [{ description: "Phone", uniqueId: "token-1", disabled: true }] };
    const wrapper = mountWith({ activeTab: "security", security });
    await wrapper.get('button[title="Enable this token"]').trigger("click");
    const modal = wrapper.get("#otp-token-action-modal");
    const input = modal.get('input[name="otp"]');

    expect(modal.text()).toContain("Enter the 6-digit code this authenticator shows");
    expect(modal.text()).not.toContain("Enter your current OTP");
    expect(input.element.closest(".mb-3")!.querySelector(".form-required-indicator")).not.toBeNull();
    expect(input.attributes("inputmode")).toBe("numeric");
    expect(modal.get('button[type="submit"]').text()).toBe("Turn on two-factor");

    await input.setValue("000000");
    await modal.get("form").trigger("submit");
    await flushPromises();

    expect(postedBody(fetchMock).get("otp")).toBe("000000");
    expect(input.classes()).toContain("is-invalid");
    expect(modal.get(".invalid-feedback").text()).toBe("That code is wrong or has expired. Enter the current one.");
  });

  it("shows the tokens as they are now after an enable fails", async () => {
    const error = "The code could not be confirmed, so the token may now be on.";
    const fetchMock = stubFetch([{ ok: false, error }, 502]);
    const security = { ...buildPayload().security, otpTokens: [{ description: "Phone", uniqueId: "token-1", disabled: true }] };
    const wrapper = mountWith({ activeTab: "security", security });
    await wrapper.get('button[title="Enable this token"]').trigger("click");

    await wrapper.get("#otp-token-action-modal form").trigger("submit");
    await flushPromises();

    expect(wrapper.find("#otp-token-action-modal").exists()).toBe(false);
    expect(wrapper.get('[data-settings-tab-pane="security"] [data-settings-notices]').text()).toContain(error);
    // The list is the refetched one.
    expect(fetchMock.mock.calls.at(-1)![1]?.method ?? "GET").toBe("GET");
    expect(wrapper.text()).toContain("Key");
    expect(wrapper.find('button[title="Enable this token"]').exists()).toBe(false);
  });

  it("asks for the current OTP as before when another token is enabled", async () => {
    const modal = await askTokenAction("Enable", [false, true]);

    expect(modal.text()).toContain("Enter your current OTP.");
    expect(modal.text()).not.toContain("6-digit code");
    expect(modal.get('button[type="submit"]').text()).toBe("Enable");
  });

  it.each([
    ["deleting a token while none is enabled", "Delete", [true]],
  ] as const)("does not warn about %s", async (_case, action, disabled) => {
    const modal = await askTokenAction(action, [...disabled]);

    expect(modal.text()).not.toContain(warning);
  });

  it("limits the token name as the server does and shows its error there", async () => {
    stubFetch([{ ok: false, errors: { description: ["Ensure this value is short enough."] } }, 400]);
    const security = buildPayload().security;
    security.otpAdd.form.fields[0].attrs.maxlength = "100";
    const wrapper = mountWith({ activeTab: "security", security });
    await wrapper.get('button[title="Add a new OTP token"]').trigger("click");
    const input = wrapper.get('#add-token-modal input[name="add-description"]');

    expect(input.attributes("maxlength")).toBe("100");

    await wrapper.get("#add-token-modal form").trigger("submit");
    await flushPromises();

    expect(input.classes()).toContain("is-invalid");
    expect(wrapper.get("#add-token-modal .invalid-feedback").text()).toBe("Ensure this value is short enough.");

    // A dialog opened again shows none of the last attempt's messages.
    await wrapper.get('#add-token-modal button[aria-label="Close"]').trigger("click");
    await wrapper.get('button[title="Add a new OTP token"]').trigger("click");

    expect(wrapper.find("#add-token-modal .invalid-feedback").exists()).toBe(false);
  });

  it("copies the setup link without leaving it anywhere else", async () => {
    const writeText = vi.fn(async () => {});
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    const logs = (["log", "info", "warn", "error", "debug"] as const).map((level) => vi.spyOn(console, level));
    const { modal } = await enroll();

    await copyButton(modal).trigger("click");
    await flushPromises();

    expect(writeText).toHaveBeenCalledWith(otpUri);
    expect(modal.text()).toContain("Setup link copied.");
    expect(modal.html()).not.toContain("SECRET123");
    expect(JSON.stringify(logs.flatMap((log) => log.mock.calls))).not.toContain("SECRET123");
    expect(JSON.stringify([{ ...window.localStorage }, { ...window.sessionStorage }, window.location.href])).not.toContain("SECRET123");
  });

  it("shows the setup link to select when the clipboard is unavailable", async () => {
    vi.stubGlobal("navigator", {});
    document.execCommand = vi.fn(() => false);
    const { wrapper, modal } = await enroll();

    await copyButton(modal).trigger("click");
    await flushPromises();

    const link = modal.get<HTMLInputElement>("input[readonly]");
    expect(link.element.value).toBe(otpUri);
    expect(modal.text()).not.toContain("Setup link copied.");

    await modal.findAll("button").find((button) => button.text() === "Cancel")!.trigger("click");

    expect(wrapper.find("#otp-modal").exists()).toBe(false);
    expect([...document.querySelectorAll("input")].map((input) => input.value)).not.toContain(otpUri);
    expect(wrapper.html()).not.toContain("UVJEQVRB");  });
});

describe("Settings password rules", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
  });

  function newPasswordHelp(attrs: Record<string, string>): string {
    const passwordForm = form(
      ["current_password", "new_password", "confirm_new_password"].map((name) => field(name, "password", { attrs })),
    );
    const wrapper = mountWith({ activeTab: "security", security: { ...buildPayload().security, password: { form: passwordForm } } });
    return wrapper.get("#id_new_password").element.parentElement!.querySelector(".form-text")!.textContent!.trim();
  }

  it("states the rules under the new password, with the length the server enforces", () => {
    expect(newPasswordHelp({ minlength: "12" })).toBe("At least 12 characters. Not only numbers, not a common password.");
  });

  it("names no length when the server has none", () => {
    expect(newPasswordHelp({})).toBe("Not only numbers, not a common password.");  });
});

describe("Settings email addresses", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
    window.history.replaceState({}, "", "/");
  });

  it("says under the field which address is waiting and which one is used meanwhile", () => {
    const wrapper = mountWith({
      emails: {
        ...buildPayload().emails,
        pending: [
          { attr: "mail", address: "<b>new</b>@example.test", current: "alice@example.org" },
          { attr: "fasRHBZEmail", address: "bugs@example.test", current: "" },
        ],
      },
    });

    const mail = wrapper.get('[data-pending-email="mail"]');
    expect(mail.get("strong").text()).toBe("Confirm <b>new</b>@example.test");
    expect(mail.find("b").exists()).toBe(false);
    expect(mail.text()).toContain("We sent a link to that address. Until you open it, we keep using alice@example.org.");
    // There is no Bugzilla address in use to name.
    const bugzilla = wrapper.get('[data-pending-email="fasRHBZEmail"]');
    expect(bugzilla.text()).toContain("Confirm bugs@example.test");
    expect(bugzilla.text()).not.toContain("keep using");
  });

  it("shows the waiting address as soon as the save that asked for it is reported", async () => {
    const fetchMock = stubFetch([{ ok: true, changed: false, skipped_fields: [], validation_sent: true }]);
    fetchMock.detail.emails = {
      form: apiForm(apiField("mail", "email", "alice@example.org")),
      email_is_blacklisted: false,
      pending: [{ attr: "mail", address: "new@example.test" }],
    };
    const wrapper = mountWith({});

    await wrapper.get('[data-settings-tab-pane="emails"] form').trigger("submit");
    await flushPromises();

    expect(wrapper.get('[data-pending-email="mail"]').text()).toContain("we keep using alice@example.org.");
  });

});

describe("Settings saving, avatar and account state", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
    window.history.replaceState({}, "", "/");
  });

  const pane = (wrapper: ReturnType<typeof mountWith>, tab: string) => wrapper.get(`[data-settings-tab-pane="${tab}"]`);

  async function submitPane(wrapper: ReturnType<typeof mountWith>, tab: string): Promise<void> {
    await pane(wrapper, tab).get("form").trigger("submit");
    await flushPromises();
  }

  it("saves the keys through their own endpoint, one per line, and names what FreeIPA refused", async () => {
    const fetchMock = stubFetch([{ ok: true, changed: true, skipped_fields: ["ipasshpubkey"] }]);
    const wrapper = mountWith({
      activeTab: "keys",
      keys: { form: form([field("fasGPGKeyId", "textarea", { value: "0123456789ABCDEF" }), field("ipasshpubkey", "textarea")]) },
    });

    await pane(wrapper, "keys").get('button[title="Add another SSH key"]').trigger("click");
    await pane(wrapper, "keys").get("textarea[aria-label='SSH public keys']").setValue("ssh-ed25519 AAAA alice");
    await submitPane(wrapper, "keys");

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/keys");
    expect(postedBody(fetchMock).get("fasGPGKeyId")).toBe("0123456789ABCDEF");
    expect(postedBody(fetchMock).get("ipasshpubkey")).toBe("ssh-ed25519 AAAA alice");
    expect(pane(wrapper, "keys").text()).toContain("Keys saved.");
    expect(pane(wrapper, "keys").text()).toContain("Saved, but 'SSH public keys' can't be changed here.");
  });

  it("says so when a save changed nothing", async () => {
    stubFetch([{ ok: true, changed: false, skipped_fields: [] }]);
    const wrapper = mountWith({ activeTab: "profile" });

    await submitPane(wrapper, "profile");

    expect(pane(wrapper, "profile").text()).toContain("No changes to save.");
    expect(pane(wrapper, "profile").text()).not.toContain("Profile saved.");
  });

  it("keeps the agreement and highlight the page was opened with when it refetches", async () => {
    window.history.replaceState({}, "", "/settings/?tab=profile&agreement=cla&highlight=country_code&other=1");
    const fetchMock = stubFetch([{ ok: true, changed: true, skipped_fields: [] }]);
    const wrapper = mountWith({ activeTab: "profile" });

    await submitPane(wrapper, "profile");

    expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/settings/detail?agreement=cla&highlight=country_code&tab=profile");
  });

  async function openLocalAvatar() {
    const wrapper = mountWith({ activeTab: "profile", profile: { ...buildPayload().profile, avatarProvider: "local" } });
    await wrapper.get('button[title="Update your avatar"]').trigger("click");
    await wrapper.get('button[title="Remove uploaded avatar"]').trigger("click");
    await flushPromises();
    return wrapper;
  }

  it("deletes a local avatar and closes the dialog", async () => {
    const fetchMock = stubFetch([{ ok: true }]);
    const wrapper = await openLocalAvatar();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/avatar/delete");
    expect(fetchMock.mock.calls[0][1]?.method).toBe("POST");
    expect(wrapper.find("#avatar-modal").exists()).toBe(false);
    expect(pane(wrapper, "profile").text()).toContain("Avatar deleted.");
  });

  it("keeps the avatar dialog open with the reason when the delete is refused", async () => {
    stubFetch([{ ok: false, error: "Failed to delete avatar." }, 500]);
    const wrapper = await openLocalAvatar();

    expect(wrapper.get("#avatar-modal").text()).toContain("Failed to delete avatar.");
    expect(wrapper.text()).not.toContain("Avatar deleted.");
  });

  it.each([
    ["sn", "profile", "text"],
    ["fasPronoun", "profile", "text"],
    ["country_code", "profile", "select"],
    ["fasGitHubUsername", "socials", "text"],
    ["fasGitLabUsername", "socials", "text"],
  ] as const)("marks an edit of %s as unsaved", async (name, tab, widget) => {
    const options = widget === "select" ? [{ value: "", label: "-" }, { value: "ES", label: "Spain" }] : undefined;
    const fields = form([field(name, widget, { options })]);
    const wrapper = mountWith(tab === "profile"
      ? { profile: { ...buildPayload().profile, form: fields } }
      : { socials: { ...socialsWith(), form: fields } });

    await wrapper.get(`#id_${name}`).setValue("ES");

    expect(wrapper.findAll("[data-settings-unsaved]").map((dot) => dot.element.closest("a")?.getAttribute("data-settings-tab"))).toEqual([tab]);
  });

  it("shows the first option, saved as such, for a stored value the choices lack", () => {
    const wrapper = mountWith({
      activeTab: "profile",
      profile: {
        ...buildPayload().profile,
        form: form([field("country_code", "select", { value: "ZZ", options: [{ value: "", label: "Select a country..." }, { value: "ES", label: "Spain" }] })]),
      },
    });

    expect(wrapper.get<HTMLSelectElement>("#id_country_code").element.selectedIndex).toBe(0);
    expect(wrapper.find("[data-settings-unsaved]").exists()).toBe(false);
  });

  const tokens = (): SettingsPayload["security"] => ({
    ...buildPayload().security,
    otpTokens: [{ description: "Phone", uniqueId: "token-1", disabled: false }, { description: "", uniqueId: "token-2", disabled: true }],
  });

  it("drops an abandoned token rename", async () => {
    const wrapper = mountWith({ activeTab: "security", security: tokens() });

    await wrapper.get('button[aria-label="Rename token Phone"]').trigger("click");
    await wrapper.get('.otp-rename-form input[name="description"]').setValue("Tablet");
    expect(wrapper.find("[data-settings-unsaved]").exists()).toBe(true);
    await wrapper.get('button[title="Cancel renaming this token"]').trigger("click");

    expect(wrapper.find(".otp-rename-form").exists()).toBe(false);
    expect(wrapper.find("[data-settings-unsaved]").exists()).toBe(false);
    expect(wrapper.get("[data-role=token-description]").text()).toBe("Phone");
  });

  it("says why a token rename was refused and keeps what was typed", async () => {
    stubFetch([{ ok: false, errors: { description: ["Ensure this value has at most 64 characters."] } }, 400]);
    const wrapper = mountWith({ activeTab: "security", security: tokens() });

    await wrapper.get('button[aria-label="Rename token Phone"]').trigger("click");
    await wrapper.get('.otp-rename-form input[name="description"]').setValue("Tablet");
    await wrapper.get(".otp-rename-form").trigger("submit");
    await flushPromises();

    expect(pane(wrapper, "security").text()).toContain("Ensure this value has at most 64 characters.");
    expect(wrapper.get<HTMLInputElement>('.otp-rename-form input[name="description"]').element.value).toBe("Tablet");
  });

  it("closes a token action dialog from its header too", async () => {
    const wrapper = mountWith({ activeTab: "security", security: tokens() });

    await wrapper.get('button[aria-label="Enable token token-2"]').trigger("click");
    await wrapper.get('#otp-token-action-modal button[aria-label="Close"]').trigger("click");

    expect(wrapper.find("#otp-token-action-modal").exists()).toBe(false);
  });

  it.each([
    ["pending_review", "Under review", true, "You can cancel it here"],
    ["pending_privilege_check", "Under review", true, "You can cancel it here"],
    ["approved", "Approved", false, "already in progress"],
  ])("offers cancelling a %s deletion request only while it is under review", (status, label, cancellable, words) => {
    const wrapper = mountWith({
      activeTab: "privacy",
      privacy: { ...buildPayload().privacy, activeDeletionRequest: { status }, accountDeletionForm: form() },
    });
    const privacy = pane(wrapper, "privacy");

    expect(privacy.text()).toContain(`status is ${label}.`);
    expect(privacy.text()).toContain(words);
    // The member never reads the committee's word.
    expect(privacy.text()).not.toMatch(/pending/i);
    expect(privacy.findAll("button").some((button) => button.text() === "Cancel deletion request")).toBe(cancellable);
    expect(privacy.text()).not.toContain("Request deletion...");
  });

  it("says when the agreement being signed was already signed", async () => {
    stubFetch([{ ok: true, already_signed: true }]);
    const wrapper = mountWith({
      activeTab: "agreements",
      tabs: ["profile", "agreements"],
      agreements: { agreement: { cn: "cla", descriptionHtml: "Terms", groups: [], fasGroups: [], signed: false, required: false }, agreements: [] },
    });

    await submitPane(wrapper, "agreements");

    expect(wrapper.text()).toContain("You have already signed this agreement.");
    expect(wrapper.text()).not.toContain("Agreement signed.");
  });

  it("lists the membership history with what happened", () => {
    const wrapper = mountWith({
      activeTab: "membership",
      membership: {
        reasonRetentionDays: 30,
        activeMemberships: [],
        history: [{ membershipTypeName: "Contributor", createdAt: "2026-03-06T12:00:00Z", action: "expiry_changed", endedByMember: false, hasRequest: true }],
      },
    });
    const [, history] = pane(wrapper, "membership").findAll(".card");

    expect(history.text()).toContain("Contributor");
    expect(history.text()).toContain("Mar 6, 2026");
    expect(history.text()).not.toContain("No membership history");
    expect(history.text()).not.toContain("expiry_changed");
  });

  it("words the member's own exit and withdrawal as theirs", () => {
    const entry = { membershipTypeName: "Contributor", createdAt: "2026-03-06T12:00:00Z", hasRequest: true };
    const wrapper = mountWith({
      activeTab: "membership",
      membership: {
        reasonRetentionDays: 30,
        activeMemberships: [],
        history: [
          { ...entry, action: "terminated", endedByMember: true },
          { ...entry, action: "terminated", endedByMember: false },
          { ...entry, action: "rescinded", endedByMember: false },
        ],
      },
    });
    const [, history] = pane(wrapper, "membership").findAll(".card");
    const [left, ended, withdrawn] = history.findAll("li");

    expect(left.text()).toContain("You left on Mar 6, 2026");
    expect(left.text()).not.toContain("Terminated");
    expect(ended.text()).toContain("Terminated");
    expect(withdrawn.text()).toContain("Request withdrawn");
  });
});
