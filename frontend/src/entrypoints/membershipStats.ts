import "vite/modulepreload-polyfill";

import MembershipStatsPage from "../membership-stats/MembershipStatsPage.vue";
import { readMembershipStatsBootstrap } from "../membership-stats/types";
import { mountPage, onDomReady } from "../shared/mountPage";

onDomReady(() =>
  mountPage(
    document.querySelector<HTMLElement>("[data-membership-stats-root]"),
    MembershipStatsPage,
    readMembershipStatsBootstrap,
  ),
);
