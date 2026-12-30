import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import RegistrationActivatePage from "../RegistrationActivatePage.vue";
import RegistrationConfirmPage from "../RegistrationConfirmPage.vue";
import RegistrationPage from "../RegistrationPage.vue";
import type { RegisterActivateBootstrap, RegisterConfirmBootstrap, RegisterPageBootstrap } from "../types";

function field(name: string, widget: string, value = "", extra: Record<string, unknown> = {}) {
  return { name, id: `id_${name}`, widget, value, required: true, disabled: false, errors: [], attrs: {}, ...extra };
}

function apiForm(...fields: ReturnType<typeof field>[]) {
  return { is_bound: false, non_field_errors: [], fields };
}

type Reply = { body: object; status?: number };

function stubApi(...replies: Reply[]): ReturnType<typeof vi.fn> {
  const queue = [...replies];
  const fetchMock = vi.fn(async () => {
    const reply = queue.shift()!;
    return new Response(JSON.stringify(reply.body), { status: reply.status ?? 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function stubLocation(search = ""): { assign: ReturnType<typeof vi.fn>; reload: ReturnType<typeof vi.fn> } {
  const assign = vi.fn();
  const reload = vi.fn();
  vi.stubGlobal("location", { ...window.location, search, assign, reload });
  return { assign, reload };
}

function postedBody(fetchMock: ReturnType<typeof vi.fn>, call: number): Record<string, unknown> {
  return JSON.parse((fetchMock.mock.calls[call][1] as RequestInit).body as string);
}

const registerBootstrap: RegisterPageBootstrap = {
  apiUrl: "/api/v1/auth/register",
  loginUrl: "/login/",
  registerUrl: "/register/",
  confirmUrl: "/register/confirm/",
  csrfToken: "page-csrf",
};

const registerForm = apiForm(
  field("username", "text", "", { attrs: { autocomplete: "username" } }),
  field("first_name", "text"),
  field("last_name", "text"),
  field("email", "email", "", { attrs: { autocomplete: "email" } }),
  field("over_16", "checkbox", "on", { checked: false }),
  field("invitation_token", "hidden", "invite-token", { required: false }),
);

describe("registration pages", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("loads the register form with the invitation and keeps it on the tab links", async () => {
    const fetchMock = stubApi({ body: { registration_open: true, form: registerForm } });
    stubLocation("?invite=invite-token");
    const wrapper = mount(RegistrationPage, { props: { bootstrap: registerBootstrap } });
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/auth/register?invite=invite-token");
    expect(wrapper.text()).toContain("Step 1 of 3: Account details");
    expect(wrapper.get('a[href="/login/?invite=invite-token"]').text()).toContain("Login");
    expect(wrapper.get('a[href="/register/?invite=invite-token"]').text()).toContain("Register");
    expect(wrapper.get("#id_email").attributes("autocomplete")).toBe("email");
  });

  it("posts the registration, with the checkbox as a boolean, and goes to the confirm page", async () => {
    const fetchMock = stubApi(
      { body: { registration_open: true, form: registerForm } },
      { body: { ok: true, username: "alice" } },
    );
    const { assign } = stubLocation();
    const wrapper = mount(RegistrationPage, { props: { bootstrap: registerBootstrap } });
    await flushPromises();

    await wrapper.get("#id_username").setValue("alice");
    await wrapper.get("#id_first_name").setValue("Alice");
    await wrapper.get("#id_last_name").setValue("Smith");
    await wrapper.get("#id_email").setValue("alice@example.test");
    await wrapper.get("#id_over_16").setValue(true);
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(postedBody(fetchMock, 1)).toEqual({
      username: "alice",
      first_name: "Alice",
      last_name: "Smith",
      email: "alice@example.test",
      over_16: true,
      invitation_token: "invite-token",
    });
    expect(assign).toHaveBeenCalledWith("/register/confirm/?username=alice");
  });

  it("keeps an incomplete registration on the page and shows what is missing", async () => {
    const fetchMock = stubApi({ body: { registration_open: true, form: registerForm } });
    const { assign } = stubLocation();
    const wrapper = mount(RegistrationPage, { props: { bootstrap: registerBootstrap }, attachTo: document.body });
    await flushPromises();

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    for (const id of ["#id_username", "#id_first_name", "#id_email", "#id_over_16"]) {
      expect(wrapper.get(id).classes()).toContain("is-invalid");
    }
    expect(assign).not.toHaveBeenCalled();
  });

  it("marks only the field the server refuses, again when the next value is refused too", async () => {
    const refusal = { body: { ok: false, errors: { username: ["Already taken."] } }, status: 400 };
    stubApi({ body: { registration_open: true, form: registerForm } }, refusal, refusal);
    stubLocation();
    const wrapper = mount(RegistrationPage, { props: { bootstrap: registerBootstrap }, attachTo: document.body });
    await flushPromises();
    for (const [id, value] of [["#id_username", "alice"], ["#id_first_name", "A"], ["#id_last_name", "S"], ["#id_email", "a@example.test"]]) {
      await wrapper.get(id).setValue(value);
    }
    await wrapper.get("#id_over_16").setValue(true);
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.get("#id_username").classes()).toContain("is-invalid");
    expect(wrapper.get("#id_email").classes()).not.toContain("is-invalid");

    await wrapper.get("#id_username").setValue("alice2");
    expect(wrapper.get("#id_username").classes()).not.toContain("is-invalid");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.get("#id_username").classes()).toContain("is-invalid");
    wrapper.unmount();
  });

  it("shows the server's rejection of a registration", async () => {
    stubApi(
      { body: { registration_open: true, form: registerForm } },
      { body: { ok: false, errors: { username: ["Already taken."], __all__: ["Too many registration attempts."] } }, status: 429 },
    );
    const { assign } = stubLocation();
    const wrapper = mount(RegistrationPage, { props: { bootstrap: registerBootstrap }, attachTo: document.body });
    await flushPromises();
    for (const [id, value] of [["#id_username", "alice"], ["#id_first_name", "A"], ["#id_last_name", "S"], ["#id_email", "a@example.test"]]) {
      await wrapper.get(id).setValue(value);
    }
    await wrapper.get("#id_over_16").setValue(true);

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("Already taken.");
    expect(wrapper.text()).toContain("Too many registration attempts.");
    expect(assign).not.toHaveBeenCalled();
  });

  it("says registration is closed instead of showing the form", async () => {
    stubApi({ body: { registration_open: false, form: registerForm } });
    stubLocation();
    const wrapper = mount(RegistrationPage, { props: { bootstrap: registerBootstrap } });
    await flushPromises();

    expect(wrapper.text()).toContain("Registration is closed at the moment.");
    expect(wrapper.find("form").exists()).toBe(false);
  });

  const confirmBootstrap: RegisterConfirmBootstrap = {
    apiUrl: "/api/v1/auth/register/confirm",
    addressApiUrl: "/api/v1/auth/register/address",
    loginUrl: "/login/",
    csrfToken: "page-csrf",
  };
  const confirmPayload = { username: "alice", form: apiForm(field("username", "hidden", "alice")) };

  async function mountRegistrant(...replies: Reply[]) {
    const fetchMock = stubApi({ body: { ...confirmPayload, email: "alice@example.test" } }, ...replies);
    const location = stubLocation("?username=alice");
    const wrapper = mount(RegistrationConfirmPage, { props: { bootstrap: confirmBootstrap }, attachTo: document.body });
    await flushPromises();
    return { fetchMock, wrapper, ...location };
  }

  const button = (wrapper: ReturnType<typeof mount>, text: string) =>
    wrapper.findAll("button").find((item) => item.text() === text)!;

  it("shows the registering browser its address, and sends a correction to the address endpoint", async () => {
    const { fetchMock, wrapper, reload } = await mountRegistrant({ body: { ok: true } });
    expect(wrapper.text()).toContain("We created the account alice and sent a link to");
    expect(wrapper.text()).toContain("alice@example.test");
    expect(wrapper.find("input[type=email]").exists()).toBe(false);

    await button(wrapper, "Change address").trigger("click");
    await wrapper.get("input[type=email]").setValue("alice@example.org");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/auth/register/address?username=alice");
    expect(postedBody(fetchMock, 1)).toEqual({ email: "alice@example.org" });
    expect(reload).toHaveBeenCalled();
    wrapper.unmount();
  });

  it("keeps a refused correction on the page, with the reason at the field", async () => {
    const { fetchMock, wrapper, reload } = await mountRegistrant({
      body: { ok: false, errors: { email: ["The email address 'x@example.test' is already taken."] } },
      status: 400,
    });
    await button(wrapper, "Change address").trigger("click");

    // The current address is there to be corrected; an empty one is not sent.
    expect(wrapper.get<HTMLInputElement>("input[type=email]").element.value).toBe("alice@example.test");
    await wrapper.get("input[type=email]").setValue("");
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await wrapper.get("input[type=email]").setValue("x@example.test");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("is already taken.");
    expect(reload).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("sends the registrant's link again", async () => {
    const { fetchMock, wrapper, reload } = await mountRegistrant({ body: { ok: true } });

    await button(wrapper, "Send it again").trigger("click");
    await flushPromises();

    expect(postedBody(fetchMock, 1)).toEqual({ username: "alice" });
    expect(reload).toHaveBeenCalled();
    wrapper.unmount();
  });

  it("offers any other browser no address and no way to change one", async () => {
    stubApi({ body: confirmPayload });
    stubLocation("?username=alice");
    const wrapper = mount(RegistrationConfirmPage, { props: { bootstrap: confirmBootstrap } });
    await flushPromises();

    expect(wrapper.findAll("button").map((item) => item.text())).toEqual(["Resend email"]);
    expect(wrapper.text()).not.toContain("sent a link to");
  });

  it("loads the confirm page for the username and reloads after a resend", async () => {
    const fetchMock = stubApi(
      { body: { username: "alice", form: apiForm(field("username", "hidden", "alice")) } },
      { body: { ok: true } },
    );
    const { reload } = stubLocation("?username=alice");
    const wrapper = mount(RegistrationConfirmPage, { props: { bootstrap: confirmBootstrap } });
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/auth/register/confirm?username=alice");
    expect(wrapper.text()).toContain("Step 2 of 3: Verify your email");
    expect(wrapper.text()).toContain("We created the account for alice.");

    await wrapper.get("button").trigger("click");
    await flushPromises();

    expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/auth/register/confirm?username=alice");
    expect(postedBody(fetchMock, 1)).toEqual({ username: "alice" });
    expect(reload).toHaveBeenCalled();
  });

  it("shows a refused resend without reloading", async () => {
    stubApi(
      { body: { username: "alice", form: apiForm(field("username", "hidden", "alice")) } },
      { body: { ok: false, error: "Too many resend attempts. Please try again later." }, status: 429 },
    );
    const { reload } = stubLocation("?username=alice");
    const wrapper = mount(RegistrationConfirmPage, { props: { bootstrap: confirmBootstrap } });
    await flushPromises();

    await wrapper.get("button").trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("Too many resend attempts.");
    expect(reload).not.toHaveBeenCalled();
  });

  const activateBootstrap: RegisterActivateBootstrap = {
    apiUrl: "/api/v1/auth/register/activate",
    loginUrl: "/login/",
    startOverUrl: "/register/",
    csrfToken: "page-csrf",
  };

  it("activates the account with the link's token and goes to login", async () => {
    const fetchMock = stubApi(
      { body: { username: "alice", form: apiForm(field("password", "password"), field("password_confirm", "password")) } },
      { body: { ok: true } },
    );
    const { assign } = stubLocation("?token=abc");
    const wrapper = mount(RegistrationActivatePage, { props: { bootstrap: activateBootstrap } });
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/auth/register/activate?token=abc");
    expect(wrapper.text()).toContain("Step 3 of 3: Choose a password");
    expect(wrapper.text()).toContain("Hello alice.");

    await wrapper.get("#id_password").setValue("pw");
    await wrapper.get("#id_password_confirm").setValue("pw");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/auth/register/activate?token=abc");
    expect(postedBody(fetchMock, 1)).toEqual({ password: "pw", password_confirm: "pw" });
    expect(assign).toHaveBeenCalledWith("/login/");
  });

  it("states the password rules before anything is typed, under the password field only", async () => {
    const policy = { attrs: { minlength: "14" } };
    stubApi({
      body: {
        username: "alice",
        form: apiForm(field("password", "password", "", policy), field("password_confirm", "password", "", policy)),
      },
    });
    stubLocation("?token=abc");
    const wrapper = mount(RegistrationActivatePage, { props: { bootstrap: activateBootstrap } });
    await flushPromises();

    expect(wrapper.findAll(".form-text").map((help) => help.text())).toEqual([
      "At least 14 characters. Not only numbers, not a common password.",
    ]);
  });

  it("activates nothing while a password is missing, and stays on the page when the server refuses", async () => {
    const fetchMock = stubApi(
      { body: { username: "alice", form: apiForm(field("password", "password"), field("password_confirm", "password")) } },
      { body: { ok: false, errors: { password: ["Choose a stronger password."] } }, status: 400 },
    );
    const { assign } = stubLocation("?token=abc");
    const wrapper = mount(RegistrationActivatePage, { props: { bootstrap: activateBootstrap } });
    await flushPromises();

    await wrapper.get("#id_password").setValue("pw");
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await wrapper.get("#id_password_confirm").setValue("pw");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("Choose a stronger password.");
    expect(assign).not.toHaveBeenCalled();
  });

  it.each([
    ["register", RegistrationPage, registerBootstrap],
    ["confirm", RegistrationConfirmPage, confirmBootstrap],
  ])("says why the %s page could not be loaded", async (_name, page, bootstrap) => {
    stubApi({ body: { ok: false, error: "Not available." }, status: 500 });
    stubLocation();
    const wrapper = mount(page, { props: { bootstrap } as never });
    await flushPromises();

    expect(wrapper.get('[role="alert"]').text()).toBe("Not available.");
    expect(wrapper.find("form, button").exists()).toBe(false);
  });

  it("explains a refused activation link and offers to start over", async () => {
    stubApi({ body: { ok: false, error: "This token is no longer valid, please register again." }, status: 400 });
    stubLocation("?token=old");
    const wrapper = mount(RegistrationActivatePage, { props: { bootstrap: activateBootstrap } });
    await flushPromises();

    expect(wrapper.text()).toContain("This token is no longer valid");
    expect(wrapper.get('a[href="/register/"]').text()).toContain("Start over");
  });
});
