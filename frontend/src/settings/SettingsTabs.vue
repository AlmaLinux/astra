<script setup lang="ts">
import { computed, nextTick, onMounted, ref, toRaw, watch } from "vue";

import FormField from "../shared/components/FormField.vue";
import GuardedButton from "../shared/components/GuardedButton.vue";
import ListEditor from "../shared/components/ListEditor.vue";
import VueModal from "../shared/components/VueModal.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { formatUtcDate, formatUtcDateTime } from "../shared/dateFormatting";
import { applyFieldErrors, postForm } from "../shared/http";
import { membershipLogActionLabel } from "../shared/membershipPresentation";
import { fieldAttrs, fieldClass } from "../shared/serverForm";
import { fillUrlTemplate, groupDetailUrl } from "../shared/urlTemplates";
import { avatarProviderInfo } from "./avatarProviders";
import {
  fetchSettingsPayload,
  settingsTabLabels,
  type SettingsBootstrap,
  type SettingsField,
  type SettingsForm,
  type SettingsOtpEnrollment,
  type SettingsPayload,
  type SettingsSaveResult,
} from "./types";

const props = defineProps<{
  bootstrap: SettingsBootstrap;
  payload: SettingsPayload;
}>();

type SettingsOtpToken = SettingsPayload["security"]["otpTokens"][number];
type SettingsMembership = SettingsPayload["membership"]["activeMemberships"][number];
type Notice = { level: "success" | "info" | "warning" | "danger"; text: string };

// A copy: submits write field errors into it and refetches replace it, neither of which may touch the prop.
const payload = ref<SettingsPayload>(structuredClone(toRaw(props.payload)));
const loadError = ref("");
const activeTab = ref(props.payload.activeTab);
const renamingTokenId = ref<string | null>(null);
const otpRenameDrafts = ref<Record<string, string>>({});
const notices = ref<Notice[]>([]);
const submitting = ref(false);
// Bumped after every successful submit: forms keyed on it re-render from the refetched payload, dropping typed input.
const formVersion = ref(0);
const avatarModalOpen = ref(false);
const addTokenModalOpen = ref(false);
const otpEnrollment = ref<SettingsOtpEnrollment | null>(null);
const otpQrVisible = ref(false);
const openMembershipExit = ref<string | null>(null);
type OtpTokenActionKind = "enable" | "disable" | "delete";
// Token actions that ask for the password again, and what to say about them.
const otpTokenActionLabels: Record<OtpTokenActionKind, { title: string; url: "otpEnableUrl" | "otpDisableUrl" | "otpDeleteUrl"; done: string }> = {
  enable: { title: "Enable", url: "otpEnableUrl", done: "OTP token enabled." },
  disable: { title: "Disable", url: "otpDisableUrl", done: "OTP token disabled." },
  delete: { title: "Delete", url: "otpDeleteUrl", done: "OTP token deleted." },
};
const otpTokenAction = ref<{ kind: OtpTokenActionKind; token: SettingsOtpToken } | null>(null);
const { validateForm, onFieldBlur, onFieldInput } = useFormValidation();

const fieldLabels: Record<string, string> = {
  givenname: "First Name",
  sn: "Last Name",
  country_code: "Country",
  fasPronoun: "Pronouns",
  fasLocale: "Locale",
  fasTimezone: "Timezone",
  fasWebsiteUrl: "Website or Blog URL",
  fasRssUrl: "RSS URL",
  fasIRCNick: "Chat Nicknames",
  fasGitHubUsername: "GitHub Username",
  fasGitLabUsername: "GitLab Username",
  mail: "E-mail Address",
  fasRHBZEmail: "Red Hat Bugzilla Email",
  fasGPGKeyId: "GPG Key IDs",
  ipasshpubkey: "SSH Public Keys",
  current_password: "Current Password",
  otp: "OTP code",
  new_password: "New Password",
  confirm_new_password: "Confirm New Password",
  description: "Token name",
  code: "Verification Code",
  fasIsPrivate: "Hide profile details",
  reason_category: "Reason",
  reason_text: "Optional details",
  acknowledge_retained_data: "I understand that some records may be retained for legal, security, or audit reasons.",
  token: "Token",
};

const accountDeletionStatusLabels: Record<string, string> = {
  pending_review: "Pending review",
  pending_privilege_check: "Pending privilege check",
  approved: "Approved",
  rejected: "Rejected",
  cancelled: "Cancelled",
  completed: "Completed",
};

const tabs = computed(() => payload.value.tabs);
const avatarProvider = computed(() => avatarProviderInfo(payload.value.profile.avatarProvider));
// The server refuses to disable or delete the last enabled token, so don't offer it.
const lastEnabledTokenId = computed(() => {
  const enabled = payload.value.security.otpTokens.filter((token) => !token.disabled);
  return enabled.length === 1 ? enabled[0].uniqueId : null;
});
const hasAgreementsTab = computed(() => tabs.value.includes("agreements") && payload.value.agreements !== undefined);

function findField(form: SettingsForm, name: string): SettingsField | null {
  if (!form) {
    return null;
  }
  return form.fields.find((field) => field.name === name) || null;
}

function accountDeletionField(name: string): SettingsField | null {
  const form = payload.value.privacy.accountDeletionForm;
  if (form === null || form === undefined) {
    return null;
  }
  return findField(form, name);
}

function stringValue(field: SettingsField | null): string {
  return field?.value || "";
}

function invalidFieldClass(field: SettingsField | null, fallback = "form-control"): string {
  const baseClass = fieldClass(field, fallback);
  return hasFieldErrors(field) ? `${baseClass} is-invalid` : baseClass;
}

function checkboxFieldClass(field: SettingsField | null): string {
  const baseClass = (field?.attrs.class || "form-check-input").replace(/\bcustom-control-input\b/g, "form-check-input").trim() || "form-check-input";
  return hasFieldErrors(field) ? `${baseClass} is-invalid` : baseClass;
}

function hasFieldErrors(field: SettingsField | null): boolean {
  return (field?.errors.length ?? 0) > 0;
}

function isSelected(field: SettingsField | null, optionValue: string): boolean {
  return stringValue(field) === optionValue;
}

function isChecked(field: SettingsField | null): boolean {
  return Boolean(field?.checked);
}

function showOtpRename(token: SettingsOtpToken): void {
  renamingTokenId.value = token.uniqueId;
  otpRenameDrafts.value[token.uniqueId] = otpRenameDrafts.value[token.uniqueId] ?? token.description;
}

function hideOtpRename(): void {
  renamingTokenId.value = null;
}

function otpRenameValue(token: SettingsOtpToken): string {
  return otpRenameDrafts.value[token.uniqueId] ?? token.description;
}

function updateOtpRenameValue(tokenId: string, event: Event): void {
  otpRenameDrafts.value[tokenId] = (event.target as HTMLInputElement).value;
}

