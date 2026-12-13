<script setup lang="ts">
import MembershipResponseAnswer from "../../shared/components/MembershipResponseAnswer.vue";
import { buildRouteUrl, readPageParam, readRouteParams } from "../../shared/routeQuery";
import type { MembershipRequestActionIntent, MembershipRequestRow, MembershipRequestsBootstrap, PendingFilterOption } from "../types";
import { inKindDuesSummary, isInKindRenewal } from "../types";
import RequestsTable from "./RequestsTable.vue";
import MembershipRequestsFilterBar from "./MembershipRequestsFilterBar.vue";

const props = defineProps<{
  bootstrap: MembershipRequestsBootstrap;
  rows: MembershipRequestRow[];
  count: number;
  filterOptions: PendingFilterOption[];
  selectedFilter: string;
  currentPage: number;
  pageSize: number;
  isLoading: boolean;
  error: string;
}>();

const emit = defineEmits<{
  (event: "filter-change", value: string): void;
  (event: "page-change", value: number): void;
  (event: "bulk-success", payload: { scope: "pending" | "on_hold" }): void;
  (event: "open-action", payload: MembershipRequestActionIntent): void;
}>();

const columns = [
  { key: "type", label: "Type" },
];

function pendingPageHref(pageNumber: number): string {
  const params = readRouteParams(window.location.href);
  return buildRouteUrl(
    window.location.pathname,
    { filter: props.selectedFilter, pending_page: pageNumber, on_hold_page: readPageParam(params, "on_hold_page") },
    { defaults: { filter: "all" } },
  );
}

function onFilterChange(value: string): void {
  emit("filter-change", value);
}

function onPageChange(pageNumber: number): void {
  emit("page-change", pageNumber);
}
</script>

<template>
  <RequestsTable
    :bootstrap="bootstrap"
    :rows="rows"
    :count="count"
    :current-page="currentPage"
    :is-loading="isLoading"
    :error="error"
    checkbox-class="request-checkbox--pending"
    pagination-aria-label="Pending pagination"
    :build-page-href="pendingPageHref"
    :columns="columns"
    :bulk-actions="[
      { value: 'accept', label: 'Accept' },
      { value: 'reject', label: 'Reject' },
      { value: 'ignore', label: 'Ignore' },
    ]"
    bulk-form-id="bulk-action-form"
    loading-message="Loading pending requests..."
    :page-size="pageSize"
    @page-change="onPageChange"
    @bulk-success="emit('bulk-success', $event)"
    @open-action="emit('open-action', $event)"
  >
    <template #header-tools>
      <MembershipRequestsFilterBar
        :selected-filter="selectedFilter"
        :options="filterOptions"
        @change="onFilterChange"
      />
    </template>
    <template #header-meta>
      <div class="text-muted">Pending: {{ count }}</div>
    </template>

    <template #footer-meta="{ selectedCount }">
      <span v-if="selectedCount > 0" class="ms-2">Selected: {{ selectedCount }}</span>
    </template>

    <template #row-extra-columns="{ row }">
      <td class="align-top">
        {{ row.membership_type.name }}
        <div v-if="row.is_renewal || isInKindRenewal(row.dues)" class="mt-1 d-flex flex-wrap" style="gap: .25rem;">
          <span v-if="row.is_renewal" class="badge text-bg-primary">Renewal</span>
          <span
            v-if="isInKindRenewal(row.dues)"
            class="badge text-bg-info"
            :data-membership-request-dues="row.request_id"
            :title="inKindDuesSummary(row.dues)"
          >In-kind</span>
        </div>
        <details v-if="row.responses.length" class="mt-2" open>
          <summary class="small text-muted">Request responses</summary>
          <div class="mt-2">
            <div v-for="response in row.responses" :key="response.question">
              <div class="small text-muted fw-bold">{{ response.question }}</div>
              <div class="small text-break" style="white-space: pre-wrap;"><MembershipResponseAnswer :segments="response.segments" /></div>
            </div>
          </div>
        </details>
      </td>
    </template>

    <template #empty-state>
      <template v-if="selectedFilter !== 'all'">
        No requests match this filter.
        <a :href="bootstrap.clearFilterUrl" class="ms-1">Clear filter</a>
      </template>
      <template v-else>No pending requests.</template>
    </template>
  </RequestsTable>
</template>