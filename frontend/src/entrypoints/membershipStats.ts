import { readMembershipStatsBootstrap } from "../membership-stats/bootstrap";
import MembershipStatsPage from "../membership-stats/MembershipStatsPage.vue";
import { mountPage, onDomReady } from "../shared/mountPage";

onDomReady(() =>
  mountPage(document.querySelector("[data-membership-stats-root]"), MembershipStatsPage, readMembershipStatsBootstrap),
);
