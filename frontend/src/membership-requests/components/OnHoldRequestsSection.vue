<script setup lang="ts">
import { buildRouteUrl, readPageParam, readRouteParams } from "../../shared/routeQuery";
import type { MembershipRequestActionIntent, MembershipRequestRow, MembershipRequestsBootstrap } from "../types";
import RequestsSection from "./RequestsSection.vue";

defineProps<{
  bootstrap: MembershipRequestsBootstrap;
  rows: MembershipRequestRow[];
  count: number;
  currentPage: number;
  pageSize: number;
  isLoading: boolean;
  error: string;
  successMessage?: string;
}>();

const emit = defineEmits<{
  (event: "page-change", value: number): void;
  (event: "bulk-start"): void;
  (event: "bulk-success", payload: { scope: "pending" | "on_hold"; message: string }): void;
  (event: "bulk-approve-on-hold", payload: { requestIds: number[] }): void;
  (event: "open-action", payload: MembershipRequestActionIntent): void;
}>();

function onHoldPageHref(pageNumber: number): string {
  const params = readRouteParams(window.location.href);
  return buildRouteUrl(
    window.location.pathname,
    { filter: params.get("filter") || "", pending_page: readPageParam(params, "pending_page"), on_hold_page: pageNumber },
    { defaults: { filter: "all" } },
  );
}
</script>

<template>
  <RequestsSection
    scope="on_hold"
    :bootstrap="bootstrap"
    :rows="rows"
    :count="count"
    :current-page="currentPage"
    :page-size="pageSize"
    :is-loading="isLoading"
    :error="error"
    :build-page-href="onHoldPageHref"
    :success-message="successMessage"
    @page-change="emit('page-change', $event)"
    @bulk-start="emit('bulk-start')"
    @bulk-success="emit('bulk-success', $event)"
    @bulk-approve-on-hold="emit('bulk-approve-on-hold', $event)"
    @open-action="emit('open-action', $event)"
  >
    <template #empty-state>No requests.</template>
  </RequestsSection>
</template>
