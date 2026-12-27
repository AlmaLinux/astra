<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from "vue";

import FormField from "../shared/components/FormField.vue";
import GuardedButton from "../shared/components/GuardedButton.vue";
import ListEditor from "../shared/components/ListEditor.vue";
import VueModal from "../shared/components/VueModal.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { formatUtcDate, formatUtcDateTime } from "../shared/dateFormatting";
import { applyFieldErrors, postForm } from "../shared/http";
import type { ListOptions } from "../shared/listValue";
import { membershipLogActionLabel } from "../shared/membershipPresentation";
import { fieldAttrs, fieldClass } from "../shared/serverForm";
import { fillUrlTemplate, groupDetailUrl } from "../shared/urlTemplates";
import { avatarProviderInfo } from "./avatarProviders";
import FormAlerts from "./FormAlerts.vue";
import SectionNotices from "./SectionNotices.vue";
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
import UnsavedElsewhere from "./UnsavedElsewhere.vue";
import { fieldValue, useSettingsSection, type Notice, type SectionName, type SettingsSection } from "./useSettingsSection";

const props = defineProps<{
  bootstrap: SettingsBootstrap;
  payload: SettingsPayload;
}>();

type SettingsOtpToken = SettingsPayload["security"]["otpTokens"][number];
type SettingsMembership = SettingsPayload["membership"]["activeMemberships"][number];

const chatDefaults = props.payload.profile.chatDefaults;
const profileLists: Record<string, ListOptions> = {
  fasWebsiteUrl: { splitComma: true },
  fasRssUrl: { splitComma: true },
  fasIRCNick: { chat: { kind: "nickname", defaults: chatDefaults } },
};
const keysLists: Record<string, ListOptions> = { fasGPGKeyId: {}, ipasshpubkey: {} };

// Each section owns its data, so saving one leaves unsaved edits in the others alone.
const profile = useSettingsSection("profile", props.payload, (data) => ({ profile: data.form }), profileLists);
const emails = useSettingsSection("emails", props.payload, (data) => ({ emails: data.form }));
const keys = useSettingsSection("keys", props.payload, (data) => ({ keys: data.form }), keysLists);
// Its forms hold only secrets, which stay in the inputs and never in state.
const security = useSettingsSection("security", props.payload);
const privacy = useSettingsSection("privacy", props.payload, (data) => ({ privacy: data.form, deletion: data.accountDeletionForm }));
const agreements = useSettingsSection("agreements", props.payload);
const membership = useSettingsSection("membership", props.payload, (data) =>
  Object.fromEntries(data.activeMemberships.map((entry) => [entry.membershipTypeCode, entry.terminationForm])),
);
const sections: Record<SectionName, SettingsSection> = { profile, emails, keys, security, privacy, agreements, membership };

const tabs = ref(props.payload.tabs);
const activeTab = ref(props.payload.activeTab);
const renamingTokenId = ref<string | null>(null);
const otpRenameDrafts = ref<Record<string, string>>({});
const submitting = ref(false);
const avatarModalOpen = ref(false);
// The avatar dialog shows only its own messages.
const avatarDialog = reactive<{ notices: Notice[] }>({ notices: [] });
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

function fieldsByName(form: SettingsForm | null): Record<string, SettingsField> {
  return Object.fromEntries((form?.fields ?? []).map((field) => [field.name, field]));
}

const profileFields = computed(() => fieldsByName(profile.data.form));
const emailsFields = computed(() => fieldsByName(emails.data.form));
const keysFields = computed(() => fieldsByName(keys.data.form));
const privacyFields = computed(() => fieldsByName(privacy.data.form));
const deletionFields = computed(() => fieldsByName(privacy.data.accountDeletionForm));
const exitFields = computed(() =>
  Object.fromEntries(membership.data.activeMemberships.map((entry) => [entry.membershipTypeCode, fieldsByName(entry.terminationForm)])),
);

const avatarProvider = computed(() => avatarProviderInfo(profile.data.avatarProvider));
// The server refuses to disable or delete the last enabled token, so don't offer it.
const lastEnabledTokenId = computed(() => {
  const enabled = security.data.otpTokens.filter((token) => !token.disabled);
  return enabled.length === 1 ? enabled[0].uniqueId : null;
});
const hasAgreementsTab = computed(() => tabs.value.includes("agreements") && agreements.data !== undefined);
const renameUnsaved = computed(() =>
  security.data.otpTokens.some(
    (token) => token.uniqueId === renamingTokenId.value && otpRenameDrafts.value[token.uniqueId] !== token.description,
  ),
);

function isUnsaved(tab: string): boolean {
  return sections[tab as SectionName].unsaved || (tab === "security" && renameUnsaved.value);
}

function unsavedElsewhere(section: SettingsSection): string[] {
  if (!section.justSaved) {
    return [];
  }
  return tabs.value.filter((tab) => tab !== section.name && isUnsaved(tab)).map((tab) => settingsTabLabels[tab] || tab);
}

function findField(form: SettingsForm, name: string): SettingsField | null {
  return form?.fields.find((field) => field.name === name) || null;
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

function showOtpRename(token: SettingsOtpToken): void {
  renamingTokenId.value = token.uniqueId;
  otpRenameDrafts.value[token.uniqueId] = otpRenameDrafts.value[token.uniqueId] ?? token.description;
}

function hideOtpRename(): void {
  renamingTokenId.value = null;
}

/** Messages are about the last action: they go once the person moves on. */
function clearNotices(): void {
  for (const section of Object.values(sections)) {
    section.clear();
  }
  avatarDialog.notices = [];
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
  if (tab !== activeTab.value) {
    clearNotices();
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
  const status = privacy.data.activeDeletionRequest?.status;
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
    if (profile.data.highlight === "country_code") {
      document.getElementById("id_country_code")?.focus();
    }
  });
}

/** The detail endpoint for a section, keeping the agreement and highlight the page was opened with. */
function detailUrl(tab: SectionName): string {
  const url = new URL(props.bootstrap.apiUrl, window.location.origin);
  const pageParams = new URLSearchParams(window.location.search);
  for (const key of ["agreement", "highlight"]) {
    const value = pageParams.get(key);
    if (value) {
      url.searchParams.set(key, value);
    }
  }
  url.searchParams.set("tab", tab);
  return `${url.pathname}${url.search}`;
}

