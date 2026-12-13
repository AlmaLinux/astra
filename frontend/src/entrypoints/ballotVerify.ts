import "vite/modulepreload-polyfill";

import type { App } from "vue";

import BallotVerifyPage from "../ballot-verify/BallotVerifyPage.vue";
import { readBallotVerifyBootstrap } from "../ballot-verify/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountBallotVerifyPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, BallotVerifyPage, readBallotVerifyBootstrap);
}

onDomReady(() => mountBallotVerifyPage(document.querySelector<HTMLElement>("[data-ballot-verify-root]")));
