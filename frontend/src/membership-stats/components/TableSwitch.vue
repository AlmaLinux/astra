<script setup lang="ts">
const table = defineModel<boolean>({ required: true });
</script>

<template>
  <button type="button" class="btn btn-link btn-sm p-0" @click="table = !table">
    {{ table ? "Show as chart" : "Show as table" }}
  </button>
</template>
