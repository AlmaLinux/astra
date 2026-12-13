import "vite/modulepreload-polyfill";

import type { App } from "vue";

import UsersPage from "../users/UsersPage.vue";
import { readUsersBootstrap } from "../users/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountUsersPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, UsersPage, readUsersBootstrap);
}

onDomReady(() => mountUsersPage(document.querySelector<HTMLElement>("[data-users-root]")));
