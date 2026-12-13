import "vite/modulepreload-polyfill";

import type { App } from "vue";

import OrganizationsPage from "../organizations/OrganizationsPage.vue";
import { readOrganizationsBootstrap } from "../organizations/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountOrganizationsPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, OrganizationsPage, readOrganizationsBootstrap, { sentrySurface: "organizations" });
}

onDomReady(() => mountOrganizationsPage(document.querySelector<HTMLElement>("[data-organizations-root]")));
