import "vite/modulepreload-polyfill";

import type { App } from "vue";

import ElectionsTurnoutReportPage from "../elections-turnout-report/ElectionsTurnoutReportPage.vue";
import { readElectionsTurnoutReportBootstrap } from "../elections-turnout-report/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountElectionsTurnoutReportPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, ElectionsTurnoutReportPage, readElectionsTurnoutReportBootstrap);
}

onDomReady(() =>
  mountElectionsTurnoutReportPage(document.querySelector<HTMLElement>("[data-elections-turnout-report-root]")),
);