function tabHref(tab: string): string {
  switch (tab) {
    case "profile":
      return props.bootstrap.routeConfig.profileUrl;
    case "emails":
      return props.bootstrap.routeConfig.emailsUrl;
    case "keys":
      return props.bootstrap.routeConfig.keysUrl;
    case "security":
      return props.bootstrap.routeConfig.securityUrl;
    case "privacy":
      return props.bootstrap.routeConfig.privacyUrl;
    case "membership":
      return props.bootstrap.routeConfig.membershipUrl;
    case "agreements":
      return props.bootstrap.routeConfig.agreementsUrl;
    default:
      return props.bootstrap.routeConfig.profileUrl;
  }
}

function activateTab(tab: string, event?: Event): void {
  if (event) {
    event.preventDefault();
  }
  activeTab.value = tab;
  if (window.history?.replaceState) {
    const url = new URL(window.location.href);
    url.searchParams.set("tab", tab);
    window.history.replaceState({}, "", url.toString());
  }
}



function accountDeletionStatusLabel(status: string): string {
  return accountDeletionStatusLabels[status] || status;
}

function activeDeletionRequestCanBeCancelled(): boolean {
  const status = payload.value.privacy.activeDeletionRequest?.status;
  return status === "pending_review" || status === "pending_privilege_check";
}

function terminationUrl(code: string): string {
  return fillUrlTemplate(props.bootstrap.routeConfig.membershipTerminateUrlTemplate, "__membership_type_code__", code);
}

function agreementDetailUrl(agreementCn: string): string {
  return fillUrlTemplate(props.bootstrap.routeConfig.agreementDetailUrlTemplate, "__agreement_cn__", agreementCn);
}

function toggleMembershipExit(code: string): void {
  openMembershipExit.value = openMembershipExit.value === code ? null : code;
}

function initEnhancements(): void {
  nextTick(() => {
    if (payload.value.profile.highlight === "country_code") {
      document.getElementById("id_country_code")?.focus();
    }
  });
}

/** The detail endpoint for the tab being viewed, keeping the agreement and highlight the page was opened with. */
function detailUrl(): string {
  const url = new URL(props.bootstrap.apiUrl, window.location.origin);
  const pageParams = new URLSearchParams(window.location.search);
  for (const key of ["agreement", "highlight"]) {
    const value = pageParams.get(key);
    if (value) {
      url.searchParams.set(key, value);
    }
  }
  url.searchParams.set("tab", activeTab.value);
  return `${url.pathname}${url.search}`;
}

async function loadPayload(): Promise<void> {
  try {
    payload.value = await fetchSettingsPayload(detailUrl());
  } catch {
    loadError.value = "Unable to load settings right now.";
  }
}

function showNotices(list: Notice[]): void {
  notices.value = list;
  // Forms can sit far below the notices (e.g. the end of the profile tab), so bring them into view.
  nextTick(() => document.querySelector("[data-settings-notices]")?.scrollIntoView?.({ block: "nearest" }));
}

async function reloadWith(list: Notice[]): Promise<void> {
  await loadPayload();
  formVersion.value += 1;
  showNotices(list);
}

/**
 * POST to a settings API endpoint, from a form's submit event or an explicit body. Rejections land on
 * `form` (the server-described form being submitted) when there is one, otherwise they become a notice.
 */
async function submitSettings<T>(url: string, source: Event | FormData, form: SettingsForm | null = null): Promise<T | null> {
  if (source instanceof Event && !validateForm(source.target as HTMLFormElement)) {
    return null;
  }
  const body = source instanceof FormData ? source : new FormData(source.target as HTMLFormElement);
  submitting.value = true;
  notices.value = [];
  if (form !== null) {
    // Cleared first, so a field refused again is marked again (see useFormValidation).
    applyFieldErrors(form.fields, {});
  }
  const result = await postForm<T>(url, body);
  submitting.value = false;
  if (form !== null) {
    form.nonFieldErrors = applyFieldErrors(form.fields, result.errors);
  }
  if (result.ok) {
    return result.data;
  }
  if (form !== null) {
    if (result.error) {
      form.nonFieldErrors.push(result.error);
    }
  } else {
    showNotices([{ level: "danger", text: result.error || Object.values(result.errors).flat().join(" ") }]);
  }
  return null;
}

/** Submit, then refetch the page data and report `successText`; returns whether the submit succeeded. */
async function submitAndReload(url: string, source: Event | FormData, form: SettingsForm | null, successText: string): Promise<boolean> {
  if ((await submitSettings(url, source, form)) === null) {
    return false;
  }
  await reloadWith([{ level: "success", text: successText }]);
  return true;
}

/** Pages that send users here to fix something link with `?return=` (a same-site path, or "profile") to come back afterwards. */
function followReturnTarget(): boolean {
  const target = new URLSearchParams(window.location.search).get("return") || "";
  let destination: string | null = null;
  if (target === "profile") {
    destination = props.bootstrap.routeConfig.userProfileUrl;
  } else if (target.startsWith("/") && !target.startsWith("//")) {
    const url = new URL(target, window.location.origin);
    // Backslash tricks like "/\evil.example" resolve off-site; only same-origin targets are followed.
    // Follow the verified URL itself: a rebuilt path like "//evil.example/x" (from "/.//evil.example/x")
    // would be read as a scheme-relative URL and leave the site.
    if (url.origin === window.location.origin) {
      destination = url.href;
    }
  }
  if (destination === null) {
    return false;
  }
  window.location.assign(destination);
  return true;
}

function saveNotices(result: SettingsSaveResult, successText: string): Notice[] {
  const list: Notice[] = result.skipped_fields.map((name) => ({
    level: "warning",
    text: `Saved, but '${fieldLabels[name] || name}' is not editable on this FreeIPA server.`,
  }));
  if (result.changed) {
    list.push({ level: "success", text: successText });
  }
  if (result.validation_sent) {
    list.push({ level: "success", text: "We sent you an email to validate your new email address. Please check your inbox." });
  }
  if (list.length === 0) {
    list.push({ level: "info", text: "No changes to save." });
  }
  return list;
}

async function saveTab(event: Event, url: string, form: SettingsForm, successText: string, followReturn = false): Promise<void> {
  const result = await submitSettings<SettingsSaveResult>(url, event, form);
  if (result === null || (followReturn && result.changed && followReturnTarget())) {
    return;
  }
  await reloadWith(saveNotices(result, successText));
}

async function signAgreement(event: Event): Promise<void> {
  const result = await submitSettings<{ already_signed: boolean }>(props.bootstrap.routeConfig.agreementSignUrl, event);
  if (result === null || followReturnTarget()) {
    return;
  }
  // Signing from the detail view lands back on the agreements list, as the old form redirect did.
  window.history.replaceState({}, "", props.bootstrap.routeConfig.agreementsUrl);
  await reloadWith([
    result.already_signed
      ? { level: "info", text: "You have already signed this agreement." }
      : { level: "success", text: "Agreement signed." },
  ]);
}

async function addOtpToken(event: Event, form: SettingsForm): Promise<void> {
  const enrollment = await submitSettings<SettingsOtpEnrollment>(props.bootstrap.routeConfig.otpAddUrl, event, form);
  if (enrollment === null) {
    return;
  }
  addTokenModalOpen.value = false;
  otpQrVisible.value = false;
  otpEnrollment.value = enrollment;
}

