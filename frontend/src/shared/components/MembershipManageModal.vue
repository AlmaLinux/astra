<script setup lang="ts">
import { computed, ref } from "vue";

import { formatDateInputValue } from "../dateFormatting";
import { postForm } from "../http";
import { duesAmountError } from "../membershipPresentation";
import { typedConfirmationMatches } from "../typedConfirmation";
import DuesAmountInput from "./DuesAmountInput.vue";
import GuardedButton from "./GuardedButton.vue";
import VueModal from "./VueModal.vue";

// The committee's dialog for an active membership or sponsorship: the expiration and,
// for paid sponsorship tiers, the dues are saved together; termination is separate.
const props = defineProps<{
  modalId: string;
  membershipType: { name: string; annual_dues_usd: number };
  // Who holds the membership; typing it confirms a termination.
  targetName: string;
  // What targetName is, e.g. "username".
  targetNoun: string;
  expiresAt: string | null;
  expiresLabel: string;
  // A sponsorship's committee-set dues (null: the standard price). Omitted for
  // individual memberships, which have no dues to waive.
  duesUsd?: number | null;
  updateUrl: string;
  terminateUrl: string;
}>();

const emit = defineEmits<{
  close: [];
  // The change was saved; the page shows the message and reloads its data.
  done: [message: string];
}>();

const isSponsorship = computed(() => props.duesUsd !== undefined);
const showDues = computed(() => isSponsorship.value && props.membershipType.annual_dues_usd > 0);

// Dues as typed: "" charges the standard price.
function duesAmount(duesUsd: number | null | undefined): string {
  return duesUsd == null || duesUsd === props.membershipType.annual_dues_usd ? "" : String(duesUsd);
}

function payableDues(amount: string): number {
  return amount === "" ? props.membershipType.annual_dues_usd : Number(amount);
}

// Expirations are end-of-day UTC dates, so today in UTC is the earliest one.
const expiryMinDate = new Date().toISOString().slice(0, 10);
const savedExpiresOn = formatDateInputValue(props.expiresAt);
const savedDues = duesAmount(props.duesUsd);
// Controlled inputs: typing a reason re-renders the form, which would reset uncontrolled ones.
const expiresOn = ref(savedExpiresOn);
const expirationReason = ref("");
const dues = ref(savedDues);
const duesReason = ref("");
const terminationOpen = ref(false);
const terminationConfirm = ref("");

const isSubmitting = ref(false);
const generalErrors = ref<string[]>([]);
const fieldErrors = ref<Record<string, string[]>>({});

const duesChanged = computed(() => showDues.value && payableDues(dues.value) !== payableDues(savedDues));

// Why the changes can't be saved yet, or "" when they can.
const saveBlocker = computed(() => {
  if (!expiresOn.value) {
    return "Enter an expiration date first.";
  }
  const amountError = showDues.value ? duesAmountError(dues.value, props.membershipType.annual_dues_usd) : "";
  if (amountError) {
    return amountError;
  }
  if (expiresOn.value === savedExpiresOn && !duesChanged.value) {
    return showDues.value ? "Change the expiration date or the dues first." : "Change the expiration date first.";
  }
  if (duesChanged.value && !duesReason.value.trim()) {
    return "Enter a reason for the dues change first.";
  }
  return "";
});

const terminationMatches = computed(() => typedConfirmationMatches(terminationConfirm.value, props.targetName));

function closeTermination(): void {
  terminationOpen.value = false;
  terminationConfirm.value = "";
}

async function submit(url: string, body: FormData, successMessage: (data: Record<string, unknown>) => string): Promise<void> {
  if (isSubmitting.value) {
    return;
  }
  isSubmitting.value = true;
  generalErrors.value = [];
  fieldErrors.value = {};
  const result = await postForm(url, body);
  isSubmitting.value = false;
  if (!result.ok || result.data === null) {
    const { __all__: formErrors = [], ...byField } = result.errors;
    fieldErrors.value = byField;
    generalErrors.value = [result.error, ...formErrors].filter(Boolean);
    return;
  }
  emit("done", successMessage(result.data));
}

function saveChanges(): void {
  const body = new FormData();
  body.append("expires_on", expiresOn.value);
  body.append("expiration_reason", expirationReason.value);
  if (showDues.value) {
    body.append("dues_usd", dues.value);
    body.append("dues_reason", duesReason.value);
  }
  void submit(props.updateUrl, body, (data) => {
    if (data.changed === false) {
      return "No changes to save.";
    }
    return isSponsorship.value ? "Sponsorship updated." : "Membership updated.";
  });
}

function terminate(): void {
  const body = new FormData();
  body.append("confirm", terminationConfirm.value);
  void submit(props.terminateUrl, body, () => (isSponsorship.value ? "Sponsorship terminated." : "Membership terminated."));
}
</script>

