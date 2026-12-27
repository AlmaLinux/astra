<script setup lang="ts">
// The "Bulk action... / Apply" control over a list whose selection useBulkSelection holds.
import GuardedButton from "./GuardedButton.vue";

export interface BulkActionOption {
  value: string;
  label: string;
}

withDefaults(
  defineProps<{
    actions: BulkActionOption[];
    selectedIds: string[];
    blockedReason: string;
    busy?: boolean;
    placeholder?: string;
    submitTitle?: string;
    formId?: string;
    scope?: string;
  }>(),
  {
    busy: false,
    placeholder: "Bulk action…",
    submitTitle: "Apply selected action to checked rows",
    formId: undefined,
    scope: undefined,
  },
);

const action = defineModel<string>("action", { required: true });

const emit = defineEmits<{
  (event: "submit"): void;
}>();
</script>

<template>
  <form :id="formId" class="d-flex flex-wrap align-items-center gap-2" @submit.prevent="emit('submit')">
    <input v-if="scope" type="hidden" name="bulk_scope" :value="scope">
    <div class="input-group input-group-sm w-auto">
      <select v-model="action" name="bulk_action" class="form-select form-select-sm" aria-label="Bulk action">
        <option value="">{{ placeholder }}</option>
        <option v-for="option in actions" :key="option.value" :value="option.value">{{ option.label }}</option>
      </select>
      <GuardedButton
        type="submit"
        class="btn btn-outline-secondary"
        wrapper-class="d-flex"
        :blocked-reason="blockedReason"
        :busy="busy"
        :title="submitTitle"
      >Apply</GuardedButton>
    </div>
    <input v-for="rowId in selectedIds" :key="rowId" type="hidden" name="selected" :value="rowId">
  </form>
</template>
