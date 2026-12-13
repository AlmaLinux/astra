import "vite/modulepreload-polyfill";

import type { App } from "vue";

import MembershipRequestDetailPage from "../membership-request-detail/MembershipRequestDetailPage.vue";
import { readMembershipRequestDetailBootstrap } from "../membership-request-detail/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountMembershipRequestDetailPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, MembershipRequestDetailPage, readMembershipRequestDetailBootstrap);
}

onDomReady(() =>
  mountMembershipRequestDetailPage(document.querySelector<HTMLElement>("[data-membership-request-detail-root]")),
);