// Forms can sit far from their messages (e.g. the end of the profile tab), so bring them into view.
function reveal(element: Element | null | undefined): void {
  nextTick(() => element?.scrollIntoView?.({ block: "nearest" }));
}

function revealNotices(section: SettingsSection): void {
  reveal(document.querySelector(`[data-settings-tab-pane="${section.name}"] [data-settings-notices]`));
}

/** Refetch what a successful submit changed and report it in the section that was saved. */
async function reloadWith(section: SettingsSection, list: Notice[], affected: SettingsSection[] = [section]): Promise<void> {
  const shown = [...list];
  try {
    const fresh = await fetchSettingsPayload(detailUrl(section.name));
    tabs.value = fresh.tabs;
    for (const changed of affected) {
      changed.refresh(fresh);
    }
  } catch {
    // The page stays as it is: replacing it would lose what was typed.
    shown.push({ level: "danger", text: "Unable to load settings right now." });
  }
  section.notices = shown;
  section.justSaved = true;
  revealNotices(section);
}

/**
 * POST to a settings API endpoint, from a form's submit event or an explicit body. Rejections land on
 * `form` (the server-described form being submitted) when there is one, otherwise in `report`.
 */
async function submitSettings<T>(
  url: string,
  source: Event | FormData,
  form: SettingsForm | null,
  report: SettingsSection | { notices: Notice[] },
): Promise<T | null> {
  // Before the browser's checks: a submit they refuse is still a new attempt.
  clearNotices();
  if (source instanceof Event && !validateForm(source.target as HTMLFormElement)) {
    return null;
  }
  const element = source instanceof Event ? (source.target as HTMLFormElement) : null;
  const body = source instanceof FormData ? source : new FormData(element as HTMLFormElement);
  const submitted = form?.fields.map(fieldValue) ?? [];
  submitting.value = true;
  if (form !== null) {
    // Cleared first, so a field refused again is marked again (see useFormValidation).
    form.nonFieldErrors = applyFieldErrors(form.fields, {});
  }
  const result = await postForm<T>(url, body);
  submitting.value = false;
  // Passwords and one-time codes are typed again, whatever the outcome.
  for (const secret of element?.querySelectorAll<HTMLInputElement>('input[type="password"], input[autocomplete="one-time-code"]') ?? []) {
    secret.value = "";
  }
  if (form !== null) {
    form.nonFieldErrors = applyFieldErrors(form.fields, result.errors);
  }
  if (result.ok) {
    form?.fields.forEach((field, index) => {
      field.saved = submitted[index];
    });
    return result.data;
  }
  if (form !== null) {
    if (result.error) {
      form.nonFieldErrors.push(result.error);
    }
    reveal(element?.querySelector("[data-settings-form-alerts]"));
  } else {
    report.notices = [{ level: "danger", text: result.error || Object.values(result.errors).flat().join(" ") }];
    if ("name" in report) {
      revealNotices(report);
    }
  }
  return null;
}

