<script setup lang="ts">
// The email editor: template picker, subject, HTML and text editors, live previews and, when the
// page supplies the save URLs, Restore/Save/Save as. The page owns the state (useComposeCard)
// and reads the content from it or from the form this card sits in.
import { computed, ref, useId } from "vue";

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
    // For a message to one person, which must not replace everybody's: only Save as stays.
    hideSave?: boolean;
    // Said in the dialog about a standard mail, on the page that sends.
    sendHint?: string;
  }>(),
  {
    // Not the false Vue would give an absent flag.
    unsaved: undefined,
    title: "Compose",
    helpText: "Edit the template subject and body.",
    templateSelectorDisabled: false,
    showCard: true,
    hideSave: false,
    sendHint: "",
  },
);

// The state's refs are unwrapped in the template.
const {
  subject, html, text, templateOptions, selectedTemplateId, preview, previewError,
  dirty, restorable, canSave, dialog, dialogError, busy, notice, uses,
} = props.compose;

const templateName = computed(() => templateOptions.value.find((option) => option.id === selectedTemplateId.value)?.name ?? "");

// What a standard mail is, and what saving over it reaches.
const standardMail = computed(() => {
  const { membership_types: types = [], purpose = null } = uses.value ?? {};
  const approvals = "for all future approvals";
  const known = {
    approved: ["their membership request is approved", approvals],
    renewal_approved: ["their membership renewal is approved", approvals],
    rejected: ["their request is rejected", "for all future rejections"],
    rfi: ["the committee asks them for more information", "for all future requests"],
  };
  const [when, reach] = types.length
    ? [`their ${types.join(" or ")} request is approved`, approvals]
    : purpose
      ? known[purpose]
      : ["", "for everyone who gets it from now on"];
  return { use: when ? `is the mail everyone gets when ${when}.` : "is a mail Astra sends itself.", reach };
});

const subjectInput = ref<HTMLInputElement | null>(null);
const htmlEditor = ref<InstanceType<typeof CodeEditorField> | null>(null);
const textEditor = ref<InstanceType<typeof CodeEditorField> | null>(null);

/** Puts the cursor where the server says a mistake is. */
function goTo(part: "subject" | "html" | "text", line: number): void {
  if (part === "subject") {
    subjectInput.value?.focus();
  } else {
    (part === "html" ? htmlEditor : textEditor).value?.goToLine(line);
  }
}

defineExpose({ goTo });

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

function openSaveAs(): void {
  dialogError.value = "";
  newName.value = "";
  newNameError.value = "";
  dialog.value = "save-as";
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
                    v-if="!hideSave"
                    type="button"
                    class="btn btn-outline-primary btn-sm"
                    data-compose-action="save"
                    :blocked-reason="selectedTemplateId === null ? 'Select a template first, or use Save as.' : ''"
                    title="Save to selected template"
                    @click="compose.askSave()"
                  >Save</GuardedButton>
                  <button type="button" class="btn btn-outline-primary btn-sm" data-compose-action="save-as" title="Save as a new template" @click="openSaveAs">Save as&hellip;</button>
                </div>
              </div>

              <div class="col-md-6">
                <div class="card mb-0">
                  <div class="card-header py-2">
                    <h3 class="card-title">Available variables</h3>
                  </div>
                  <!-- Focusable so the keyboard can scroll it. -->
                  <div class="card-body p-0" style="max-height: 240px; overflow: auto;" tabindex="0" role="group" aria-label="Available variables">
                    <table v-if="availableVariables.length" class="table table-sm table-striped text-break mb-0">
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
                    ref="subjectInput"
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
                    ref="htmlEditor"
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
                  class="btn btn-outline-secondary btn-sm text-nowrap"
                  data-compose-action="copy-html-to-text"
                  title="Replace the text version with the HTML content, without its formatting"
                  :disabled="textContentField.disabled"
                  @click="compose.copyHtmlToText()"
                >
                  Copy to text version
                </button>
              </div>

              <div class="col-md">
                <FormField label="Text content" :input-id="textContentField.id" :errors="textContentField.errors">
                  <CodeEditorField
                    :id="textContentField.id"
                    ref="textEditor"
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
                <!-- Previews show the email as the recipient sees it, on white: they stay light in dark mode.
                     Each new text gets a new frame (the key): changing a frame's document would add a
                     history entry, and Back would step through previews instead of leaving the page. -->
                <div class="border rounded p-2 bg-white" data-bs-theme="light" style="min-height: 140px;" data-compose-preview="html">
                  <!-- The rendered email is operator-authored: only a sandbox without scripts may show it. -->
                  <iframe
                    :key="htmlPreviewSrcdoc"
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
                    :key="textPreviewSrcdoc"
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
          <VueModal
            v-if="dialog === 'save' && uses"
            :title="!uses.can_change ? 'You can\'t change this template' : uses.protected ? 'Change the standard mail?' : `Save changes to ${templateName}?`"
            :dismissible="!busy"
            @close="closeDialog"
          >
            <div v-if="dialogError" class="alert alert-danger" role="alert">{{ dialogError }}</div>
            <p v-if="!uses.can_change" class="mb-0">It is one Astra sends itself. You can save it under another name.</p>
            <template v-else-if="uses.protected">
              <p><b>{{ templateName }}</b> {{ standardMail.use }}</p>
              <div class="alert alert-warning">Saving replaces it {{ standardMail.reach }}. There is no undo.</div>
              <p v-if="sendHint" class="mb-0">{{ sendHint }}</p>
            </template>
            <p v-else class="mb-0">It gets the current subject and contents. There is no undo.</p>
            <template #footer>
              <button type="button" class="btn btn-outline-secondary" title="Close dialog without saving" :disabled="busy" @click="closeDialog">Cancel</button>
              <button v-if="uses.protected" type="button" class="btn btn-outline-primary" title="Create a new template instead" :disabled="busy" @click="openSaveAs">Save as new</button>
              <button
                v-if="uses.can_change"
                type="button"
                class="btn"
                :class="uses.protected ? 'btn-danger' : 'btn-primary'"
                title="Overwrite the template"
                :disabled="busy"
                @click="compose.save()"
              >{{ uses.protected ? "Change for everyone" : "Save" }}</button>
            </template>
          </VueModal>

          <VueModal v-else-if="dialog === 'save-as'" form title="Save email template as…" :dismissible="!busy" @close="closeDialog" @submit="submitSaveAs">
            <div v-if="dialogError" class="alert alert-danger" role="alert">{{ dialogError }}</div>
            <div class="mb-3">Create a new template from the current subject and contents?</div>
            <FormField label="New template name" :input-id="newNameId" required :errors="newNameError ? [newNameError] : []">
              <input :id="newNameId" v-model="newName" v-focus type="text" class="form-control" required autocomplete="off">
            </FormField>
            <template #footer>
              <button type="button" class="btn btn-outline-secondary" title="Close dialog without applying changes" :disabled="busy" @click="closeDialog">Cancel</button>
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
