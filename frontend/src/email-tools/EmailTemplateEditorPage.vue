<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import { applyFieldErrors, postForm } from "../shared/http";
import ConfirmationNotice from "../shared/components/ConfirmationNotice.vue";
import ConfirmModal from "../shared/components/ConfirmModal.vue";
import FormField from "../shared/components/FormField.vue";
import FormProblemLine from "../shared/components/FormProblemLine.vue";
import LeaveDialog from "../shared/components/LeaveDialog.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { useUnsavedChanges } from "../shared/composables/useUnsavedChanges";
import { leavePage } from "../shared/leaving";
import GuardedButton from "../shared/components/GuardedButton.vue";
import { fieldAttrs, fieldClass } from "../shared/serverForm";
import { fillUrlTemplate } from "../shared/urlTemplates";
import ComposeCard from "./ComposeCard.vue";
import {
  fetchEmailTemplateEditorPayload,
  toComposeFieldSpec,
  type EmailTemplateEditorBootstrap,
  type EmailTemplateEditorField,
  type EmailTemplateEditorPayload,
} from "./types";
import { useComposeCard } from "./useComposeCard";

const props = defineProps<{
  bootstrap: EmailTemplateEditorBootstrap;
}>();

const compose = useComposeCard({
  previewUrl: () => props.bootstrap.previewUrl,
  saveAsUrl: props.bootstrap.createUrl,
  extraSaveAsFields: { announce: "1" },
  onTemplateCreated: (id) => openTemplate(id),
});
const { validateForm, showRefusal, problem, onFieldBlur, onFieldInput } = useFormValidation();

const payload = ref<EmailTemplateEditorPayload | null>(null);
const loadError = ref("");
const formEl = ref<HTMLFormElement | null>(null);
const saving = ref(false);
const confirmation = ref<InstanceType<typeof ConfirmationNotice> | null>(null);
const deleteModalOpen = ref(false);
const guard = useUnsavedChanges(formEl, { name: () => payload.value?.template?.name ?? "" });

const fieldLabels: Record<string, string> = {
  name: "Name",
  description: "Description",
};

const fieldByName = computed<Record<string, EmailTemplateEditorField>>(() => (
  Object.fromEntries((payload.value?.form.fields ?? []).map((field) => [field.name, field]))
));

function templateField(name: string): EmailTemplateEditorField | null {
  return fieldByName.value[name] || null;
}

// The server refuses these saves too; disabling Save just says why before the operator tries.
const systemTemplateBlocked = computed(() => {
  const current = payload.value;
  if (current === null || current.canEditSystemTemplates) {
    return false;
  }
  const typedName = String(templateField("name")?.value ?? "").trim();
  return [current.template?.name, typedName].some((name) => name !== undefined && current.systemTemplateNames.includes(name));
});

// One of Astra's own emails, to someone who may not change it: read it, or start a copy.
const readOnly = computed(() => {
  const current = payload.value;
  return current?.template != null && !current.canEditSystemTemplates && current.systemTemplateNames.includes(current.template.name);
});

function contentField(name: string) {
  const spec = toComposeFieldSpec(templateField(name));
  return readOnly.value ? { ...spec, disabled: true } : spec;
}

const subjectField = computed(() => contentField("subject"));
const htmlContentField = computed(() => contentField("html_content"));
const textContentField = computed(() => contentField("text_content"));

function openTemplate(id: number): void {
  leavePage(fillUrlTemplate(props.bootstrap.editUrlTemplate, "__template_id__", id));
}

/** For a post after which the editor moves on: the server then has the next page say what was done. */
function announce(body: FormData = new FormData()): FormData {
  body.set("announce", "1");
  return body;
}

async function save(): Promise<void> {
  const current = payload.value;
  const form = formEl.value;
  if (current === null || form === null || !validateForm(form)) {
    return;
  }
  saving.value = true;
  confirmation.value!.clear();
  // The compose card's inputs (the editors post through hidden inputs) are part of the form.
  const sent = guard.snapshot();
  const body = new FormData(form);
  if (current.template === null) {
    announce(body);
  }
  // Cleared first, so a field refused again is marked again (see useFormValidation).
  applyFieldErrors(current.form.fields, {});
  const result = await postForm<{ id: number }>(props.bootstrap.submitUrl, body);
  saving.value = false;
  current.form.nonFieldErrors = applyFieldErrors(current.form.fields, result.errors);
  if (!result.ok) {
    if (result.error) {
      current.form.nonFieldErrors.push(result.error);
    }
    await showRefusal(form);
    return;
  }
  if (current.template === null) {
    openTemplate(result.data!.id);
    return;
  }
  current.template.name = templateField("name")?.value ?? current.template.name;
  // What Restore goes back to.
  compose.markSaved();
  await guard.markSaved(sent);
  await confirmation.value!.show(`Saved template: ${current.template.name}.`);
}

function onDeleted(): void {
  leavePage(props.bootstrap.listUrl);
}

