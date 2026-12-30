<script setup lang="ts">
import { computed, ref } from "vue";

import MembershipResponseAnswer from "../../shared/components/MembershipResponseAnswer.vue";
import RepresentativeChange from "../../shared/components/RepresentativeChange.vue";
import SearchInput from "../../shared/components/SearchInput.vue";
import TableBase from "../../shared/components/TableBase.vue";
import { formatUtcDate, formatUtcDateTime } from "../../shared/dateFormatting";
import { formatUsd, membershipLogActionLabel, terminationReasonLabel } from "../../shared/membershipPresentation";
import { membershipRequestDetailUrl, organizationDetailUrl, organizationInvoiceUrl, userProfileUrl } from "../../shared/urlTemplates";
import type { AuditLogRow } from "../types";

const props = defineProps<{
  rows: AuditLogRow[];
  count: number;
  currentPage: number;
  pageSize: number;
  q: string;
  // False when the user directory was unavailable to search names in.
  namesSearched: boolean;
  isLoading: boolean;
  error: string;
  buildPageHref: (pageNumber: number) => string;
}>();

const emit = defineEmits<{
  (event: "page-change", value: number): void;
  (event: "search", value: string): void;
}>();

const searchText = ref(props.q);

const columns = computed(() => [
  { key: "when", label: "When", width: "1%", noWrap: true },
  { key: "who", label: "Who", width: "1%", noWrap: true },
  { key: "target", label: "Target", width: "1%", noWrap: true },
  { key: "membership", label: "Membership", width: "1%", noWrap: true },
  { key: "action", label: "Action" },
]);

function rowId(row: unknown): string | number {
  return (row as AuditLogRow).log_id;
}

function asRow(row: unknown): AuditLogRow {
  return row as AuditLogRow;
}

function submitSearch(): void {
  emit("search", searchText.value.trim());
}

// Actors that are the system, not a person with a profile: CUSTOS ("-"), and "system" on older rows.
const SYSTEM_ACTORS = new Set(["-", "system"]);

function invoiceHref(row: AuditLogRow): string {
  const invoice = row.invoice;
  if (!invoice?.available || invoice.organization_id === null) {
    return "";
  }
  return organizationInvoiceUrl(invoice.organization_id, invoice.number);
}

function targetHref(row: AuditLogRow): string {
  if (row.target.deleted) {
    return "";
  }
  if (row.target.kind === "user") {
    return userProfileUrl(row.target.name);
  }
  if (row.target.id === null) {
    return "";
  }
  return organizationDetailUrl(row.target.id);
}

function requestHref(row: AuditLogRow): string {
  if (!row.request) {
    return "";
  }
  return membershipRequestDetailUrl(row.request.request_id);
}
</script>

