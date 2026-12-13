<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import ConfirmModal from "../shared/components/ConfirmModal.vue";
import MembershipResponseAnswer from "../shared/components/MembershipResponseAnswer.vue";
import { applyFieldErrors, getJson, postForm } from "../shared/http";
import { formatMembershipTimestamp } from "../shared/dateFormatting";
import { organizationDetailUrl, userProfileUrl } from "../shared/urlTemplates";
import { userLabel } from "../shared/userLabel";
import MembershipNotesCard from "../membership-requests/components/MembershipNotesCard.vue";
import MembershipRequestDetailActions from "../membership-requests/components/MembershipRequestDetailActions.vue";
import {
  buildSendMailUrl,
  inKindDuesSummary,
  isInKindRenewal,
  type MembershipActionSuccessEventDetail,
} from "../membership-requests/types";
import type { MembershipRequestDetailBootstrap, MembershipRequestDetailPayload } from "./types";

const props = defineProps<{
  bootstrap: MembershipRequestDetailBootstrap;
}>();

const payload = ref<MembershipRequestDetailPayload | null>(null);
const error = ref("");
const actionError = ref("");
const isLoading = ref(false);
const isSubmitting = ref(false);
const isReopening = ref(false);
const actionMessage = ref("");
// Why the last committee action could not hand over to Send Mail for its custom email.
const actionWarning = ref("");
const rescindConfirmOpen = ref(false);
const isRescinding = ref(false);

const selfServiceForm = computed(() => payload.value?.self_service?.form ?? null);
const statusDisplayMap: Record<string, string> = {
  pending: "Pending",
  approved: "Approved",
  rejected: "Rejected",
  on_hold: "On Hold",
  ignored: "Ignored",
  rescinded: "Rescinded",
};

const statusDisplay = computed(() => {
  const status = payload.value?.request.status ?? "";
  if (!status) {
    return "";
  }
  return statusDisplayMap[status] ?? status.replace(/_/g, " ").replace(/\b\w/g, (char) => char.toUpperCase());
});

const requestedForLabel = computed(() => {
  if (payload.value?.viewer.mode === "self_service" && payload.value.request.requested_for.kind === "organization") {
    return "Organization";
  }
  return "Requested for";
});

const pageTitle = computed(() => {
  const title = `Membership Request #${payload.value?.request.id ?? ""}`;
  return payload.value?.viewer.mode === "self_service" ? `Your ${title}` : title;
});

// Mirrors where the server points the back link: the queue, the requesting organization, or the requester's profile.
const backLinkLabel = computed(() => {
  if (payload.value?.viewer.mode === "committee") {
    return "Back to requests";
  }
  const target = payload.value?.request.requested_for;
  return target?.kind === "organization" && target.organization_id !== null ? "Back to organization" : "Back to profile";
});

const contactUrl = computed(() => {
  const contact = payload.value?.committee?.contact;
  return contact ? buildSendMailUrl(props.bootstrap.sendMailUrl, contact) : "";
});

function actorLabel(): string {
  const actor = payload.value?.request.requested_by;
  return actor ? userLabel(actor.username, actor.full_name) : "";
}

function targetLabel(): string {
  const target = payload.value?.request.requested_for;
  if (!target) {
    return "";
  }
  return target.kind === "organization" ? target.name : userLabel(target.username, target.full_name);
}

function actorUrl(): string {
  const actor = payload.value?.request.requested_by;
  if (!actor?.username || actor.deleted) {
    return "";
  }
  return userProfileUrl(actor.username);
}

function targetUrl(): string {
  const target = payload.value?.request.requested_for;
  if (!target || target.deleted) {
    return "";
  }
  if (target.kind === "organization") {
    if (target.organization_id === null) {
      return "";
    }
    return organizationDetailUrl(target.organization_id);
  }
  if (!target.username) {
    return "";
  }
  return userProfileUrl(target.username);
}

async function load(): Promise<void> {
  isLoading.value = true;
  error.value = "";
  actionError.value = "";
  try {
    payload.value = await getJson<MembershipRequestDetailPayload>(props.bootstrap.apiUrl);
  } catch {
    error.value = "Unable to load membership request details right now.";
  } finally {
    isLoading.value = false;
  }
}

async function onCommitteeActionSuccess(detail: MembershipActionSuccessEventDetail): Promise<void> {
  actionWarning.value = detail.payload?.warning ?? "";
  await load();
}

async function reopenIgnoredRequest(): Promise<void> {
  const reopenUrl = props.bootstrap.reopenUrl;
  if (!reopenUrl || isReopening.value) {
    return;
  }

  isReopening.value = true;
  actionError.value = "";
  const result = await postForm(reopenUrl, new FormData(), "Unable to reopen membership request right now.");
  isReopening.value = false;
  if (!result.ok) {
    actionError.value = "Unable to reopen membership request right now.";
    return;
  }
  await load();
}

