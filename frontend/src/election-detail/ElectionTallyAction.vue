<script setup lang="ts">
import { ref } from "vue";

import ConfirmElectionActionModal from "./ConfirmElectionActionModal.vue";

defineProps<{
  electionName: string;
  apiUrl: string;
}>();

const emit = defineEmits<{
  // Tallying publishes the results and artifacts across the whole page, not just this card.
  (event: "tallied"): void;
}>();

const isOpen = ref(false);

function onTallied(): void {
  isOpen.value = false;
  emit("tallied");
}
</script>

<template>
  <div data-election-tally-action-vue-root>
    <button
      type="button"
      class="btn btn-primary w-100"
      title="Tally the closed election"
      @click="isOpen = true"
    >
      Tally Election
    </button>

    <ConfirmElectionActionModal
      v-if="isOpen"
      id-prefix="tally"
      title="Tally election?"
      :election-name="electionName"
      :api-url="apiUrl"
      submit-label="Tally Election"
      busy-label="Tallying..."
      submit-title="Tally the closed election"
      cancel-title="Close dialog without tallying"
      button-class="btn btn-primary"
      failure-message="Unable to tally the election right now."
      @close="isOpen = false"
      @done="onTallied"
    >
      <p class="mb-3">You are about to tally this closed election.</p>

      <ul class="mb-3">
        <li>The tally will process the locked ballot set for this election.</li>
        <li>Successful tallying publishes the results and public audit records.</li>
      </ul>
    </ConfirmElectionActionModal>
  </div>
</template>