<template>
  <TableBase
    :rows="rows"
    :count="count"
    :current-page="currentPage"
    :is-loading="isLoading"
    :error="error"
    loading-message="Loading membership audit log..."
    checkbox-class="audit-log-checkbox"
    :columns="columns"
    :page-size="pageSize"
    :get-row-id="rowId"
    pagination-aria-label="Membership audit log pagination"
    :build-page-href="buildPageHref"
    :show-selection="false"
    stacked
    @page-change="emit('page-change', $event)"
  >
    <template v-if="q && !namesSearched" #header-tools>
      <div class="small text-danger" role="alert">
        Names can't be searched right now because the user directory is unavailable.
      </div>
    </template>

    <template #header-meta>
      <SearchInput
        v-model="searchText"
        data-audit-log-search-form
        name="q"
        width="min(340px, 100%)"
        label="Search name, username or organization"
        placeholder="Search name, username or organization"
        submit-title="Search audit log"
        @submit="submitSearch"
      />
    </template>

    <template #empty-state>
      <template v-if="q">
        Nothing found for '{{ q }}'. Searched {{ namesSearched ? "names, usernames" : "usernames" }} and organizations.
      </template>
      <template v-else>No audit log entries.</template>
    </template>

    <!-- On a phone: action and date first, then whom and what, then who did it. -->
    <template #row-cells="{ row }">
      <td class="text-muted text-nowrap stack-aside" style="width: 1%;">
        <div v-if="asRow(row).request" class="d-none d-md-block">
          <a :href="requestHref(asRow(row))">Request #{{ asRow(row).request?.request_id }}</a>
        </div>
        <div>{{ formatUtcDateTime(asRow(row).created_at) }}</div>
      </td>
      <td class="stack-last" data-stack-label="By">
        <a v-if="!SYSTEM_ACTORS.has(asRow(row).actor_username)" :href="userProfileUrl(asRow(row).actor_username)">{{ asRow(row).actor_username }}</a>
        <template v-else>{{ asRow(row).actor_username }}</template>
        <span v-if="asRow(row).request" class="d-md-none">, <a :href="requestHref(asRow(row))">request #{{ asRow(row).request?.request_id }}</a></span>
      </td>
      <td class="stack-inline">
        <template v-if="targetHref(asRow(row))">
          <a :href="targetHref(asRow(row))">{{ asRow(row).target.name }}</a>
        </template>
        <template v-else>
          <span>{{ asRow(row).target.name }}</span>
          <span v-if="asRow(row).target.deleted" class="text-muted"> (deleted)</span>
        </template>
      </td>
      <td class="stack-inline"><span class="membership-name">{{ asRow(row).membership_name }}</span></td>
      <td class="stack-first stack-title">
        {{ membershipLogActionLabel(asRow(row).action, asRow(row).request !== null) }}
        <div v-if="asRow(row).invoice" class="small">
          <a
            v-if="invoiceHref(asRow(row))"
            :href="invoiceHref(asRow(row))"
            target="_blank"
            rel="noopener"
            title="Download the invoice (PDF)"
          ><i class="fas fa-file-pdf me-1" />{{ asRow(row).invoice?.number }}</a>
          <span v-else>{{ asRow(row).invoice?.number }}</span>
        </div>
        <div v-if="asRow(row).representative" class="small text-muted">
          <RepresentativeChange v-bind="asRow(row).representative!" />
        </div>
        <div v-if="asRow(row).previous_expires_at" class="small text-muted">
          {{ formatUtcDate(asRow(row).previous_expires_at) }} → {{ formatUtcDate(asRow(row).expires_at) }}
        </div>
        <div v-else-if="asRow(row).expires_at" class="small text-muted">
          Expires {{ formatUtcDate(asRow(row).expires_at) }}
        </div>
        <div v-if="asRow(row).dues" class="small text-muted">
          {{ formatUsd(asRow(row).dues?.old_usd ?? 0) }} → {{ formatUsd(asRow(row).dues?.new_usd ?? 0) }}
          (standard {{ formatUsd(asRow(row).dues?.default_usd ?? 0) }})
        </div>
        <div v-if="asRow(row).reason" class="small text-muted" style="white-space: pre-wrap;">{{ asRow(row).reason }}</div>
        <div v-if="asRow(row).termination_reason_category" class="small text-muted">
          Reason: {{ terminationReasonLabel(asRow(row).termination_reason_category ?? "") }}
        </div>
        <details v-if="asRow(row).request?.responses.length" class="mt-1">
          <summary class="small text-muted">Request responses</summary>
          <div class="mt-2">
            <div v-for="responseItem in asRow(row).request?.responses || []" :key="responseItem.question">
              <div class="small text-muted fw-bold">{{ responseItem.question }}</div>
              <div class="small" style="white-space: pre-wrap;"><MembershipResponseAnswer :segments="responseItem.segments" /></div>
            </div>
          </div>
        </details>
      </td>
    </template>
  </TableBase>
</template>

<style scoped>
/* On a phone the membership is a badge beside whom it concerns. */
@media (max-width: 767.98px) {
  .membership-name {
    padding: 0.15rem 0.45rem;
    border-radius: var(--bs-border-radius-sm);
    background-color: var(--bs-secondary);
    color: var(--bs-white);
    font-size: 0.8em;
    font-weight: 700;
  }
}
</style>