async function rescindRequest(): Promise<void> {
  if (isRescinding.value) {
    return;
  }

  isRescinding.value = true;
  actionError.value = "";
  actionMessage.value = "";
  const result = await postForm(
    props.bootstrap.rescindUrl,
    new FormData(),
    "Unable to rescind membership request right now.",
  );
  isRescinding.value = false;
  rescindConfirmOpen.value = false;
  if (!result.ok) {
    actionError.value = result.error;
    return;
  }
  await load();
  actionMessage.value = "Your request has been rescinded.";
}

async function resubmitRequest(): Promise<void> {
  const form = selfServiceForm.value;
  if (!form || isSubmitting.value) {
    return;
  }

  isSubmitting.value = true;
  actionMessage.value = "";
  const body = new FormData();
  for (const field of form.fields) {
    body.append(field.name, field.value ?? "");
  }
  const result = await postForm(props.bootstrap.resubmitUrl, body, "Failed to submit request update.");
  isSubmitting.value = false;
  if (!result.ok) {
    const formErrors = applyFieldErrors(form.fields, result.errors);
    form.non_field_errors = result.error ? [result.error, ...formErrors] : formErrors;
    return;
  }
  await load();
  actionMessage.value = "Your request has been resubmitted for review.";
}

onMounted(async () => {
  await load();
});
</script>

