<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, toRaw, useTemplateRef } from "vue";

import MailProgressModal from "../mail-progress/MailProgressModal.vue";
import { useMailProgress } from "../mail-progress/useMailProgress";
import { select2JQuery } from "../shared/browserGlobals";
import ConfirmModal from "../shared/components/ConfirmModal.vue";
import FormField from "../shared/components/FormField.vue";
import FormProblemLine from "../shared/components/FormProblemLine.vue";
import GuardedButton from "../shared/components/GuardedButton.vue";
import LeaveDialog from "../shared/components/LeaveDialog.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { useUnsavedChanges } from "../shared/composables/useUnsavedChanges";
import { applyFieldErrors, postForm } from "../shared/http";
import { committeeRequestStatusLabel } from "../shared/membershipPresentation";
import { plural } from "../shared/plural";
import { announcePick, vSelect2Invalid } from "../shared/select2";
import { fieldAttrs, fieldClass, type ServerFormOption } from "../shared/serverForm";
import ComposeCard from "./ComposeCard.vue";
import SendMailAttachments from "./SendMailAttachments.vue";
import SendMailCheck from "./SendMailCheck.vue";
import SendMailRecipients from "./SendMailRecipients.vue";
import {
  normalizeRecipientPreview,
  toComposeFieldSpec,
  type SendMailBootstrap,
  type SendMailField,
  type SendMailMembershipRequest,
  type SendMailPayload,
  type SendMailRecipientPreviewApiPayload,
} from "./types";
import { useComposeCard } from "./useComposeCard";

const props = defineProps<{
  bootstrap: SendMailBootstrap;
  payload: SendMailPayload;
}>();

// A copy: the form updates its payload in place (recipients, errors) and must not edit its prop.
const payload = ref<SendMailPayload>(structuredClone(toRaw(props.payload)));
const formEl = ref<HTMLFormElement | null>(null);
const { showRefusal, problem, onFieldInput } = useFormValidation();
const usersSelectEl = ref<HTMLSelectElement | null>(null);

// A send queues one rendered email per recipient, which takes minutes for a
// large list. Delivery runs in the background, so on every load we adopt
// whatever run this operator already has and show its progress.
const { progress, percent, finished, failed, adopt, reset: resetProgress } = useMailProgress(
  props.bootstrap.mailProgressApiUrl,
  () => resetProgress(),
);

async function acknowledgeProgress(): Promise<void> {
  resetProgress();
  // A failure is ignored: the record expires on its own, nothing here is worth interrupting for.
  await postForm(props.bootstrap.mailProgressAckApiUrl, new URLSearchParams({ kind: "send_mail" }));
}

const fieldByName = computed<Record<string, SendMailField>>(() => (
  Object.fromEntries(payload.value.form.fields.map((field) => [field.name, field]))
));

function field(name: string): SendMailField | null {
  return fieldByName.value[name] || null;
}

function stringFieldValue(name: string): string {
  const value = field(name)?.value;
  return Array.isArray(value) ? value.join(", ") : String(value || "");
}

function listFieldValue(name: string): string[] {
  const value = field(name)?.value;
  if (Array.isArray(value)) {
    return value.map((item) => String(item));
  }
  return value ? [String(value)] : [];
}

function fieldOptions(name: string): ServerFormOption[] {
  return field(name)?.options || [];
}

const recipientTabs = [
  { mode: "group", label: "Group" },
  { mode: "users", label: "Users" },
  { mode: "csv", label: "CSV file" },
  { mode: "manual", label: "Manual" },
];

// The recipient and address inputs are v-model bound so re-renders keep what the operator typed.
const recipientMode = ref("group");
const groupCn = ref("");
const userUsernames = ref<string[]>([]);
const manualTo = ref("");
const cc = ref("");
const bcc = ref("");
const replyTo = ref("");
const csvFileChosen = ref(false);
const extraOptionsOpen = ref(false);

