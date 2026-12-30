<script setup lang="ts">
// A VueModal that asks the user to confirm a single action, with Cancel beside it.
// With an `actionUrl` it posts the action itself: success emits `done` with the API's answer
// (the caller closes the modal or leaves the page), a failure stays in the modal as its error.
// Without one it only emits `confirm`.
import { ref } from "vue";

import { postForm } from "../http";
import VueModal from "./VueModal.vue";

const props = withDefaults(
  defineProps<{
    id?: string;
    title: string;
    confirmLabel: string;
    confirmTitle?: string;
    confirmClass?: string;
    // Test hooks for the confirm button.
    confirmId?: string;
    confirmTestId?: string;
    busy?: boolean;
    error?: string;
    actionUrl?: string;
    actionBody?: FormData;
    failureMessage?: string;
  }>(),
  {
    id: undefined,
    confirmTitle: undefined,
    confirmClass: "btn-danger",
    confirmId: undefined,
    confirmTestId: undefined,
    busy: false,
    error: "",
    actionUrl: undefined,
    actionBody: undefined,
    failureMessage: undefined,
  },
);

const emit = defineEmits<{
  (event: "confirm"): void;
  (event: "done", data: Record<string, unknown>): void;
  (event: "close"): void;
}>();

const posting = ref(false);
const postError = ref("");

async function onConfirm(): Promise<void> {
  if (props.actionUrl === undefined) {
    emit("confirm");
    return;
  }
  posting.value = true;
  postError.value = "";
  const result = await postForm(props.actionUrl, props.actionBody ?? new FormData(), props.failureMessage);
  if (!result.ok) {
    posting.value = false;
    postError.value = result.error;
    return;
  }
  // Stays busy: the caller closes the modal or navigates away, and must not see a second post first.
  emit("done", result.data ?? {});
}
</script>

<template>
  <VueModal :id="id" :title="title" footer-class="justify-content-between" :dismissible="!posting && !busy" @close="emit('close')">
    <div v-if="postError || error" class="alert alert-danger" role="alert">{{ postError || error }}</div>
    <slot />
    <template #footer>
      <button
        type="button"
        class="btn btn-outline-secondary"
        title="Close dialog without applying changes"
        :disabled="posting || busy"
        @click="emit('close')"
      >Cancel</button>
      <button
        :id="confirmId"
        type="button"
        class="btn"
        :class="confirmClass"
        :title="confirmTitle ?? confirmLabel"
        :data-test="confirmTestId"
        :disabled="busy || posting"
        @click="onConfirm"
      >{{ confirmLabel }}</button>
    </template>
  </VueModal>
</template>
