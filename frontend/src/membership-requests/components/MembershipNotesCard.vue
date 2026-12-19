<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from "vue";

import "./membershipNotes.css";

import GuardedButton from "../../shared/components/GuardedButton.vue";
import RepresentativeChange from "../../shared/components/RepresentativeChange.vue";
import { formatMembershipTimestamp } from "../../shared/dateFormatting";
import { membershipRequestDetailUrl, siteLogoUrl } from "../../shared/urlTemplates";
import { useMembershipNotes } from "../composables/useMembershipNotes";
import { ACTION_BUBBLE_BACKGROUND, noteActionIcon, noteActionLabel, noteBubbleBackground } from "../noteActions";
import type { ContactedEmail, NoteGroup } from "../types";
import ContactedEmailModal from "./ContactedEmailModal.vue";

// Pages only mount the card for viewers who may read the notes.
const props = defineProps<{
  requestId: number;
  summaryUrl: string;
  detailUrl: string;
  addUrl: string;
  canWrite: boolean;
  initialOpen?: boolean;
  targetType?: string;
  target?: string;
}>();

const CUSTOS_NAME = "Astra Custodia";
const LOGO_URL = siteLogoUrl();
const CUSTOS_BUBBLE_BORDER = "border: 1px dashed var(--bs-border-color)";

// Votes belong to one request, so a user's or organization's timeline takes messages only.
const canVote = computed(() => props.canWrite && !props.targetType);

const message = ref("");
const messagesEl = ref<HTMLElement | null>(null);
const {
  summary,
  details,
  isOpen,
  isDetailsLoading,
  isSummaryLoading,
  isSummaryUnavailable,
  error,
  postError,
  isPosting,
  noteCount,
  fetchSummary,
  fetchDetails,
  toggle,
  postNote,
  clearError,
} = useMembershipNotes({
  requestId: props.requestId,
  summaryUrl: props.summaryUrl,
  detailUrl: props.detailUrl,
  addUrl: props.addUrl,
  initialOpen: props.initialOpen ?? false,
  targetType: props.targetType,
  target: props.target,
});

function scrollToBottom(): void {
  nextTick(() => {
    if (messagesEl.value) {
      messagesEl.value.scrollTop = messagesEl.value.scrollHeight;
    }
  });
}

onMounted(async () => {
  await fetchSummary();
  if (isOpen.value) {
    await fetchDetails();
    scrollToBottom();
  }
});

async function onToggle(): Promise<void> {
  await toggle();
  if (isOpen.value) {
    await fetchDetails();
    scrollToBottom();
  }
}

async function submit(noteAction: string): Promise<void> {
  if (noteAction === "message" && !canSubmitMessage.value) {
    return;
  }
  await postNote(noteAction, message.value);
  if (!postError.value) {
    message.value = "";
    scrollToBottom();
  }
}

function onComposerKeydown(event: KeyboardEvent): void {
  if (event.key !== "Enter") {
    return;
  }
  if (!event.ctrlKey && !event.metaKey) {
    return;
  }
  event.preventDefault();
  void submit("message");
}

const voteText = computed(() => summary.value?.current_user_vote ?? "");
const canSubmitMessage = computed(() => message.value.trim().length > 0);
const approvalBadgeClass = computed(() => {
  if (!canVote.value) {
    return "text-bg-success";
  }
  return voteText.value === "approve" ? "text-bg-warning" : "text-bg-success";
});
const disapprovalBadgeClass = computed(() => {
  if (!canVote.value) {
    return "text-bg-danger";
  }
  return voteText.value === "disapprove" ? "text-bg-warning" : "text-bg-danger";
});
const collapseIconClass = computed(() => (isOpen.value ? "fa-minus" : "fa-plus"));
const footerError = computed(() => postError.value || error.value);
const noteCountLabel = computed(() => {
  if (isSummaryUnavailable.value) {
    return "!";
  }
  if (isSummaryLoading.value || summary.value === null) {
    return "...";
  }
  return String(noteCount.value);
});
const noteCountTitle = computed(() => {
  if (isSummaryUnavailable.value) {
    return "Note summary unavailable";
  }
  if (isSummaryLoading.value || summary.value === null) {
    return "Loading note summary";
  }
  return `${noteCount.value} Messages`;
});
const approvalsLabel = computed(() => (summary.value === null ? "..." : String(summary.value.approvals ?? 0)));
const disapprovalsLabel = computed(() => (summary.value === null ? "..." : String(summary.value.disapprovals ?? 0)));
// One modal per email, however many notes record it.
const contactedEmails = computed(() => {
  const emails = new Map<number, ContactedEmail>();
  for (const group of details.value?.groups ?? []) {
    for (const entry of group.entries) {
      if (entry.contacted_email) {
        emails.set(entry.contacted_email.email_id, entry.contacted_email);
      }
    }
  }
  return [...emails.values()];
});

function emailModalId(contactedEmail: ContactedEmail): string {
  return `membership-email-modal-${props.requestId}-${contactedEmail.email_id}`;
}

