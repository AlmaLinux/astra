<script setup lang="ts">
import { ref } from "vue";

import FormField from "../shared/components/FormField.vue";
import { postForm } from "../shared/http";
import type { SendMailAttachment } from "./types";

// Kept in its own component: the Send Mail form's inputs are uncontrolled, and any
// re-render of the page would reset what the operator typed into them.
const props = defineProps<{
  initialAttachments: SendMailAttachment[];
  uploadUrl: string;
}>();

const attachments = ref<SendMailAttachment[]>([...props.initialAttachments]);
const isUploading = ref(false);
const error = ref("");

// Files upload as soon as they are picked, so the picker is free for more and the
// files survive later re-renders as plain references.
async function upload(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const files = Array.from(input.files ?? []);
  if (files.length === 0) {
    return;
  }

  const body = new FormData();
  for (const file of files) {
    body.append("files", file);
  }
  // The server validates size and duplicate names against what is already attached.
  for (const attachment of attachments.value) {
    body.append("attachment", attachment.token);
  }

  isUploading.value = true;
  // Cleared first, so a file refused again says so again.
  error.value = "";
  const result = await postForm<{ attachments: SendMailAttachment[] }>(props.uploadUrl, body, "Unable to attach the file.");
  isUploading.value = false;
  input.value = "";
  error.value = result.error;
  if (result.ok) {
    attachments.value = [...attachments.value, ...result.data!.attachments];
  }
}

function remove(token: string): void {
  attachments.value = attachments.value.filter((attachment) => attachment.token !== token);
}

function formatFileSize(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
</script>

<template>
  <FormField class="mb-0" label="Attachments:" input-id="send-mail-attachments" :errors="error ? [error] : []" help-text="Sent to every recipient.">
    <ul v-if="attachments.length" class="list-unstyled mb-2">
      <li v-for="attachment in attachments" :key="attachment.token" class="d-flex align-items-center mb-1">
        <input type="hidden" name="attachment" :value="attachment.token">
        <i class="fas fa-paperclip text-muted me-2" aria-hidden="true" />
        <span class="text-break">{{ attachment.name }}</span>
        <span class="text-muted small ms-2">{{ formatFileSize(attachment.size) }}</span>
        <button
          type="button"
          class="btn btn-link btn-sm text-danger ms-auto p-0"
          :aria-label="`Remove ${attachment.name}`"
          :title="`Remove ${attachment.name}`"
          @click="remove(attachment.token)"
        >&times;</button>
      </li>
    </ul>
    <input
      id="send-mail-attachments"
      type="file"
      class="form-control"
      multiple
      :disabled="isUploading"
      @change="upload"
    >
    <div v-if="isUploading" class="small text-muted mt-1">Uploading...</div>
  </FormField>
</template>
