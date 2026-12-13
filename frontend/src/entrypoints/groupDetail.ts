import "vite/modulepreload-polyfill";

import type { App } from "vue";

import GroupDetailPage from "../group-detail/GroupDetailPage.vue";
import { readGroupDetailBootstrap } from "../group-detail/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountGroupDetailPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, GroupDetailPage, readGroupDetailBootstrap, { sentrySurface: "group-detail" });
}

onDomReady(() => mountGroupDetailPage(document.querySelector<HTMLElement>("[data-group-detail-root]")));
