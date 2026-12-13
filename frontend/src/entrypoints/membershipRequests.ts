import "vite/modulepreload-polyfill";

import type { App } from "vue";

import MembershipRequestsPage from "../membership-requests/MembershipRequestsPage.vue";
import { readMembershipRequestsBootstrap } from "../membership-requests/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountMembershipRequestsPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, MembershipRequestsPage, readMembershipRequestsBootstrap);
}

onDomReady(() => mountMembershipRequestsPage(document.querySelector<HTMLElement>("[data-membership-requests-root]")));
