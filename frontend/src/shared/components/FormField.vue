<script setup lang="ts">
import { computed } from "vue";

/**
 * One labelled form control: label with the required marker, the control (default slot), help
 * text (`helpText` or the `help` slot) and the field's errors. Server-described fields pass
 * `field`; an explicit `inputId`, `required` or `errors` wins over it. Other attributes (`id`,
 * `class`) land on the wrapper.
 */
const props = withDefaults(
  defineProps<{
    label: string;
    field?: { id: string; required: boolean; errors: string[] } | null;
    // The control's id, which the label points at.
    inputId?: string;
    required?: boolean;
    errors?: string[];
    helpText?: string;
    // A checkbox: the control comes before its label.
    check?: boolean;
  }>(),
  // Without an explicit undefined default Vue casts an absent boolean to false, which would hide field.required.
  { required: undefined },
);

const controlId = computed(() => props.inputId ?? props.field?.id);
const isRequired = computed(() => props.required ?? props.field?.required ?? false);
const fieldErrors = computed(() => props.errors ?? props.field?.errors ?? []);
</script>

<template>
  <div :class="check ? 'form-check mb-3' : 'mb-3'">
    <slot v-if="check" />
    <label :class="check ? 'form-check-label' : 'form-label'" :for="controlId">
      {{ label }}
      <template v-if="isRequired">
        <span class="form-required-indicator text-danger fw-bold ms-1" title="Required" aria-hidden="true">*</span>
        <span class="visually-hidden">Required</span>
      </template>
    </label>
    <slot v-if="!check" />
    <small v-if="helpText || $slots.help" class="form-text text-muted"><slot name="help">{{ helpText }}</slot></small>
    <div v-for="error in fieldErrors" :key="error" class="invalid-feedback d-block">{{ error }}</div>
  </div>
</template>
