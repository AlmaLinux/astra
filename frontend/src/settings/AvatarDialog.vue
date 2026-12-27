<script setup lang="ts">
import { computed, reactive } from "vue";

import FormField from "../shared/components/FormField.vue";
import VueModal from "../shared/components/VueModal.vue";
import { avatarProviderInfo } from "./avatarProviders";
import SectionNotices from "./SectionNotices.vue";
import type { Notice } from "./useSettingsSection";
import { useSettingsPage } from "./useSettingsPage";

const page = useSettingsPage();
const { bootstrap, submitting, identity, avatarDialogOpen } = page;

const avatarProvider = computed(() => avatarProviderInfo(identity.value.avatarProvider));
// The avatar dialog shows only its own messages.
const avatarDialog = reactive<{ notices: Notice[] }>({ notices: [] });
page.onClear(() => {
  avatarDialog.notices = [];
});

// Without a form to send (deleting), the body is empty.
async function changeAvatar(url: string, successText: string, source: Event | FormData = new FormData()): Promise<void> {
  if ((await page.submitSettings(url, source, null, avatarDialog)) === null) {
    return;
  }
  avatarDialogOpen.value = false;
  // The dialog opens from any section, so report where the person is.
  await page.reloadWith(page.activeSection(), [{ level: "success", text: successText }], []);
}
</script>

<template>
  <VueModal
    v-if="avatarDialogOpen"
    id="avatar-modal"
    title="Change avatar"
    dialog-style="max-width: 520px;"
    footer-class="justify-content-between"
    @close="avatarDialogOpen = false"
  >
    <SectionNotices :notices="avatarDialog.notices" />
    <div class="d-flex align-items-center mb-3">
      <div style="width: 96px; height: 96px;"><img :src="identity.avatarUrl" class="img-fluid rounded-circle" style="width:96px;height:96px;object-fit:cover;" alt="Avatar"></div>
      <div class="ms-3">
        <div><strong>Source:</strong> {{ avatarProvider.label }}</div>
        <div v-if="avatarProvider.manageUrl && !identity.avatarIsPrivate" class="mt-1"><a :href="avatarProvider.manageUrl" target="_blank" rel="noopener">Change it on {{ avatarProvider.label }}</a></div>
      </div>
    </div>
    <form id="avatar-upload-form" @submit.prevent="changeAvatar(bootstrap.routeConfig.avatarUploadUrl, 'Avatar updated.', $event)">
      <FormField input-id="id_avatar_upload" label="Upload an image instead">
        <input id="id_avatar_upload" name="avatar" type="file" accept="image/*" class="form-control" required>
      </FormField>
    </form>
    <button v-if="identity.avatarProvider === 'local'" type="button" class="btn btn-outline-danger" title="Remove uploaded avatar" :disabled="submitting" @click="changeAvatar(bootstrap.routeConfig.avatarDeleteUrl, 'Avatar deleted.')">Delete local avatar</button>
    <template #footer>
      <button type="button" class="btn btn-outline-secondary m-0" @click="avatarDialogOpen = false">Cancel</button>
      <button type="submit" form="avatar-upload-form" class="btn btn-primary m-0" title="Upload a new avatar" :disabled="submitting">Upload</button>
    </template>
  </VueModal>
</template>
