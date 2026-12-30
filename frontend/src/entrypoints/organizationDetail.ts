import "vite/modulepreload-polyfill";

import type { App } from "vue";

import OrganizationDeleteAction from "../organization-detail/OrganizationDeleteAction.vue";
import OrganizationDetailPage from "../organization-detail/OrganizationDetailPage.vue";
import { readOrganizationDetailBootstrap } from "../organization-detail/types";
import { readDatasetBoolean, readDatasetString } from "../shared/dataset";
import { mountPage, onDomReady } from "../shared/mountPage";

export function mountOrganizationDetailPage(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, OrganizationDetailPage, readOrganizationDetailBootstrap, {
    sentrySurface: "organization-detail",
  });
}

export function mountOrganizationDeleteAction(root: HTMLElement | null): App<Element> | null {
  return mountPage(root, OrganizationDeleteAction, (deleteRoot) => {
    const apiUrl = readDatasetString(deleteRoot.dataset.organizationDeleteApiUrl);
    const doneUrl = readDatasetString(deleteRoot.dataset.organizationDeleteDoneUrl);
    const name = readDatasetString(deleteRoot.dataset.organizationDeleteName);
    const hasMembership = readDatasetBoolean(deleteRoot.dataset.organizationDeleteHasMembership);
    return apiUrl && doneUrl && name ? { apiUrl, doneUrl, name, hasMembership } : null;
  });
}

onDomReady(() => {
  mountOrganizationDetailPage(document.querySelector<HTMLElement>("[data-organization-detail-root]"));
  // Deleting lives in the page header, outside the main Vue root.
  mountOrganizationDeleteAction(document.querySelector<HTMLElement>("[data-organization-delete-root]"));
});
