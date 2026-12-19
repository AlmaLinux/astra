import { afterEach, describe, expect, it, vi } from "vitest";

import { buildRoot } from "../../__tests__/helpers";
import { mountSettingsEmailValidationPage } from "../../entrypoints/settingsEmailValidation";

const routeConfig = {
  id: "settings-email-validation-route-config",
  payload: {
    profile_url: "/settings/?tab=profile",
    emails_url: "/settings/?tab=emails",
    keys_url: "/settings/?tab=keys",
    security_url: "/settings/?tab=security",
    privacy_url: "/settings/?tab=privacy",
    membership_url: "/settings/?tab=membership",
    agreements_url: "/settings/?tab=agreements",
    user_profile_url: "/users/alice/profile/",
    agreement_detail_url_template: "/settings/?tab=agreements&agreement=__agreement_cn__",
  },
};

describe("settings email validation entrypoint", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  const attributes = {
    "data-settings-email-validation-detail-url": "/api/v1/settings/emails/validate/detail",
    "data-settings-email-validation-submit-url": "/api/v1/settings/emails/validate",
    "data-settings-email-validation-username": "alice",
  };

  it("mounts the email validation shell, which loads its data from the detail API", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));
    const root = buildRoot("data-settings-email-validation-root", attributes, routeConfig);

    const app = mountSettingsEmailValidationPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-settings-email-validation-vue-root]")).not.toBeNull();
  });

  it("does not mount the email validation shell without its detail endpoint", () => {
    const { "data-settings-email-validation-detail-url": _detailUrl, ...withoutDetailUrl } = attributes;
    const root = buildRoot("data-settings-email-validation-root", withoutDetailUrl, routeConfig);

    expect(mountSettingsEmailValidationPage(root)).toBeNull();
  });
});
