import { afterEach, describe, expect, it, vi } from "vitest";

import { mountSettingsPage } from "../../entrypoints/settings";

function buildRoot(attributes: Record<string, string>, routeConfig?: object): HTMLDivElement {
  const root = document.createElement("div");
  root.setAttribute("data-settings-root", "");
  for (const [key, value] of Object.entries(attributes)) {
    root.setAttribute(key, value);
  }
  if (routeConfig) {
    const script = document.createElement("script");
    script.type = "application/json";
    script.id = "settings-route-config";
    script.textContent = JSON.stringify(routeConfig);
    root.appendChild(script);
  }
  document.body.appendChild(root);
  return root;
}

describe("settings entrypoint", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  const attributes = {
    "data-settings-api-url": "/api/v1/settings/detail",
  };
  const routeConfig = {
    profile_url: "/settings/?tab=profile",
    emails_url: "/settings/?tab=emails",
    keys_url: "/settings/?tab=keys",
    security_url: "/settings/?tab=security",
    privacy_url: "/settings/?tab=privacy",
    membership_url: "/settings/?tab=membership",
    agreements_url: "/settings/?tab=agreements",
    user_profile_url: "/users/alice/profile/",
    account_deletion_submit_url: "/api/v1/settings/account-deletion/request",
    account_deletion_cancel_url: "/api/v1/settings/account-deletion/cancel",
    otp_enable_url: "/api/v1/settings/otp/enable",
    otp_disable_url: "/api/v1/settings/otp/disable",
    otp_delete_url: "/api/v1/settings/otp/delete",
    otp_rename_url: "/api/v1/settings/otp/rename",
    membership_terminate_url_template: "/api/v1/settings/membership/__membership_type_code__/terminate",
    agreement_detail_url_template: "/settings/?tab=agreements&agreement=__agreement_cn__",
  };

  it("mounts the settings shell, which loads its data from the detail API", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));
    const root = buildRoot(attributes, routeConfig);

    const app = mountSettingsPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-settings-vue-root]")).not.toBeNull();
  });

  it("does not mount the settings shell without its route config", () => {
    expect(mountSettingsPage(buildRoot(attributes))).toBeNull();
  });
});
