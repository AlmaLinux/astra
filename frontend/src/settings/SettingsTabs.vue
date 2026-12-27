<script setup lang="ts">
import AgreementsSection from "./AgreementsSection.vue";
import EmailsSection from "./EmailsSection.vue";
import KeysSection from "./KeysSection.vue";
import MembershipSection from "./MembershipSection.vue";
import PrivacySection from "./PrivacySection.vue";
import ProfileSection from "./ProfileSection.vue";
import SecuritySection from "./SecuritySection.vue";
import { settingsTabLabels, type SettingsBootstrap, type SettingsPayload } from "./types";
import { provideSettingsPage } from "./useSettingsPage";

const props = defineProps<{
  bootstrap: SettingsBootstrap;
  payload: SettingsPayload;
}>();

const page = provideSettingsPage(props.bootstrap, props.payload);
const { tabs, activeTab, onFieldBlur, onFieldInput } = page;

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
                @click="page.activateTab(tab, $event)"
              >{{ settingsTabLabels[tab] || tab }}<span v-if="page.isUnsaved(tab)" data-settings-unsaved title="Unsaved changes"><span class="d-inline-block rounded-circle bg-warning p-1 ms-2" aria-hidden="true"></span><span class="visually-hidden"> (unsaved changes)</span></span></a>
            </li>
          </ul>
        </div>

        <div class="card-body">
          <div class="tab-content">
            <ProfileSection :payload="payload" />
            <EmailsSection />
            <KeysSection />
            <SecuritySection />
            <PrivacySection />
            <AgreementsSection />
            <MembershipSection />
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
