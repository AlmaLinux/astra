<template>
  <div class="account-invitations-page">
    <div class="d-flex justify-content-end mb-2">
      <button
        type="button"
        class="btn btn-outline-secondary"
        data-test="refresh-invitations"
        title="Refresh invitation status from FreeIPA"
        :disabled="isRefreshing"
        @click="handleRefresh"
      >Refresh now</button>
    </div>
    <div v-if="refreshMessage" class="alert alert-success" role="status">{{ refreshMessage }}</div>
    <div v-if="refreshError" class="alert alert-danger" role="alert">{{ refreshError }}</div>

    <InvitationsTable
      :bootstrap="bootstrap"
      :rows="acceptedTable.rows.value"
      :count="acceptedTable.totalRows.value"
      :current-page="acceptedTable.currentPage.value"
      :is-loading="acceptedTable.isLoading.value"
      :error="acceptedTable.error.value"
      :build-page-href="acceptedPageHref"
      scope="accepted"
      @page-change="onAcceptedPageChange"
      @bulk-success="reloadTables"
    />

    <h3 class="mt-4 mb-2">Waiting for account creation</h3>
    <InvitationsTable
      :bootstrap="bootstrap"
      :rows="pendingTable.rows.value"
      :count="pendingTable.totalRows.value"
      :current-page="pendingTable.currentPage.value"
      :is-loading="pendingTable.isLoading.value"
      :error="pendingTable.error.value"
      :build-page-href="pendingPageHref"
      scope="pending"
      @page-change="onPendingPageChange"
      @bulk-success="reloadTables"
    />
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useDataTablesPage } from "../shared/composables/useDataTablesPage";
import { postForm } from "../shared/http";
import { buildRouteUrl, readPageParam, readRouteParams, syncHistory } from "../shared/routeQuery";
import InvitationsTable from "./components/InvitationsTable.vue";
import type { AccountInvitationRow, AccountInvitationsBootstrap } from "./types";

interface Props {
  bootstrap: AccountInvitationsBootstrap;
}

const props = defineProps<Props>();

const isRefreshing = ref(false);
const refreshMessage = ref("");
const refreshError = ref("");

const initialParams = readRouteParams(window.location.href);

const pendingTable = useDataTablesPage<AccountInvitationRow>({
  url: props.bootstrap.pendingApiUrl,
  pageSize: props.bootstrap.pageSize,
  idColumn: "invitation_id",
  orderName: "invited_at",
  orderDir: "desc",
  initialPage: readPageParam(initialParams, "pending_page"),
  errorMessage: "Failed to load invitations.",
});

const acceptedTable = useDataTablesPage<AccountInvitationRow>({
  url: props.bootstrap.acceptedApiUrl,
  pageSize: props.bootstrap.pageSize,
  idColumn: "invitation_id",
  orderName: "accepted_at",
  orderDir: "desc",
  initialPage: readPageParam(initialParams, "accepted_page"),
  errorMessage: "Failed to load invitations.",
});

// Each table's page lives in its own parameter; the page URL's other parameters are kept.
function pageHref(pages: { pending_page?: number; accepted_page?: number }): string {
  return buildRouteUrl(window.location.pathname, pages, { currentUrl: window.location.href });
}

onMounted(reloadTables);

async function onPendingPageChange(page: number): Promise<void> {
  await pendingTable.reloadForPage(page);
  syncUrl();
}

async function onAcceptedPageChange(page: number): Promise<void> {
  await acceptedTable.reloadForPage(page);
  syncUrl();
}

function pendingPageHref(pageNumber: number): string {
  return pageHref({ pending_page: pageNumber });
}

function acceptedPageHref(pageNumber: number): string {
  return pageHref({ accepted_page: pageNumber });
}

type RefreshCounts = { pending_checked: number; accepted_checked: number; updated: number };

async function handleRefresh(): Promise<void> {
  isRefreshing.value = true;
  refreshMessage.value = "";
  refreshError.value = "";
  const result = await postForm<RefreshCounts>(
    props.bootstrap.refreshApiUrl,
    new FormData(),
    "Failed to refresh invitations",
  );
  isRefreshing.value = false;
  if (!result.ok || result.data === null) {
    refreshError.value = result.error;
    return;
  }
  const { pending_checked, accepted_checked, updated } = result.data;
  refreshMessage.value = pending_checked + accepted_checked === 0
    ? "No invitations to refresh."
    : `Refreshed ${pending_checked} pending and ${accepted_checked} accepted invitations; updated ${updated}.`;
  await reloadTables();
}

/**
 * Reload both tables after an action: a resend can turn up an accepted invitation, moving it across.
 */
async function reloadTables(): Promise<void> {
  await Promise.all([pendingTable.load(), acceptedTable.load()]);
}

function syncUrl(): void {
  syncHistory(pageHref({ pending_page: pendingTable.currentPage.value, accepted_page: acceptedTable.currentPage.value }), false);
}
</script>

<style scoped lang="css">
.account-invitations-page {
  width: 100%;
}
</style>
