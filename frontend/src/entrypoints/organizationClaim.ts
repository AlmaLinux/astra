import "vite/modulepreload-polyfill";

import type { App } from "vue";

import OrganizationClaimPage from "../organization-claim/OrganizationClaimPage.vue";
import { readOrganizationClaimBootstrap } from "../organization-claim/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountOrganizationClaimPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, OrganizationClaimPage, readOrganizationClaimBootstrap);
}

onDomReady(() => mountOrganizationClaimPage(document.querySelector<HTMLElement>("[data-organization-claim-root]")));
