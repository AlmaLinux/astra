<script setup lang="ts">
import { onMounted, ref } from "vue";

import ConfirmationNotice from "../shared/components/ConfirmationNotice.vue";
import ConfirmModal from "../shared/components/ConfirmModal.vue";
import FormField from "../shared/components/FormField.vue";
import GuardedButton from "../shared/components/GuardedButton.vue";
import { copyToClipboard } from "../shared/clipboard";
import { formatUtcDateTime } from "../shared/dateFormatting";
import { formatFileSize } from "../shared/fileSize";
import { postForm } from "../shared/http";
import { vStackedTable } from "../shared/stackedTable";
import { fetchMailImagesPayload, type MailImageItem, type MailImagesBootstrap, type MailImagesPayload } from "./types";

const props = defineProps<{
  bootstrap: MailImagesBootstrap;
}>();

const payload = ref<MailImagesPayload | null>(null);
const loadError = ref("");
const deleteTarget = ref<MailImageItem | null>(null);
const busy = ref(false);
const confirmation = ref<InstanceType<typeof ConfirmationNotice> | null>(null);
const errorMessages = ref<string[]>([]);
const uploadErrors = ref<Record<string, string[]>>({});

async function loadPayload(): Promise<void> {
  try {
    payload.value = await fetchMailImagesPayload(props.bootstrap.apiUrl);
  } catch {
    loadError.value = "Unable to load images right now.";
  }
}

async function upload(event: Event): Promise<void> {
  const form = event.target as HTMLFormElement;
  busy.value = true;
  const result = await postForm(props.bootstrap.uploadUrl, new FormData(form));
  busy.value = false;
  uploadErrors.value = result.errors;
  errorMessages.value = result.error ? [result.error] : [];
  confirmation.value!.clear();
  if (result.ok) {
    form.reset();
    await loadPayload();
    await confirmation.value!.show("Uploaded image.");
  }
}

function deleteBody(image: MailImageItem): FormData {
  const body = new FormData();
  body.append("key", image.key);
  return body;
}

async function onDeleted(): Promise<void> {
  deleteTarget.value = null;
  uploadErrors.value = {};
  errorMessages.value = [];
  await loadPayload();
  await confirmation.value!.show("Deleted image.");
}

/** Why this person may not replace or delete the image; "" when they may. */
function withheld(image: MailImageItem): string {
  return image.usedBySystemEmail && !payload.value?.canEditSystemTemplates
    ? "Astra's own emails use this image. Changing it needs the system email template permission."
    : "";
}

const copiedKey = ref("");

async function copyAddress(image: MailImageItem): Promise<void> {
  if (await copyToClipboard(image.url)) {
    copiedKey.value = image.key;
  }
}

onMounted(loadPayload);
</script>

