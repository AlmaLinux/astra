import "vite/modulepreload-polyfill";

import type { App } from "vue";

import RegistrationActivatePage from "../registration/RegistrationActivatePage.vue";
import RegistrationConfirmPage from "../registration/RegistrationConfirmPage.vue";
import RegistrationPage from "../registration/RegistrationPage.vue";
import { readRegisterActivateBootstrap, readRegisterConfirmBootstrap, readRegisterPageBootstrap } from "../registration/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountRegisterPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, RegistrationPage, readRegisterPageBootstrap, { childRootAttribute: "data-register-vue-root" });
}

export function mountRegisterConfirmPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, RegistrationConfirmPage, readRegisterConfirmBootstrap, {
    childRootAttribute: "data-register-confirm-vue-root",
  });
}

export function mountRegisterActivatePage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, RegistrationActivatePage, readRegisterActivateBootstrap, {
    childRootAttribute: "data-register-activate-vue-root",
  });
}

onDomReady(() => {
  mountRegisterPage(document.querySelector<HTMLElement>("[data-register-root]"));
  mountRegisterConfirmPage(document.querySelector<HTMLElement>("[data-register-confirm-root]"));
  mountRegisterActivatePage(document.querySelector<HTMLElement>("[data-register-activate-root]"));
});
