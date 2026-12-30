<script setup lang="ts">
import { ref } from "vue";

import type { MembershipActionSuccessEventDetail, MembershipRequestActionIntent, MembershipRequestDues } from "../types";
import MembershipRequestActionModal from "./MembershipRequestActionModal.vue";

const props = defineProps<{
  requestId: number;
  requestStatus: string;
  membershipTypeName: string;
  requestTarget: string;
  requestTargetName?: string;
  embargoedCountryCode?: string;
  approveUrl: string;
  approveOnHoldUrl: string;
  rejectUrl: string;
  rfiUrl: string;
  ignoreUrl: string;
  // Send Mail, for actions taken with a custom email instead of the standard one; unset without permission to send mail.
  sendMailUrl?: string;
  showOnHoldApprove: boolean;
  // Only for approvers who may set dues.
  dues?: MembershipRequestDues | null;
}>();

const emit = defineEmits<{
  (event: "action-success", payload: MembershipActionSuccessEventDetail): void;
}>();

const activeAction = ref<MembershipRequestActionIntent | null>(null);

function openAction(
  actionKind: MembershipRequestActionIntent["actionKind"],
  actionUrl: string,
  // Only actions that send an email can swap it for a custom one.
  sendsEmail = false,
): void {
  activeAction.value = {
    requestId: props.requestId,
    requestStatus: props.requestStatus,
    actionKind,
    actionUrl,
    requestTarget: props.requestTarget,
    requestTargetName: props.requestTargetName,
    embargoedCountryCode: props.embargoedCountryCode,
    membershipType: props.membershipTypeName,
    ...(sendsEmail && props.sendMailUrl ? { sendMailUrl: props.sendMailUrl } : {}),
    ...(actionKind === "approve" && props.dues ? { dues: props.dues } : {}),
  };
}

function closeActionModal(): void {
  activeAction.value = null;
}

function onActionSuccess(payload: MembershipActionSuccessEventDetail): void {
  closeActionModal();
  emit("action-success", payload);
}
</script>

<template>
  <div class="membership-request-actions membership-request-actions--detail">
    <button
      v-if="requestStatus === 'pending'"
      type="button"
      class="btn btn-sm btn-success"
      title="Approve this request"
      aria-label="Approve"
      @click="openAction('approve', approveUrl, true)"
    >Approve</button>

    <button
      v-if="requestStatus === 'on_hold' && showOnHoldApprove"
      type="button"
      class="btn btn-sm btn-success"
      title="Approve this on-hold request with committee override"
      aria-label="Approve"
      @click="openAction('approve_on_hold', approveOnHoldUrl)"
    >Approve</button>

    <button
      v-if="requestStatus === 'pending' || requestStatus === 'on_hold'"
      type="button"
      class="btn btn-sm btn-danger"
      title="Reject this request"
      aria-label="Reject"
      @click="openAction('reject', rejectUrl, true)"
    >Reject</button>

    <button
      v-if="requestStatus === 'pending'"
      type="button"
      class="btn btn-sm btn-outline-primary"
      title="Request information and put on hold"
      aria-label="Ask for info"
      @click="openAction('rfi', rfiUrl, true)"
    >Ask for info</button>

    <button
      v-if="requestStatus === 'pending' || requestStatus === 'on_hold'"
      type="button"
      class="btn btn-sm btn-outline-secondary"
      title="Ignore this request"
      aria-label="Ignore"
      @click="openAction('ignore', ignoreUrl)"
    >Ignore</button>

    <MembershipRequestActionModal
      :action="activeAction"
      @close="closeActionModal"
      @success="onActionSuccess"
    />
  </div>
</template>
