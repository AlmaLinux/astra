<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import ConfirmModal from "../shared/components/ConfirmModal.vue";
import FormField from "../shared/components/FormField.vue";
import FormProblemLine from "../shared/components/FormProblemLine.vue";
import MembershipResponseAnswer from "../shared/components/MembershipResponseAnswer.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { applyFieldErrors, getJson, postForm } from "../shared/http";
import { formatUtcDate, formatUtcDateTime } from "../shared/dateFormatting";
import { organizationDetailUrl, userProfileUrl } from "../shared/urlTemplates";
import { userLabel } from "../shared/userLabel";
import { showReviewCounts } from "../shared/reviewCounts";
import DecisionNotice from "../membership-requests/components/DecisionNotice.vue";
import MembershipNotesCard from "../membership-requests/components/MembershipNotesCard.vue";
import MembershipRequestDetailActions from "../membership-requests/components/MembershipRequestDetailActions.vue";
import {
  buildSendMailUrl,
  decisionNotice,
  inKindDuesSummary,
  isInKindRenewal,
  type MembershipActionSuccessEventDetail,
  type MembershipRequestCustomEmailResponse,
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
const decision = ref<InstanceType<typeof DecisionNotice> | null>(null);
const isWritingEmail = ref(false);

// "Rejected, but regular20 hasn't been told." until the committee's own email has gone out.
const untoldLead = computed(() => {
  const untold = payload.value?.committee?.untold_decision;
  if (!untold) {
    return "";
  }
  const word = { approved: "Approved", rejected: "Rejected", on_hold: "On hold" }[untold] ?? untold;
  const { organizationName, username } = subject();
  return `${word}, but ${organizationName || username} hasn't been told.`;
});

const selfServiceForm = computed(() => payload.value?.self_service?.form ?? null);
const answerForm = ref<HTMLFormElement | null>(null);
const { validateForm, showRefusal, problem, onFieldBlur, onFieldInput } = useFormValidation();
const answerField = computed(() => selfServiceForm.value?.fields.find((field) => field.name === "answer") ?? null);
// An empty "Additional information" is left out: the answer is stored there.
const hiddenFieldName = ref("");
const requestFields = computed(
  () => selfServiceForm.value?.fields.filter((field) => field.name !== "answer" && field.name !== hiddenFieldName.value) ?? [],
);
const statusDisplayMap: Record<string, string> = {
  pending: "Pending",
  approved: "Approved",
  rejected: "Rejected",
  on_hold: "On Hold",
  ignored: "Ignored",
  rescinded: "Rescinded",
};
// The member reads their own request in plainer words than the committee's.
const memberStatusDisplayMap: Record<string, string> = { pending: "Under review", rescinded: "Withdrawn" };

const isMemberView = computed(() => payload.value?.viewer.mode === "self_service");

const statusDisplay = computed(() => {
  const status = payload.value?.request.status ?? "";
  if (!status) {
    return "";
  }
  return (
    (isMemberView.value ? memberStatusDisplayMap[status] : undefined) ??
    statusDisplayMap[status] ??
    status.replace(/_/g, " ").replace(/\b\w/g, (char) => char.toUpperCase())
  );
});

const requestedForLabel = computed(() => {
  if (isMemberView.value && payload.value?.request.requested_for.kind === "organization") {
    return "Organization";
  }
  return "Requested for";
});

const contactUrl = computed(() => {
  const contact = payload.value?.committee?.contact;
  return contact ? buildSendMailUrl(props.bootstrap.sendMailUrl, contact) : "";
});

function actorLabel(): string {
  const actor = payload.value?.request.requested_by;
  return actor ? userLabel(actor.username, actor.full_name) : "";
}

// Who the request is for. The API leaves a person out of requested_for when they sent it themselves.
function subject(): { organizationName: string; username: string; full_name: string } {
  const request = payload.value?.request;
  const target = request?.requested_for;
  if (target?.kind === "organization") {
    return { organizationName: target.name, username: "", full_name: "" };
  }
  const person = target?.show ? target : request?.requested_by;
  return { organizationName: "", username: person?.username ?? "", full_name: person?.full_name ?? "" };
}

function targetLabel(): string {
  const { organizationName, username, full_name } = subject();
  return organizationName || userLabel(username, full_name);
}

function targetSentenceName(): string {
  const { organizationName, username, full_name } = subject();
  return organizationName || full_name || username;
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
    const loaded = await getJson<MembershipRequestDetailPayload>(props.bootstrap.apiUrl);
    const additional = loaded.self_service?.form?.fields.find((field) => field.name === "q_additional_information");
    hiddenFieldName.value = additional && !additional.value ? additional.name : "";
    payload.value = loaded;
    if (loaded.committee?.review_counts) {
      showReviewCounts(loaded.committee.review_counts);
    }
  } catch {
    error.value = "Unable to load membership request details right now.";
  } finally {
    isLoading.value = false;
  }
}

