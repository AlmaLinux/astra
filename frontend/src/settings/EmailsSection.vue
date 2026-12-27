<script setup lang="ts">
import { computed } from "vue";

import FormField from "../shared/components/FormField.vue";
import { fieldAttrs } from "../shared/serverForm";
import { invalidFieldClass } from "./fields";
import FormAlerts from "./FormAlerts.vue";
import SectionNotices from "./SectionNotices.vue";
import SettingsCard from "./SettingsCard.vue";
import UnsavedElsewhere from "./UnsavedElsewhere.vue";
import { useSettingsPage } from "./useSettingsPage";

const page = useSettingsPage();
const { bootstrap, submitting } = page;
const emails = page.section("emails", (data) => ({ emails: data.form }));

const fieldLabels: Record<string, string> = {
  mail: "Email address",
  fasRHBZEmail: "Red Hat Bugzilla email",
};
const fieldHelpTexts: Record<string, string> = {
  mail: "We send account and membership notices here.",
  fasRHBZEmail: "Only needed if your Bugzilla account uses another address.",
};

const pendingByField = computed(() => Object.fromEntries(emails.data.pending.map((entry) => [entry.attr, entry])));
</script>

<template>
  <div class="tab-pane" :class="{ active: page.activeTab.value === 'emails' }" data-settings-tab-pane="emails">
    <form novalidate class="m-0" @submit.prevent="page.saveTab(emails, $event, bootstrap.routeConfig.emailsSubmitUrl, emails.data.form, fieldLabels, 'Email addresses saved.', { affected: ['emails', 'profile'] })">
      <SettingsCard title="Email addresses">
        <SectionNotices :notices="emails.notices" />
        <div v-if="emails.data.emailIsBlacklisted" class="callout callout-danger">
          <h5>Email delivery problem</h5>
          <p class="mb-2">Your current email address has been flagged for delivery problems - this can happen after a bounce (invalid address) or a spam complaint. Important notifications may not reach you.</p>
          <p class="mb-0">Please update your email address to a working one below.</p>
        </div>
        <FormAlerts :form="emails.data.form" :labels="fieldLabels" />
        <template v-for="field in emails.data.form.fields" :key="field.name">
          <FormField :field="field" :label="fieldLabels[field.name]" :help-text="fieldHelpTexts[field.name]">
            <input :id="field.id" v-model="field.value" :name="field.name" type="email" :class="invalidFieldClass(field)" v-bind="fieldAttrs(field)">
          </FormField>
          <div v-if="pendingByField[field.name]" class="alert alert-warning text-break" :data-pending-email="field.name">
            <strong>Confirm {{ pendingByField[field.name].address }}</strong><br>
            We sent a link to that address.
            <template v-if="pendingByField[field.name].current">Until you open it, we keep using {{ pendingByField[field.name].current }}.</template>
          </div>
        </template>
        <template #footer>
          <button type="submit" class="btn btn-primary" title="Save email addresses" :disabled="submitting">Save email addresses</button>
        </template>
      </SettingsCard>
    </form>
    <UnsavedElsewhere :sections="page.unsavedElsewhere(emails)" />
  </div>
</template>
