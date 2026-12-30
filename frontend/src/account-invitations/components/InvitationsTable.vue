<script setup lang="ts">
import { computed, ref, watch } from "vue";

import MailProgressModal from "../../mail-progress/MailProgressModal.vue";
import { mailDeliverySummary, mailProgressProblem, type MailProgress } from "../../mail-progress/types";
import { useMailProgress } from "../../mail-progress/useMailProgress";
import DecisionNotice from "../../membership-requests/components/DecisionNotice.vue";
import ConfirmModal from "../../shared/components/ConfirmModal.vue";
import SearchInput from "../../shared/components/SearchInput.vue";
import TableBase, { type BulkSubmitPayload } from "../../shared/components/TableBase.vue";
import { formatUtcDate } from "../../shared/dateFormatting";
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
  // The applied search.
  q?: string;
}

const props = withDefaults(defineProps<Props>(), { q: "" });

const emit = defineEmits<{
  "page-change": [page: number];
  "search": [q: string];
  "bulk-success": [];
}>();

defineSlots<{ "tabs"?(): any }>();

const isProcessing = ref(false);
const bulkError = ref("");
const actionError = ref("");
const bulkSuccess = ref("");
const actionSuccess = ref("");
// A dismissed row takes its button with it, far down the list: this line takes the focus.
const dismissedNotice = ref<InstanceType<typeof DecisionNotice> | null>(null);
const searchText = ref(props.q);
watch(() => props.q, (q) => { searchText.value = q; });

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

const successMessage = computed(() => actionSuccess.value || bulkSuccess.value);
const scopeLabel = computed(() => (props.scope === "accepted" ? "Accepted" : "Waiting"));
const emptyMessage = computed(() => {
  if (props.q) {
    return `No ${props.scope === "accepted" ? "accepted" : "waiting"} invitations match '${props.q}'.`;
  }
  return props.scope === "accepted" ? "No accepted invitations." : "No invitations waiting.";
});

const columns = computed(() => [
  { key: "person", label: "Person" },
  { key: "organization", label: "Organization" },
  props.scope === "pending" ? { key: "sent", label: "Sent" } : { key: "accepted", label: "Accepted" },
  { key: "actions", label: "Actions", hideLabel: true },
]);

const bulkActions = computed(() => {
  const dismiss = { value: "dismiss", label: "Dismiss..." };
  return props.scope === "pending" ? [{ value: "resend", label: "Resend" }, dismiss] : [dismiss];
});

function rowId(row: unknown): string | number {
  return (row as AccountInvitationRow).invitation_id;
}

function invitationRow(row: unknown): AccountInvitationRow {
  return row as AccountInvitationRow;
}

function personName(row: AccountInvitationRow): string {
  return row.full_name || row.email;
}

// The account that used the invitation, and any other account with its email address.
function accounts(row: unknown): { used: string; others: readonly string[] } {
  const { accepted_username: accepted = "", freeipa_matched_usernames: matched = [] } = invitationRow(row);
  const used = accepted || (matched.length === 1 ? matched[0] : "");
  return { used, others: matched.filter((username) => username !== used) };
}

// The date of the last mail stays on one line; how often it was resent may wrap below it.
function sentText(row: unknown): { date: string; resent: string } {
  const { send_count: sends, last_sent_at: lastSent } = invitationRow(row);
  if (sends === 0) {
    return { date: "Not sent", resent: "" };
  }
  const resends = sends - 1;
  const times = resends === 1 ? "once" : resends === 2 ? "twice" : `${resends} times`;
  return { date: formatUtcDate(lastSent), resent: resends > 0 ? `, resent ${times}` : "" };
}

