<script setup lang="ts">
import { computed, ref } from "vue";

import FormField from "../shared/components/FormField.vue";
import VueModal from "../shared/components/VueModal.vue";
import { findField, invalidFieldClass } from "./fields";
import FormAlerts from "./FormAlerts.vue";
import OtpEnrollmentDialog from "./OtpEnrollmentDialog.vue";
import SectionNotices from "./SectionNotices.vue";
import SettingsCard from "./SettingsCard.vue";
import TwoFactorWarning from "./TwoFactorWarning.vue";
import type { SettingsForm, SettingsOtpEnrollment, SettingsPayload } from "./types";
import UnsavedElsewhere from "./UnsavedElsewhere.vue";
import { useSettingsPage } from "./useSettingsPage";

type SettingsOtpToken = SettingsPayload["security"]["otpTokens"][number];
type OtpTokenActionKind = "enable" | "disable" | "delete";

const page = useSettingsPage();
const { bootstrap, submitting } = page;

const renamingTokenId = ref<string | null>(null);
const otpRenameDrafts = ref<Record<string, string>>({});
// Its forms hold only secrets, which stay in the inputs and never in state; a rename draft is the
// one edit that can be left behind.
const security = page.section("security", undefined, undefined, hasRenameDraft);

function hasRenameDraft(): boolean {
  return security.data.otpTokens.some(
    (token) => token.uniqueId === renamingTokenId.value && otpRenameDrafts.value[token.uniqueId] !== token.description,
  );
}

const fieldLabels: Record<string, string> = {
  current_password: "Current password",
  otp: "OTP code",
  new_password: "New password",
  confirm_new_password: "Confirm new password",
  description: "Token name",
};

// The section has two cards; an outcome shows in the one whose action it was.
const noticeCard = ref<"password" | "tokens">("password");
const addTokenModalOpen = ref(false);
const otpEnrollment = ref<SettingsOtpEnrollment | null>(null);
// FreeIPA asks for a code only while a token is enabled, so a first enabled token is the one-way step.
const turnsOnTwoFactor = computed(() => security.data.otpTokens.every((token) => token.disabled));
// Token actions that ask for the password again, and what to say about them.
const otpTokenActionLabels: Record<OtpTokenActionKind, { title: string; url: "otpEnableUrl" | "otpDisableUrl" | "otpDeleteUrl"; done: string }> = {
  enable: { title: "Enable", url: "otpEnableUrl", done: "OTP token enabled." },
  disable: { title: "Disable", url: "otpDisableUrl", done: "OTP token disabled." },
  delete: { title: "Delete", url: "otpDeleteUrl", done: "OTP token deleted." },
};
const otpTokenAction = ref<{ kind: OtpTokenActionKind; token: SettingsOtpToken } | null>(null);
// Turning two-factor back on takes a code from this token, to show its owner still has it.
const enableTurnsOnTwoFactor = computed(() => otpTokenAction.value?.kind === "enable" && turnsOnTwoFactor.value);
const otpTokenActionSubmit = computed(() => {
  const title = otpTokenAction.value ? otpTokenActionLabels[otpTokenAction.value.kind].title : "";
  return enableTurnsOnTwoFactor.value
    ? { text: "Turn on two-factor", title: "Turn on two-factor" }
    : { text: title, title: `${title} this token` };
});

// The server refuses to disable or delete the last enabled token, so don't offer it.
const lastEnabledTokenId = computed(() => {
  const enabled = security.data.otpTokens.filter((token) => !token.disabled);
  return enabled.length === 1 ? enabled[0].uniqueId : null;
});

// The length is FreeIPA's, as the server put it on the field; the other rules are Django's validators.
const newPasswordRules = computed(() => {
  const minLength = findField(security.data.password.form, "new_password")?.attrs.minlength;
  return `${minLength ? `At least ${minLength} characters. ` : ""}Not only numbers, not a common password.`;
});

function showOtpRename(token: SettingsOtpToken): void {
  renamingTokenId.value = token.uniqueId;
  otpRenameDrafts.value[token.uniqueId] = otpRenameDrafts.value[token.uniqueId] ?? token.description;
}

function hideOtpRename(): void {
  renamingTokenId.value = null;
}

function openAddTokenModal(): void {
  page.prepareDialog(security.data.otpAdd.form);
  addTokenModalOpen.value = true;
}

async function addOtpToken(event: Event, form: SettingsForm): Promise<void> {
  const enrollment = await page.submitSettings<SettingsOtpEnrollment>(bootstrap.routeConfig.otpAddUrl, event, form, security);
  if (enrollment === null) {
    return;
  }
  addTokenModalOpen.value = false;
  page.prepareDialog(security.data.otpConfirm.form);
  otpEnrollment.value = enrollment;
}

async function changePassword(event: Event): Promise<void> {
  noticeCard.value = "password";
  await page.submitAndReload(security, bootstrap.routeConfig.passwordSubmitUrl, event, security.data.password.form, "Password changed.");
}

async function confirmOtpToken(event: Event, form: SettingsForm): Promise<void> {
  noticeCard.value = "tokens";
  if (await page.submitAndReload(security, bootstrap.routeConfig.otpConfirmUrl, event, form, "The token has been created.")) {
    otpEnrollment.value = null;
  }
}

