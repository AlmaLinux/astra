<script setup lang="ts">
// The dialog, progress and outcome of emailing an election's voters. The page's own buttons go in
// the slot and open it.
import { computed, ref } from "vue";

import ComposeCard from "../email-tools/ComposeCard.vue";
import { htmlPreviewDocument, PREVIEW_UNAVAILABLE_HTML, textPreviewDocument } from "../email-tools/previewDocument";
import type { ComposeFieldSpec, ComposeVariable } from "../email-tools/types";
import { useComposeCard } from "../email-tools/useComposeCard";
import MailProgressModal from "../mail-progress/MailProgressModal.vue";
import { mailDeliverySummary, mailProgressProblem, type MailProgress } from "../mail-progress/types";
import { useMailProgress } from "../mail-progress/useMailProgress";
import ConfirmationNotice from "../shared/components/ConfirmationNotice.vue";
import VueModal from "../shared/components/VueModal.vue";
import { formatUtcDateTime, localTimeNote } from "../shared/dateFormatting";
import { getJson, postJson } from "../shared/http";
import { plural } from "../shared/plural";
import type { ElectionEmailSendBootstrap, ElectionEmailSendRequest, ElectionVoterEmail } from "./types";

interface TemplatePayload {
  subject: string;
  html_content: string;
  text_content: string;
  variables: ComposeVariable[];
  template_options: { id: number; name: string }[];
  selected_template_id: number | null;
  // Astra's own stored emails that fit the election's status.
  emails: ElectionVoterEmail[];
}

const EMAIL_NAMES: Record<ElectionVoterEmail["kind"], string> = {
  invitation: "Voting invitation",
  reminder: "Voting reminder",
  results: "Results",
};

const props = defineProps<{
  bootstrap: ElectionEmailSendBootstrap;
}>();

const request = ref<ElectionEmailSendRequest | null>(null);
const isLoadingTemplate = ref(false);
const templateLoadError = ref("");
const isSubmitting = ref(false);
const submitError = ref("");
const confirmation = ref<InstanceType<typeof ConfirmationNotice> | null>(null);
// A send that only partly worked: shown instead of the success message.
const warningMessage = ref("");
const offeredEmails = ref<ElectionVoterEmail[]>([]);
const isEditing = ref(false);
const showWholeEmail = ref(false);
const availableVariables = ref<ComposeVariable[]>([]);

// Emailing a whole electorate runs in the background, so the operator watches a
// progress bar instead of a spinner that gives no sign of how far it has got.
const { progress, percent, finished, failed, track, reset: resetProgress } = useMailProgress(
  props.bootstrap.reminderProgressApiUrl,
  () => closeProgress(),
);

const isOpen = computed(() => props.bootstrap.electionStatus === "open");

// The server refuses the invitation and the reminder after the close, and there are no results yet.
const blockedReason = computed(() => (
  props.bootstrap.electionStatus === "closed" && !props.bootstrap.canEditSystemTemplates
    ? "The results email can be sent once the votes are counted."
    : ""
));

const recipientCount = computed(() => {
  const current = request.value;
  if (current === null || current.mode === "single") return 1;
  return current.mode === "pending" ? current.count : current.usernames.length;
});

const title = computed(() => {
  const current = request.value;
  const count = recipientCount.value;
  if (current?.mode === "pending") {
    return `Remind ${count} ${plural(count, "voter")}`;
  }
  const recipient = current?.mode === "single" ? current.username : `all ${count} eligible ${plural(count, "voter")}`;
  return `${isOpen.value ? "Send credential reminder to" : "Send email to"} ${recipient}`;
});

const explanation = computed(() => {
  const current = request.value;
  if (current?.mode === "pending") {
    return "They haven't voted yet. Each gets their own email with their credential.";
  }
  const who = current?.mode === "single" ? `${current.username} gets their` : "Each gets their";
  return isOpen.value ? `${who} own email with their credential.` : `${who} own email. It carries no credential.`;
});

// Whose details fill the variables and the preview. A reminder names nobody: that would say who
// hasn't voted.
const previewUsername = computed(() => {
  const current = request.value;
  if (current?.mode === "single") return current.username;
  return current?.mode === "all" ? (current.usernames[0] ?? "") : "";
});

function withPreviewUsername(url: string): string {
  if (!previewUsername.value) return url;
  const separator = url.includes("?") ? "&" : "?";
  return `${url}${separator}preview_username=${encodeURIComponent(previewUsername.value)}`;
}

const compose = useComposeCard({
  previewUrl: () => withPreviewUsername(props.bootstrap.credentialEmailPreviewUrl),
  saveUrlTemplate: props.bootstrap.templateSaveUrlTemplate,
  saveAsUrl: props.bootstrap.templateSaveAsUrl,
  extraPreviewFields: (): Record<string, string> => (previewUsername.value ? { preview_username: previewUsername.value } : {}),
});
const { preview, previewError, selectedTemplateId } = compose;

function composeField(id: string, name: string): ComposeFieldSpec {
  return { id, name, cssClass: "form-control", attrs: {}, errors: [], disabled: isSubmitting.value };
}

