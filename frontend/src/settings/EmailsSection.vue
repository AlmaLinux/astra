<script setup lang="ts">
import { computed } from "vue";

import FormField from "../shared/components/FormField.vue";
import { fieldAttrs } from "../shared/serverForm";
import { fieldsByName, invalidFieldClass } from "./fields";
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

const emailsFields = computed(() => fieldsByName(emails.data.form));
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
        <FormField v-if="emailsFields.mail" :field="emailsFields.mail" :label="fieldLabels.mail">
          <input :id="emailsFields.mail.id" v-model="emailsFields.mail.value" name="mail" type="email" :class="invalidFieldClass(emailsFields.mail)" v-bind="fieldAttrs(emailsFields.mail)">
        </FormField>
        <FormField v-if="emailsFields.fasRHBZEmail" :field="emailsFields.fasRHBZEmail" :label="fieldLabels.fasRHBZEmail">
          <input :id="emailsFields.fasRHBZEmail.id" v-model="emailsFields.fasRHBZEmail.value" name="fasRHBZEmail" type="email" :class="invalidFieldClass(emailsFields.fasRHBZEmail)" v-bind="fieldAttrs(emailsFields.fasRHBZEmail)">
        </FormField>
        <template #footer>
          <button type="submit" class="btn btn-primary" title="Save email settings" :disabled="submitting">Save</button>
        </template>
      </SettingsCard>
    </form>
    <UnsavedElsewhere :sections="page.unsavedElsewhere(emails)" />
  </div>
</template>
