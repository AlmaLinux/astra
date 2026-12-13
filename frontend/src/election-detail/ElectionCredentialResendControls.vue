<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";

import ComposeCard from "../email-tools/ComposeCard.vue";
import MailProgressModal from "../mail-progress/MailProgressModal.vue";
import { useMailProgress } from "../mail-progress/useMailProgress";
import { findComposeInstance, useComposeSaveHandlers } from "../email-tools/compose-actions";
import type { ComposeFieldSpec, ComposeTemplateOption, ComposeVariable } from "../email-tools/types";
import { select2JQuery } from "../shared/browserGlobals";
import GuardedButton from "../shared/components/GuardedButton.vue";
import VueModal from "../shared/components/VueModal.vue";
import { getJson, postJson } from "../shared/http";
import { plural } from "../shared/plural";
import { mailProgressProblem, type MailProgress } from "../mail-progress/types";
import type { ElectionCredentialResendBootstrap } from "./types";

interface TemplatePayload {
  subject: string;
  html_content: string;
  text_content: string;
  variables: { name: string; example: string }[];
  template_options: { id: number; name: string }[];
  selected_template_id: number | null;
}

const props = defineProps<{
  bootstrap: ElectionCredentialResendBootstrap;
}>();

const selectRef = ref<HTMLSelectElement | null>(null);
const modalRef = ref<HTMLElement | null>(null);
const username = ref("");
const select2Initialized = ref(false);

// Modal state
type ModalMode = "single" | "all" | "pending_voters";

const modalMode = ref<ModalMode | null>(null);
const isLoadingTemplate = ref(false);
const templateLoadError = ref("");
const isSubmitting = ref(false);
const submitError = ref("");
const successMessage = ref("");
// A send that only partly worked: shown instead of the success message.
const warningMessage = ref("");

// Emailing a whole electorate runs in the background, so the operator watches a
// progress bar instead of a spinner that gives no sign of how far it has got.
const { progress, percent, finished, failed, track, reset: resetProgress } = useMailProgress(
  props.bootstrap.reminderProgressApiUrl,
  () => closeProgress(),
);

// ComposeCard field state
const subjectValue = ref("");
const htmlContentValue = ref("");
const textContentValue = ref("");
const availableVariables = ref<ComposeVariable[]>([]);
const templateOptions = ref<ComposeTemplateOption[]>([]);
const selectedTemplateId = ref<number | null>(null);

const subjectField = computed<ComposeFieldSpec>(() => ({
  id: "credential-email-subject",
  name: "subject",
  value: subjectValue.value,
  cssClass: "form-control",
  attrs: {},
  errors: [],
  disabled: isSubmitting.value,
}));

const htmlContentField = computed<ComposeFieldSpec>(() => ({
  id: "credential-email-html",
  name: "html_content",
  value: htmlContentValue.value,
  cssClass: "form-control",
  rows: 12,
  attrs: {},
  errors: [],
  disabled: isSubmitting.value,
}));

const textContentField = computed<ComposeFieldSpec>(() => ({
  id: "credential-email-text",
  name: "text_content",
  value: textContentValue.value,
  cssClass: "form-control",
  rows: 12,
  attrs: {},
  errors: [],
  disabled: isSubmitting.value,
}));

const emptyPreview = { subject: "", html: "", text: "" };

const isOpen = computed(() => props.bootstrap.electionStatus === "open");

// The server only reports how many voters haven't voted, never who they are.
const pendingVoterCount = computed(() => props.bootstrap.pendingVoterCount ?? 0);
const canRemindPendingVoters = computed(() => isOpen.value && props.bootstrap.pendingVoterCount !== null);

const recipientCount = computed(() => {
  if (modalMode.value === "single") return 1;
  if (modalMode.value === "pending_voters") return pendingVoterCount.value;
  return props.bootstrap.eligibleUsernames.length;
});

const sendButtonLabel = computed(() => {
  const n = recipientCount.value;
  return `Send ${n} ${plural(n, "email")}`;
});

const singleButtonLabel = computed(() => isOpen.value ? "Send reminder" : "Send email");
const allButtonLabel = computed(() => isOpen.value ? "Send reminder to all" : "Send email to all");

const recipientLabel = computed(() => {
  if (modalMode.value === "single") {
    return username.value;
  }
  if (modalMode.value === "pending_voters") {
    const count = pendingVoterCount.value;
    return `${count} pending ${plural(count, "voter")}`;
  }
  const count = props.bootstrap.eligibleUsernames.length;
  return `all ${count} eligible ${plural(count, "voter")}`;
});

// The user whose info is shown in variable examples and the preview.
// Single-user: the selected user. Send-all: the first eligible user.
const previewUsername = computed(() => {
  if (modalMode.value === "single" && username.value) {
    return username.value;
  }
  return props.bootstrap.eligibleUsernames[0] ?? "";
});

const previewUrl = computed(() => {
  const base = props.bootstrap.credentialEmailPreviewUrl;
  if (!previewUsername.value) return base;
  const sep = base.includes("?") ? "&" : "?";
  return `${base}${sep}preview_username=${encodeURIComponent(previewUsername.value)}`;
});

