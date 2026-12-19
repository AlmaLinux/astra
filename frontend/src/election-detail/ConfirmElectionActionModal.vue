<script setup lang="ts">
import { computed, ref } from "vue";

import FormField from "../shared/components/FormField.vue";
import GuardedButton from "../shared/components/GuardedButton.vue";
import VueModal from "../shared/components/VueModal.vue";
import { postJson } from "../shared/http";
import { typedConfirmationMatches } from "../shared/typedConfirmation";

// A lifecycle action (tally, extend, conclude) the manager confirms by typing the election name.
// The action-specific explanation and fields go in the default slot; their values go in `extraBody`.
// A successful POST emits `done` with the API's answer; the caller decides how to refresh.
const props = withDefaults(
  defineProps<{
    // Prefixes the element ids: `<idPrefix>-confirm`, `<idPrefix>-submit`.
    idPrefix: string;
    title: string;
    electionName: string;
    apiUrl: string;
    submitLabel: string;
    busyLabel: string;
    submitTitle: string;
    cancelTitle: string;
    buttonClass: string;
    failureMessage: string;
    extraBody?: Record<string, unknown>;
    // Why the slot's own fields block submission, checked after the typed name; "" when they don't.
    extraBlockedReason?: string;
  }>(),
  { extraBody: () => ({}), extraBlockedReason: "" },
);

const emit = defineEmits<{
  (event: "close"): void;
  (event: "done", data: Record<string, unknown>): void;
}>();

const confirmValue = ref("");
const isSubmitting = ref(false);
const errors = ref<string[]>([]);

const blockedReason = computed(() => {
  if (!typedConfirmationMatches(confirmValue.value, props.electionName)) {
    return "Type the election name to confirm first.";
  }
  return props.extraBlockedReason;
});

function closeModal(): void {
  if (!isSubmitting.value) {
    emit("close");
  }
}

async function submit(): Promise<void> {
  if (blockedReason.value || isSubmitting.value) {
    return;
  }

  isSubmitting.value = true;
  errors.value = [];

  const result = await postJson(
    props.apiUrl,
    { confirm: confirmValue.value, ...props.extraBody },
    props.failureMessage,
  );
  isSubmitting.value = false;
  if (result.ok) {
    emit("done", result.data ?? {});
  } else {
    errors.value = [result.error];
  }
}
</script>

<template>
  <VueModal :id="`${idPrefix}-election-modal`" :title="title" form @submit="submit" @close="closeModal">
    <div v-if="errors.length > 0" class="alert alert-danger" role="alert">
      <p v-for="error in errors" :key="error" class="mb-0">{{ error }}</p>
    </div>

    <slot />

    <FormField class="mb-0" label="Type the election name to confirm" :input-id="`${idPrefix}-confirm`" required>
      <div class="text-muted small mb-2">
        <strong>Election name:</strong> {{ electionName }}
      </div>
      <input
        :id="`${idPrefix}-confirm`"
        v-model="confirmValue"
        name="confirm"
        type="text"
        class="form-control"
        :placeholder="electionName"
        required
      >
    </FormField>
    <template #footer>
      <button type="button" class="btn btn-outline-secondary" :title="cancelTitle" @click="closeModal">Cancel</button>
      <GuardedButton :id="`${idPrefix}-submit`" type="submit" :class="buttonClass" :blocked-reason="blockedReason" :busy="isSubmitting" :title="submitTitle">
        {{ isSubmitting ? busyLabel : submitLabel }}
      </GuardedButton>
    </template>
  </VueModal>
</template>
