import "vite/modulepreload-polyfill";

import type { App } from "vue";

import ElectionVotePage from "../election-vote/ElectionVotePage.vue";
import { readElectionVoteBootstrap } from "../election-vote/types";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountElectionVotePage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, ElectionVotePage, readElectionVoteBootstrap);
}

onDomReady(() => mountElectionVotePage(document.querySelector<HTMLElement>("[data-election-vote-root]")));
