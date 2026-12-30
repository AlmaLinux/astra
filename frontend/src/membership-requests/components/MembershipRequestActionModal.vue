<script setup lang="ts">
import { computed, ref, watch } from "vue";

import DuesAmountInput from "../../shared/components/DuesAmountInput.vue";
import FormField from "../../shared/components/FormField.vue";
import GuardedButton from "../../shared/components/GuardedButton.vue";
import VueModal from "../../shared/components/VueModal.vue";
import { countryDisplayName } from "../../shared/countryName";
import { postForm, postJson } from "../../shared/http";
import { duesAmountError } from "../../shared/membershipPresentation";
import type {
  BulkActionResponse,
  MembershipActionSuccessEventDetail,
  MembershipRequestActionIntent,
  MembershipRequestCustomEmailResponse,
} from "../types";
import { buildSendMailUrl, bulkResultSuccess, bulkResultWarning, inKindDuesSummary } from "../types";

const REJECT_PRESETS: Array<{ label: string; value: string }> = [
  {
    label: "No answer to our question",
    value: "We were unable to complete the approval process because we did not receive the additional information requested during our review.",
  },
  {
    label: "Embargoed country",
    value: "This decision is due to legal requirements that currently prevent the AlmaLinux OS Foundation from approving applications from certain countries.",
  },
];

const RFI_PRESETS: Array<{ label: string; value: string }> = [
  {
    label: "More details",
    value: "Please provide additional details about your involvement with the AlmaLinux community, including any contributions, participation, or other relevant activities.",
  },
  {
    label: "Incomplete Mirror PR",
    value: "Please review the status of your mirror pull request and address any outstanding issues so we can continue our review.",
  },
];

const props = defineProps<{
  action: MembershipRequestActionIntent | null;
}>();

const emit = defineEmits<{
  (event: "close"): void;
  (event: "success", payload: MembershipActionSuccessEventDetail): void;
}>();

const message = ref("");
const selectedPreset = ref("");
const error = ref("");
const isSubmitting = ref(false);
// Digits, or "" for the standard price.
const duesInput = ref("");
const duesReason = ref("");
const embargoChecked = ref(false);

// The embargoed country this approval has to be confirmed for, "" for any other action.
const embargoedCountry = computed(() => {
  const action = props.action;
  return action?.actionKind === "approve" || action?.actionKind === "approve_on_hold"
    ? countryDisplayName(action.embargoedCountryCode ?? "")
    : "";
});

const showsDues = computed(() => props.action?.actionKind === "approve" && Boolean(props.action.dues));

// What the sponsor would pay: the amount entered, or the standard price when empty.
const enteredDuesUsd = computed(() => {
  const dues = props.action?.dues;
  if (!dues) {
    return null;
  }
  return duesInput.value === "" ? dues.default_usd : Number(duesInput.value);
});

// Without a committee decision approval keeps a renewal's waiver, otherwise the standard price.
const carriedDuesUsd = computed(() => {
  const dues = props.action?.dues;
  return dues ? dues.current_usd ?? dues.default_usd : null;
});

const duesChanged = computed(() => showsDues.value && enteredDuesUsd.value !== carriedDuesUsd.value);

watch(
  () => props.action,
  () => {
    message.value = "";
    selectedPreset.value = "";
    error.value = "";
    isSubmitting.value = false;
    duesInput.value = props.action?.dues?.current_usd?.toString() ?? "";
    duesReason.value = "";
    embargoChecked.value = false;
  },
  { immediate: true },
);

const isOpen = computed(() => props.action !== null);

const isBulkAction = computed(() => (props.action?.bulkRequestIds?.length ?? 0) > 1);

const modalTitle = computed(() => {
  if (!props.action) {
    return "";
  }

  if (isBulkAction.value && props.action.actionKind === "approve_on_hold") {
    return `Approve ${props.action.bulkRequestIds?.length} selected requests`;
  }

  if (props.action.actionKind === "approve") {
    return `Approve ${props.action.membershipType} request`;
  }
  if (props.action.actionKind === "approve_on_hold") {
    return `Approve ${props.action.membershipType} request`;
  }
  if (props.action.actionKind === "reject") {
    return `Reject ${props.action.membershipType} request`;
  }
  if (props.action.actionKind === "rfi") {
    return `Request information for ${props.action.membershipType} request`;
  }
  return `Ignore ${props.action.membershipType} request`;
});