async function openModal(mode: ModalMode): Promise<void> {
  modalMode.value = mode;
  isLoadingTemplate.value = true;
  templateLoadError.value = "";
  submitError.value = "";
  successMessage.value = "";
  warningMessage.value = "";

  try {
    let apiUrl = props.bootstrap.credentialEmailTemplateApiUrl;
    const targetUsername = mode === "single" ? username.value : (props.bootstrap.eligibleUsernames[0] ?? "");
    if (targetUsername) {
      const sep = apiUrl.includes("?") ? "&" : "?";
      apiUrl = `${apiUrl}${sep}preview_username=${encodeURIComponent(targetUsername)}`;
    }

    const payload = await getJson<TemplatePayload>(apiUrl);
    subjectValue.value = payload.subject || "";
    htmlContentValue.value = payload.html_content || "";
    textContentValue.value = payload.text_content || "";
    availableVariables.value = payload.variables || [];
    templateOptions.value = (payload.template_options || []).map((t) => ({ id: t.id, name: t.name }));
    selectedTemplateId.value = payload.selected_template_id ?? null;

    // Switch from "Loading..." to the ComposeCard before nextTick so the
    // compose container is in the DOM when initAll scans for it.
    isLoadingTemplate.value = false;

    // Let Vue render ComposeCard, then init CodeMirror + preview refresh.
    await nextTick();
    window.TemplatedEmailComposeRegistry?.initAll(modalRef.value ?? document);

    // Trigger an initial preview render now that CodeMirror is ready.
    const compose = findComposeInstance(modalRef.value);
    if (compose) {
      window.TemplatedEmailComposePreview?.schedulePreviewRefresh(compose, 0);
    }
  } catch {
    templateLoadError.value = "Unable to load the email template right now.";
    isLoadingTemplate.value = false;
  }
}

function closeModal(): void {
  modalMode.value = null;
}

function closeProgress(): void {
  const current = progress.value;
  if (current !== null) {
    const summary = `Queued ${isOpen.value ? "voting credential email" : "email"} for ${current.emailed} ${plural(current.emailed, "recipient")}.`;
    const problem = mailProgressProblem(current);
    if (problem) {
      warningMessage.value = `${summary} ${problem}`;
    } else {
      successMessage.value = summary;
    }
  }
  resetProgress();
}

// Wire up save / save-as event handlers via the centralized composable.
useComposeSaveHandlers({
  templateOptions,
  selectedTemplateId,
});

async function sendCredentials(): Promise<void> {
  if (isSubmitting.value) {
    return;
  }

  isSubmitting.value = true;
  submitError.value = "";

  const targetUsername = modalMode.value === "single" ? username.value : "";
  // The card's inputs are uncontrolled (and may be CodeMirror editors), so ask templated_email.js.
  const fields = findComposeInstance(modalRef.value)!.getValues();

  const result = await postJson<{ message: string; error?: string; mail_progress?: MailProgress | null }>(
    props.bootstrap.sendMailCredentialsApiUrl,
    {
      username: targetUsername,
      pending_voters_only: modalMode.value === "pending_voters",
      subject_template: fields.subject,
      html_template: fields.html,
      text_template: fields.text,
    },
    "Unable to send the credential emails right now.",
  );
  isSubmitting.value = false;
  if (!result.ok || result.data === null) {
    submitError.value = result.error;
    return;
  }

  modalMode.value = null;
  if (result.data.mail_progress != null) {
    track(result.data.mail_progress);
    return;
  }
  // `error` on a successful response means some emails could not be queued; `message` already names them.
  if (result.data.error) {
    warningMessage.value = result.data.message;
  } else {
    successMessage.value = result.data.message;
  }
}

// --- Select2 integration ---

function initSelect2(): void {
  const el = selectRef.value;
  if (!el || select2Initialized.value) {
    return;
  }

  const jquery = select2JQuery();
  if (jquery === null) {
    return;
  }

  select2Initialized.value = true;

  const $el = jquery(el);
  $el.select2?.({
    width: "100%",
    allowClear: true,
    placeholder: "Select an eligible voter",
  });

  $el.on?.("change select2:select select2:unselect select2:clear", () => {
    const val = $el.val?.();
    username.value = typeof val === "string" ? val : "";
  });
}

function onSelectionChange(event: Event): void {
  const target = event.target as HTMLSelectElement | null;
  username.value = target?.value || "";
}

watch(
  () => props.bootstrap.eligibleUsernames,
  async (usernames) => {
    if (usernames.length > 0 && !select2Initialized.value) {
      await nextTick();
      initSelect2();
    }
  },
  { flush: "post", immediate: true },
);
</script>

