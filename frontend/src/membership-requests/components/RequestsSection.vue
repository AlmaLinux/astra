<script setup lang="ts">
// One queue of membership requests as cards, with its own selection, bulk action and paging, so
// an action on this section can never reach the other one's requests.
import { computed, ref, useId } from "vue";

import BulkActionForm from "../../shared/components/BulkActionForm.vue";
import ConfirmModal from "../../shared/components/ConfirmModal.vue";
import MembershipResponseAnswer from "../../shared/components/MembershipResponseAnswer.vue";
import PaginationNav from "../../shared/components/PaginationNav.vue";
import { useBulkSelection } from "../../shared/composables/useBulkSelection";
import { formatRelativeAgo, formatUtcDate, formatUtcDateTime } from "../../shared/dateFormatting";
import { postJson } from "../../shared/http";
import { plural } from "../../shared/plural";
import {
  fillUrlTemplate,
  membershipRequestDetailUrl,
  organizationDetailUrl,
  userProfileUrl,
} from "../../shared/urlTemplates";
import { userLabel } from "../../shared/userLabel";
import type {
  BulkAction,
  BulkActionResponse,
  MembershipRequestActionIntent,
  MembershipRequestRow,
  MembershipRequestsBootstrap,
} from "../types";
import {
  bulkResultSuccess,
  bulkResultWarning,
  canLinkMembershipRequestTarget,
  inKindDuesSummary,
  isInKindRenewal,
  membershipRequestTargetName,
  requestNames,
} from "../types";
import MembershipNotesCard from "./MembershipNotesCard.vue";
import MembershipRequestRowActions from "./MembershipRequestRowActions.vue";

const props = defineProps<{
  bootstrap: MembershipRequestsBootstrap;
  scope: "pending" | "on_hold";
  rows: MembershipRequestRow[];
  count: number;
  currentPage: number;
  pageSize: number;
  isLoading: boolean;
  error: string;
  buildPageHref: (pageNumber: number) => string;
  successMessage?: string;
}>();

const emit = defineEmits<{
  (event: "page-change", value: number): void;
  (event: "bulk-start"): void;
  (event: "bulk-success", payload: { scope: "pending" | "on_hold"; message: string }): void;
  (event: "bulk-approve-on-hold", payload: { requestIds: number[] }): void;
  (event: "open-action", payload: MembershipRequestActionIntent): void;
}>();

defineSlots<{
  "toolbar-tools"?(): any;
  "empty-state"(): any;
}>();

const SECTION_WORDS = {
  pending: {
    heading: "Pending",
    selectAll: "Select all pending",
    loading: "Loading pending requests...",
    pagination: "Pending pagination",
    checkboxClass: "request-checkbox--pending",
  },
  on_hold: {
    heading: "On hold",
    selectAll: "Select all on hold",
    loading: "Loading on-hold requests...",
    pagination: "On-hold pagination",
    checkboxClass: "request-checkbox--on-hold",
  },
};

// The pending queue's approve option is posted as "accept"; the server normalises it.
const BULK_ACTIONS = [
  { value: "accept", label: "Accept" },
  { value: "reject", label: "Reject" },
  { value: "ignore", label: "Ignore" },
];

const words = computed(() => SECTION_WORDS[props.scope]);
const headingId = useId();
const selectAllId = useId();
const isBulkSubmitting = ref(false);
// The server's answer to the last bulk action: an error, or what did not go through.
const bulkError = ref("");
// The requests Ignore is waiting to be confirmed for; empty while its dialog is closed.
const ignoreIds = ref<number[]>([]);
const ignoreTitle = computed(() => `Ignore ${ignoreIds.value.length} ${plural(ignoreIds.value.length, "request")}`);

const {
  selectedIds, selectedAction, validationError, allSelected, blockedReason, pagination,
  changePage, submit,
} = useBulkSelection({
  rows: () => props.rows,
  getRowId: (row) => (row as MembershipRequestRow).request_id,
  count: () => props.count,
  currentPage: () => props.currentPage,
  pageSize: () => props.pageSize,
  submitting: () => isBulkSubmitting.value,
  onPageChange: (page) => emit("page-change", page),
  onSubmit: (action, ids) => {
    if (action === "ignore") {
      bulkError.value = "";
      ignoreIds.value = ids.map(Number);
      return;
    }
    void applyBulkAction(action, ids.map(Number));
  },
});

