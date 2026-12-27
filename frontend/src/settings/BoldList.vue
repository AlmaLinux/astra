<script setup lang="ts">
import { computed } from "vue";

// Names inside a sentence, each in bold: "A", "A and B", "A, B, and C".
const props = defineProps<{ items: string[] }>();

const parts = computed(() => new Intl.ListFormat("en").formatToParts(props.items));
</script>

<template>
  <template v-for="(part, index) in parts" :key="index"><strong v-if="part.type === 'element'">{{ part.value }}</strong><template v-else>{{ part.value }}</template></template>
</template>