function askOtpTokenAction(kind: OtpTokenActionKind, token: SettingsOtpToken): void {
  page.prepareDialog(security.data.otpTokenAction.form);
  otpTokenAction.value = { kind, token };
}

async function submitOtpTokenAction(event: Event, form: SettingsForm): Promise<void> {
  const action = otpTokenAction.value;
  if (action === null) {
    return;
  }
  const { url, done } = otpTokenActionLabels[action.kind];
  noticeCard.value = "tokens";
  if (await page.submitAndReload(security, bootstrap.routeConfig[url], event, form, done)) {
    otpTokenAction.value = null;
  } else if (action.kind === "enable" && form.nonFieldErrors.length) {
    // The token may have changed all the same: show the list as it is now, with the error.
    otpTokenAction.value = null;
    await page.reloadWith(security, [{ level: "danger", text: form.nonFieldErrors.join(" ") }]);
  }
}

async function renameOtpToken(event: Event, tokenId: string): Promise<void> {
  noticeCard.value = "tokens";
  if (await page.submitAndReload(security, bootstrap.routeConfig.otpRenameUrl, event, null, "OTP token renamed.")) {
    renamingTokenId.value = null;
    delete otpRenameDrafts.value[tokenId];
  }
}
</script>

<template>
  <div class="tab-pane" :class="{ active: page.activeTab.value === 'security' }" data-settings-tab-pane="security">
    <form novalidate class="m-0" @submit.prevent="changePassword">
      <SettingsCard title="Change password">
        <SectionNotices v-if="noticeCard === 'password'" :notices="security.notices" />
        <FormAlerts :form="security.data.password.form" :labels="fieldLabels" />
        <FormField :field="findField(security.data.password.form, 'current_password')" :label="fieldLabels.current_password">
          <input :id="findField(security.data.password.form, 'current_password')?.id || 'id_current_password'" name="current_password" type="password" :class="invalidFieldClass(findField(security.data.password.form, 'current_password'))">
        </FormField>
        <FormField v-if="security.data.usingOtp" id="otpinput" :field="findField(security.data.password.form, 'otp')" :label="fieldLabels.otp" help-text="Your account has OTP enabled; enter your current OTP.">
          <input :id="findField(security.data.password.form, 'otp')?.id || 'id_otp'" name="otp" type="text" autocomplete="one-time-code" :class="invalidFieldClass(findField(security.data.password.form, 'otp'))">
        </FormField>
        <div class="row gx-3">
          <FormField class="col-md-6" :field="findField(security.data.password.form, 'new_password')" :label="fieldLabels.new_password" :help-text="newPasswordRules">
            <input :id="findField(security.data.password.form, 'new_password')?.id || 'id_new_password'" name="new_password" type="password" :class="invalidFieldClass(findField(security.data.password.form, 'new_password'))">
          </FormField>
          <FormField class="col-md-6" :field="findField(security.data.password.form, 'confirm_new_password')" :label="fieldLabels.confirm_new_password">
            <input :id="findField(security.data.password.form, 'confirm_new_password')?.id || 'id_confirm_new_password'" name="confirm_new_password" type="password" :class="invalidFieldClass(findField(security.data.password.form, 'confirm_new_password'))">
          </FormField>
        </div>
        <template #footer>
          <button type="submit" class="btn btn-primary" title="Update your password" :disabled="submitting">Change password</button>
        </template>
      </SettingsCard>
    </form>

    <OtpEnrollmentDialog
      v-if="otpEnrollment"
      :enrollment="otpEnrollment"
      :form="security.data.otpConfirm.form"
      :turns-on-two-factor="turnsOnTwoFactor"
      :submitting="submitting"
      @close="otpEnrollment = null"
      @confirm="confirmOtpToken($event, security.data.otpConfirm.form)"
    />

    <VueModal
      v-if="addTokenModalOpen"
      id="add-token-modal"
      title="Add an authenticator"
      @close="addTokenModalOpen = false"
    >
      <TwoFactorWarning v-if="turnsOnTwoFactor" />
      <form novalidate @submit.prevent="addOtpToken($event, security.data.otpAdd.form)">
        <FormField :field="findField(security.data.otpAdd.form, 'description')" :label="fieldLabels.description" help-text="Optional: helps you identify this token.">
          <input :id="findField(security.data.otpAdd.form, 'description')?.id || 'id_add-description'" name="add-description" type="text" :maxlength="findField(security.data.otpAdd.form, 'description')?.attrs.maxlength" :class="invalidFieldClass(findField(security.data.otpAdd.form, 'description'))">
        </FormField>
        <FormField :field="findField(security.data.otpAdd.form, 'password')" label="Enter your current password" help-text="Please reauthenticate so we know it is you.">
          <input :id="findField(security.data.otpAdd.form, 'password')?.id || 'id_add-password'" name="add-password" type="password" :class="invalidFieldClass(findField(security.data.otpAdd.form, 'password'))">
        </FormField>
        <FormField v-if="security.data.otpTokens.length" :field="findField(security.data.otpAdd.form, 'otp')" :label="fieldLabels.otp" help-text="Enter your current OTP to authorize adding a new token.">
          <input :id="findField(security.data.otpAdd.form, 'otp')?.id || 'id_add-otp'" name="add-otp" type="text" autocomplete="one-time-code" :class="invalidFieldClass(findField(security.data.otpAdd.form, 'otp'))">
        </FormField>
        <FormAlerts :form="security.data.otpAdd.form" />
        <button type="submit" class="btn btn-primary" title="Generate a new OTP token" :disabled="submitting">Generate OTP token</button>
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
        <TwoFactorWarning v-if="enableTurnsOnTwoFactor" />
        <p>Enter your current password to {{ otpTokenActionLabels[otpTokenAction.kind].title.toLowerCase() }} the token <strong>{{ otpTokenAction.token.description || otpTokenAction.token.uniqueId }}</strong>.</p>
        <FormField :field="findField(security.data.otpTokenAction.form, 'password')" label="Enter your current password">
          <input :id="findField(security.data.otpTokenAction.form, 'password')?.id || 'id_token_action_password'" name="password" type="password" autocomplete="current-password" :class="invalidFieldClass(findField(security.data.otpTokenAction.form, 'password'))">
        </FormField>
        <FormField v-if="enableTurnsOnTwoFactor" :field="findField(security.data.otpTokenAction.form, 'otp')" label="Enter the 6-digit code this authenticator shows" :required="true">
          <input :id="findField(security.data.otpTokenAction.form, 'otp')?.id || 'id_token_action_otp'" name="otp" type="text" inputmode="numeric" autocomplete="one-time-code" :class="invalidFieldClass(findField(security.data.otpTokenAction.form, 'otp'))">
        </FormField>
        <FormField v-else-if="security.data.otpTokens.length" :field="findField(security.data.otpTokenAction.form, 'otp')" :label="fieldLabels.otp" help-text="Enter your current OTP.">
          <input :id="findField(security.data.otpTokenAction.form, 'otp')?.id || 'id_token_action_otp'" name="otp" type="text" autocomplete="one-time-code" :class="invalidFieldClass(findField(security.data.otpTokenAction.form, 'otp'))">
        </FormField>
        <FormAlerts :form="security.data.otpTokenAction.form" />
        <div class="d-flex justify-content-between">
          <button type="button" class="btn btn-secondary" title="Close dialog without changing the token" @click="otpTokenAction = null">Cancel</button>
          <button type="submit" class="btn" :class="otpTokenAction.kind === 'delete' ? 'btn-danger' : 'btn-primary'" :title="otpTokenActionSubmit.title" :disabled="submitting">{{ otpTokenActionSubmit.text }}</button>
        </div>
      </form>
    </VueModal>

    <SettingsCard title="OTP tokens">
      <template #flush>
        <div v-if="noticeCard === 'tokens' && security.notices.length" class="card-body pb-0">
          <SectionNotices :notices="security.notices" />
        </div>
        <div class="list-group list-group-flush">
          <div v-for="token in security.data.otpTokens" :key="token.uniqueId" class="list-group-item" :class="token.disabled ? 'text-muted bg-body-tertiary' : ''">
            <div class="row align-items-center">
              <div class="col">
                <div v-if="renamingTokenId !== token.uniqueId" class="fw-bold otp-description">
                  <span data-role="token-description">{{ token.description || '(no name)' }}</span>
                  <button class="btn btn-sm btn-outline-secondary ms-1" type="button" title="Rename this token" :aria-label="`Rename token ${token.description || token.uniqueId}`" @click="showOtpRename(token)"><i class="fa fa-edit" aria-hidden="true"></i></button>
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
                  <button v-if="!token.disabled" type="button" class="btn btn-sm btn-outline-secondary" title="Disable this token" :aria-label="`Disable token ${token.description || token.uniqueId}`" @click="askOtpTokenAction('disable', token)">Disable</button>
                  <button v-else type="button" class="btn btn-sm btn-outline-secondary" title="Enable this token" :aria-label="`Enable token ${token.description || token.uniqueId}`" @click="askOtpTokenAction('enable', token)">Enable</button>
                  <button type="button" class="btn btn-sm btn-outline-danger ms-1" title="Delete this token" :aria-label="`Delete token ${token.description || token.uniqueId}`" @click="askOtpTokenAction('delete', token)"><i class="fa fa-trash" aria-hidden="true"></i></button>
                </template>
                <small v-else class="text-muted">Your only active token can't be disabled or deleted.</small>
              </div>
            </div>
          </div>
          <div v-if="security.data.otpTokens.length === 0" class="list-group-item text-center bg-body-tertiary fw-bold"><div>You have no OTP tokens</div><div><small>Add an OTP token to enable two-factor authentication on your account.</small></div></div>
        </div>
      </template>
      <template #footer>
        <button class="btn btn-primary" type="button" title="Add a new OTP token" @click="openAddTokenModal">Add OTP token</button>
      </template>
    </SettingsCard>
    <UnsavedElsewhere :sections="page.unsavedElsewhere(security)" />
  </div>
</template>
