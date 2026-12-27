<script setup lang="ts">
import { computed, ref } from "vue";

import FormField from "../shared/components/FormField.vue";
import { formatUtcDate, formatUtcDateTime } from "../shared/dateFormatting";
import { membershipLogActionLabel } from "../shared/membershipPresentation";
import { fillUrlTemplate } from "../shared/urlTemplates";
import { fieldsByName, invalidFieldClass } from "./fields";
import FormAlerts from "./FormAlerts.vue";
import SectionNotices from "./SectionNotices.vue";
import SettingsCard from "./SettingsCard.vue";
import type { SettingsPayload } from "./types";
import UnsavedElsewhere from "./UnsavedElsewhere.vue";
import { useSettingsPage } from "./useSettingsPage";

type SettingsMembership = SettingsPayload["membership"]["activeMemberships"][number];

const page = useSettingsPage();
const { bootstrap, submitting } = page;
const membership = page.section("membership", (data) =>
  Object.fromEntries(data.activeMemberships.map((entry) => [entry.membershipTypeCode, entry.terminationForm])),
);

const openMembershipExit = ref<string | null>(null);
const exitFields = computed(() =>
  Object.fromEntries(membership.data.activeMemberships.map((entry) => [entry.membershipTypeCode, fieldsByName(entry.terminationForm)])),
);

function terminationUrl(code: string): string {
  return fillUrlTemplate(bootstrap.routeConfig.membershipTerminateUrlTemplate, "__membership_type_code__", code);
}

function toggleMembershipExit(code: string): void {
  openMembershipExit.value = openMembershipExit.value === code ? null : code;
}

async function leaveMembership(event: Event, entry: SettingsMembership): Promise<void> {
  const url = terminationUrl(entry.membershipTypeCode);
  // Memberships also decide the warnings on the privacy tab.
  if (await page.submitAndReload(membership, url, event, entry.terminationForm, "Membership terminated.", ["membership", "privacy"])) {
    openMembershipExit.value = null;
  }
}
</script>

<template>
  <div class="tab-pane" :class="{ active: page.activeTab.value === 'membership' }" data-settings-tab-pane="membership">
    <SettingsCard title="Active memberships">
      <template #flush>
        <div v-if="membership.notices.length" class="card-body pb-0">
          <SectionNotices :notices="membership.notices" />
        </div>
        <ul class="list-group list-group-flush">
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
                  <FormField v-if="exitFields[entry.membershipTypeCode].reason_text" :field="exitFields[entry.membershipTypeCode].reason_text" label="Optional details" help-text="Visible only to authorized operators and cleared after the retention window.">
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
      </template>
    </SettingsCard>
    <SettingsCard title="Recent history">
      <template #flush>
        <ul class="list-group list-group-flush">
          <li v-for="entry in membership.data.history" :key="`${entry.membershipTypeName}-${entry.createdAt}-${entry.action}`" class="list-group-item d-flex justify-content-between align-items-start flex-column flex-md-row">
            <div><strong>{{ entry.membershipTypeName }}</strong><div class="small text-muted mt-1">{{ formatUtcDateTime(entry.createdAt) }}</div></div>
            <span class="badge text-bg-secondary mt-2 mt-md-0">{{ membershipLogActionLabel(entry.action) }}</span>
          </li>
          <li v-if="membership.data.history.length === 0" class="list-group-item text-muted">No membership history is available yet.</li>
        </ul>
      </template>
    </SettingsCard>
    <UnsavedElsewhere :sections="page.unsavedElsewhere(membership)" />
  </div>
</template>