const subjectField = computed(() => composeField("credential-email-subject", "subject"));
const htmlContentField = computed(() => composeField("credential-email-html", "html_content"));
const textContentField = computed(() => composeField("credential-email-text", "text_content"));

// The offered email whose stored text is what would be sent; none once it is edited.
const chosenEmail = computed(() => {
  const { subject, html, text } = compose.values();
  return offeredEmails.value.find((email) => (
    email.template_id === selectedTemplateId.value
    && email.subject === subject && email.html_content === html && email.text_content === text
  ));
});

// The HTML version is what most voters see, so the text stands in only where there is none.
const previewDocument = computed(() => {
  if (previewError.value) return htmlPreviewDocument(PREVIEW_UNAVAILABLE_HTML);
  const { html, text } = preview.value;
  return html === "" && text !== "" ? textPreviewDocument(text) : htmlPreviewDocument(html);
});

const canSend = computed(() => offeredEmails.value.length > 0 || props.bootstrap.canEditSystemTemplates);
const hasText = computed(() => {
  const { html, text } = compose.values();
  return `${html}${text}`.trim() !== "";
});

function loadEmail(email: ElectionVoterEmail): void {
  compose.load({ subject: email.subject, html: email.html_content, text: email.text_content }, email.template_id);
  void compose.refreshPreview();
}

function onEmailChange(event: Event): void {
  const kind = (event.target as HTMLSelectElement).value;
  const email = offeredEmails.value.find((offered) => offered.kind === kind);
  if (email) {
    loadEmail(email);
  }
}

async function open(next: ElectionEmailSendRequest): Promise<void> {
  request.value = next;
  isLoadingTemplate.value = true;
  templateLoadError.value = "";
  submitError.value = "";
  confirmation.value!.clear();
  warningMessage.value = "";
  offeredEmails.value = [];
  isEditing.value = false;
  showWholeEmail.value = false;
  preview.value = { subject: "", html: "", text: "" };

  try {
    const payload = await getJson<TemplatePayload>(withPreviewUsername(props.bootstrap.credentialEmailTemplateApiUrl));
    const reminder = payload.emails.find((email) => email.kind === "reminder");
    offeredEmails.value = next.mode === "pending" && reminder ? [reminder] : payload.emails;
    availableVariables.value = payload.variables;
    compose.templateOptions.value = payload.template_options;
    isLoadingTemplate.value = false;
    const first = offeredEmails.value.find((email) => email.kind === "reminder") ?? offeredEmails.value[0];
    if (first) {
      loadEmail(first);
      return;
    }
    // Nothing stored fits, so the text has to be written. No template is named: the one the
    // payload starts from doesn't fit either.
    isEditing.value = props.bootstrap.canEditSystemTemplates;
    if (isOpen.value) {
      compose.load({ subject: payload.subject, html: payload.html_content, text: payload.text_content }, null);
      void compose.refreshPreview();
    } else {
      // After the close that starting text, the invitation, would be refused for its credential.
      compose.load({ subject: "", html: "", text: "" }, null);
    }
  } catch {
    templateLoadError.value = "Unable to load the email template right now.";
    isLoadingTemplate.value = false;
  }
}

function close(): void {
  request.value = null;
}

function closeProgress(): void {
  const current = progress.value;
  let done = "";
  if (current !== null) {
    const delivery = mailDeliverySummary(current);
    const summary = `Queued ${isOpen.value ? "voting credential email" : "email"} for ${current.emailed} ${plural(current.emailed, "recipient")}${delivery ? ` (${delivery})` : ""}.`;
    const problem = mailProgressProblem(current);
    if (problem) {
      warningMessage.value = `${summary} ${problem}`;
    } else {
      done = summary;
    }
  }
  resetProgress();
  if (done) {
    void confirmation.value!.show(done);
  }
}

async function send(): Promise<void> {
  const current = request.value;
  if (isSubmitting.value || current === null) {
    return;
  }

  isSubmitting.value = true;
  submitError.value = "";

  const fields = compose.values();
  const result = await postJson<{ message: string; mail_progress?: MailProgress | null }>(
    props.bootstrap.sendMailCredentialsApiUrl,
    {
      username: current.mode === "single" ? current.username : "",
      pending_voters_only: current.mode === "pending",
      email_template_id: selectedTemplateId.value,
      subject_template: fields.subject,
      html_template: fields.html,
      text_template: fields.text,
    },
    `Unable to send the ${isOpen.value ? "credential emails" : "emails"} right now.`,
  );
  isSubmitting.value = false;
  if (!result.ok || result.data === null) {
    submitError.value = result.error;
    return;
  }

  close();
  if (result.data.mail_progress != null) {
    track(result.data.mail_progress);
    return;
  }
  await confirmation.value!.show(result.data.message);
}
</script>

