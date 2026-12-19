import { afterEach, describe, expect, it, vi } from "vitest";

import { buildRoot } from "../../__tests__/helpers";
import { mountRegisterPage, mountRegisterConfirmPage, mountRegisterActivatePage } from "../../entrypoints/registration";

const registerAttributes = {
  "data-register-login-url": "/login/",
  "data-register-register-url": "/register/",
  "data-register-confirm-url": "/register/confirm/",
  "data-register-api-url": "/api/v1/auth/register",
};

describe("registration entrypoints", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.unstubAllGlobals();
  });

  it("mounts the register shell from its data attributes", () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 500 })));
    const root = buildRoot("data-register-root", registerAttributes);

    expect(mountRegisterPage(root)).not.toBeNull();
    expect(root.querySelector("[data-register-vue-root]")).not.toBeNull();
  });

  it("does not mount the register shell without its API URL", () => {
    const { "data-register-api-url": _apiUrl, ...withoutApiUrl } = registerAttributes;
    const root = buildRoot("data-register-root", withoutApiUrl);

    expect(mountRegisterPage(root)).toBeNull();
  });

  it("mounts the confirm and activate shells when required bootstrap attrs exist", () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 500 })));
    const confirmRoot = buildRoot("data-register-confirm-root", {
      "data-register-confirm-api-url": "/api/v1/auth/register/confirm",
      "data-register-confirm-login-url": "/login/",
    });
    const activateRoot = buildRoot("data-register-activate-root", {
      "data-register-activate-api-url": "/api/v1/auth/register/activate",
      "data-register-activate-login-url": "/login/",
      "data-register-activate-start-over-url": "/register/",
    });

    expect(mountRegisterConfirmPage(confirmRoot)).not.toBeNull();
    expect(mountRegisterActivatePage(activateRoot)).not.toBeNull();
  });
});
