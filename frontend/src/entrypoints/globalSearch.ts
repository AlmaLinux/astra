import "vite/modulepreload-polyfill";

import type { App } from "vue";

import GlobalSearch from "../global-search/GlobalSearch.vue";
import { readGlobalSearchBootstrap } from "../global-search/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountGlobalSearch(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, GlobalSearch, readGlobalSearchBootstrap);
}

onDomReady(() => mountGlobalSearch(document.querySelector<HTMLElement>("[data-global-search-root]")));
