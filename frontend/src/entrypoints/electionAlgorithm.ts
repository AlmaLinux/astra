import "vite/modulepreload-polyfill";

import type { App } from "vue";

import ElectionAlgorithmPage from "../election-algorithm/ElectionAlgorithmPage.vue";
import { readElectionAlgorithmBootstrap } from "../election-algorithm/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountElectionAlgorithmPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, ElectionAlgorithmPage, readElectionAlgorithmBootstrap, { sentrySurface: "election-algorithm" });
}

onDomReady(() => mountElectionAlgorithmPage(document.querySelector<HTMLElement>("[data-election-algorithm-root]")));
