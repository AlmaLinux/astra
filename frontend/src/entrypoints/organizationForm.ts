import "vite/modulepreload-polyfill";

import type { App } from "vue";

import OrganizationFormPage from "../organization-form/OrganizationFormPage.vue";
import { readOrganizationFormBootstrap } from "../organization-form/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountOrganizationForm(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, OrganizationFormPage, readOrganizationFormBootstrap);
}

onDomReady(() => mountOrganizationForm(document.querySelector<HTMLElement>("[data-organization-form-root]")));
