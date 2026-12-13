import "vite/modulepreload-polyfill";

import type { App } from "vue";

import SettingsEmailValidationPage from "../settings/SettingsEmailValidationPage.vue";
import { readSettingsEmailValidationBootstrap } from "../settings/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountSettingsEmailValidationPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, SettingsEmailValidationPage, readSettingsEmailValidationBootstrap, {
    childRootAttribute: "data-settings-email-validation-vue-root",
  });
}

onDomReady(() =>
  mountSettingsEmailValidationPage(document.querySelector<HTMLElement>("[data-settings-email-validation-root]")),
);