function groupName(group: NoteGroup): string {
  return group.is_custos ? CUSTOS_NAME : group.username;
}

function groupAvatar(group: NoteGroup): { src: string; class: string; style?: string; alt: string } {
  if (group.is_custos) {
    // The logo is transparent, so it keeps a white tile in both themes.
    return { src: LOGO_URL, class: "direct-chat-img", style: "object-fit: cover; background: #fff;", alt: CUSTOS_NAME };
  }
  const avatarUrl = details.value?.avatar_urls[group.username.toLowerCase()];
  if (avatarUrl) {
    return { src: avatarUrl, class: "direct-chat-img rounded-circle", style: "object-fit:cover;", alt: "User Avatar" };
  }
  return { src: LOGO_URL, class: "direct-chat-img", alt: "user image" };
}

// System notes get a dashed border; other people's messages get their author's colour. A neutral
// bubble follows the theme, so its text does too; author pastels keep the CSS's fixed dark text.
function bubbleStyle(group: NoteGroup, background: string, neutral: boolean): string {
  const style = `--bubble-bg: ${background}${neutral ? "; --bubble-fg: var(--bs-body-color)" : ""}`;
  return group.is_custos ? `${style}; ${CUSTOS_BUBBLE_BORDER}` : style;
}

// Only a user's or organization's timeline (targetType set) spans requests, so only it links to them.
function membershipRequestHref(group: NoteGroup): string {
  if (!props.targetType || group.membership_request_id === undefined) {
    return "";
  }
  return membershipRequestDetailUrl(group.membership_request_id);
}
</script>

