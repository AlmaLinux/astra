<script setup lang="ts">
import type { Notice } from "./useSettingsSection";

defineProps<{ notices: Notice[] }>();
</script>

<template>
  <div data-settings-notices tabindex="-1">
    <div v-for="notice in notices" :key="notice.text" class="alert" :class="`alert-${notice.level}`" role="alert">{{ notice.text }}</div>
  </div>
</template>
