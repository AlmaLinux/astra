import { afterEach, describe, expect, it } from "vitest";

import { mountRegisterPage, mountRegisterConfirmPage, mountRegisterActivatePage } from "../../entrypoints/registration";

function buildRoot(attributeName: string, attributes: Record<string, string>, initialPayload?: object): HTMLDivElement {
  const root = document.createElement("div");
  root.setAttribute(attributeName, "");
  for (const [key, value] of Object.entries(attributes)) {
    root.setAttribute(key, value);
  }
  if (initialPayload) {
    const script = document.createElement("script");
    script.type = "application/json";
    script.id = "registration-initial-payload";
    script.textContent = JSON.stringify(initialPayload);
    root.appendChild(script);
  }
  document.body.appendChild(root);
  return root;
}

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
      registration_open: true,
      form: { is_bound: false, non_field_errors: [], fields: [] },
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
      registration_open: true,
      form: { is_bound: false, non_field_errors: [], fields: [] },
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
        username: "alice",
        email: "alice@example.com",
        form: { is_bound: false, non_field_errors: [], fields: [{ name: "username", id: "id_username", widget: "hidden", value: "alice", required: true, disabled: false, errors: [], attrs: {} }] },
      },
    );
    const activateRoot = buildRoot(
      "data-register-activate-root",
      {
        "data-register-activate-submit-url": "/register/activate/?token=abc",
        "data-register-activate-start-over-url": "/register/",
      },
      {
        username: "alice",
        form: { is_bound: false, non_field_errors: [], fields: [
          { name: "password", id: "id_password", widget: "password", value: "", required: true, disabled: false, errors: [], attrs: { autocomplete: "new-password" } },
          { name: "password_confirm", id: "id_password_confirm", widget: "password", value: "", required: true, disabled: false, errors: [], attrs: { autocomplete: "new-password" } },
        ] },
      },
    );

    expect(mountRegisterConfirmPage(confirmRoot)).not.toBeNull();
    expect(mountRegisterActivatePage(activateRoot)).not.toBeNull();
  });
});
