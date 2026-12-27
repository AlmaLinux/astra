<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from "vue";

import FormField from "../shared/components/FormField.vue";
import RemoteSelect from "../shared/components/RemoteSelect.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { applyFieldErrors, postForm } from "../shared/http";
import { userChoices } from "../shared/selectChoices";
import type { ServerFormField } from "../shared/serverForm";
import { fillUrlTemplate, organizationDetailUrl } from "../shared/urlTemplates";
import { userLabel } from "../shared/userLabel";
import OrganizationFormField from "./OrganizationFormField.vue";
import {
  fetchOrganizationFormPayload,
  type OrganizationFormBootstrap,
  type OrganizationFormPayload,
  type OrganizationFormSubmitResponse,
} from "./types";

const props = defineProps<{
  bootstrap: OrganizationFormBootstrap;
}>();

const contactGroups = [
  {
    key: "business",
    label: "Business",
    description: "We will send legal and billing notices to this email address, unless you tell us otherwise.",
    prefix: "business_contact",
  },
  {
    key: "marketing",
    label: "PR and marketing",
    description: "We will contact this person about press releases and sponsor marketing benefits.",
    prefix: "pr_marketing_contact",
  },
  {
    key: "technical",
    label: "Technical",
    description: "We will send technical notices to this email address, unless you tell us otherwise.",
    prefix: "technical_contact",
  },
] as const;

const isCreate = props.bootstrap.mode === "create";
const payload = ref<OrganizationFormPayload | null>(null);
const loadError = ref("");
const submitError = ref("");
const isSubmitting = ref(false);
const { validateForm, onFieldBlur, onFieldInput } = useFormValidation();
const formRef = ref<HTMLFormElement | null>(null);
const paneElements = new Map<string, HTMLElement>();
// Tabs holding fields the browser found invalid on the last submit attempt.
const clientTabErrors = ref(new Set<string>());
const activeTab = ref("business");

const fieldsByName = computed(() => new Map((payload.value?.form.fields ?? []).map((field) => [field.name, field])));
const representativeField = computed(() => fieldsByName.value.get("representative") ?? null);
// The representative as loaded, kept apart from the picker's live value.
const renderedRepresentative = ref("");
const tabKeys = computed(() => [...(representativeField.value ? ["representative"] : []), ...contactGroups.map((group) => group.key)]);

function field(name: string): ServerFormField {
  const found = fieldsByName.value.get(name);
  if (!found) {
    throw new Error(`Unknown organization form field: ${name}`);
  }
  return found;
}

function tabFieldNames(tab: string): string[] {
  if (tab === "representative") {
    return ["representative"];
  }
  const group = contactGroups.find((candidate) => candidate.key === tab);
  return group ? [`${group.prefix}_name`, `${group.prefix}_email`, `${group.prefix}_phone`] : [];
}

function tabHasServerErrors(tab: string): boolean {
  return tabFieldNames(tab).some((name) => (fieldsByName.value.get(name)?.errors.length ?? 0) > 0);
}

function tabHasErrors(tab: string): boolean {
  return clientTabErrors.value.has(tab) || tabHasServerErrors(tab);
}

function setPane(tab: string) {
  return (element: unknown): void => {
    if (element instanceof HTMLElement) {
      paneElements.set(tab, element);
    } else {
      paneElements.delete(tab);
    }
  };
}

function focusField(element: HTMLElement): void {
  element.scrollIntoView?.({ block: "center" });
  element.focus?.();
}

// Mirrors where the old server-rendered form opened: the representative tab, else the first contact tab with errors.
function openFirstServerErrorTab(): void {
  const errorTab = tabKeys.value.find((tab) => tabHasServerErrors(tab));
  if (errorTab) {
    activeTab.value = errorTab;
  }
}

async function revealFirstInvalidField(form: HTMLFormElement): Promise<void> {
  const errorTabs = new Set<string>();
  for (const [tab, pane] of paneElements) {
    if (pane.querySelector(":invalid")) {
      errorTabs.add(tab);
    }
  }
  clientTabErrors.value = errorTabs;

  const firstInvalid = form.querySelector<HTMLElement>(":invalid");
  if (!firstInvalid) {
    return;
  }
  const tab = [...paneElements].find(([, pane]) => pane.contains(firstInvalid))?.[0];
  if (tab) {
    activeTab.value = tab;
    await nextTick();
  }
  focusField(firstInvalid);
}

