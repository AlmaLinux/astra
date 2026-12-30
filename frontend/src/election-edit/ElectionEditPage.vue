<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from "vue";

import ElectionStartAutomation from "../election-detail/ElectionStartAutomation.vue";
import type { ElectionStartAutomationBootstrap, SaveOutcome } from "../election-detail/types";
import ComposeCard from "../email-tools/ComposeCard.vue";
import type { ComposeFieldSpec, ComposeVariable } from "../email-tools/types";
import { useComposeCard } from "../email-tools/useComposeCard";
import ConfirmationNotice from "../shared/components/ConfirmationNotice.vue";
import ConfirmModal from "../shared/components/ConfirmModal.vue";
import FormField from "../shared/components/FormField.vue";
import FormProblemLine from "../shared/components/FormProblemLine.vue";
import LeaveDialog from "../shared/components/LeaveDialog.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { useUnsavedChanges } from "../shared/composables/useUnsavedChanges";
import { leavePage, reloadPage } from "../shared/leaving";
import { formatUtcDateTime, localTimeNote } from "../shared/dateFormatting";
import RemoteSelect, { type SelectChoice } from "../shared/components/RemoteSelect.vue";
import VueModal from "../shared/components/VueModal.vue";
import { useLatestRequest } from "../shared/composables/useLatestRequest";
import { applyFieldErrors, errorMessage as failureMessage, getJson, postForm } from "../shared/http";
import { groupChoices, userChoices } from "../shared/selectChoices";
import { plural } from "../shared/plural";
import { fillUrlTemplate } from "../shared/urlTemplates";
import { userLabel } from "../shared/userLabel";
import {
  datetimeLocalValue,
  eligibilityCutoffDate,
  organizationLabel,
  type CredentialEmailTemplatePayload,
  type ElectionEditBootstrap,
  type ElectionEditPayload,
  type ElectionSaveRejection,
  type FieldErrors,
  type OrganizationSearchResult,
} from "./types";
import type { UserSummary } from "../shared/types";

interface CandidateRow {
  key: number;
  id: number | null;
  freeipa_username: string;
  candidateLabel: string;
  nominated_by: string;
  nominatorLabel: string;
  description: string;
  url: string;
  deleted: boolean;
  errors: FieldErrors;
}

interface GroupRow {
  key: number;
  id: number | null;
  name: string;
  max_elected: string;
  candidate_usernames: string[];
  deleted: boolean;
  errors: FieldErrors;
}

const props = defineProps<{ bootstrap: ElectionEditBootstrap }>();

const loaded = ref(false);
const loadError = ref("");
const formEl = ref<HTMLFormElement | null>(null);
const draftWarningEl = ref<HTMLElement | null>(null);
const { validateForm, showRefusal, problem, onFieldBlur, onFieldInput } = useFormValidation();

const electionId = ref<number | null>(null);
const autoStartEnabled = ref(false);
// What the start card can promise: the saved start, not the one being typed.
const savedStart = ref<string | null>(null);
const minMembershipAgeDays = ref(0);
const details = reactive({
  name: "",
  description: "",
  url: "",
  start_datetime: "",
  end_datetime: "",
  number_of_seats: "",
  quorum: "",
  eligible_group_cn: "",
});

let nextRowKey = 0;
const candidateRows = ref<CandidateRow[]>([]);
const groupRows = ref<GroupRow[]>([]);
const groupsOpen = ref(false);

const fieldErrors = ref<FieldErrors>({});
const formWideErrors = ref<string[]>([]);
// The election's own fields that show their errors.
const FIELD_NAMES = [
  "name", "description", "url", "start_datetime", "end_datetime", "number_of_seats", "quorum", "eligible_group_cn",
  "subject", "html_content", "text_content",
];
// A first save moves to the draft's own page, which says it. Not a server message: that would stay
// beside the next save's own. The fragment also takes along an address the save did not take.
const SAVED_KEY = "saved";
const confirmation = ref<InstanceType<typeof ConfirmationNotice> | null>(null);
// What keeps the saved draft from starting, and why the last save did not take the URL.
const draftProblems = ref<string[]>([]);
const unsavedUrlProblem = ref("");
const errorMessage = ref("");
const saving = ref(false);

const eligibleCount = ref(0);
// Group and date edits re-count quickly; only the newest count is shown.
const { error: eligibleCountError, run: runEligibleCount } = useLatestRequest();

const availableVariables = ref<ComposeVariable[]>([]);
// The template the election has saved: picking another one asks how to save the email.
const originalTemplateId = ref("");
const emailSaveMode = ref("");

