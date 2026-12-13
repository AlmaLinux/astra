import { readDatasetString } from "../shared/dataset";
import { readJsonScript } from "../shared/jsonScript";
import { normalizeServerForm, type ServerForm, type ServerFormApiPayload, type ServerFormField } from "../shared/serverForm";

export type RegistrationFormField = ServerFormField<"text" | "email" | "password" | "checkbox" | "hidden">;

export type RegistrationFormPayload = ServerForm<RegistrationFormField>;

export interface RegisterPagePayload {
  registrationOpen: boolean;
  form: RegistrationFormPayload;
}

export interface RegisterConfirmPayload {
  username: string;
  email: string | null;
  form: RegistrationFormPayload;
}

export interface RegisterActivatePayload {
  username: string;
  form: RegistrationFormPayload;
}

type RegistrationFormApiPayload = ServerFormApiPayload<RegistrationFormField>;

interface RegisterPageApiPayload {
  registration_open: boolean;
  form: RegistrationFormApiPayload;
}

interface RegisterConfirmApiPayload {
  username: string;
  email: string | null;
  form: RegistrationFormApiPayload;
}

interface RegisterActivateApiPayload {
  username: string;
  form: RegistrationFormApiPayload;
}

export interface RegisterPageBootstrap {
  loginUrl: string;
  registerUrl: string;
  submitUrl: string;
  csrfToken?: string;
  payload: RegisterPagePayload;
}

export interface RegisterConfirmBootstrap {
  submitUrl: string;
  loginUrl: string;
  csrfToken?: string;
  payload: RegisterConfirmPayload;
}

export interface RegisterActivateBootstrap {
  submitUrl: string;
  startOverUrl: string;
  csrfToken?: string;
  payload: RegisterActivatePayload;
}

const PAYLOAD_SELECTOR = "#registration-initial-payload";

export function readRegisterPageBootstrap(root: HTMLElement): RegisterPageBootstrap | null {
  const loginUrl = readDatasetString(root.dataset.registerLoginUrl);
  const registerUrl = readDatasetString(root.dataset.registerRegisterUrl);
  const submitUrl = readDatasetString(root.dataset.registerSubmitUrl);
  const csrfToken = readDatasetString(root.dataset.registerCsrfToken);
  const payload = readJsonScript<RegisterPageApiPayload>(root, PAYLOAD_SELECTOR);
  if (!loginUrl || !submitUrl || !registerUrl || payload === null) {
    return null;
  }
  return {
    loginUrl,
    registerUrl,
    submitUrl,
    csrfToken,
    payload: { registrationOpen: payload.registration_open, form: normalizeServerForm(payload.form) },
  };
}

export function readRegisterConfirmBootstrap(root: HTMLElement): RegisterConfirmBootstrap | null {
  const submitUrl = readDatasetString(root.dataset.registerConfirmSubmitUrl);
  const loginUrl = readDatasetString(root.dataset.registerConfirmLoginUrl);
  const csrfToken = readDatasetString(root.dataset.registerConfirmCsrfToken);
  const payload = readJsonScript<RegisterConfirmApiPayload>(root, PAYLOAD_SELECTOR);
  if (!submitUrl || !loginUrl || payload === null) {
    return null;
  }
  return {
    submitUrl,
    loginUrl,
    csrfToken,
    payload: { username: payload.username, email: payload.email, form: normalizeServerForm(payload.form) },
  };
}

export function readRegisterActivateBootstrap(root: HTMLElement): RegisterActivateBootstrap | null {
  const submitUrl = readDatasetString(root.dataset.registerActivateSubmitUrl);
  const startOverUrl = readDatasetString(root.dataset.registerActivateStartOverUrl);
  const csrfToken = readDatasetString(root.dataset.registerActivateCsrfToken);
  const payload = readJsonScript<RegisterActivateApiPayload>(root, PAYLOAD_SELECTOR);
  if (!submitUrl || !startOverUrl || payload === null) {
    return null;
  }
  return {
    submitUrl,
    startOverUrl,
    csrfToken,
    payload: { username: payload.username, form: normalizeServerForm(payload.form) },
  };
}
