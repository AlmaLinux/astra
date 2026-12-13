import "vite/modulepreload-polyfill";

import type { App } from "vue";

import UserProfilePage from "../user-profile/UserProfilePage.vue";
import { readUserProfileBootstrap } from "../user-profile/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountUserProfilePage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, UserProfilePage, readUserProfileBootstrap);
}

onDomReady(() => mountUserProfilePage(document.querySelector<HTMLElement>("[data-user-profile-root]")));
