<script setup lang="ts">
import FormField from "../shared/components/FormField.vue";
import type { ServerFormField } from "../shared/serverForm";

// One labelled input of the organization form; the page decides its label, help and input type.
defineProps<{
  field: ServerFormField;
  label: string;
  helpText?: string;
  type?: "text" | "email" | "url" | "textarea" | "file" | "select";
}>();
</script>

<template>
  <FormField :field="field" :label="label" :help-text="helpText">
    <textarea
      v-if="type === 'textarea'"
      :id="field.id"
      v-model="field.value"
      :name="field.name"
      class="form-control"
      :class="{ 'is-invalid': field.errors.length }"
      rows="3"
      :required="field.required"
      v-bind="field.attrs"
    />
    <select
      v-else-if="type === 'select'"
      :id="field.id"
      v-model="field.value"
      :name="field.name"
      class="form-select"
      :class="{ 'is-invalid': field.errors.length }"
      :required="field.required"
      v-bind="field.attrs"
    >
      <option v-for="option in field.options" :key="option.value" :value="option.value">{{ option.label }}</option>
    </select>
    <!-- Browsers never prefill a file input, so it isn't bound to the field's value. -->
    <input
      v-else-if="type === 'file'"
      :id="field.id"
      type="file"
      :name="field.name"
      accept="image/*"
      class="form-control"
      :class="{ 'is-invalid': field.errors.length }"
      :required="field.required"
    >
    <input
      v-else
      :id="field.id"
      v-model="field.value"
      :type="type || 'text'"
      :name="field.name"
      class="form-control"
      :class="{ 'is-invalid': field.errors.length }"
      :required="field.required"
      v-bind="field.attrs"
    >
    <slot />
  </FormField>
</template>
