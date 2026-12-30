<script setup lang="ts">
import { onMounted, ref } from "vue";

import ConfirmationNotice from "../shared/components/ConfirmationNotice.vue";
import ConfirmModal from "../shared/components/ConfirmModal.vue";
import GuardedButton from "../shared/components/GuardedButton.vue";
import { vStackedTable } from "../shared/stackedTable";
import { fillUrlTemplate } from "../shared/urlTemplates";
import { fetchEmailTemplatesPayload, type EmailTemplateListItem, type EmailTemplatesBootstrap, type EmailTemplatesPayload } from "./types";

const props = defineProps<{
  bootstrap: EmailTemplatesBootstrap;
}>();

const payload = ref<EmailTemplatesPayload | null>(null);
const loadError = ref("");
const deleteTarget = ref<EmailTemplateListItem | null>(null);
const confirmation = ref<InstanceType<typeof ConfirmationNotice> | null>(null);

async function loadPayload(): Promise<void> {
  try {
    payload.value = await fetchEmailTemplatesPayload(props.bootstrap.apiUrl);
  } catch {
    loadError.value = "Unable to load email templates right now.";
  }
}

function editUrl(template: EmailTemplateListItem): string {
  return fillUrlTemplate(props.bootstrap.editUrlTemplate, "__template_id__", template.id);
}

function deleteUrl(template: EmailTemplateListItem): string {
  return fillUrlTemplate(props.bootstrap.deleteUrlTemplate, "__template_id__", template.id);
}

async function onDeleted(): Promise<void> {
  const done = `Deleted template: ${deleteTarget.value?.name}.`;
  deleteTarget.value = null;
  await loadPayload();
  await confirmation.value!.show(done);
}

onMounted(loadPayload);
</script>

<template>
  <div data-email-templates-vue-root>
    <div v-if="loadError" class="alert alert-danger" role="alert">{{ loadError }}</div>
    <ConfirmationNotice ref="confirmation" />
    <div class="row">
      <div class="col-lg-12">
        <div class="card card-outline card-primary">
          <div class="card-header d-flex align-items-center">
            <h3 class="card-title mb-0">Email templates</h3>
            <a class="btn btn-primary btn-sm ms-auto" :href="bootstrap.createUrl" title="Create a new email template">New template</a>
          </div>
          <div class="card-body p-0">
            <div class="table-responsive">
              <table v-stacked-table class="table table-striped mb-0">
                <thead>
                  <tr>
                    <th style="width: 30%">Name</th>
                    <th>Description</th>
                    <th style="width: 18%">Actions</th>
                  </tr>
                </thead>
                <tbody v-if="payload === null && !loadError">
                  <tr>
                    <td colspan="3" class="p-3 text-muted">Loading email templates...</td>
                  </tr>
                </tbody>
                <tbody v-else-if="payload">
                  <tr v-for="template in payload.templates" :key="template.id">
                    <td class="stack-title text-break">
                      <span class="font-monospace">{{ template.name }}</span>
                      <span v-if="template.isLocked" class="badge text-bg-secondary ms-2" title="Referenced by app configuration">Locked</span>
                    </td>
                    <td class="text-muted">{{ template.description }}</td>
                    <td class="stack-actions text-nowrap">
                      <a class="btn btn-outline-primary btn-sm" :href="editUrl(template)" title="Edit this template">Edit</a>
                      <GuardedButton
                        v-if="template.isLocked"
                        type="button"
                        class="btn btn-outline-danger btn-sm"
                        blocked-reason="This template is referenced by the app configuration and cannot be deleted."
                        title="Delete this template"
                      >
                        Delete
                      </GuardedButton>
                      <button
                        v-else
                        type="button"
                        class="btn btn-outline-danger btn-sm"
                        title="Delete this template"
                        @click="deleteTarget = template"
                      >
                        Delete
                      </button>
                    </td>
                  </tr>
                  <tr v-if="payload.templates.length === 0">
                    <td colspan="3" class="p-3 text-muted">No templates yet.</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
    </div>

    <ConfirmModal
      v-if="deleteTarget"
      id="email-template-delete-modal"
      title="Delete email template?"
      confirm-label="Delete"
      confirm-title="Delete this template"
      :action-url="deleteUrl(deleteTarget)"
      @done="onDeleted"
      @close="deleteTarget = null"
    >
      Delete template: <strong>{{ deleteTarget.name }}</strong>
      <p class="mb-0">This cannot be undone.</p>
    </ConfirmModal>
  </div>
</template>