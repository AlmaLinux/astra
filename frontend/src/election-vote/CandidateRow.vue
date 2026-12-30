<script setup lang="ts">
import { computed, useId } from "vue";

import ExternalLink from "../shared/components/ExternalLink.vue";
import { userLabel } from "../shared/userLabel";

import type { ElectionVoteCandidate } from "./types";

// A candidate on the ballot, ranked or not: the name opens the statement and link, the slot holds the buttons.
const props = defineProps<{
  candidate: ElectionVoteCandidate;
  number?: number;
  open: boolean;
}>();

const emit = defineEmits<{ (event: "toggle"): void }>();

const hasStatement = computed(() => Boolean(props.candidate.description || props.candidate.url));
// Not the candidate's id: a click report may carry it, and it would say whose statement was open.
const panelId = useId();
</script>

<template>
  <div class="list-group-item d-flex flex-wrap align-items-center gap-2">
    <span class="fw-bold flex-shrink-0" style="width: 1.5rem">{{ number }}</span>
    <!-- A zero basis, so that a long name wraps beside the buttons instead of pushing them down. -->
    <div class="flex-grow-1 text-break" style="flex-basis: 0; min-width: 8rem">
      <button
        v-if="hasStatement"
        type="button"
        class="btn btn-link p-0 text-start text-body text-decoration-none fw-bold"
        data-candidate-statement-toggle
        :aria-expanded="open"
        :aria-controls="panelId"
        @click="emit('toggle')"
      >
        <i class="fas fa-fw" :class="open ? 'fa-caret-down' : 'fa-caret-right'" aria-hidden="true"></i>
        {{ userLabel(candidate.username, candidate.full_name) }}
      </button>
      <span v-else class="fw-bold">{{ userLabel(candidate.username, candidate.full_name) }}</span>
    </div>
    <div class="d-flex flex-shrink-0 gap-1">
      <slot />
    </div>
    <div v-if="hasStatement" v-show="open" :id="panelId" class="w-100 small text-muted text-break ps-4">
      <p v-if="candidate.description" class="mb-1" style="white-space: pre-line">{{ candidate.description }}</p>
      <!-- A new tab: following the link here would lose the ranking. -->
      <p v-if="candidate.url" class="mb-0"><ExternalLink :url="candidate.url" new-tab /></p>
    </div>
  </div>
</template>
