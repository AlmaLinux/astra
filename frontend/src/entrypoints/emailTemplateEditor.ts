import "vite/modulepreload-polyfill";

import type { App } from "vue";

import EmailTemplateEditorPage from "../email-tools/EmailTemplateEditorPage.vue";
import { readEmailTemplateEditorBootstrap } from "../email-tools/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountEmailTemplateEditorPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, EmailTemplateEditorPage, readEmailTemplateEditorBootstrap, {
    childRootAttribute: "data-email-template-editor-vue-root",
  });
}

onDomReady(() => mountEmailTemplateEditorPage(document.querySelector<HTMLElement>("[data-email-template-editor-root]")));
