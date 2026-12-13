import "vite/modulepreload-polyfill";

import AccountInvitationsUploadPage from "../account-invitations/AccountInvitationsUploadPage.vue";
import { readAccountInvitationsUploadBootstrap } from "../account-invitations/types";
import { mountPage, onDomReady } from "../shared/mountPage";

onDomReady(() =>
  mountPage(
    document.querySelector<HTMLElement>("[data-account-invitations-upload-root]"),
    AccountInvitationsUploadPage,
    readAccountInvitationsUploadBootstrap,
  ),
);
