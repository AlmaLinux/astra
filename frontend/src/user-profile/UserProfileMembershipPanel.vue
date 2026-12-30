<script setup lang="ts">
import { computed } from "vue";

import MembershipCard, { type MembershipCardNotes } from "../shared/components/MembershipCard.vue";
import MembershipEntryItem, {
  type MembershipEntryData,
  type MembershipEntryManagement,
} from "../shared/components/MembershipEntryItem.vue";
import MembershipPendingItem from "../shared/components/MembershipPendingItem.vue";
import MembershipReplacingRequest from "../shared/components/MembershipReplacingRequest.vue";
import { formatPreciseDateTime, formatUtcDate } from "../shared/dateFormatting";
import { membershipRequestActionUrl, membershipTierClass, membershipTypeDescription } from "../shared/membershipPresentation";
import { fillUrlTemplate, membershipRequestDetailUrl } from "../shared/urlTemplates";
import type { UserProfileMembershipManagementAction, UserProfileMembershipSection } from "./types";

const props = defineProps<{
  membership: UserProfileMembershipSection;
  timezoneName: string;
  membershipHistoryUrlTemplate: string;
  membershipRequestUrl: string;
  membershipManagement: UserProfileMembershipManagementAction;
  membershipNotes: MembershipCardNotes | null;
}>();

const emit = defineEmits<{
  // A membership was edited or terminated; the page reloads the profile.
  membershipChanged: [message: string];
}>();

const notes = computed(() => {
  if (!props.membershipNotes) {
    return null;
  }

  return {
    ...props.membershipNotes,
    targetType: "user",
    target: props.membership.username,
  };
});

function requestDetailUrl(requestId: number | null): string {
  if (requestId === null) {
    return "";
  }

  return membershipRequestDetailUrl(requestId);
}

function historyUrl(username: string): string {
  return fillUrlTemplate(props.membershipHistoryUrlTemplate, "__username__", username);
}

function expiresLabel(entry: MembershipEntryData): string {
  if (entry.is_expiring_soon) {
    return formatPreciseDateTime(entry.expires_at, props.timezoneName);
  }
  return formatUtcDate(entry.expires_at);
}

function management(entry: MembershipEntryData, position: number): MembershipEntryManagement | null {
  if (!entry.can_manage) {
    return null;
  }
  return {
    modalId: `expiry-modal-${position}`,
    targetName: props.membership.username,
    targetNoun: "username",
    updateUrl: fillUrlTemplate(props.membershipManagement.updateUrlTemplate, "__membership_id__", entry.id),
    terminateUrl: fillUrlTemplate(props.membershipManagement.terminateUrlTemplate, "__membership_id__", entry.id),
  };
}
</script>

<template>
  <MembershipCard
    v-if="membership.show_card"
    data-user-profile-membership-root
    :notes="notes"
  >
    <template #actions>
        <a v-if="membership.can_view_history" :href="historyUrl(membership.username)" class="btn btn-sm btn-outline-secondary" title="View membership history">History</a>
        <a v-if="membership.is_owner && membership.can_request_any" :href="props.membershipRequestUrl" class="btn btn-sm btn-outline-primary" title="Request membership">Request membership</a>
    </template>

    <MembershipEntryItem
      v-for="(entry, index) in membership.entries"
      :key="entry.key"
      :membership-type="entry.membership_type"
      :description="membershipTypeDescription(entry.membership_type)"
      :created-at="entry.created_at"
      :expires-at="entry.expires_at"
      :is-expiring-soon="entry.is_expiring_soon"
      :expires-label="expiresLabel(entry)"
      :management="management(entry, index + 1)"
      @membership-changed="emit('membershipChanged', $event)"
    >
      <template #actions="{ openManagement }">
        <div class="d-flex align-items-center justify-content-end flex-wrap" style="gap: .5rem;">
          <component :is="entry.request_id === null ? 'span' : 'a'" :href="requestDetailUrl(entry.request_id) || undefined" :class="membershipTierClass(entry.membership_type.code)">{{ entry.membership_type.name }}</component>
          <a v-if="entry.can_renew" :href="membershipRequestActionUrl(membershipRequestUrl, entry.renewal_membership_type_code)" class="btn btn-sm btn-primary" title="Request renewal for this membership">Request renewal</a>
          <a v-if="entry.can_request_tier_change" :href="membershipRequestActionUrl(membershipRequestUrl, entry.tier_change_membership_type_code)" class="btn btn-sm btn-outline-primary" title="Request a change of tier">Change tier</a>
          <button
            v-if="entry.can_manage"
            type="button"
            class="btn btn-sm btn-outline-secondary"
            title="Edit or terminate this membership"
            @click="openManagement"
          >Edit membership</button>
        </div>
      </template>
    </MembershipEntryItem>

    <li v-if="!membership.entries.length && !membership.pending_entries.length" class="list-group-item text-muted">
      No memberships yet.
      <a v-if="membership.is_owner && membership.can_request_any" :href="props.membershipRequestUrl">Request membership</a>
    </li>

    <template v-for="entry in membership.pending_entries" :key="entry.key">
      <!-- A renewal or tier change of an organization's sponsorship goes with what it replaces. -->
      <li v-if="entry.replaced_membership" class="list-group-item">
        <div class="fw-bold">{{ entry.replaced_membership.membership_type.name }}</div>
        <div class="small text-muted">Organization: {{ entry.organization_name }}</div>
        <div class="small text-muted mb-2">Until {{ formatUtcDate(entry.replaced_membership.expires_at) }}</div>
        <MembershipReplacingRequest
          :request="{ ...entry, replaces_membership_type_code: entry.replaces_membership_type_code ?? null, dues: entry.dues ?? null }"
          :is-owner="membership.is_owner"
        />
      </li>
      <MembershipPendingItem
        v-else
        :entry="entry"
        :description="membershipTypeDescription(entry.membership_type)"
        :request-url="requestDetailUrl(entry.request_id)"
        :is-owner="membership.is_owner"
      />
    </template>
  </MembershipCard>
</template>