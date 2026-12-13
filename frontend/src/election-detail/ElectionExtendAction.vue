<script setup lang="ts">
import { computed, ref } from "vue";

import ConfirmElectionActionModal from "./ConfirmElectionActionModal.vue";
import { formatElectionDateTime, viewerDateTime } from "./types";

const props = defineProps<{
  electionName: string;
  endDatetime: string;
  viewerTimezone: string;
  apiUrl: string;
}>();

const emit = defineEmits<{
  (event: "extended"): void;
}>();

// The datetime-local value of the current end; the server reads the new one in the same timezone.
const currentEndValue = computed(() => {
  const shown = viewerDateTime(props.endDatetime, props.viewerTimezone);
  return shown === null ? "" : `${shown.day}T${shown.time}`;
});

const isOpen = ref(false);
const newEndValue = ref("");

function open(): void {
  newEndValue.value = currentEndValue.value;
  isOpen.value = true;
}

function onExtended(): void {
  isOpen.value = false;
  emit("extended");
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

      <div class="mb-0">
        <label for="extend-end-datetime" class="form-label">New end datetime</label>
        <input
          id="extend-end-datetime"
          v-model="newEndValue"
          name="end_datetime"
          type="datetime-local"
          class="form-control js-datetime-picker"
          :min="currentEndValue"
          required
        >
        <div class="text-muted small mt-1">Current end: {{ formatElectionDateTime(endDatetime, viewerTimezone) }}</div>
      </div>

      <hr>
    </ConfirmElectionActionModal>
  </div>
</template>