const compose = useComposeCard({
  previewUrl: () => props.bootstrap.emailPreviewApiUrl,
  saveUrlTemplate: props.bootstrap.templateSaveUrlTemplate,
  saveAsUrl: props.bootstrap.templateSaveAsUrl,
  // The preview reflects the draft's details without requiring a save.
  extraPreviewFields: () => ({
    name: details.name,
    description: details.description,
    url: details.url,
    start_datetime: details.start_datetime,
    end_datetime: details.end_datetime,
    number_of_seats: details.number_of_seats,
    eligible_group_cn: details.eligible_group_cn,
  }),
  // Save as selects the new template: that is an explicit choice to save it with the election.
  onTemplateCreated: () => {
    emailSaveMode.value = "save";
  },
});

type EmailSaveMode = "keep_existing" | "save";

const templateChangedOpen = ref(false);
// Resumes the save that is waiting on that question; null answers that it was cancelled.
let answerEmailQuestion: (mode: EmailSaveMode | null) => void = () => {};
const guard = useUnsavedChanges(formEl, { name: () => savedName.value });
const savedName = ref("");
// The email as the election has it, which the compose card's mark compares with: saving over a
// template from the card saves nothing of the election.
const savedEmail = ref({ subject: "", html: "", text: "" });
const emailUnsaved = computed(() => {
  const lines = (text: string) => text.replaceAll("\r\n", "\n");
  return lines(compose.subject.value) !== lines(savedEmail.value.subject)
    || lines(compose.html.value) !== lines(savedEmail.value.html)
    || lines(compose.text.value) !== lines(savedEmail.value.text);
});
const deleteOpen = ref(false);

const isEdit = computed(() => electionId.value !== null);

const startBootstrap = computed<ElectionStartAutomationBootstrap | null>(() => {
  const { startApiUrl, startPreviewApiUrl, startProgressApiUrl, autoStartApiUrl } = props.bootstrap;
  if (!isEdit.value || !startApiUrl || !startPreviewApiUrl || !startProgressApiUrl || !autoStartApiUrl) {
    return null;
  }
  return { startApiUrl, startPreviewApiUrl, startProgressApiUrl, autoStartApiUrl };
});

const cutoffHelp = computed(() => {
  const cutoff = eligibilityCutoffDate(details.start_datetime, minMembershipAgeDays.value);
  return cutoff ? `Eligibility cutoff date: ${formatUtcDateTime(cutoff)}.` : "";
});

const groupCandidateChoices = computed<SelectChoice[]>(() => {
  const seen = new Set<string>();
  const choices: SelectChoice[] = [];
  for (const row of candidateRows.value) {
    if (row.deleted || !row.freeipa_username || seen.has(row.freeipa_username)) {
      continue;
    }
    seen.add(row.freeipa_username);
    choices.push({ id: row.freeipa_username, text: row.candidateLabel || row.freeipa_username });
  }
  return choices.sort((left, right) => left.id.localeCompare(right.id, undefined, { sensitivity: "base" }));
});

// A group can only hold current candidates.
watch(groupCandidateChoices, (choices) => {
  const allowed = new Set(choices.map((choice) => choice.id));
  for (const row of groupRows.value) {
    const kept = row.candidate_usernames.filter((username) => allowed.has(username));
    if (kept.length !== row.candidate_usernames.length) {
      row.candidate_usernames = kept;
    }
  }
});

function composeField(name: "subject" | "html_content" | "text_content"): ComposeFieldSpec {
  return { id: `id_${name}`, name, cssClass: "form-control", attrs: {}, errors: fieldErrors.value[name] ?? [] };
}

const subjectField = computed(() => composeField("subject"));
const htmlContentField = computed(() => composeField("html_content"));
const textContentField = computed(() => composeField("text_content"));

/** A server message as the end of a sentence. */
function continued(message: string): string {
  return message.replace(/^[A-Z](?=[a-z ])/, (first) => first.toLowerCase());
}

// What the warning says after "Draft saved, but"; a refused save has its own alert.
const savedWarnings = computed((): Array<{ lead: string; reason: string }> => {
  if (errorMessage.value) {
    return [];
  }
  const warnings: Array<{ lead: string; reason: string }> = [];
  const [first, ...others] = draftProblems.value;
  if (first !== undefined) {
    const more = others.length ? ` ${others.length} more ${plural(others.length, "problem")} to fix.` : "";
    warnings.push({ lead: "it can't start yet:", reason: `${continued(first)}${more}` });
  }
  if (unsavedUrlProblem.value) {
    warnings.push({ lead: "not the URL:", reason: continued(unsavedUrlProblem.value) });
  }
  return warnings;
});

function errorsFor(errors: FieldErrors, name: string): string[] {
  return errors[name] ?? [];
}

