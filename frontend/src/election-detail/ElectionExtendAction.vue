<script setup lang="ts">
import { computed, ref } from "vue";

import FormField from "../shared/components/FormField.vue";
import { formatUtcDateTime, localTimeNote, parseDate } from "../shared/dateFormatting";
import ConfirmElectionActionModal from "./ConfirmElectionActionModal.vue";

const props = defineProps<{
  electionName: string;
  endDatetime: string;
  apiUrl: string;
}>();

const emit = defineEmits<{
  (event: "extended", done: string): void;
}>();

// The datetime-local value of the current end, in UTC: the server reads the new one as UTC.
const currentEndValue = computed(() => parseDate(props.endDatetime)?.toISOString().slice(0, 16) ?? "");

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
      title="Extend election"
      :election-name="electionName"
      :api-url="apiUrl"
      submit-label="Extend election"
      busy-label="Extending..."
      submit-title="Extend the election end date"
      cancel-title="Close dialog without extending"
      button-class="btn btn-primary"
      failure-message="Unable to extend the election right now."
      :extra-body="{ end_datetime: newEndValue }"
      :extra-blocked-reason="newEndValue.trim() ? '' : 'Choose the new end date and time first.'"
      @close="isOpen = false"
      @done="onExtended"
    >
      <p class="mb-3">Voting now ends on <b>{{ formatUtcDateTime(endDatetime) }}</b>.</p>

      <FormField class="mb-2" label="New end (UTC)" input-id="extend-end-datetime" :help-text="localTimeNote(newEndValue)" required>
        <input
          id="extend-end-datetime"
          v-model="newEndValue"
          name="end_datetime"
          type="datetime-local"
          class="form-control js-datetime-picker"
          :min="currentEndValue"
          required
        >
      </FormField>
      <p class="text-muted small">No email goes out to voters. Their invitation still shows the old end.</p>

      <hr>
    </ConfirmElectionActionModal>
  </div>
</template>
