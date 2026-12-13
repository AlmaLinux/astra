<script setup lang="ts">
import { formatMembershipTimestamp, formatRelativeAgo } from "../../shared/dateFormatting";
import { buildRouteUrl, readPageParam, readRouteParams } from "../../shared/routeQuery";
import type { MembershipRequestActionIntent, MembershipRequestRow, MembershipRequestsBootstrap } from "../types";
import RequestsTable from "./RequestsTable.vue";

const props = defineProps<{
  bootstrap: MembershipRequestsBootstrap;
  rows: MembershipRequestRow[];
  count: number;
  currentPage: number;
  pageSize: number;
  isLoading: boolean;
  error: string;
}>();

const emit = defineEmits<{
  (event: "page-change", value: number): void;
  (event: "bulk-success", payload: { scope: "pending" | "on_hold" }): void;
  (event: "bulk-approve-on-hold", payload: { requestIds: number[] }): void;
  (event: "open-action", payload: MembershipRequestActionIntent): void;
}>();

const columns = [
  { key: "type", label: "Type" },
  { key: "on-hold-since", label: "On hold since", width: "1%", noWrap: true },
];

function onHoldPageHref(pageNumber: number): string {
  const params = readRouteParams(window.location.href);
  return buildRouteUrl(
    window.location.pathname,
    { filter: params.get("filter") || "", pending_page: readPageParam(params, "pending_page"), on_hold_page: pageNumber },
    { defaults: { filter: "all" } },
  );
}

function onPageChange(pageNumber: number): void {
  emit("page-change", pageNumber);
}
</script>

<template>
  <div>
    <RequestsTable
      :bootstrap="bootstrap"
      :rows="rows"
      :count="count"
      :current-page="currentPage"
      :is-loading="isLoading"
      :error="error"
      checkbox-class="request-checkbox--on-hold"
      pagination-aria-label="On-hold pagination"
      :build-page-href="onHoldPageHref"
      :columns="columns"
      :bulk-actions="[
        { value: 'accept', label: 'Accept' },
        { value: 'reject', label: 'Reject' },
        { value: 'ignore', label: 'Ignore' },
      ]"
      bulk-scope="on_hold"
      loading-message="Loading on-hold requests..."
      :page-size="pageSize"
      @page-change="onPageChange"
      @bulk-success="emit('bulk-success', $event)"
      @bulk-approve-on-hold="emit('bulk-approve-on-hold', $event)"
      @open-action="emit('open-action', $event)"
    >
      <template #header-meta>
        <div class="text-muted">On hold: {{ count }}</div>
      </template>

      <template #footer-meta="{ selectedCount }">
        <span v-if="selectedCount > 0" class="ms-2">Selected: {{ selectedCount }}</span>
      </template>

      <template #row-extra-columns="{ row }">
        <td class="align-top">{{ row.membership_type.name }}</td>
        <td class="align-top">
          <div>{{ formatMembershipTimestamp(row.on_hold_since) }}</div>
          <div class="small text-muted mt-1">{{ formatRelativeAgo(row.on_hold_since) }}</div>
        </td>
      </template>
    </RequestsTable>
  </div>
</template>