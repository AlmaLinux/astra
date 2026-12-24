import { readDatasetString } from "../shared/dataset";

export interface AuthRecoveryFormPageBootstrap {
  apiUrl: string;
  loginUrl: string;
  csrfToken: string;
}

export interface AccountLinkRequestBootstrap extends AuthRecoveryFormPageBootstrap {
  // Which kind of link is being asked for; picks the page's wording.
  purpose: "password-reset" | "browser-approval";
}

export interface BrowserApprovalBootstrap extends AuthRecoveryFormPageBootstrap {
  // Where to ask for a new link when this one is refused.
  requestUrl: string;
}

export interface PasswordResetConfirmBootstrap extends AuthRecoveryFormPageBootstrap {
  // Where to ask for a new link when this one is refused.
  resetUrl: string;
}

/**
 * Reads a form-only page's bootstrap. `prefix` is the camel-cased data attribute prefix, e.g.
 * "authRecoveryOtpSync" for `data-auth-recovery-otp-sync-api-url`.
 */
function readFormPageBootstrap(root: HTMLElement, prefix: string): AuthRecoveryFormPageBootstrap | null {
  const apiUrl = readDatasetString(root.dataset[`${prefix}ApiUrl`]);
  const loginUrl = readDatasetString(root.dataset[`${prefix}LoginUrl`]);
  const csrfToken = readDatasetString(root.dataset[`${prefix}CsrfToken`]);
  if (!apiUrl || !loginUrl) {
    return null;
  }
  return { apiUrl, loginUrl, csrfToken };
}

export function readPasswordResetRequestBootstrap(root: HTMLElement): AccountLinkRequestBootstrap | null {
  const base = readFormPageBootstrap(root, "authRecoveryPasswordReset");
  return base === null ? null : { ...base, purpose: "password-reset" };
}

export function readBrowserApprovalRequestBootstrap(root: HTMLElement): AccountLinkRequestBootstrap | null {
  const base = readFormPageBootstrap(root, "authRecoveryBrowserApproval");
  return base === null ? null : { ...base, purpose: "browser-approval" };
}

export function readBrowserApprovalBootstrap(root: HTMLElement): BrowserApprovalBootstrap | null {
  const base = readFormPageBootstrap(root, "authRecoveryBrowserApprovalConfirm");
  const requestUrl = readDatasetString(root.dataset.authRecoveryBrowserApprovalConfirmRequestUrl);
  if (base === null || !requestUrl) {
    return null;
  }
  return { ...base, requestUrl };
}

export function readPasswordExpiredBootstrap(root: HTMLElement): AuthRecoveryFormPageBootstrap | null {
  return readFormPageBootstrap(root, "authRecoveryPasswordExpired");
}

export function readOtpSyncBootstrap(root: HTMLElement): AuthRecoveryFormPageBootstrap | null {
  return readFormPageBootstrap(root, "authRecoveryOtpSync");
}

export function readPasswordResetConfirmBootstrap(root: HTMLElement): PasswordResetConfirmBootstrap | null {
  const base = readFormPageBootstrap(root, "authRecoveryPasswordResetConfirm");
  const resetUrl = readDatasetString(root.dataset.authRecoveryPasswordResetConfirmResetUrl);
  if (base === null || !resetUrl) {
    return null;
  }
  return { ...base, resetUrl };
}
