<script setup lang="ts">
// The email editor: template picker, subject, HTML and text editors, live previews and, when the
// page supplies the save URLs, Restore/Save/Save as. The page owns the state (useComposeCard)
// and reads the content from it or from the form this card sits in.
import { computed, ref, useId } from "vue";

import ConfirmModal from "../shared/components/ConfirmModal.vue";
import FormField from "../shared/components/FormField.vue";
import GuardedButton from "../shared/components/GuardedButton.vue";
import VueModal from "../shared/components/VueModal.vue";
import CodeEditorField from "./CodeEditorField.vue";
import { htmlPreviewDocument, PREVIEW_UNAVAILABLE_HTML, textPreviewDocument } from "./previewDocument";
import type { ComposeFieldSpec, ComposeVariable } from "./types";
import type { ComposeCardState } from "./useComposeCard";

const props = withDefaults(
  defineProps<{
    compose: ComposeCardState;
    title?: string;
    helpText?: string;
    availableVariables: ComposeVariable[];
    templateSelectorDisabled?: boolean;
    showCard?: boolean;
    subjectField: ComposeFieldSpec;
    htmlContentField: ComposeFieldSpec;
    textContentField: ComposeFieldSpec;
    // Set by a page that saves the content itself and knows whether it has; else against the card's own.
    unsaved?: boolean;
  }>(),
  {
    // Not the false Vue would give an absent flag.
    unsaved: undefined,
    title: "Compose",
    helpText: "Edit the template subject and body.",
    templateSelectorDisabled: false,
    showCard: true,
  },
);

// The state's refs are unwrapped in the template.
const {
  subject, html, text, templateOptions, selectedTemplateId, preview, previewError,
  dirty, restorable, canSave, dialog, dialogError, busy, notice,
} = props.compose;

const templateSelectId = useId();
const newNameId = useId();
const newName = ref("");
const newNameError = ref("");

const htmlPreviewSrcdoc = computed(() => htmlPreviewDocument(previewError.value ? PREVIEW_UNAVAILABLE_HTML : preview.value.html));
const textPreviewSrcdoc = computed(() => textPreviewDocument(previewError.value || preview.value.text));

function formatVariableToken(name: string): string {
  return `{{ ${name} }}`;
}

function onTemplateChange(event: Event): void {
  const value = (event.target as HTMLSelectElement).value;
  void props.compose.pickTemplate(value ? Number(value) : null);
}

function openDialog(kind: "save" | "save-as"): void {
  dialogError.value = "";
  newName.value = "";
  newNameError.value = "";
  dialog.value = kind;
}

function closeDialog(): void {
  dialog.value = null;
}

function submitSaveAs(): void {
  const name = newName.value.trim();
  newNameError.value = name ? "" : "Enter a name for the new template.";
  if (name) {
    void props.compose.saveAs(name);
  }
}

// Puts the cursor in the name field of the dialog that has just opened.
const vFocus = { mounted: (element: HTMLElement) => element.focus() };
</script>

