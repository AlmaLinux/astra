<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import { errorMessage, postForm } from "../shared/http";
import {
  fetchSettingsEmailValidationPayload,
  type SettingsEmailValidationBootstrap,
  type SettingsEmailValidationPayload,
} from "./types";

const props = defineProps<{
  bootstrap: SettingsEmailValidationBootstrap;
}>();

// The validation link carries its token in the page's query string.
const token = new URLSearchParams(window.location.search).get("token") || "";
const payload = ref<SettingsEmailValidationPayload | null>(null);
const loadError = ref("");
const submitError = ref("");
const submitting = ref(false);
const validated = ref(false);

const tabLabels: Record<string, string> = {
  profile: "Profile",
  emails: "Emails",
  keys: "SSH & GPG Keys",
  security: "Security",
  privacy: "Privacy",
  agreements: "Agreements",
  membership: "Membership",
};

const attributeLabel = computed(() => (payload.value?.emailType === "bugzilla" ? "Red Hat Bugzilla Email" : "E-mail Address"));

function tabHref(tab: string): string {
  const routeConfig = props.bootstrap.routeConfig;
  switch (tab) {
    case "profile":
      return routeConfig.profileUrl;
    case "emails":
      return routeConfig.emailsUrl;
    case "keys":
      return routeConfig.keysUrl;
    case "security":
      return routeConfig.securityUrl;
    case "privacy":
      return routeConfig.privacyUrl;
    case "membership":
      return routeConfig.membershipUrl;
    case "agreements":
      return routeConfig.agreementsUrl;
    default:
      return routeConfig.emailsUrl;
  }
}

async function confirmChange(): Promise<void> {
  submitting.value = true;
  submitError.value = "";
  const body = new FormData();
  body.set("token", token);
  const result = await postForm(props.bootstrap.submitUrl, body);
  submitting.value = false;
  if (!result.ok) {
    submitError.value = result.error;
    return;
  }
  validated.value = true;
}

onMounted(async () => {
  try {
    payload.value = await fetchSettingsEmailValidationPayload(props.bootstrap.detailUrl, token);
  } catch (caught) {
    loadError.value = errorMessage(caught, "Unable to load this email validation link right now.");
  }
});
</script>

<template>
  <div data-settings-email-validation-page>
    <template v-if="loadError">
      <div class="alert alert-danger" role="alert">{{ loadError }}</div>
      <a class="btn btn-secondary" :href="bootstrap.routeConfig.emailsUrl" title="Back to email settings">Back to email settings</a>
    </template>
    <div v-else-if="payload === null" class="text-muted">Loading email validation...</div>
    <div v-else class="settings-page">
      <h1 class="m-0 mb-3">
        Settings for
        <a :href="bootstrap.routeConfig.userProfileUrl">{{ bootstrap.username }}</a>
      </h1>

      <div class="card card-primary card-tabs settings-card mt-3">
        <div class="card-header p-0 pt-1">
          <ul class="nav nav-tabs" role="tablist">
            <li v-for="tab in payload.tabs" :key="tab" class="nav-item">
              <a
                class="nav-link"
                :class="{ active: tab === 'emails' }"
                :href="tabHref(tab)"
                :data-settings-tab="tab"
                role="tab"
              >{{ tabLabels[tab] || tab }}</a>
            </li>
          </ul>
        </div>

        <div class="card-body">
          <h3 class="card-title mb-3">Confirm email address change</h3>
          <div v-if="validated" class="alert alert-success mb-0" role="alert">Your email address has been validated.</div>
          <template v-else>
            <div v-if="submitError" class="alert alert-danger" role="alert">{{ submitError }}</div>
            <p class="mb-2">
              You requested to update your <strong>{{ attributeLabel }}</strong> to <strong>{{ payload.email }}</strong>.
            </p>
            <p class="text-muted mb-0">
              Click <strong>Confirm</strong> to save the new address. A brief verification may take effect immediately.
              If you did not request this change, you can cancel below.
            </p>
          </template>
        </div>

        <div class="card-footer">
          <a v-if="validated" class="btn btn-primary" :href="bootstrap.routeConfig.emailsUrl" title="Back to email settings">Back to email settings</a>
          <form v-else class="m-0" @submit.prevent="confirmChange">
            <div class="d-flex justify-content-between">
              <a class="btn btn-secondary" :href="bootstrap.routeConfig.emailsUrl" title="Cancel email change">Cancel</a>
              <button class="btn btn-primary" type="submit" title="Confirm email change" :disabled="submitting">Confirm</button>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>
</template>
