<script setup lang="ts">
// A card of one API's figures, in every state: loading, failed, empty, shown, and faint while
// newer figures are on their way.
defineProps<{
  title: string;
  // What "Unable to load the ... right now." names.
  noun: string;
  load: { readonly data: unknown; readonly loading: boolean; readonly failed: boolean; load(): unknown };
  // The sentence that replaces the content when there is nothing to show.
  empty?: string | null;
}>();
</script>

<template>
  <div class="card stats-card mb-0">
    <div class="card-header d-flex flex-wrap align-items-center justify-content-end column-gap-3 row-gap-2">
      <h2 class="card-title h5 mb-0 me-auto">{{ title }}</h2>
      <slot v-if="load.data && !load.failed && !empty" name="tools" />
    </div>
    <div class="card-body">
      <div v-if="load.failed" class="alert alert-danger mb-0" role="alert">
        Unable to load the {{ noun }} right now.
        <button type="button" class="btn btn-link alert-link p-0 align-baseline" @click="load.load()">Try again</button>
      </div>
      <p v-else-if="!load.data" class="text-body-secondary mb-0" role="status">Loading...</p>
      <p v-else-if="empty" class="text-body-secondary mb-0">{{ empty }}</p>
      <div v-else :class="{ 'stats-stale': load.loading }" :aria-busy="load.loading || undefined">
        <slot />
      </div>
    </div>
  </div>
</template>

<style scoped>
/* Tips reach past the card's edge. */
.stats-card,
.stats-card > .card-body {
  overflow: visible;
}

.stats-stale {
  opacity: 0.5;
}
</style>
