<script setup lang="ts">
// Red is for something wrong: an unsigned agreement they need, being the Code of Conduct or one a
// group of theirs asks for.
defineProps<{ signed: boolean; required: boolean }>();
</script>

<template>
  <span v-if="signed" class="badge text-bg-success">Signed</span>
  <span v-else-if="required" class="badge text-bg-danger">Required</span>
  <span v-else class="badge text-bg-secondary">Not signed</span>
</template>