async function applyBulkAction(action: string, requestIds: number[]): Promise<void> {
  emit("bulk-start");
  // Approving on-hold requests needs a justification, which the action dialog collects.
  if (props.scope === "on_hold" && action === "accept") {
    emit("bulk-approve-on-hold", { requestIds });
    return;
  }

  bulkError.value = "";
  isBulkSubmitting.value = true;
  const result = await postJson<BulkActionResponse>(
    props.bootstrap.bulkUrl,
    { bulk_action: action, bulk_scope: props.scope, selected: requestIds },
    "Failed to apply bulk action.",
  );
  isBulkSubmitting.value = false;
  if (!result.ok) {
    bulkError.value = result.error;
    return;
  }

  ignoreIds.value = [];
  const applied = action === "accept" ? "approve" : (action as BulkAction);
  emit("bulk-success", { scope: props.scope, message: bulkResultSuccess(applied, requestIds.length, result.data!) });
  // The rows still show the queue as it was selected from: the reload is not back yet.
  bulkError.value = bulkResultWarning(applied, requestIds.length, result.data!, requestNames(props.rows));
}

function noteUrl(template: string, row: MembershipRequestRow): string {
  return fillUrlTemplate(template, "__request_id__", row.request_id);
}

function targetHref(row: MembershipRequestRow): string {
  if (row.target.kind === "user" && row.target.username) {
    return userProfileUrl(row.target.username);
  }
  return organizationDetailUrl(row.target.organization_id ?? "");
}

// On-hold cards always have something beside the notes: how long they have been waiting.
function hasDetails(row: MembershipRequestRow): boolean {
  return row.responses.length > 0 || Boolean(row.on_hold_since);
}
</script>

