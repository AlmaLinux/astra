<script setup lang="ts">
import { onMounted, ref } from "vue";

import { useDataTablesPage, type DataTablesPayload } from "../shared/composables/useDataTablesPage";
import { buildRouteUrl, readPageParam, readRouteParams, syncHistory } from "../shared/routeQuery";
import { fillUrlTemplate } from "../shared/urlTemplates";
import MembershipRequestActionModal from "./components/MembershipRequestActionModal.vue";
import PendingRequestsTable from "./components/PendingRequestsTable.vue";
import OnHoldRequestsTable from "./components/OnHoldRequestsTable.vue";
import type {
  MembershipActionSuccessEventDetail,
  MembershipRequestActionIntent,
  MembershipRequestRow,
  MembershipRequestsBootstrap,
  PendingFilterOption,
} from "./types";
import { membershipRequestTargetContext } from "./types";

type TableScope = "pending" | "on_hold";

interface BulkApproveOnHoldPayload {
  requestIds: number[];
}

const props = defineProps<{
  bootstrap: MembershipRequestsBootstrap;
}>();

// Why the last action could not hand over to Send Mail for its custom email.
const actionWarning = ref("");

type PendingRequestsPayload = DataTablesPayload<MembershipRequestRow> & {
  pending_filter?: { selected: string; options: PendingFilterOption[] };
};

const initialParams = readRouteParams(window.location.href);
const selectedFilter = ref(initialParams.get("filter") || "all");
const filterOptions = ref<PendingFilterOption[]>([]);

const pendingTable = useDataTablesPage<MembershipRequestRow, PendingRequestsPayload>({
  url: props.bootstrap.pendingApiUrl,
  pageSize: props.bootstrap.pendingPageSize,
  idColumn: "request_id",
  orderName: "requested_at",
  orderDir: "asc",
  initialPage: readPageParam(initialParams, "pending_page"),
  extraParams: () => ({ queue_filter: selectedFilter.value }),
  errorMessage: "Failed to load membership requests.",
  onPayload: (payload) => {
    if (payload.pending_filter) {
      selectedFilter.value = payload.pending_filter.selected;
      filterOptions.value = payload.pending_filter.options;
    }
  },
});

const onHoldTable = useDataTablesPage<MembershipRequestRow>({
  url: props.bootstrap.onHoldApiUrl,
  pageSize: props.bootstrap.onHoldPageSize,
  idColumn: "request_id",
  orderName: "on_hold_at",
  orderDir: "asc",
  initialPage: readPageParam(initialParams, "on_hold_page"),
  errorMessage: "Failed to load membership requests.",
});

function syncUrl(): void {
  const routeUrl = buildRouteUrl(
    window.location.pathname,
    { filter: selectedFilter.value, pending_page: pendingTable.currentPage.value, on_hold_page: onHoldTable.currentPage.value },
    { defaults: { filter: "all" }, currentUrl: window.location.href },
  );
  syncHistory(routeUrl, false);
}

const activeAction = ref<MembershipRequestActionIntent | null>(null);

async function refreshTables(): Promise<void> {
  await Promise.all([pendingTable.load(), onHoldTable.load()]);
  syncUrl();
}

onMounted(refreshTables);

async function refreshPendingTable(): Promise<void> {
  await pendingTable.load();
  syncUrl();
}

async function refreshOnHoldTable(): Promise<void> {
  await onHoldTable.load();
  syncUrl();
}

async function refreshByScope(scope: TableScope): Promise<void> {
  if (scope === "pending") {
    await refreshPendingTable();
    return;
  }
  await refreshOnHoldTable();
}

async function refreshByScopes(scopes: TableScope[]): Promise<void> {
  const uniqueScopes = new Set(scopes);
  if (uniqueScopes.size === 0 || uniqueScopes.size > 1) {
    await refreshTables();
    return;
  }
  const [scope] = Array.from(uniqueScopes);
  await refreshByScope(scope);
}

