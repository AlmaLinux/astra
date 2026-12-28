import { afterEach, describe, expect, it, vi } from "vitest";

import { buildRoot } from "../../__tests__/helpers";
import { mountSettingsPage } from "../../entrypoints/settings";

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
    socials_url: "/settings/?tab=socials",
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
    const root = buildRoot("data-settings-root", attributes, { id: "settings-route-config", payload: routeConfig });

    const app = mountSettingsPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-settings-vue-root]")).not.toBeNull();
  });

  it("does not mount the settings shell without its route config", () => {
    expect(mountSettingsPage(buildRoot("data-settings-root", attributes))).toBeNull();
  });
});