const compose = useComposeCard({
  previewUrl: () => props.bootstrap.previewUrl,
  saveUrlTemplate: props.bootstrap.templateSaveUrlTemplate,
  saveAsUrl: props.bootstrap.templateSaveAsUrl,
  initial: {
    values: { subject: stringFieldValue("subject"), html: stringFieldValue("html_content"), text: stringFieldValue("text_content") },
    preview: payload.value.compose.preview,
    check: payload.value.compose.check,
    templateOptions: payload.value.templates,
    selectedTemplateId: payload.value.compose.selectedTemplateId,
  },
});

// The message counts against the template or draft it started from (the card's own mark), the
// rest of the form against what was loaded or sent. The open tab is nothing to lose.
const guard = useUnsavedChanges(formEl, {
  ignore: ["recipient_mode", "action_status", "email_template_id", "subject", "html_content", "text_content"],
  also: () => compose.dirty.value,
});

const recipientsLoading = ref(false);
const recipientsWarning = ref("");
// Which address field raised the warning, so fixing that field clears only its own warning.
const recipientsWarningKind = ref("");
const sendConfirmOpen = ref(false);
const sending = ref(false);
const successMessage = ref("");
const confirmation = useTemplateRef<HTMLElement>("confirmation");
const sendError = ref("");
// The request whose decision the email just sent told of.
const toldRequest = ref<SendMailMembershipRequest | null>(null);
const toldStatus = computed(() => committeeRequestStatusLabel(toldRequest.value?.status ?? "").toLowerCase());

const recipientCount = computed(() => payload.value.recipientPreview.recipientCount);
const isLargeRun = computed(() => recipientCount.value > payload.value.confirmRecipientThreshold);
const availableVariables = computed(() => payload.value.recipientPreview.variables);

// A page opened from a membership request writes to that request's person only.
const forOneRequest = computed(() => {
  const context = stringFieldValue("extra_context_json");
  return Boolean(context && (JSON.parse(context) as Record<string, string>).membership_request_id);
});

const composeCard = ref<InstanceType<typeof ComposeCard> | null>(null);
// Without recipients there is nobody to check the message against.
const check = computed(() => (recipientCount.value ? compose.check.value : null));
const hasMistake = computed(() => Boolean(check.value?.errors.length));
const hasUnknown = computed(() => Boolean(check.value?.unknown_variables.length));
const canFix = computed(() => !hasMistake.value && Boolean(check.value?.unknown_variables.some((unknown) => unknown.suggestion)));

/** Replaces the mistyped names with the suggested ones, inside template tags only. */
function fixVariables(): void {
  const renames = check.value!.unknown_variables.filter((unknown) => unknown.suggestion !== null);
  for (const source of [compose.subject, compose.html, compose.text]) {
    source.value = source.value.replace(/\{\{.*?\}\}|\{%.*?%\}/g, (tag) => renames.reduce(
      // Not after a dot, quote or pipe: that is an attribute, a string or a filter.
      (renamed, { name, suggestion }) => renamed.replace(new RegExp(`(?<![\\w."'|])${name}(?![\\w"'])`, "g"), suggestion!),
      tag,
    ));
  }
}

const actionNotice = computed(() => {
  const actionStatus = payload.value.actionStatus;
  const actionLabel = {
    approved: "approved",
    accepted: "approved",
    rejected: "rejected",
    rfi: "placed on hold",
    on_hold: "placed on hold",
  }[actionStatus];

  if (!actionLabel) {
    return "";
  }

  return `This request has already been ${actionLabel}. No email has been sent yet. It is important to notify the requester, so please send the custom email now.`;
});

const subjectField = computed(() => toComposeFieldSpec(field("subject"), "subject"));
const htmlContentField = computed(() => toComposeFieldSpec(field("html_content"), "html_content"));
const textContentField = computed(() => toComposeFieldSpec(field("text_content"), "text_content"));

// Mirrors the server's address list parsing; the server still validates.
function parseAddresses(raw: string): string[] {
  return raw.trim().split(/[\s,;]+/).filter(Boolean);
}

function invalidAddresses(raw: string): string[] {
  return parseAddresses(raw).filter((address) => !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(address));
}

const addressFields = [
  { kind: "cc", label: "CC", value: cc },
  { kind: "bcc", label: "BCC", value: bcc },
  { kind: "reply_to", label: "Reply-To", value: replyTo },
];

