<script setup lang="ts">
import { computed } from "vue";

import BoldList from "./BoldList.vue";
import type { SettingsForm } from "./types";

const props = defineProps<{
  form: SettingsForm;
  // Given for forms that save settings: refused fields are then named above the form.
  labels?: Record<string, string>;
}>();

// A form-wide error already says what happened, which may be that part was saved.
const refused = computed(() => {
  const { labels, form } = props;
  if (!labels || form.nonFieldErrors.length) {
    return [];
  }
  return form.fields.filter((field) => field.errors.length).map((field) => labels[field.name] ?? field.name);
});
</script>

<template>
  <div data-settings-form-alerts>
    <div v-if="refused.length" class="alert alert-danger" role="alert">Your changes are not saved yet. Check <BoldList :items="refused" /> below.</div>
    <div v-if="form.nonFieldErrors.length" class="alert alert-danger" role="alert">
      <div v-for="error in form.nonFieldErrors" :key="error">{{ error }}</div>
    </div>
  </div>
</template>
