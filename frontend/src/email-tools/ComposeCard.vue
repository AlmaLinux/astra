<script setup lang="ts">
import { computed } from "vue";

import { escapeHtml } from "../shared/html";
import type { ComposeFieldSpec, ComposePreview, ComposeTemplateOption, ComposeVariable } from "./types";

const props = withDefaults(
  defineProps<{
    title?: string;
    helpText?: string;
    templateOptions: ComposeTemplateOption[];
    selectedTemplateId: number | null;
    availableVariables: ComposeVariable[];
    previewUrl: string;
    preview: ComposePreview;
    templateSelectorDisabled?: boolean;
    showCard?: boolean;
    // Given both (only to operators who may save templates), the card offers Restore/Save/Save as;
    // compose-actions.ts posts to them. The Save URL has a `__template_id__` placeholder.
    saveUrlTemplate?: string | null;
    saveAsUrl?: string | null;
    subjectField: ComposeFieldSpec;
    htmlContentField: ComposeFieldSpec;
    textContentField: ComposeFieldSpec;
  }>(),
  {
    title: "Compose",
    helpText: "Edit the template subject and body.",
    templateSelectorDisabled: false,
    showCard: true,
    saveUrlTemplate: undefined,
    saveAsUrl: undefined,
  },
);

const showSaveButtons = computed(() => Boolean(props.saveUrlTemplate && props.saveAsUrl));

function formatVariableToken(name: string): string {
  return `{{ ${name} }}`;
}

const htmlPreviewSrcdoc = computed(() => {
  return props.preview.html || '<span class="text-muted">No preview yet.</span>';
});

const textPreviewSrcdoc = computed(() => {
  if (!props.preview.text) {
    return '<span class="text-muted">No preview yet.</span>';
  }
  return `<pre style="margin:0;white-space:pre-wrap;font-family:inherit;">${escapeHtml(props.preview.text)}</pre>`;
});
</script>

