<script setup lang="ts">
import { computed } from "vue";

import VueModal from "../shared/components/VueModal.vue";
import { plural } from "../shared/plural";
import { mailAwaitingDelivery, mailDeliverySummary, mailProgressWarning, type MailProgress } from "./types";

const props = defineProps<{
  progress: MailProgress;
  runningTitle: string;
  finishedTitle: string;
  description: string;
  percent: number;
  finished: boolean;
  failed: boolean;
  continueLabel: string;
  // What one recipient gets, in the singular.
  unit?: string;
}>();

defineEmits<{ continue: [] }>();

const unitLabel = computed(() => plural(props.progress.total, props.unit ?? "email"));
const warning = computed(() => mailProgressWarning(props.progress));
const deliverySummary = computed(() => mailDeliverySummary(props.progress));
const awaitingDelivery = computed(() => mailAwaitingDelivery(props.progress));
</script>

<template>
  <!-- Not dismissible: closing early would leave the delivery untracked; "continue" is the only way out. -->
  <VueModal :title="finished ? finishedTitle : runningTitle" :dismissible="false">
    <p class="mb-2">{{ description }}</p>

    <div class="progress mb-2" style="height: 1.25rem">
      <div
        class="progress-bar"
        :class="{ 'progress-bar-striped progress-bar-animated': !finished, 'bg-success': finished && !failed, 'bg-danger': failed }"
        role="progressbar"
        :aria-label="`${unitLabel} queued`"
        :style="{ width: `${percent}%` }"
        :aria-valuenow="percent"
        aria-valuemin="0"
        aria-valuemax="100"
      >
        {{ percent }}%
      </div>
    </div>

    <p class="small mb-0" data-mail-progress-counts>
      {{ progress.processed }} of {{ progress.total }} {{ unitLabel }} queued
      <span v-if="progress.skipped > 0">&middot; {{ progress.skipped }} skipped (no email address)</span>
      <span v-if="progress.failures > 0" class="text-danger">&middot; {{ progress.failures }} failed to queue</span>
    </p>
    <p v-if="deliverySummary || progress.delivery_failed > 0" class="small mb-0" data-mail-delivery-counts>
      {{ deliverySummary }}
      <span v-if="progress.delivery_failed > 0" class="text-danger"
        ><template v-if="deliverySummary">&middot; </template>{{ progress.delivery_failed }} delivery failed</span
      >
    </p>
    <p v-if="awaitingDelivery && finished" class="small text-muted mb-0">
      Delivery carries on after you continue; it can take a few hours if the mail server is struggling.
    </p>

    <p v-if="warning" class="alert alert-warning mt-3 mb-0" role="alert">{{ warning }}</p>
    <template #footer>
      <button
        data-mail-progress-continue
        type="button"
        class="btn btn-primary"
        :disabled="!finished"
        :aria-disabled="!finished"
        @click="$emit('continue')"
      >
        {{ finished ? continueLabel : "Sending..." }}
      </button>
    </template>
  </VueModal>
</template>
