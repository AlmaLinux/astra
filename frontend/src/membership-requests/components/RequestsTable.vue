<script setup lang="ts">
import { computed, ref } from "vue";

import TableBase, { type BulkActionOption, type BulkSubmitPayload, type ColumnDef } from "../../shared/components/TableBase.vue";
import { formatMembershipTimestamp } from "../../shared/dateFormatting";
import { postJson } from "../../shared/http";
import {
  fillUrlTemplate,
  membershipRequestDetailUrl,
  organizationDetailUrl,
  userProfileUrl,
} from "../../shared/urlTemplates";
import { userLabel } from "../../shared/userLabel";
import type { MembershipRequestActionIntent, MembershipRequestRow, MembershipRequestsBootstrap } from "../types";
import { canLinkMembershipRequestTarget, membershipRequestTargetName } from "../types";
import MembershipNotesCard from "./MembershipNotesCard.vue";
import MembershipRequestRowActions from "./MembershipRequestRowActions.vue";

const props = defineProps<{
  bootstrap: MembershipRequestsBootstrap;
  rows: MembershipRequestRow[];
  count: number;
  currentPage: number;
  isLoading: boolean;
  error: string;
  pageSize: number;
  checkboxClass: string;
  paginationAriaLabel: string;
  buildPageHref: (pageNumber: number) => string;
  columns: ColumnDef[];
  loadingMessage?: string;
  bulkActions?: BulkActionOption[];
  bulkScope?: string;
  bulkFormId?: string;
}>();

const emit = defineEmits<{
  (event: "page-change", value: number): void;
  (event: "bulk-success", payload: { scope: "pending" | "on_hold" }): void;
  (event: "bulk-approve-on-hold", payload: { requestIds: number[] }): void;
  (event: "open-action", payload: MembershipRequestActionIntent): void;
}>();

const isBulkSubmitting = ref(false);
const bulkError = ref("");

const bulkScope = computed<"pending" | "on_hold">(() => (props.bulkScope === "on_hold" ? "on_hold" : "pending"));

const displayColumns = computed<ColumnDef[]>(() => {
  const baseColumns: ColumnDef[] = [
    { key: "request", label: "Request", width: "1%", noWrap: true },
    { key: "requested-for", label: "Requested for", width: "30%", noWrap: true },
  ];
  const trailingColumns: ColumnDef[] = [{ key: "actions", label: "Actions", width: "15%", align: "right" }];
  return [...baseColumns, ...props.columns, ...trailingColumns];
});

function rowId(row: unknown): string | number {
  return (row as MembershipRequestRow).request_id;
}

function noteSummaryUrl(row: MembershipRequestRow): string {
  return fillUrlTemplate(props.bootstrap.noteSummaryTemplate, "__request_id__", row.request_id);
}

function noteDetailUrl(row: MembershipRequestRow): string {
  return fillUrlTemplate(props.bootstrap.noteDetailTemplate, "__request_id__", row.request_id);
}

function noteAddUrl(row: MembershipRequestRow): string {
  return fillUrlTemplate(props.bootstrap.noteAddTemplate, "__request_id__", row.request_id);
}

function targetHref(row: MembershipRequestRow): string {
  if (row.target.kind === "user" && row.target.username) {
    return userProfileUrl(row.target.username);
  }
  return organizationDetailUrl(row.target.organization_id ?? "");
}

function hasTargetLink(row: MembershipRequestRow): boolean {
  return canLinkMembershipRequestTarget(row.target);
}

function asRow(row: unknown): MembershipRequestRow {
  return row as MembershipRequestRow;
}

function onPageChange(pageNumber: number): void {
  emit("page-change", pageNumber);
}