function showWarning(message: string, kind = ""): void {
  recipientsWarning.value = message;
  recipientsWarningKind.value = kind;
}

function hideWarning(kind = ""): void {
  if (kind && recipientsWarningKind.value !== kind) {
    return;
  }
  showWarning("");
}

/** What keeps the current recipients from being loaded or sent to, if anything. */
function recipientsProblem(): { message: string; kind: string } | null {
  for (const addressField of addressFields) {
    const invalid = invalidAddresses(addressField.value.value);
    if (invalid.length) {
      return { message: `Invalid ${addressField.label} address(es): ${invalid.join(", ")}`, kind: addressField.kind };
    }
  }

  let message = "";
  if (recipientMode.value === "group" && !groupCn.value) {
    message = "Select a group, or switch to CSV recipients.";
  } else if (recipientMode.value === "csv" && !csvFileChosen.value && !payload.value.hasSavedCsvRecipients) {
    message = "Upload a CSV, or switch to Group recipients.";
  } else if (recipientMode.value === "manual" && !manualTo.value.trim()) {
    message = "Add one or more email addresses, or switch to Group/CSV recipients.";
  } else if (recipientMode.value === "manual" && invalidAddresses(manualTo.value).length) {
    message = `Invalid email address(es): ${invalidAddresses(manualTo.value).join(", ")}`;
  } else if (recipientMode.value === "users" && userUsernames.value.length === 0) {
    message = "Select one or more users, or switch to Group/CSV recipients.";
  }
  return message ? { message, kind: "" } : null;
}

function applyErrors(errors: Record<string, string[]>): void {
  const current = payload.value;
  current.form.nonFieldErrors = applyFieldErrors(current.form.fields, errors);
  if (addressFields.some((addressField) => errors[addressField.kind])) {
    extraOptionsOpen.value = true;
  }
}

let loadTimer: number | undefined;
// Only the latest recipients request may update the page.
let loadVersion = 0;

function cancelScheduledLoad(): void {
  window.clearTimeout(loadTimer);
  loadTimer = undefined;
  loadVersion += 1;
  recipientsLoading.value = false;
}

function scheduleRecipientsLoad(delayMs: number): void {
  cancelScheduledLoad();
  recipientsLoading.value = true;
  loadTimer = window.setTimeout(() => void loadRecipients(), delayMs);
}

async function loadRecipients(): Promise<void> {
  const problem = recipientsProblem();
  if (problem !== null) {
    recipientsLoading.value = false;
    showWarning(problem.message, problem.kind);
    return;
  }
  hideWarning();

  const version = loadVersion;
  const result = await postForm<{ recipient_preview: SendMailRecipientPreviewApiPayload }>(
    props.bootstrap.recipientsUrl,
    new FormData(formEl.value!),
  );
  if (version !== loadVersion) {
    return;
  }
  recipientsLoading.value = false;
  applyErrors(result.errors);
  const current = payload.value;
  if (!result.ok) {
    if (result.error) {
      showWarning(result.error);
      current.recipientPreview = { variables: [], recipientCount: 0, firstContext: {}, leftOut: [], duplicates: [], recipients: [] };
    }
    return;
  }
  current.recipientPreview = normalizeRecipientPreview(result.data!.recipient_preview);
  if (recipientMode.value === "csv") {
    current.hasSavedCsvRecipients = true;
  }
  // The recipients' variables change what the first recipient's preview shows.
  void compose.refreshPreview();
}

function selectRecipientMode(mode: string): void {
  recipientMode.value = mode;
  hideWarning();
  const hasInput = {
    group: Boolean(groupCn.value),
    users: userUsernames.value.length > 0,
    csv: csvFileChosen.value || payload.value.hasSavedCsvRecipients,
    manual: Boolean(manualTo.value.trim()) && invalidAddresses(manualTo.value).length === 0,
  }[mode];
  if (hasInput) {
    scheduleRecipientsLoad(0);
  }
}

function onGroupChanged(): void {
  hideWarning();
  if (groupCn.value) {
    scheduleRecipientsLoad(0);
  }
}

