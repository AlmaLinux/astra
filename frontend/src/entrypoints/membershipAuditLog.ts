import "vite/modulepreload-polyfill";

import type { App } from "vue";

import MembershipAuditLogPage from "../membership-audit-log/MembershipAuditLogPage.vue";
import { readMembershipAuditLogBootstrap } from "../membership-audit-log/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountMembershipAuditLogPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, MembershipAuditLogPage, readMembershipAuditLogBootstrap);
}

onDomReady(() => mountMembershipAuditLogPage(document.querySelector<HTMLElement>("[data-membership-audit-log-root]")));
