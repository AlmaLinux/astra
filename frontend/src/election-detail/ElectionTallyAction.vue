<script setup lang="ts">
import { ref } from "vue";

import ConfirmElectionActionModal from "./ConfirmElectionActionModal.vue";
import QuorumShortfallConfirm from "./QuorumShortfallConfirm.vue";
import type { ElectionTurnoutStats } from "./types";
import { useQuorumShortfall } from "./useQuorumShortfall";

const props = defineProps<{
  electionName: string;
  apiUrl: string;
  turnoutStats: ElectionTurnoutStats | null;
}>();

const emit = defineEmits<{
  // Tallying publishes the results and artifacts across the whole page, not just this card.
  (event: "tallied", done: string): void;
}>();

const isOpen = ref(false);
const {
  acknowledged: quorumAcknowledged,
  shortfall: quorumShortfall,
  blockedReason: quorumBlockedReason,
  extraBody: quorumBody,
} = useQuorumShortfall(() => props.turnoutStats, "tally", isOpen);

function onTallied(): void {
  isOpen.value = false;
  emit("tallied", "Election tallied.");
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
      Tally election
    </button>

    <ConfirmElectionActionModal
      v-if="isOpen"
      id-prefix="tally"
      title="Tally election?"
      :election-name="electionName"
      :api-url="apiUrl"
      submit-label="Tally election"
      busy-label="Tallying..."
      submit-title="Tally the closed election"
      cancel-title="Close dialog without tallying"
      button-class="btn btn-primary"
      failure-message="Unable to tally the election right now."
      :extra-body="quorumBody"
      :extra-blocked-reason="quorumBlockedReason"
      @close="isOpen = false"
      @done="onTallied"
    >
      <QuorumShortfallConfirm
        v-if="quorumShortfall"
        v-model="quorumAcknowledged"
        id-prefix="tally"
        :stats="quorumShortfall"
        action="tally"
        consequence="Tallying now will publish the results of an election that did not meet quorum."
      />
      <p class="mb-3">You are about to tally this closed election.</p>

      <ul class="mb-3">
        <li>The count uses the ballots locked at close and the seats, candidates, exclusion groups and counting rules recorded when the election started.</li>
        <li>A successful tally publishes the results and every step of the count. The ballots ledger has been public since the election closed.</li>
      </ul>
      <p class="text-muted small">No email goes out; the winners are announced separately.</p>
    </ConfirmElectionActionModal>
  </div>
</template>