const submitLabel = computed(() => {
  if (!props.action) {
    return "Submit";
  }
  if (props.action.actionKind === "rfi") {
    return "Send question";
  }
  if (props.action.actionKind === "reject") {
    return "Reject";
  }
  if (props.action.actionKind === "ignore") {
    return "Ignore";
  }
  return "Approve";
});

const customEmailLabel = computed(() => {
  if (!props.action?.sendMailUrl || isBulkAction.value) {
    return "";
  }
  return props.action.actionKind === "rfi" ? "Send question by custom email" : `${submitLabel.value} and write email`;
});

const submitClass = computed(() => {
  if (!props.action) {
    return "btn btn-primary";
  }
  if (props.action.actionKind === "reject") {
    return "btn btn-danger";
  }
  if (props.action.actionKind === "rfi") {
    return "btn btn-primary";
  }
  if (props.action.actionKind === "ignore") {
    return "btn btn-outline-secondary";
  }
  return "btn btn-success";
});

const presets = computed(() => {
  if (!props.action) {
    return [];
  }
  if (props.action.actionKind === "reject") {
    return REJECT_PRESETS;
  }
  if (props.action.actionKind === "rfi") {
    return RFI_PRESETS;
  }
  return [];
});

const fieldName = computed(() => {
  if (!props.action) {
    return "";
  }
  if (props.action.actionKind === "approve_on_hold") {
    return "justification";
  }
  if (props.action.actionKind === "reject") {
    return "reason";
  }
  if (props.action.actionKind === "rfi") {
    return "rfi_message";
  }
  return "";
});

const fieldLabel = computed(() => {
  if (!props.action) {
    return "";
  }
  if (props.action.actionKind === "approve_on_hold") {
    return "Committee override justification:";
  }
  if (props.action.actionKind === "reject") {
    return "Rejection reason (optional):";
  }
  if (props.action.actionKind === "rfi") {
    return "Your question:";
  }
  return "";
});

const helpText = computed(() => {
  if (!props.action) {
    return "";
  }
  if (props.action.actionKind === "approve_on_hold") {
    return "Required for this committee override approval. This note is stored in the membership request audit trail.";
  }
  if (props.action.actionKind === "rfi") {
    return props.action.sendMailUrl
      ? "Sending it puts the request on hold. Optional with a custom email, which you write next."
      : "Sending it puts the request on hold.";
  }
  return "";
});

// Shown above the box, to be read before writing: a whole email would arrive inside another one.
const emailHint = computed(() => {
  const written = { rfi: "question", reject: "reason" }[props.action?.actionKind as string];
  return written
    ? `Write only the ${written}. It is inserted into an email that already has a greeting, an introduction and a signature, so don't add your own.`
    : "";
});

const requiresMessage = computed(() => {
  if (!props.action) {
    return false;
  }
  return props.action.actionKind === "approve_on_hold" || props.action.actionKind === "rfi";
});

const supportsTextarea = computed(() => {
  if (!props.action) {
    return false;
  }
  return props.action.actionKind === "approve_on_hold" || props.action.actionKind === "reject" || props.action.actionKind === "rfi";
});

const bodyText = computed(() => {
  if (!props.action) {
    return "";
  }
  if (props.action.actionKind === "ignore") {
    return `Ignore ${props.action.membershipType} request from ${props.action.requestTarget}? This does not approve the membership, nor does it notify the user.`;
  }
  return "";
});

const currentDiscountText = computed(() => {
  const dues = props.action?.dues;
  if (!dues || dues.current_usd === null) {
    return "";
  }
  return `${inKindDuesSummary(dues)} under an in-kind agreement, which renewing keeps. Confirm the agreement is still valid.`;
});

// Why the action can't be submitted yet, or "" when it can. A custom question email is written in
// Send Mail, so only the standard one needs the message here (the server applies the same rule).
function blockedReasonFor(customEmail: boolean): string {
  const messageRequired = requiresMessage.value && !(customEmail && props.action?.actionKind === "rfi");
  if (messageRequired && !message.value.trim()) {
    return props.action?.actionKind === "rfi" ? "Enter your question first." : "Enter a justification for the override first.";
  }
  const dues = props.action?.dues;
  const duesError = showsDues.value && dues ? duesAmountError(duesInput.value, dues.default_usd) : "";
  if (duesError) {
    return duesError;
  }
  if (duesChanged.value && !duesReason.value.trim()) {
    return "Give a reason for the dues change first.";
  }
  if (embargoedCountry.value && !embargoChecked.value) {
    return "Confirm that you checked the embargo first.";
  }
  return "";
}