<template>
  <div data-mail-images-vue-root>
    <div v-if="loadError" class="alert alert-danger" role="alert">{{ loadError }}</div>
    <div v-else-if="payload === null" class="text-muted">Loading images...</div>
    <template v-else>
      <ConfirmationNotice ref="confirmation" />
      <div v-if="errorMessages.length" class="alert alert-danger" role="alert">
        <div v-for="message in errorMessages" :key="message">{{ message }}</div>
      </div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title mb-0">How to use images in email templates</h3>
        </div>
        <div class="card-body">
          <div class="mb-2">Upload images for use in email templates.</div>
          <div class="mb-0">
            You can reference an image in two ways:
            <ul class="mb-0">
              <li>
                Inline (embedded) image:
                <code>{{ `<img src="{% inline_image '${payload.exampleImageUrl}' %}" />` }}</code>
                <span class="text-muted">
                  (when sending, the app embeds the image by reading it from storage, so the URL does not need to be reachable from the Django server via HTTP)
                </span>
              </li>
              <li>
                External URL:
                <code>{{ `<img src="${payload.exampleImageUrl}" />` }}</code>
              </li>
            </ul>
            <div class="text-muted mt-2">
              Notes: previews rewrite <code>{% inline_image ... %}</code> to a plain URL so your browser can display it.
              Plain-text previews drop images and any <code>{% ... %}</code> tags.
            </div>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title mb-0">Upload</h3>
        </div>
        <div class="card-body">
          <form class="mb-0" @submit.prevent="upload">
            <div class="row gx-2">
              <FormField class="col-md-5" label="Folder (optional)" input-id="mail-images-upload-path" :errors="uploadErrors.upload_path">
                <input
                  id="mail-images-upload-path"
                  type="text"
                  class="form-control"
                  :class="{ 'is-invalid': uploadErrors.upload_path }"
                  name="upload_path"
                  placeholder="e.g. logos"
                  autocomplete="off"
                >
                <template #help>Stored under <code>{{ payload.mailImagesPrefix }}</code>. Do not include <code>..</code>.</template>
              </FormField>

              <FormField class="col-md-5" label="File" input-id="mail-images-upload-files" :errors="uploadErrors.file">
                <input
                  id="mail-images-upload-files"
                  type="file"
                  class="form-control"
                  :class="{ 'is-invalid': uploadErrors.file }"
                  name="file"
                  accept="image/png,image/jpeg,image/gif,image/webp"
                >
              </FormField>

              <div class="mb-3 col-md-2 d-flex align-items-end">
                <div class="w-100">
                  <div class="form-check mb-2">
                    <input id="mail-images-overwrite" type="checkbox" class="form-check-input" name="overwrite" value="1">
                    <label class="form-check-label" for="mail-images-overwrite">Overwrite</label>
                  </div>
                  <button type="submit" class="btn btn-primary w-100" title="Upload selected images" :disabled="busy">Upload</button>
                </div>
              </div>
            </div>
          </form>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title mb-0">Stored images</h3>
        </div>
        <div class="card-body p-0 table-responsive">
          <table v-stacked-table class="table table-striped mb-0">
            <thead>
              <tr>
                <th style="width: 140px;">Preview</th>
                <th>File name</th>
                <th style="width: 140px;">Size</th>
                <th style="width: 220px;">Modified</th>
                <th style="width: 420px;">URL</th>
                <th class="text-end" style="width: 160px;">Actions</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="image in payload.images" :key="image.key">
                <td class="stack-first">
                  <!-- White tile in both themes: email images are made for a light background. -->
                  <img :src="image.url" :alt="image.relativeKey" style="max-width: 120px; max-height: 64px; object-fit: contain; background: #fff;">
                </td>
                <td>
                  <div class="small text-muted">{{ payload.mailImagesPrefix }}</div>
                  <div class="fw-bold">{{ image.relativeKey }}</div>
                  <div v-if="withheld(image)" class="small text-muted" style="min-width: 14rem;">{{ withheld(image) }}</div>
                </td>
                <td class="text-muted text-nowrap stack-inline">{{ formatFileSize(image.sizeBytes) }}</td>
                <td class="text-muted stack-inline">{{ formatUtcDateTime(image.modifiedAt, { seconds: true }) }}</td>
                <td>
                  <div class="input-group input-group-sm flex-nowrap">
                    <input type="text" class="form-control" :value="image.url" aria-label="Image address" readonly>
                    <button type="button" class="btn btn-outline-secondary" title="Copy this image's address" @click="copyAddress(image)">
                      {{ copiedKey === image.key ? "Copied" : "Copy" }}
                    </button>
                  </div>
                </td>
                <td class="text-end stack-actions">
                  <a class="btn btn-sm btn-outline-secondary me-2 me-md-0" :href="image.url" target="_blank" rel="noopener" title="Download this image">Download</a>
                  <GuardedButton
                    type="button"
                    class="btn btn-sm btn-outline-danger"
                    :blocked-reason="withheld(image)"
                    title="Delete this image"
                    @click="deleteTarget = image"
                  >Delete</GuardedButton>
                </td>
              </tr>
              <tr v-if="payload.images.length === 0">
                <td colspan="6" class="p-3 text-muted">No images found.</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <ConfirmModal
        v-if="deleteTarget"
        id="delete-mail-image-modal"
        title="Delete image"
        confirm-label="Delete"
        confirm-title="Delete this image"
        :action-url="bootstrap.deleteUrl"
        :action-body="deleteBody(deleteTarget)"
        @done="onDeleted"
        @close="deleteTarget = null"
      >
        Delete <strong>{{ deleteTarget.relativeKey }}</strong>?
      </ConfirmModal>
    </template>
  </div>
</template>