async function confirmOtpToken(event: Event, form: SettingsForm): Promise<void> {
  if (await submitAndReload(props.bootstrap.routeConfig.otpConfirmUrl, event, form, "The token has been created.")) {
    otpEnrollment.value = null;
  }
}

function askOtpTokenAction(kind: OtpTokenActionKind, token: SettingsOtpToken): void {
  // Drop errors left by an earlier attempt.
  const form = payload.value.security.otpTokenAction.form;
  form.nonFieldErrors = applyFieldErrors(form.fields, {});
  otpTokenAction.value = { kind, token };
}

async function submitOtpTokenAction(event: Event, form: SettingsForm): Promise<void> {
  const action = otpTokenAction.value;
  if (action === null) {
    return;
  }
  const { url, done } = otpTokenActionLabels[action.kind];
  if (await submitAndReload(props.bootstrap.routeConfig[url], event, form, done)) {
    otpTokenAction.value = null;
  }
}

async function changeAvatar(url: string, event: Event, successText: string): Promise<void> {
  if (await submitAndReload(url, event, null, successText)) {
    avatarModalOpen.value = false;
  }
}

async function requestAccountDeletion(event: Event, form: SettingsForm): Promise<void> {
  const result = await submitSettings<{ created: boolean }>(props.bootstrap.routeConfig.accountDeletionSubmitUrl, event, form);
  if (result === null) {
    return;
  }
  await reloadWith([
    result.created
      ? { level: "success", text: "Your account deletion request has been submitted for review." }
      : { level: "info", text: "Your existing account deletion request is still pending review." },
  ]);
}

async function leaveMembership(event: Event, membership: SettingsMembership): Promise<void> {
  if (await submitAndReload(terminationUrl(membership.membershipTypeCode), event, membership.terminationForm, "Membership terminated.")) {
    openMembershipExit.value = null;
  }
}

watch(
  () => payload.value,
  (value) => {
    activeTab.value = value.activeTab;
    renamingTokenId.value = null;
  },
);

onMounted(initEnhancements);
</script>