onMounted(async () => {
  try {
    payload.value = await fetchEmailTemplateEditorPayload(props.bootstrap.apiUrl);
  } catch {
    loadError.value = "Unable to load the email template right now.";
    return;
  }
  const { compose: composePayload } = payload.value;
  const text = (name: string): string => String(templateField(name)?.value ?? "");
  compose.templateOptions.value = composePayload.templateOptions;
  compose.load({ subject: text("subject"), html: text("html_content"), text: text("text_content") }, composePayload.selectedTemplateId);
  // The API already rendered the first preview.
  compose.preview.value = composePayload.preview;
  await guard.markSaved();
});
</script>

<template>
  <div data-email-template-editor-vue-root>
    <div v-if="loadError" class="alert alert-danger" role="alert">{{ loadError }}</div>
    <div v-else-if="payload === null" class="text-muted">Loading email template...</div>
    <form v-else ref="formEl" novalidate @submit.prevent="save" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
      <div v-if="readOnly" class="alert alert-warning" data-system-template-blocked>
        You can't change this template. It is one Astra sends itself. You can save it under another name.
      </div>
      <ConfirmationNotice ref="confirmation" />
      <div v-if="payload.form.nonFieldErrors.length" class="alert alert-danger" role="alert">
        <div v-for="errorItem in payload.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div>
      </div>

      <div class="row">
        <div class="col-lg-12">
          <div class="card card-outline card-secondary">
            <div class="card-header">
              <h3 class="card-title">Template details</h3>
            </div>
            <div class="card-body">
              <FormField
                v-for="fieldName in ['name', 'description']"
                :key="fieldName"
                :class="fieldName === 'description' ? 'mb-0' : ''"
                :label="`${fieldLabels[fieldName]}:`"
                :field="templateField(fieldName)"
              >
                <input
                  v-if="templateField(fieldName)"
                  :id="templateField(fieldName)?.id"
                  v-model="templateField(fieldName)!.value"
                  :name="fieldName"
                  type="text"
                  :class="fieldClass(templateField(fieldName))"
                  :disabled="readOnly || templateField(fieldName)?.disabled"
                  :required="templateField(fieldName)?.required"
                  v-bind="fieldAttrs(templateField(fieldName))"
                >
              </FormField>
              <div v-if="payload.template?.isLocked" class="text-muted small mt-1">This template is referenced by the app configuration and cannot be renamed.</div>
            </div>
          </div>
        </div>
      </div>

      <ComposeCard
        :compose="compose"
        :unsaved="guard.unsaved.value"
        :template-selector-disabled="payload.mode === 'edit'"
        :available-variables="payload.compose.availableVariables"
        :subject-field="subjectField"
        :html-content-field="htmlContentField"
        :text-content-field="textContentField"
      />

      <div class="row">
        <div class="col-lg-12">
          <div class="card card-outline card-primary">
            <div class="card-body d-flex align-items-center flex-wrap" style="gap: .75rem;">
              <a class="btn btn-outline-secondary" :href="bootstrap.listUrl" title="Back to the template list">Back</a>

              <div class="flex-grow-1 text-center">
                <button
                  v-if="payload.template && !payload.template.isLocked && bootstrap.deleteUrl"
                  type="button"
                  class="btn btn-outline-danger"
                  title="Delete this template"
                  @click="deleteModalOpen = true"
                >
                  Delete
                </button>
                <GuardedButton
                  v-else-if="payload.template && payload.template.isLocked"
                  type="button"
                  class="btn btn-outline-danger"
                  blocked-reason="This template is referenced by the app configuration and cannot be deleted."
                  title="Delete this template"
                >
                  Delete
                </GuardedButton>
              </div>

              <span v-if="systemTemplateBlocked && !readOnly" class="text-muted small ms-auto" data-system-template-blocked>
                This is a system template. Changing it needs the system email template permission.
              </span>
              <FormProblemLine :problem="problem" prefix="Not saved yet" class="text-end" :class="systemTemplateBlocked && !readOnly ? '' : 'ms-auto'" />
              <button
                v-if="readOnly"
                type="button"
                class="btn btn-primary"
                title="Save as a new template"
                @click="compose.dialog.value = 'save-as'"
              >
                Save as&hellip;
              </button>
              <button
                v-else
                type="submit"
                class="btn btn-primary"
                title="Save template changes"
                :disabled="saving || systemTemplateBlocked"
              >
                Save
              </button>
            </div>
          </div>
        </div>
      </div>
    </form>

    <LeaveDialog :guard="guard" />

    <ConfirmModal
      v-if="deleteModalOpen && payload?.template && bootstrap.deleteUrl"
      id="email-template-delete-modal"
      title="Delete email template?"
      confirm-label="Delete"
      confirm-title="Delete this template"
      :action-url="bootstrap.deleteUrl"
      :action-body="announce()"
      @done="onDeleted"
      @close="deleteModalOpen = false"
    >
      Delete template: <strong>{{ payload.template.name }}</strong>
      <p class="mb-0">This cannot be undone.</p>
    </ConfirmModal>
  </div>
</template>