function onUsersChanged(): void {
  hideWarning();
  if (userUsernames.value.length) {
    scheduleRecipientsLoad(150);
  } else {
    cancelScheduledLoad();
  }
}

function onManualInput(): void {
  const invalid = invalidAddresses(manualTo.value);
  if (invalid.length) {
    cancelScheduledLoad();
    showWarning(`Invalid email address(es): ${invalid.join(", ")}`);
    return;
  }
  hideWarning();
  if (manualTo.value.trim()) {
    scheduleRecipientsLoad(400);
  } else {
    cancelScheduledLoad();
  }
}

function onCsvChosen(event: Event): void {
  csvFileChosen.value = Boolean((event.target as HTMLInputElement).files?.length);
  hideWarning();
}

function onAddressInput(kind: string): void {
  const addressField = addressFields.find((candidate) => candidate.kind === kind)!;
  const invalid = invalidAddresses(addressField.value.value);
  if (invalid.length) {
    showWarning(`Invalid ${addressField.label} address(es): ${invalid.join(", ")}`, kind);
  } else {
    hideWarning(kind);
  }
}

function requestSend(): void {
  hideWarning();
  cancelScheduledLoad();
  const refusal = recipientsProblem();
  if (refusal !== null) {
    showWarning(refusal.message, refusal.kind);
    void showRefusal(formEl.value!);
    return;
  }
  sendConfirmOpen.value = true;
}

async function confirmSend(): Promise<void> {
  const refusal = recipientsProblem();
  if (refusal !== null) {
    sendConfirmOpen.value = false;
    showWarning(refusal.message, refusal.kind);
    await showRefusal(formEl.value!);
    return;
  }

  const isOrgClaim = stringFieldValue("invitation_action") === "org_claim";
  sending.value = true;
  const body = new FormData(formEl.value!);
  if (isLargeRun.value) {
    // The server refuses large runs the operator has not confirmed.
    body.append("confirm_large_run", "true");
  }
  // Cleared first, so a field refused again is marked again (see useFormValidation).
  applyErrors({});
  problem.value = null;
  const result = await postForm<{ sent: number; membership_request?: SendMailMembershipRequest }>(
    props.bootstrap.sendUrl,
    body,
  );
  sending.value = false;
  sendConfirmOpen.value = false;
  applyErrors(result.errors);
  if (!result.ok) {
    successMessage.value = "";
    toldRequest.value = null;
    sendError.value = result.error;
    await showRefusal(formEl.value!);
    return;
  }

  const sent = result.data!.sent;
  if (payload.value.actionStatus) {
    // Or a reload would say that no email has been sent, and invite a second one.
    const address = new URL(window.location.href);
    address.searchParams.delete("action_status");
    window.history.replaceState(null, "", address);
  }
  sendError.value = "";
  const current = payload.value;
  // Only for the email a decision was waiting for: the page was opened to write it.
  toldRequest.value = (current.actionStatus && result.data!.membership_request) || null;
  successMessage.value = "";
  if (!toldRequest.value) {
    const queued = isOrgClaim ? 1 : sent;
    successMessage.value = `${queued} ${plural(queued, "email")} queued.`;
  }
  // The operator has now emailed the requester about the decision.
  current.actionStatus = "";
  if (sent > 0) {
    // The server forgets uploaded CSV recipients once they have been sent to.
    current.hasSavedCsvRecipients = false;
  }
  compose.markSaved();
  // Send was pressed at the foot of the page; the confirmation is at its top.
  await nextTick();
  confirmation.value?.focus();
  await guard.markSaved();
  await adopt();
}

function initUsersSelect2(): void {
  const element = usersSelectEl.value;
  const jq = select2JQuery();
  if (element === null || jq === null) {
    return;
  }
  const select = jq(element);
  select.select2?.({ width: "100%", closeOnSelect: false });
  // Select2 reports changes through jQuery only, which v-model doesn't hear.
  select.on?.("change", () => {
    userUsernames.value = Array.from(element.selectedOptions, (option) => option.value);
    onUsersChanged();
    announcePick(element);
  });
}

