import { afterEach, describe, expect, it } from "vitest";

import { buildRoot } from "../../__tests__/helpers";
import { mountRegisterPage, mountRegisterConfirmPage, mountRegisterActivatePage } from "../../entrypoints/registration";

const PAYLOAD_ID = "registration-initial-payload";

const registerAttributes = {
  "data-register-login-url": "/login/",
  "data-register-register-url": "/register/",
  "data-register-submit-url": "/register/",
};

describe("registration entrypoints", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("mounts the register shell from the embedded payload", () => {
    const root = buildRoot("data-register-root", registerAttributes, {
      id: PAYLOAD_ID,
      payload: { registration_open: true, form: { is_bound: false, non_field_errors: [], fields: [] } },
    });

    expect(mountRegisterPage(root)).not.toBeNull();
    expect(root.querySelector("[data-register-vue-root]")).not.toBeNull();
  });

  it("does not mount the register shell without an embedded payload", () => {
    const root = buildRoot("data-register-root", registerAttributes);

    expect(mountRegisterPage(root)).toBeNull();
  });

  it("does not mount the register shell without its register URL", () => {
    const { "data-register-register-url": _registerUrl, ...withoutRegisterUrl } = registerAttributes;
    const root = buildRoot("data-register-root", withoutRegisterUrl, {
      id: PAYLOAD_ID,
      payload: { registration_open: true, form: { is_bound: false, non_field_errors: [], fields: [] } },
    });

    expect(mountRegisterPage(root)).toBeNull();
  });

  it("mounts the confirm and activate shells when required bootstrap attrs exist", () => {
    const confirmRoot = buildRoot(
      "data-register-confirm-root",
      {
        "data-register-confirm-submit-url": "/register/confirm/?username=alice",
        "data-register-confirm-login-url": "/login/",
      },
      {
        id: PAYLOAD_ID,
        payload: {
          username: "alice",
          form: { is_bound: false, non_field_errors: [], fields: [{ name: "username", id: "id_username", widget: "hidden", value: "alice", required: true, disabled: false, errors: [], attrs: {} }] },
        },
      },
    );
    const activateRoot = buildRoot(
      "data-register-activate-root",
      {
        "data-register-activate-submit-url": "/register/activate/?token=abc",
        "data-register-activate-start-over-url": "/register/",
      },
      {
        id: PAYLOAD_ID,
        payload: {
          username: "alice",
          form: { is_bound: false, non_field_errors: [], fields: [
            { name: "password", id: "id_password", widget: "password", value: "", required: true, disabled: false, errors: [], attrs: { autocomplete: "new-password" } },
            { name: "password_confirm", id: "id_password_confirm", widget: "password", value: "", required: true, disabled: false, errors: [], attrs: { autocomplete: "new-password" } },
          ] },
        },
      },
    );

    expect(mountRegisterConfirmPage(confirmRoot)).not.toBeNull();
    expect(mountRegisterActivatePage(activateRoot)).not.toBeNull();
  });
});
