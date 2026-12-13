<script setup lang="ts">
import { onMounted, ref } from "vue";

import { errorMessage } from "../shared/http";
import SettingsTabs from "./SettingsTabs.vue";
import { fetchSettingsPayload, type SettingsBootstrap, type SettingsPayload } from "./types";

const props = defineProps<{
  bootstrap: SettingsBootstrap;
}>();

const payload = ref<SettingsPayload | null>(null);
const loadError = ref("");

onMounted(async () => {
  // The page's own query string picks the tab, agreement and highlight to load.
  let loaded: SettingsPayload;
  try {
    loaded = await fetchSettingsPayload(`${props.bootstrap.apiUrl}${window.location.search}`);
  } catch (caught) {
    loadError.value = errorMessage(caught, "Unable to load settings right now.");
    return;
  }
  // Without enabled agreements the API falls back to the profile tab; show that tab's URL too.
  const params = new URLSearchParams(window.location.search);
  if ((params.get("tab") === "agreements" || params.has("agreement")) && loaded.agreements === undefined) {
    window.history.replaceState({}, "", props.bootstrap.routeConfig.profileUrl);
  }
  payload.value = loaded;
});
</script>

<template>
  <div>
    <div v-if="loadError" class="alert alert-danger" role="alert">{{ loadError }}</div>
    <div v-else-if="payload === null" class="text-muted">Loading settings...</div>
    <SettingsTabs v-else :bootstrap="bootstrap" :payload="payload" />
  </div>
</template>
