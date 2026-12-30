<script setup lang="ts">
// A request that would renew or change a held sponsorship, shown with that membership on the
// organization page and on its representative's profile.
import { computed } from "vue";

import { formatUsd, pendingMembershipBadge } from "../membershipPresentation";
import { membershipRequestDetailUrl } from "../urlTemplates";
import type { MembershipPendingEntry } from "./MembershipPendingItem.vue";

export interface MembershipReplacingEntry extends MembershipPendingEntry {
  // The held membership's tier the request would renew or change; null when nothing is held in its category.
  replaces_membership_type_code: string | null;
  // As in the committee's approve dialog: a non-null current_usd is a discount the renewal would keep.
  dues: { default_usd: number; current_usd: number | null } | null;
}

const props = defineProps<{
  request: MembershipReplacingEntry;
  // Whether the viewer is the one who must answer an on-hold request.
  isOwner: boolean;
}>();

const isRenewal = computed(() => props.request.membership_type.code === props.request.replaces_membership_type_code);
const badge = computed(() => pendingMembershipBadge(props.request.status, props.isOwner));
const url = computed(() => membershipRequestDetailUrl(props.request.request_id));

// What the request costs, following its number.
const duesText = computed(() => {
  const { dues } = props.request;
  if (!dues) {
    return "";
  }
  if (dues.current_usd === null) {
    return `, ${formatUsd(dues.default_usd)}`;
  }
  const kept = dues.current_usd === 0 ? "the dues waived" : `the ${formatUsd(dues.current_usd)} dues`;
  return `, keeps ${kept} if the committee confirms the agreement`;
});
</script>

<template>
  <div
    class="border rounded p-3 d-flex justify-content-between align-items-start"
    style="gap: .5rem;"
    :data-membership-request="request.request_id"
  >
    <div style="min-width: 0;">
      <div class="fw-bold">{{ isRenewal ? "Renewal for another year" : `Change to ${request.membership_type.name}` }}</div>
      <div class="small text-muted">
        <a :href="url">Request #{{ request.request_id }}</a>{{ duesText }}
      </div>
    </div>
    <a :href="url" :class="badge.className">{{ badge.label }}</a>
  </div>
</template>