async function onCommitteeActionSuccess(detail: MembershipActionSuccessEventDetail): Promise<void> {
  actionWarning.value = detail.payload?.warning ?? "";
  actionMessage.value = "";
  decision.value?.clear();
  await load();
  const notice = decisionNotice(detail);
  if (notice) {
    await decision.value?.show(notice);
  }
}

async function writeEmail(): Promise<void> {
  if (isWritingEmail.value) {
    return;
  }
  isWritingEmail.value = true;
  actionError.value = "";
  const result = await postForm<MembershipRequestCustomEmailResponse>(
    props.bootstrap.writeEmailUrl,
    new FormData(),
    "Unable to open the email right now.",
  );
  if (result.ok && result.data?.send_mail) {
    // Stays busy: the page is about to leave.
    window.location.assign(buildSendMailUrl(props.bootstrap.sendMailUrl, result.data.send_mail));
    return;
  }
  isWritingEmail.value = false;
  actionError.value = result.data?.warning ?? result.error;
}

async function reopenIgnoredRequest(): Promise<void> {
  const reopenUrl = props.bootstrap.reopenUrl;
  if (!reopenUrl || isReopening.value) {
    return;
  }

  isReopening.value = true;
  actionError.value = "";
  actionMessage.value = "";
  decision.value?.clear();
  const result = await postForm(reopenUrl, new FormData(), "Unable to reopen membership request right now.");
  isReopening.value = false;
  if (!result.ok) {
    actionError.value = "Unable to reopen membership request right now.";
    return;
  }
  await load();
  actionMessage.value = "The request has been reopened.";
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
    "Unable to withdraw membership request right now.",
  );
  isRescinding.value = false;
  rescindConfirmOpen.value = false;
  if (!result.ok) {
    actionError.value = result.error;
    return;
  }
  await load();
  actionMessage.value = "Your request has been withdrawn.";
}

