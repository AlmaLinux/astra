<script setup lang="ts">
import { computed, ref } from "vue";

import FormField from "../shared/components/FormField.vue";
import { formatPreciseDateTime } from "../shared/dateFormatting";
import ConfirmElectionActionModal from "./ConfirmElectionActionModal.vue";
import { viewerDateTime } from "./types";

const props = defineProps<{
  electionName: string;
  endDatetime: string;
  viewerTimezone: string;
  apiUrl: string;
}>();

const emit = defineEmits<{
  (event: "extended", done: string): void;
}>();

const currentEnd = computed(() => viewerDateTime(props.endDatetime, props.viewerTimezone));

// The datetime-local value of the current end; the server reads the new one in the same timezone.
const currentEndValue = computed(() => {
  return currentEnd.value === null ? "" : `${currentEnd.value.day}T${currentEnd.value.time}`;
});

// In the input's timezone, not UTC, so the two can be compared.
const currentEndLabel = computed(() => {
  return currentEnd.value === null ? "" : formatPreciseDateTime(props.endDatetime, currentEnd.value.timezone);
});

const isOpen = ref(false);
const newEndValue = ref("");

function open(): void {
  newEndValue.value = currentEndValue.value;
  isOpen.value = true;
}

function onExtended(): void {
  isOpen.value = false;
  emit("extended", "Election extended.");
}
</script>

<template>
  <div data-election-extend-action-vue-root>
    <button
      type="button"
      class="btn btn-warning w-100 mb-2"
      title="Extend the election end date if needed"
      @click="open"
    >
      Extend Election
    </button>

    <ConfirmElectionActionModal
      v-if="isOpen"
      id-prefix="extend"
      title="Extend election?"
      :election-name="electionName"
      :api-url="apiUrl"
      submit-label="Extend Election"
      busy-label="Extending..."
      submit-title="Extend the election end date"
      cancel-title="Close dialog without extending"
      button-class="btn btn-warning"
      failure-message="Unable to extend the election right now."
      :extra-body="{ end_datetime: newEndValue }"
      :extra-blocked-reason="newEndValue.trim() ? '' : 'Choose the new end date and time first.'"
      @close="isOpen = false"
      @done="onExtended"
    >
      <p class="mb-3">Set a new end datetime. It must be later than the current end.</p>

      <FormField class="mb-0" label="New end datetime" input-id="extend-end-datetime" required>
        <input
          id="extend-end-datetime"
          v-model="newEndValue"
          name="end_datetime"
          type="datetime-local"
          class="form-control js-datetime-picker"
          :min="currentEndValue"
          required
        >
        <template #help>Current end: {{ currentEndLabel }}</template>
      </FormField>

      <hr>
    </ConfirmElectionActionModal>
  </div>
</template>
