<script setup lang="ts">
import { plural } from "../shared/plural";
import type { ElectionTurnoutStats } from "./types";

// Shown inside a conclude/tally modal when the election's quorum is unmet. The parent keeps the
// checkbox in `acknowledged` (see useQuorumShortfall) and sends it as `confirm_without_quorum`.
defineProps<{
  idPrefix: string;
  stats: ElectionTurnoutStats;
  // What the manager is about to do, as it follows "Confirm that you want to ...".
  action: string;
  consequence: string;
}>();

const acknowledged = defineModel<boolean>({ required: true });
</script>

<template>
  <div class="alert alert-warning mb-3" role="alert">
    <strong>Quorum not met:</strong>
    {{ stats.participating_voter_count }} of {{ stats.required_participating_voter_count }}
    required {{ plural(stats.required_participating_voter_count, "voter has", "voters have") }} participated. {{ consequence }}
    <div class="form-check mt-2 mb-0">
      <input :id="`${idPrefix}-confirm-without-quorum`" v-model="acknowledged" type="checkbox" class="form-check-input">
      <label class="form-check-label" :for="`${idPrefix}-confirm-without-quorum`">
        I confirm that I want to {{ action }} without quorum.
      </label>
    </div>
  </div>
</template>
