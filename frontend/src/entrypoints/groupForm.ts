import "vite/modulepreload-polyfill";

import type { App } from "vue";

import GroupFormPage from "../group-form/GroupFormPage.vue";
import { readGroupFormBootstrap } from "../group-form/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountGroupFormPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, GroupFormPage, readGroupFormBootstrap);
}

onDomReady(() => mountGroupFormPage(document.querySelector<HTMLElement>("[data-group-form-root]")));
