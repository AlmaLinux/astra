<script setup lang="ts">
import { plural } from "../shared/plural";
import type { ElectionTurnoutStats } from "./types";

defineProps<{ stats: ElectionTurnoutStats }>();
</script>

<template>
  <div class="mb-3 text-muted">
    Quorum:
    <template v-if="stats.quorum_required">
      {{ stats.required_participating_voter_count }} {{ plural(stats.required_participating_voter_count, "voter") }} and
      {{ stats.required_participating_vote_weight_total }} vote weight
      ({{ stats.quorum_percent }}%)
      <span v-if="stats.quorum_met" class="ms-1 badge text-bg-success">met</span>
      <span v-else class="ms-1 badge text-bg-danger">not met</span>
    </template>
    <template v-else>not required</template>
  </div>

  <div class="mb-2">
    <strong>Number of unique voters</strong>
    &mdash;
    {{ stats.participating_voter_count }} / {{ stats.eligible_voter_count }} ({{ stats.participating_voter_percent }}%)
  </div>
  <div class="progress mb-2">
    <div
      class="progress-bar bg-success"
      role="progressbar"
      aria-label="Number of unique voters"
      :aria-valuenow="stats.participating_voter_count"
      aria-valuemin="0"
      :aria-valuemax="stats.eligible_voter_count"
      :style="{ width: `${stats.participating_voter_percent}%` }"
    >
      <span class="visually-hidden">{{ stats.participating_voter_percent }}% Complete</span>
    </div>
  </div>

  <div class="mb-2">
    <strong>Votes cast</strong>
    &mdash;
    {{ stats.participating_vote_weight_total }} / {{ stats.eligible_vote_weight_total }} ({{ stats.participating_vote_weight_percent }}%)
  </div>
  <div class="progress mb-0">
    <div
      class="progress-bar bg-info"
      role="progressbar"
      aria-label="Votes cast"
      :aria-valuenow="stats.participating_vote_weight_total"
      aria-valuemin="0"
      :aria-valuemax="stats.eligible_vote_weight_total"
      :style="{ width: `${stats.participating_vote_weight_percent}%` }"
    >
      <span class="visually-hidden">{{ stats.participating_vote_weight_percent }}% Complete</span>
    </div>
  </div>
</template>
