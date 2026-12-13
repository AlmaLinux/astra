import "vite/modulepreload-polyfill";

import type { App } from "vue";

import ElectionAuditLogPage from "../election-audit-log/ElectionAuditLogPage.vue";
import { readElectionAuditBootstrap } from "../election-audit-log/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountElectionAuditLogPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, ElectionAuditLogPage, readElectionAuditBootstrap);
}

onDomReady(() => mountElectionAuditLogPage(document.querySelector<HTMLElement>("[data-election-audit-log-root]")));
