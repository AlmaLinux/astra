<script setup lang="ts">
import { computed, ref } from "vue";

import FormField from "../shared/components/FormField.vue";
import { fieldAttrs } from "../shared/serverForm";
import { checkboxFieldClass, fieldsByName } from "./fields";
import FormAlerts from "./FormAlerts.vue";
import ReasonDialog from "./ReasonDialog.vue";
import SectionNotices from "./SectionNotices.vue";
import SettingsCard from "./SettingsCard.vue";
import type { SettingsForm } from "./types";
import UnsavedElsewhere from "./UnsavedElsewhere.vue";
import { useSettingsPage } from "./useSettingsPage";

const page = useSettingsPage();
const { bootstrap, submitting } = page;
const privacy = page.section("privacy", (data) => ({ privacy: data.form, deletion: data.accountDeletionForm }));

const fieldLabels: Record<string, string> = {
  fasIsPrivate: "Hide profile details",
  acknowledge_retained_data: "I understand that some records may be retained for legal, security, or audit reasons.",
};

const accountDeletionStatusLabels: Record<string, string> = {
  pending_review: "Pending review",
  pending_privilege_check: "Pending privilege check",
  approved: "Approved",
  rejected: "Rejected",
  cancelled: "Cancelled",
  completed: "Completed",
};

const deletionDialogOpen = ref(false);
const privacyFields = computed(() => fieldsByName(privacy.data.form));
const deletionFields = computed(() => fieldsByName(privacy.data.accountDeletionForm));

function accountDeletionStatusLabel(status: string): string {
  return accountDeletionStatusLabels[status] || status;
}

function activeDeletionRequestCanBeCancelled(): boolean {
  const status = privacy.data.activeDeletionRequest?.status;
  return status === "pending_review" || status === "pending_privilege_check";
}

function openDeletionDialog(form: SettingsForm): void {
  page.prepareDialog(form);
  deletionDialogOpen.value = true;
}

async function requestAccountDeletion(event: Event, form: SettingsForm): Promise<void> {
  const result = await page.submitSettings<{ created: boolean }>(bootstrap.routeConfig.accountDeletionSubmitUrl, event, form, privacy);
  if (result === null) {
    return;
  }
  // Closed before the refetch, so it can't be submitted a second time meanwhile.
  deletionDialogOpen.value = false;
  await page.reloadWith(privacy, [
    result.created
      ? { level: "success", text: "Your account deletion request has been submitted for review." }
      : { level: "info", text: "Your existing account deletion request is still pending review." },
  ]);
}
</script>

<template>
  <div class="tab-pane" :class="{ active: page.activeTab.value === 'privacy' }" data-settings-tab-pane="privacy">
    <form class="m-0" @submit.prevent="page.saveTab(privacy, $event, bootstrap.routeConfig.privacySubmitUrl, privacy.data.form, fieldLabels, 'Privacy settings saved.', { affected: ['privacy', 'profile'] })">
      <SettingsCard title="Profile visibility">
        <SectionNotices :notices="privacy.notices" />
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
        <template #footer>
          <button type="submit" class="btn btn-primary" :disabled="submitting">Save privacy settings</button>
        </template>
      </SettingsCard>
    </form>
    <UnsavedElsewhere class="mb-3" :sections="page.unsavedElsewhere(privacy)" />

    <div class="card border-danger">
      <div class="card-body d-flex flex-column flex-sm-row justify-content-between align-items-start align-items-sm-center gap-3">
        <div>
          <h2 class="card-title float-none h6 fw-bold mb-1">Delete my account</h2>
          <div class="text-muted">Staff review every request. Some records are kept for legal, security, election or audit reasons.</div>
          <template v-if="privacy.data.activeDeletionRequest">
            <div class="alert alert-info mt-3 mb-2" role="alert">Your current deletion request status is <strong>{{ accountDeletionStatusLabel(privacy.data.activeDeletionRequest.status) }}</strong>.</div>
            <div class="text-muted">{{ activeDeletionRequestCanBeCancelled() ? 'This request is still pending. You can cancel it here if you no longer want your account deleted.' : 'This request is already in progress. Contact support if you need help with the review.' }}</div>
          </template>
        </div>
        <form v-if="privacy.data.activeDeletionRequest && activeDeletionRequestCanBeCancelled()" class="flex-shrink-0" @submit.prevent="page.submitAndReload(privacy, bootstrap.routeConfig.accountDeletionCancelUrl, $event, null, 'Your account deletion request has been cancelled.')">
          <button type="submit" class="btn btn-outline-secondary" :disabled="submitting">Cancel deletion request</button>
        </form>
        <button v-else-if="!privacy.data.activeDeletionRequest && privacy.data.accountDeletionForm" type="button" class="btn btn-outline-danger flex-shrink-0" @click="openDeletionDialog(privacy.data.accountDeletionForm)">Request deletion...</button>
      </div>
    </div>

    <ReasonDialog
      v-if="deletionDialogOpen && privacy.data.accountDeletionForm"
      id="delete-account-modal"
      title="Delete my account"
      :form="privacy.data.accountDeletionForm"
      reason-label="Why are you requesting account deletion?"
      text-label="Optional details"
      :text-help="`Only Astra administrators can read this. We delete it ${privacy.data.reasonRetentionDays} days after the request is closed.`"
      dismiss-label="Cancel"
      submit-label="Submit deletion request"
      :busy="submitting"
      @close="deletionDialogOpen = false"
      @submit="requestAccountDeletion($event, privacy.data.accountDeletionForm)"
    >
      <template #acknowledgement>
        <FormField
          v-if="deletionFields.acknowledge_retained_data"
          check
          :input-id="deletionFields.acknowledge_retained_data.id"
          :field="deletionFields.acknowledge_retained_data"
          :label="fieldLabels.acknowledge_retained_data"
        >
          <input :id="deletionFields.acknowledge_retained_data.id" v-model="deletionFields.acknowledge_retained_data.checked" name="acknowledge_retained_data" type="checkbox" value="on" :class="checkboxFieldClass(deletionFields.acknowledge_retained_data)" :required="deletionFields.acknowledge_retained_data.required" :disabled="deletionFields.acknowledge_retained_data.disabled" v-bind="fieldAttrs(deletionFields.acknowledge_retained_data)">
        </FormField>
      </template>
      <template #outro>
        <div v-if="privacy.data.privacyWarnings.length" class="alert alert-warning mb-0" role="alert"><strong>Manual review required.</strong><ul class="mb-0 mt-2"><li v-for="warning in privacy.data.privacyWarnings" :key="warning">{{ warning }}</li></ul></div>
      </template>
    </ReasonDialog>
  </div>
</template>
