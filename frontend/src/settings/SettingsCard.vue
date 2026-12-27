<script setup lang="ts">
// A titled card of a settings section; the footer holds its buttons at the right.
defineProps<{ title: string }>();
</script>

<template>
  <div class="card">
    <div class="card-header"><h2 class="card-title h5 mb-0">{{ title }}</h2></div>
    <slot name="flush"><div class="card-body"><slot /></div></slot>
    <div v-if="$slots.footer" class="card-footer d-flex justify-content-end gap-2"><slot name="footer" /></div>
  </div>
</template>
