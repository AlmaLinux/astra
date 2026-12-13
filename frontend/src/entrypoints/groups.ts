import "vite/modulepreload-polyfill";

import type { App } from "vue";

import GroupsPage from "../groups/GroupsPage.vue";
import { readGroupsBootstrap } from "../groups/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountGroupsPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, GroupsPage, readGroupsBootstrap, { sentrySurface: "groups" });
}

onDomReady(() => mountGroupsPage(document.querySelector<HTMLElement>("[data-groups-root]")));