const blockedReason = computed(() => blockedReasonFor(false));
const customEmailBlockedReason = computed(() => blockedReasonFor(true));

function onPresetChange(): void {
  message.value = selectedPreset.value;
}

function buildRequestBody(trimmedMessage: string, customEmail = false): FormData {
  const formData = new FormData();

  // A custom email is written in Send Mail, so an empty message is left out rather than refused.
  if (fieldName.value && (trimmedMessage || (requiresMessage.value && !customEmail))) {
    formData.append(fieldName.value, trimmedMessage);
  }
  if (customEmail) {
    formData.append("custom_email", "1");
  }
  if (embargoedCountry.value && embargoChecked.value) {
    formData.append("embargo_confirmed", "1");
  }
  // Unchanged dues are left to the server, which carries a renewal's waiver.
  if (duesChanged.value) {
    formData.append("dues_usd", String(enteredDuesUsd.value));
    formData.append("dues_reason", duesReason.value.trim());
  }

  return formData;
}

// The server performs the action without emailing and answers with what Send Mail needs to
// open pre-filled with the usual template, for the committee to edit.
async function submitCustomEmail(): Promise<void> {
  const action = props.action;
  if (!action?.sendMailUrl || isSubmitting.value || customEmailBlockedReason.value) {
    return;
  }

  error.value = "";
  isSubmitting.value = true;
  const result = await postForm<MembershipRequestCustomEmailResponse>(
    action.actionUrl,
    buildRequestBody(message.value.trim(), true),
    "Failed to process request.",
  );
  if (!result.ok || result.data === null) {
    isSubmitting.value = false;
    error.value = result.error;
    return;
  }
  if (result.data.send_mail) {
    // Stays busy: the page is about to leave.
    window.location.assign(buildSendMailUrl(action.sendMailUrl, result.data.send_mail));
    return;
  }
  isSubmitting.value = false;
  emit("success", {
    actionUrl: action.actionUrl,
    requestStatus: action.requestStatus,
    actionKind: action.actionKind,
    payload: result.data,
    action,
  });
  emit("close");
}

async function submitAction(): Promise<void> {
  if (!props.action || isSubmitting.value || blockedReason.value) {
    return;
  }

  error.value = "";
  isSubmitting.value = true;

  const trimmedMessage = message.value.trim();
  const bulkRequestIds = props.action.bulkRequestIds;
  let payload: MembershipRequestCustomEmailResponse | null;
  let bulkSuccess: string | undefined;
  if (bulkRequestIds) {
    const result = await postJson<BulkActionResponse>(
      props.action.actionUrl,
      {
        bulk_scope: "on_hold",
        bulk_action: "approve",
        selected: bulkRequestIds,
        justification: trimmedMessage,
      },
      "Failed to process request.",
    );
    if (!result.ok || result.data === null) {
      isSubmitting.value = false;
      error.value = result.error;
      return;
    }
    // The server carries on past failures, so the page refreshes its tables and reports them.
    payload = { warning: bulkResultWarning("approve", bulkRequestIds.length, result.data, props.action.bulkRequestNames) };
    bulkSuccess = bulkResultSuccess("approve", bulkRequestIds.length, result.data);
  } else {
    const result = await postForm<MembershipRequestCustomEmailResponse>(props.action.actionUrl, buildRequestBody(trimmedMessage), "Failed to process request.");
    if (!result.ok) {
      isSubmitting.value = false;
      error.value = result.error;
      return;
    }
    payload = result.data;
  }
  isSubmitting.value = false;

  emit("success", {
    actionUrl: props.action.actionUrl,
    requestStatus: props.action.requestStatus,
    actionKind: props.action.actionKind,
    payload,
    bulkSuccess,
    action: props.action,
  });
  emit("close");
}
</script>

