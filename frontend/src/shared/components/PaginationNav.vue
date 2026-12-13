<script setup lang="ts">
import { computed } from "vue";

import { pageWindow, type PaginationPayload } from "../pagination";

const props = defineProps<{
  pagination: PaginationPayload | null;
  buildPageHref: (pageNumber: number) => string;
  ariaLabel?: string;
}>();

const emit = defineEmits<{
  (event: "page-change", pageNumber: number): void;
}>();

defineSlots<{
  // Extra footer text after the range, e.g. a selection count.
  default?(): any;
}>();

const page = computed(() => props.pagination?.page ?? 1);
const numPages = computed(() => props.pagination?.num_pages ?? 0);
const pages = computed(() => pageWindow(page.value, numPages.value));
const hasPrevious = computed(() => page.value > 1);
const hasNext = computed(() => page.value < numPages.value);
const range = computed(() => {
  if (!props.pagination?.count) {
    return null;
  }
  const { count, page_size: pageSize } = props.pagination;
  return { start: (page.value - 1) * pageSize + 1, end: Math.min(page.value * pageSize, count), count };
});

function onPageLinkClick(event: Event, pageNumber: number, disabled: boolean): void {
  event.preventDefault();
  if (disabled || pageNumber === page.value) {
    return;
  }
  emit("page-change", pageNumber);
}
</script>

<template>
  <div class="clearfix">
    <div class="float-start text-muted small">
      <template v-if="range">Showing {{ range.start }}-{{ range.end }} of {{ range.count }}</template>
      <slot />
    </div>

    <ul v-if="numPages > 1" class="pagination pagination-sm m-0 float-end" :aria-label="ariaLabel">
      <li class="page-item" :class="{ disabled: !hasPrevious }">
        <a
          class="page-link"
          :href="hasPrevious ? buildPageHref(page - 1) : '#'"
          aria-label="Previous"
          @click="onPageLinkClick($event, page - 1, !hasPrevious)"
        >«</a>
      </li>

      <li v-if="pages.showFirst" class="page-item">
        <a class="page-link" :href="buildPageHref(1)" @click="onPageLinkClick($event, 1, false)">1</a>
      </li>
      <li v-if="pages.showFirst" class="page-item disabled"><span class="page-link">…</span></li>

      <li
        v-for="pageNumber in pages.pageNumbers"
        :key="pageNumber"
        class="page-item"
        :class="{ active: pageNumber === page }"
      >
        <a class="page-link" :href="buildPageHref(pageNumber)" @click="onPageLinkClick($event, pageNumber, false)">{{ pageNumber }}</a>
      </li>

      <li v-if="pages.showLast" class="page-item disabled"><span class="page-link">…</span></li>
      <li v-if="pages.showLast" class="page-item">
        <a class="page-link" :href="buildPageHref(numPages)" @click="onPageLinkClick($event, numPages, false)">{{ numPages }}</a>
      </li>

      <li class="page-item" :class="{ disabled: !hasNext }">
        <a
          class="page-link"
          :href="hasNext ? buildPageHref(page + 1) : '#'"
          aria-label="Next"
          @click="onPageLinkClick($event, page + 1, !hasNext)"
        >»</a>
      </li>
    </ul>
  </div>
</template>
