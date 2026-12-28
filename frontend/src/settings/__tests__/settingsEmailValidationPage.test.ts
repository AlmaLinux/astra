import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import SettingsEmailValidationPage from "../SettingsEmailValidationPage.vue";
import type { SettingsEmailValidationBootstrap } from "../types";

const bootstrap: SettingsEmailValidationBootstrap = {
  detailUrl: "/api/v1/settings/emails/validate/detail",
  submitUrl: "/api/v1/settings/emails/validate",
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

const detailPayload = {
  email: "new@example.org",
  email_type: "primary",
};

function jsonResponse(body: object, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

/** Answers the detail GET with `detail` and every POST with `post`. */
function stubFetch(detail: Response, post: Response = jsonResponse({ ok: true })) {
  const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => (init?.method === "POST" ? post : detail));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("SettingsEmailValidationPage", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/settings/emails/validate/?token=abc");
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    window.history.replaceState({}, "", "/");
  });

  it("shows a loading state, then the confirmation page loaded from the detail API", async () => {
    const fetchMock = stubFetch(jsonResponse(detailPayload));
    const wrapper = mount(SettingsEmailValidationPage, { props: { bootstrap } });

    expect(wrapper.text()).toContain("Loading email validation...");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledWith("/api/v1/settings/emails/validate/detail?token=abc", expect.anything());
    expect(wrapper.get(".card-title").text()).toBe("Confirm email address change");
    expect(wrapper.text()).toContain("new@example.org");
    expect(wrapper.text()).toContain("Email address");
    // The page is one confirmation, not a part of the Settings sections.
    expect(wrapper.find("[data-settings-tab]").exists()).toBe(false);
    expect(wrapper.find('.card-footer a[href="/settings/?tab=emails"]').text()).toContain("Cancel");
  });

  it("shows the detail API's error for an unusable link instead of the confirmation", async () => {
    stubFetch(jsonResponse({ ok: false, error: "This token does not belong to you." }, 403));
    const wrapper = mount(SettingsEmailValidationPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("This token does not belong to you.");
    expect(wrapper.find("form").exists()).toBe(false);
    expect(wrapper.get('a[href="/settings/?tab=emails"]').text()).toContain("Back to email settings");
  });

  it("confirms the change by posting the token to the API and then reports success", async () => {
    const fetchMock = stubFetch(jsonResponse(detailPayload));
    const wrapper = mount(SettingsEmailValidationPage, { props: { bootstrap } });
    await flushPromises();

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    const [url, init] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(url).toBe("/api/v1/settings/emails/validate");
    expect(init.method).toBe("POST");
    expect((init.body as FormData).get("token")).toBe("abc");
    expect(wrapper.text()).toContain("Your email address has been validated.");
    expect(wrapper.find('button[type="submit"]').exists()).toBe(false);
    expect(wrapper.get('.card-footer a[href="/settings/?tab=emails"]').text()).toContain("Back to email settings");
  });

  it("names the Bugzilla address as such, and asks about the link even without a token", async () => {
    window.history.replaceState({}, "", "/settings/emails/validate/");
    const fetchMock = stubFetch(jsonResponse({ email: "bugs@example.org", email_type: "bugzilla" }));
    const wrapper = mount(SettingsEmailValidationPage, { props: { bootstrap } });
    await flushPromises();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/settings/emails/validate/detail?token=");
    expect(wrapper.text()).toContain("update your Red Hat Bugzilla email to bugs@example.org");
  });

  it("shows the API error when the token can no longer be used", async () => {
    stubFetch(
      jsonResponse(detailPayload),
      jsonResponse({ ok: false, error: "This validation link is no longer valid. Please request a new validation email." }, 400),
    );
    const wrapper = mount(SettingsEmailValidationPage, { props: { bootstrap } });
    await flushPromises();

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toContain("This validation link is no longer valid.");
    expect(wrapper.find('button[type="submit"]').exists()).toBe(true);
  });
});