function candidateRowFromPayload(candidate: ElectionEditPayload["candidates"][number]): CandidateRow {
  return {
    key: nextRowKey++,
    id: candidate.id,
    freeipa_username: candidate.freeipa_username,
    candidateLabel: userLabel(candidate.freeipa_username, candidate.full_name),
    nominated_by: candidate.nominated_by,
    nominatorLabel: candidate.nominator_kind === "organization"
      ? organizationLabel(candidate.nominator_name || candidate.nominated_by)
      : userLabel(candidate.nominated_by, candidate.nominator_name),
    description: candidate.description,
    url: candidate.url,
    deleted: false,
    errors: {},
  };
}

function applyEditPayload(payload: ElectionEditPayload): void {
  const election = payload.election;
  electionId.value = election.id;
  autoStartEnabled.value = election.auto_start_enabled;
  savedStart.value = election.start_datetime;
  minMembershipAgeDays.value = payload.min_membership_age_days;
  details.name = election.name;
  savedName.value = election.id === null ? "" : election.name;
  details.description = election.description;
  details.url = election.url;
  details.start_datetime = datetimeLocalValue(election.start_datetime);
  details.end_datetime = datetimeLocalValue(election.end_datetime);
  details.number_of_seats = String(election.number_of_seats);
  details.quorum = String(election.quorum);
  details.eligible_group_cn = election.eligible_group_cn;
  candidateRows.value = payload.candidates.map(candidateRowFromPayload);
  groupRows.value = payload.exclusion_groups.map((group) => ({
    key: nextRowKey++,
    id: group.id,
    name: group.name,
    max_elected: String(group.max_elected),
    candidate_usernames: [...group.candidate_usernames],
    deleted: false,
    errors: {},
  }));
  fieldErrors.value = { ...payload.problems };
  draftProblems.value = Object.values(payload.problems).flat();
}

function applyEmailPayload(payload: CredentialEmailTemplatePayload): void {
  // The saved email is what Restore goes back to and what "Unsaved changes" compares with.
  compose.templateOptions.value = payload.template_options;
  savedEmail.value = { subject: payload.subject, html: payload.html_content, text: payload.text_content };
  compose.load(savedEmail.value, payload.selected_template_id);
  availableVariables.value = payload.variables;
  originalTemplateId.value = payload.selected_template_id === null ? "" : String(payload.selected_template_id);
  emailSaveMode.value = "";
}

async function loadEditor(): Promise<boolean> {
  const fallback = "Unable to load the election editor right now.";
  try {
    const [edit, email] = await Promise.all([
      getJson<ElectionEditPayload>(props.bootstrap.apiUrl),
      getJson<CredentialEmailTemplatePayload>(props.bootstrap.emailTemplateApiUrl),
    ]);
    applyEditPayload(edit);
    applyEmailPayload(email);
  } catch (caught) {
    loadError.value = failureMessage(caught, fallback);
    return false;
  }
  loaded.value = true;
  await guard.markSaved();
  // The API sends no preview with the saved email.
  void compose.refreshPreview();
  return true;
}

function searchParams(params: Record<string, string>, { withGroup }: { withGroup: boolean }): Record<string, string> {
  const result = { ...params };
  if (details.start_datetime) {
    result.start_datetime = details.start_datetime;
  }
  if (withGroup) {
    result.eligible_group_cn = details.eligible_group_cn;
  }
  return result;
}

function searchUrl(base: string, params: Record<string, string>): string {
  return `${base}?${new URLSearchParams(params).toString()}`;
}

async function refreshEligibleCount(): Promise<void> {
  const url = searchUrl(props.bootstrap.eligibleUsersSearchApiUrl, searchParams({ count_only: "1" }, { withGroup: true }));
  await runEligibleCount(
    () => getJson<{ count: number }>(url),
    (result) => {
      eligibleCount.value = result.count;
    },
    (caught) => failureMessage(caught, "Unable to count eligible members right now."),
  );
}

/** Whether username is still a candidate option; unknown (request failed) counts as yes. */
async function isEligibleCandidate(username: string): Promise<boolean> {
  const url = searchUrl(props.bootstrap.eligibleUsersSearchApiUrl, searchParams({ q: username }, { withGroup: true }));
  try {
    const result = await getJson<{ users: UserSummary[] }>(url);
    return result.users.some((user) => user.username === username);
  } catch {
    return true;
  }
}

async function clearIneligibleCandidates(): Promise<void> {
  for (const row of candidateRows.value) {
    const username = row.freeipa_username;
    if (row.deleted || !username) {
      continue;
    }
    if (!(await isEligibleCandidate(username)) && row.freeipa_username === username) {
      row.freeipa_username = "";
      row.candidateLabel = "";
    }
  }
}