/** Submit, then refetch and report `successText`; returns whether the submit succeeded. */
async function submitAndReload(
  section: SettingsSection,
  url: string,
  source: Event | FormData,
  form: SettingsForm | null,
  successText: string,
  affected?: SettingsSection[],
): Promise<boolean> {
  if ((await submitSettings(url, source, form, section)) === null) {
    return false;
  }
  await reloadWith(section, [{ level: "success", text: successText }], affected);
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
    text: `Saved, but '${fieldLabels[name] || name}' can't be changed here.`,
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

async function saveTab(
  section: SettingsSection,
  event: Event,
  url: string,
  form: SettingsForm,
  successText: string,
  { affected, followReturn = false }: { affected?: SettingsSection[]; followReturn?: boolean } = {},
): Promise<void> {
  const result = await submitSettings<SettingsSaveResult>(url, event, form, section);
  if (result === null || (followReturn && result.changed && followReturnTarget())) {
    return;
  }
  await reloadWith(section, saveNotices(result, successText), affected);
}

async function signAgreement(event: Event): Promise<void> {
  const result = await submitSettings<{ already_signed: boolean }>(props.bootstrap.routeConfig.agreementSignUrl, event, null, agreements);
  if (result === null || followReturnTarget()) {
    return;
  }
  // Signing from the detail view lands back on the agreements list, as the old form redirect did.
  window.history.replaceState({}, "", props.bootstrap.routeConfig.agreementsUrl);
  await reloadWith(agreements, [
    result.already_signed
      ? { level: "info", text: "You have already signed this agreement." }
      : { level: "success", text: "Agreement signed." },
  ]);
}

function openAddTokenModal(): void {
  clearNotices();
  addTokenModalOpen.value = true;
}

async function addOtpToken(event: Event, form: SettingsForm): Promise<void> {
  const enrollment = await submitSettings<SettingsOtpEnrollment>(props.bootstrap.routeConfig.otpAddUrl, event, form, security);
  if (enrollment === null) {
    return;
  }
  addTokenModalOpen.value = false;
  otpQrVisible.value = false;
  otpEnrollment.value = enrollment;
}

async function confirmOtpToken(event: Event, form: SettingsForm): Promise<void> {
  if (await submitAndReload(security, props.bootstrap.routeConfig.otpConfirmUrl, event, form, "The token has been created.")) {
    otpEnrollment.value = null;
  }
}

function askOtpTokenAction(kind: OtpTokenActionKind, token: SettingsOtpToken): void {
  clearNotices();
  // Drop errors left by an earlier attempt.
  const form = security.data.otpTokenAction.form;
  form.nonFieldErrors = applyFieldErrors(form.fields, {});
  otpTokenAction.value = { kind, token };
}

async function submitOtpTokenAction(event: Event, form: SettingsForm): Promise<void> {
  const action = otpTokenAction.value;
  if (action === null) {
    return;
  }
  const { url, done } = otpTokenActionLabels[action.kind];
  if (await submitAndReload(security, props.bootstrap.routeConfig[url], event, form, done)) {
    otpTokenAction.value = null;
  }
}

async function renameOtpToken(event: Event, tokenId: string): Promise<void> {
  if (await submitAndReload(security, props.bootstrap.routeConfig.otpRenameUrl, event, null, "OTP token renamed.")) {
    renamingTokenId.value = null;
    delete otpRenameDrafts.value[tokenId];
  }
}

function openAvatarModal(): void {
  clearNotices();
  avatarModalOpen.value = true;
}

// Without a form to send (deleting), the body is empty.
async function changeAvatar(url: string, successText: string, source: Event | FormData = new FormData()): Promise<void> {
  if ((await submitSettings(url, source, null, avatarDialog)) === null) {
    return;
  }
  avatarModalOpen.value = false;
  await reloadWith(profile, [{ level: "success", text: successText }]);
}

async function requestAccountDeletion(event: Event, form: SettingsForm): Promise<void> {
  const result = await submitSettings<{ created: boolean }>(props.bootstrap.routeConfig.accountDeletionSubmitUrl, event, form, privacy);
  if (result === null) {
    return;
  }
  await reloadWith(privacy, [
    result.created
      ? { level: "success", text: "Your account deletion request has been submitted for review." }
      : { level: "info", text: "Your existing account deletion request is still pending review." },
  ]);
}

async function leaveMembership(event: Event, entry: SettingsMembership): Promise<void> {
  const url = terminationUrl(entry.membershipTypeCode);
  // Memberships also decide the warnings on the privacy tab.
  if (await submitAndReload(membership, url, event, entry.terminationForm, "Membership terminated.", [membership, privacy])) {
    openMembershipExit.value = null;
  }
}

onMounted(initEnhancements);
</script>

<template>
  <!-- Field validation listens here once for every settings form, modals included. -->
  <div data-settings-page @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
    <div class="settings-page">
      <h1 class="m-0 mb-3">Settings for <a :href="bootstrap.routeConfig.userProfileUrl">profile</a></h1>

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
              >{{ settingsTabLabels[tab] || tab }}<span v-if="isUnsaved(tab)" data-settings-unsaved title="Unsaved changes"><span class="d-inline-block rounded-circle bg-warning p-1 ms-2" aria-hidden="true"></span><span class="visually-hidden"> (unsaved changes)</span></span></a>
            </li>
          </ul>
        </div>

        <div class="card-body">
          <div class="tab-content">
            <div class="tab-pane" :class="{ active: activeTab === 'profile' }" data-settings-tab-pane="profile" role="tabpanel">
              <SectionNotices :notices="profile.notices" />
              <form novalidate class="m-0" @submit.prevent="saveTab(profile, $event, bootstrap.routeConfig.profileSubmitUrl, profile.data.form, 'Profile saved.', { followReturn: true })">
                <FormAlerts :form="profile.data.form" :labels="fieldLabels" />

                <div class="settings-form">
                  <div class="settings-profile-hero mb-4">
                    <div class="d-flex align-items-center">
                      <div class="settings-profile-avatar">
                        <img :src="profile.data.avatarUrl" class="img-fluid rounded-circle" style="width:96px;height:96px;object-fit:cover;" alt="Avatar">
                      </div>
                      <div class="ms-3">
                        <button type="button" class="btn btn-outline-secondary" title="Update your avatar" @click="openAvatarModal">Change avatar</button>
                        <div class="mt-1"><small class="text-muted">Upload a local avatar, or keep using your current avatar provider.</small></div>
                      </div>
                    </div>
                  </div>

                  <div class="row gx-2">
                    <FormField v-if="profileFields.givenname" class="col-md-6" :field="profileFields.givenname" :label="fieldLabels.givenname">
                      <input :id="profileFields.givenname.id" v-model="profileFields.givenname.value" name="givenname" type="text" :class="invalidFieldClass(profileFields.givenname)" v-bind="fieldAttrs(profileFields.givenname)">
                    </FormField>
                    <FormField v-if="profileFields.sn" class="col-md-6" :field="profileFields.sn" :label="fieldLabels.sn">
                      <input :id="profileFields.sn.id" v-model="profileFields.sn.value" name="sn" type="text" :class="invalidFieldClass(profileFields.sn)" v-bind="fieldAttrs(profileFields.sn)">
                    </FormField>
                  </div>

                  <FormField v-if="profileFields.fasPronoun" :field="profileFields.fasPronoun" :label="fieldLabels.fasPronoun" help-text="Comma-separated.">
                    <input :id="profileFields.fasPronoun.id" v-model="profileFields.fasPronoun.value" name="fasPronoun" type="text" :class="invalidFieldClass(profileFields.fasPronoun)" v-bind="fieldAttrs(profileFields.fasPronoun)">
                  </FormField>

                  <datalist id="pronoun-options">
                    <option value="she / her / hers"></option>
                    <option value="he / him / his"></option>
                    <option value="they / them / theirs"></option>
                  </datalist>

                  <FormField
                    v-if="profileFields.country_code"
                    id="country-code-field-wrapper"
                    :class="profile.data.highlight === 'country_code' ? 'settings-field-highlight' : ''"
                    :field="profileFields.country_code"
                    :label="fieldLabels.country_code"
                    help-text="Required for compliance checks."
                  >
                    <select :id="profileFields.country_code.id" v-model="profileFields.country_code.value" name="country_code" :class="invalidFieldClass(profileFields.country_code, 'form-select')" v-bind="fieldAttrs(profileFields.country_code)">
                      <option v-for="option in profileFields.country_code.options || []" :key="option.value || '__empty__'" :value="option.value">{{ option.label }}</option>
                    </select>
                  </FormField>

                  <FormField v-if="profileFields.fasLocale" :field="profileFields.fasLocale" :label="fieldLabels.fasLocale" help-text="Example: en-US">
                    <input :id="profileFields.fasLocale.id" v-model="profileFields.fasLocale.value" name="fasLocale" type="text" :class="invalidFieldClass(profileFields.fasLocale)" v-bind="fieldAttrs(profileFields.fasLocale)">
                    <datalist id="locale-options"><option v-for="locale in profile.data.localeOptions" :key="locale" :value="locale"></option></datalist>
                  </FormField>

                  <FormField v-if="profileFields.fasTimezone" :field="profileFields.fasTimezone" :label="fieldLabels.fasTimezone" help-text="IANA timezone like Europe/Madrid">
                    <input :id="profileFields.fasTimezone.id" v-model="profileFields.fasTimezone.value" name="fasTimezone" type="text" :class="invalidFieldClass(profileFields.fasTimezone)" v-bind="fieldAttrs(profileFields.fasTimezone)">
                    <datalist id="timezone-options"><option v-for="timezoneValue in profile.data.timezoneOptions" :key="timezoneValue" :value="timezoneValue"></option></datalist>
                  </FormField>

                  <FormField v-if="profileFields.fasWebsiteUrl" input-id="id_fasWebsiteUrl" :field="profileFields.fasWebsiteUrl" :label="fieldLabels.fasWebsiteUrl">
                    <ListEditor v-model="profileFields.fasWebsiteUrl.value" v-bind="profileLists.fasWebsiteUrl" :invalid="hasFieldErrors(profileFields.fasWebsiteUrl)" name="fasWebsiteUrl" input-id="id_fasWebsiteUrl" :label="fieldLabels.fasWebsiteUrl" add-label="Add website URL" add-title="Add another website URL" input-type="url" placeholder="https://example.com" />
                  </FormField>

                  <FormField v-if="profileFields.fasRssUrl" input-id="id_fasRssUrl" :field="profileFields.fasRssUrl" :label="fieldLabels.fasRssUrl">
                    <ListEditor v-model="profileFields.fasRssUrl.value" v-bind="profileLists.fasRssUrl" :invalid="hasFieldErrors(profileFields.fasRssUrl)" name="fasRssUrl" input-id="id_fasRssUrl" :label="fieldLabels.fasRssUrl" add-label="Add RSS URL" add-title="Add another RSS URL" input-type="url" placeholder="https://example.com/rss.xml" />
                  </FormField>

                  <small class="form-text text-muted">
                    The format is either <strong>username</strong> or <strong>username:server.name</strong> (IRC/Matrix). For Mattermost custom servers use <strong>@username:server.name:team</strong>:
                  </small>
                  <ul class="mb-2">
                    <li>For Mattermost: <strong>{{ chatDefaults.mattermostServer }}</strong> (team <strong>{{ chatDefaults.mattermostTeam }}</strong>)</li>
                    <li>For IRC: <strong>{{ chatDefaults.ircServer }}</strong></li>
                    <li>For Matrix: <strong>{{ chatDefaults.matrixServer }}</strong></li>
                  </ul>

                  <FormField v-if="profileFields.fasIRCNick" input-id="id_fasIRCNick" :field="profileFields.fasIRCNick" :label="fieldLabels.fasIRCNick">
                    <ListEditor v-model="profileFields.fasIRCNick.value" v-bind="profileLists.fasIRCNick" :invalid="hasFieldErrors(profileFields.fasIRCNick)" name="fasIRCNick" input-id="id_fasIRCNick" :label="fieldLabels.fasIRCNick" add-label="Add nickname" add-title="Add another chat nickname" />
                  </FormField>

                  <FormField v-if="profileFields.fasGitHubUsername" class="mt-3" :field="profileFields.fasGitHubUsername" :label="fieldLabels.fasGitHubUsername">
                    <div class="input-group">
                      <span class="input-group-text">@</span>
                      <input :id="profileFields.fasGitHubUsername.id" v-model="profileFields.fasGitHubUsername.value" name="fasGitHubUsername" type="text" :class="invalidFieldClass(profileFields.fasGitHubUsername)" v-bind="fieldAttrs(profileFields.fasGitHubUsername)">
                    </div>
                  </FormField>

                  <FormField v-if="profileFields.fasGitLabUsername" :field="profileFields.fasGitLabUsername" :label="fieldLabels.fasGitLabUsername">
                    <div class="input-group">
                      <span class="input-group-text">@</span>
                      <input :id="profileFields.fasGitLabUsername.id" v-model="profileFields.fasGitLabUsername.value" name="fasGitLabUsername" type="text" :class="invalidFieldClass(profileFields.fasGitLabUsername)" v-bind="fieldAttrs(profileFields.fasGitLabUsername)">
                    </div>
                  </FormField>
                </div>

                <div class="d-flex justify-content-end"><button type="submit" class="btn btn-primary" title="Save profile changes" :disabled="submitting">Save</button></div>
              </form>
              <UnsavedElsewhere :sections="unsavedElsewhere(profile)" />

              <VueModal
                v-if="avatarModalOpen"
                id="avatar-modal"
                title="Change avatar"
                dialog-style="max-width: 520px;"
                footer-class="justify-content-between"
                @close="avatarModalOpen = false"
              >
                <SectionNotices :notices="avatarDialog.notices" />
                <div class="d-flex align-items-center mb-3">
                  <div style="width: 96px; height: 96px;"><img :src="profile.data.avatarUrl" class="img-fluid rounded-circle" style="width:96px;height:96px;object-fit:cover;" alt="Avatar"></div>
                  <div class="ms-3">
                    <div><strong>Source:</strong> {{ avatarProvider.label }}</div>
                    <div v-if="avatarProvider.manageUrl && !profile.data.avatarIsPrivate" class="mt-1"><a :href="avatarProvider.manageUrl" target="_blank" rel="noopener">Change it on {{ avatarProvider.label }}</a></div>
                  </div>
                </div>
                <form id="avatar-upload-form" @submit.prevent="changeAvatar(bootstrap.routeConfig.avatarUploadUrl, 'Avatar updated.', $event)">
                  <FormField input-id="id_avatar_upload" label="Upload an image instead">
                    <input id="id_avatar_upload" name="avatar" type="file" accept="image/*" class="form-control" required>
                  </FormField>
                </form>
                <button v-if="profile.data.avatarProvider === 'local'" type="button" class="btn btn-outline-danger" title="Remove uploaded avatar" :disabled="submitting" @click="changeAvatar(bootstrap.routeConfig.avatarDeleteUrl, 'Avatar deleted.')">Delete local avatar</button>
                <template #footer>
                  <button type="button" class="btn btn-outline-secondary m-0" @click="avatarModalOpen = false">Cancel</button>
                  <button type="submit" form="avatar-upload-form" class="btn btn-primary m-0" title="Upload a new avatar" :disabled="submitting">Upload</button>
                </template>
              </VueModal>
            </div>

            <div class="tab-pane" :class="{ active: activeTab === 'emails' }" data-settings-tab-pane="emails" role="tabpanel">
              <SectionNotices :notices="emails.notices" />
              <form novalidate @submit.prevent="saveTab(emails, $event, bootstrap.routeConfig.emailsSubmitUrl, emails.data.form, 'Email addresses saved.', { affected: [emails, profile] })">
                <div v-if="emails.data.emailIsBlacklisted" class="callout callout-danger">
                  <h5>Email delivery problem</h5>
                  <p class="mb-2">Your current email address has been flagged for delivery problems - this can happen after a bounce (invalid address) or a spam complaint. Important notifications may not reach you.</p>
                  <p class="mb-0">Please update your email address to a working one below.</p>
                </div>
                <FormAlerts :form="emails.data.form" :labels="fieldLabels" />
                <FormField v-if="emailsFields.mail" :field="emailsFields.mail" :label="fieldLabels.mail">
                  <input :id="emailsFields.mail.id" v-model="emailsFields.mail.value" name="mail" type="email" :class="invalidFieldClass(emailsFields.mail)" v-bind="fieldAttrs(emailsFields.mail)">
                </FormField>
                <FormField v-if="emailsFields.fasRHBZEmail" :field="emailsFields.fasRHBZEmail" :label="fieldLabels.fasRHBZEmail">
                  <input :id="emailsFields.fasRHBZEmail.id" v-model="emailsFields.fasRHBZEmail.value" name="fasRHBZEmail" type="email" :class="invalidFieldClass(emailsFields.fasRHBZEmail)" v-bind="fieldAttrs(emailsFields.fasRHBZEmail)">
                </FormField>
                <button type="submit" class="btn btn-primary" title="Save email settings" :disabled="submitting">Save</button>
              </form>
              <UnsavedElsewhere :sections="unsavedElsewhere(emails)" />
            </div>

            <div class="tab-pane" :class="{ active: activeTab === 'keys' }" data-settings-tab-pane="keys" role="tabpanel">
              <SectionNotices :notices="keys.notices" />
              <form novalidate @submit.prevent="saveTab(keys, $event, bootstrap.routeConfig.keysSubmitUrl, keys.data.form, 'Keys saved.')">
                <FormAlerts :form="keys.data.form" :labels="fieldLabels" />

                <FormField v-if="keysFields.fasGPGKeyId" input-id="id_fasGPGKeyId" :field="keysFields.fasGPGKeyId" :label="fieldLabels.fasGPGKeyId">
                  <ListEditor v-model="keysFields.fasGPGKeyId.value" v-bind="keysLists.fasGPGKeyId" :invalid="hasFieldErrors(keysFields.fasGPGKeyId)" name="fasGPGKeyId" input-id="id_fasGPGKeyId" :label="fieldLabels.fasGPGKeyId" add-label="Add GPG key ID" add-title="Add another GPG key ID" placeholder="Key ID" />
                </FormField>

                <FormField v-if="keysFields.ipasshpubkey" input-id="id_ipasshpubkey" :field="keysFields.ipasshpubkey" :label="fieldLabels.ipasshpubkey">
                  <ListEditor v-model="keysFields.ipasshpubkey.value" v-bind="keysLists.ipasshpubkey" :invalid="hasFieldErrors(keysFields.ipasshpubkey)" name="ipasshpubkey" input-id="id_ipasshpubkey" :label="fieldLabels.ipasshpubkey" add-label="Add SSH key" add-title="Add another SSH key" input-type="textarea" placeholder="Paste a key" />
                </FormField>

                <button type="submit" class="btn btn-primary" title="Save key settings" :disabled="submitting">Save</button>
              </form>
              <UnsavedElsewhere :sections="unsavedElsewhere(keys)" />
            </div>

            <div class="tab-pane" :class="{ active: activeTab === 'security' }" data-settings-tab-pane="security" role="tabpanel">
              <SectionNotices :notices="security.notices" />
              <h5 class="mb-3">Change password</h5>
              <form novalidate @submit.prevent="submitAndReload(security, bootstrap.routeConfig.passwordSubmitUrl, $event, security.data.password.form, 'Password changed.')">
                <FormAlerts :form="security.data.password.form" :labels="fieldLabels" />
                <FormField :field="findField(security.data.password.form, 'current_password')" :label="fieldLabels.current_password">
                  <input :id="findField(security.data.password.form, 'current_password')?.id || 'id_current_password'" name="current_password" type="password" :class="invalidFieldClass(findField(security.data.password.form, 'current_password'))">
                </FormField>
                <FormField v-if="security.data.usingOtp" id="otpinput" :field="findField(security.data.password.form, 'otp')" :label="fieldLabels.otp" help-text="Your account has OTP enabled; enter your current OTP.">
                  <input :id="findField(security.data.password.form, 'otp')?.id || 'id_otp'" name="otp" type="text" autocomplete="one-time-code" :class="invalidFieldClass(findField(security.data.password.form, 'otp'))">
                </FormField>
                <FormField :field="findField(security.data.password.form, 'new_password')" :label="fieldLabels.new_password">
                  <input :id="findField(security.data.password.form, 'new_password')?.id || 'id_new_password'" name="new_password" type="password" :class="invalidFieldClass(findField(security.data.password.form, 'new_password'))">
                </FormField>
                <FormField :field="findField(security.data.password.form, 'confirm_new_password')" :label="fieldLabels.confirm_new_password">
                  <input :id="findField(security.data.password.form, 'confirm_new_password')?.id || 'id_confirm_new_password'" name="confirm_new_password" type="password" :class="invalidFieldClass(findField(security.data.password.form, 'confirm_new_password'))">
                </FormField>
                <button type="submit" class="btn btn-primary" title="Update your password" :disabled="submitting">Change password</button>
              </form>
              <UnsavedElsewhere :sections="unsavedElsewhere(security)" />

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
                      <form class="py-3" novalidate @submit.prevent="confirmOtpToken($event, security.data.otpConfirm.form)">
                        <p class="mb-2">After enrolling the token in your application, verify it by generating your first code and entering it below:</p>
                        <FormField :field="findField(security.data.otpConfirm.form, 'code')" :label="fieldLabels.code" help-text="Generate a code in your authenticator app and enter it here.">
                          <input :id="findField(security.data.otpConfirm.form, 'code')?.id || 'id_confirm-code'" name="confirm-code" type="text" autocomplete="one-time-code" :class="invalidFieldClass(findField(security.data.otpConfirm.form, 'code'))">
                        </FormField>
                        <FormAlerts :form="security.data.otpConfirm.form" />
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
                      <div v-if="security.data.otpTokens.length === 0" class="alert alert-info">
                        <div><small>Creating your first OTP token enables two-factor authentication using OTP.</small></div>
                        <div><small><strong>Once enabled, two-factor authentication cannot be disabled.</strong></small></div>
                      </div>
                      <form novalidate @submit.prevent="addOtpToken($event, security.data.otpAdd.form)">
                        <FormField :field="findField(security.data.otpAdd.form, 'description')" :label="fieldLabels.description" help-text="Optional: helps you identify this token.">
                          <input :id="findField(security.data.otpAdd.form, 'description')?.id || 'id_add-description'" name="add-description" type="text" :class="invalidFieldClass(findField(security.data.otpAdd.form, 'description'))">
                        </FormField>
                        <FormField :field="findField(security.data.otpAdd.form, 'password')" label="Enter your current password" help-text="Please reauthenticate so we know it is you.">
                          <input :id="findField(security.data.otpAdd.form, 'password')?.id || 'id_add-password'" name="add-password" type="password" :class="invalidFieldClass(findField(security.data.otpAdd.form, 'password'))">
                        </FormField>
                        <FormField v-if="security.data.otpTokens.length" :field="findField(security.data.otpAdd.form, 'otp')" :label="fieldLabels.otp" help-text="Enter your current OTP to authorize adding a new token.">
                          <input :id="findField(security.data.otpAdd.form, 'otp')?.id || 'id_add-otp'" name="add-otp" type="text" autocomplete="one-time-code" :class="invalidFieldClass(findField(security.data.otpAdd.form, 'otp'))">
                        </FormField>
                        <FormAlerts :form="security.data.otpAdd.form" />
                        <button type="submit" class="btn btn-primary" title="Generate a new OTP token" :disabled="submitting">Generate OTP Token</button>
                      </form>
              </VueModal>

              <VueModal
                v-if="otpTokenAction"
                id="otp-token-action-modal"
                :title="`${otpTokenActionLabels[otpTokenAction.kind].title} this token`"
                @close="otpTokenAction = null"
              >
                <form novalidate @submit.prevent="submitOtpTokenAction($event, security.data.otpTokenAction.form)">
                  <input type="hidden" name="token" :value="otpTokenAction.token.uniqueId">
                  <p>Enter your current password to {{ otpTokenActionLabels[otpTokenAction.kind].title.toLowerCase() }} the token <strong>{{ otpTokenAction.token.description || otpTokenAction.token.uniqueId }}</strong>.</p>
                  <FormField :field="findField(security.data.otpTokenAction.form, 'password')" label="Enter your current password">
                    <input :id="findField(security.data.otpTokenAction.form, 'password')?.id || 'id_password'" name="password" type="password" autocomplete="current-password" :class="invalidFieldClass(findField(security.data.otpTokenAction.form, 'password'))">
                  </FormField>
                  <FormField v-if="security.data.otpTokens.length" :field="findField(security.data.otpTokenAction.form, 'otp')" :label="fieldLabels.otp" help-text="Enter your current OTP.">
                    <input :id="findField(security.data.otpTokenAction.form, 'otp')?.id || 'id_otp'" name="otp" type="text" autocomplete="one-time-code" :class="invalidFieldClass(findField(security.data.otpTokenAction.form, 'otp'))">
                  </FormField>
                  <FormAlerts :form="security.data.otpTokenAction.form" />
                  <div class="d-flex justify-content-between">
                    <button type="submit" class="btn" :class="otpTokenAction.kind === 'delete' ? 'btn-danger' : 'btn-primary'" :title="`${otpTokenActionLabels[otpTokenAction.kind].title} this token`" :disabled="submitting">{{ otpTokenActionLabels[otpTokenAction.kind].title }}</button>
                    <button type="button" class="btn btn-secondary" title="Close dialog without changing the token" @click="otpTokenAction = null">Cancel</button>
                  </div>
                </form>
              </VueModal>

              <div class="d-flex"><button class="btn btn-primary btn-sm ms-auto" type="button" title="Add a new OTP token" @click="openAddTokenModal">Add OTP Token</button></div>
              <div class="list-group list-group-flush mt-3">
                <div v-for="token in security.data.otpTokens" :key="token.uniqueId" class="list-group-item" :class="token.disabled ? 'text-muted bg-body-tertiary' : ''">
                  <div class="row align-items-center">
                    <div class="col">
                      <div v-if="renamingTokenId !== token.uniqueId" class="fw-bold otp-description">
                        <span data-role="token-description">{{ token.description || '(no name)' }}</span>
                        <button class="btn btn-sm btn-outline-secondary ms-1" type="button" title="Rename this token" @click="showOtpRename(token)"><i class="fa fa-edit"></i></button>
                      </div>
                      <form v-else class="otp-rename-form d-flex flex-wrap align-items-center gap-2" @submit.prevent="renameOtpToken($event, token.uniqueId)">
                        <input type="hidden" name="token" :value="token.uniqueId">
                        <input v-model="otpRenameDrafts[token.uniqueId]" type="text" class="form-control form-control-sm w-auto" name="description">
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
                <div v-if="security.data.otpTokens.length === 0" class="list-group-item text-center bg-body-tertiary fw-bold"><div>You have no OTP tokens</div><div><small>Add an OTP token to enable two-factor authentication on your account.</small></div></div>
              </div>
            </div>

            <div class="tab-pane" :class="{ active: activeTab === 'privacy' }" data-settings-tab-pane="privacy" role="tabpanel">
              <div class="settings-privacy-tab">
                <h2 class="h4">Privacy</h2>
                <p class="text-muted">Manage your profile visibility and request account deletion review.</p>
                <SectionNotices :notices="privacy.notices" />
                <form class="mb-4" @submit.prevent="saveTab(privacy, $event, bootstrap.routeConfig.privacySubmitUrl, privacy.data.form, 'Privacy settings saved.', { affected: [privacy, profile] })">
                  <FormAlerts :form="privacy.data.form" :labels="fieldLabels" />
                  <FormField
                    v-if="privacyFields.fasIsPrivate"
                    check
                    :input-id="privacyFields.fasIsPrivate.id"
                    :field="privacyFields.fasIsPrivate"
                    :label="fieldLabels.fasIsPrivate"
                    help-text="Hide personal details, including your name and email, and hide your memberships from other signed-in users. Your profile stays visible, as do your groups."
                  >
                    <input :id="privacyFields.fasIsPrivate.id" v-model="privacyFields.fasIsPrivate.checked" name="fasIsPrivate" type="checkbox" value="on" :class="checkboxFieldClass(privacyFields.fasIsPrivate)" :required="privacyFields.fasIsPrivate.required" :disabled="privacyFields.fasIsPrivate.disabled" v-bind="fieldAttrs(privacyFields.fasIsPrivate)">
                  </FormField>
                  <button type="submit" class="btn btn-primary" :disabled="submitting">Save privacy settings</button>
                </form>
                <UnsavedElsewhere class="mb-4" :sections="unsavedElsewhere(privacy)" />

                <div class="card border-danger">
                  <div class="card-body">
                    <h3 class="h5">Delete my account</h3>
                    <p class="text-muted">Submitting a deletion request starts a staff-reviewed workflow. Some records may still be retained for legal, security, election, or audit reasons.</p>
                    <div v-if="privacy.data.activeDeletionRequest" class="alert alert-info" role="alert">Your current deletion request status is <strong>{{ accountDeletionStatusLabel(privacy.data.activeDeletionRequest.status) }}</strong>.</div>
                    <form v-if="privacy.data.activeDeletionRequest && activeDeletionRequestCanBeCancelled()" @submit.prevent="submitAndReload(privacy, bootstrap.routeConfig.accountDeletionCancelUrl, $event, null, 'Your account deletion request has been cancelled.')">
                      <p class="text-muted">This request is still pending. You can cancel it here if you no longer want your account deleted.</p>
                      <button type="submit" class="btn btn-outline-secondary" :disabled="submitting">Cancel deletion request</button>
                    </form>
                    <p v-else-if="privacy.data.activeDeletionRequest" class="text-muted mb-0">This request is already in progress. Contact support if you need help with the review.</p>
                    <form v-else-if="privacy.data.accountDeletionForm" novalidate @submit.prevent="requestAccountDeletion($event, privacy.data.accountDeletionForm)">
                      <FormAlerts :form="privacy.data.accountDeletionForm" />
                      <FormField v-if="deletionFields.reason_category" :field="deletionFields.reason_category" label="Why are you requesting account deletion?">
                        <select :id="deletionFields.reason_category.id" v-model="deletionFields.reason_category.value" name="reason_category" :class="invalidFieldClass(deletionFields.reason_category, 'form-select')">
                          <option v-for="option in deletionFields.reason_category.options || []" :key="option.value" :value="option.value">{{ option.label }}</option>
                        </select>
                      </FormField>
                      <FormField v-if="deletionFields.reason_text" :field="deletionFields.reason_text" :label="fieldLabels.reason_text" help-text="Visible only to authorized operators and cleared after the retention window.">
                        <textarea :id="deletionFields.reason_text.id" v-model="deletionFields.reason_text.value" name="reason_text" :class="invalidFieldClass(deletionFields.reason_text)" rows="4"></textarea>
                      </FormField>
                      <FormField
                        v-if="deletionFields.acknowledge_retained_data"
                        check
                        :input-id="deletionFields.acknowledge_retained_data.id"
                        :field="deletionFields.acknowledge_retained_data"
                        :label="fieldLabels.acknowledge_retained_data"
                      >
                        <input :id="deletionFields.acknowledge_retained_data.id" v-model="deletionFields.acknowledge_retained_data.checked" name="acknowledge_retained_data" type="checkbox" value="on" :class="checkboxFieldClass(deletionFields.acknowledge_retained_data)" :required="deletionFields.acknowledge_retained_data.required" :disabled="deletionFields.acknowledge_retained_data.disabled" v-bind="fieldAttrs(deletionFields.acknowledge_retained_data)">
                      </FormField>
                      <FormField :field="deletionFields.current_password" label="Current password">
                        <input :id="deletionFields.current_password?.id || 'id_current_password_delete'" name="current_password" type="password" :class="invalidFieldClass(deletionFields.current_password)">
                      </FormField>
                      <button type="submit" class="btn btn-danger" :disabled="submitting">Submit deletion request</button>
                    </form>
                    <div v-if="privacy.data.privacyWarnings.length" class="alert alert-warning mt-3" role="alert"><strong>Manual review required.</strong><ul class="mb-0 mt-2"><li v-for="warning in privacy.data.privacyWarnings" :key="warning">{{ warning }}</li></ul></div>
                  </div>
                </div>
              </div>
            </div>

            <div v-if="hasAgreementsTab" class="tab-pane" :class="{ active: activeTab === 'agreements' }" data-settings-tab-pane="agreements" role="tabpanel">
              <SectionNotices :notices="agreements.notices" />
              <template v-if="agreements.data?.agreement">
                <h4>{{ agreements.data.agreement.cn }}</h4>
                <div class="mb-2"><span class="badge" :class="agreements.data.agreement.signed ? 'text-bg-success' : 'text-bg-danger'">{{ agreements.data.agreement.signed ? 'Signed' : 'Not signed' }}</span></div>
                <div v-if="agreements.data.agreement.groups.length" class="mb-3"><strong>Required for:</strong> <span v-for="(groupName, index) in agreements.data.agreement.groups" :key="groupName"><a :href="groupDetailUrl(groupName)">{{ groupName }}</a><span v-if="index < agreements.data.agreement.groups.length - 1">, </span></span></div>
                <!-- eslint-disable-next-line vue/no-v-html -- sanitised server-side by render_agreement_markdown -->
                <div class="mb-3" data-agreement-description v-html="agreements.data.agreement.descriptionHtml"></div>
                <form novalidate @submit.prevent="signAgreement">
                  <input type="hidden" name="cn" :value="agreements.data.agreement.cn">
                  <button v-if="!agreements.data.agreement.signed" type="submit" class="btn btn-primary" title="Sign this agreement" :disabled="submitting">Sign</button>
                  <GuardedButton v-else type="button" class="btn btn-outline-secondary" blocked-reason="You have already signed this agreement." title="Signed">Signed</GuardedButton>
                </form>
                <div class="mt-3"><a :href="bootstrap.routeConfig.agreementsUrl">Back to agreements</a></div>
              </template>
              <template v-else>
                <h4>Agreements</h4>
                <div v-if="agreements.data?.agreements.length" class="table-responsive">
                  <table class="table table-sm table-hover mb-0">
                    <tbody>
                      <tr v-for="agreementItem in agreements.data?.agreements || []" :key="agreementItem.cn">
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
              <UnsavedElsewhere :sections="unsavedElsewhere(agreements)" />
            </div>

            <div class="tab-pane" :class="{ active: activeTab === 'membership' }" data-settings-tab-pane="membership" role="tabpanel">
              <div class="settings-membership-tab">
                <h2 class="h4">Membership</h2>
                <p class="text-muted">Review your active memberships, recent history, and self-service exit options.</p>
                <SectionNotices :notices="membership.notices" />
                <h3 class="h5 mt-4">Active memberships</h3>
                <ul class="list-group mb-4">
                  <li v-for="entry in membership.data.activeMemberships" :key="entry.membershipTypeCode" class="list-group-item px-3 py-3">
                    <div class="d-flex flex-column flex-md-row justify-content-between align-items-md-start">
                      <div class="mb-3 mb-md-0 pe-md-3">
                        <div class="d-flex align-items-center flex-wrap"><strong class="me-2">{{ entry.membershipTypeName }}</strong><span class="badge text-bg-success">Active</span></div>
                        <div class="small text-muted mt-1">Joined {{ formatUtcDate(entry.createdAt) }}. Current term ends {{ formatUtcDate(entry.expiresAt) }}.</div>
                      </div>
                      <button type="button" class="btn btn-outline-danger btn-sm align-self-start" :aria-expanded="openMembershipExit === entry.membershipTypeCode" @click="toggleMembershipExit(entry.membershipTypeCode)">Leave membership</button>
                    </div>
                    <div v-if="openMembershipExit === entry.membershipTypeCode" class="mt-3">
                      <div class="border border-danger rounded p-3 bg-body-tertiary">
                        <p class="small text-muted mb-3">Leave <strong>{{ entry.membershipTypeName }}</strong> when you no longer want this membership. This keeps the action compact until you need it.</p>
                        <form novalidate :data-membership-exit-form="entry.membershipTypeCode" @submit.prevent="leaveMembership($event, entry)">
                          <FormAlerts :form="entry.terminationForm" />
                          <FormField v-if="exitFields[entry.membershipTypeCode].reason_category" :field="exitFields[entry.membershipTypeCode].reason_category" label="Why are you leaving this membership?">
                            <select :id="exitFields[entry.membershipTypeCode].reason_category.id" v-model="exitFields[entry.membershipTypeCode].reason_category.value" name="reason_category" :class="invalidFieldClass(exitFields[entry.membershipTypeCode].reason_category, 'form-select')">
                              <option v-for="option in exitFields[entry.membershipTypeCode].reason_category.options || []" :key="option.value" :value="option.value">{{ option.label }}</option>
                            </select>
                          </FormField>
                          <FormField v-if="exitFields[entry.membershipTypeCode].reason_text" :field="exitFields[entry.membershipTypeCode].reason_text" :label="fieldLabels.reason_text" help-text="Visible only to authorized operators and cleared after the retention window.">
                            <textarea :id="exitFields[entry.membershipTypeCode].reason_text.id" v-model="exitFields[entry.membershipTypeCode].reason_text.value" name="reason_text" rows="4" :class="invalidFieldClass(exitFields[entry.membershipTypeCode].reason_text)"></textarea>
                          </FormField>
                          <FormField :field="exitFields[entry.membershipTypeCode].current_password" label="Current password">
                            <input :id="exitFields[entry.membershipTypeCode].current_password?.id || `id_${entry.membershipTypeCode}_current_password`" name="current_password" type="password" :class="invalidFieldClass(exitFields[entry.membershipTypeCode].current_password)">
                          </FormField>
                          <div class="d-flex justify-content-end"><button type="submit" class="btn btn-danger btn-sm" :disabled="submitting">Leave membership</button></div>
                        </form>
                      </div>
                    </div>
                  </li>
                  <li v-if="membership.data.activeMemberships.length === 0" class="list-group-item text-muted">You do not have any active memberships.</li>
                </ul>
                <h3 class="h5">Recent history</h3>
                <ul class="list-group">
                  <li v-for="entry in membership.data.history" :key="`${entry.membershipTypeName}-${entry.createdAt}-${entry.action}`" class="list-group-item d-flex justify-content-between align-items-start flex-column flex-md-row">
                    <div><strong>{{ entry.membershipTypeName }}</strong><div class="small text-muted mt-1">{{ formatUtcDateTime(entry.createdAt) }}</div></div>
                    <span class="badge text-bg-secondary mt-2 mt-md-0">{{ membershipLogActionLabel(entry.action) }}</span>
                  </li>
                  <li v-if="membership.data.history.length === 0" class="list-group-item text-muted">No membership history is available yet.</li>
                </ul>
                <UnsavedElsewhere :sections="unsavedElsewhere(membership)" />
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
