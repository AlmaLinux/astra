<script setup lang="ts">
import type { PaginationPayload } from "../pagination";
import PaginationNav from "./PaginationNav.vue";

defineProps<{
  items: unknown[];
  isLoading: boolean;
  error: string;
  emptyMessage: string;
  pagination: PaginationPayload | null;
  buildPageHref: (pageNumber: number) => string;
}>();

const emit = defineEmits<{
  (event: "page-change", pageNumber: number): void;
}>();
</script>

<template>
  <div>
    <div v-if="error" class="text-muted">{{ error }}</div>
    <div v-else-if="isLoading" class="d-flex align-items-center text-muted">
      <span class="spinner-border spinner-border-sm me-2" role="status" aria-hidden="true" />
    </div>
    <div v-else-if="items.length === 0" class="text-muted">{{ emptyMessage }}</div>
    <div v-else class="row">
      <div v-for="(item, index) in items" :key="index" class="col-12 col-md-6 col-lg-4 col-xl-3">
        <slot name="item" :item="item" />
      </div>
    </div>

    <PaginationNav class="mt-2" :pagination="pagination" :build-page-href="buildPageHref" @page-change="emit('page-change', $event)" />
  </div>
</template>