function nominatorChoices(payload: unknown): SelectChoice[] {
  const organizations = (payload as { organizations?: OrganizationSearchResult[] } | null)?.organizations ?? [];
  return [
    ...userChoices(payload),
    ...organizations.map((organization) => ({ id: organization.id, text: organizationLabel(organization.name) })),
  ];
}

const candidateSearchParams = () => searchParams({}, { withGroup: true });
const nominatorSearchParams = () => searchParams({}, { withGroup: false });

function enforceNoSelfNomination(row: CandidateRow): void {
  if (row.freeipa_username && row.nominated_by && row.freeipa_username.toLowerCase() === row.nominated_by.toLowerCase()) {
    row.nominated_by = "";
    row.nominatorLabel = "";
  }
}

function onCandidatePicked(row: CandidateRow, choice: SelectChoice): void {
  row.freeipa_username = choice.id;
  row.candidateLabel = choice.id ? choice.text : "";
  enforceNoSelfNomination(row);
}

function onNominatorPicked(row: CandidateRow, choice: SelectChoice): void {
  row.nominated_by = choice.id;
  row.nominatorLabel = choice.id ? choice.text : "";
  enforceNoSelfNomination(row);
}

function onEligibleGroupPicked(choice: SelectChoice): void {
  details.eligible_group_cn = choice.id;
  void refreshEligibleCount();
  void clearIneligibleCandidates();
}

function onStartChanged(): void {
  void refreshEligibleCount();
}

function addCandidate(): void {
  candidateRows.value.push({
    key: nextRowKey++,
    id: null,
    freeipa_username: "",
    candidateLabel: "",
    nominated_by: "",
    nominatorLabel: "",
    description: "",
    url: "",
    deleted: false,
    errors: {},
  });
}

function addGroup(): void {
  groupRows.value.push({ key: nextRowKey++, id: null, name: "", max_elected: "", candidate_usernames: [], deleted: false, errors: {} });
}

/** Saved rows are deleted on save; unsaved ones simply go away. */
function removeRow<T extends { id: number | null; deleted: boolean }>(rows: T[], row: T, addButtonId: string): void {
  if (row.id !== null) {
    row.deleted = true;
  } else {
    rows.splice(rows.indexOf(row), 1);
  }
  // The focused button goes with its block: stay at this list rather than at the top of the page.
  document.getElementById(addButtonId)!.focus();
}

function initialFormCount(rows: Array<{ id: number | null }>): number {
  return rows.filter((row) => row.id !== null).length;
}

function onFormChange(event: Event): void {
  // A different template is a new choice: ask again how to save the email.
  if ((event.target as HTMLSelectElement | null)?.name === "email_template_id") {
    emailSaveMode.value = "";
  }
}

/** Whether the browser lets the form through; from here on, the last save's message is out of date. */
function passesChecks(): boolean {
  confirmation.value!.clear();
  return validateForm(formEl.value!);
}

function onFormSubmit(): void {
  if (passesChecks()) {
    void requestSave();
  }
}

/** Save, asking first how to save a newly chosen email; true once the editor shows the saved draft. */
async function requestSave(): Promise<boolean> {
  if (formEl.value === null || saving.value) {
    return false;
  }
  const templateId = String(new FormData(formEl.value).get("email_template_id") || "");
  if (isEdit.value && emailSaveMode.value === "" && templateId !== originalTemplateId.value) {
    templateChangedOpen.value = true;
    const mode = await new Promise<EmailSaveMode | null>((resolve) => {
      answerEmailQuestion = resolve;
    });
    if (mode === null) {
      return false;
    }
    emailSaveMode.value = mode;
  }
  return save();
}

function chooseEmailSaveMode(mode: EmailSaveMode | null): void {
  templateChangedOpen.value = false;
  answerEmailQuestion(mode);
}

/** For the start card: save whatever is unsaved, as the Save Draft button does. */
async function saveChanges(): Promise<SaveOutcome> {
  const unsaved = guard.isUnsaved();
  // Never start on an older URL than the one on view.
  if (unsaved && !(passesChecks() && (await requestSave()) && !unsavedUrlProblem.value)) {
    return "stopped";
  }
  // What the warning names would refuse the start, so no start is offered.
  if (draftProblems.value.length) {
    await nextTick();
    draftWarningEl.value?.focus();
    return "stopped";
  }
  return unsaved ? "saved" : "unchanged";
}

function applySaveErrors(rejection: ElectionSaveRejection | null, error: string): void {
  fieldErrors.value = rejection?.errors ?? {};
  candidateRows.value.forEach((row, index) => {
    row.errors = rejection?.candidate_errors?.[index] ?? {};
  });
  groupRows.value.forEach((row, index) => {
    row.errors = rejection?.group_errors?.[index] ?? {};
  });
  if (groupRows.value.some((row) => Object.keys(row.errors).length > 0)) {
    groupsOpen.value = true;
  }
  errorMessage.value = error || "Please correct the errors below.";
  // What no field here can show.
  formWideErrors.value = applyFieldErrors(FIELD_NAMES.map((name) => ({ name, errors: [] })), rejection?.errors ?? {});
}