<template>
  <div data-election-credential-resend-vue-root>
    <div v-if="successMessage" class="alert alert-success" role="status">
      <p class="mb-0">{{ successMessage }}</p>
    </div>
    <div v-if="warningMessage" class="alert alert-warning" role="status">
      <p class="mb-0">{{ warningMessage }}</p>
    </div>

    <div class="d-flex align-items-center" style="gap: .5rem;">
      <div class="d-flex align-items-center" style="gap: .5rem; min-width: 0; flex: 1 1 auto;">
        <label class="visually-hidden" for="resend-credential-username">Username</label>
        <div style="min-width: 0; flex: 1 1 auto;">
          <select
            id="resend-credential-username"
            ref="selectRef"
            name="username"
            class="form-select"
            @change="onSelectionChange"
          >
            <option value=""></option>
            <option v-for="eligibleUsername in bootstrap.eligibleUsernames" :key="eligibleUsername" :value="eligibleUsername">
              {{ eligibleUsername }}
            </option>
          </select>
        </div>
        <GuardedButton
          data-testid="send-reminder-single"
          type="button"
          class="btn btn-outline-primary btn-sm"
          :blocked-reason="username ? '' : 'Select a voter first.'"
          :busy="progress !== null"
          :title="isOpen ? 'Send a credential reminder to the selected user' : 'Send an email to the selected user'"
          style="white-space: nowrap;"
          @click="openModal('single')"
        >
          {{ singleButtonLabel }}
        </GuardedButton>
      </div>

      <div class="ms-auto flex-shrink-0 d-flex align-items-center" style="gap: .5rem;">
        <GuardedButton
          v-if="canRemindPendingVoters"
          data-testid="send-reminder-pending-voters"
          type="button"
          class="btn btn-outline-primary btn-sm"
          :blocked-reason="pendingVoterCount ? '' : 'Every eligible voter has already voted.'"
          :busy="progress !== null"
          title="Send credential reminders to eligible voters who haven't voted yet"
          style="white-space: nowrap;"
          @click="openModal('pending_voters')"
        >
          Remind pending voters ({{ pendingVoterCount }})
        </GuardedButton>
        <GuardedButton
          data-testid="send-reminder-all"
          type="button"
          class="btn btn-outline-primary btn-sm"
          :blocked-reason="bootstrap.eligibleUsernames.length ? '' : 'There are no eligible voters to email.'"
          :busy="progress !== null"
          :title="isOpen ? 'Send credential reminders to all eligible voters' : 'Send an email to all eligible voters'"
          style="white-space: nowrap;"
          @click="openModal('all')"
        >
          {{ allButtonLabel }}
        </GuardedButton>
      </div>
    </div>

    <MailProgressModal
      v-if="progress"
      :progress="progress"
      :percent="percent"
      :finished="finished"
      :failed="failed"
      :running-title="isOpen ? 'Sending credential reminders...' : 'Sending emails...'"
      :finished-title="isOpen ? 'Reminders sent' : 'Emails sent'"
      :description="isOpen
        ? 'Each recipient is being emailed their own reminder with their voting link. This can take a few minutes.'
        : 'Each recipient is being emailed. This can take a few minutes.'"
      continue-label="Done"
      unit="credential email"
      @continue="closeProgress"
    />

    <!-- Compose + confirm modal -->
    <VueModal
      v-if="modalMode"
      :title="`${isOpen ? 'Send credential reminder to' : 'Send email to'} ${recipientLabel}`"
      size="xl"
      scrollable
      :dismissible="!isSubmitting"
      footer-class="justify-content-between"
      @close="closeModal"
    >
      <div ref="modalRef">
        <div v-if="isLoadingTemplate" class="text-muted">Loading template...</div>
        <div v-else-if="templateLoadError" class="alert alert-danger mb-0">{{ templateLoadError }}</div>
        <template v-else>
          <div v-if="submitError" class="alert alert-danger">{{ submitError }}</div>

          <p class="text-muted small mb-2">
            {{ isOpen
              ? 'Edit the email content below. Each recipient will receive their own personalized email with their unique voting credential and link.'
              : 'Edit the email content below. Each recipient will receive their own personalized email.'
            }}
          </p>

          <ComposeCard
            title="Credential email"
            :help-text="isOpen ? 'Customize the credential reminder email.' : 'Customize the email content.'"
            :show-card="false"
            :save-url-template="bootstrap.templateSaveUrlTemplate"
            :save-as-url="bootstrap.templateSaveAsUrl"
            :template-options="templateOptions"
            :selected-template-id="selectedTemplateId"
            :available-variables="availableVariables"
            :preview-url="previewUrl"
            :preview="emptyPreview"
            :subject-field="subjectField"
            :html-content-field="htmlContentField"
            :text-content-field="textContentField"
          >
            <template #hidden-fields>
              <input
                v-if="previewUsername"
                type="hidden"
                name="preview_username"
                data-compose-extra-field
                :value="previewUsername"
              >
            </template>
          </ComposeCard>
        </template>
      </div>
      <template v-if="!isLoadingTemplate && !templateLoadError" #footer>
        <button data-testid="send-credentials-cancel" type="button" class="btn btn-secondary" :disabled="isSubmitting" @click="closeModal">Cancel</button>
        <button
          data-testid="send-credentials-confirm"
          type="button"
          class="btn btn-danger"
          :disabled="isSubmitting"
          @click="sendCredentials"
        >
          <span v-if="isSubmitting">Sending...</span>
          <span v-else>{{ sendButtonLabel }}</span>
        </button>
      </template>
    </VueModal>
  </div>
</template>