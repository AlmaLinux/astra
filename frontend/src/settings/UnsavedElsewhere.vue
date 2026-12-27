<script setup lang="ts">
import BoldList from "./BoldList.vue";

defineProps<{ sections: string[] }>();
</script>

<template>
  <div v-if="sections.length" class="alert alert-warning mt-3" role="alert">You have unsaved changes in <BoldList :items="sections" />.</div>
</template>
