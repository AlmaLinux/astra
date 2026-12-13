<script setup lang="ts">
// One pending membership request in a MembershipCard list, shared by the user profile and the
// organization page. Each page passes its own description and adds extra lines through the
// `details` slot.
import { computed } from "vue";

import { pendingMembershipBadge } from "../membershipPresentation";
import type { MembershipTypeData } from "./MembershipEntryItem.vue";

export interface MembershipPendingEntry {
  kind: "pending";
  key: string;
  membership_type: MembershipTypeData;
  request_id: number;
  status: string;
  // The organization a sponsorship request is for, when the page is not that organization's own.
  organization_name: string;
}

const props = defineProps<{
  entry: MembershipPendingEntry;
  description: string;
  requestUrl: string;
  // Whether the viewer is the one who must answer an on-hold request.
  isOwner: boolean;
}>();

const badge = computed(() => pendingMembershipBadge(props.entry.status, props.isOwner));
</script>

<template>
  <li class="list-group-item d-flex justify-content-between align-items-center">
    <div>
      <div class="fw-bold">{{ entry.membership_type.name }}</div>
      <div class="small text-muted">
        <a :href="requestUrl">Request #{{ entry.request_id }}</a>
      </div>
      <div v-if="entry.organization_name" class="small text-muted">Organization: {{ entry.organization_name }}</div>
      <div v-if="description" class="small text-muted">{{ description }}</div>
      <slot name="details" />
    </div>
    <a :href="requestUrl" :class="badge.className">{{ badge.label }}</a>
  </li>
</template>
