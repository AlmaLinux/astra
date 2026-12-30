<script setup lang="ts">
import { computed, ref } from "vue";

import { formatUtcDate, formatUtcDateTime } from "../shared/dateFormatting";
import { memberLogActionLabel } from "../shared/membershipPresentation";
import { fillUrlTemplate } from "../shared/urlTemplates";
import ReasonDialog from "./ReasonDialog.vue";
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

// The membership whose leave dialog is open.
const leavingCode = ref<string | null>(null);
const leaving = computed(() => membership.data.activeMemberships.find((entry) => entry.membershipTypeCode === leavingCode.value));

function leaveSentence(entry: SettingsMembership): string {
  const endsNow = `Your ${entry.membershipTypeName} membership ends as soon as you confirm.`;
  const end = formatUtcDate(entry.expiresAt);
  return end ? `${endsNow} It would otherwise run until ${end}.` : endsNow;
}

function openLeaveDialog(entry: SettingsMembership): void {
  page.prepareDialog(entry.terminationForm);
  leavingCode.value = entry.membershipTypeCode;
}

async function leaveMembership(event: Event, entry: SettingsMembership): Promise<void> {
  const url = fillUrlTemplate(bootstrap.routeConfig.membershipTerminateUrlTemplate, "__membership_type_code__", entry.membershipTypeCode);
  if ((await page.submitSettings(url, event, entry.terminationForm, membership)) === null) {
    return;
  }
  // Closed before the refetch, so it can't be submitted a second time meanwhile.
  leavingCode.value = null;
  // Memberships also decide the warnings on the privacy tab.
  const left = `You left on ${formatUtcDate(new Date().toISOString())}.`;
  await page.reloadWith(membership, [{ level: "success", text: left }], ["membership", "privacy"]);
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
              <button type="button" class="btn btn-outline-danger btn-sm align-self-start" @click="openLeaveDialog(entry)">Leave membership</button>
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
            <div>
              <strong>{{ entry.membershipTypeName }}</strong>
              <div class="small text-muted mt-1">{{ entry.endedByMember ? `You left on ${formatUtcDate(entry.createdAt)}` : formatUtcDateTime(entry.createdAt) }}</div>
            </div>
            <span v-if="!entry.endedByMember" class="badge text-bg-secondary mt-2 mt-md-0">{{ memberLogActionLabel(entry.action, entry.hasRequest) }}</span>
          </li>
          <li v-if="membership.data.history.length === 0" class="list-group-item text-muted">No membership history is available yet.</li>
        </ul>
      </template>
    </SettingsCard>
    <UnsavedElsewhere :sections="page.unsavedElsewhere(membership)" />

    <ReasonDialog
      v-if="leaving"
      id="leave-membership-modal"
      :title="`Leave ${leaving.membershipTypeName} membership?`"
      :form="leaving.terminationForm"
      reason-label="Why are you leaving?"
      text-label="Anything to add? (optional)"
      :text-help="`Only Astra administrators can read this. We delete it after ${membership.data.reasonRetentionDays} days.`"
      dismiss-label="Keep membership"
      submit-label="Leave membership"
      :busy="submitting"
      @close="leavingCode = null"
      @submit="leaveMembership($event, leaving)"
    >
      <template #intro>
        <p>{{ leaveSentence(leaving) }}</p>
      </template>
    </ReasonDialog>
  </div>
</template>