<template>
  <VueModal :id="modalId" :title="`Manage membership: ${membershipType.name} for ${targetName}`" @close="emit('close')">
          <div v-if="generalErrors.length" class="alert alert-danger" role="alert">
            <div v-for="message in generalErrors" :key="message">{{ message }}</div>
          </div>

          <form data-manage-form="update" novalidate @submit.prevent="saveChanges">
            <div v-if="expiresLabel" class="mb-3">Current expiration: {{ expiresLabel }}</div>

            <div class="mb-3">
              <label class="form-label" :for="`${modalId}-expires-on`">Expiration date</label>
              <input
                :id="`${modalId}-expires-on`"
                v-model="expiresOn"
                name="expires_on"
                type="date"
                class="form-control"
                :class="{ 'is-invalid': fieldErrors.expires_on }"
                :min="expiryMinDate"
                required
              >
              <div v-for="message in fieldErrors.expires_on" :key="message" class="invalid-feedback d-block">{{ message }}</div>
              <small class="form-text text-muted">Expiration is an end-of-day date in UTC.</small>
            </div>

            <div class="mb-3">
              <label class="form-label" :for="`${modalId}-expiration-reason`">Reason for the expiration change</label>
              <textarea
                :id="`${modalId}-expiration-reason`"
                v-model="expirationReason"
                name="expiration_reason"
                class="form-control"
                :class="{ 'is-invalid': fieldErrors.expiration_reason }"
                rows="2"
              />
              <div v-for="message in fieldErrors.expiration_reason" :key="message" class="invalid-feedback d-block">{{ message }}</div>
              <small class="form-text text-muted">Optional. Recorded as a committee note.</small>
            </div>

            <div v-if="showDues" class="pt-3 border-top">
              <DuesAmountInput
                :id="`${modalId}-dues`"
                v-model="dues"
                name="dues_usd"
                :default-usd="membershipType.annual_dues_usd"
              />
              <div v-for="message in fieldErrors.dues_usd" :key="message" class="invalid-feedback d-block mb-3">{{ message }}</div>

              <div class="mb-3">
                <label class="form-label" :for="`${modalId}-dues-reason`">Reason for the dues change</label>
                <textarea
                  :id="`${modalId}-dues-reason`"
                  v-model="duesReason"
                  name="dues_reason"
                  class="form-control"
                  :class="{ 'is-invalid': fieldErrors.dues_reason }"
                  rows="2"
                  :required="duesChanged"
                />
                <div v-for="message in fieldErrors.dues_reason" :key="message" class="invalid-feedback d-block">{{ message }}</div>
                <small class="form-text text-muted">
                  Required when changing the dues, e.g. the in-kind agreement it reflects. Recorded as a committee note.
                </small>
              </div>
            </div>

            <div class="d-flex justify-content-between">
              <button type="button" class="btn btn-secondary" title="Close dialog without saving" @click="emit('close')">Cancel</button>
              <GuardedButton
                type="submit"
                class="btn btn-primary"
                :blocked-reason="saveBlocker"
                :busy="isSubmitting"
                title="Save the changes to this membership"
              >Save changes</GuardedButton>
            </div>
          </form>

          <div class="mt-4 pt-3 border-top">
            <div class="border border-danger rounded p-3 bg-body-tertiary">
              <div class="fw-bold text-danger mb-1">Danger zone</div>
              <div class="small text-muted mb-3">Ends this membership early.</div>

              <div class="d-flex justify-content-end">
                <button
                  type="button"
                  class="btn btn-outline-danger"
                  data-terminate-action="open"
                  :aria-expanded="terminationOpen"
                  :aria-controls="`${modalId}-terminate-section`"
                  title="Show termination confirmation"
                  @click="terminationOpen = true"
                >Terminate membership&hellip;</button>
              </div>

              <div v-if="terminationOpen" class="mt-3" :id="`${modalId}-terminate-section`">
                <div class="alert alert-danger mb-3">This will end the membership early and cannot be undone.</div>

                <form data-manage-form="terminate" class="m-0" novalidate @submit.prevent="terminate">
                  <div class="mb-3">
                    <label class="form-label" :for="`${modalId}-terminate-confirm-input`">Type the name to confirm</label>
                    <input
                      :id="`${modalId}-terminate-confirm-input`"
                      v-model="terminationConfirm"
                      name="confirm"
                      type="text"
                      class="form-control"
                      :class="{
                        'is-valid': Boolean(terminationConfirm) && terminationMatches,
                        'is-invalid': Boolean(terminationConfirm) && !terminationMatches,
                      }"
                      :placeholder="targetName"
                      autocomplete="off"
                      required
                    >
                    <div class="invalid-feedback">Does not match. Type the name to enable termination (case-insensitive).</div>
                    <div v-for="message in fieldErrors.confirm" :key="message" class="invalid-feedback d-block">{{ message }}</div>
                  </div>

                  <div class="d-flex justify-content-end">
                    <button
                      type="button"
                      class="btn btn-outline-secondary"
                      data-terminate-action="cancel"
                      title="Cancel termination and collapse this section"
                      @click="closeTermination"
                    >Cancel termination</button>
                    <GuardedButton
                      type="submit"
                      class="btn btn-danger ms-2"
                      :id="`${modalId}-terminate-submit`"
                      :blocked-reason="terminationMatches ? '' : `Type the ${targetNoun} to confirm first.`"
                      :busy="isSubmitting"
                      title="Terminate this membership now"
                    >Terminate membership</GuardedButton>
                  </div>
                </form>
              </div>
            </div>
          </div>
  </VueModal>
</template>
