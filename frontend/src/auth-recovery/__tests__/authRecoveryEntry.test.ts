import { afterEach, describe, expect, it, vi } from "vitest";

import { buildRoot } from "../../__tests__/helpers";
import {
  mountBrowserApprovalPage,
  mountBrowserApprovalRequestPage,
  mountOtpSyncPage,
  mountPasswordExpiredPage,
  mountPasswordResetConfirmPage,
  mountPasswordResetRequestPage,
} from "../../entrypoints/authRecovery";

describe("auth recovery entrypoints", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.unstubAllGlobals();
  });

  it("mounts the password reset request shell from its data attributes", () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 500 })));
    const root = buildRoot("data-auth-recovery-password-reset-root", {
      "data-auth-recovery-password-reset-api-url": "/api/v1/auth/password-reset",
      "data-auth-recovery-password-reset-login-url": "/login/",
    });

    expect(mountPasswordResetRequestPage(root)).not.toBeNull();
    expect(root.querySelector("[data-auth-recovery-password-reset-vue-root]")).not.toBeNull();
  });

  it("does not mount the password reset request shell without its API URL", () => {
    const root = buildRoot("data-auth-recovery-password-reset-root", {
      "data-auth-recovery-password-reset-login-url": "/login/",
    });

    expect(mountPasswordResetRequestPage(root)).toBeNull();
  });

  it("mounts the confirm, expired, and otp sync shells when required bootstrap attrs exist", () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 500 })));
    const confirmRoot = buildRoot("data-auth-recovery-password-reset-confirm-root", {
      "data-auth-recovery-password-reset-confirm-api-url": "/api/v1/auth/password-reset/confirm",
      "data-auth-recovery-password-reset-confirm-login-url": "/login/",
      "data-auth-recovery-password-reset-confirm-reset-url": "/password-reset/",
    });
    const expiredRoot = buildRoot("data-auth-recovery-password-expired-root", {
      "data-auth-recovery-password-expired-api-url": "/api/v1/auth/password-expired",
      "data-auth-recovery-password-expired-login-url": "/login/",
    });
    const otpRoot = buildRoot("data-auth-recovery-otp-sync-root", {
      "data-auth-recovery-otp-sync-api-url": "/api/v1/auth/otp-sync",
      "data-auth-recovery-otp-sync-login-url": "/login/",
    });

    expect(mountPasswordResetConfirmPage(confirmRoot)).not.toBeNull();
    expect(mountPasswordExpiredPage(expiredRoot)).not.toBeNull();
    expect(mountOtpSyncPage(otpRoot)).not.toBeNull();
  });

  it("mounts the browser approval shells from their data attributes", () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 500 })));
    const requestRoot = buildRoot("data-auth-recovery-browser-approval-root", {
      "data-auth-recovery-browser-approval-api-url": "/api/v1/auth/browser-approval",
      "data-auth-recovery-browser-approval-login-url": "/login/",
    });
    const confirmRoot = buildRoot("data-auth-recovery-browser-approval-confirm-root", {
      "data-auth-recovery-browser-approval-confirm-api-url": "/api/v1/auth/browser-approval/confirm",
      "data-auth-recovery-browser-approval-confirm-login-url": "/login/",
      "data-auth-recovery-browser-approval-confirm-request-url": "/browser-approval/",
    });

    expect(mountBrowserApprovalRequestPage(requestRoot)).not.toBeNull();
    expect(mountBrowserApprovalPage(confirmRoot)).not.toBeNull();
  });
});