recipientMode.value = payload.value.selectedRecipientMode || "group";
groupCn.value = stringFieldValue("group_cn");
userUsernames.value = listFieldValue("user_usernames");
manualTo.value = stringFieldValue("manual_to");
cc.value = stringFieldValue("cc");
bcc.value = stringFieldValue("bcc");
replyTo.value = stringFieldValue("reply_to");
extraOptionsOpen.value = [cc, bcc, replyTo].some((address) => address.value.trim()) || payload.value.attachments.length > 0;

onMounted(async () => {
  initUsersSelect2();
  await guard.markSaved();
  await adopt();
});

onBeforeUnmount(cancelScheduledLoad);
</script>

<template>
  <div data-send-mail-page-vue-root>
    <MailProgressModal
      v-if="progress"
      :progress="progress"
      :percent="percent"
      :finished="finished"
      :failed="failed"
      running-title="Sending emails..."
      finished-title="Emails queued"
      description="Each recipient is being emailed their own message. This can take a few minutes. You can leave this page; delivery continues."
      continue-label="Done"
      @continue="acknowledgeProgress"
    />
    <form id="send-mail-form" ref="formEl" @submit.prevent @input="onFieldInput" @change="onFieldInput">
      <input id="send-mail-recipient-mode" type="hidden" name="recipient_mode" :value="recipientMode">
      <input type="hidden" name="action_status" :value="payload.actionStatus">
      <input type="hidden" name="invitation_action" :id="field('invitation_action')?.id || 'id_invitation_action'" :value="stringFieldValue('invitation_action')">
      <input type="hidden" name="invitation_org_id" :id="field('invitation_org_id')?.id || 'id_invitation_org_id'" :value="stringFieldValue('invitation_org_id')">
      <input type="hidden" name="extra_context_json" :id="field('extra_context_json')?.id || 'id_extra_context_json'" :value="stringFieldValue('extra_context_json')">

      <div v-if="successMessage" ref="confirmation" class="alert alert-success" role="status" tabindex="-1">{{ successMessage }}</div>
      <div v-else-if="toldRequest" ref="confirmation" class="alert alert-success d-flex flex-wrap justify-content-between gap-2" role="status" tabindex="-1">
        <span><strong>Email sent to {{ toldRequest.target }}.</strong> Their request #{{ toldRequest.id }} is {{ toldStatus }}.</span>
        <a class="alert-link" :href="bootstrap.membershipRequestsUrl">Back to requests</a>
      </div>
      <div v-if="sendError" class="alert alert-danger" role="alert">{{ sendError }}</div>
      <div v-if="actionNotice" class="alert alert-success" role="alert">{{ actionNotice }}</div>
      <div v-if="payload.form.nonFieldErrors.length" class="alert alert-danger" role="alert">
        <div v-for="errorItem in payload.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div>
      </div>

      <div class="row">
        <div class="col-lg-12">
          <div class="card">
            <div class="card-header">
              <h3 class="card-title">Recipients</h3>
            </div>
            <div class="card-body">
              <div class="row">
                <div class="col-md-6">
                  <ul class="nav nav-tabs" id="send-mail-recipient-tabs" role="tablist">
                    <li v-for="tab in recipientTabs" :key="tab.mode" class="nav-item" role="presentation">
                      <a
                        :id="`send-mail-recipients-${tab.mode}-tab`"
                        class="nav-link"
                        :class="{ active: recipientMode === tab.mode }"
                        :href="`#send-mail-recipients-${tab.mode}`"
                        role="tab"
                        :aria-controls="`send-mail-recipients-${tab.mode}`"
                        :aria-selected="recipientMode === tab.mode ? 'true' : 'false'"
                        :data-recipient-mode="tab.mode"
                        @click.prevent="selectRecipientMode(tab.mode)"
                      >{{ tab.label }}</a>
                    </li>
                  </ul>
                  <div class="tab-content mb-3" id="send-mail-recipient-tab-content">
                    <div class="tab-pane fade" :class="{ 'active show': recipientMode === 'group' }" id="send-mail-recipients-group" role="tabpanel" aria-labelledby="send-mail-recipients-group-tab">
                      <div class="mt-3">
                        <FormField class="mb-0" label="Group" :field="field('group_cn')" help-text="Includes nested group members.">
                          <select
                            :id="field('group_cn')?.id || 'id_group_cn'"
                            v-model="groupCn"
                            name="group_cn"
                            :class="fieldClass(field('group_cn'), 'form-select')"
                            v-bind="fieldAttrs(field('group_cn'))"
                            @change="onGroupChanged"
                          >
                            <option value="">(Select a group)</option>
                            <option v-for="option in fieldOptions('group_cn')" :key="option.value" :value="option.value">{{ option.label }}</option>
                          </select>
                        </FormField>
                      </div>
                    </div>
                    <div class="tab-pane fade" :class="{ 'active show': recipientMode === 'users' }" id="send-mail-recipients-users" role="tabpanel" aria-labelledby="send-mail-recipients-users-tab">
                      <div class="mt-3">
                        <FormField class="mb-0" label="People" :field="field('user_usernames')" help-text="Select one or more users.">
                          <select
                            :id="field('user_usernames')?.id || 'id_user_usernames'"
                            ref="usersSelectEl"
                            v-model="userUsernames"
                            v-select2-invalid="Boolean(field('user_usernames')?.errors.length)"
                            name="user_usernames"
                            class="form-select"
                            multiple
                            v-bind="fieldAttrs(field('user_usernames'))"
                            @change="onUsersChanged"
                          >
                            <option v-for="option in fieldOptions('user_usernames')" :key="option.value" :value="option.value">{{ option.label }}</option>
                          </select>
                        </FormField>
                      </div>
                    </div>
                    <div class="tab-pane fade" :class="{ 'active show': recipientMode === 'csv' }" id="send-mail-recipients-csv" role="tabpanel" aria-labelledby="send-mail-recipients-csv-tab">
                      <div class="mt-3">
                        <FormField
                          class="mb-0"
                          label="CSV file"
                          :field="field('csv_file')"
                          help-text="CSV should include an Email column. If you previously uploaded a CSV, you can leave this blank to reuse it."
                        >
                          <input :id="field('csv_file')?.id || 'id_csv_file'" type="file" name="csv_file" :class="fieldClass(field('csv_file'))" v-bind="fieldAttrs(field('csv_file'))" @change="onCsvChosen">
                        </FormField>
                        <button type="button" class="mt-3 btn btn-primary" id="send-mail-load-file-btn" title="Load recipients from CSV" @click="scheduleRecipientsLoad(0)">Load file</button>
                      </div>
                    </div>
                    <div class="tab-pane fade" :class="{ 'active show': recipientMode === 'manual' }" id="send-mail-recipients-manual" role="tabpanel" aria-labelledby="send-mail-recipients-manual-tab">
                      <div class="mt-3">
                        <FormField class="mb-0" label="Addresses" :field="field('manual_to')" help-text="Comma-separated email addresses.">
                          <input
                            :id="field('manual_to')?.id || 'id_manual_to'"
                            v-model="manualTo"
                            type="text"
                            name="manual_to"
                            :class="fieldClass(field('manual_to'))"
                            v-bind="fieldAttrs(field('manual_to'))"
                            @input="onManualInput"
                          >
                        </FormField>
                      </div>
                    </div>
                  </div>

                  <div v-if="recipientsWarning" class="alert alert-warning mt-2" id="send-mail-recipients-inline-warning" role="alert">{{ recipientsWarning }}</div>
                </div>

                <div class="col-md-6">
                  <SendMailRecipients :preview="payload.recipientPreview" :loading="recipientsLoading" />
                </div>
              </div>

              <div class="mb-2">
                <button
                  id="send-mail-extra-options-toggle"
                  type="button"
                  class="alx-text-toggle text-muted"
                  :aria-expanded="extraOptionsOpen ? 'true' : 'false'"
                  aria-controls="send-mail-extra-options"
                  @click="extraOptionsOpen = !extraOptionsOpen"
                >
                  <span aria-hidden="true" class="me-1 alx-collapse-chevron">▸</span>
                  Additional options
                </button>
                <div class="collapse mt-2" :class="{ show: extraOptionsOpen }" id="send-mail-extra-options">
                  <div class="card card-body">
                    <div class="row">
                      <div class="col-md-6">
                        <FormField label="Cc:" :field="field('cc')" help-text="Comma-separated email addresses.">
                          <input :id="field('cc')?.id || 'id_cc'" v-model="cc" type="text" name="cc" :class="fieldClass(field('cc'))" v-bind="fieldAttrs(field('cc'))" @input="onAddressInput('cc')">
                        </FormField>
                        <FormField label="Bcc:" :field="field('bcc')" help-text="Comma-separated email addresses.">
                          <input :id="field('bcc')?.id || 'id_bcc'" v-model="bcc" type="text" name="bcc" :class="fieldClass(field('bcc'))" v-bind="fieldAttrs(field('bcc'))" @input="onAddressInput('bcc')">
                        </FormField>
                        <FormField class="mb-0" label="Reply to:" :field="field('reply_to')" help-text="Comma-separated email addresses.">
                          <input :id="field('reply_to')?.id || 'id_reply_to'" v-model="replyTo" type="text" name="reply_to" :class="fieldClass(field('reply_to'))" v-bind="fieldAttrs(field('reply_to'))" @input="onAddressInput('reply_to')">
                        </FormField>
                      </div>
                      <div class="col-md-6">
                        <SendMailAttachments
                          :initial-attachments="payload.attachments"
                          :upload-url="bootstrap.attachmentsUploadUrl"
                        />
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <ComposeCard
        ref="composeCard"
        :compose="compose"
        title="Compose email"
        :hide-save="forOneRequest"
        send-hint="Only writing to one person? Close this and press Send. Nothing needs saving."
        help-text="Use recipient variables to personalize the subject and content."
        :available-variables="availableVariables"
        :subject-field="subjectField"
        :html-content-field="htmlContentField"
        :text-content-field="textContentField"
      />

      <div class="row">
        <div class="col-lg-12">
          <div class="card">
            <div class="card-header">
              <h3 class="card-title">Send emails</h3>
            </div>
            <div class="card-body d-flex align-items-center justify-content-center flex-wrap" style="gap: .75rem;">
              <SendMailCheck
                v-if="check"
                :check="check"
                :recipient-count="recipientCount"
                @fix="fixVariables"
                @go-to="(part, line) => composeCard?.goTo(part, line)"
              />
              <FormProblemLine :problem="problem" prefix="Not sent yet" />
              <button v-if="canFix" type="button" class="btn btn-primary" title="Use the suggested variable names" @click="fixVariables">Fix it</button>
              <div>
                <GuardedButton
                  id="send-mail-send-btn"
                  type="button"
                  class="btn"
                  :class="hasUnknown && !hasMistake ? 'btn-outline-secondary' : 'btn-primary'"
                  :blocked-reason="!recipientCount ? 'Add recipients first.' : hasMistake ? 'Fix the mistake in the message first.' : ''"
                  :busy="sending"
                  title="Send emails now"
                  @click="requestSend"
                >
                  Send <b><span id="send-mail-send-count">{{ recipientCount }}</span></b> {{ plural(recipientCount, "email") }}<template v-if="hasUnknown && !hasMistake"> anyway</template>
                </GuardedButton>
              </div>
            </div>
          </div>
        </div>
      </div>
    </form>

    <LeaveDialog :guard="guard" />

    <ConfirmModal
      v-if="sendConfirmOpen"
      id="send-mail-send-confirm-modal"
      title="Send emails?"
      confirm-label="Send"
      confirm-class="btn-primary"
      confirm-id="send-mail-send-confirm-btn"
      confirm-title="Send emails now"
      :busy="sending"
      @confirm="confirmSend"
      @close="sendConfirmOpen = false"
    >
      <p v-if="isLargeRun" class="text-danger fw-bold" id="send-mail-large-run-warning">
        This is a large run: {{ recipientCount }} recipients. Check the recipients and message carefully, as sent emails cannot be recalled.
      </p>
      Queue {{ recipientCount }} {{ plural(recipientCount, "email") }} for delivery using the current recipients and message contents?
    </ConfirmModal>
  </div>
</template>
