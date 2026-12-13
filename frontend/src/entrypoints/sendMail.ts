import "vite/modulepreload-polyfill";

import type { App } from "vue";

import SendMailPage from "../email-tools/SendMailPage.vue";
import { readSendMailBootstrap } from "../email-tools/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountSendMailPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, SendMailPage, readSendMailBootstrap, { childRootAttribute: "data-send-mail-vue-root" });
}

onDomReady(() => mountSendMailPage(document.querySelector<HTMLElement>("[data-send-mail-root]")));
