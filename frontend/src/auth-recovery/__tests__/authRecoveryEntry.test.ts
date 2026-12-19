import { afterEach, describe, expect, it } from "vitest";

import { buildRoot } from "../../__tests__/helpers";
import {
  mountOtpSyncPage,
  mountPasswordExpiredPage,
  mountPasswordResetConfirmPage,
  mountPasswordResetRequestPage,
} from "../../entrypoints/authRecovery";

const PAYLOAD_ID = "auth-recovery-initial-payload";

const passwordResetAttributes = {
  "data-auth-recovery-password-reset-submit-url": "/password-reset/",
  "data-auth-recovery-password-reset-login-url": "/login/",
};

function formPayload(fieldName: string): object {
  return {
    form: {
      is_bound: false,
      non_field_errors: [],
      fields: [{ name: fieldName, id: `id_${fieldName}`, widget: "text", value: "", required: true, disabled: false, errors: [], attrs: {} }],
    },
  };
}

describe("auth recovery entrypoints", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("mounts the password reset request shell from the embedded payload", () => {
    const root = buildRoot("data-auth-recovery-password-reset-root", passwordResetAttributes, {
      id: PAYLOAD_ID,
      payload: formPayload("username_or_email"),
    });

    expect(mountPasswordResetRequestPage(root)).not.toBeNull();
    expect(root.querySelector("[data-auth-recovery-password-reset-vue-root]")).not.toBeNull();
  });

  it("does not mount the password reset request shell without an embedded payload", () => {
    const root = buildRoot("data-auth-recovery-password-reset-root", passwordResetAttributes);

    expect(mountPasswordResetRequestPage(root)).toBeNull();
  });

  it("mounts the confirm, expired, and otp sync shells when required bootstrap attrs exist", () => {
    const confirmRoot = buildRoot(
      "data-auth-recovery-password-reset-confirm-root",
      {
        "data-auth-recovery-password-reset-confirm-submit-url": "/password-reset/confirm/?token=abc",
        "data-auth-recovery-password-reset-confirm-login-url": "/login/",
        "data-auth-recovery-password-reset-confirm-token": "abc",
      },
      { id: PAYLOAD_ID, payload: { username: "alice", has_otp: false, ...formPayload("password") } },
    );
    const expiredRoot = buildRoot(
      "data-auth-recovery-password-expired-root",
      {
        "data-auth-recovery-password-expired-submit-url": "/password-expired/",
        "data-auth-recovery-password-expired-login-url": "/login/",
      },
      { id: PAYLOAD_ID, payload: formPayload("username") },
    );
    const otpRoot = buildRoot(
      "data-auth-recovery-otp-sync-root",
      {
        "data-auth-recovery-otp-sync-submit-url": "/otp/sync/",
        "data-auth-recovery-otp-sync-login-url": "/login/",
      },
      { id: PAYLOAD_ID, payload: formPayload("username") },
    );

    expect(mountPasswordResetConfirmPage(confirmRoot)).not.toBeNull();
    expect(mountPasswordExpiredPage(expiredRoot)).not.toBeNull();
    expect(mountOtpSyncPage(otpRoot)).not.toBeNull();
  });
});
