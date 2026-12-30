<script setup lang="ts">
import { computed, ref } from "vue";

import { fillUrlTemplate } from "../../shared/urlTemplates";
import type { MembershipRequestActionIntent, MembershipRequestRow, MembershipRequestsBootstrap } from "../types";
import { membershipRequestTargetContext, membershipRequestTargetName, membershipRequestTargetSentenceName } from "../types";

const props = defineProps<{
  row: MembershipRequestRow;
  bootstrap: MembershipRequestsBootstrap;
}>();

const emit = defineEmits<{
  (event: "open-action", value: MembershipRequestActionIntent): void;
}>();

const requester = computed(() => {
  return membershipRequestTargetContext(props.row.target);
});

const menuToggle = ref<HTMLButtonElement | null>(null);

function ignoreRequest(): void {
  // The dialog gives focus back to what had it, and the menu's item is hidden by then.
  menuToggle.value?.focus();
  openAction("ignore", props.bootstrap.ignoreTemplate);
}

function actionUrl(template: string): string {
  return fillUrlTemplate(template, "__request_id__", props.row.request_id);
}

function openAction(
  actionKind: MembershipRequestActionIntent["actionKind"],
  template: string,
  // Only actions that send an email can swap it for a custom one.
  sendsEmail = false,
): void {
  emit("open-action", {
    requestId: props.row.request_id,
    requestStatus: props.row.status,
    actionKind,
    actionUrl: actionUrl(template),
    requestTarget: requester.value,
    requestTargetName: membershipRequestTargetSentenceName(props.row.target),
    requestTargetLabel: membershipRequestTargetName(props.row.target),
    embargoedCountryCode: props.row.embargoed_country_code,
    membershipType: props.row.membership_type.name,
    ...(sendsEmail && props.bootstrap.sendMailUrl ? { sendMailUrl: props.bootstrap.sendMailUrl } : {}),
    ...(actionKind === "approve" && props.bootstrap.canSetDues && props.row.dues ? { dues: props.row.dues } : {}),
  });
}
</script>

<template>
  <div class="membership-request-actions flex-wrap justify-content-end">
    <button
      v-if="row.status === 'pending'"
      type="button"
      class="btn btn-sm btn-success"
      title="Approve this request"
      :aria-label="`Approve request #${row.request_id}`"
      @click="openAction('approve', bootstrap.approveTemplate, true)"
    >Approve</button>
    <button
      v-if="row.status === 'on_hold'"
      type="button"
      class="btn btn-sm btn-success"
      title="Approve this on-hold request with committee override"
      :aria-label="`Approve request #${row.request_id}`"
      @click="openAction('approve_on_hold', bootstrap.approveOnHoldTemplate)"
    >Approve</button>
    <button
      type="button"
      class="btn btn-sm btn-outline-danger"
      title="Reject this request"
      :aria-label="`Reject request #${row.request_id}`"
      @click="openAction('reject', bootstrap.rejectTemplate, true)"
    >Reject</button>
    <button
      v-if="row.status === 'pending'"
      type="button"
      class="btn btn-sm btn-outline-primary"
      title="Request information and put on hold"
      :aria-label="`Ask for info on request #${row.request_id}`"
      @click="openAction('rfi', bootstrap.requestInfoTemplate, true)"
    >Ask for info</button>
    <div class="dropdown">
      <button
        ref="menuToggle"
        type="button"
        class="btn btn-sm btn-outline-secondary"
        data-bs-toggle="dropdown"
        aria-expanded="false"
        title="More actions"
        :aria-label="`More actions for request #${row.request_id}`"
      ><i class="fas fa-ellipsis-h" aria-hidden="true"></i></button>
      <div class="dropdown-menu dropdown-menu-end">
        <button type="button" class="dropdown-item" title="Ignore this request" @click="ignoreRequest">Ignore</button>
      </div>
    </div>
  </div>
</template>