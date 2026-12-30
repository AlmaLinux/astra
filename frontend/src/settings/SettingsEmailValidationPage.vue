<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import { errorMessage, postForm } from "../shared/http";
import SettingsCard from "./SettingsCard.vue";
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

const attributeLabel = computed(() => (payload.value?.emailType === "bugzilla" ? "Red Hat Bugzilla email" : "Email address"));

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
      <a class="btn btn-outline-secondary" :href="bootstrap.routeConfig.emailsUrl" title="Back to email settings">Back to email settings</a>
    </template>
    <div v-else-if="payload === null" class="text-muted">Loading email validation...</div>
    <form v-else @submit.prevent="confirmChange">
      <SettingsCard title="Confirm email address change">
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
        <template #footer>
          <a v-if="validated" class="btn btn-primary" :href="bootstrap.routeConfig.emailsUrl" title="Back to email settings">Back to email settings</a>
          <template v-else>
            <a class="btn btn-outline-secondary" :href="bootstrap.routeConfig.emailsUrl" title="Cancel email change">Cancel</a>
            <button class="btn btn-primary" type="submit" title="Confirm email change" :disabled="submitting">Confirm</button>
          </template>
        </template>
      </SettingsCard>
    </form>
  </div>
</template>
