<script setup lang="ts">
import { computed, onMounted, ref, watchEffect } from "vue";

import FormField from "../shared/components/FormField.vue";
import FormProblemLine from "../shared/components/FormProblemLine.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { formatUtcDate } from "../shared/dateFormatting";
import { applyFieldErrors, errorMessage, postForm } from "../shared/http";
import { formatUsd } from "../shared/membershipPresentation";
import { setPageTitle } from "../shared/pageTitle";
import { fieldAttrs, fieldClass } from "../shared/serverForm";
import { membershipRequestDetailUrl } from "../shared/urlTemplates";
import {
  fetchMembershipRequestFormPayload,
  type MembershipRequestFormBootstrap,
  type MembershipRequestFormField,
  type MembershipRequestFormPayload,
  type MembershipRequestSubmitResponse,
  type MembershipTypeChoice,
} from "./types";

const props = defineProps<{
  bootstrap: MembershipRequestFormBootstrap;
}>();

const payload = ref<MembershipRequestFormPayload | null>(null);
const loadError = ref("");
const submitError = ref("");
// The request already awaiting review in the chosen category, when that blocked the submission.
const existingRequestUrl = ref("");
const isSubmitting = ref(false);
const formRef = ref<HTMLFormElement | null>(null);

const membershipTypeField = computed(() => payload.value?.form.fields.find((field) => field.name === "membership_type") ?? null);
const chosenType = computed(() => payload.value?.membershipTypes.find((type) => type.code === membershipTypeField.value?.value) ?? null);
// No category means no type is chosen yet, so nothing is asked.
const selectedMembershipCategory = computed(() => chosenType.value?.category ?? "");

// A renewal or tier change replaces the list with what changes, until another tier is asked for.
const listOpened = ref(false);
const showTypeList = computed(() => !chosenType.value?.held || listOpened.value || !!membershipTypeField.value?.errors.length);
const isRenewal = computed(() => chosenType.value?.held?.code === chosenType.value?.code);

const pageTitle = computed(() => {
  if (!chosenType.value?.held) {
    return "Request membership";
  }
  return `${isRenewal.value ? "Renew" : "Change"} membership: ${payload.value?.targetName}`;
});
// The heading and the tab title are the shell's, outside this app.
const shellTitle = document.title;
watchEffect(() => {
  const heading = document.querySelector("[data-membership-request-form-heading]");
  if (heading && payload.value) {
    heading.textContent = pageTitle.value;
  }
  if (chosenType.value?.held) {
    setPageTitle(pageTitle.value);
  } else {
    // The shell's own title also names the organization.
    document.title = shellTitle;
  }
});

const submitLabel = computed(() => (chosenType.value?.held ? `Request ${tierName(chosenType.value.name)}` : "Submit request"));

/** "Gold" for "Gold Sponsor Member". */
function tierName(typeName: string): string {
  return typeName.replace(/(\s+(Sponsor|Member))+$/, "");
}

const categoryDescriptions: Record<string, string> = {
  individual: "For people who contribute to AlmaLinux: code, translations, support, events.",
  mirror: "For people and organizations that run a public AlmaLinux mirror.",
};

function yearlyDues(duesUsd: number | null): string {
  return duesUsd === null ? "" : `${formatUsd(duesUsd)} a year`;
}

function typeDescription(type: MembershipTypeChoice): string {
  return type.description || categoryDescriptions[type.category] || (type.annualDuesUsd ? yearlyDues(type.annualDuesUsd) : "");
}

// Approval happens later, so a term that starts then has no end date to show yet.
function termAfterApproval(expiresAt: string | null): string {
  if (expiresAt) {
    return `Until ${formatUtcDate(expiresAt)}`;
  }
  const days = payload.value?.validityDays;
  return `${days === 365 ? "One year" : `${days} days`} from the approval`;
}

// The questions that arrived holding the target's last answer.
const lastAnswered = ref(new Set<string>());

function helpText(field: MembershipRequestFormField): string {
  const hint = lastAnswered.value.has(field.name) ? "This is your last answer. Change what is different." : "";
  return [field.helpText, hint].filter(Boolean).join(" ");
}

const showIndividualQuestions = computed(() => selectedMembershipCategory.value === "individual");
const showSponsorshipQuestions = computed(() => selectedMembershipCategory.value === "sponsorship");
const showMirrorQuestions = computed(() => selectedMembershipCategory.value === "mirror");

