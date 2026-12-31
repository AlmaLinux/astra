import { readMembershipStatsBootstrap } from "../membership-stats/bootstrap";
import MembershipStatsPage from "../membership-stats/MembershipStatsPage.vue";
import { Chart } from "../shared/chart";
import { mountPage, onDomReady } from "../shared/mountPage";

onDomReady(() => {
  // The charts' text is set in the page's font.
  Chart.defaults.font.family = window.getComputedStyle(document.body).fontFamily;
  mountPage(document.querySelector("[data-membership-stats-root]"), MembershipStatsPage, readMembershipStatsBootstrap);
});
