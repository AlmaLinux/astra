import "vite/modulepreload-polyfill";

import type { App } from "vue";

import EmailTemplatesPage from "../email-tools/EmailTemplatesPage.vue";
import { readEmailTemplatesBootstrap } from "../email-tools/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountEmailTemplatesPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, EmailTemplatesPage, readEmailTemplatesBootstrap, {
    childRootAttribute: "data-email-templates-vue-root",
  });
}

onDomReady(() => mountEmailTemplatesPage(document.querySelector<HTMLElement>("[data-email-templates-root]")));
