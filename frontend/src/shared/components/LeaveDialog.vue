<script setup lang="ts">
// The question of useUnsavedChanges. Kept outside the guarded form.
import type { UnsavedChanges } from "../composables/useUnsavedChanges";
import VueModal from "./VueModal.vue";

defineProps<{
  guard: UnsavedChanges;
}>();

// Staying is the safe answer to Enter.
const vFocus = { mounted: (element: HTMLElement) => element.focus() };
</script>

<template>
  <VueModal v-if="guard.pending.value" title="Leave without saving?" @close="guard.stay()">
    <template v-if="guard.name()">Your changes to <strong class="text-break">{{ guard.name() }}</strong> will be lost.</template>
    <template v-else>Your changes will be lost.</template>
    <template #footer>
      <button type="button" class="btn btn-outline-danger" @click="guard.leave()">Leave without saving</button>
      <button v-focus type="button" class="btn btn-primary" @click="guard.stay()">Keep editing</button>
    </template>
  </VueModal>
</template>
