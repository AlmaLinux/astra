import { afterEach, describe, expect, it, vi } from "vitest";

import { mountSettingsEmailValidationPage } from "../../entrypoints/settingsEmailValidation";

function buildRoot(attributes: Record<string, string>): HTMLDivElement {
  const root = document.createElement("div");
  root.setAttribute("data-settings-email-validation-root", "");
  for (const [key, value] of Object.entries(attributes)) {
    root.setAttribute(key, value);
  }
  const routeConfig = document.createElement("script");
  routeConfig.type = "application/json";
  routeConfig.id = "settings-email-validation-route-config";
  routeConfig.textContent = JSON.stringify({
    profile_url: "/settings/?tab=profile",
    emails_url: "/settings/?tab=emails",
    keys_url: "/settings/?tab=keys",
    security_url: "/settings/?tab=security",
    privacy_url: "/settings/?tab=privacy",
    membership_url: "/settings/?tab=membership",
    agreements_url: "/settings/?tab=agreements",
    user_profile_url: "/users/alice/profile/",
    agreement_detail_url_template: "/settings/?tab=agreements&agreement=__agreement_cn__",
  });
  root.appendChild(routeConfig);
  document.body.appendChild(root);
  return root;
}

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
    const root = buildRoot(attributes);

    const app = mountSettingsEmailValidationPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-settings-email-validation-vue-root]")).not.toBeNull();
  });

  it("does not mount the email validation shell without its detail endpoint", () => {
    const { "data-settings-email-validation-detail-url": _detailUrl, ...withoutDetailUrl } = attributes;
    const root = buildRoot(withoutDetailUrl);

    expect(mountSettingsEmailValidationPage(root)).toBeNull();
  });
});
