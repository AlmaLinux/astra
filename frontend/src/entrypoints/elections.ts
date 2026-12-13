import "vite/modulepreload-polyfill";

import type { App } from "vue";

import ElectionsPage from "../elections/ElectionsPage.vue";
import { readElectionsBootstrap } from "../elections/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountElectionsPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, ElectionsPage, readElectionsBootstrap, { sentrySurface: "elections" });
}

onDomReady(() => mountElectionsPage(document.querySelector<HTMLElement>("[data-elections-root]")));
