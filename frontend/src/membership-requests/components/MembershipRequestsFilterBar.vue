<script setup lang="ts">
import type { PendingFilterOption } from "../types";

defineProps<{
  selectedFilter: string;
  options: PendingFilterOption[];
}>();

const emit = defineEmits<{
  (event: "change", value: string): void;
}>();

const FILTER_LABELS: Record<string, string> = {
  all: "All",
  renewals: "Renewals",
  sponsorships: "Sponsorships",
  individuals: "Individuals",
  mirrors: "Mirrors",
};
</script>

<template>
  <form method="get" class="d-flex flex-wrap align-items-center gap-2" aria-label="Filter membership requests" @submit.prevent>
    <label for="requests-filter" class="text-muted small mb-0 ms-2">Filter</label>
    <select
      id="requests-filter"
      name="filter"
      class="form-select form-select-sm w-auto"
      :value="selectedFilter"
      aria-label="Filter requests"
      @change="emit('change', ($event.target as HTMLSelectElement).value)"
    >
      <option v-for="option in options" :key="option.value" :value="option.value">
        {{ FILTER_LABELS[option.value] ?? option.value }}{{ option.count >= 0 ? ` (${option.count})` : '' }}
      </option>
    </select>
  </form>
</template>