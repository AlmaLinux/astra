import "vite/modulepreload-polyfill";

import type { App } from "vue";

import MembershipSponsorsPage from "../membership-sponsors/MembershipSponsorsPage.vue";
import { readMembershipSponsorsBootstrap } from "../membership-sponsors/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountMembershipSponsorsPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, MembershipSponsorsPage, readMembershipSponsorsBootstrap);
}

onDomReady(() => mountMembershipSponsorsPage(document.querySelector<HTMLElement>("[data-membership-sponsors-root]")));
