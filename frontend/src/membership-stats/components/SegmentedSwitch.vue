<script setup lang="ts" generic="T extends string">
// Two or more views of one card, one of them chosen.
defineProps<{ label: string; options: { value: T; label: string }[] }>();
const chosen = defineModel<T>({ required: true });
</script>

<template>
  <div class="btn-group btn-group-sm" role="group" :aria-label="label">
    <button
      v-for="option in options"
      :key="option.value"
      type="button"
      class="btn"
      :class="chosen === option.value ? 'btn-primary fw-bold' : 'btn-outline-secondary'"
      :aria-pressed="chosen === option.value"
      @click="chosen = option.value"
    >
      {{ option.label }}
    </button>
  </div>
</template>
