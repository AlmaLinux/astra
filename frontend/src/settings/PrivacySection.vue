<script setup lang="ts">
import { computed } from "vue";

import FormField from "../shared/components/FormField.vue";
import { fieldAttrs } from "../shared/serverForm";
import { checkboxFieldClass, fieldsByName, invalidFieldClass } from "./fields";
import FormAlerts from "./FormAlerts.vue";
import SectionNotices from "./SectionNotices.vue";
import type { SettingsForm } from "./types";
import UnsavedElsewhere from "./UnsavedElsewhere.vue";
import { useSettingsPage } from "./useSettingsPage";

const page = useSettingsPage();
const { bootstrap, submitting } = page;
const privacy = page.section("privacy", (data) => ({ privacy: data.form, deletion: data.accountDeletionForm }));

const fieldLabels: Record<string, string> = {
  fasIsPrivate: "Hide profile details",
  reason_text: "Optional details",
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

const privacyFields = computed(() => fieldsByName(privacy.data.form));
const deletionFields = computed(() => fieldsByName(privacy.data.accountDeletionForm));

function accountDeletionStatusLabel(status: string): string {
  return accountDeletionStatusLabels[status] || status;
}

function activeDeletionRequestCanBeCancelled(): boolean {
  const status = privacy.data.activeDeletionRequest?.status;
  return status === "pending_review" || status === "pending_privilege_check";
}

async function requestAccountDeletion(event: Event, form: SettingsForm): Promise<void> {
  const result = await page.submitSettings<{ created: boolean }>(bootstrap.routeConfig.accountDeletionSubmitUrl, event, form, privacy);
  if (result === null) {
    return;
  }
  await page.reloadWith(privacy, [
    result.created
      ? { level: "success", text: "Your account deletion request has been submitted for review." }
      : { level: "info", text: "Your existing account deletion request is still pending review." },
  ]);
}
</script>

<template>
  <div class="tab-pane" :class="{ active: page.activeTab.value === 'privacy' }" data-settings-tab-pane="privacy" role="tabpanel">
    <div class="settings-privacy-tab">
      <h2 class="h4">Privacy</h2>
      <p class="text-muted">Manage your profile visibility and request account deletion review.</p>
      <SectionNotices :notices="privacy.notices" />
      <form class="mb-4" @submit.prevent="page.saveTab(privacy, $event, bootstrap.routeConfig.privacySubmitUrl, privacy.data.form, fieldLabels, 'Privacy settings saved.', { affected: ['privacy', 'profile'] })">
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
      <UnsavedElsewhere class="mb-4" :sections="page.unsavedElsewhere(privacy)" />

      <div class="card border-danger">
        <div class="card-body">
          <h3 class="h5">Delete my account</h3>
          <p class="text-muted">Submitting a deletion request starts a staff-reviewed workflow. Some records may still be retained for legal, security, election, or audit reasons.</p>
          <div v-if="privacy.data.activeDeletionRequest" class="alert alert-info" role="alert">Your current deletion request status is <strong>{{ accountDeletionStatusLabel(privacy.data.activeDeletionRequest.status) }}</strong>.</div>
          <form v-if="privacy.data.activeDeletionRequest && activeDeletionRequestCanBeCancelled()" @submit.prevent="page.submitAndReload(privacy, bootstrap.routeConfig.accountDeletionCancelUrl, $event, null, 'Your account deletion request has been cancelled.')">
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
</template>
