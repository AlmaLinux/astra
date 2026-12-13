<script setup lang="ts">
export interface MembershipResponseSegment {
  kind: "text" | "link";
  text: string;
  url?: string;
}

// One answered question of a membership request, as the API serializes it.
export interface MembershipResponse {
  question: string;
  answer_text: string;
  segments: MembershipResponseSegment[];
}

defineProps<{
  segments: MembershipResponseSegment[];
}>();
</script>

<template>
  <template v-for="(segment, index) in segments" :key="index">
    <a v-if="segment.kind === 'link' && segment.url" :href="segment.url">{{ segment.text }}</a>
    <template v-else>{{ segment.text }}</template>
  </template>
</template>
