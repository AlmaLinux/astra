<script setup lang="ts">
import { groupDetailUrl } from "../shared/urlTemplates";

// Only FAS groups have a page: the others are named without a link.
defineProps<{ groups: string[]; fasGroups: string[] }>();
</script>

<template>
  <span v-for="(groupName, index) in groups" :key="groupName"><a v-if="fasGroups.includes(groupName)" :href="groupDetailUrl(groupName)">{{ groupName }}</a><template v-else>{{ groupName }}</template><span v-if="index < groups.length - 1">, </span></span>
</template>
