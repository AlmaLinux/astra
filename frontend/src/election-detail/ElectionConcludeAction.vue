<script setup lang="ts">
import { computed, ref } from "vue";

import VueModal from "../shared/components/VueModal.vue";
import { formatUpcomingUtcDateTime } from "../shared/dateFormatting";
import { plural } from "../shared/plural";
import ConfirmElectionActionModal from "./ConfirmElectionActionModal.vue";
import ElectionAutomationToggle from "./ElectionAutomationToggle.vue";
import QuorumShortfallConfirm from "./QuorumShortfallConfirm.vue";
import type { ElectionTurnoutStats } from "./types";
import { useAutomationToggle } from "./useAutomationToggle";
import { useQuorumShortfall } from "./useQuorumShortfall";

const props = defineProps<{
  electionName: string;
  turnoutStats: ElectionTurnoutStats | null;
  autoEndEnabled: boolean;
  endDatetime: string | null;
  votersUnreached: number;
  concludeApiUrl: string;
  autoEndApiUrl: string;
}>();

const emit = defineEmits<{
  (event: "update:autoEndEnabled", enabled: boolean): void;
  // Closing changes the whole page (voter list, emails, artifacts), not just this card.
  // `done` is empty after a failed tally, which its own dialog has already reported.
  (event: "concluded", done: string): void;
}>();

// The automatic end waits for quorum and only closes: tallying stays manual.
const scheduledEnd = computed(() => formatUpcomingUtcDateTime(props.endDatetime));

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

const {
  acknowledged: quorumAcknowledged,
  shortfall: quorumShortfall,
  blockedReason: quorumBlockedReason,
  extraBody: quorumBody,
} = useQuorumShortfall(() => props.turnoutStats, "conclude", isOpen);

function onConcluded(data: Record<string, unknown>): void {
  isOpen.value = false;
  if (typeof data.tally_error === "string" && data.tally_error) {
    tallyError.value = data.tally_error;
    return;
  }
  const election = data.election as { status?: string } | undefined;
  emit("concluded", election?.status === "tallied" ? "Election closed and tallied." : "Election closed.");
}

function continueAfterTallyError(): void {
  tallyError.value = "";
  emit("concluded", "");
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
    <p v-if="autoEndEnabled || scheduledEnd" class="text-muted small mt-2 mb-0" data-election-automation-note>
      <template v-if="autoEndEnabled">
        <b>Scheduled.</b>
        Closes on its own {{ scheduledEnd ? `on ${scheduledEnd} if` : "once" }} quorum is met, without counting the votes.
        Pause cancels the schedule.
      </template>
      <template v-else>The triangle closes it on its own on {{ scheduledEnd }} if quorum is met. It doesn't count the votes.</template>
    </p>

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
      :extra-body="{ skip_tally: skipTally, ...quorumBody }"
      :extra-blocked-reason="quorumBlockedReason"
      @close="isOpen = false"
      @done="onConcluded"
    >
      <QuorumShortfallConfirm
        v-if="quorumShortfall"
        v-model="quorumAcknowledged"
        id-prefix="conclude"
        :stats="quorumShortfall"
        action="conclude"
        consequence="Concluding now will mark this election as concluded without meeting quorum."
      />
      <p v-if="votersUnreached > 0" class="alert alert-warning" role="alert" data-voters-unreached>
        {{ votersUnreached }} {{ plural(votersUnreached, "voter") }}
        {{ votersUnreached === 1 ? "hasn't" : "haven't" }} received their credentials.
        Concluding deletes any credential email still waiting to be delivered, and these voters can never receive one.
        Consider resending their credentials or waiting for delivery to be retried before concluding.
      </p>
      <p class="mb-3">You are about to close this election and end voting.</p>

      <ul class="mb-3">
        <li>Voting ends and no further ballots can be submitted.</li>
        <li><strong>Irreversible:</strong> Voting credentials are anonymized and election-related emails are scrubbed.</li>
        <li><strong>Published immediately:</strong> the ballots ledger (every ranking with its weight, without names) and the public audit log become available as soon as the election is closed, whether or not you tally now.</li>
        <li>If you tally now, the results are published too.</li>
      </ul>
      <p class="text-muted small">No email goes out; the winners are announced separately.</p>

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
