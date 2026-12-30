<script setup lang="ts">
// Asks why, and for the password, before something that can't simply be undone: leaving a
// membership, or requesting account deletion. What is typed lives in `form`, so it is still
// there when the dialog opens again; the password never does.
import { computed, useId } from "vue";

import FormField from "../shared/components/FormField.vue";
import VueModal from "../shared/components/VueModal.vue";
import { applyFieldErrors } from "../shared/http";
import { fieldsByName, invalidFieldClass } from "./fields";
import FormAlerts from "./FormAlerts.vue";
import type { SettingsForm } from "./types";

const props = defineProps<{
  id: string;
  title: string;
  form: SettingsForm;
  reasonLabel: string;
  textLabel: string;
  textHelp: string;
  dismissLabel: string;
  submitLabel: string;
  busy: boolean;
}>();

const emit = defineEmits<{
  (event: "submit", submitted: Event): void;
  (event: "close"): void;
}>();

const formId = useId();
const fields = computed(() => fieldsByName(props.form));

/** Say what is missing under each field, as the server would; the form's own checks then hold the submit. */
function submit(event: Event): void {
  const controls = (event.target as HTMLFormElement).elements;
  const missing = props.form.fields.filter((field) => {
    const control = controls.namedItem(field.name) as HTMLInputElement | null;
    return control?.validity.valueMissing;
  });
  applyFieldErrors(props.form.fields, Object.fromEntries(missing.map((field) => [field.name, ["This field is required."]])));
  emit("submit", event);
}

/** An edit answers its field's error, unless it leaves the field empty. */
function clearError(event: Event): void {
  const control = event.target as HTMLInputElement;
  const field = props.form.fields.find(({ name }) => name === control.name);
  if (field && !control.validity.valueMissing) {
    field.errors = [];
  }
}
</script>

<template>
  <VueModal :id="id" :title="title" footer-class="justify-content-between" :dismissible="!busy" @close="emit('close')">
    <slot name="intro" />
    <form :id="formId" novalidate data-live-errors @submit.prevent="submit" @input="clearError" @change="clearError">
      <FormAlerts :form="form" />
      <FormField v-if="fields.reason_category" :field="fields.reason_category" :label="reasonLabel">
        <select :id="fields.reason_category.id" v-model="fields.reason_category.value" name="reason_category" :class="invalidFieldClass(fields.reason_category, 'form-select')" :required="fields.reason_category.required">
          <option v-for="option in fields.reason_category.options || []" :key="option.value" :value="option.value">{{ option.label }}</option>
        </select>
      </FormField>
      <FormField v-if="fields.reason_text" :field="fields.reason_text" :label="textLabel" :help-text="textHelp">
        <textarea :id="fields.reason_text.id" v-model="fields.reason_text.value" name="reason_text" rows="4" :class="invalidFieldClass(fields.reason_text)"></textarea>
      </FormField>
      <slot name="acknowledgement" />
      <FormField :field="fields.current_password" label="Current password">
        <input :id="fields.current_password?.id || `${formId}-password`" name="current_password" type="password" autocomplete="current-password" :class="invalidFieldClass(fields.current_password)" :required="fields.current_password?.required">
      </FormField>
    </form>
    <slot name="outro" />
    <template #footer>
      <button type="button" class="btn btn-outline-secondary" :disabled="busy" @click="emit('close')">{{ dismissLabel }}</button>
      <button type="submit" class="btn btn-danger" :form="formId" :disabled="busy">{{ submitLabel }}</button>
    </template>
  </VueModal>
</template>
