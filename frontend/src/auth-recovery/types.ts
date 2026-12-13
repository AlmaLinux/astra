import { readDatasetString } from "../shared/dataset";
import { readJsonScript } from "../shared/jsonScript";
import { normalizeServerForm, type ServerForm, type ServerFormApiPayload, type ServerFormField } from "../shared/serverForm";

type AuthRecoveryFormField = ServerFormField<"text" | "email" | "password" | "hidden">;

type AuthRecoveryFormPayload = ServerForm<AuthRecoveryFormField>;

/** Payload of the pages whose only data is the form: password reset request, password expired, OTP sync. */
export interface AuthRecoveryFormPagePayload {
  form: AuthRecoveryFormPayload;
}

export interface PasswordResetConfirmPayload {
  username: string;
  hasOtp: boolean;
  form: AuthRecoveryFormPayload;
}

type AuthRecoveryFormApiPayload = ServerFormApiPayload<AuthRecoveryFormField>;

interface PasswordResetConfirmApiPayload {
  username: string;
  has_otp: boolean;
  form: AuthRecoveryFormApiPayload;
}

export interface AuthRecoveryFormPageBootstrap {
  submitUrl: string;
  loginUrl: string;
  csrfToken?: string;
  payload: AuthRecoveryFormPagePayload;
}

export interface PasswordResetConfirmBootstrap {
  submitUrl: string;
  loginUrl: string;
  token: string;
  csrfToken?: string;
  payload: PasswordResetConfirmPayload;
}

const PAYLOAD_SELECTOR = "#auth-recovery-initial-payload";

/**
 * Reads a form-only page's bootstrap. `prefix` is the camel-cased data attribute prefix, e.g.
 * "authRecoveryOtpSync" for `data-auth-recovery-otp-sync-submit-url`.
 */
function readFormPageBootstrap(root: HTMLElement, prefix: string): AuthRecoveryFormPageBootstrap | null {
  const submitUrl = readDatasetString(root.dataset[`${prefix}SubmitUrl`]);
  const loginUrl = readDatasetString(root.dataset[`${prefix}LoginUrl`]);
  const csrfToken = readDatasetString(root.dataset[`${prefix}CsrfToken`]);
  const payload = readJsonScript<{ form: AuthRecoveryFormApiPayload }>(root, PAYLOAD_SELECTOR);
  if (!submitUrl || !loginUrl || payload === null) {
    return null;
  }
  return { submitUrl, loginUrl, csrfToken, payload: { form: normalizeServerForm(payload.form) } };
}

export function readPasswordResetRequestBootstrap(root: HTMLElement): AuthRecoveryFormPageBootstrap | null {
  return readFormPageBootstrap(root, "authRecoveryPasswordReset");
}

export function readPasswordExpiredBootstrap(root: HTMLElement): AuthRecoveryFormPageBootstrap | null {
  return readFormPageBootstrap(root, "authRecoveryPasswordExpired");
}

export function readOtpSyncBootstrap(root: HTMLElement): AuthRecoveryFormPageBootstrap | null {
  return readFormPageBootstrap(root, "authRecoveryOtpSync");
}

export function readPasswordResetConfirmBootstrap(root: HTMLElement): PasswordResetConfirmBootstrap | null {
  const submitUrl = readDatasetString(root.dataset.authRecoveryPasswordResetConfirmSubmitUrl);
  const loginUrl = readDatasetString(root.dataset.authRecoveryPasswordResetConfirmLoginUrl);
  const token = readDatasetString(root.dataset.authRecoveryPasswordResetConfirmToken);
  const csrfToken = readDatasetString(root.dataset.authRecoveryPasswordResetConfirmCsrfToken);
  const payload = readJsonScript<PasswordResetConfirmApiPayload>(root, PAYLOAD_SELECTOR);
  if (!submitUrl || !loginUrl || !token || payload === null) {
    return null;
  }
  return {
    submitUrl,
    loginUrl,
    token,
    csrfToken,
    payload: { username: payload.username, hasOtp: payload.has_otp, form: normalizeServerForm(payload.form) },
  };
}
