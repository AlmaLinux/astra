<script setup lang="ts">
import { computed } from "vue";

import type { ServerForm } from "../serverForm";
import FormField from "./FormField.vue";

// Renders a server-described form's hidden inputs, form-wide errors and labelled inputs.
const props = defineProps<{
  form: ServerForm;
  labels: Record<string, string>;
  helpTexts?: Record<string, string>;
}>();

const hiddenFields = computed(() => props.form.fields.filter((field) => field.widget === "hidden"));
const visibleFields = computed(() => props.form.fields.filter((field) => field.widget !== "hidden"));
</script>

<template>
  <input
    v-for="field in hiddenFields"
    :key="field.name"
    type="hidden"
    :name="field.name"
    :id="field.id"
    :value="field.value"
  >

  <div v-if="form.nonFieldErrors.length" class="alert alert-danger" role="alert">
    <div v-for="errorItem in form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div>
  </div>

  <FormField
    v-for="field in visibleFields"
    :key="field.name"
    :field="field"
    :label="labels[field.name] || field.name"
    :help-text="helpTexts?.[field.name]"
  >
    <input
      :id="field.id"
      v-model="field.value"
      :type="field.widget"
      :name="field.name"
      class="form-control"
      :class="{ 'is-invalid': field.errors.length }"
      :required="field.required"
      :disabled="field.disabled"
      v-bind="field.attrs"
    >
  </FormField>
</template>
