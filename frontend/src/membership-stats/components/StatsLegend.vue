<script setup lang="ts">
// Names the colours. `value` is written in bold after the name.
defineProps<{ items: { label: string; color: string; value?: string }[] }>();
</script>

<template>
  <ul class="stats-legend list-unstyled d-flex flex-wrap column-gap-3 row-gap-1 mb-0 small text-body-secondary">
    <li v-for="item in items" :key="item.label" class="d-flex align-items-center gap-2">
      <span class="stats-swatch" :style="{ background: item.color }" aria-hidden="true" />
      <span>{{ item.label }} <strong v-if="item.value" class="text-body">{{ item.value }}</strong></span>
    </li>
  </ul>
</template>

<style scoped>
.stats-swatch {
  width: 0.7rem;
  height: 0.7rem;
  flex: none;
  border-radius: 3px;
}
</style>