async function resubmitRequest(): Promise<void> {
  const form = selfServiceForm.value;
  if (!form || isSubmitting.value) {
    return;
  }

  const element = answerForm.value;
  if (!element || !validateForm(element)) {
    return;
  }

  isSubmitting.value = true;
  actionMessage.value = "";
  const body = new FormData();
  for (const field of form.fields) {
    body.append(field.name, field.value ?? "");
  }
  // Cleared first, so a field refused again is marked again (see useFormValidation).
  applyFieldErrors(form.fields, {});
  const result = await postForm(props.bootstrap.resubmitUrl, body, "Failed to submit request update.");
  isSubmitting.value = false;
  if (!result.ok) {
    const formErrors = applyFieldErrors(form.fields, result.errors);
    form.non_field_errors = result.error ? [result.error, ...formErrors] : formErrors;
    await showRefusal(element);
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
      <DecisionNotice ref="decision" />
      <div
        v-if="untoldLead"
        class="alert alert-warning d-flex flex-wrap justify-content-between align-items-center gap-2"
        data-test="untold-decision"
      >
        <span><strong>{{ untoldLead }}</strong> No email was sent.</span>
        <button
          v-if="payload.committee?.actions?.can_send_mail"
          type="button"
          class="btn btn-sm btn-outline-secondary"
          :disabled="isWritingEmail"
          @click="writeEmail"
        >Write email</button>
      </div>
      <Teleport v-if="contactUrl" to="[data-membership-request-detail-header-actions]">
        <a :href="contactUrl" class="btn btn-sm btn-outline-primary">Contact</a>
      </Teleport>

      <div v-if="selfServiceForm && payload.self_service" class="card mb-3" data-test="question-card">
        <div class="card-header">
          <h2 class="card-title h5 mb-0">Your answer is needed</h2>
        </div>
        <div class="card-body">
          <div v-if="payload.self_service.question" class="alert alert-warning">
            <span class="small">
              The Membership Committee asked on {{ formatUtcDate(payload.self_service.question.asked_at) }}<template v-if="payload.self_service.question.email">, by email to <strong>{{ payload.self_service.question.email }}</strong></template>:
            </span>
            <div v-if="payload.self_service.question.text" class="fw-bold text-break" style="white-space: pre-wrap;">{{ payload.self_service.question.text }}</div>
            <div v-else class="fw-bold">The question is in the email we sent you.</div>
          </div>

          <form
            ref="answerForm"
            novalidate
            @submit.prevent="resubmitRequest"
            @focusout="onFieldBlur"
            @input="onFieldInput"
            @change="onFieldInput"
          >
            <div v-if="selfServiceForm.non_field_errors.length" class="alert alert-danger" role="alert">
              <div v-for="formError in selfServiceForm.non_field_errors" :key="formError">{{ formError }}</div>
            </div>

            <FormField v-if="answerField" :label="answerField.label" input-id="answer" :required="true" :errors="answerField.errors">
              <textarea id="answer" v-model="answerField.value" name="answer" rows="4" class="form-control" required />
            </FormField>

            <details class="mb-3">
              <summary>Change what you wrote in the request</summary>
              <div class="mt-3">
                <FormField
                  v-for="field in requestFields"
                  :key="field.name"
                  :label="field.label"
                  :input-id="field.name"
                  :required="field.required"
                  :errors="field.errors"
                  :help-text="field.help_text"
                >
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
                </FormField>
              </div>
            </details>

            <div class="d-flex justify-content-between align-items-center flex-wrap" style="gap: .5rem;">
              <button type="submit" class="btn btn-primary" :disabled="isSubmitting">Send answer</button>
              <FormProblemLine :problem="problem" prefix="Not sent yet" />
              <button
                v-if="payload.self_service.can_rescind && bootstrap.rescindUrl"
                type="button"
                class="btn btn-outline-danger ms-auto"
                data-test="rescind-request"
                @click="rescindConfirmOpen = true"
              >Withdraw request</button>
            </div>
          </form>

          <p v-if="payload.self_service.committee_email" class="small text-muted mt-3 mb-0">
            Something unclear? Write to
            <a :href="`mailto:${payload.self_service.committee_email}`">{{ payload.self_service.committee_email }}</a>.
          </p>
        </div>
      </div>

      <div class="card" data-test="request-card">
        <div class="card-body">
          <dl class="row mb-0">
            <dt class="col-sm-3">Status</dt>
            <dd class="col-sm-9">{{ statusDisplay }}</dd>

            <dt class="col-sm-3">{{ isMemberView ? "Requested" : "Requested at" }}</dt>
            <dd class="col-sm-9">{{ formatUtcDateTime(payload.request.requested_at) }}</dd>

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

            <!-- The member's answers belong to the same list; the committee's sit under their own heading. -->
            <template v-for="responseRow in isMemberView ? payload.request.responses : []" :key="responseRow.question">
              <dt class="col-sm-3">{{ responseRow.question }}</dt>
              <dd class="col-sm-9"><MembershipResponseAnswer :segments="responseRow.segments" /></dd>
            </template>
          </dl>

          <template v-if="!isMemberView && payload.request.responses.length">
            <hr>
            <h6 class="text-muted">Request responses</h6>
            <dl class="row mb-0">
              <template v-for="responseRow in payload.request.responses" :key="responseRow.question">
                <dt class="col-sm-3">{{ responseRow.question }}</dt>
                <dd class="col-sm-9"><MembershipResponseAnswer :segments="responseRow.segments" /></dd>
              </template>
            </dl>
          </template>

          <!-- A question waiting puts this in the card above, beside the answer. -->
          <template v-if="!selfServiceForm && payload.self_service?.can_rescind && bootstrap.rescindUrl">
            <hr>
            <button
              type="button"
              class="btn btn-outline-danger"
              data-test="rescind-request"
              @click="rescindConfirmOpen = true"
            >Withdraw request</button>
            <p class="small text-muted mt-2 mb-0">Need to change something? Withdraw this request and send a new one.</p>
          </template>
        </div>
      </div>

      <ConfirmModal
        v-if="rescindConfirmOpen"
        id="rescind-confirm-modal"
        title="Withdraw membership request?"
        confirm-label="Withdraw request"
        confirm-test-id="confirm-rescind"
        :busy="isRescinding"
        @confirm="rescindRequest"
        @close="rescindConfirmOpen = false"
      >
        Are you sure you want to withdraw this <strong>membership request</strong>? This action cannot be undone.
      </ConfirmModal>

      <div v-if="payload.viewer.mode === 'committee'" class="card mt-3" data-test="committee-card">
        <div class="card-header">
          Membership Committee
        </div>
        <div class="card-body">
          <template v-if="payload.committee?.compliance_warning">
            <div class="alert alert-warning" role="alert">
              <strong>Compliance warning:</strong>
              the declared country of residence, {{ payload.committee.compliance_warning.country_label }}, is on the list of embargoed countries.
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
              :request-target-name="targetSentenceName()"
              :embargoed-country-code="payload.committee.compliance_warning?.country_code"
              :approve-url="bootstrap.approveUrl"
              :approve-on-hold-url="bootstrap.approveOnHoldUrl"
              :reject-url="bootstrap.rejectUrl"
              :rfi-url="bootstrap.rfiUrl"
              :ignore-url="bootstrap.ignoreUrl"
              :send-mail-url="payload.committee.actions.can_send_mail ? bootstrap.sendMailUrl : undefined"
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