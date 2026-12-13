import "vite/modulepreload-polyfill";

import type { App } from "vue";

import MembershipRequestFormPage from "../membership-request-form/MembershipRequestFormPage.vue";
import { readMembershipRequestFormBootstrap } from "../membership-request-form/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountMembershipRequestFormPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, MembershipRequestFormPage, readMembershipRequestFormBootstrap);
}

onDomReady(() =>
  mountMembershipRequestFormPage(document.querySelector<HTMLElement>("[data-membership-request-form-root]")),
);