<template>
  <div
    :id="`membership-notes-container-${requestId}`"
    :data-membership-notes-container="String(requestId)"
  >
    <div
      :id="`membership-notes-card-${requestId}`"
      class="card card-primary card-outline direct-chat direct-chat-primary mb-0"
      :class="{ 'collapsed-card': !isOpen }"
      :data-membership-notes-card="String(requestId)"
    >
      <div
        class="card-header membership-notes-header-compact"
        :data-membership-notes-toggle="String(requestId)"
        :data-membership-notes-header="String(requestId)"
        role="button"
        tabindex="0"
        aria-label="Toggle membership notes"
        style="cursor: pointer;"
        @click="onToggle()"
        @keydown.enter.prevent="onToggle()"
        @keydown.space.prevent="onToggle()"
      >
        <h3 class="card-title membership-notes-title text-truncate">Membership Committee Notes</h3>
        <div class="card-tools">
          <span
            :class="['badge', isSummaryUnavailable ? 'text-bg-warning' : 'text-bg-primary']"
            :title="noteCountTitle"
            :data-membership-notes-count="String(requestId)"
          >{{ noteCountLabel }}</span>
          <span v-if="canVote" :class="['badge', approvalBadgeClass]" title="Approvals" :data-membership-notes-approvals="String(requestId)">
            <i class="fas fa-thumbs-up"></i> {{ approvalsLabel }}
          </span>
          <span v-if="canVote" :class="['badge', disapprovalBadgeClass]" title="Disapprovals" :data-membership-notes-disapprovals="String(requestId)">
            <i class="fas fa-thumbs-down"></i> {{ disapprovalsLabel }}
          </span>
          <button
            type="button"
            class="btn btn-tool"
            aria-label="Collapse"
            title="Expand or collapse notes"
            :data-membership-notes-collapse="String(requestId)"
            @click.stop="onToggle()"
          >
            <i class="fas" :class="collapseIconClass" aria-hidden="true"></i>
          </button>
        </div>
      </div>
      <div v-if="isOpen" class="card-body">
        <div class="direct-chat-messages" :data-membership-notes-messages="String(requestId)" style="max-height: 260px;" ref="messagesEl">
          <div v-if="isDetailsLoading" class="text-muted small">Loading notes...</div>
          <div v-else-if="details?.groups.length">
            <div
              v-for="(group, groupIndex) in details.groups"
              :key="`${group.username}-${group.timestamp}`"
              class="direct-chat-msg"
              :class="{ end: group.is_self, 'mb-3': groupIndex + 1 < details.groups.length }"
            >
              <div class="direct-chat-infos clearfix">
                <template v-if="group.is_self">
                  <span class="direct-chat-name float-end">{{ groupName(group) }}</span>
                  <span class="direct-chat-timestamp float-start">
                    {{ formatMembershipTimestamp(group.timestamp) }}
                    <a v-if="group.membership_request_id && membershipRequestHref(group)" :href="membershipRequestHref(group)" class="text-muted ms-1">(req. #{{ group.membership_request_id }})</a>
                  </span>
                </template>
                <template v-else>
                  <span class="direct-chat-name float-start">{{ groupName(group) }}</span>
                  <span class="direct-chat-timestamp float-end">
                    <a v-if="group.membership_request_id && membershipRequestHref(group)" :href="membershipRequestHref(group)" class="text-muted me-1">(req. #{{ group.membership_request_id }})</a>
                    {{ formatMembershipTimestamp(group.timestamp) }}
                  </span>
                </template>
              </div>
              <img v-bind="groupAvatar(group)">
              <div class="membership-notes-bubbles">
                <div v-for="entry in group.entries" :key="`${entry.kind}-${entry.note_id}`">
                  <!-- eslint-disable-next-line vue/no-v-html -- rendered_html is sanitised server-side (membership_notes_timeline._render_membership_note_markdown: escaped, then the membership_note bleach profile) -->
                  <div v-if="entry.kind === 'message' && group.is_self" class="direct-chat-text membership-notes-self-bubble" v-html="entry.rendered_html"></div>
                  <!-- eslint-disable-next-line vue/no-v-html -- sanitised server-side, as above -->
                  <div v-else-if="entry.kind === 'message'" class="direct-chat-text membership-notes-bubble" :style="bubbleStyle(group, noteBubbleBackground(group.username, group.is_custos), group.is_custos)" v-html="entry.rendered_html"></div>
                  <div
                    v-else-if="entry.action"
                    class="direct-chat-text membership-notes-bubble"
                    :style="bubbleStyle(group, ACTION_BUBBLE_BACKGROUND, true)"
                  >
                    <i class="fas me-1" :class="noteActionIcon(entry.action)"></i>
                    {{ noteActionLabel(entry.action) }}
                    <button
                      v-if="entry.contacted_email"
                      type="button"
                      class="btn btn-link btn-sm p-0 ms-2"
                      data-bs-toggle="modal"
                      aria-label="View email"
                      :data-bs-target="`#${emailModalId(entry.contacted_email)}`"
                    >View email</button>
                    <div v-if="entry.action.type === 'representative_changed'" class="small">
                      <RepresentativeChange :old="entry.action.old ?? ''" :new="entry.action.new ?? ''" />
                    </div>
                    <div v-if="entry.request_resubmitted_diff_rows?.length" class="mt-2">
                      <details v-for="diffRow in entry.request_resubmitted_diff_rows" :key="diffRow.question" class="mt-1">
                        <summary>{{ diffRow.question }}</summary>
                        <div class="small text-muted mt-2">Previous response</div>
                        <div data-request-resubmitted-old style="white-space: pre-line;">{{ diffRow.old_value }}</div>
                        <div class="small text-muted mt-2">Updated response</div>
                        <div data-request-resubmitted-new style="white-space: pre-line;">{{ diffRow.new_value }}</div>
                      </details>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
          <div v-else class="text-muted small">No notes yet.</div>
        </div>
      </div>
      <div class="card-footer">
        <div v-if="footerError" class="alert alert-danger py-2 px-3 mb-2" role="alert" aria-live="polite">
          <div class="d-flex align-items-start justify-content-between" style="gap: .75rem;">
            <div>{{ footerError }}</div>
            <button type="button" class="btn-close" aria-label="Dismiss" title="Dismiss error message" :data-membership-notes-error-close="String(requestId)" @click="clearError()"></button>
          </div>
        </div>
        <form v-if="canWrite && isOpen" :data-membership-notes-form="String(requestId)" @submit.prevent="submit('message')">
          <div class="input-group">
            <textarea
              name="message"
              class="form-control"
              rows="2"
              placeholder="Type a note..."
              v-model="message"
              @keydown="onComposerKeydown"
            ></textarea>
            <GuardedButton
              type="submit"
              class="btn btn-outline-secondary rounded-start-0"
              data-note-action="message"
              aria-label="Send note"
              wrapper-class="d-flex"
              :blocked-reason="canSubmitMessage ? '' : 'Write a note first.'"
              :busy="isPosting"
              title="Send (Ctrl+Enter)"
              @click.prevent="submit('message')"
            >
              <i class="fas fa-paper-plane" aria-hidden="true"></i>
            </GuardedButton>
          </div>
          <div v-if="canVote" class="d-flex w-100 mt-1" role="group" aria-label="Vote actions">
            <button
              type="button"
              class="btn btn-outline-secondary btn-sm flex-fill py-1"
              data-note-action="vote_approve"
              :disabled="isPosting"
              title="Vote to approve"
              aria-label="Vote approve"
              @click="submit('vote_approve')"
            >
              <i class="fas fa-thumbs-up text-success" aria-hidden="true"></i>
            </button>
            <button
              type="button"
              class="btn btn-outline-secondary btn-sm flex-fill py-1"
              data-note-action="vote_disapprove"
              :disabled="isPosting"
              title="Vote to disapprove"
              aria-label="Vote disapprove"
              @click="submit('vote_disapprove')"
            >
              <i class="fas fa-thumbs-down text-danger" aria-hidden="true"></i>
            </button>
          </div>
        </form>
      </div>
    </div>
    <div :id="`membership-notes-modals-${requestId}`" :data-membership-notes-modals="String(requestId)">
      <ContactedEmailModal
        v-for="contactedEmail in contactedEmails"
        :key="contactedEmail.email_id"
        :modal-id="emailModalId(contactedEmail)"
        :contacted-email="contactedEmail"
      />
    </div>
  </div>
</template>