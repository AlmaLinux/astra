import "vite/modulepreload-polyfill";

import type { App } from "vue";

import ElectionDetailSummaryPage from "../election-detail/ElectionDetailSummaryPage.vue";
import { readElectionDetailBootstrap } from "../election-detail/types";
import { mountPage, onDomReady } from "../shared/mountPage";

// One app renders every section, so they all follow one load of the election and lifecycle
// actions can update the whole page in place.
export function mountElectionDetailPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, ElectionDetailSummaryPage, readElectionDetailBootstrap);
}

onDomReady(() => {
  mountElectionDetailPage(document.querySelector<HTMLElement>("[data-election-detail-root]"));
});
