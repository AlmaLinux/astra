<script setup lang="ts">
// Stands in for a figure that hasn't loaded, or couldn't be.
defineProps<{ failed: boolean }>();
</script>

<template>
  <span v-if="failed">N/A</span>
  <span v-else class="spinner-border spinner-border-sm" role="status" aria-hidden="true" />
</template>
