<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from "vue";

import ElectionStartAutomation from "../election-detail/ElectionStartAutomation.vue";
import type { ElectionStartAutomationBootstrap } from "../election-detail/types";
import ComposeCard from "../email-tools/ComposeCard.vue";
import { findComposeInstance, useComposeSaveHandlers } from "../email-tools/compose-actions";
import type { ComposeFieldSpec, ComposeTemplateOption, ComposeVariable } from "../email-tools/types";
import ConfirmModal from "../shared/components/ConfirmModal.vue";
import FormField from "../shared/components/FormField.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import RemoteSelect, { type SelectChoice } from "../shared/components/RemoteSelect.vue";
import VueModal from "../shared/components/VueModal.vue";
import { useLatestRequest } from "../shared/composables/useLatestRequest";
import { errorMessage as failureMessage, getJson, postForm } from "../shared/http";
import { groupChoices, userChoices } from "../shared/selectChoices";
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
const { validateForm, onFieldBlur, onFieldInput } = useFormValidation();
const composeRoot = ref<HTMLElement | null>(null);

const electionId = ref<number | null>(null);
const autoStartEnabled = ref(false);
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
const successMessage = ref("");
const errorMessage = ref("");
const saving = ref(false);

const eligibleCount = ref(0);
// Group and date edits re-count quickly; only the newest count is shown.
const { error: eligibleCountError, run: runEligibleCount } = useLatestRequest();

// The compose inputs are driven by templated_email.js, not v-model; these hold the values
// Vue binds so a re-render of the card doesn't revert what the operator typed.
const composeValues = reactive({ subject: "", html_content: "", text_content: "" });
const templateOptions = ref<ComposeTemplateOption[]>([]);
const selectedTemplateId = ref<number | null>(null);
const availableVariables = ref<ComposeVariable[]>([]);
// The template the election has saved: picking another one asks how to save the email.
const originalTemplateId = ref("");
const emailSaveMode = ref("");
let composeInitialized = false;
let composeLoadedTemplateId: number | null = null;

const templateChangedOpen = ref(false);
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
  return cutoff ? `Eligibility cutoff date: ${cutoff} 00:00 UTC.` : "";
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

function composeField(name: "subject" | "html_content" | "text_content", rows?: number): ComposeFieldSpec {
  return {
    id: `id_${name}`,
    name,
    value: composeValues[name],
    cssClass: "form-control",
    rows,
    attrs: name === "subject" ? {} : { spellcheck: "true" },
    errors: fieldErrors.value[name] ?? [],
  };
}

const subjectField = computed(() => composeField("subject"));
const htmlContentField = computed(() => composeField("html_content", 10));
const textContentField = computed(() => composeField("text_content", 10));
const composePreview = { subject: "", html: "", text: "" };

function keepComposeValues(data?: FormData): void {
  if (formEl.value === null) {
    return;
  }
  const source = data ?? new FormData(formEl.value);
  for (const name of ["subject", "html_content", "text_content"] as const) {
    const value = source.get(name);
    if (typeof value === "string") {
      composeValues[name] = value;
    }
  }
}

