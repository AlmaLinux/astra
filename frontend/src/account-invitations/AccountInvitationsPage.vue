<template>
  <div class="account-invitations-page">
    <!-- Beside "Upload CSV" in the server-rendered page header. -->
    <Teleport to="[data-account-invitations-header-actions]">
      <button
        type="button"
        class="btn btn-outline-secondary"
        title="Refresh invitation status from FreeIPA"
        :disabled="isRefreshing"
        @click="handleRefresh"
      >Check for new accounts</button>
    </Teleport>
    <ConfirmationNotice ref="confirmation" />
    <div v-if="refreshError" class="alert alert-danger" role="alert">{{ refreshError }}</div>

    <!-- Keyed by tab, so a selection and its messages never carry over to the other list. -->
    <InvitationsTable
      :key="scope"
      :bootstrap="bootstrap"
      :rows="table.rows.value"
      :count="table.totalRows.value"
      :current-page="table.currentPage.value"
      :is-loading="table.isLoading.value"
      :error="table.error.value"
      :build-page-href="pageHref"
      :scope="scope"
      :q="q"
      @page-change="onPageChange"
      @search="onSearch"
      @bulk-success="reloadTables"
    >
      <template #tabs>
        <ul class="nav nav-tabs card-header-tabs">
          <li v-for="tab in TABS" :key="tab.scope" class="nav-item">
            <a
              class="nav-link"
              :class="{ active: scope === tab.scope }"
              :aria-current="scope === tab.scope ? 'page' : undefined"
              :href="routeUrl({ tab: tabParam(tab.scope), page: tables[tab.scope].currentPage.value })"
              @click.prevent="showTab(tab.scope)"
            >
              {{ tab.label }}
              <span class="badge ms-1" :class="tab.badgeClass">{{ tables[tab.scope].totalRows.value }}</span>
            </a>
          </li>
        </ul>
      </template>
    </InvitationsTable>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import ConfirmationNotice from "../shared/components/ConfirmationNotice.vue";
import { usePagedTable } from "../shared/composables/usePagedTable";
import { useRouteState } from "../shared/composables/useRoutedList";
import { postForm } from "../shared/http";
import { readPageParam, syncHistory } from "../shared/routeQuery";
import InvitationsTable from "./components/InvitationsTable.vue";
import type { AccountInvitationRow, AccountInvitationsBootstrap } from "./types";

type Scope = "pending" | "accepted";

interface Props {
  bootstrap: AccountInvitationsBootstrap;
}

const props = defineProps<Props>();

const TABS = [
  { scope: "pending", label: "Waiting", badgeClass: "text-bg-secondary" },
  { scope: "accepted", label: "Accepted", badgeClass: "text-bg-success" },
] as const;

const isRefreshing = ref(false);
const confirmation = ref<InstanceType<typeof ConfirmationNotice> | null>(null);
const refreshError = ref("");
const scope = ref<Scope>("pending");
const q = ref("");

// Both lists are loaded, for the tabs' counts; only the shown one is paged.
function invitationList(url: string) {
  return usePagedTable<AccountInvitationRow>({
    url,
    pageSize: props.bootstrap.pageSize,
    extraParams: () => ({ q: q.value }),
    errorMessage: "Failed to load invitations.",
  });
}

const tables = {
  pending: invitationList(props.bootstrap.pendingApiUrl),
  accepted: invitationList(props.bootstrap.acceptedApiUrl),
};
const table = computed(() => tables[scope.value]);

// Waiting is the default, so it stays out of the address.
function tabParam(of: Scope): string {
  return of === "accepted" ? of : "";
}

const { routeUrl } = useRouteState({
  routeValues: () => ({ tab: tabParam(scope.value), q: q.value, page: table.value.currentPage.value }),
  applyRoute: (params) => {
    scope.value = params.get("tab") === "accepted" ? "accepted" : "pending";
    q.value = params.get("q") || "";
    tables.pending.currentPage.value = 1;
    tables.accepted.currentPage.value = 1;
    table.value.currentPage.value = readPageParam(params);
  },
  load: async (pushState) => {
    await reloadTables();
    syncHistory(routeUrl(), pushState);
  },
});

function pageHref(page: number): string {
  return routeUrl({ page });
}

async function onPageChange(page: number): Promise<void> {
  await table.value.reloadForPage(page);
  syncHistory(routeUrl(), false);
}

function showTab(next: Scope): void {
  if (next !== scope.value) {
    scope.value = next;
    syncHistory(routeUrl(), true);
  }
}

async function onSearch(nextQ: string): Promise<void> {
  q.value = nextQ;
  tables.pending.currentPage.value = 1;
  tables.accepted.currentPage.value = 1;
  await reloadTables();
  syncHistory(routeUrl(), true);
}

type RefreshCounts = { pending_checked: number; accepted_checked: number; updated: number };

async function handleRefresh(): Promise<void> {
  isRefreshing.value = true;
  confirmation.value!.clear();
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
  await reloadTables();
  await confirmation.value!.show(pending_checked + accepted_checked === 0
    ? "No invitations to check."
    : `Checked ${pending_checked} waiting and ${accepted_checked} accepted invitations; updated ${updated}.`);
}

/**
 * Reload both lists after an action: a resend can turn up an accepted invitation, moving it across.
 */
async function reloadTables(): Promise<void> {
  await Promise.all([tables.pending.load(), tables.accepted.load()]);
}
</script>

<style scoped lang="css">
.account-invitations-page {
  width: 100%;
}
</style>