<template>
  <div class="row">
    <div class="col-lg-12">
      <div class="templated-email-compose">
        <div :class="showCard ? 'card' : undefined">
          <div v-if="showCard" class="card-header">
            <div class="d-flex align-items-center justify-content-between flex-wrap" style="gap: .5rem;">
              <h3 class="card-title mb-0">{{ title }}</h3>
              <span class="badge text-bg-warning" :class="{ 'd-none': !(unsaved ?? dirty) }" data-compose-unsaved-badge>Unsaved changes</span>
            </div>
          </div>
          <div :class="showCard ? 'card-body' : undefined">
            <div class="row">
              <div class="col-md-6">
                <div class="text-muted small mb-2">{{ helpText }}</div>

                <FormField :input-id="templateSelectId" label="Email template" help-text="Choosing a template fills in the subject and both versions of the message.">
                  <select
                    :id="templateSelectId"
                    class="form-select"
                    name="email_template_id"
                    :disabled="templateSelectorDisabled || undefined"
                    @change="onTemplateChange"
                  >
                    <option value="">(None)</option>
                    <option
                      v-for="option in templateOptions"
                      :key="option.id"
                      :value="option.id"
                      :selected="option.id === selectedTemplateId"
                    >{{ option.name }}</option>
                  </select>
                </FormField>
                <div v-if="canSave" class="mb-3">
                  <GuardedButton
                    type="button"
                    class="btn btn-outline-secondary btn-sm"
                    data-compose-action="restore"
                    :blocked-reason="restorable ? '' : 'Nothing to restore yet.'"
                    title="Restore last saved content"
                    @click="compose.restore()"
                  >Restore</GuardedButton>
                  <GuardedButton
                    type="button"
                    class="btn btn-outline-primary btn-sm"
                    data-compose-action="save"
                    :blocked-reason="selectedTemplateId === null ? 'Select a template first, or use Save as.' : ''"
                    title="Save to selected template"
                    @click="openDialog('save')"
                  >Save</GuardedButton>
                  <button type="button" class="btn btn-outline-primary btn-sm" data-compose-action="save-as" title="Save as a new template" @click="openDialog('save-as')">Save as&hellip;</button>
                </div>
              </div>

              <div class="col-md-6">
                <div class="card mb-0">
                  <div class="card-header py-2">
                    <h3 class="card-title">Available variables</h3>
                  </div>
                  <!-- Focusable so the keyboard can scroll it. -->
                  <div class="card-body p-0" style="max-height: 240px; overflow: auto;" tabindex="0" role="group" aria-label="Available variables">
                    <table v-if="availableVariables.length" class="table table-sm table-striped mb-0">
                      <thead>
                        <tr>
                          <th style="width: 45%">Variable</th>
                          <th>Example</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="variable in availableVariables" :key="variable.name">
                          <td><code>{{ formatVariableToken(variable.name) }}</code></td>
                          <td><span class="font-monospace">{{ variable.example }}</span></td>
                        </tr>
                      </tbody>
                    </table>
                    <div v-else class="p-3 text-muted small">No variables available yet.</div>
                  </div>
                </div>
              </div>
            </div>

            <div class="row">
              <div class="col-md-12">
                <FormField label="Subject:" :input-id="subjectField.id" :required="subjectField.required" :errors="subjectField.errors">
                  <input
                    :id="subjectField.id"
                    v-model="subject"
                    type="text"
                    name="subject"
                    :class="[subjectField.cssClass, { 'is-invalid': subjectField.errors.length }]"
                    :disabled="subjectField.disabled || undefined"
                    :required="subjectField.required || undefined"
                    v-bind="subjectField.attrs"
                  >
                </FormField>
              </div>
            </div>

            <div class="row">
              <div class="col-md">
                <FormField label="HTML content" :input-id="htmlContentField.id" :errors="htmlContentField.errors">
                  <CodeEditorField
                    :id="htmlContentField.id"
                    v-model="html"
                    label="HTML content"
                    name="html_content"
                    language="html"
                    :disabled="htmlContentField.disabled"
                  />
                </FormField>
              </div>

              <div class="col-md-auto d-flex align-items-center justify-content-center px-1">
                <button
                  type="button"
                  class="btn btn-outline-secondary btn-sm"
                  data-compose-action="copy-html-to-text"
                  title="Copy HTML -> Text (strip formatting)"
                  aria-label="Copy HTML to Text"
                  style="min-width: 3rem;"
                  @click="compose.copyHtmlToText()"
                >
                  &gt;
                </button>
              </div>

              <div class="col-md">
                <FormField label="Text content" :input-id="textContentField.id" :errors="textContentField.errors">
                  <CodeEditorField
                    :id="textContentField.id"
                    v-model="text"
                    label="Text content"
                    name="text_content"
                    language="text"
                    :disabled="textContentField.disabled"
                  />
                </FormField>
              </div>
            </div>

            <hr>

            <div class="row">
              <div class="col-md-6">
                <h5>Rendered preview (HTML, first recipient)</h5>
                <!-- Previews show the email as the recipient sees it, on white: they stay light in dark mode. -->
                <div class="border rounded p-2 bg-white" data-bs-theme="light" style="min-height: 140px;" data-compose-preview="html">
                  <!-- The rendered email is operator-authored: only a sandbox without scripts may show it. -->
                  <iframe
                    title="Rendered HTML preview"
                    sandbox="allow-popups"
                    referrerpolicy="no-referrer"
                    style="display:block;width:100%;height:400px;border:0;background:#fff;"
                    :srcdoc="htmlPreviewSrcdoc"
                  />
                </div>
              </div>
              <div class="col-md-6">
                <h5>Rendered preview (text, first recipient)</h5>
                <div class="border rounded p-2 bg-white" data-bs-theme="light" style="min-height: 140px;" data-compose-preview="text">
                  <iframe
                    title="Rendered text preview"
                    sandbox="allow-popups"
                    referrerpolicy="no-referrer"
                    style="display:block;width:100%;height:400px;border:0;background:#fff;"
                    :srcdoc="textPreviewSrcdoc"
                  />
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- Outside the page's own form: a dialog's fields and submit must not reach it. -->
        <Teleport to="body">
          <ConfirmModal
            v-if="dialog === 'save'"
            title="Save email template"
            confirm-label="Save"
            confirm-class="btn-primary"
            :busy="busy"
            :error="dialogError"
            @confirm="compose.save()"
            @close="closeDialog"
          >
            Overwrite the selected email template with the current subject and contents?
          </ConfirmModal>

          <VueModal v-else-if="dialog === 'save-as'" form title="Save email template as…" :dismissible="!busy" @close="closeDialog" @submit="submitSaveAs">
            <div v-if="dialogError" class="alert alert-danger" role="alert">{{ dialogError }}</div>
            <div class="mb-3">Create a new template from the current subject and contents?</div>
            <FormField label="New template name" :input-id="newNameId" required :errors="newNameError ? [newNameError] : []">
              <input :id="newNameId" v-model="newName" v-focus type="text" class="form-control" required autocomplete="off">
            </FormField>
            <template #footer>
              <button type="button" class="btn btn-secondary" title="Close dialog without applying changes" :disabled="busy" @click="closeDialog">Cancel</button>
              <button type="submit" class="btn btn-primary" title="Create the template" :disabled="busy">Create</button>
            </template>
          </VueModal>

          <VueModal v-if="notice" :title="notice.title" @close="notice = null">
            {{ notice.message }}
            <template #footer>
              <button type="button" class="btn btn-primary" title="Close dialog" @click="notice = null">OK</button>
            </template>
          </VueModal>
        </Teleport>
      </div>
    </div>
  </div>
</template>
