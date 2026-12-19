<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from "vue";

import { applyFieldErrors, postForm } from "../shared/http";
import ConfirmModal from "../shared/components/ConfirmModal.vue";
import FormField from "../shared/components/FormField.vue";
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

const props = defineProps<{
  bootstrap: EmailTemplateEditorBootstrap;
}>();

const payload = ref<EmailTemplateEditorPayload | null>(null);
const loadError = ref("");
const formEl = ref<HTMLFormElement | null>(null);
const saving = ref(false);
const successMessage = ref("");
const deleteModalOpen = ref(false);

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

const subjectField = computed(() => toComposeFieldSpec(templateField("subject")));
const htmlContentField = computed(() => toComposeFieldSpec(templateField("html_content")));
const textContentField = computed(() => toComposeFieldSpec(templateField("text_content")));

async function save(): Promise<void> {
  const current = payload.value;
  if (current === null || formEl.value === null) {
    return;
  }
  saving.value = true;
  successMessage.value = "";
  // FormData picks up the compose textareas, which templated_email.js keeps in sync with its editors.
  const body = new FormData(formEl.value);
  // The compose inputs aren't v-model bound; keep the payload in step so a re-render doesn't revert them.
  for (const field of current.form.fields) {
    const posted = body.get(field.name);
    if (typeof posted === "string") {
      field.value = posted;
    }
  }
  const result = await postForm<{ id: number }>(props.bootstrap.submitUrl, body);
  saving.value = false;
  current.form.nonFieldErrors = applyFieldErrors(current.form.fields, result.errors);
  if (!result.ok) {
    if (result.error) {
      current.form.nonFieldErrors.push(result.error);
    }
    return;
  }
  if (current.template === null) {
    window.location.assign(fillUrlTemplate(props.bootstrap.editUrlTemplate, "__template_id__", result.data!.id));
    return;
  }
  current.template.name = templateField("name")?.value ?? current.template.name;
  successMessage.value = `Saved template: ${current.template.name}.`;
  // The saved content is the new reference point for the compose card's "Unsaved changes" badge.
  for (const compose of window.TemplatedEmailComposeRegistry?.getAll() ?? []) {
    compose.markBaseline();
  }
}

function onDeleted(): void {
  window.location.assign(props.bootstrap.listUrl);
}

onMounted(async () => {
  try {
    payload.value = await fetchEmailTemplateEditorPayload(props.bootstrap.apiUrl);
  } catch {
    loadError.value = "Unable to load the email template right now.";
    return;
  }
  // templated_email.js binds to the compose card, which renders once the payload is in.
  await nextTick();
  window.TemplatedEmailComposeRegistry?.initAll(document);
});
</script>

<template>
  <div data-email-template-editor-vue-root>
    <div v-if="loadError" class="alert alert-danger" role="alert">{{ loadError }}</div>
    <div v-else-if="payload === null" class="text-muted">Loading email template...</div>
    <form v-else ref="formEl" @submit.prevent="save">
      <div v-if="successMessage" class="alert alert-success" role="status">{{ successMessage }}</div>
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
                  :disabled="templateField(fieldName)?.disabled"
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
        :template-options="payload.compose.templateOptions"
        :selected-template-id="payload.compose.selectedTemplateId"
        :template-selector-disabled="payload.mode === 'edit'"
        :available-variables="payload.compose.availableVariables"
        :preview-url="bootstrap.previewUrl"
        :preview="payload.compose.preview"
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

              <span v-if="systemTemplateBlocked" class="text-muted small ms-auto" data-system-template-blocked>
                This is a system template. Changing it needs the system email template permission.
              </span>
              <button
                type="submit"
                class="btn btn-success"
                :class="systemTemplateBlocked ? '' : 'ms-auto'"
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

    <ConfirmModal
      v-if="deleteModalOpen && payload?.template && bootstrap.deleteUrl"
      id="email-template-delete-modal"
      title="Delete email template?"
      confirm-label="Delete"
      confirm-title="Delete this template"
      :action-url="bootstrap.deleteUrl"
      @done="onDeleted"
      @close="deleteModalOpen = false"
    >
      Delete template: <strong>{{ payload.template.name }}</strong>
      <p class="mb-0">This cannot be undone.</p>
    </ConfirmModal>
  </div>
</template>