useComposeSaveHandlers({
  templateOptions,
  selectedTemplateId,
  onAfterSave: () => {
    keepComposeValues();
    // Save as selects the new template: that is an explicit choice to save it with the election.
    if (selectedTemplateId.value !== composeLoadedTemplateId) {
      composeLoadedTemplateId = selectedTemplateId.value;
      emailSaveMode.value = "save";
    }
  },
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
  minMembershipAgeDays.value = payload.min_membership_age_days;
  details.name = election.name;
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
}

function applyEmailPayload(payload: CredentialEmailTemplatePayload): void {
  composeValues.subject = payload.subject;
  composeValues.html_content = payload.html_content;
  composeValues.text_content = payload.text_content;
  templateOptions.value = payload.template_options;
  selectedTemplateId.value = payload.selected_template_id;
  composeLoadedTemplateId = payload.selected_template_id;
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
  return true;
}

/** Make the compose card show the email as saved, without re-creating its editors. */
async function syncCompose(): Promise<void> {
  await nextTick();
  if (!composeInitialized) {
    composeInitialized = true;
    window.TemplatedEmailComposeRegistry?.initAll(document);
  }
  const instance = findComposeInstance(composeRoot.value);
  if (instance === null) {
    return;
  }
  instance.setTemplateId(originalTemplateId.value);
  instance.setValues({ subject: composeValues.subject, html: composeValues.html_content, text: composeValues.text_content });
  // The saved email is what Restore goes back to and what "Unsaved changes" compares with.
  instance.markBaseline();
  instance.setRestoreEnabled(true);
  // The card renders only after the editor payload loads, so nothing has rendered its preview yet.
  window.TemplatedEmailComposePreview?.schedulePreviewRefresh(instance, 0);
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
function removeRow<T extends { id: number | null; deleted: boolean }>(rows: T[], row: T): void {
  if (row.id !== null) {
    row.deleted = true;
    return;
  }
  rows.splice(rows.indexOf(row), 1);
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

function onFormSubmit(event: Event): void {
  // The compose card's save/save-as modals have their own forms, whose submits bubble here.
  if (event.target === formEl.value && formEl.value !== null && validateForm(formEl.value)) {
    void requestSave();
  }
}

async function requestSave(): Promise<void> {
  if (formEl.value === null || saving.value) {
    return;
  }
  const data = new FormData(formEl.value);
  keepComposeValues(data);
  const templateId = String(data.get("email_template_id") || "");
  if (isEdit.value && emailSaveMode.value === "" && templateId !== originalTemplateId.value) {
    templateChangedOpen.value = true;
    return;
  }
  await save();
}

async function chooseEmailSaveMode(mode: "keep_existing" | "save"): Promise<void> {
  emailSaveMode.value = mode;
  templateChangedOpen.value = false;
  await save();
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
}

async function save(): Promise<void> {
  if (formEl.value === null) {
    return;
  }
  saving.value = true;
  successMessage.value = "";
  const body = new FormData(formEl.value);
  keepComposeValues(body);
  body.set("email_save_mode", emailSaveMode.value);
  const result = await postForm<ElectionSaveRejection & { election?: { id: number } }>(
    props.bootstrap.saveApiUrl,
    body,
  );
  if (!result.ok) {
    saving.value = false;
    applySaveErrors(result.data, result.error);
    return;
  }
  if (!isEdit.value) {
    window.location.assign(fillUrlTemplate(props.bootstrap.editUrlTemplate, "__election_id__", result.data!.election!.id));
    return;
  }
  applySaveErrors(null, "");
  errorMessage.value = "";
  if (await loadEditor()) {
    await syncCompose();
    successMessage.value = "Draft saved.";
  }
  saving.value = false;
}

function onDeleted(): void {
  window.location.assign(props.bootstrap.electionsUrl);
}

// A started election can no longer be edited: its edit route redirects to the election's page.
function onStarted(): void {
  window.location.reload();
}

onMounted(async () => {
  if (await loadEditor()) {
    await syncCompose();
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
      <div v-if="successMessage" class="alert alert-success" role="status">{{ successMessage }}</div>
      <div v-if="errorMessage" class="alert alert-danger" role="alert">{{ errorMessage }}</div>

      <div class="row">
        <div class="col-lg-9">
          <div class="card card-outline card-primary">
            <div class="card-header d-flex align-items-center">
              <h3 class="card-title mb-0">Election details</h3>
              <span class="badge text-bg-warning ms-auto">draft</span>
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
                <FormField class="col-md-6" input-id="id_start_datetime" label="Start datetime" required :errors="errorsFor(fieldErrors, 'start_datetime')">
                  <input id="id_start_datetime" v-model="details.start_datetime" type="datetime-local" name="start_datetime" class="form-control" required :class="{ 'is-invalid': errorsFor(fieldErrors, 'start_datetime').length }" @change="onStartChanged">
                  <template #help><span data-election-edit-start-cutoff-help>{{ cutoffHelp }}</span></template>
                </FormField>
                <FormField class="col-md-6" input-id="id_end_datetime" label="End datetime" required :errors="errorsFor(fieldErrors, 'end_datetime')">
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

              <div v-for="message in errorsFor(fieldErrors, '__all__')" :key="message" class="text-danger">{{ message }}</div>
            </div>
          </div>
        </div>

        <div class="col-lg-3">
          <div class="card card-outline card-secondary">
            <div class="card-body">
              <button type="submit" class="btn btn-primary w-100" title="Save changes as a draft" :disabled="saving">Save Draft</button>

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
                  <ElectionStartAutomation v-model:auto-start-enabled="autoStartEnabled" :bootstrap="startBootstrap" @started="onStarted" />
                </div>

                <div class="text-muted small mt-2">
                  Starting an election sends credential emails to all eligible voters and locks settings.
                </div>
              </template>
            </div>
          </div>
        </div>
      </div>

      <div class="row">
        <div class="col-lg-12">
          <div class="card card-outline card-warning">
            <div class="card-header">
              <h3 class="card-title">Candidates &amp; exclusion groups</h3>
            </div>
            <div class="card-body">
              <div class="text-muted mb-3">Eligible members: <span class="js-eligible-voters-count">{{ eligibleCount }}</span></div>
              <div v-if="eligibleCountError" class="alert alert-warning" role="alert">{{ eligibleCountError }}</div>

              <input type="hidden" name="candidates-TOTAL_FORMS" :value="candidateRows.length">
              <input type="hidden" name="candidates-INITIAL_FORMS" :value="initialFormCount(candidateRows)">
              <input type="hidden" name="candidates-MIN_NUM_FORMS" value="0">
              <input type="hidden" name="candidates-MAX_NUM_FORMS" value="1000">

              <div class="table-responsive">
                <table class="table table-sm">
                  <thead>
                    <tr>
                      <th style="width: 18%">Candidate</th>
                      <th style="width: 18%">Nominated by</th>
                      <th>Blurb</th>
                      <th style="width: 22%">URL</th>
                      <th style="width: 6%">Remove</th>
                    </tr>
                  </thead>
                  <tbody id="candidates-formset-body">
                    <tr v-for="(row, index) in candidateRows" v-show="!row.deleted" :key="row.key" class="candidate-form-row">
                      <td>
                        <input type="hidden" :name="`candidates-${index}-id`" :value="row.id ?? ''">
                        <input type="hidden" :name="`candidates-${index}-DELETE`" :value="row.deleted ? 'on' : ''">
                        <RemoteSelect
                          :name="`candidates-${index}-freeipa_username`"
                          :value="row.freeipa_username"
                          :label="row.candidateLabel"
                          :ajax-url="bootstrap.eligibleUsersSearchApiUrl"
                          :invalid="errorsFor(row.errors, 'freeipa_username').length > 0"
                          :extra-params="candidateSearchParams"
                          :to-choices="userChoices"
                          @change="onCandidatePicked(row, $event)"
                        />
                        <div v-for="message in errorsFor(row.errors, 'freeipa_username')" :key="message" class="invalid-feedback d-block">{{ message }}</div>
                      </td>
                      <td>
                        <RemoteSelect
                          :name="`candidates-${index}-nominated_by`"
                          :value="row.nominated_by"
                          :label="row.nominatorLabel"
                          :ajax-url="bootstrap.nominationUsersSearchApiUrl"
                          :invalid="errorsFor(row.errors, 'nominated_by').length > 0"
                          :extra-params="nominatorSearchParams"
                          :to-choices="nominatorChoices"
                          @change="onNominatorPicked(row, $event)"
                        />
                        <div v-for="message in errorsFor(row.errors, 'nominated_by')" :key="message" class="invalid-feedback d-block">{{ message }}</div>
                      </td>
                      <td>
                        <textarea v-model="row.description" :name="`candidates-${index}-description`" class="form-control" rows="2" spellcheck="true" :class="{ 'is-invalid': errorsFor(row.errors, 'description').length }"></textarea>
                        <div v-for="message in errorsFor(row.errors, 'description')" :key="message" class="invalid-feedback d-block">{{ message }}</div>
                      </td>
                      <td>
                        <input v-model="row.url" type="url" :name="`candidates-${index}-url`" class="form-control" :class="{ 'is-invalid': errorsFor(row.errors, 'url').length }">
                        <div v-for="message in errorsFor(row.errors, 'url')" :key="message" class="invalid-feedback d-block">{{ message }}</div>
                        <div v-for="message in errorsFor(row.errors, '__all__')" :key="message" class="invalid-feedback d-block">{{ message }}</div>
                      </td>
                      <td class="text-center">
                        <button type="button" class="btn btn-sm btn-outline-danger election-edit-remove-row" title="Remove this candidate" @click="removeRow(candidateRows, row)">Remove</button>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>

              <button id="candidates-add-row" type="button" class="btn btn-outline-primary btn-sm" title="Add another candidate" @click="addCandidate">Add candidate</button>

              <hr>

              <a
                id="exclusion-groups-toggle"
                class="text-muted"
                href="#exclusion-groups-collapse"
                role="button"
                :aria-expanded="groupsOpen ? 'true' : 'false'"
                aria-controls="exclusion-groups-collapse"
                @click.prevent="groupsOpen = !groupsOpen"
              >
                <span aria-hidden="true" class="me-1 alx-collapse-chevron">▸</span>
                Configure exclusion groups
              </a>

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

                  <div class="table-responsive">
                    <table class="table table-sm mb-2">
                      <thead>
                        <tr>
                          <th style="width: 30%">Group Name</th>
                          <th style="width: 12%">Max electable</th>
                          <th>Candidates</th>
                          <th style="width: 6%">Remove</th>
                        </tr>
                      </thead>
                      <tbody id="groups-formset-body">
                        <tr v-for="(row, index) in groupRows" v-show="!row.deleted" :key="row.key" class="group-form-row">
                          <td>
                            <input type="hidden" :name="`groups-${index}-id`" :value="row.id ?? ''">
                            <input type="hidden" :name="`groups-${index}-DELETE`" :value="row.deleted ? 'on' : ''">
                            <input v-model="row.name" type="text" :name="`groups-${index}-name`" class="form-control" placeholder="Employees of X" :class="{ 'is-invalid': errorsFor(row.errors, 'name').length }">
                            <div v-for="message in errorsFor(row.errors, 'name')" :key="message" class="invalid-feedback d-block">{{ message }}</div>
                          </td>
                          <td>
                            <input v-model="row.max_elected" type="number" :name="`groups-${index}-max_elected`" class="form-control" min="1" :class="{ 'is-invalid': errorsFor(row.errors, 'max_elected').length }">
                            <div v-for="message in errorsFor(row.errors, 'max_elected')" :key="message" class="invalid-feedback d-block">{{ message }}</div>
                          </td>
                          <td>
                            <select v-model="row.candidate_usernames" :name="`groups-${index}-candidate_usernames`" class="form-select" multiple size="6" :class="{ 'is-invalid': errorsFor(row.errors, 'candidate_usernames').length }">
                              <option v-for="choice in groupCandidateChoices" :key="choice.id" :value="choice.id">{{ choice.text }}</option>
                            </select>
                            <div v-for="message in errorsFor(row.errors, 'candidate_usernames')" :key="message" class="invalid-feedback d-block">{{ message }}</div>
                            <div v-for="message in errorsFor(row.errors, '__all__')" :key="message" class="invalid-feedback d-block">{{ message }}</div>
                            <div class="text-muted small">Select candidates included in this group.</div>
                          </td>
                          <td class="text-center">
                            <button type="button" class="btn btn-sm btn-outline-danger election-edit-remove-row" title="Remove this exclusion group" @click="removeRow(groupRows, row)">Remove</button>
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>

                  <button id="groups-add-row" type="button" class="btn btn-outline-primary btn-sm" title="Add another exclusion group" @click="addGroup">Add exclusion group</button>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div ref="composeRoot">
        <ComposeCard
          title="Voting credential email"
          help-text="Use election variables to personalize the subject and content."
          :template-options="templateOptions"
          :selected-template-id="selectedTemplateId"
          :available-variables="availableVariables"
          :preview-url="bootstrap.emailPreviewApiUrl"
          :preview="composePreview"
          :subject-field="subjectField"
          :html-content-field="htmlContentField"
          :text-content-field="textContentField"
          :save-url-template="bootstrap.templateSaveUrlTemplate"
          :save-as-url="bootstrap.templateSaveAsUrl"
        />
      </div>
    </form>

    <VueModal
      v-if="templateChangedOpen"
      id="edit-template-changed-modal"
      title="Email template changed"
      @close="templateChangedOpen = false"
    >
      You changed the email template selection. Do you want to save the new template + contents to this election, or keep the previously saved email configuration?
      <template #footer>
        <button type="button" class="btn btn-secondary" title="Close dialog without saving" @click="templateChangedOpen = false">Cancel</button>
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
