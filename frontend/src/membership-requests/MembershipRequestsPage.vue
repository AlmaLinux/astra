<script setup lang="ts">
import { onMounted, ref } from "vue";

import { usePagedTable, type PagedTablePayload } from "../shared/composables/usePagedTable";
import { buildRouteUrl, readPageParam, readRouteParams, syncHistory } from "../shared/routeQuery";
import { showReviewCounts } from "../shared/reviewCounts";
import ConfirmationNotice from "../shared/components/ConfirmationNotice.vue";
import MembershipRequestActionModal from "./components/MembershipRequestActionModal.vue";
import PendingRequestsSection from "./components/PendingRequestsSection.vue";
import OnHoldRequestsSection from "./components/OnHoldRequestsSection.vue";
import type {
  MembershipActionSuccessEventDetail,
  MembershipRequestActionIntent,
  MembershipRequestRow,
  MembershipRequestsBootstrap,
  PendingFilterOption,
} from "./types";
import { membershipRequestDetailUrl } from "../shared/urlTemplates";
import { decisionNotice, membershipRequestTargetContext, requestNames } from "./types";

type TableScope = "pending" | "on_hold";

interface BulkApproveOnHoldPayload {
  requestIds: number[];
}

const props = defineProps<{
  bootstrap: MembershipRequestsBootstrap;
}>();

// Why the last action could not hand over to Send Mail for its custom email.
const actionWarning = ref("");
// The last bulk action's success message, shown in the queue it acted on.
const bulkSuccess = ref<Partial<Record<TableScope, string>>>({});

type PendingRequestsPayload = PagedTablePayload<MembershipRequestRow> & {
  pending_filter?: { selected: string; options: PendingFilterOption[] };
};

const initialParams = readRouteParams(window.location.href);
const selectedFilter = ref(initialParams.get("filter") || "all");
const filterOptions = ref<PendingFilterOption[]>([]);

const pendingTable = usePagedTable<MembershipRequestRow, PendingRequestsPayload>({
  url: props.bootstrap.pendingApiUrl,
  pageSize: props.bootstrap.pendingPageSize,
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

const onHoldTable = usePagedTable<MembershipRequestRow>({
  url: props.bootstrap.onHoldApiUrl,
  pageSize: props.bootstrap.onHoldPageSize,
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
const decision = ref<InstanceType<typeof ConfirmationNotice> | null>(null);

// The menu was rendered before the queues were read, and before any action on this page.
function showMenuCounts(): void {
  const pending = filterOptions.value.find((option) => option.value === "all")?.count;
  if (pending !== undefined && !pendingTable.error.value && !onHoldTable.error.value) {
    showReviewCounts({ pending_count: pending, on_hold_count: onHoldTable.totalRows.value });
  }
}

async function refreshTables(): Promise<void> {
  await Promise.all([pendingTable.load(), onHoldTable.load()]);
  syncUrl();
  showMenuCounts();
}

onMounted(refreshTables);

async function refreshPendingTable(): Promise<void> {
  await pendingTable.load();
  syncUrl();
  showMenuCounts();
}

async function refreshOnHoldTable(): Promise<void> {
  await onHoldTable.load();
  syncUrl();
  showMenuCounts();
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
  activeAction.value = {
    requestId: firstRow.request_id,
    requestStatus: "on_hold",
    actionKind: "approve_on_hold",
    actionUrl: props.bootstrap.bulkUrl,
    requestTarget: membershipRequestTargetContext(firstRow.target),
    membershipType: firstRow.membership_type.name,
    bulkRequestIds: selectedRows.map((row) => row.request_id),
    bulkRequestNames: requestNames(selectedRows),
  };
}

function closeActionModal(): void {
  activeAction.value = null;
}

async function onActionModalSuccess(payload: MembershipActionSuccessEventDetail): Promise<void> {
  actionWarning.value = payload.payload?.warning ?? "";
  // Only the on-hold queue approves through the dialog.
  if (payload.bulkSuccess) {
    bulkSuccess.value = { on_hold: payload.bulkSuccess };
  }
  decision.value?.clear();
  await refreshByScopes(scopesForMembershipAction(payload));
  const notice = decisionNotice(payload);
  if (notice) {
    const link = { href: membershipRequestDetailUrl(notice.requestId), label: `View request #${notice.requestId}` };
    await decision.value?.show({ ...notice, link });
  }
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

function onBulkStart(): void {
  bulkSuccess.value = {};
  decision.value?.clear();
}

async function onBulkSuccess(payload: { scope: TableScope; message: string }): Promise<void> {
  bulkSuccess.value = { [payload.scope]: payload.message };
  await refreshByScope(payload.scope);
}
</script>

<template>
  <div data-membership-requests-vue-root>
    <ConfirmationNotice ref="decision" data-test="decision-notice" />
    <div v-if="actionWarning" class="alert alert-warning" role="status" data-test="membership-requests-action-warning">{{ actionWarning }}</div>
    <PendingRequestsSection
      :bootstrap="bootstrap"
      :rows="pendingTable.rows.value"
      :count="pendingTable.totalRows.value"
      :filter-options="filterOptions"
      :selected-filter="selectedFilter"
      :current-page="pendingTable.currentPage.value"
      :page-size="bootstrap.pendingPageSize"
      :is-loading="pendingTable.isLoading.value"
      :error="pendingTable.error.value"
      :success-message="bulkSuccess.pending"
      @filter-change="onPendingFilterChange"
      @page-change="onPendingPageChange"
      @bulk-start="onBulkStart"
      @bulk-success="onBulkSuccess"
      @open-action="onOpenAction"
    />
    <OnHoldRequestsSection
      class="mt-4"
      :bootstrap="bootstrap"
      :rows="onHoldTable.rows.value"
      :count="onHoldTable.totalRows.value"
      :current-page="onHoldTable.currentPage.value"
      :page-size="bootstrap.onHoldPageSize"
      :is-loading="onHoldTable.isLoading.value"
      :error="onHoldTable.error.value"
      :success-message="bulkSuccess.on_hold"
      @page-change="onOnHoldPageChange"
      @bulk-start="onBulkStart"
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