// The single-textarea question groups; mirror questions render their own inputs below.
const textQuestionSections = computed(() =>
  [
    { key: "individual", show: showIndividualQuestions.value, fieldName: "q_contributions" },
    { key: "sponsorship", show: showSponsorshipQuestions.value, fieldName: "q_sponsorship_details" },
  ].map(({ fieldName, ...section }) => ({
    ...section,
    fields: payload.value?.form.fields.filter((field) => field.name === fieldName) ?? [],
  })),
);
const mirrorFields = computed(
  () => payload.value?.form.fields.filter((field) => field.name.startsWith("q_") && field.name !== "q_contributions" && field.name !== "q_sponsorship_details") ?? [],
);

const passthroughFieldAttrs = new Set([
  "accept",
  "autocomplete",
  "autocapitalize",
  "autocorrect",
  "dirname",
  "enterkeyhint",
  "inputmode",
  "list",
  "maxlength",
  "minlength",
  "pattern",
  "placeholder",
  "readonly",
  "spellcheck",
  "step",
]);

function dynamicRequired(fieldName: string): boolean {
  if (fieldName === "membership_type") {
    return true;
  }
  if (fieldName === "q_contributions") {
    return showIndividualQuestions.value;
  }
  if (fieldName === "q_sponsorship_details") {
    return showSponsorshipQuestions.value;
  }
  if (fieldName === "q_domain" || fieldName === "q_pull_request") {
    return showMirrorQuestions.value;
  }
  return false;
}

function isHttpUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return (url.protocol === "http:" || url.protocol === "https:") && !!url.hostname;
  } catch {
    return false;
  }
}

function isBareDomain(value: string): boolean {
  return !!value && !/\s/.test(value) && value.includes(".") && /^[A-Za-z0-9.-]+$/.test(value);
}

function validateMirrorFields(): void {
  const elements = formRef.value?.elements;
  const domain = elements?.namedItem("q_domain");
  const pullRequest = elements?.namedItem("q_pull_request");

  if (domain instanceof HTMLInputElement) {
    const value = domain.value.trim();
    if (!value) {
      domain.setCustomValidity("");
    } else if (value.includes("://")) {
      domain.setCustomValidity(isHttpUrl(value) ? "" : "Enter a valid http(s) URL.");
    } else {
      domain.setCustomValidity(isBareDomain(value) ? "" : "Enter a valid domain name.");
    }
  }

  if (pullRequest instanceof HTMLInputElement) {
    const value = pullRequest.value.trim();
    pullRequest.setCustomValidity(!value || isHttpUrl(value) ? "" : "Enter a valid http(s) URL.");
  }
}

const { validateForm, showRefusal, problem, onFieldBlur, onFieldInput } = useFormValidation(validateMirrorFields);

function fieldClasses(field: MembershipRequestFormField): Array<string | Record<string, boolean>> {
  return [fieldClass(field), { "is-invalid": field.errors.length > 0 }];
}

function fieldRows(field: MembershipRequestFormField): number {
  return Number.parseInt(field.attrs.rows || "4", 10);
}

function fieldControlAttrs(field: MembershipRequestFormField): Record<string, string> {
  return Object.fromEntries(
    Object.entries(fieldAttrs(field)).filter(
      ([name]) => passthroughFieldAttrs.has(name) || name.startsWith("aria-") || name.startsWith("data-"),
    ),
  );
}

async function handleSubmit(): Promise<void> {
  const form = formRef.value;
  if (!form || !payload.value || isSubmitting.value || !validateForm(form)) {
    return;
  }

  isSubmitting.value = true;
  submitError.value = "";
  existingRequestUrl.value = "";
  const body = new FormData(form);
  // Cleared first, so a field refused again is marked again (see useFormValidation).
  applyFieldErrors(payload.value.form.fields, {});
  const result = await postForm<MembershipRequestSubmitResponse>(
    props.bootstrap.submitUrl,
    body,
    "Unable to submit membership request right now.",
  );
  isSubmitting.value = false;
  if (result.ok && result.data?.id) {
    window.location.assign(membershipRequestDetailUrl(result.data.id));
    return;
  }

  payload.value.form.nonFieldErrors = applyFieldErrors(payload.value.form.fields, result.errors);
  submitError.value = result.error;
  if (result.data?.existing_request_id) {
    existingRequestUrl.value = membershipRequestDetailUrl(result.data.existing_request_id);
  }
  await showRefusal(form);
}

async function loadPayload(): Promise<void> {
  try {
    const loaded = await fetchMembershipRequestFormPayload(props.bootstrap.apiUrl);
    lastAnswered.value = new Set(
      loaded.form.isBound ? [] : loaded.form.fields.filter((field) => field.name.startsWith("q_") && field.value).map((field) => field.name),
    );
    payload.value = loaded;
  } catch (error) {
    // A blocked requester (e.g. unsigned Code of Conduct) gets the API's reason.
    loadError.value = errorMessage(error, "Unable to load membership request form right now.");
  }
}

