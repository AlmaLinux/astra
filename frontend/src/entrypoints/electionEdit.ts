import "vite/modulepreload-polyfill";

import type { App } from "vue";

import ElectionEditPage from "../election-edit/ElectionEditPage.vue";
import { readElectionEditBootstrap } from "../election-edit/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountElectionEditPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, ElectionEditPage, readElectionEditBootstrap);
}

onDomReady(() => mountElectionEditPage(document.querySelector<HTMLElement>("[data-election-edit-root]")));
