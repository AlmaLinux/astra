<script setup lang="ts">
import MembershipNotesCard from "../../membership-requests/components/MembershipNotesCard.vue";

export interface MembershipCardNotes {
  summaryUrl: string;
  detailUrl: string;
  addUrl: string;
  canWrite: boolean;
  targetType: string;
  target: string;
}

withDefaults(
  defineProps<{
    title?: string;
    notes?: MembershipCardNotes | null;
  }>(),
  {
    title: "Membership",
    notes: null,
  },
);
</script>

<template>
  <ul class="list-group mb-3" data-membership-card-root>
    <li class="list-group-item d-flex justify-content-between align-items-center">
      <h3 class="card-title mb-0">{{ title }}</h3>
      <div v-if="$slots.actions" class="d-flex align-items-center flex-wrap" style="gap: .5rem;">
        <slot name="actions" />
      </div>
    </li>

    <slot />

    <li v-if="notes" class="list-group-item p-0">
      <MembershipNotesCard
        :request-id="0"
        :summary-url="notes.summaryUrl"
        :detail-url="notes.detailUrl"
        :add-url="notes.addUrl"
        :can-write="notes.canWrite"
        :target-type="notes.targetType"
        :target="notes.target"
        :initial-open="false"
      />
    </li>
  </ul>
</template>