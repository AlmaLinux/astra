import "vite/modulepreload-polyfill";

import type { App } from "vue";

import AccountLinkRequestPage from "../auth-recovery/AccountLinkRequestPage.vue";
import BrowserApprovalPage from "../auth-recovery/BrowserApprovalPage.vue";
import OtpSyncPage from "../auth-recovery/OtpSyncPage.vue";
import PasswordExpiredPage from "../auth-recovery/PasswordExpiredPage.vue";
import PasswordResetConfirmPage from "../auth-recovery/PasswordResetConfirmPage.vue";
import {
  readBrowserApprovalBootstrap,
  readBrowserApprovalRequestBootstrap,
  readOtpSyncBootstrap,
  readPasswordExpiredBootstrap,
  readPasswordResetConfirmBootstrap,
  readPasswordResetRequestBootstrap,
} from "../auth-recovery/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountPasswordResetRequestPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, AccountLinkRequestPage, readPasswordResetRequestBootstrap, {
    childRootAttribute: "data-auth-recovery-password-reset-vue-root",
  });
}

export function mountBrowserApprovalRequestPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, AccountLinkRequestPage, readBrowserApprovalRequestBootstrap, {
    childRootAttribute: "data-auth-recovery-browser-approval-vue-root",
  });
}

export function mountBrowserApprovalPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, BrowserApprovalPage, readBrowserApprovalBootstrap, {
    childRootAttribute: "data-auth-recovery-browser-approval-confirm-vue-root",
  });
}

export function mountPasswordResetConfirmPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, PasswordResetConfirmPage, readPasswordResetConfirmBootstrap, {
    childRootAttribute: "data-auth-recovery-password-reset-confirm-vue-root",
  });
}

export function mountPasswordExpiredPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, PasswordExpiredPage, readPasswordExpiredBootstrap, {
    childRootAttribute: "data-auth-recovery-password-expired-vue-root",
  });
}

export function mountOtpSyncPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, OtpSyncPage, readOtpSyncBootstrap, {
    childRootAttribute: "data-auth-recovery-otp-sync-vue-root",
  });
}

onDomReady(() => {
  mountPasswordResetRequestPage(document.querySelector<HTMLElement>("[data-auth-recovery-password-reset-root]"));
  mountPasswordResetConfirmPage(document.querySelector<HTMLElement>("[data-auth-recovery-password-reset-confirm-root]"));
  mountPasswordExpiredPage(document.querySelector<HTMLElement>("[data-auth-recovery-password-expired-root]"));
  mountOtpSyncPage(document.querySelector<HTMLElement>("[data-auth-recovery-otp-sync-root]"));
  mountBrowserApprovalRequestPage(document.querySelector<HTMLElement>("[data-auth-recovery-browser-approval-root]"));
  mountBrowserApprovalPage(document.querySelector<HTMLElement>("[data-auth-recovery-browser-approval-confirm-root]"));
});