async function handleSubmit(): Promise<void> {
  const form = formRef.value;
  if (!form || !payload.value || isSubmitting.value) {
    return;
  }
  if (!validateForm(form)) {
    await revealFirstInvalidField(form);
    return;
  }
  clientTabErrors.value = new Set();

  isSubmitting.value = true;
  submitError.value = "";
  const body = new FormData(form);
  // Cleared first, so a field refused again is marked again (see useFormValidation).
  applyFieldErrors(payload.value.form.fields, {});
  const result = await postForm<OrganizationFormSubmitResponse>(
    props.bootstrap.submitUrl,
    body,
    "Unable to save the organization right now.",
  );
  if (result.ok && result.data?.id) {
    window.location.assign(
      result.data.is_representative
        ? fillUrlTemplate(props.bootstrap.membershipRequestUrlTemplate, "__organization_id__", result.data.id)
        : organizationDetailUrl(result.data.id),
    );
    return;
  }
  isSubmitting.value = false;
  payload.value.form.nonFieldErrors = applyFieldErrors(payload.value.form.fields, result.errors);
  submitError.value = result.error;
  openFirstServerErrorTab();
}

onMounted(async () => {
  try {
    payload.value = await fetchOrganizationFormPayload(props.bootstrap.apiUrl);
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : "Unable to load the organization form right now.";
    return;
  }
  renderedRepresentative.value = representativeField.value?.value ?? "";
  activeTab.value = tabKeys.value[0];
});
</script>

