<script setup lang="ts">
import { computed, ref } from "vue";

import VueModal from "../shared/components/VueModal.vue";
import ConfirmElectionActionModal from "./ConfirmElectionActionModal.vue";
import ElectionAutomationToggle from "./ElectionAutomationToggle.vue";
import type { ElectionTurnoutStats } from "./types";
import { useAutomationToggle } from "./useAutomationToggle";

const props = defineProps<{
  electionName: string;
  turnoutStats: ElectionTurnoutStats | null;
  autoEndEnabled: boolean;
  concludeApiUrl: string;
  autoEndApiUrl: string;
}>();

const emit = defineEmits<{
  (event: "update:autoEndEnabled", enabled: boolean): void;
  // Closing changes the whole page (voter list, emails, artifacts), not just this card.
  (event: "concluded"): void;
}>();

const isOpen = ref(false);
const skipTally = ref(false);
// Set when the election was closed but its tally failed. The conclusion is only reported once the
// manager has read why: the refreshed page no longer shows this card.
const tallyError = ref("");
const {
  busy: isTogglingAutoEnd,
  error: autoEndError,
  toggle: toggleAutoEnd,
} = useAutomationToggle(props.autoEndApiUrl, "auto_end_enabled", (enabled) => emit("update:autoEndEnabled", enabled));

const quorumShortfall = computed(() => {
  const stats = props.turnoutStats;
  return stats !== null && stats.quorum_required && !stats.quorum_met ? stats : null;
});

function onConcluded(data: Record<string, unknown>): void {
  isOpen.value = false;
  if (typeof data.tally_error === "string" && data.tally_error) {
    tallyError.value = data.tally_error;
    return;
  }
  emit("concluded");
}

function continueAfterTallyError(): void {
  tallyError.value = "";
  emit("concluded");
}
</script>

<template>
  <div data-election-conclude-action-vue-root>
    <p v-if="autoEndError" class="alert alert-danger" role="alert">{{ autoEndError }}</p>
    <div class="btn-group w-100" role="group" aria-label="Election end actions">
      <button type="button" class="btn btn-danger" title="Conclude the election and stop voting" @click="isOpen = true">Conclude Election</button>
      <ElectionAutomationToggle
        kind="end"
        :enabled="autoEndEnabled"
        :disabled="isTogglingAutoEnd"
        enable-title="End automatically at the scheduled end time when quorum is met."
        @toggle="toggleAutoEnd"
      />
    </div>

    <ConfirmElectionActionModal
      v-if="isOpen"
      id-prefix="conclude"
      title="Conclude election?"
      :election-name="electionName"
      :api-url="concludeApiUrl"
      submit-label="Conclude Election"
      busy-label="Concluding..."
      submit-title="Conclude the election and stop voting"
      cancel-title="Close dialog without concluding"
      button-class="btn btn-danger"
      failure-message="Unable to conclude the election right now."
      :extra-body="{ skip_tally: skipTally }"
      @close="isOpen = false"
      @done="onConcluded"
    >
      <div v-if="quorumShortfall" class="alert alert-warning mb-3" role="alert">
        <strong>Quorum not met:</strong>
        {{ quorumShortfall.participating_voter_count }} of {{ quorumShortfall.required_participating_voter_count }}
        required voters have participated. Concluding now will mark this election as concluded without meeting quorum.
      </div>
      <p class="mb-3">You are about to close this election and end voting.</p>

      <ul class="mb-3">
        <li>Voting ends and no further ballots can be submitted.</li>
        <li><strong>Irreversible:</strong> Voting credentials are anonymized and election-related emails are scrubbed.</li>
        <li>If you tally now, results and public audit artifacts will be published.</li>
      </ul>

      <div class="form-check">
        <input id="conclude-skip-tally" v-model="skipTally" type="checkbox" class="form-check-input">
        <label class="form-check-label" for="conclude-skip-tally">Close election, but do not tally votes</label>
      </div>

      <hr>
    </ConfirmElectionActionModal>

    <VueModal v-if="tallyError" id="conclude-tally-failed-modal" title="Election closed" @close="continueAfterTallyError">
      <div class="alert alert-warning mb-0" role="alert">
        The election was closed, but the tally failed: {{ tallyError }}
        You can tally it again from this page.
      </div>
      <template #footer>
        <button type="button" class="btn btn-primary" data-election-conclude-continue @click="continueAfterTallyError">Continue</button>
      </template>
    </VueModal>
  </div>
</template>