async function save(): Promise<boolean> {
  if (formEl.value === null) {
    return false;
  }
  saving.value = true;
  const sent = guard.snapshot();
  const body = new FormData(formEl.value);
  body.set("email_save_mode", emailSaveMode.value);
  // Cleared first, so a field refused again is marked again (see useFormValidation).
  fieldErrors.value = {};
  for (const row of [...candidateRows.value, ...groupRows.value]) {
    row.errors = {};
  }
  unsavedUrlProblem.value = "";
  const typedUrl = details.url;
  // 'problems': what a saved draft did not take or cannot start with.
  const result = await postForm<ElectionSaveRejection & { election?: { id: number }; problems?: FieldErrors }>(
    props.bootstrap.saveApiUrl,
    body,
  );
  if (!result.ok) {
    saving.value = false;
    applySaveErrors(result.data, result.error);
    await showRefusal(formEl.value);
    return false;
  }
  await guard.markSaved(sent);
  const urlProblem = result.data?.problems?.url?.[0];
  if (!isEdit.value) {
    const carried = new URLSearchParams({ [SAVED_KEY]: "" });
    if (urlProblem) {
      carried.set("url", typedUrl);
      carried.set("url_problem", urlProblem);
    }
    leavePage(`${fillUrlTemplate(props.bootstrap.editUrlTemplate, "__election_id__", result.data!.election!.id)}#${carried}`);
    return true;
  }
  applySaveErrors(null, "");
  errorMessage.value = "";
  const reloaded = await loadEditor();
  if (reloaded) {
    await showSaved(typedUrl, urlProblem);
  }
  saving.value = false;
  return reloaded;
}

/** Say that the loaded draft was just saved, and what of it was not. */
async function showSaved(typedUrl: string, urlProblem: string | undefined): Promise<void> {
  // A partial draft keeps its old URL when the typed one is invalid: keep the typed one on view, unsaved.
  if (urlProblem) {
    details.url = typedUrl;
    fieldErrors.value = { ...fieldErrors.value, url: [urlProblem] };
    unsavedUrlProblem.value = urlProblem;
    await showRefusal(formEl.value!);
  } else if (!savedWarnings.value.length) {
    await confirmation.value!.show("Draft saved.");
  }
}

function onDeleted(): void {
  leavePage(props.bootstrap.electionsUrl);
}

// A started election can no longer be edited: its edit route redirects to the election's page.
function onStarted(): void {
  reloadPage();
}

onMounted(async () => {
  if (await loadEditor()) {
    const carried = new URLSearchParams(window.location.hash.slice(1));
    if (carried.has(SAVED_KEY)) {
      // Read once: a reload doesn't say it again.
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
      await showSaved(carried.get("url") ?? "", carried.get("url_problem") ?? undefined);
    }
    void refreshEligibleCount();
  }
});
</script>

