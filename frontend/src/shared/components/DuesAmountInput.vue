<script setup lang="ts">
import { computed } from "vue";

import { duesAmountError, formatUsd } from "../membershipPresentation";
import FormField from "./FormField.vue";

// Whole US dollars as typed, or "" for the tier's standard price.
const model = defineModel<string>({ required: true });

const props = defineProps<{
  id: string;
  name?: string;
  defaultUsd: number;
  // Rejections from the server, shown after the client-side amount error.
  serverErrors?: string[];
}>();

const error = computed(() => duesAmountError(model.value, props.defaultUsd));
const errors = computed(() => [error.value, ...(props.serverErrors ?? [])].filter(Boolean));

// A number input would accept "10aa", then report it as empty and lose it, so this is
// a text input that keeps only digits.
function onInput(event: Event): void {
  const input = event.target as HTMLInputElement;
  input.value = input.value.replace(/\D/g, "");
  model.value = input.value;
}
</script>

<template>
  <FormField label="Annual dues (USD)" :input-id="id" :errors="errors">
    <input
      :id="id"
      :name="name"
      :value="model"
      type="text"
      inputmode="numeric"
      autocomplete="off"
      class="form-control"
      :class="{ 'is-invalid': error }"
      :placeholder="`${formatUsd(defaultUsd)} (standard price)`"
      @input="onInput"
    >
    <template #help>
      Leave empty to charge the standard price of {{ formatUsd(defaultUsd) }}, or enter a lower amount for an in-kind
      sponsor.
    </template>
  </FormField>
</template>
