import { readDatasetString } from "../shared/dataset";

export interface RegisterPageBootstrap {
  apiUrl: string;
  loginUrl: string;
  registerUrl: string;
  // The page that asks for the address validation email, which the new registrant is sent to.
  confirmUrl: string;
  csrfToken: string;
}

export interface RegisterConfirmBootstrap {
  apiUrl: string;
  loginUrl: string;
  csrfToken: string;
}

export interface RegisterActivateBootstrap {
  apiUrl: string;
  loginUrl: string;
  startOverUrl: string;
  csrfToken: string;
}

export function readRegisterPageBootstrap(root: HTMLElement): RegisterPageBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.registerApiUrl);
  const loginUrl = readDatasetString(root.dataset.registerLoginUrl);
  const registerUrl = readDatasetString(root.dataset.registerRegisterUrl);
  const confirmUrl = readDatasetString(root.dataset.registerConfirmUrl);
  const csrfToken = readDatasetString(root.dataset.registerCsrfToken);
  if (!apiUrl || !loginUrl || !registerUrl || !confirmUrl) {
    return null;
  }
  return { apiUrl, loginUrl, registerUrl, confirmUrl, csrfToken };
}

export function readRegisterConfirmBootstrap(root: HTMLElement): RegisterConfirmBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.registerConfirmApiUrl);
  const loginUrl = readDatasetString(root.dataset.registerConfirmLoginUrl);
  const csrfToken = readDatasetString(root.dataset.registerConfirmCsrfToken);
  if (!apiUrl || !loginUrl) {
    return null;
  }
  return { apiUrl, loginUrl, csrfToken };
}

export function readRegisterActivateBootstrap(root: HTMLElement): RegisterActivateBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.registerActivateApiUrl);
  const loginUrl = readDatasetString(root.dataset.registerActivateLoginUrl);
  const startOverUrl = readDatasetString(root.dataset.registerActivateStartOverUrl);
  const csrfToken = readDatasetString(root.dataset.registerActivateCsrfToken);
  if (!apiUrl || !loginUrl || !startOverUrl) {
    return null;
  }
  return { apiUrl, loginUrl, startOverUrl, csrfToken };
}