function scopesForMembershipAction(detail: MembershipActionSuccessEventDetail): TableScope[] {
  const actionKind = String(detail.actionKind || "").toLowerCase();
  const requestStatus = String(detail.requestStatus || "").toLowerCase();

  if (!actionKind || !requestStatus) {
    return ["pending", "on_hold"];
  }

  if (actionKind === "rfi" && requestStatus === "pending") {
    return ["pending", "on_hold"];
  }

  if (requestStatus === "pending") {
    return ["pending"];
  }

  if (requestStatus === "on_hold") {
    return ["on_hold"];
  }

  return ["pending", "on_hold"];
}

function onOpenAction(payload: MembershipRequestActionIntent): void {
  activeAction.value = payload;
}

function onBulkApproveOnHold(payload: BulkApproveOnHoldPayload): void {
  const selectedRows = payload.requestIds
    .map((requestId) => onHoldTable.rows.value.find((row) => row.request_id === requestId))
    .filter((row): row is MembershipRequestRow => row !== undefined);

  if (selectedRows.length === 0) {
    return;
  }

  const firstRow = selectedRows[0];
  const bulkActionUrls = selectedRows.map((row) => (
    fillUrlTemplate(props.bootstrap.approveOnHoldTemplate, "__request_id__", row.request_id)
  ));

  activeAction.value = {
    requestId: firstRow.request_id,
    requestStatus: "on_hold",
    actionKind: "approve_on_hold",
    actionUrl: bulkActionUrls[0],
    requestTarget: membershipRequestTargetContext(firstRow.target),
    membershipType: firstRow.membership_type.name,
    bulkActionUrls,
    requestCount: selectedRows.length,
  };
}

function closeActionModal(): void {
  activeAction.value = null;
}

async function onActionModalSuccess(payload: MembershipActionSuccessEventDetail): Promise<void> {
  actionWarning.value = payload.payload?.warning ?? "";
  await refreshByScopes(scopesForMembershipAction(payload));
}

async function onPendingFilterChange(filter: string): Promise<void> {
  selectedFilter.value = filter;
  await pendingTable.reloadForPage(1);
  syncUrl();
}

async function onPendingPageChange(page: number): Promise<void> {
  await pendingTable.reloadForPage(page);
  syncUrl();
}

async function onOnHoldPageChange(page: number): Promise<void> {
  await onHoldTable.reloadForPage(page);
  syncUrl();
}

async function onBulkSuccess(payload: { scope: TableScope }): Promise<void> {
  await refreshByScope(payload.scope);
}
</script>

<template>
  <div data-membership-requests-vue-root>
    <div v-if="actionWarning" class="alert alert-warning" role="status" data-test="membership-requests-action-warning">{{ actionWarning }}</div>
    <PendingRequestsTable
      :bootstrap="bootstrap"
      :rows="pendingTable.rows.value"
      :count="pendingTable.totalRows.value"
      :filter-options="filterOptions"
      :selected-filter="selectedFilter"
      :current-page="pendingTable.currentPage.value"
      :page-size="bootstrap.pendingPageSize"
      :is-loading="pendingTable.isLoading.value"
      :error="pendingTable.error.value"
      @filter-change="onPendingFilterChange"
      @page-change="onPendingPageChange"
      @bulk-success="onBulkSuccess"
      @open-action="onOpenAction"
    />
    <h3 class="mt-4 mb-2">Waiting for requester response</h3>
    <OnHoldRequestsTable
      :bootstrap="bootstrap"
      :rows="onHoldTable.rows.value"
      :count="onHoldTable.totalRows.value"
      :current-page="onHoldTable.currentPage.value"
      :page-size="bootstrap.onHoldPageSize"
      :is-loading="onHoldTable.isLoading.value"
      :error="onHoldTable.error.value"
      @page-change="onOnHoldPageChange"
      @bulk-success="onBulkSuccess"
      @bulk-approve-on-hold="onBulkApproveOnHold"
      @open-action="onOpenAction"
    />
    <MembershipRequestActionModal
      :action="activeAction"
      @close="closeActionModal"
      @success="onActionModalSuccess"
    />
  </div>
</template>