<template>
  <div data-membership-request-detail-vue-root>
    <div v-if="error" class="text-muted mb-3">{{ error }}</div>
    <div v-else-if="isLoading && !payload" class="text-muted mb-3">Loading membership request details...</div>
    <template v-else-if="payload">
      <div v-if="actionError" class="alert alert-danger" role="alert">{{ actionError }}</div>
      <div v-if="actionMessage" class="alert alert-success" role="status">{{ actionMessage }}</div>
      <div v-if="actionWarning" class="alert alert-warning" role="status">{{ actionWarning }}</div>
      <div class="d-flex align-items-center justify-content-between flex-wrap mb-3" style="gap: .5rem;">
        <h1 class="m-0">{{ pageTitle }}</h1>
        <div class="d-flex align-items-center" style="gap: .5rem;">
          <a
            v-if="contactUrl"
            :href="contactUrl"
            class="btn btn-sm btn-outline-primary"
          >Contact</a>
          <a
            :href="bootstrap.backLinkUrl"
            class="btn btn-sm btn-outline-secondary"
          >{{ backLinkLabel }}</a>
        </div>
      </div>

      <div class="card" data-test="request-card">
        <div class="card-body">
          <dl class="row mb-0">
            <dt class="col-sm-3">Status</dt>
            <dd class="col-sm-9">{{ statusDisplay }}</dd>

            <dt class="col-sm-3">Requested at</dt>
            <dd class="col-sm-9">{{ formatMembershipTimestamp(payload.request.requested_at) }}</dd>

            <template v-if="payload.request.requested_by.show">
              <dt class="col-sm-3">Requested by</dt>
              <dd class="col-sm-9">
                <a v-if="actorUrl()" :href="actorUrl()">{{ actorLabel() }}</a>
                <template v-else>{{ actorLabel() }}</template>
                <span v-if="payload.request.requested_by.deleted" class="text-muted"> (deleted)</span>
              </dd>
            </template>

            <template v-if="payload.request.requested_for.show">
              <dt class="col-sm-3">{{ requestedForLabel }}</dt>
              <dd class="col-sm-9">
                <a v-if="targetUrl()" :href="targetUrl()">{{ targetLabel() }}</a>
                <template v-else>{{ targetLabel() }}</template>
                <span v-if="payload.request.requested_for.deleted" class="text-muted"> (deleted)</span>
              </dd>
            </template>

            <dt class="col-sm-3">Type</dt>
            <dd class="col-sm-9">
              {{ payload.request.membership_type.name }}
              <span
                v-if="isInKindRenewal(payload.committee?.dues)"
                class="badge text-bg-info ms-1"
                data-membership-request-dues
                :title="inKindDuesSummary(payload.committee.dues)"
              >In-kind</span>
            </dd>
          </dl>

          <template v-if="payload.request.responses.length">
            <hr>
            <h6 class="text-muted">Request responses</h6>
            <dl class="row mb-0">
              <template v-for="responseRow in payload.request.responses" :key="responseRow.question">
                <dt class="col-sm-3">{{ responseRow.question }}</dt>
                <dd class="col-sm-9"><MembershipResponseAnswer :segments="responseRow.segments" /></dd>
              </template>
            </dl>
          </template>

          <template v-if="payload.self_service">
            <template v-if="payload.self_service.can_resubmit && payload.self_service.committee_email">
              <hr>
              <div class="callout callout-danger">
                We sent you an email
                <template v-if="payload.self_service.user_email">
                  to <strong>{{ payload.self_service.user_email }}</strong>
                </template>
                asking for clarifications.
                If you have questions, email us at
                <a :href="`mailto:${payload.self_service.committee_email}`">{{ payload.self_service.committee_email }}</a>.
              </div>
            </template>

            <template v-if="payload.self_service.form">
              <hr>
              <p>Please update your request below and submit it to resume review.</p>
              <form @submit.prevent="resubmitRequest">
                <div v-if="payload.self_service.form.non_field_errors.length" class="alert alert-danger" role="alert">
                  <div v-for="formError in payload.self_service.form.non_field_errors" :key="formError">{{ formError }}</div>
                </div>

                <div v-for="field in payload.self_service.form.fields" :key="field.name" class="mb-3">
                  <label :for="field.name" class="form-label">{{ field.label }}</label>
                  <textarea
                    v-if="field.widget === 'textarea'"
                    :id="field.name"
                    :name="field.name"
                    class="form-control"
                    :disabled="field.disabled"
                    :required="field.required"
                    v-model="field.value"
                  />
                  <input
                    v-else
                    :id="field.name"
                    :name="field.name"
                    type="text"
                    class="form-control"
                    :disabled="field.disabled"
                    :required="field.required"
                    v-model="field.value"
                  >
                  <small v-if="field.help_text" class="form-text text-muted">{{ field.help_text }}</small>
                  <div v-for="fieldError in field.errors" :key="fieldError" class="invalid-feedback d-block">{{ fieldError }}</div>
                </div>

                <button type="submit" class="btn btn-success" :disabled="isSubmitting">Submit request</button>
              </form>
            </template>

            <template v-if="payload.self_service.can_rescind && bootstrap.rescindUrl">
              <hr>
              <button
                type="button"
                class="btn btn-outline-danger"
                data-test="rescind-request"
                title="Cancel your membership request"
                @click="rescindConfirmOpen = true"
              >Rescind request</button>

              <ConfirmModal
                v-if="rescindConfirmOpen"
                id="rescind-confirm-modal"
                title="Rescind membership request?"
                confirm-label="Rescind request"
                confirm-test-id="confirm-rescind"
                :busy="isRescinding"
                @confirm="rescindRequest"
                @close="rescindConfirmOpen = false"
              >
                Are you sure you want to rescind this <strong>membership request</strong>? This action cannot be undone.
              </ConfirmModal>
            </template>
          </template>
        </div>
      </div>

      <div v-if="payload.viewer.mode === 'committee'" class="card mt-3" data-test="committee-card">
        <div class="card-header">
          Membership Committee
        </div>
        <div class="card-body">
          <template v-if="payload.committee?.compliance_warning">
            <div class="alert alert-warning" role="alert">
              <strong>Compliance warning:</strong>
              This user's declared country, {{ payload.committee.compliance_warning.country_label }}, is on the list of embargoed countries.
            </div>
          </template>

          <MembershipNotesCard
            :request-id="payload.request.id"
            :summary-url="bootstrap.noteSummaryUrl"
            :detail-url="bootstrap.noteDetailUrl"
            :add-url="bootstrap.noteAddUrl"
            :can-write="bootstrap.notesCanWrite"
            :initial-open="true"
          />

          <template v-if="payload.committee?.actions">
            <hr>
            <MembershipRequestDetailActions
              :request-id="payload.request.id"
              :request-status="payload.request.status"
              :membership-type-name="payload.request.membership_type.name"
              :request-target="targetLabel()"
              :approve-url="bootstrap.approveUrl"
              :approve-on-hold-url="bootstrap.approveOnHoldUrl"
              :reject-url="bootstrap.rejectUrl"
              :rfi-url="bootstrap.rfiUrl"
              :ignore-url="bootstrap.ignoreUrl"
              :send-mail-url="bootstrap.sendMailUrl"
              :can-request-info="payload.committee.actions.can_request_info"
              :show-on-hold-approve="payload.committee.actions.show_on_hold_approve"
              :dues="payload.committee.actions.can_set_dues ? payload.committee.dues : null"
              @action-success="onCommitteeActionSuccess"
            />
          </template>

          <template v-if="payload.committee?.reopen.show">
            <hr>
            <button
              type="button"
              class="btn btn-sm btn-outline-secondary"
              data-test="reopen-request"
              :disabled="isReopening"
              @click="reopenIgnoredRequest"
            >Reopen</button>
          </template>
        </div>
      </div>
    </template>
  </div>
</template>