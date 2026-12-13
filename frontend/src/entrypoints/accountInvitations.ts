import "vite/modulepreload-polyfill";

import AccountInvitationsPage from "../account-invitations/AccountInvitationsPage.vue";
import { readAccountInvitationsBootstrap } from "../account-invitations/types";
import { mountPage, onDomReady } from "../shared/mountPage";

onDomReady(() =>
  mountPage(
    document.querySelector<HTMLElement>("[data-account-invitations-root]"),
    AccountInvitationsPage,
    readAccountInvitationsBootstrap,
  ),
);
