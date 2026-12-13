import "vite/modulepreload-polyfill";

import MembershipMinutesPage from "../membership-minutes/MembershipMinutesPage.vue";
import { readMembershipMinutesBootstrap } from "../membership-minutes/types";
import { mountPage, onDomReady } from "../shared/mountPage";

onDomReady(() =>
  mountPage(
    document.querySelector<HTMLElement>("[data-membership-minutes-root]"),
    MembershipMinutesPage,
    readMembershipMinutesBootstrap,
  ),
);