<template>
  <VueModal
    v-if="isOpen"
    :title="modalTitle"
    :dismissible="!isSubmitting"
    dialog-style="text-align: left;"
    footer-class="justify-content-between"
    @close="emit('close')"
  >
    <div v-if="embargoedCountry" class="alert alert-warning" role="alert">
      <strong>Compliance warning:</strong>
      the declared country of residence, {{ embargoedCountry }}, is on the list of embargoed countries.
    </div>

    <p v-if="action?.actionKind === 'approve'">
      Approve the {{ action.membershipType }} request #{{ action.requestId }} from
      <strong>{{ action.requestTargetLabel || action.requestTarget }}</strong>?
    </p>
    <div v-else class="alert alert-light border py-2 px-3 small" role="note">
      <div>Confirming action for:</div>
      <template v-if="isBulkAction">
        <div><strong>{{ action?.bulkRequestIds?.length }}</strong> selected requests</div>
      </template>
      <template v-else>
        <div>Request #<strong>{{ action?.requestId }}</strong></div>
        <div>Requested for <strong>{{ action?.requestTarget }}</strong></div>
        <div>Membership type <strong>{{ action?.membershipType }}</strong></div>
      </template>
    </div>

    <div v-if="bodyText" class="mb-3">{{ bodyText }}</div>

    <div v-if="showsDues && action?.dues" class="mb-3">
      <div v-if="currentDiscountText" class="alert alert-info py-2 px-3 small" role="note">{{ currentDiscountText }}</div>
      <DuesAmountInput
        id="membership-request-action-dues"
        v-model="duesInput"
        :default-usd="action.dues.default_usd"
      />
      <FormField v-if="duesChanged" class="mb-0" label="Reason for the dues change" input-id="membership-request-action-dues-reason" required>
        <textarea
          id="membership-request-action-dues-reason"
          v-model="duesReason"
          class="form-control"
          rows="2"
          placeholder="E.g. the in-kind agreement this reflects"
          required
        />
      </FormField>
    </div>

    <div v-if="supportsTextarea" class="mb-3">
      <FormField
        v-if="presets.length"
        label="Quick responses"
        input-id="membership-request-action-preset"
        help-text="Selecting a preset will copy it into the box below. You can still edit it."
      >
        <select
          id="membership-request-action-preset"
          v-model="selectedPreset"
          class="form-select"
          @change="onPresetChange"
        >
          <option value="">Choose a preset (optional)</option>
          <option v-for="preset in presets" :key="preset.label" :value="preset.value">{{ preset.label }}</option>
        </select>
      </FormField>

      <p v-if="emailHint" id="membership-request-action-email-hint" class="mb-2">{{ emailHint }}</p>
      <FormField class="mb-0" :label="fieldLabel" input-id="membership-request-action-text" :required="requiresMessage">
        <textarea
          id="membership-request-action-text"
          v-model="message"
          class="form-control"
          rows="4"
          :aria-describedby="emailHint ? 'membership-request-action-email-hint' : undefined"
          :required="requiresMessage"
        />
      </FormField>
      <div v-if="helpText" class="text-muted small mt-2">{{ helpText }}</div>
    </div>

    <div v-if="embargoedCountry" class="form-check mb-3">
      <input
        id="membership-request-action-embargo"
        v-model="embargoChecked"
        type="checkbox"
        class="form-check-input embargo-check"
      >
      <label class="form-check-label" for="membership-request-action-embargo">I have checked this with the committee</label>
    </div>

    <div v-if="error" class="alert alert-danger py-2 px-3 mb-0" role="alert">{{ error }}</div>
    <template #footer>
      <button type="button" class="btn btn-secondary" :disabled="isSubmitting" @click="emit('close')">Cancel</button>
      <div class="d-flex flex-wrap justify-content-end" style="gap: .5rem;">
        <GuardedButton
          v-if="customEmailLabel"
          type="button"
          class="btn btn-outline-secondary"
          :blocked-reason="customEmailBlockedReason"
          :busy="isSubmitting"
          title="Skip the standard email and write a custom one in Send Mail"
          @click="submitCustomEmail"
        >{{ customEmailLabel }}</GuardedButton>
        <GuardedButton
          type="button"
          :class="submitClass"
          :blocked-reason="blockedReason"
          :busy="isSubmitting"
          :title="submitLabel"
          @click="submitAction"
        >{{ submitLabel }}</GuardedButton>
      </div>
    </template>
  </VueModal>
</template>