<template>
  <div class="row">
    <div class="col-lg-12">
      <div
        class="templated-email-compose"
        data-templated-email-compose
        :data-compose-preview-url="previewUrl"
        :data-compose-save-url-template="saveUrlTemplate"
        :data-compose-save-as-url="saveAsUrl"
      >
        <slot name="hidden-fields" />
        <div :class="showCard ? 'card card-outline card-success' : undefined">
          <div v-if="showCard" class="card-header">
            <div class="d-flex align-items-center justify-content-between flex-wrap" style="gap: .5rem;">
              <h3 class="card-title mb-0">{{ title }}</h3>
              <span class="badge text-bg-warning d-none" data-compose-unsaved-badge>Unsaved changes</span>
            </div>
          </div>
          <div :class="showCard ? 'card-body' : undefined">
            <div class="row">
              <div class="col-md-6">
                <div class="text-muted small mb-2">{{ helpText }}</div>

                <div class="mb-2">
                  <label class="form-label">Email template</label>
                  <select class="form-select" name="email_template_id" :disabled="templateSelectorDisabled || undefined">
                    <option value="">(None)</option>
                    <option
                      v-for="option in templateOptions"
                      :key="option.id"
                      :value="option.id"
                      :selected="option.id === selectedTemplateId"
                    >{{ option.name }}</option>
                  </select>
                  <small class="form-text text-muted">Selecting a template will populate subject + bodies.</small>
                  <div v-if="showSaveButtons" class="mt-2">
                    <span class="d-inline-block" title="Restore last saved content" data-ready-title="Restore last saved content"><button type="button" class="btn btn-outline-secondary btn-sm" data-compose-action="restore" disabled>Restore</button></span>
                    <span class="d-inline-block" title="Save to selected template" data-ready-title="Save to selected template"><button type="button" class="btn btn-outline-primary btn-sm" data-compose-action="save">Save</button></span>
                    <button type="button" class="btn btn-outline-primary btn-sm" data-compose-action="save-as" title="Save as a new template">Save as&hellip;</button>
                  </div>
                </div>
              </div>

              <div class="col-md-6">
                <div class="card card-outline card-info mb-0">
                  <div class="card-header py-2">
                    <h3 class="card-title">Available variables</h3>
                  </div>
                  <div class="card-body p-0" style="max-height: 240px; overflow: auto;">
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
                <div class="mb-3">
                  <label :for="subjectField.id" class="form-label">Subject:</label>
                  <input
                    :id="subjectField.id"
                    type="text"
                    name="subject"
                    :class="subjectField.cssClass"
                    :value="subjectField.value"
                    :disabled="subjectField.disabled || undefined"
                    :required="subjectField.required || undefined"
                    v-bind="subjectField.attrs"
                  >
                  <div v-for="errorItem in subjectField.errors" :key="errorItem" class="invalid-feedback d-block">{{ errorItem }}</div>
                </div>
              </div>
            </div>

            <div class="row">
              <div class="col-md">
                <label :for="htmlContentField.id" class="form-label">HTML content</label>
                <textarea
                  :id="htmlContentField.id"
                  name="html_content"
                  :rows="htmlContentField.rows"
                  :class="htmlContentField.cssClass"
                  :disabled="htmlContentField.disabled || undefined"
                  v-bind="htmlContentField.attrs"
                >{{ htmlContentField.value }}</textarea>
              </div>

              <div class="col-md-auto d-flex align-items-center justify-content-center px-1">
                <button
                  type="button"
                  class="btn btn-outline-secondary btn-sm"
                  data-compose-action="copy-html-to-text"
                  title="Copy HTML -> Text (strip formatting)"
                  aria-label="Copy HTML to Text"
                  style="min-width: 3rem;"
                >
                  &gt;
                </button>
              </div>

              <div class="col-md">
                <label :for="textContentField.id" class="form-label">Text content</label>
                <textarea
                  :id="textContentField.id"
                  name="text_content"
                  :rows="textContentField.rows"
                  :class="textContentField.cssClass"
                  :disabled="textContentField.disabled || undefined"
                  v-bind="textContentField.attrs"
                >{{ textContentField.value }}</textarea>
              </div>
            </div>

            <hr>

            <div class="row">
              <div class="col-md-6">
                <h5>Rendered preview (HTML, first recipient)</h5>
                <!-- Previews show the email as the recipient sees it, on white: they stay light in dark mode. -->
                <div class="border rounded p-2 bg-white" data-bs-theme="light" style="min-height: 140px;" data-compose-preview="html">
                  <iframe
                    data-compose-preview-iframe="1"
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
                    data-compose-preview-iframe="1"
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

        <!-- templated_email.js opens these and reports their confirmation as compose events. -->
        <template v-if="showSaveButtons">
          <div data-compose-modal="save">
            <div class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">
              <div class="modal-dialog" role="document">
                <div class="modal-content">
                  <div class="modal-header">
                    <h5 class="modal-title">Save email template</h5>
                    <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close" title="Close dialog"></button>
                  </div>
                  <div class="modal-body">
                    <div class="mb-3">Overwrite the selected email template with the current subject and contents?</div>
                    <form class="m-0">
                      <div class="d-flex justify-content-between">
                        <button type="button" class="btn btn-secondary" data-bs-dismiss="modal" aria-label="Cancel" title="Close dialog without applying changes">Cancel</button>
                        <button type="submit" class="btn btn-primary" title="Confirm and apply this action">Save</button>
                      </div>
                    </form>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <div data-compose-modal="save-as">
            <div class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">
              <div class="modal-dialog" role="document" style="text-align: left;">
                <div class="modal-content">
                  <div class="modal-header">
                    <h5 class="modal-title">Save email template as…</h5>
                    <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close" title="Close dialog"></button>
                  </div>
                  <div class="modal-body">
                    <div class="mb-3">Create a new template from the current subject and contents?</div>
                    <form class="m-0">
                      <div class="mb-3">
                        <label class="form-label">New template name</label>
                        <input type="text" class="form-control" name="name" required autocomplete="off" autofocus>
                      </div>
                      <div class="d-flex justify-content-between">
                        <button type="button" class="btn btn-secondary" data-bs-dismiss="modal" aria-label="Cancel" title="Close dialog without applying changes">Cancel</button>
                        <button type="submit" class="btn btn-primary" title="Confirm and apply this action">Create</button>
                      </div>
                    </form>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </template>

        <!-- Notice modal: templated_email.js fills the title and body to report outcomes. -->
        <div data-compose-modal="notice">
          <div class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">
            <div class="modal-dialog" role="document" style="text-align: left;">
              <div class="modal-content">
                <div class="modal-header">
                  <h5 class="modal-title"></h5>
                  <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close" title="Close dialog"></button>
                </div>
                <div class="modal-body"></div>
                <div class="modal-footer">
                  <button type="button" class="btn btn-primary" data-bs-dismiss="modal" title="Close dialog">OK</button>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
