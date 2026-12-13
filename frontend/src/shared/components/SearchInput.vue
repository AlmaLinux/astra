<script setup lang="ts">
// A compact search box. Clearing empties the query and submits, so the list reloads unfiltered.
const query = defineModel<string>({ required: true });

withDefaults(
  defineProps<{
    name: string;
    // The input's accessible name.
    label: string;
    submitTitle: string;
    placeholder?: string;
    width?: string;
  }>(),
  { placeholder: "Search", width: "220px" },
);

const emit = defineEmits<{ submit: [] }>();

function clear(): void {
  query.value = "";
  emit("submit");
}
</script>

<template>
  <form method="get" class="input-group input-group-sm" :style="{ width }" @submit.prevent="emit('submit')">
    <input v-model="query" type="text" :name="name" class="form-control" :placeholder="placeholder" :aria-label="label">
    <button v-if="query" type="button" class="btn btn-outline-secondary" aria-label="Clear search" title="Clear search filter" @click="clear">
      <i class="fas fa-times" />
    </button>
    <button type="submit" class="btn btn-outline-secondary" aria-label="Search" :title="submitTitle">
      <i class="fas fa-search" />
    </button>
  </form>
</template>