<template>
  <div>
    <ConfirmationNotice ref="confirmation" />
    <div v-if="warningMessage" class="alert alert-warning" role="status">
      <p class="mb-0">{{ warningMessage }}</p>
    </div>

    <slot :open="open" :busy="progress !== null" :blocked-reason="blockedReason" />

    <MailProgressModal
      v-if="progress"
      :progress="progress"
      :percent="percent"
      :finished="finished"
      :failed="failed"
      :running-title="isOpen ? 'Sending credential reminders...' : 'Sending emails...'"
      :finished-title="isOpen ? 'Reminders queued' : 'Emails queued'"
      :description="isOpen
        ? 'Each recipient is being emailed their own reminder with their voting link. This can take a few minutes.'
        : 'Each recipient is being emailed. This can take a few minutes.'"
      continue-label="Done"
      :unit="isOpen ? 'credential email' : 'email'"
      @continue="closeProgress"
    />

    <VueModal
        v-if="request"
        :title="title"
        :size="isEditing ? 'xl' : 'lg'"
        scrollable
        :dismissible="!isSubmitting"
        @close="close"
      >
        <div v-if="isLoadingTemplate" class="text-muted">Loading template...</div>
        <div v-else-if="templateLoadError" class="alert alert-danger mb-0">{{ templateLoadError }}</div>
        <template v-else>
          <div v-if="submitError" class="alert alert-danger">{{ submitError }}</div>
          <p>{{ explanation }}</p>

          <p v-if="!canSend" class="alert alert-warning mb-0">There is no stored email to send.</p>
          <template v-else>
            <dl class="row mb-2">
              <template v-if="offeredEmails.length">
                <dt class="col-sm-2">
                  <label v-if="offeredEmails.length > 1" class="mb-0" for="voter-email-kind">Email</label>
                  <template v-else>Email</template>
                </dt>
                <dd class="col-sm-10">
                  <select
                    v-if="offeredEmails.length > 1"
                    id="voter-email-kind"
                    class="form-select form-select-sm w-auto"
                    data-testid="voter-email-kind"
                    :value="chosenEmail?.kind ?? ''"
                    :disabled="isSubmitting"
                    @change="onEmailChange"
                  >
                    <option v-if="!chosenEmail" value="" disabled>Your own text</option>
                    <option v-for="email in offeredEmails" :key="email.kind" :value="email.kind">{{ EMAIL_NAMES[email.kind] }}</option>
                  </select>
                  <template v-else>{{ chosenEmail ? EMAIL_NAMES[chosenEmail.kind] : "Your own text" }}</template>
                </dd>
              </template>
              <dt class="col-sm-2">Subject</dt>
              <dd class="col-sm-10">{{ preview.subject }}</dd>
              <template v-if="isOpen">
                <dt class="col-sm-2">Ends</dt>
                <dd class="col-sm-10" :title="localTimeNote(bootstrap.endDatetime) || undefined">{{ formatUtcDateTime(bootstrap.endDatetime) }}</dd>
              </template>
            </dl>

            <div v-if="previewError" class="alert alert-danger" role="alert">{{ previewError }}</div>

            <template v-if="!isEditing">
              <!-- The email is shown as the recipient sees it, on white, and stays light in dark mode. -->
              <div class="border rounded p-2 bg-white" data-bs-theme="light">
                <!-- The rendered email is operator-authored: only a sandbox without scripts may show it. -->
                <!-- Taller on a phone, where the header and the wrapped lines push the first paragraph down.
                     The key: see ComposeCard's previews. -->
                <iframe
                  :key="previewDocument"
                  title="Email preview"
                  sandbox="allow-popups"
                  referrerpolicy="no-referrer"
                  :style="{ display: 'block', width: '100%', height: showWholeEmail ? '36rem' : 'max(16rem, calc(48rem - 100vw))', border: 0, background: '#fff' }"
                  :srcdoc="previewDocument"
                />
              </div>
              <button type="button" class="btn btn-link btn-sm px-0" :aria-expanded="showWholeEmail" @click="showWholeEmail = !showWholeEmail">
                {{ showWholeEmail ? "Show less" : "Show the whole email" }}
              </button>
              <div v-if="bootstrap.canEditSystemTemplates">
                <button type="button" class="btn btn-outline-secondary btn-sm" data-testid="edit-email-text" @click="isEditing = true">Edit the text</button>
              </div>
            </template>

            <ComposeCard
              v-else
              :compose="compose"
              title="Credential email"
              help-text="Customize the email content."
              :show-card="false"
              :available-variables="availableVariables"
              :subject-field="subjectField"
              :html-content-field="htmlContentField"
              :text-content-field="textContentField"
            />
          </template>
        </template>
        <template v-if="!isLoadingTemplate && !templateLoadError" #footer>
          <button data-testid="send-credentials-cancel" type="button" class="btn btn-outline-secondary" :disabled="isSubmitting" @click="close">Cancel</button>
          <button
            v-if="canSend"
            data-testid="send-credentials-confirm"
            type="button"
            class="btn btn-primary"
            :disabled="isSubmitting || !hasText"
            @click="send"
          >
            <span v-if="isSubmitting">Sending...</span>
            <span v-else>Send {{ recipientCount }} {{ plural(recipientCount, "email") }}</span>
          </button>
        </template>
      </VueModal>
  </div>
</template>