<template>
  <!-- Field validation listens here once for every settings form, modals included. -->
  <div data-settings-page @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
    <div v-if="loadError" class="alert alert-danger" role="alert">{{ loadError }}</div>
    <div v-else class="settings-page">
      <h1 class="m-0 mb-3">Settings for <a :href="bootstrap.routeConfig.userProfileUrl">profile</a></h1>

      <div data-settings-notices>
        <div v-for="notice in notices" :key="notice.text" class="alert" :class="`alert-${notice.level}`" role="alert">{{ notice.text }}</div>
      </div>

      <div class="card card-primary card-tabs settings-card mt-3">
        <div class="card-header p-0 pt-1">
          <ul class="nav nav-tabs" role="tablist">
            <li v-for="tab in tabs" :key="tab" class="nav-item">
              <a
                class="nav-link"
                :class="{ active: activeTab === tab }"
                :href="tabHref(tab)"
                :data-settings-tab="tab"
                role="tab"
                @click="activateTab(tab, $event)"
              >{{ settingsTabLabels[tab] || tab }}</a>
            </li>
          </ul>
        </div>

        <div class="card-body">
          <div class="tab-content">
            <div class="tab-pane" :class="{ active: activeTab === 'profile' }" data-settings-tab-pane="profile" role="tabpanel">
              <form novalidate class="m-0" @submit.prevent="saveTab($event, bootstrap.routeConfig.profileSubmitUrl, payload.profile.form, 'Profile updated in FreeIPA.', true)">
                <div v-if="payload.profile.form.nonFieldErrors.length" class="alert alert-danger">
                  <div v-for="errorItem in payload.profile.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div>
                </div>

                <div class="settings-form">
                  <div class="settings-profile-hero mb-4">
                    <div class="d-flex align-items-center">
                      <div class="settings-profile-avatar">
                        <img :src="payload.profile.avatarUrl" class="img-fluid rounded-circle" style="width:96px;height:96px;object-fit:cover;" alt="Avatar">
                      </div>
                      <div class="ms-3">
                        <button type="button" class="btn btn-outline-secondary" title="Update your avatar" @click="avatarModalOpen = true">Change avatar</button>
                        <div class="mt-1"><small class="text-muted">Upload a local avatar, or keep using your current avatar provider.</small></div>
                      </div>
                    </div>
                  </div>

                  <div class="row gx-2">
                    <FormField class="col-md-6" :field="findField(payload.profile.form, 'givenname')" :label="fieldLabels.givenname">
                      <input :id="findField(payload.profile.form, 'givenname')?.id || 'id_givenname'" name="givenname" type="text" :class="invalidFieldClass(findField(payload.profile.form, 'givenname'))" :value="stringValue(findField(payload.profile.form, 'givenname'))" v-bind="fieldAttrs(findField(payload.profile.form, 'givenname'))">
                    </FormField>
                    <FormField class="col-md-6" :field="findField(payload.profile.form, 'sn')" :label="fieldLabels.sn">
                      <input :id="findField(payload.profile.form, 'sn')?.id || 'id_sn'" name="sn" type="text" :class="invalidFieldClass(findField(payload.profile.form, 'sn'))" :value="stringValue(findField(payload.profile.form, 'sn'))" v-bind="fieldAttrs(findField(payload.profile.form, 'sn'))">
                    </FormField>
                  </div>

                  <FormField :field="findField(payload.profile.form, 'fasPronoun')" :label="fieldLabels.fasPronoun" help-text="Comma-separated.">
                    <input :id="findField(payload.profile.form, 'fasPronoun')?.id || 'id_fasPronoun'" name="fasPronoun" type="text" :class="invalidFieldClass(findField(payload.profile.form, 'fasPronoun'))" :value="stringValue(findField(payload.profile.form, 'fasPronoun'))" v-bind="fieldAttrs(findField(payload.profile.form, 'fasPronoun'))">
                  </FormField>

                  <datalist id="pronoun-options">
                    <option value="she / her / hers"></option>
                    <option value="he / him / his"></option>
                    <option value="they / them / theirs"></option>
                  </datalist>

                  <FormField
                    id="country-code-field-wrapper"
                    :class="payload.profile.highlight === 'country_code' ? 'settings-field-highlight' : ''"
                    :field="findField(payload.profile.form, 'country_code')"
                    :label="fieldLabels.country_code"
                    help-text="Required for compliance checks."
                  >
                    <select :id="findField(payload.profile.form, 'country_code')?.id || 'id_country_code'" name="country_code" :class="invalidFieldClass(findField(payload.profile.form, 'country_code'), 'form-select')" v-bind="fieldAttrs(findField(payload.profile.form, 'country_code'))">
                      <option v-for="option in findField(payload.profile.form, 'country_code')?.options || []" :key="option.value || '__empty__'" :value="option.value" :selected="isSelected(findField(payload.profile.form, 'country_code'), option.value)">{{ option.label }}</option>
                    </select>
                  </FormField>

                  <FormField :field="findField(payload.profile.form, 'fasLocale')" :label="fieldLabels.fasLocale" help-text="Example: en-US">
                    <input :id="findField(payload.profile.form, 'fasLocale')?.id || 'id_fasLocale'" name="fasLocale" type="text" :class="invalidFieldClass(findField(payload.profile.form, 'fasLocale'))" :value="stringValue(findField(payload.profile.form, 'fasLocale'))" v-bind="fieldAttrs(findField(payload.profile.form, 'fasLocale'))">
                    <datalist id="locale-options"><option v-for="locale in payload.profile.localeOptions" :key="locale" :value="locale"></option></datalist>
                  </FormField>

                  <FormField :field="findField(payload.profile.form, 'fasTimezone')" :label="fieldLabels.fasTimezone" help-text="IANA timezone like Europe/Madrid">
                    <input :id="findField(payload.profile.form, 'fasTimezone')?.id || 'id_fasTimezone'" name="fasTimezone" type="text" :class="invalidFieldClass(findField(payload.profile.form, 'fasTimezone'))" :value="stringValue(findField(payload.profile.form, 'fasTimezone'))" v-bind="fieldAttrs(findField(payload.profile.form, 'fasTimezone'))">
                    <datalist id="timezone-options"><option v-for="timezoneValue in payload.profile.timezoneOptions" :key="timezoneValue" :value="timezoneValue"></option></datalist>
                  </FormField>

                  <FormField input-id="id_fasWebsiteUrl" :field="findField(payload.profile.form, 'fasWebsiteUrl')" :label="fieldLabels.fasWebsiteUrl">
                    <ListEditor :model-value="stringValue(findField(payload.profile.form, 'fasWebsiteUrl'))" name="fasWebsiteUrl" input-id="id_fasWebsiteUrl" :label="fieldLabels.fasWebsiteUrl" add-label="Add website URL" add-title="Add another website URL" input-type="url" placeholder="https://example.com" split-comma />
                  </FormField>

                  <FormField input-id="id_fasRssUrl" :field="findField(payload.profile.form, 'fasRssUrl')" :label="fieldLabels.fasRssUrl">
                    <ListEditor :model-value="stringValue(findField(payload.profile.form, 'fasRssUrl'))" name="fasRssUrl" input-id="id_fasRssUrl" :label="fieldLabels.fasRssUrl" add-label="Add RSS URL" add-title="Add another RSS URL" input-type="url" placeholder="https://example.com/rss.xml" split-comma />
                  </FormField>

                  <small class="form-text text-muted">
                    The format is either <strong>username</strong> or <strong>username:server.name</strong> (IRC/Matrix). For Mattermost custom servers use <strong>@username:server.name:team</strong>:
                  </small>
                  <ul class="mb-2">
                    <li>For Mattermost: <strong>{{ payload.profile.chatDefaults.mattermostServer }}</strong> (team <strong>{{ payload.profile.chatDefaults.mattermostTeam }}</strong>)</li>
                    <li>For IRC: <strong>{{ payload.profile.chatDefaults.ircServer }}</strong></li>
                    <li>For Matrix: <strong>{{ payload.profile.chatDefaults.matrixServer }}</strong></li>
                  </ul>

                  <FormField input-id="id_fasIRCNick" :field="findField(payload.profile.form, 'fasIRCNick')" :label="fieldLabels.fasIRCNick">
                    <ListEditor :model-value="stringValue(findField(payload.profile.form, 'fasIRCNick'))" name="fasIRCNick" input-id="id_fasIRCNick" :label="fieldLabels.fasIRCNick" add-label="Add nickname" add-title="Add another chat nickname" :chat="{ kind: 'nickname', defaults: payload.profile.chatDefaults }" />
                  </FormField>

                  <FormField class="mt-3" :field="findField(payload.profile.form, 'fasGitHubUsername')" :label="fieldLabels.fasGitHubUsername">
                    <div class="input-group">
                      <span class="input-group-text">@</span>
                      <input :id="findField(payload.profile.form, 'fasGitHubUsername')?.id || 'id_fasGitHubUsername'" name="fasGitHubUsername" type="text" :class="invalidFieldClass(findField(payload.profile.form, 'fasGitHubUsername'))" :value="stringValue(findField(payload.profile.form, 'fasGitHubUsername'))" v-bind="fieldAttrs(findField(payload.profile.form, 'fasGitHubUsername'))">
                    </div>
                  </FormField>

                  <FormField :field="findField(payload.profile.form, 'fasGitLabUsername')" :label="fieldLabels.fasGitLabUsername">
                    <div class="input-group">
                      <span class="input-group-text">@</span>
                      <input :id="findField(payload.profile.form, 'fasGitLabUsername')?.id || 'id_fasGitLabUsername'" name="fasGitLabUsername" type="text" :class="invalidFieldClass(findField(payload.profile.form, 'fasGitLabUsername'))" :value="stringValue(findField(payload.profile.form, 'fasGitLabUsername'))" v-bind="fieldAttrs(findField(payload.profile.form, 'fasGitLabUsername'))">
                    </div>
                  </FormField>
                </div>

                <div class="d-flex justify-content-end"><button type="submit" class="btn btn-primary" title="Save profile changes" :disabled="submitting">Save</button></div>
              </form>

              <VueModal
                v-if="avatarModalOpen"
                id="avatar-modal"
                title="Avatar"
                dialog-style="max-width: 520px;"
                @close="avatarModalOpen = false"
              >
                      <div v-for="notice in notices" :key="notice.text" class="alert" :class="`alert-${notice.level}`" role="alert">{{ notice.text }}</div>
                      <div class="d-flex align-items-center">
                        <div style="width: 96px; height: 96px;"><img :src="payload.profile.avatarUrl" class="img-fluid rounded-circle" style="width:96px;height:96px;object-fit:cover;" alt="Avatar"></div>
                        <div class="ms-3">
                          <div><strong>Source:</strong> {{ avatarProvider.label }}</div>
                          <div v-if="avatarProvider.manageUrl && !payload.profile.avatarIsPrivate" class="mt-1"><a :href="avatarProvider.manageUrl" target="_blank" rel="noopener">Manage at provider</a></div>
                        </div>
                      </div>
                      <hr>
                      <form class="mb-2" @submit.prevent="changeAvatar(bootstrap.routeConfig.avatarUploadUrl, $event, 'Avatar updated.')">
                        <FormField input-id="id_avatar_upload" label="Upload a new avatar" required help-text="Uploading a new avatar replaces the previous one.">
                          <input id="id_avatar_upload" name="avatar" type="file" accept="image/*" class="form-control" required>
                        </FormField>
                        <button type="submit" class="btn btn-primary" title="Upload a new avatar" :disabled="submitting">Upload</button>
                      </form>
                      <form v-if="payload.profile.avatarProvider === 'local'" @submit.prevent="changeAvatar(bootstrap.routeConfig.avatarDeleteUrl, $event, 'Avatar deleted.')">
                        <button type="submit" class="btn btn-outline-danger" title="Remove uploaded avatar" :disabled="submitting">Delete local avatar</button>
                      </form>
              </VueModal>
            </div>

            <div class="tab-pane" :class="{ active: activeTab === 'emails' }" data-settings-tab-pane="emails" role="tabpanel">
              <form :key="formVersion" novalidate @submit.prevent="saveTab($event, bootstrap.routeConfig.emailsSubmitUrl, payload.emails.form, 'Email settings updated in FreeIPA.')">
                <div v-if="payload.emails.emailIsBlacklisted" class="callout callout-danger">
                  <h5>Email delivery problem</h5>
                  <p class="mb-2">Your current email address has been flagged for delivery problems - this can happen after a bounce (invalid address) or a spam complaint. Important notifications may not reach you.</p>
                  <p class="mb-0">Please update your email address to a working one below.</p>
                </div>
                <div v-if="payload.emails.form.nonFieldErrors.length" class="alert alert-danger"><div v-for="errorItem in payload.emails.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div></div>
                <FormField :field="findField(payload.emails.form, 'mail')" :label="fieldLabels.mail">
                  <input :id="findField(payload.emails.form, 'mail')?.id || 'id_mail'" name="mail" type="email" :class="invalidFieldClass(findField(payload.emails.form, 'mail'))" :value="stringValue(findField(payload.emails.form, 'mail'))" v-bind="fieldAttrs(findField(payload.emails.form, 'mail'))">
                </FormField>
                <FormField :field="findField(payload.emails.form, 'fasRHBZEmail')" :label="fieldLabels.fasRHBZEmail">
                  <input :id="findField(payload.emails.form, 'fasRHBZEmail')?.id || 'id_fasRHBZEmail'" name="fasRHBZEmail" type="email" :class="invalidFieldClass(findField(payload.emails.form, 'fasRHBZEmail'))" :value="stringValue(findField(payload.emails.form, 'fasRHBZEmail'))" v-bind="fieldAttrs(findField(payload.emails.form, 'fasRHBZEmail'))">
                </FormField>
                <button type="submit" class="btn btn-primary" title="Save email settings" :disabled="submitting">Save</button>
              </form>
            </div>

            <div class="tab-pane" :class="{ active: activeTab === 'keys' }" data-settings-tab-pane="keys" role="tabpanel">
              <form novalidate @submit.prevent="saveTab($event, bootstrap.routeConfig.keysSubmitUrl, payload.keys.form, 'Keys updated in FreeIPA.')">
                <div v-if="payload.keys.form.nonFieldErrors.length" class="alert alert-danger"><div v-for="errorItem in payload.keys.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div></div>

                <FormField input-id="id_fasGPGKeyId" :field="findField(payload.keys.form, 'fasGPGKeyId')" :label="fieldLabels.fasGPGKeyId">
                  <ListEditor :model-value="stringValue(findField(payload.keys.form, 'fasGPGKeyId'))" name="fasGPGKeyId" input-id="id_fasGPGKeyId" :label="fieldLabels.fasGPGKeyId" add-label="Add GPG key ID" add-title="Add another GPG key ID" placeholder="Key ID" />
                </FormField>

                <FormField input-id="id_ipasshpubkey" :field="findField(payload.keys.form, 'ipasshpubkey')" :label="fieldLabels.ipasshpubkey">
                  <ListEditor :model-value="stringValue(findField(payload.keys.form, 'ipasshpubkey'))" name="ipasshpubkey" input-id="id_ipasshpubkey" :label="fieldLabels.ipasshpubkey" add-label="Add SSH key" add-title="Add another SSH key" input-type="textarea" placeholder="Paste a key" />
                </FormField>

                <button type="submit" class="btn btn-primary" title="Save key settings" :disabled="submitting">Save</button>
              </form>
            </div>

            <div class="tab-pane" :class="{ active: activeTab === 'security' }" data-settings-tab-pane="security" role="tabpanel">
              <h5 class="mb-3">Change password</h5>
              <form :key="formVersion" novalidate @submit.prevent="submitAndReload(bootstrap.routeConfig.passwordSubmitUrl, $event, payload.security.password.form, 'Password changed.')">
                <div v-if="payload.security.password.form.nonFieldErrors.length" class="alert alert-danger"><div v-for="errorItem in payload.security.password.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div></div>
                <FormField :field="findField(payload.security.password.form, 'current_password')" :label="fieldLabels.current_password">
                  <input :id="findField(payload.security.password.form, 'current_password')?.id || 'id_current_password'" name="current_password" type="password" :class="invalidFieldClass(findField(payload.security.password.form, 'current_password'))">
                </FormField>
                <FormField v-if="payload.security.usingOtp" id="otpinput" :field="findField(payload.security.password.form, 'otp')" :label="fieldLabels.otp" help-text="Your account has OTP enabled; enter your current OTP.">
                  <input :id="findField(payload.security.password.form, 'otp')?.id || 'id_otp'" name="otp" type="text" autocomplete="one-time-code" :class="invalidFieldClass(findField(payload.security.password.form, 'otp'))">
                </FormField>
                <FormField :field="findField(payload.security.password.form, 'new_password')" :label="fieldLabels.new_password">
                  <input :id="findField(payload.security.password.form, 'new_password')?.id || 'id_new_password'" name="new_password" type="password" :class="invalidFieldClass(findField(payload.security.password.form, 'new_password'))">
                </FormField>
                <FormField :field="findField(payload.security.password.form, 'confirm_new_password')" :label="fieldLabels.confirm_new_password">
                  <input :id="findField(payload.security.password.form, 'confirm_new_password')?.id || 'id_confirm_new_password'" name="confirm_new_password" type="password" :class="invalidFieldClass(findField(payload.security.password.form, 'confirm_new_password'))">
                </FormField>
                <button type="submit" class="btn btn-primary" title="Update your password" :disabled="submitting">Change password</button>
              </form>

              <hr class="my-4">
              <h5 class="mb-3">OTP Tokens</h5>

              <VueModal
                v-if="otpEnrollment"
                id="otp-modal"
                title="Scan your new token"
                static-backdrop
                @close="otpEnrollment = null"
              >
                      <p>Your new token is ready. Click the button below to reveal the QR code and scan it.</p>
                      <div class="text-center"><button id="otp-toggle" class="btn btn-primary" type="button" title="Reveal the QR code" @click="otpQrVisible = !otpQrVisible">Reveal</button></div>
                      <div v-if="otpQrVisible" id="otp-qrcode" class="text-center mt-3">
                        <img alt="OTP QR code" class="img-fluid" :src="`data:image/png;base64,${otpEnrollment.otp_qr_png_b64}`">
                      </div>
                      <p class="mb-1 mt-4">or copy and paste the following token URL if you can't scan the QR code:</p>
                      <input id="otp-uri" class="form-control" readonly :value="otpEnrollment.otp_uri">
                      <form class="py-3" novalidate @submit.prevent="confirmOtpToken($event, payload.security.otpConfirm.form)">
                        <p class="mb-2">After enrolling the token in your application, verify it by generating your first code and entering it below:</p>
                        <FormField :field="findField(payload.security.otpConfirm.form, 'code')" :label="fieldLabels.code" help-text="Generate a code in your authenticator app and enter it here.">
                          <input :id="findField(payload.security.otpConfirm.form, 'code')?.id || 'id_confirm-code'" name="confirm-code" type="text" :class="invalidFieldClass(findField(payload.security.otpConfirm.form, 'code'))">
                        </FormField>
                        <div v-if="payload.security.otpConfirm.form.nonFieldErrors.length" class="alert alert-danger"><div v-for="errorItem in payload.security.otpConfirm.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div></div>
                        <div class="d-flex justify-content-between">
                          <button type="submit" class="btn btn-primary" title="Verify and enable this token" :disabled="submitting">Verify and Enable OTP Token</button>
                          <button type="button" class="btn btn-secondary" aria-label="Cancel" title="Close dialog without enabling" @click="otpEnrollment = null">Cancel</button>
                        </div>
                      </form>
              </VueModal>

              <VueModal
                v-if="addTokenModalOpen"
                id="add-token-modal"
                title="Add OTP Token"
                @close="addTokenModalOpen = false"
              >
                      <div v-if="payload.security.otpTokens.length === 0" class="alert alert-info">
                        <div><small>Creating your first OTP token enables two-factor authentication using OTP.</small></div>
                        <div><small><strong>Once enabled, two-factor authentication cannot be disabled.</strong></small></div>
                      </div>
                      <form novalidate @submit.prevent="addOtpToken($event, payload.security.otpAdd.form)">
                        <FormField :field="findField(payload.security.otpAdd.form, 'description')" :label="fieldLabels.description" help-text="Optional: helps you identify this token.">
                          <input :id="findField(payload.security.otpAdd.form, 'description')?.id || 'id_add-description'" name="add-description" type="text" :class="invalidFieldClass(findField(payload.security.otpAdd.form, 'description'))">
                        </FormField>
                        <FormField :field="findField(payload.security.otpAdd.form, 'password')" label="Enter your current password" help-text="Please reauthenticate so we know it is you.">
                          <input :id="findField(payload.security.otpAdd.form, 'password')?.id || 'id_add-password'" name="add-password" type="password" :class="invalidFieldClass(findField(payload.security.otpAdd.form, 'password'))">
                        </FormField>
                        <FormField v-if="payload.security.otpTokens.length" :field="findField(payload.security.otpAdd.form, 'otp')" :label="fieldLabels.otp" help-text="Enter your current OTP to authorize adding a new token.">
                          <input :id="findField(payload.security.otpAdd.form, 'otp')?.id || 'id_add-otp'" name="add-otp" type="text" :class="invalidFieldClass(findField(payload.security.otpAdd.form, 'otp'))">
                        </FormField>
                        <div v-if="payload.security.otpAdd.form.nonFieldErrors.length" class="alert alert-danger"><div v-for="errorItem in payload.security.otpAdd.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div></div>
                        <button type="submit" class="btn btn-primary" title="Generate a new OTP token" :disabled="submitting">Generate OTP Token</button>
                      </form>
              </VueModal>

              <VueModal
                v-if="otpTokenAction"
                id="otp-token-action-modal"
                :title="`${otpTokenActionLabels[otpTokenAction.kind].title} this token`"
                @close="otpTokenAction = null"
              >
                <form novalidate @submit.prevent="submitOtpTokenAction($event, payload.security.otpTokenAction.form)">
                  <input type="hidden" name="token" :value="otpTokenAction.token.uniqueId">
                  <p>Enter your current password to {{ otpTokenActionLabels[otpTokenAction.kind].title.toLowerCase() }} the token <strong>{{ otpTokenAction.token.description || otpTokenAction.token.uniqueId }}</strong>.</p>
                  <FormField :field="findField(payload.security.otpTokenAction.form, 'password')" label="Enter your current password">
                    <input :id="findField(payload.security.otpTokenAction.form, 'password')?.id || 'id_password'" name="password" type="password" autocomplete="current-password" :class="invalidFieldClass(findField(payload.security.otpTokenAction.form, 'password'))">
                  </FormField>
                  <FormField v-if="payload.security.otpTokens.length" :field="findField(payload.security.otpTokenAction.form, 'otp')" :label="fieldLabels.otp" help-text="Enter your current OTP.">
                    <input :id="findField(payload.security.otpTokenAction.form, 'otp')?.id || 'id_otp'" name="otp" type="text" autocomplete="one-time-code" :class="invalidFieldClass(findField(payload.security.otpTokenAction.form, 'otp'))">
                  </FormField>
                  <div v-if="payload.security.otpTokenAction.form.nonFieldErrors.length" class="alert alert-danger"><div v-for="errorItem in payload.security.otpTokenAction.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div></div>
                  <div class="d-flex justify-content-between">
                    <button type="submit" class="btn" :class="otpTokenAction.kind === 'delete' ? 'btn-danger' : 'btn-primary'" :title="`${otpTokenActionLabels[otpTokenAction.kind].title} this token`" :disabled="submitting">{{ otpTokenActionLabels[otpTokenAction.kind].title }}</button>
                    <button type="button" class="btn btn-secondary" title="Close dialog without changing the token" @click="otpTokenAction = null">Cancel</button>
                  </div>
                </form>
              </VueModal>

              <div class="d-flex"><button class="btn btn-primary btn-sm ms-auto" type="button" title="Add a new OTP token" @click="addTokenModalOpen = true">Add OTP Token</button></div>
              <div class="list-group list-group-flush mt-3">
                <div v-for="token in payload.security.otpTokens" :key="token.uniqueId" class="list-group-item" :class="token.disabled ? 'text-muted bg-body-tertiary' : ''">
                  <div class="row align-items-center">
                    <div class="col">
                      <div v-if="renamingTokenId !== token.uniqueId" class="fw-bold otp-description">
                        <span data-role="token-description">{{ token.description || '(no name)' }}</span>
                        <button class="btn btn-sm btn-outline-secondary ms-1" type="button" title="Rename this token" @click="showOtpRename(token)"><i class="fa fa-edit"></i></button>
                      </div>
                      <form v-else class="otp-rename-form d-flex flex-wrap align-items-center gap-2" @submit.prevent="submitAndReload(bootstrap.routeConfig.otpRenameUrl, $event, null, 'OTP token renamed.')">
                        <input type="hidden" name="token" :value="token.uniqueId">
                        <input type="text" class="form-control form-control-sm w-auto" name="description" :value="otpRenameValue(token)" @input="updateOtpRenameValue(token.uniqueId, $event)">
                        <button type="submit" class="btn btn-sm btn-primary" title="Rename this token" :disabled="submitting">Rename</button>
                        <button type="button" class="btn btn-sm btn-outline-secondary" title="Cancel renaming this token" @click="hideOtpRename">Cancel</button>
                      </form>
                      <div class="font-monospace">{{ token.uniqueId }}</div>
                    </div>
                    <div class="col-auto">
                      <template v-if="token.uniqueId !== lastEnabledTokenId">
                        <button v-if="!token.disabled" type="button" class="btn btn-sm btn-outline-secondary" title="Disable this token" @click="askOtpTokenAction('disable', token)">Disable</button>
                        <button v-else type="button" class="btn btn-sm btn-outline-secondary" title="Enable this token" @click="askOtpTokenAction('enable', token)">Enable</button>
                        <button type="button" class="btn btn-sm btn-outline-danger ms-1" title="Delete this token" @click="askOtpTokenAction('delete', token)"><i class="fa fa-trash"></i></button>
                      </template>
                      <small v-else class="text-muted">Your only active token can't be disabled or deleted.</small>
                    </div>
                  </div>
                </div>
                <div v-if="payload.security.otpTokens.length === 0" class="list-group-item text-center bg-body-tertiary fw-bold"><div>You have no OTP tokens</div><div><small>Add an OTP token to enable two-factor authentication on your account.</small></div></div>
              </div>
            </div>

            <div class="tab-pane" :class="{ active: activeTab === 'privacy' }" data-settings-tab-pane="privacy" role="tabpanel">
              <div class="settings-privacy-tab">
                <h2 class="h4">Privacy</h2>
                <p class="text-muted">Manage your profile visibility and request account deletion review.</p>
                <form class="mb-4" @submit.prevent="saveTab($event, bootstrap.routeConfig.privacySubmitUrl, payload.privacy.form, 'Privacy settings updated in FreeIPA.')">
                  <div v-if="payload.privacy.form.nonFieldErrors.length" class="alert alert-danger"><div v-for="errorItem in payload.privacy.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div></div>
                  <FormField
                    check
                    :input-id="findField(payload.privacy.form, 'fasIsPrivate')?.id || 'id_fasIsPrivate'"
                    :field="findField(payload.privacy.form, 'fasIsPrivate')"
                    :label="fieldLabels.fasIsPrivate"
                    help-text="Hide personal details, including your name and email, and hide your memberships from other signed-in users. Your profile stays visible, as do your groups."
                  >
                    <input :id="findField(payload.privacy.form, 'fasIsPrivate')?.id || 'id_fasIsPrivate'" name="fasIsPrivate" type="checkbox" value="on" :class="checkboxFieldClass(findField(payload.privacy.form, 'fasIsPrivate'))" :checked="isChecked(findField(payload.privacy.form, 'fasIsPrivate'))" :required="findField(payload.privacy.form, 'fasIsPrivate')?.required" :disabled="findField(payload.privacy.form, 'fasIsPrivate')?.disabled" v-bind="fieldAttrs(findField(payload.privacy.form, 'fasIsPrivate'))">
                  </FormField>
                  <button type="submit" class="btn btn-primary" :disabled="submitting">Save privacy settings</button>
                </form>

                <div class="card border-danger">
                  <div class="card-body">
                    <h3 class="h5">Delete my account</h3>
                    <p class="text-muted">Submitting a deletion request starts a staff-reviewed workflow. Some records may still be retained for legal, security, election, or audit reasons.</p>
                    <div v-if="payload.privacy.activeDeletionRequest" class="alert alert-info" role="alert">Your current deletion request status is <strong>{{ accountDeletionStatusLabel(payload.privacy.activeDeletionRequest.status) }}</strong>.</div>
                    <form v-if="payload.privacy.activeDeletionRequest && activeDeletionRequestCanBeCancelled()" @submit.prevent="submitAndReload(bootstrap.routeConfig.accountDeletionCancelUrl, $event, null, 'Your account deletion request has been cancelled.')">
                      <p class="text-muted">This request is still pending. You can cancel it here if you no longer want your account deleted.</p>
                      <button type="submit" class="btn btn-outline-secondary" :disabled="submitting">Cancel deletion request</button>
                    </form>
                    <p v-else-if="payload.privacy.activeDeletionRequest" class="text-muted mb-0">This request is already in progress. Contact support if you need help with the review.</p>
                    <form v-else-if="payload.privacy.accountDeletionForm" :key="formVersion" novalidate @submit.prevent="requestAccountDeletion($event, payload.privacy.accountDeletionForm)">
                      <div v-if="payload.privacy.accountDeletionForm.nonFieldErrors.length" class="alert alert-danger"><div v-for="errorItem in payload.privacy.accountDeletionForm.nonFieldErrors" :key="errorItem">{{ errorItem }}</div></div>
                      <FormField :field="accountDeletionField('reason_category')" label="Why are you requesting account deletion?">
                        <select :id="accountDeletionField('reason_category')?.id || 'id_reason_category'" name="reason_category" :class="invalidFieldClass(accountDeletionField('reason_category'), 'form-select')">
                          <option v-for="option in accountDeletionField('reason_category')?.options || []" :key="option.value" :value="option.value" :selected="isSelected(accountDeletionField('reason_category'), option.value)">{{ option.label }}</option>
                        </select>
                      </FormField>
                      <FormField :field="accountDeletionField('reason_text')" :label="fieldLabels.reason_text" help-text="Visible only to authorized operators and cleared after the retention window.">
                        <textarea :id="accountDeletionField('reason_text')?.id || 'id_reason_text'" name="reason_text" :class="invalidFieldClass(accountDeletionField('reason_text'))" rows="4">{{ stringValue(accountDeletionField('reason_text')) }}</textarea>
                      </FormField>
                      <FormField
                        check
                        :input-id="accountDeletionField('acknowledge_retained_data')?.id || 'id_acknowledge_retained_data'"
                        :field="accountDeletionField('acknowledge_retained_data')"
                        :label="fieldLabels.acknowledge_retained_data"
                      >
                        <input :id="accountDeletionField('acknowledge_retained_data')?.id || 'id_acknowledge_retained_data'" name="acknowledge_retained_data" type="checkbox" value="on" :class="checkboxFieldClass(accountDeletionField('acknowledge_retained_data'))" :checked="isChecked(accountDeletionField('acknowledge_retained_data'))" :required="accountDeletionField('acknowledge_retained_data')?.required" :disabled="accountDeletionField('acknowledge_retained_data')?.disabled" v-bind="fieldAttrs(accountDeletionField('acknowledge_retained_data'))">
                      </FormField>
                      <FormField :field="accountDeletionField('current_password')" label="Current password">
                        <input :id="accountDeletionField('current_password')?.id || 'id_current_password_delete'" name="current_password" type="password" :class="invalidFieldClass(accountDeletionField('current_password'))">
                      </FormField>
                      <button type="submit" class="btn btn-danger" :disabled="submitting">Submit deletion request</button>
                    </form>
                    <div v-if="payload.privacy.privacyWarnings.length" class="alert alert-warning mt-3" role="alert"><strong>Manual review required.</strong><ul class="mb-0 mt-2"><li v-for="warning in payload.privacy.privacyWarnings" :key="warning">{{ warning }}</li></ul></div>
                  </div>
                </div>
              </div>
            </div>

            <div v-if="hasAgreementsTab" class="tab-pane" :class="{ active: activeTab === 'agreements' }" data-settings-tab-pane="agreements" role="tabpanel">
              <template v-if="payload.agreements?.agreement">
                <h4>{{ payload.agreements.agreement.cn }}</h4>
                <div class="mb-2"><span class="badge" :class="payload.agreements.agreement.signed ? 'text-bg-success' : 'text-bg-danger'">{{ payload.agreements.agreement.signed ? 'Signed' : 'Not signed' }}</span></div>
                <div v-if="payload.agreements.agreement.groups.length" class="mb-3"><strong>Required for:</strong> <span v-for="(groupName, index) in payload.agreements.agreement.groups" :key="groupName"><a :href="groupDetailUrl(groupName)">{{ groupName }}</a><span v-if="index < payload.agreements.agreement.groups.length - 1">, </span></span></div>
                <!-- eslint-disable-next-line vue/no-v-html -- sanitised server-side by render_agreement_markdown -->
                <div class="mb-3" data-agreement-description v-html="payload.agreements.agreement.descriptionHtml"></div>
                <form novalidate @submit.prevent="signAgreement">
                  <input type="hidden" name="cn" :value="payload.agreements.agreement.cn">
                  <button v-if="!payload.agreements.agreement.signed" type="submit" class="btn btn-primary" title="Sign this agreement" :disabled="submitting">Sign</button>
                  <GuardedButton v-else type="button" class="btn btn-outline-secondary" blocked-reason="You have already signed this agreement." title="Signed">Signed</GuardedButton>
                </form>
                <div class="mt-3"><a :href="bootstrap.routeConfig.agreementsUrl">Back to agreements</a></div>
              </template>
              <template v-else>
                <h4>Agreements</h4>
                <div v-if="payload.agreements?.agreements.length" class="table-responsive">
                  <table class="table table-sm table-hover mb-0">
                    <tbody>
                      <tr v-for="agreementItem in payload.agreements?.agreements || []" :key="agreementItem.cn">
                        <td>
                          <div>
                            <div class="d-flex align-items-center"><strong>{{ agreementItem.cn }}</strong><span class="badge ms-2" :class="agreementItem.signed ? 'text-bg-success' : 'text-bg-danger'">{{ agreementItem.signed ? 'Signed' : 'Not signed' }}</span></div>
                            <div v-if="!agreementItem.signed && agreementItem.groups.length" class="text-muted small mt-1">Required for: <span v-for="(groupName, index) in agreementItem.groups" :key="groupName"><a :href="groupDetailUrl(groupName)">{{ groupName }}</a><span v-if="index < agreementItem.groups.length - 1">, </span></span></div>
                          </div>
                        </td>
                        <td class="text-end" style="white-space: nowrap;">
                          <a class="btn btn-sm btn-outline-secondary" :href="agreementDetailUrl(agreementItem.cn)" title="View agreement details">View agreement</a>
                          <form v-if="!agreementItem.signed" class="d-inline ms-1" novalidate @submit.prevent="signAgreement">
                            <input type="hidden" name="cn" :value="agreementItem.cn">
                            <button type="submit" class="btn btn-sm btn-primary" title="Sign this agreement" :disabled="submitting">Sign</button>
                          </form>
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <p v-else class="text-muted">No enabled agreements.</p>
              </template>
            </div>

            <div class="tab-pane" :class="{ active: activeTab === 'membership' }" data-settings-tab-pane="membership" role="tabpanel">
              <div class="settings-membership-tab">
                <h2 class="h4">Membership</h2>
                <p class="text-muted">Review your active memberships, recent history, and self-service exit options.</p>
                <h3 class="h5 mt-4">Active memberships</h3>
                <ul class="list-group mb-4">
                  <li v-for="membership in payload.membership.activeMemberships" :key="membership.membershipTypeCode" class="list-group-item px-3 py-3">
                    <div class="d-flex flex-column flex-md-row justify-content-between align-items-md-start">
                      <div class="mb-3 mb-md-0 pe-md-3">
                        <div class="d-flex align-items-center flex-wrap"><strong class="me-2">{{ membership.membershipTypeName }}</strong><span class="badge text-bg-success">Active</span></div>
                        <div class="small text-muted mt-1">Joined {{ formatUtcDate(membership.createdAt) }}. Current term ends {{ formatUtcDate(membership.expiresAt) }}.</div>
                      </div>
                      <button type="button" class="btn btn-outline-danger btn-sm align-self-start" :aria-expanded="openMembershipExit === membership.membershipTypeCode" @click="toggleMembershipExit(membership.membershipTypeCode)">Leave membership</button>
                    </div>
                    <div v-if="openMembershipExit === membership.membershipTypeCode" class="mt-3">
                      <div class="border border-danger rounded p-3 bg-body-tertiary">
                        <p class="small text-muted mb-3">Leave <strong>{{ membership.membershipTypeName }}</strong> when you no longer want this membership. This keeps the action compact until you need it.</p>
                        <form :key="formVersion" novalidate :data-membership-exit-form="membership.membershipTypeCode" @submit.prevent="leaveMembership($event, membership)">
                          <div v-if="membership.terminationForm.nonFieldErrors.length" class="alert alert-danger"><div v-for="errorItem in membership.terminationForm.nonFieldErrors" :key="errorItem">{{ errorItem }}</div></div>
                          <FormField :field="findField(membership.terminationForm, 'reason_category')" label="Why are you leaving this membership?">
                            <select :id="findField(membership.terminationForm, 'reason_category')?.id || `id_${membership.membershipTypeCode}_reason_category`" name="reason_category" :class="invalidFieldClass(findField(membership.terminationForm, 'reason_category'), 'form-select')">
                              <option v-for="option in findField(membership.terminationForm, 'reason_category')?.options || []" :key="option.value" :value="option.value">{{ option.label }}</option>
                            </select>
                          </FormField>
                          <FormField :field="findField(membership.terminationForm, 'reason_text')" :label="fieldLabels.reason_text" help-text="Visible only to authorized operators and cleared after the retention window.">
                            <textarea :id="findField(membership.terminationForm, 'reason_text')?.id || `id_${membership.membershipTypeCode}_reason_text`" name="reason_text" rows="4" :class="invalidFieldClass(findField(membership.terminationForm, 'reason_text'))">{{ stringValue(findField(membership.terminationForm, 'reason_text')) }}</textarea>
                          </FormField>
                          <FormField :field="findField(membership.terminationForm, 'current_password')" label="Current password">
                            <input :id="findField(membership.terminationForm, 'current_password')?.id || `id_${membership.membershipTypeCode}_current_password`" name="current_password" type="password" :class="invalidFieldClass(findField(membership.terminationForm, 'current_password'))">
                          </FormField>
                          <div class="d-flex justify-content-end"><button type="submit" class="btn btn-danger btn-sm" :disabled="submitting">Leave membership</button></div>
                        </form>
                      </div>
                    </div>
                  </li>
                  <li v-if="payload.membership.activeMemberships.length === 0" class="list-group-item text-muted">You do not have any active memberships.</li>
                </ul>
                <h3 class="h5">Recent history</h3>
                <ul class="list-group">
                  <li v-for="entry in payload.membership.history" :key="`${entry.membershipTypeName}-${entry.createdAt}-${entry.action}`" class="list-group-item d-flex justify-content-between align-items-start flex-column flex-md-row">
                    <div><strong>{{ entry.membershipTypeName }}</strong><div class="small text-muted mt-1">{{ formatUtcDateTime(entry.createdAt) }}</div></div>
                    <span class="badge text-bg-secondary mt-2 mt-md-0">{{ membershipLogActionLabel(entry.action) }}</span>
                  </li>
                  <li v-if="payload.membership.history.length === 0" class="list-group-item text-muted">No membership history is available yet.</li>
                </ul>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
