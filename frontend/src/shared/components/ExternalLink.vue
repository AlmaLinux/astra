<script setup lang="ts">
// A link showing a user-supplied URL. Anything that isn't a plain http(s) URL (for
// example a stored `javascript:` value) is shown as text instead of becoming a live link.
import { computed } from "vue";

import { safeExternalHref } from "../externalLinks";

const props = defineProps<{
  url: string;
  newTab?: boolean;
}>();

const href = computed(() => safeExternalHref(props.url));
</script>

<template>
  <a v-if="href !== null" :href="href" :target="newTab ? '_blank' : undefined" rel="noopener noreferrer">{{ url }}</a>
  <template v-else>{{ url }}</template>
</template>
