import "vite/modulepreload-polyfill";

import type { App } from "vue";

import SettingsPage from "../settings/SettingsPage.vue";
import { readSettingsBootstrap } from "../settings/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountSettingsPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, SettingsPage, readSettingsBootstrap, { childRootAttribute: "data-settings-vue-root" });
}

onDomReady(() => mountSettingsPage(document.querySelector<HTMLElement>("[data-settings-root]")));
