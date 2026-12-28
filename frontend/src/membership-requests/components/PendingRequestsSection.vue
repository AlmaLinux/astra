<script setup lang="ts">
import { buildRouteUrl, readPageParam, readRouteParams } from "../../shared/routeQuery";
import type { MembershipRequestActionIntent, MembershipRequestRow, MembershipRequestsBootstrap, PendingFilterOption } from "../types";
import MembershipRequestsFilterBar from "./MembershipRequestsFilterBar.vue";
import RequestsSection from "./RequestsSection.vue";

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
  successMessage?: string;
}>();

const emit = defineEmits<{
  (event: "filter-change", value: string): void;
  (event: "page-change", value: number): void;
  (event: "bulk-start"): void;
  (event: "bulk-success", payload: { scope: "pending" | "on_hold"; message: string }): void;
  (event: "open-action", payload: MembershipRequestActionIntent): void;
}>();

function pendingPageHref(pageNumber: number): string {
  const params = readRouteParams(window.location.href);
  return buildRouteUrl(
    window.location.pathname,
    { filter: props.selectedFilter, pending_page: pageNumber, on_hold_page: readPageParam(params, "on_hold_page") },
    { defaults: { filter: "all" } },
  );
}
</script>

<template>
  <RequestsSection
    scope="pending"
    :bootstrap="bootstrap"
    :rows="rows"
    :count="count"
    :current-page="currentPage"
    :page-size="pageSize"
    :is-loading="isLoading"
    :error="error"
    :build-page-href="pendingPageHref"
    :success-message="successMessage"
    @page-change="emit('page-change', $event)"
    @bulk-start="emit('bulk-start')"
    @bulk-success="emit('bulk-success', $event)"
    @open-action="emit('open-action', $event)"
  >
    <template #toolbar-tools>
      <MembershipRequestsFilterBar
        :selected-filter="selectedFilter"
        :options="filterOptions"
        @change="emit('filter-change', $event)"
      />
    </template>

    <template #empty-state>
      <template v-if="selectedFilter !== 'all'">
        No requests match this filter.
        <a :href="bootstrap.clearFilterUrl" class="ms-1">Clear filter</a>
      </template>
      <template v-else>No pending requests.</template>
    </template>
  </RequestsSection>
</template>
