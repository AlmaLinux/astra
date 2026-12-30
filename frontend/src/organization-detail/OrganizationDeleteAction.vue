<script setup lang="ts">
import { ref } from "vue";

import ConfirmModal from "../shared/components/ConfirmModal.vue";

export interface OrganizationDeleteBootstrap {
  apiUrl: string;
  doneUrl: string;
  name: string;
  // Whether a membership ends with it.
  hasMembership: boolean;
}

const props = defineProps<{
  bootstrap: OrganizationDeleteBootstrap;
}>();

const isOpen = ref(false);

// The organization no longer exists, so leave its page.
function onDeleted(): void {
  window.location.assign(props.bootstrap.doneUrl);
}
</script>

<template>
  <button type="button" class="btn btn-sm btn-outline-danger" title="Delete organization" @click="isOpen = true">
    <i class="fas fa-trash me-1"></i> Delete organization
  </button>

  <ConfirmModal
    v-if="isOpen"
    id="organization-delete-modal"
    title="Delete organization?"
    confirm-label="Delete organization"
    confirm-test-id="confirm-delete-organization"
    :action-url="bootstrap.apiUrl"
    failure-message="Unable to delete the organization right now."
    @done="onDeleted"
    @close="isOpen = false"
  >
    Delete organization <strong>{{ bootstrap.name }}</strong>?
    <template v-if="bootstrap.hasMembership">This will terminate the membership and remove the representative from the member group.</template>
    This cannot be undone. After deletion, you will be redirected to the organizations list.
  </ConfirmModal>
</template>