function clearInlineErrors(): void {
  bulkError.value = "";
  actionError.value = "";
  bulkSuccess.value = "";
  actionSuccess.value = "";
  dismissedNotice.value!.clear();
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

// The dismissal waiting for its confirmation: one row's button, or the bulk action's rows.
const dismissal = ref<{ rows: AccountInvitationRow[]; bulk: boolean } | null>(null);
const dismissError = ref("");

const dismissWording = computed(() => {
  const rows = dismissal.value?.rows ?? [];
  const one = rows.length === 1;
  const title = one ? `Dismiss the invitation for ${personName(rows[0])}?` : `Dismiss ${rows.length} invitations?`;
  if (props.scope === "accepted") {
    return {
      title,
      text: `${one ? "It leaves" : "They leave"} this list; no account changes. The ${one ? "link in the mail" : "links in the mails"} stopped counting when the invitation was accepted.`,
      claim: "",
    };
  }
  // Dismissal stops only the invitation's own token: registration and sign-in stay open to anyone,
  // and an organization's claim link is signed for the organization, not for the invitation.
  const organizations = rows.flatMap((row) => (row.organization_name ? [row.organization_name] : []));
  return {
    title,
    text: `${one ? "It leaves" : "They leave"} this list and can't be resent. The ${one ? "links in the mail" : "links in the mails"} still work for registering and signing in, but Astra no longer connects that account to the invitation.`,
    claim: organizations.length === 0
      ? ""
      : one ? `The link to claim ${organizations[0]} keeps working.` : "Links to claim an organization keep working.",
  };
});

function askToDismiss(rows: AccountInvitationRow[], bulk: boolean): void {
  clearInlineErrors();
  dismissError.value = "";
  dismissal.value = { rows, bulk };
}

async function dismiss(): Promise<void> {
  if (dismissal.value === null) {
    return;
  }
  const { rows, bulk } = dismissal.value;
  isProcessing.value = true;
  dismissError.value = "";
  const result = bulk
    ? await postJson<{ dismissed: number }>(
      props.bootstrap.bulkApiUrl,
      { bulk_action: "dismiss", bulk_scope: props.scope, selected: rows.map((row) => row.invitation_id) },
      "Failed to perform bulk action.",
    )
    : await postJson<{ dismissed?: number }>(
      fillUrlTemplate(props.bootstrap.dismissApiUrl, "__invitation_id__", rows[0].invitation_id),
      undefined,
      "Failed to dismiss invitation.",
    );
  isProcessing.value = false;
  if (!result.ok || result.data === null) {
    dismissError.value = result.error;
    return;
  }

  dismissal.value = null;
  // The single dismissal's answer has no count.
  const dismissed = result.data.dismissed ?? 1;
  void dismissedNotice.value!.show({
    lead: rows.length === 1 && dismissed === 1
      ? `Invitation for ${personName(rows[0])} dismissed.`
      : `${dismissed} ${plural(dismissed, "invitation")} dismissed.`,
    rest: "",
  });
  emit("bulk-success");
}

async function handleBulkAction(payload: BulkSubmitPayload): Promise<void> {
  clearInlineErrors();

  if (!payload.action || payload.selectedIds.length === 0) {
    bulkError.value = "Please select an action and at least one invitation.";
    return;
  }

  if (payload.action === "dismiss") {
    askToDismiss(props.rows.filter((row) => payload.selectedIds.includes(String(row.invitation_id))), true);
    return;
  }

  isProcessing.value = true;
  const result = await postJson<{ mail_progress?: MailProgress }>(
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

  // Resending queues one email per invitation in the background; follow that
  // run rather than claiming a result that has not happened yet.
  if (result.data.mail_progress) {
    track(result.data.mail_progress);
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

  <ConfirmModal
    v-if="dismissal"
    id="dismiss-invitation-modal"
    :title="dismissWording.title"
    confirm-label="Dismiss"
    confirm-test-id="confirm-dismiss"
    :busy="isProcessing"
    :error="dismissError"
    @confirm="dismiss"
    @close="dismissal = null"
  >
    <p class="mb-0">{{ dismissWording.text }}</p>
    <p v-if="dismissWording.claim" class="mt-2 mb-0">{{ dismissWording.claim }}</p>
  </ConfirmModal>

  <DecisionNotice ref="dismissedNotice" />

  <TableBase
    :rows="rows"
    :count="count"
    :current-page="currentPage"
    :is-loading="isLoading"
    :error="error"
    :loading-message="`Loading ${scopeLabel.toLowerCase()} invitations...`"
    :checkbox-class="`invitation-checkbox invitation-checkbox--${scope}`"
    :select-all-aria-label="`Select all ${scopeLabel.toLowerCase()} invitations`"
    :columns="columns"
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
    stacked
    @page-change="emit('page-change', $event)"
    @bulk-submit="handleBulkAction"
  >
    <template v-if="$slots.tabs" #tabs>
      <slot name="tabs" />
    </template>

    <template #header-meta>
      <SearchInput
        v-model="searchText"
        name="q"
        width="min(300px, 100%)"
        label="Search name, email or note"
        placeholder="Search name, email or note"
        submit-title="Search invitations"
        @submit="emit('search', searchText.trim())"
      />
    </template>

    <template #footer-meta="{ selectedCount }">
      <span v-if="selectedCount > 0" class="ms-2">Selected: {{ selectedCount }}</span>
    </template>

    <template #row-cells="{ row }">
      <td class="text-break">
        <div class="fw-bold">{{ personName(invitationRow(row)) }}</div>
        <div v-if="invitationRow(row).full_name" class="small text-muted">{{ invitationRow(row).email }}</div>
        <template v-if="scope === 'accepted'">
          <div v-if="accounts(row).used" class="small">
            Account <a :href="userProfileUrl(accounts(row).used)">{{ accounts(row).used }}</a>
          </div>
          <div v-if="accounts(row).others.length" class="small">
            {{ accounts(row).used ? "Also matches" : "Matches several accounts:" }}
            <template v-for="(username, index) in accounts(row).others" :key="username">
              <a :href="userProfileUrl(username)">{{ username }}</a><span v-if="index < accounts(row).others.length - 1">, </span>
            </template>
          </div>
        </template>
      </td>
      <td>
        <a v-if="invitationRow(row).organization_id" :href="organizationDetailUrl(invitationRow(row).organization_id!)">{{ invitationRow(row).organization_name }}</a>
        <!-- A dash fills the table's column; a phone's block just leaves the line out. -->
        <span v-else class="d-none d-md-inline">-</span>
        <div v-if="invitationRow(row).note" class="small text-muted">{{ invitationRow(row).note }}</div>
      </td>
      <td v-if="scope === 'pending'" class="small" :data-stack-label="invitationRow(row).send_count ? 'Sent' : undefined" data-sent>
        <span class="text-nowrap">{{ sentText(row).date }}</span>{{ sentText(row).resent }}
      </td>
      <td v-else class="small" data-stack-label="Accepted">
        <span class="text-nowrap">{{ formatUtcDate(invitationRow(row).accepted_at) }}</span>
        <div v-if="invitationRow(row).last_sent_at" class="text-muted text-nowrap">sent {{ formatUtcDate(invitationRow(row).last_sent_at) }}</div>
      </td>
      <td class="text-end text-nowrap stack-actions">
        <form v-if="scope === 'pending'" class="d-inline me-2" @submit.prevent="handleResend(invitationRow(row).invitation_id)">
          <button
            type="submit"
            :disabled="isProcessing"
            class="btn btn-sm btn-outline-primary"
            title="Resend invitation email"
          >
            Resend
          </button>
        </form>
        <button
          type="button"
          :disabled="isProcessing"
          class="btn btn-sm btn-outline-secondary"
          title="Dismiss this invitation"
          data-test="dismiss-invitation"
          @click="askToDismiss([invitationRow(row)], false)"
        >
          Dismiss...
        </button>
      </td>
    </template>

    <template #empty-state>{{ emptyMessage }}</template>
  </TableBase>
</template>