<template>
  <div class="organization-page" data-organization-form-vue-root>
    <div v-if="loadError" class="alert alert-danger" role="alert">{{ loadError }}</div>
    <div v-else-if="!payload" class="text-muted">Loading organization form...</div>
    <form
      v-else
      ref="formRef"
      novalidate
      @submit.prevent="handleSubmit"
      @focusout="onFieldBlur"
      @input="onFieldInput"
      @change="onFieldInput"
    >
      <!-- What the picker showed on load: the server applies a representative change only when the value differs. -->
      <input v-if="!isCreate && representativeField" type="hidden" name="initial-representative" :value="renderedRepresentative" />

      <div v-if="submitError || payload.form.nonFieldErrors.length" class="alert alert-danger" role="alert">
        <div v-if="submitError">{{ submitError }}</div>
        <div v-for="errorItem in payload.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div>
      </div>

      <div v-if="isCreate" class="alert alert-info">
        Create an organization profile only if you are an employee or authorized representative of the organization applying to sponsor AlmaLinux.
        You will be listed as the initial representative.
      </div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">Branding</h3>
        </div>
        <div class="card-body">
          <OrganizationFormField
            :field="field('name')"
            label="Organization name"
            help-text="This is the name we will display publicly for sponsor recognition."
          />
          <OrganizationFormField
            :field="field('website_logo')"
            label="Website logo (URL)"
            type="url"
            help-text="Share a direct link to your logo file, or a link to your brand assets."
          />
          <OrganizationFormField
            :field="field('website')"
            label="Website URL"
            type="url"
            help-text="Enter the URL you want your logo to link to (homepage or a dedicated landing page)."
          />
          <OrganizationFormField :field="field('logo')" label="Accounts logo (upload)" type="file">
            <template v-if="payload.logoUrl">
              <div class="mt-2">
                <img :src="payload.logoUrl" alt="Current uploaded logo" style="max-height: 120px;">
              </div>
              <div class="mt-2">
                <a :href="payload.logoUrl" rel="noopener noreferrer">View current uploaded logo</a>
              </div>
            </template>
          </OrganizationFormField>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">Address</h3>
        </div>
        <div class="card-body">
          <OrganizationFormField :field="field('street')" label="Street" />
          <OrganizationFormField :field="field('city')" label="City" />
          <OrganizationFormField :field="field('state')" label="State / Province / Region" />
          <OrganizationFormField :field="field('postal_code')" label="Postal code" />
          <OrganizationFormField
            :field="field('country_code')"
            label="Country code"
            help-text="Use a 2-letter ISO country code, for example US, CA, or DE."
          />
          <OrganizationFormField
            :field="field('billing_notes')"
            label="Billing notes"
            type="textarea"
            help-text="Printed on your sponsorship invoices, e.g. a purchase order (PO) number."
          />
        </div>
      </div>

      <div class="card card-primary card-outline card-outline-tabs">
        <div class="card-header p-0 border-bottom-0">
          <ul class="nav nav-tabs" role="tablist">
            <li class="pt-2 px-3"><h3 class="card-title">Contacts</h3></li>
            <li v-if="representativeField" class="nav-item">
              <button
                type="button"
                class="nav-link"
                :class="{ active: activeTab === 'representative', 'alx-tab-error': tabHasErrors('representative') }"
                role="tab"
                :aria-selected="activeTab === 'representative'"
                data-contact-tab="representative"
                @click="activeTab = 'representative'"
              >Representative</button>
            </li>
            <li v-for="group in contactGroups" :key="group.key" class="nav-item">
              <button
                type="button"
                class="nav-link"
                :class="{ active: activeTab === group.key, 'alx-tab-error': tabHasErrors(group.key) }"
                role="tab"
                :aria-selected="activeTab === group.key"
                :data-contact-tab="group.key"
                @click="activeTab = group.key"
              >{{ group.label }}</button>
            </li>
          </ul>
        </div>

        <div class="card-body">
          <!-- Inactive panes stay in the form so their inputs are validated and submitted. -->
          <div class="tab-content">
            <div
              v-if="representativeField"
              :ref="setPane('representative')"
              class="tab-pane fade"
              :class="{ 'active show': activeTab === 'representative' }"
              role="tabpanel"
              data-contact-pane="representative"
            >
              <p class="text-muted mb-3">
                The representative is the primary point of contact for the sponsoring organization and is authorized
                to act on behalf of the organization in matters related to the AlmaLinux OS Foundation, including
                voting in elections, changing membership levels, and other official business.
              </p>
              <FormField
                :field="representativeField"
                label="Representative"
                help-text="Select the user who will be the organization's representative."
              >
                <RemoteSelect
                  :id="representativeField.id"
                  :name="representativeField.name"
                  :value="representativeField.value"
                  :label="userLabel(representativeField.value, payload.representativeFullName)"
                  :ajax-url="bootstrap.representativeSearchUrl"
                  placeholder="Search users…"
                  :invalid="representativeField.errors.length > 0"
                  :minimum-input-length="1"
                  :to-choices="userChoices"
                  @change="representativeField.value = $event.id"
                />
              </FormField>
            </div>

            <div
              v-for="group in contactGroups"
              :key="group.key"
              :ref="setPane(group.key)"
              class="tab-pane fade"
              :class="{ 'active show': activeTab === group.key }"
              role="tabpanel"
              :data-contact-pane="group.key"
            >
              <p class="text-muted mb-3">{{ group.description }}</p>
              <OrganizationFormField :field="field(`${group.prefix}_name`)" label="Name" />
              <OrganizationFormField :field="field(`${group.prefix}_email`)" label="Email" type="email" />
              <OrganizationFormField :field="field(`${group.prefix}_phone`)" label="Phone" />
            </div>
          </div>
        </div>
      </div>

      <div class="card organization-form-footer">
        <div class="card-body">
          <div class="mb-0 text-muted">
            By clicking "{{ isCreate ? "Create" : "Save" }}", you acknowledge and agree that, when accepted by AlmaLinux OS Foundation, this application represents a binding
            contract between the parties and commits the applicant to comply with all the terms and conditions of AlmaLinux OS Foundation's Bylaws and such rules and policies as the Board of Directors
            and/or committees may from time to time adopt. Additionally, the applicant hereby acknowledges and consents to the terms set forth in the
            <a :href="bootstrap.privacyPolicyUrl">AlmaLinux OS Foundation Privacy Policy</a>.
          </div>
        </div>
        <div class="card-footer d-flex justify-content-between align-items-center flex-wrap" style="gap: .75rem;">
          <div>
            <a class="btn btn-secondary" :href="bootstrap.cancelUrl" title="Cancel and discard changes">Cancel</a>
          </div>
          <div>
            <button
              type="submit"
              class="btn btn-primary"
              :title="isCreate ? 'Create organization' : 'Save organization changes'"
              :disabled="isSubmitting"
            >{{ isCreate ? "Create" : "Save" }}</button>
          </div>
        </div>
      </div>
    </form>
  </div>
</template>
