<script setup lang="ts">
// One active membership in a MembershipCard list, shared by the user profile and the
// organization page: the summary on the left, the page's own actions on the right and
// the committee's edit/terminate dialog. Each page passes its own description and
// expiry wording, and adds extra lines through the `details` slot.
import { computed, ref } from "vue";

import { formatUtcDate } from "../dateFormatting";
import MembershipManageModal from "./MembershipManageModal.vue";

// The membership panel's wire shapes (core/membership_payloads.py), shared by both pages.
export interface MembershipTypeData {
  name: string;
  code: string;
  description: string;
  annual_dues_usd: number;
}

export interface MembershipEntryData {
  kind: "membership";
  key: string;
  id: number;
  request_id: number | null;
  membership_type: MembershipTypeData;
  created_at: string | null;
  expires_at: string;
  is_expiring_soon: boolean;
  can_renew: boolean;
  renewal_membership_type_code: string;
  can_request_tier_change: boolean;
  tier_change_membership_type_code: string;
  can_manage: boolean;
}

// MembershipManageModal's props that are not already the membership's own.
export interface MembershipEntryManagement {
  modalId: string;
  targetName: string;
  targetNoun: string;
  duesUsd?: number | null;
  updateUrl: string;
  terminateUrl: string;
}

const props = defineProps<{
  membershipType: { name: string; annual_dues_usd: number };
  description: string;
  createdAt: string | null;
  expiresAt: string | null;
  isExpiringSoon: boolean;
  expiresLabel: string;
  // Null when the viewer cannot manage this membership.
  management: MembershipEntryManagement | null;
}>();

const emit = defineEmits<{
  // A membership was edited or terminated; the page reloads its data.
  membershipChanged: [message: string];
}>();

const isManaging = ref(false);
const memberSince = computed(() => formatUtcDate(props.createdAt));

function onDone(message: string): void {
  isManaging.value = false;
  emit("membershipChanged", message);
}
</script>

<template>
  <li class="list-group-item d-flex justify-content-between align-items-center">
    <div>
      <div class="fw-bold">{{ membershipType.name }}</div>
      <div v-if="description" class="text-muted small">{{ description }}</div>
      <div v-if="memberSince" class="text-muted small">Member since {{ memberSince }}</div>
      <div v-if="expiresLabel" class="small" :class="isExpiringSoon ? 'text-danger' : 'text-muted'">
        <i v-if="isExpiringSoon" class="fas fa-exclamation-triangle me-1" />
        Expires {{ expiresLabel }}
      </div>
      <slot name="details" />
    </div>

    <slot name="actions" :open-management="() => (isManaging = true)" />

    <!-- Page-specific dialogs. -->
    <slot />

    <MembershipManageModal
      v-if="management && isManaging"
      v-bind="management"
      :membership-type="membershipType"
      :expires-at="expiresAt"
      :expires-label="expiresLabel"
      @close="isManaging = false"
      @done="onDone"
    />
  </li>
</template>