<template>
  <section :aria-labelledby="headingId" :aria-busy="isLoading" :data-requests-section="scope">
    <h2 :id="headingId" class="h5">{{ words.heading }} <span class="badge text-bg-secondary">{{ count }}</span></h2>

    <div class="d-flex flex-wrap align-items-center gap-3 mb-2">
      <div class="form-check mb-0">
        <input :id="selectAllId" v-model="allSelected" type="checkbox" class="form-check-input" :class="words.checkboxClass">
        <label class="form-check-label small" :for="selectAllId">{{ words.selectAll }}</label>
      </div>
      <BulkActionForm
        v-model:action="selectedAction"
        :actions="BULK_ACTIONS"
        :selected-ids="selectedIds"
        :blocked-reason="blockedReason"
        :busy="isBulkSubmitting"
        :scope="scope"
        submit-title="Apply selected action to checked requests"
        @submit="submit"
      />
      <slot name="toolbar-tools" />
      <span v-if="selectedIds.length" class="small text-muted">Selected: {{ selectedIds.length }}</span>
    </div>
    <!-- While the Ignore dialog is open, it shows the error. -->
    <div v-if="!ignoreIds.length && (bulkError || validationError)" class="small text-danger mb-2" role="alert">{{ bulkError || validationError }}</div>
    <div v-if="successMessage" class="alert alert-success py-2" role="status">{{ successMessage }}</div>

    <ConfirmModal
      v-if="ignoreIds.length"
      :title="ignoreTitle"
      confirm-label="Ignore"
      confirm-class="btn-outline-secondary"
      confirm-test-id="bulk-ignore-confirm"
      :busy="isBulkSubmitting"
      :error="bulkError"
      @confirm="applyBulkAction('ignore', ignoreIds)"
      @close="ignoreIds = []"
    >
      {{ ignoreTitle }}? This does not approve the {{ plural(ignoreIds.length, "membership") }}, nor does it notify the {{ plural(ignoreIds.length, "user") }}.
    </ConfirmModal>

    <!-- Cards stay mounted through a reload, keeping open notes and typed text. A failed load
         empties the rows. -->
    <div v-if="error || rows.length === 0" class="card">
      <div class="card-body text-muted">
        <template v-if="error">{{ error }}</template>
        <template v-else-if="isLoading">{{ words.loading }}</template>
        <slot v-else name="empty-state" />
      </div>
    </div>

    <template v-else>
      <article v-for="row in rows" :key="row.request_id" class="card membership-request-card" :data-membership-request="row.request_id">
        <div class="card-header d-flex flex-wrap align-items-start gap-2">
          <input
            v-model="selectedIds"
            type="checkbox"
            name="selected"
            class="form-check-input flex-shrink-0"
            :class="words.checkboxClass"
            :value="String(row.request_id)"
            :aria-label="`Select request #${row.request_id}`"
          >
          <div class="membership-request-card-title">
            <div class="d-flex flex-wrap align-items-center gap-2">
              <span class="fw-bold text-break">
                <a v-if="canLinkMembershipRequestTarget(row.target)" :href="targetHref(row)">{{ membershipRequestTargetName(row.target) }}</a>
                <template v-else>{{ membershipRequestTargetName(row.target) }}</template>
                <span v-if="row.target.deleted" class="fw-normal text-muted"> (deleted)</span>
              </span>
              <span class="badge text-bg-secondary">{{ row.membership_type.name }}</span>
              <span v-if="row.is_renewal" class="badge text-bg-primary">Renewal</span>
              <span
                v-if="isInKindRenewal(row.dues)"
                class="badge text-bg-info"
                :data-membership-request-dues="row.request_id"
                :title="inKindDuesSummary(row.dues)"
              >In-kind</span>
              <span v-if="row.embargoed_country_code" class="badge text-bg-warning">
                <i class="fas fa-triangle-exclamation me-1" aria-hidden="true"></i>Embargoed country
              </span>
              <span class="small text-muted">
                <a :href="membershipRequestDetailUrl(row.request_id)" :aria-label="`Request #${row.request_id}`">#{{ row.request_id }}</a>,
                <span :title="formatUtcDateTime(row.requested_at)">{{ formatUtcDate(row.requested_at) }}</span>
              </span>
            </div>
            <div v-if="row.requested_by.show" class="small text-muted">
              Requested by:
              <template v-if="row.requested_by.deleted">{{ userLabel(row.requested_by.username, row.requested_by.full_name) }} (deleted)</template>
              <a v-else :href="userProfileUrl(row.requested_by.username)">{{ userLabel(row.requested_by.username, row.requested_by.full_name) }}</a>
            </div>
          </div>
          <MembershipRequestRowActions class="ms-auto" :row="row" :bootstrap="bootstrap" @open-action="emit('open-action', $event)" />
        </div>
        <div class="card-body" :class="{ 'membership-request-card-body': hasDetails(row) }">
          <div v-if="hasDetails(row)" class="small" data-membership-request-answers>
            <div v-if="row.on_hold_since" class="mb-2">
              <div class="text-muted">On hold since</div>
              <div :title="formatUtcDateTime(row.on_hold_since)">{{ formatUtcDate(row.on_hold_since) }} ({{ formatRelativeAgo(row.on_hold_since) }})</div>
            </div>
            <div v-for="response in row.responses" :key="response.question" class="mb-2">
              <div class="text-muted">{{ response.question }}</div>
              <div class="text-break" style="white-space: pre-wrap;"><MembershipResponseAnswer :segments="response.segments" /></div>
            </div>
          </div>
          <div data-membership-request-notes>
            <MembershipNotesCard
              :request-id="row.request_id"
              :summary-url="noteUrl(bootstrap.noteSummaryTemplate, row)"
              :detail-url="noteUrl(bootstrap.noteDetailTemplate, row)"
              :add-url="noteUrl(bootstrap.noteAddTemplate, row)"
              :can-write="true"
            />
          </div>
        </div>
      </article>
    </template>

    <PaginationNav
      v-if="count > 0"
      class="mb-3"
      :pagination="pagination"
      :build-page-href="buildPageHref"
      :aria-label="words.pagination"
      @page-change="changePage"
    />
  </section>
</template>
