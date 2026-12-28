<script setup lang="ts">
import AgreementsSection from "./AgreementsSection.vue";
import AvatarDialog from "./AvatarDialog.vue";
import EmailsSection from "./EmailsSection.vue";
import KeysSection from "./KeysSection.vue";
import MembershipSection from "./MembershipSection.vue";
import PrivacySection from "./PrivacySection.vue";
import ProfileSection from "./ProfileSection.vue";
import SecuritySection from "./SecuritySection.vue";
import SettingsNav from "./SettingsNav.vue";
import SocialsSection from "./SocialsSection.vue";
import type { SettingsBootstrap, SettingsPayload } from "./types";
import { provideSettingsPage } from "./useSettingsPage";

const props = defineProps<{
  bootstrap: SettingsBootstrap;
  payload: SettingsPayload;
}>();

const { onFieldBlur, onFieldInput } = provideSettingsPage(props.bootstrap, props.payload);
</script>

<template>
  <!-- Field validation listens here once for every settings form, modals included. -->
  <div data-settings-page @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
    <div class="row">
      <div class="col-lg-4 col-xl-3">
        <SettingsNav />
      </div>
      <div class="col-lg-8 col-xl-9 tab-content">
        <ProfileSection />
        <EmailsSection />
        <SocialsSection :payload="payload" />
        <KeysSection />
        <SecuritySection />
        <PrivacySection />
        <AgreementsSection />
        <MembershipSection />
      </div>
    </div>
    <AvatarDialog />
  </div>
</template>