async function submitBulkAction(payload: BulkSubmitPayload): Promise<void> {
  if (!payload.action || payload.selectedIds.length === 0 || isBulkSubmitting.value) {
    return;
  }

  if (bulkScope.value === "on_hold" && payload.action === "accept") {
    emit("bulk-approve-on-hold", {
      requestIds: payload.selectedIds
        .map((id) => Number.parseInt(id, 10))
        .filter((id) => !Number.isNaN(id)),
    });
    return;
  }

  bulkError.value = "";
  isBulkSubmitting.value = true;

  const result = await postJson<{ skipped_discounted?: number[] }>(
    props.bootstrap.bulkUrl,
    {
      bulk_action: payload.action,
      bulk_scope: bulkScope.value,
      selected: payload.selectedIds.map((id) => Number.parseInt(id, 10)).filter((id) => !Number.isNaN(id)),
    },
    "Failed to apply bulk action.",
  );
  isBulkSubmitting.value = false;
  if (!result.ok) {
    bulkError.value = result.error;
    return;
  }

  emit("bulk-success", { scope: bulkScope.value });
  const skipped = result.data?.skipped_discounted ?? [];
  if (skipped.length) {
    const ids = skipped.map((id) => `#${id}`).join(", ");
    bulkError.value = skipped.length === 1
      ? `Skipped 1 discounted renewal (${ids}): approve it individually after confirming the in-kind agreement.`
      : `Skipped ${skipped.length} discounted renewals (${ids}): approve them individually after confirming the in-kind agreement.`;
  }
}

defineSlots<{
  "header-tools"(): any;
  "header-meta"(): any;
  "footer-meta"(props: { selectedCount: number }): any;
  "row-extra-columns"(props: { row: MembershipRequestRow }): any;
  "empty-state"(): any;
}>();
</script>

<template>
  <TableBase
    :rows="rows"
    :count="count"
    :current-page="currentPage"
    :is-loading="isLoading"
    :error="error"
    :loading-message="loadingMessage || 'Loading requests...'"
    :checkbox-class="checkboxClass"
    select-all-aria-label="Select all requests"
    :columns="displayColumns"
    :page-size="pageSize"
    :get-row-id="rowId"
    :pagination-aria-label="paginationAriaLabel"
    :build-page-href="buildPageHref"
    :bulk-actions="bulkActions"
    bulk-submit-title="Apply selected action to checked requests"
    :bulk-form-id="bulkFormId"
    :bulk-scope="bulkScope"
    :bulk-error="bulkError"
    :bulk-submitting="isBulkSubmitting"
    @page-change="onPageChange"
    @bulk-submit="submitBulkAction"
  >
    <template #header-tools>
      <slot name="header-tools" />
    </template>

    <template #header-meta>
      <slot name="header-meta" />
    </template>

    <template #footer-meta="{ selectedCount }">
      <slot name="footer-meta" :selected-count="selectedCount" />
    </template>

    <template #row-cells="{ row }">
      <td class="align-top text-muted text-nowrap" style="width: 1%;">
        <a :href="membershipRequestDetailUrl(asRow(row).request_id)">Request #{{ asRow(row).request_id }}</a>
        <br>{{ formatMembershipTimestamp(asRow(row).requested_at) }}
      </td>
      <td class="align-top">
        <div>
          <template v-if="hasTargetLink(asRow(row))">
            <a :href="targetHref(asRow(row))">{{ membershipRequestTargetName(asRow(row).target) }}</a>
          </template>
          <template v-else>
            <span>{{ membershipRequestTargetName(asRow(row).target) }}</span>
            <span v-if="asRow(row).target.deleted" class="text-muted"> (deleted)</span>
          </template>
        </div>
        <div v-if="asRow(row).requested_by.show" class="text-muted small">
          Requested by:
          <a :href="userProfileUrl(asRow(row).requested_by.username)">{{ userLabel(asRow(row).requested_by.username, asRow(row).requested_by.full_name) }}</a>
          <span v-if="asRow(row).requested_by.deleted" class="text-muted"> (deleted)</span>
        </div>
        <div class="mt-2">
          <MembershipNotesCard
            :request-id="asRow(row).request_id"
            :summary-url="noteSummaryUrl(asRow(row))"
            :detail-url="noteDetailUrl(asRow(row))"
            :add-url="noteAddUrl(asRow(row))"
            :can-write="true"
          />
        </div>
      </td>
      <slot name="row-extra-columns" :row="asRow(row)" />
      <td class="align-top text-end" style="width: 15%;">
        <MembershipRequestRowActions :row="asRow(row)" :bootstrap="bootstrap" @open-action="emit('open-action', $event)" />
      </td>
    </template>

    <template #empty-state>
      <slot name="empty-state">No requests.</slot>
    </template>
  </TableBase>
</template>
