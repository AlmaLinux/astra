import "vite/modulepreload-polyfill";

import type { App } from "vue";

import MailImagesPage from "../email-tools/MailImagesPage.vue";
import { readMailImagesBootstrap } from "../email-tools/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountMailImagesPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, MailImagesPage, readMailImagesBootstrap, { childRootAttribute: "data-mail-images-vue-root" });
}

onDomReady(() => mountMailImagesPage(document.querySelector<HTMLElement>("[data-mail-images-root]")));