<template>
  <div data-election-edit-vue-root>
    <div v-if="loadError" class="alert alert-danger" role="alert">{{ loadError }}</div>
    <div v-else-if="!loaded" class="text-muted">Loading election editor...</div>
    <form
      v-else
      id="election-edit-form"
      ref="formEl"
      novalidate
      @submit.prevent="onFormSubmit"
      @focusout="onFieldBlur"
      @input="onFieldInput"
      @change="onFormChange($event); onFieldInput($event)"
    >
      <div v-if="savedWarnings.length" ref="draftWarningEl" class="alert alert-warning" role="status" tabindex="-1" data-draft-problem>
        <div v-for="warning in savedWarnings" :key="warning.lead">
          <b>Draft saved, but {{ warning.lead }}</b> {{ warning.reason }}
        </div>
      </div>
      <ConfirmationNotice ref="confirmation" />
      <div v-if="errorMessage" class="alert alert-danger" role="alert">
        <div>{{ errorMessage }}</div>
        <div v-for="message in formWideErrors" :key="message">{{ message }}</div>
      </div>

      <div class="row">
        <div class="col-lg-9">
          <div class="card">
            <div class="card-header d-flex align-items-center">
              <h3 class="card-title mb-0">Election details</h3>
              <span class="badge text-bg-secondary ms-auto">Draft</span>
            </div>
            <div class="card-body">
              <FormField input-id="id_name" label="Name" required :errors="errorsFor(fieldErrors, 'name')">
                <input id="id_name" v-model="details.name" type="text" name="name" class="form-control" required :class="{ 'is-invalid': errorsFor(fieldErrors, 'name').length }">
              </FormField>

              <FormField input-id="id_description" label="Description" :errors="errorsFor(fieldErrors, 'description')">
                <textarea id="id_description" v-model="details.description" name="description" class="form-control" rows="3" spellcheck="true" :class="{ 'is-invalid': errorsFor(fieldErrors, 'description').length }"></textarea>
              </FormField>

              <FormField input-id="id_url" label="URL" :errors="errorsFor(fieldErrors, 'url')">
                <input id="id_url" v-model="details.url" type="url" name="url" class="form-control" :class="{ 'is-invalid': errorsFor(fieldErrors, 'url').length }">
              </FormField>

              <div class="row gx-2">
                <FormField class="col-md-6" input-id="id_start_datetime" label="Start (UTC)" required :errors="errorsFor(fieldErrors, 'start_datetime')">
                  <input id="id_start_datetime" v-model="details.start_datetime" type="datetime-local" name="start_datetime" class="form-control" required :class="{ 'is-invalid': errorsFor(fieldErrors, 'start_datetime').length }" @change="onStartChanged">
                  <template #help>
                    <span class="d-block">{{ localTimeNote(details.start_datetime) }}</span>
                    <span class="d-block" data-election-edit-start-cutoff-help>{{ cutoffHelp }}</span>
                  </template>
                </FormField>
                <FormField class="col-md-6" input-id="id_end_datetime" label="End (UTC)" required :errors="errorsFor(fieldErrors, 'end_datetime')" :help-text="localTimeNote(details.end_datetime)">
                  <input id="id_end_datetime" v-model="details.end_datetime" type="datetime-local" name="end_datetime" class="form-control" required :class="{ 'is-invalid': errorsFor(fieldErrors, 'end_datetime').length }">
                </FormField>
              </div>

              <div class="row gx-2">
                <FormField class="col-md-6" input-id="id_number_of_seats" label="Number of seats" required :errors="errorsFor(fieldErrors, 'number_of_seats')">
                  <input id="id_number_of_seats" v-model="details.number_of_seats" type="number" name="number_of_seats" class="form-control smallNumber" min="1" step="1" required :class="{ 'is-invalid': errorsFor(fieldErrors, 'number_of_seats').length }">
                </FormField>
                <FormField
                  class="col-md-6"
                  input-id="id_quorum"
                  label="Quorum (%)"
                  required
                  :errors="errorsFor(fieldErrors, 'quorum')"
                  help-text="Minimum turnout percentage required by both voter count and vote weight; if not reached, the end date may be extended."
                >
                  <input id="id_quorum" v-model="details.quorum" type="number" name="quorum" class="form-control smallNumber" min="0" max="100" step="1" required :class="{ 'is-invalid': errorsFor(fieldErrors, 'quorum').length }">
                </FormField>
              </div>

              <FormField
                input-id="id_eligible_group_cn"
                label="Eligible group (optional)"
                :errors="errorsFor(fieldErrors, 'eligible_group_cn')"
                help-text="If set, only members of this group will receive voting credentials when the election starts, and only members of this group can be candidates."
              >
                <RemoteSelect
                  id="id_eligible_group_cn"
                  name="eligible_group_cn"
                  :value="details.eligible_group_cn"
                  :label="details.eligible_group_cn"
                  :ajax-url="bootstrap.groupsSearchApiUrl"
                  placeholder="(no group restriction)"
                  :invalid="errorsFor(fieldErrors, 'eligible_group_cn').length > 0"
                  :to-choices="groupChoices"
                  @change="onEligibleGroupPicked"
                />
              </FormField>
            </div>
          </div>
        </div>

        <div class="col-lg-3">
          <div class="card">
            <div class="card-body">
              <button type="submit" class="btn btn-primary w-100" title="Save changes as a draft" :disabled="saving">Save Draft</button>
              <!-- A block only with words in it, so that it takes no room between the buttons. -->
              <FormProblemLine :problem="problem" prefix="Not saved yet" :class="{ 'd-block mt-2': problem }" />

              <div v-if="!isEdit" class="alert alert-info py-2 m-2">
                Save the draft to enable starting the election.
              </div>
              <template v-else>
                <button
                  v-if="bootstrap.deleteApiUrl"
                  type="button"
                  class="btn btn-outline-danger w-100 mt-2"
                  title="Delete this draft election"
                  @click="deleteOpen = true"
                >
                  Delete Draft
                </button>

                <div v-if="startBootstrap" class="mt-2">
                  <ElectionStartAutomation
                    v-model:auto-start-enabled="autoStartEnabled"
                    :bootstrap="startBootstrap"
                    :start-datetime="draftProblems.length ? null : savedStart"
                    :save-changes="saveChanges"
                    :disabled="saving"
                    @started="onStarted"
                  />
                </div>
              </template>
            </div>
          </div>
        </div>
      </div>

      <div class="row">
        <div class="col-lg-12">
          <div class="card">
            <div class="card-header">
              <h3 class="card-title">Candidates and exclusion groups</h3>
            </div>
            <div class="card-body">
              <div class="text-muted mb-3">Eligible members: <span class="js-eligible-voters-count">{{ eligibleCount }}</span></div>
              <div v-if="eligibleCountError" class="alert alert-warning" role="alert">{{ eligibleCountError }}</div>

              <input type="hidden" name="candidates-TOTAL_FORMS" :value="candidateRows.length">
              <input type="hidden" name="candidates-INITIAL_FORMS" :value="initialFormCount(candidateRows)">
              <input type="hidden" name="candidates-MIN_NUM_FORMS" value="0">
              <input type="hidden" name="candidates-MAX_NUM_FORMS" value="1000">

              <div id="candidates-formset-body">
                <div v-for="(row, index) in candidateRows" v-show="!row.deleted" :key="row.key" class="border rounded px-3 pt-3 mb-3 candidate-form-row">
                  <input type="hidden" :name="`candidates-${index}-id`" :value="row.id ?? ''">
                  <input type="hidden" :name="`candidates-${index}-DELETE`" :value="row.deleted ? 'on' : ''">
                  <div class="row gx-2">
                    <FormField class="col-md-6" label="Candidate" :input-id="`id_candidates-${index}-freeipa_username`" :errors="errorsFor(row.errors, 'freeipa_username')">
                      <RemoteSelect
                        :id="`id_candidates-${index}-freeipa_username`"
                        :name="`candidates-${index}-freeipa_username`"
                        :value="row.freeipa_username"
                        :label="row.candidateLabel"
                        :ajax-url="bootstrap.eligibleUsersSearchApiUrl"
                        :invalid="errorsFor(row.errors, 'freeipa_username').length > 0"
                        :extra-params="candidateSearchParams"
                        :to-choices="userChoices"
                        @change="onCandidatePicked(row, $event)"
                      />
                    </FormField>
                    <FormField class="col-md-6" label="Nominated by" :input-id="`id_candidates-${index}-nominated_by`" :errors="errorsFor(row.errors, 'nominated_by')">
                      <RemoteSelect
                        :id="`id_candidates-${index}-nominated_by`"
                        :name="`candidates-${index}-nominated_by`"
                        :value="row.nominated_by"
                        :label="row.nominatorLabel"
                        :ajax-url="bootstrap.nominationUsersSearchApiUrl"
                        :invalid="errorsFor(row.errors, 'nominated_by').length > 0"
                        :extra-params="nominatorSearchParams"
                        :to-choices="nominatorChoices"
                        @change="onNominatorPicked(row, $event)"
                      />
                    </FormField>
                  </div>
                  <FormField label="Statement" :input-id="`id_candidates-${index}-description`" :errors="errorsFor(row.errors, 'description')">
                    <textarea :id="`id_candidates-${index}-description`" v-model="row.description" :name="`candidates-${index}-description`" class="form-control" rows="3" spellcheck="true" :class="{ 'is-invalid': errorsFor(row.errors, 'description').length }"></textarea>
                  </FormField>
                  <FormField label="Link" :input-id="`id_candidates-${index}-url`" :errors="[...errorsFor(row.errors, 'url'), ...errorsFor(row.errors, '__all__')]">
                    <!-- One row, so Remove stays level with the input whatever stands below it. -->
                    <div class="d-flex flex-column flex-md-row gap-2">
                      <input :id="`id_candidates-${index}-url`" v-model="row.url" type="url" :name="`candidates-${index}-url`" class="form-control" :class="{ 'is-invalid': errorsFor(row.errors, 'url').length }">
                      <button type="button" class="btn btn-outline-danger election-edit-remove-row" title="Remove this candidate" @click="removeRow(candidateRows, row, 'candidates-add-row')">Remove</button>
                    </div>
                  </FormField>
                </div>
              </div>

              <button id="candidates-add-row" type="button" class="btn btn-outline-primary btn-sm" title="Add another candidate" @click="addCandidate">Add candidate</button>

              <hr>

              <button
                id="exclusion-groups-toggle"
                type="button"
                class="alx-text-toggle text-muted"
                :aria-expanded="groupsOpen ? 'true' : 'false'"
                aria-controls="exclusion-groups-collapse"
                @click="groupsOpen = !groupsOpen"
              >
                <span aria-hidden="true" class="me-1 alx-collapse-chevron">▸</span>
                Configure exclusion groups
              </button>

              <div id="exclusion-groups-collapse" class="collapse mt-2" :class="{ show: groupsOpen }">
                <div class="card card-body">
                  <p class="text-muted">This interface allows you to define mutual exclusion rules between candidates within an election.
                    The AlmaLinux Bylaws state that "Only one Member which is part of a group of Related Companies
                    shall be entitled to have a representative on the Board of Directors at one time."
                  </p>

                  <input type="hidden" name="groups-TOTAL_FORMS" :value="groupRows.length">
                  <input type="hidden" name="groups-INITIAL_FORMS" :value="initialFormCount(groupRows)">
                  <input type="hidden" name="groups-MIN_NUM_FORMS" value="0">
                  <input type="hidden" name="groups-MAX_NUM_FORMS" value="1000">

                  <div id="groups-formset-body">
                    <div v-for="(row, index) in groupRows" v-show="!row.deleted" :key="row.key" class="border rounded px-3 pt-3 mb-3 group-form-row">
                      <input type="hidden" :name="`groups-${index}-id`" :value="row.id ?? ''">
                      <input type="hidden" :name="`groups-${index}-DELETE`" :value="row.deleted ? 'on' : ''">
                      <div class="row gx-2">
                        <FormField class="col-md-8" label="Group name" :input-id="`id_groups-${index}-name`" :errors="errorsFor(row.errors, 'name')">
                          <input :id="`id_groups-${index}-name`" v-model="row.name" type="text" :name="`groups-${index}-name`" class="form-control" placeholder="Employees of X" :class="{ 'is-invalid': errorsFor(row.errors, 'name').length }">
                        </FormField>
                        <FormField class="col-md-4" label="Max electable" :input-id="`id_groups-${index}-max_elected`" :errors="errorsFor(row.errors, 'max_elected')">
                          <input :id="`id_groups-${index}-max_elected`" v-model="row.max_elected" type="number" :name="`groups-${index}-max_elected`" class="form-control" min="1" :class="{ 'is-invalid': errorsFor(row.errors, 'max_elected').length }">
                        </FormField>
                      </div>
                      <FormField
                        label="Group candidates"
                        help-text="Select candidates included in this group."
                        :input-id="`id_groups-${index}-candidate_usernames`"
                        :errors="[...errorsFor(row.errors, 'candidate_usernames'), ...errorsFor(row.errors, '__all__')]"
                      >
                        <select :id="`id_groups-${index}-candidate_usernames`" v-model="row.candidate_usernames" :name="`groups-${index}-candidate_usernames`" class="form-select" multiple size="6" :class="{ 'is-invalid': errorsFor(row.errors, 'candidate_usernames').length }">
                          <option v-for="choice in groupCandidateChoices" :key="choice.id" :value="choice.id">{{ choice.text }}</option>
                        </select>
                      </FormField>
                      <div class="text-end mb-3">
                        <button type="button" class="btn btn-outline-danger election-edit-remove-row" title="Remove this exclusion group" @click="removeRow(groupRows, row, 'groups-add-row')">Remove</button>
                      </div>
                    </div>
                  </div>

                  <button id="groups-add-row" type="button" class="btn btn-outline-primary btn-sm" title="Add another exclusion group" @click="addGroup">Add exclusion group</button>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <ComposeCard
        :compose="compose"
        :unsaved="emailUnsaved"
        title="Voting credential email"
        help-text="Use election variables to personalize the subject and content."
        :available-variables="availableVariables"
        :subject-field="subjectField"
        :html-content-field="htmlContentField"
        :text-content-field="textContentField"
      />
    </form>

    <LeaveDialog :guard="guard" />

    <VueModal
      v-if="templateChangedOpen"
      id="edit-template-changed-modal"
      title="Email template changed"
      @close="chooseEmailSaveMode(null)"
    >
      You changed the email template selection. Do you want to save the new template + contents to this election, or keep the previously saved email configuration?
      <template #footer>
        <button type="button" class="btn btn-outline-secondary" title="Close dialog without saving" @click="chooseEmailSaveMode(null)">Cancel</button>
        <button id="edit-keep-existing-email-btn" type="button" class="btn btn-outline-secondary" title="Keep the existing email content" @click="chooseEmailSaveMode('keep_existing')">Keep previously saved email</button>
        <button id="edit-save-email-btn" type="button" class="btn btn-primary" title="Save the new template and contents" @click="chooseEmailSaveMode('save')">Save template + contents</button>
      </template>
    </VueModal>

    <ConfirmModal
      v-if="deleteOpen && bootstrap.deleteApiUrl"
      id="delete-draft-election-modal"
      title="Delete draft election?"
      confirm-label="Delete draft"
      confirm-title="Delete this draft election"
      :action-url="bootstrap.deleteApiUrl"
      @done="onDeleted"
      @close="deleteOpen = false"
    >
      Delete this draft election?
    </ConfirmModal>
  </div>
</template>
