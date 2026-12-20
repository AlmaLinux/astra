<script setup lang="ts">
import { computed, ref } from "vue";

import MailProgressModal from "../../mail-progress/MailProgressModal.vue";
import { mailDeliverySummary, mailProgressProblem, type MailProgress } from "../../mail-progress/types";
import { useMailProgress } from "../../mail-progress/useMailProgress";
import TableBase, { type BulkSubmitPayload } from "../../shared/components/TableBase.vue";
import { formatUtcDateTime12h } from "../../shared/dateFormatting";
import { postJson } from "../../shared/http";
import { plural } from "../../shared/plural";
import { fillUrlTemplate, organizationDetailUrl, userProfileUrl } from "../../shared/urlTemplates";
import type { AccountInvitationRow, AccountInvitationsBootstrap } from "../types";

interface Props {
  bootstrap: AccountInvitationsBootstrap;
  rows: readonly AccountInvitationRow[];
  count: number;
  currentPage: number;
  isLoading: boolean;
  error: string | null;
  scope: "pending" | "accepted";
  buildPageHref: (pageNumber: number) => string;
}

const props = defineProps<Props>();

const emit = defineEmits<{
  "page-change": [page: number];
  "bulk-success": [];
}>();

const isProcessing = ref(false);
const bulkError = ref("");
const { progress, percent, finished, failed, track, reset: resetProgress } = useMailProgress(
  props.bootstrap.mailProgressApiUrl,
  () => finishProgress(),
);

function finishProgress(): void {
  const current = progress.value;
  if (current !== null) {
    const delivery = mailDeliverySummary(current);
    bulkSuccess.value = `Queued ${current.emailed} ${plural(current.emailed, "invitation")} for resending${delivery ? ` (${delivery})` : ""}`;
    actionError.value = mailProgressProblem(current);
  }
  resetProgress();
  emit("bulk-success");
}
const actionError = ref("");
const bulkSuccess = ref("");
const actionSuccess = ref("");

const scopeLabel = computed(() => (props.scope === "accepted" ? "Accepted" : "Pending"));
const successMessage = computed(() => actionSuccess.value || bulkSuccess.value);

const columns = computed(() => {
  if (props.scope === "pending") {
    return [
      { key: "email", label: "Email" },
      { key: "full-name", label: "Full name" },
      { key: "organization", label: "Organization" },
      { key: "note", label: "Note" },
      { key: "invited-by", label: "Invited by" },
      { key: "invited-at", label: "Invited at" },
      { key: "last-sent", label: "Last sent" },
      { key: "send-count", label: "Send count" },
      { key: "actions", label: "Actions", align: "right" as const },
    ];
  }

  return [
    { key: "email", label: "Email" },
    { key: "full-name", label: "Full name" },
    { key: "organization", label: "Organization" },
    { key: "note", label: "Note" },
    { key: "status", label: "Status" },
    { key: "accepted-at", label: "Accepted at" },
    { key: "actions", label: "Actions", align: "right" as const },
  ];
});

const bulkActions = computed(() => {
  if (props.scope === "pending") {
    return [
      { value: "resend", label: "Resend" },
      { value: "dismiss", label: "Dismiss" },
    ];
  }
  return [{ value: "dismiss", label: "Dismiss" }];
});

function rowId(row: unknown): string | number {
  return (row as AccountInvitationRow).invitation_id;
}

function invitationRow(row: unknown): AccountInvitationRow {
  return row as AccountInvitationRow;
}

function matchedUsernames(row: unknown): readonly string[] {
  return invitationRow(row).freeipa_matched_usernames ?? [];
}

function clearInlineErrors(): void {
  bulkError.value = "";
  actionError.value = "";
  bulkSuccess.value = "";
  actionSuccess.value = "";
}

async function handleResend(invitationId: number): Promise<void> {
  clearInlineErrors();
  isProcessing.value = true;
  const result = await postJson<{ result: "queued" | "accepted" }>(
    fillUrlTemplate(props.bootstrap.resendApiUrl, "__invitation_id__", invitationId),
    undefined,
    "Failed to resend invitation.",
  );
  isProcessing.value = false;
  if (!result.ok || result.data === null) {
    actionError.value = result.error;
    return;
  }

  const email = props.rows.find((candidate) => candidate.invitation_id === invitationId)?.email ?? "";
  // The server skips the resend when the email has gained an account meanwhile.
  actionSuccess.value = result.data.result === "accepted"
    ? `${email} already has an account; the invitation is now accepted.`
    : `Invitation resent to ${email}`;
  emit("bulk-success");
}

async function handleDismiss(invitationId: number): Promise<void> {
  clearInlineErrors();
  isProcessing.value = true;
  const result = await postJson(
    fillUrlTemplate(props.bootstrap.dismissApiUrl, "__invitation_id__", invitationId),
    undefined,
    "Failed to dismiss invitation.",
  );
  isProcessing.value = false;
  if (!result.ok) {
    actionError.value = result.error;
    return;
  }

  actionSuccess.value = "Invitation dismissed";
  emit("bulk-success");
}

