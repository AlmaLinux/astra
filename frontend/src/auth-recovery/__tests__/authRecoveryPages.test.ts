import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import AccountLinkRequestPage from "../AccountLinkRequestPage.vue";
import BrowserApprovalPage from "../BrowserApprovalPage.vue";
import OtpSyncPage from "../OtpSyncPage.vue";
import PasswordExpiredPage from "../PasswordExpiredPage.vue";
import PasswordResetConfirmPage from "../PasswordResetConfirmPage.vue";
import type {
  AccountLinkRequestBootstrap,
  AuthRecoveryFormPageBootstrap,
  BrowserApprovalBootstrap,
  PasswordResetConfirmBootstrap,
} from "../types";

function field(name: string, widget: string, value = "", attrs: Record<string, string> = {}) {
  return { name, id: `id_${name}`, widget, value, required: true, disabled: false, errors: [], attrs };
}

function apiForm(...fields: ReturnType<typeof field>[]) {
  return { is_bound: false, non_field_errors: [], fields };
}

type Reply = { body: object; status?: number };

/** Answers each fetch with the next reply and records the calls. */
function stubApi(...replies: Reply[]): ReturnType<typeof vi.fn> {
  const queue = [...replies];
  const fetchMock = vi.fn(async () => {
    const reply = queue.shift()!;
    return new Response(JSON.stringify(reply.body), { status: reply.status ?? 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function stubLocation(search = ""): ReturnType<typeof vi.fn> {
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, search, assign });
  return assign;
}

function postedBody(fetchMock: ReturnType<typeof vi.fn>, call: number): Record<string, unknown> {
  return JSON.parse((fetchMock.mock.calls[call][1] as RequestInit).body as string);
}

const formBootstrap: AuthRecoveryFormPageBootstrap = {
  apiUrl: "/api/v1/auth/password-reset",
  loginUrl: "/login/",
  csrfToken: "page-csrf",
};

const resetRequestBootstrap: AccountLinkRequestBootstrap = { ...formBootstrap, purpose: "password-reset" };

const approvalBootstrap: BrowserApprovalBootstrap = {
  apiUrl: "/api/v1/auth/browser-approval/confirm",
  loginUrl: "/login/",
  requestUrl: "/browser-approval/",
  csrfToken: "page-csrf",
};

const confirmBootstrap: PasswordResetConfirmBootstrap = {
  apiUrl: "/api/v1/auth/password-reset/confirm",
  loginUrl: "/login/",
  resetUrl: "/password-reset/",
  csrfToken: "page-csrf",
};

describe("auth recovery pages", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each([
    ["reset", PasswordResetConfirmPage, confirmBootstrap, "password"],
    ["expired password", PasswordExpiredPage, formBootstrap, "new_password"],
  ])("states the password rules before anything is typed on the %s page", async (_name, page, bootstrap, name) => {
    for (const [attrs, rules] of [
      [{ minlength: "14" }, "At least 14 characters. Not only numbers, not a common password."],
      // FreeIPA's policy could not be read.
      [{}, "Not only numbers, not a common password."],
    ] as const) {
      stubApi({ body: { username: "alice", has_otp: false, form: apiForm(field(name, "password", "", { ...attrs })) } });
      stubLocation("?token=abc");
      const wrapper = mount(page, { props: { bootstrap } as never });
      await flushPromises();

      expect(wrapper.get("[data-form-field] .form-text").text()).toBe(rules);
      wrapper.unmount();
    }
  });

  it("loads the password reset request form, posts it, and goes to login", async () => {
    const fetchMock = stubApi(
      { body: { form: apiForm(field("username_or_email", "text", "", { autocomplete: "username" })) } },
      { body: { ok: true } },
    );
    const assign = stubLocation();
    const wrapper = mount(AccountLinkRequestPage, { props: { bootstrap: resetRequestBootstrap } });
    await wrapper.vm.$nextTick();
    expect(wrapper.text()).toContain("Loading password reset form");
    await flushPromises();

    expect(wrapper.text()).toContain("Reset password");
    expect(wrapper.get("#id_username_or_email").attributes("autocomplete")).toBe("username");
    expect(wrapper.get('a[href="/login/"]').text()).toContain("Back to login");

    await wrapper.get("#id_username_or_email").setValue("alice");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/auth/password-reset");
    expect(postedBody(fetchMock, 1)).toEqual({ username_or_email: "alice" });
    expect((fetchMock.mock.calls[1][1] as RequestInit).headers).toMatchObject({ "X-CSRFToken": "page-csrf" });
    expect(assign).toHaveBeenCalledWith("/login/");
  });

  it("keeps an incomplete form on the page without calling the API", async () => {
    const fetchMock = stubApi({ body: { form: apiForm(field("username_or_email", "text")) } });
    const assign = stubLocation();
    const wrapper = mount(AccountLinkRequestPage, { props: { bootstrap: resetRequestBootstrap }, attachTo: document.body });
    await flushPromises();

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(wrapper.get("#id_username_or_email").classes()).toContain("is-invalid");
    expect(assign).not.toHaveBeenCalled();
  });

  it("shows field and form-wide rejections and stays on the page", async () => {
    stubApi(
      { body: { form: apiForm(field("username_or_email", "text")) } },
      { body: { ok: false, errors: { username_or_email: ["Enter a valid value."], __all__: ["Too many attempts."] } }, status: 429 },
    );
    const assign = stubLocation();
    const wrapper = mount(AccountLinkRequestPage, { props: { bootstrap: resetRequestBootstrap } });
    await flushPromises();

    await wrapper.get("#id_username_or_email").setValue("alice");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("Enter a valid value.");
    expect(wrapper.text()).toContain("Too many attempts.");
    expect(assign).not.toHaveBeenCalled();
  });

  it("shows why the form could not be loaded", async () => {
    stubApi({ body: { ok: false, error: "Not available." }, status: 500 });
    const wrapper = mount(AccountLinkRequestPage, { props: { bootstrap: resetRequestBootstrap } });
    await flushPromises();

    expect(wrapper.get('[role="alert"]').text()).toBe("Not available.");
    expect(wrapper.find("form").exists()).toBe(false);
  });

  it("names the link's account and approves the browser only when the button is pressed", async () => {
    const fetchMock = stubApi({ body: { username: "alice" } }, { body: { ok: true } });
    const assign = stubLocation("?token=the-token");
    const wrapper = mount(BrowserApprovalPage, { props: { bootstrap: approvalBootstrap } });
    await flushPromises();

    expect(wrapper.text()).toContain("alice");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await wrapper.get("button").trigger("click");
    await flushPromises();

    const [url, init] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(url).toBe("/api/v1/auth/browser-approval/confirm?token=the-token");
    expect(init.method).toBe("POST");
    expect(init.headers).toMatchObject({ "X-CSRFToken": "page-csrf" });
    expect(assign).toHaveBeenCalledWith("/login/");
  });

  it("explains a refused approval link and offers a new one", async () => {
    stubApi({ body: { ok: false, error: "This link is invalid or has expired." }, status: 400 });
    stubLocation("?token=old");
    const wrapper = mount(BrowserApprovalPage, { props: { bootstrap: approvalBootstrap } });
    await flushPromises();

    expect(wrapper.get('[role="alert"]').text()).toBe("This link is invalid or has expired.");
    expect(wrapper.find('a[href="/browser-approval/"]').exists()).toBe(true);
    expect(wrapper.find("button").exists()).toBe(false);
  });

  it("stays on the page when the approval is rejected", async () => {
    stubApi({ body: { username: "alice" } }, { body: { ok: false, error: "Too many attempts." }, status: 429 });
    const assign = stubLocation("?token=the-token");
    const wrapper = mount(BrowserApprovalPage, { props: { bootstrap: approvalBootstrap } });
    await flushPromises();

    await wrapper.get("button").trigger("click");
    await flushPromises();

    expect(wrapper.get('[role="alert"]').text()).toBe("Too many attempts.");
    expect(assign).not.toHaveBeenCalled();
  });

  it("prefills the password expired form and posts it", async () => {
    const fetchMock = stubApi(
      { body: { form: apiForm(field("username", "text", "alice"), field("current_password", "password"), field("otp", "text"), field("new_password", "password"), field("confirm_new_password", "password")) } },
      { body: { ok: true } },
    );
    const assign = stubLocation();
    const wrapper = mount(PasswordExpiredPage, { props: { bootstrap: { ...formBootstrap, apiUrl: "/api/v1/auth/password-expired" } } });
    await flushPromises();

    expect(wrapper.text()).toContain("You must change your password");
    expect((wrapper.get("#id_username").element as HTMLInputElement).value).toBe("alice");

    await wrapper.get("#id_current_password").setValue("old");
    await wrapper.get("#id_new_password").setValue("new-secret");
    await wrapper.get("#id_confirm_new_password").setValue("new-secret");
    await wrapper.get("#id_otp").setValue("123456");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(postedBody(fetchMock, 1)).toEqual({
      username: "alice",
      current_password: "old",
      otp: "123456",
      new_password: "new-secret",
      confirm_new_password: "new-secret",
    });
    expect(assign).toHaveBeenCalledWith("/login/");
  });

  const syncForm = () => apiForm(
    field("username", "text"),
    field("password", "password"),
    field("first_code", "text"),
    field("second_code", "text"),
    { ...field("token", "text"), required: false },
  );
  const syncBootstrap = { ...formBootstrap, apiUrl: "/api/v1/auth/otp/sync" };

  async function fillSyncForm(wrapper: ReturnType<typeof mount>): Promise<void> {
    await wrapper.get("#id_username").setValue("alice");
    await wrapper.get("#id_password").setValue("secret");
    await wrapper.get("#id_first_code").setValue("111111");
    await wrapper.get("#id_second_code").setValue("222222");
    await wrapper.get("form").trigger("submit");
    await flushPromises();
  }

  it("syncs a token with two codes, without a token ID, and goes to login", async () => {
    const fetchMock = stubApi({ body: { form: syncForm() } }, { body: { ok: true } });
    const assign = stubLocation();
    const wrapper = mount(OtpSyncPage, { props: { bootstrap: syncBootstrap } });
    await flushPromises();

    await wrapper.get("form").trigger("submit");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await fillSyncForm(wrapper);

    expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/auth/otp/sync");
    expect(postedBody(fetchMock, 1)).toEqual({
      username: "alice", password: "secret", first_code: "111111", second_code: "222222", token: "",
    });
    expect(assign).toHaveBeenCalledWith("/login/");
  });

  it("stays on the OTP sync page when the codes are refused", async () => {
    stubApi(
      { body: { form: syncForm() } },
      { body: { ok: false, errors: { __all__: ["The username, password or token codes are not correct."] } }, status: 400 },
    );
    const assign = stubLocation();
    const wrapper = mount(OtpSyncPage, { props: { bootstrap: syncBootstrap } });
    await flushPromises();

    await fillSyncForm(wrapper);

    expect(wrapper.text()).toContain("token codes are not correct");
    expect(assign).not.toHaveBeenCalled();
  });

  it("loads the confirm form for the link's token and reissues the token after a failed attempt", async () => {
    const fetchMock = stubApi(
      { body: { username: "alice", has_otp: true, form: apiForm(field("password", "password"), field("password_confirm", "password"), field("otp", "text")) } },
      { body: { ok: false, errors: { otp: ["Incorrect value."] }, token: "fresh-token" }, status: 400 },
      { body: { ok: true } },
    );
    const assign = stubLocation("?token=first-token");
    const wrapper = mount(PasswordResetConfirmPage, { props: { bootstrap: confirmBootstrap } });
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/auth/password-reset/confirm?token=first-token");
    expect(wrapper.text()).toContain("Choose a new password for alice.");
    expect(wrapper.text()).toContain("Required because two-factor authentication is enabled");

    await wrapper.get("#id_password").setValue("pw");
    await wrapper.get("#id_password_confirm").setValue("pw");
    await wrapper.get("#id_otp").setValue("000000");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/auth/password-reset/confirm?token=first-token");
    expect(wrapper.text()).toContain("Incorrect value.");

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[2][0]).toBe("/api/v1/auth/password-reset/confirm?token=fresh-token");
    expect(assign).toHaveBeenCalledWith("/login/");
  });

  const expiredBootstrap = { ...formBootstrap, apiUrl: "/api/v1/auth/password-expired" };

  it("changes no expired password while a value is missing, and stays on the page when refused", async () => {
    const fetchMock = stubApi(
      { body: { form: apiForm(field("username", "text", "alice"), field("new_password", "password")) } },
      { body: { ok: false, errors: { __all__: ["The current password is wrong."] } }, status: 400 },
    );
    const assign = stubLocation();
    const wrapper = mount(PasswordExpiredPage, { props: { bootstrap: expiredBootstrap } });
    await flushPromises();

    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await wrapper.get("#id_new_password").setValue("new-secret");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("The current password is wrong.");
    expect(assign).not.toHaveBeenCalled();
  });

  it.each([
    ["password expired", PasswordExpiredPage],
    ["OTP sync", OtpSyncPage],
  ])("says why the %s form could not be loaded", async (_name, page) => {
    stubApi({ body: { ok: false, error: "Not available." }, status: 500 });
    const wrapper = mount(page, { props: { bootstrap: expiredBootstrap } });
    await flushPromises();

    expect(wrapper.get('[role="alert"]').text()).toBe("Not available.");
    expect(wrapper.find("form").exists()).toBe(false);
  });

  it("keeps the link for a retry when a failure brings no new one", async () => {
    const fetchMock = stubApi(
      { body: { username: "alice", has_otp: false, form: apiForm(field("password", "password"), { ...field("otp", "text"), required: false }) } },
      { body: {}, status: 500 },
      { body: { ok: true } },
    );
    const assign = stubLocation("?token=first-token");
    const wrapper = mount(PasswordResetConfirmPage, { props: { bootstrap: confirmBootstrap } });
    await flushPromises();

    expect(wrapper.text()).toContain("Only required if your account has two-factor authentication enabled.");

    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await wrapper.get("#id_password").setValue("pw");
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect(assign).not.toHaveBeenCalled();

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[2][0]).toBe("/api/v1/auth/password-reset/confirm?token=first-token");
    expect(assign).toHaveBeenCalledWith("/login/");
  });

  it("explains a refused link and offers a new one", async () => {
    stubApi({ body: { ok: false, error: "This password reset link has expired. Please request a new one." }, status: 400 });
    stubLocation("?token=old");
    const wrapper = mount(PasswordResetConfirmPage, { props: { bootstrap: confirmBootstrap } });
    await flushPromises();

    expect(wrapper.text()).toContain("This password reset link has expired.");
    expect(wrapper.find('a[href="/password-reset/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/login/"]').exists()).toBe(true);
  });
});
