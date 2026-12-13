import "vite/modulepreload-polyfill";

import DebugSankeyPage from "../debug-sankey/DebugSankeyPage.vue";
import { readDebugSankeyBootstrap } from "../debug-sankey/types";
import { mountPage, onDomReady } from "../shared/mountPage";

onDomReady(() =>
  mountPage(document.querySelector<HTMLElement>("[data-debug-sankey-root]"), DebugSankeyPage, readDebugSankeyBootstrap),
);