async function handleBulkAction(payload: BulkSubmitPayload): Promise<void> {
  clearInlineErrors();

  if (!payload.action || payload.selectedIds.length === 0) {
    bulkError.value = "Please select an action and at least one invitation.";
    return;
  }

  isProcessing.value = true;
  const result = await postJson<{ dismissed?: number; mail_progress?: MailProgress }>(
    props.bootstrap.bulkApiUrl,
    {
      bulk_action: payload.action,
      bulk_scope: props.scope,
      selected: payload.selectedIds.map((id) => Number.parseInt(id, 10)).filter((id) => !Number.isNaN(id)),
    },
    "Failed to perform bulk action.",
  );
  isProcessing.value = false;
  if (!result.ok || result.data === null) {
    bulkError.value = result.error;
    return;
  }

  if (payload.action === "resend") {
    // Resending queues one email per invitation in the background; follow that
    // run rather than claiming a result that has not happened yet.
    if (result.data.mail_progress) {
      track(result.data.mail_progress);
    }
  } else {
    // The dismiss response always carries the count; `dismissed` is optional only because resend replies omit it.
    const dismissed = result.data.dismissed ?? 0;
    bulkSuccess.value = `Dismissed ${dismissed} ${plural(dismissed, "invitation")}`;
  }
  emit("bulk-success");
}
</script>

<template>
  <MailProgressModal
    v-if="progress"
    :progress="progress"
    :percent="percent"
    :finished="finished"
    :failed="failed"
    running-title="Resending invitations..."
    finished-title="Invitations queued"
    description="Each selected invitation is being emailed again. This can take a few minutes."
    continue-label="Done"
    unit="invitation"
    @continue="finishProgress"
  />

  <TableBase
    :rows="rows"
    :count="count"
    :current-page="currentPage"
    :is-loading="isLoading"
    :error="error"
    :loading-message="scope === 'pending' ? 'Loading pending invitations...' : 'Loading accepted invitations...'"
    :checkbox-class="`invitation-checkbox invitation-checkbox--${scope}`"
    :select-all-aria-label="`Select all ${scope} invitations`"
    :columns="columns"
    :empty-message="scope === 'accepted' ? 'No accepted invitations.' : 'No pending invitations.'"
    :get-row-id="rowId"
    :pagination-aria-label="`${scopeLabel} pagination`"
    :build-page-href="buildPageHref"
    :bulk-actions="bulkActions"
    bulk-action-placeholder="Bulk action…"
    bulk-submit-title="Apply selected action to checked invitations"
    bulk-validation-message="Please select an action and at least one invitation."
    :bulk-form-id="`bulk-invitations-${scope}-form`"
    :bulk-scope="scope"
    :bulk-error="bulkError"
    :bulk-submitting="isProcessing"
    :header-error="actionError"
    :header-success="successMessage"
    :page-size="bootstrap.pageSize"
    @page-change="emit('page-change', $event)"
    @bulk-submit="handleBulkAction"
  >
    <template #header-meta>
      <div class="text-muted">{{ scopeLabel }}: {{ count }}</div>
    </template>

    <template #footer-meta="{ selectedCount }">
      <span v-if="selectedCount > 0" class="ms-2">Selected: {{ selectedCount }}</span>
    </template>

    <template #row-cells="{ row }">
      <td>{{ invitationRow(row).email }}</td>
      <td>{{ invitationRow(row).full_name }}</td>
      <td>
        <span v-if="invitationRow(row).organization_id">
          <a :href="organizationDetailUrl(invitationRow(row).organization_id!)">{{ invitationRow(row).organization_name }}</a>
        </span>
        <span v-else>-</span>
      </td>
      <td>{{ invitationRow(row).note }}</td>

      <template v-if="scope === 'pending'">
        <td>{{ invitationRow(row).invited_by_username }}</td>
        <td>{{ formatUtcDateTime12h(invitationRow(row).invited_at) }}</td>
        <td>{{ invitationRow(row).last_sent_at ? formatUtcDateTime12h(invitationRow(row).last_sent_at || null) : "-" }}</td>
        <td>{{ invitationRow(row).send_count }}</td>
      </template>

      <template v-else>
        <td>
          <template v-if="matchedUsernames(row).length > 1">
            Accepted (multiple matches)
            <div class="text-muted small">
              <template v-for="(username, idx) in matchedUsernames(row)" :key="username">
                <a :href="userProfileUrl(username)">{{ username }}</a><span v-if="idx < matchedUsernames(row).length - 1">, </span>
              </template>
            </div>
            <div v-if="invitationRow(row).accepted_username" class="text-muted small">
              as <a :href="userProfileUrl(invitationRow(row).accepted_username!)">{{ invitationRow(row).accepted_username }}</a>
            </div>
          </template>
          <template v-else>
            Accepted
            <div v-if="invitationRow(row).accepted_username" class="text-muted small">
              as <a :href="userProfileUrl(invitationRow(row).accepted_username!)">{{ invitationRow(row).accepted_username }}</a>
            </div>
          </template>
        </td>
        <td>{{ formatUtcDateTime12h(invitationRow(row).accepted_at || null) }}</td>
      </template>

      <td class="text-end">
        <form v-if="scope === 'pending'" class="d-inline" @submit.prevent="handleResend(invitationRow(row).invitation_id)">
          <button
            type="submit"
            :disabled="isProcessing"
            class="btn btn-sm btn-outline-primary"
            title="Resend invitation email"
          >
            Resend
          </button>
        </form>
        <form class="d-inline" @submit.prevent="handleDismiss(invitationRow(row).invitation_id)">
          <button
            type="submit"
            :disabled="isProcessing"
            class="btn btn-sm btn-outline-secondary"
            title="Dismiss this invitation"
          >
            Dismiss
          </button>
        </form>
      </td>
    </template>

    <template #empty-state>{{ scope === 'accepted' ? 'No accepted invitations.' : 'No pending invitations.' }}</template>

  </TableBase>
</template>
