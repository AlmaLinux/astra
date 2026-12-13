<script setup lang="ts">
import { hasDistinctFullName } from "../userLabel";

// `userLabel` with the username linked: "Full Name (username)", or just "username".
defineProps<{
  username: string;
  fullName: string;
  href: string;
}>();
</script>

<template>
  <template v-if="hasDistinctFullName(username, fullName)">{{ fullName }} (<a :href="href">{{ username }}</a>)</template>
  <a v-else :href="href">{{ username }}</a>
</template>