onMounted(loadPayload);
</script>

<template>
  <div data-membership-request-form-vue-root>
    <div v-if="loadError" class="alert alert-danger" role="alert">{{ loadError }}</div>
    <div v-else-if="!payload" class="text-muted">Loading membership request form...</div>
    <template v-else>
      <div class="card">
        <div class="card-body">
          <template v-if="payload.noTypesAvailable">
            <div v-if="!payload.blockingRequests.length" class="alert alert-success mt-3" role="alert">
              <strong>Thank you for your support of AlmaLinux!</strong>
              <p>You already hold all available membership types - there are no additional memberships available for you to apply for at this time.</p>
            </div>
            <template v-for="(blocking, index) in payload.blockingRequests" :key="blocking.id">
              <div class="alert alert-warning" role="alert">
                <template v-if="blocking.status === 'on_hold'">
                  <strong>Your {{ blocking.membershipTypeName }} request is waiting for your answer.</strong>
                  <br>The committee asked you a question. Once that is settled you can request another membership.
                </template>
                <template v-else>
                  <strong>Your {{ blocking.membershipTypeName }} request is under review.</strong>
                  <br>You can request another membership once it is decided.
                </template>
              </div>
              <a
                :href="membershipRequestDetailUrl(blocking.id)"
                class="btn me-2 mb-3"
                :class="index === 0 ? 'btn-primary' : 'btn-outline-primary'"
              >{{ blocking.status === "on_hold" ? "Answer the question" : "View the request" }}</a>
            </template>
            <a :href="bootstrap.cancelUrl" class="btn btn-outline-secondary" :class="{ 'mb-3': payload.blockingRequests.length }">
              {{ payload.organization ? "Back to organization" : "Back to your profile" }}
            </a>
          </template>

          <template v-else>
            <div v-if="payload.prefillTypeUnavailableName" class="alert alert-info" role="alert">
              You already hold an active <strong>{{ payload.prefillTypeUnavailableName }}</strong> membership.
              Please select from the available options below.
            </div>

            <form
              ref="formRef"
              novalidate
              @submit.prevent="handleSubmit"
              @focusout="onFieldBlur"
              @input="onFieldInput"
              @change="onFieldInput"
            >
              <div v-if="submitError || payload.form.nonFieldErrors.length" class="alert alert-danger" role="alert">
                <div v-if="submitError">
                  {{ submitError }}
                  <a v-if="existingRequestUrl" :href="existingRequestUrl">View the pending request</a>
                </div>
                <div v-for="errorItem in payload.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div>
              </div>

              <template v-if="chosenType?.held">
                <table class="table table-sm">
                  <thead>
                    <tr class="small text-muted">
                      <td></td>
                      <th scope="col">Now</th>
                      <th scope="col">After approval</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr>
                      <th scope="row" class="fw-normal text-muted">Tier</th>
                      <td>
                        {{ chosenType.held.name }}
                        <div class="small text-muted">Until {{ formatUtcDate(chosenType.held.expiresAt) }}</div>
                      </td>
                      <td>
                        <strong>{{ chosenType.name }}</strong>
                        <div class="small text-muted">{{ termAfterApproval(chosenType.after?.expiresAt ?? null) }}</div>
                      </td>
                    </tr>
                    <tr v-if="chosenType.held.duesUsd !== null || (chosenType.after?.duesUsd ?? null) !== null">
                      <th scope="row" class="fw-normal text-muted">Dues</th>
                      <td>{{ yearlyDues(chosenType.held.duesUsd) }}</td>
                      <td><strong>{{ yearlyDues(chosenType.after?.duesUsd ?? null) }}</strong></td>
                    </tr>
                  </tbody>
                </table>
                <p class="text-muted">
                  <template v-if="!isRenewal">{{ tierName(chosenType.held.name) }} stays in place until the committee approves the change.</template>
                  {{ " " }}
                  <button
                    v-if="!showTypeList && payload.membershipTypes.length > 1"
                    type="button"
                    class="btn btn-link p-0 align-baseline"
                    data-test="choose-another-tier"
                    @click="listOpened = true"
                  >
                    Choose another tier
                  </button>
                </p>
              </template>

              <!-- Hidden rather than removed: the chosen radio is what gets sent. -->
              <fieldset v-if="membershipTypeField" v-show="showTypeList" class="border-0 p-0 m-0 mb-3" data-form-field>
                <legend class="fs-6 fw-bold">Which membership?</legend>
                <div class="row row-cols-1 row-cols-md-2 g-2 mb-2">
                  <div v-for="type in payload.membershipTypes" :key="type.code" class="col">
                    <div class="form-check border rounded py-2 pe-3 h-100 mb-0">
                      <input
                        :id="`${membershipTypeField.id}_${type.code}`"
                        v-model="membershipTypeField.value"
                        type="radio"
                        class="form-check-input ms-0 me-2"
                        :class="{ 'is-invalid': membershipTypeField.errors.length > 0 }"
                        :name="membershipTypeField.name"
                        :value="type.code"
                        required
                        @change="listOpened = true"
                      >
                      <label class="form-check-label d-inline" :for="`${membershipTypeField.id}_${type.code}`">
                        <strong>{{ type.name }}</strong>
                        <span class="d-block small text-muted">{{ typeDescription(type) }}</span>
                      </label>
                    </div>
                  </div>
                </div>
                <div v-for="error in membershipTypeField.errors" :key="error" class="invalid-feedback d-block">{{ error }}</div>
              </fieldset>
              <p v-if="showTypeList" class="small text-muted">
                <a href="https://almalinux.org/members/" target="_blank" rel="noopener">Compare the membership levels</a>
                on almalinux.org.
                <template v-if="!chosenType">The questions follow once you choose.</template>
              </p>

              <!-- Disabled with another type chosen: its answers are kept, but neither checked nor sent. -->
              <fieldset
                v-for="section in textQuestionSections"
                :key="section.key"
                :data-test="`questions-${section.key}`"
                class="border-0 p-0 m-0"
                :style="section.show ? '' : 'display: none'"
                :disabled="!section.show"
              >
                <FormField
                  v-for="field in section.fields"
                  :key="field.name"
                  :field="field"
                  :label="field.label"
                  :required="dynamicRequired(field.name)"
                  :help-text="helpText(field)"
                >
                  <textarea
                    :id="field.id"
                    v-model="field.value"
                    :name="field.name"
                    :rows="fieldRows(field)"
                    :class="fieldClasses(field)"
                    v-bind="fieldControlAttrs(field)"
                    :disabled="field.disabled"
                    :required="dynamicRequired(field.name)"
                  />
                </FormField>
              </fieldset>

              <fieldset data-test="questions-mirror" class="border-0 p-0 m-0" :style="showMirrorQuestions ? '' : 'display: none'" :disabled="!showMirrorQuestions">
                <FormField
                  v-for="field in mirrorFields"
                  :key="field.name"
                  :field="field"
                  :label="field.label"
                  :required="dynamicRequired(field.name)"
                  :help-text="helpText(field)"
                >
                  <textarea
                    v-if="field.widget === 'textarea'"
                    :id="field.id"
                    v-model="field.value"
                    :name="field.name"
                    :rows="fieldRows(field)"
                    :class="fieldClasses(field)"
                    v-bind="fieldControlAttrs(field)"
                    :disabled="field.disabled"
                    :required="dynamicRequired(field.name)"
                  />
                  <input
                    v-else
                    :id="field.id"
                    v-model="field.value"
                    :name="field.name"
                    type="text"
                    :class="fieldClasses(field)"
                    v-bind="fieldControlAttrs(field)"
                    :disabled="field.disabled"
                    :required="dynamicRequired(field.name)"
                  >
                </FormField>
              </fieldset>

              <div v-if="chosenType" class="mt-4 mb-3 text-muted">
                By clicking the "{{ submitLabel }}" button below, you acknowledge and agree that, when accepted by AlmaLinux OS Foundation, this application represents a binding contract between the parties and commits the applicant to comply with all the terms and conditions of AlmaLinux OS Foundation's Bylaws and such rules and policies as the Board of Directors and/or committees may from time to time adopt. Additionally, the applicant hereby acknowledges and consents to the terms set forth in the <a :href="bootstrap.privacyPolicyUrl">AlmaLinux OS Foundation Privacy Policy</a>.
              </div>

              <div class="d-flex justify-content-between align-items-center flex-wrap mt-3" style="gap: .5rem;">
                <a :href="bootstrap.cancelUrl" class="btn btn-outline-secondary" title="Return without changes">Cancel</a>
                <FormProblemLine :problem="problem" prefix="Not submitted yet" class="ms-auto text-end" />
                <button type="submit" class="btn btn-primary" title="Submit membership request" :disabled="!chosenType || isSubmitting">{{ submitLabel }}</button>
              </div>
            </form>
          </template>
        </div>
      </div>
    </template>
  </div>
</template>