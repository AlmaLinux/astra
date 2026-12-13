<script setup lang="ts">
// The play/pause button beside Start and Conclude that turns automatic start or end on and off.
defineProps<{
  kind: "start" | "end";
  enabled: boolean;
  disabled: boolean;
  // What turning it on does, as the button's tooltip.
  enableTitle: string;
}>();

const emit = defineEmits<{
  (event: "toggle"): void;
}>();
</script>

<template>
  <button
    type="button"
    class="btn election-automation-toggle"
    :class="kind === 'start' ? 'btn-outline-success' : 'btn-outline-danger'"
    :disabled="disabled"
    :aria-label="enabled ? `Cancel automatic ${kind}` : `Enable automatic ${kind} at the scheduled ${kind} time`"
    :aria-pressed="enabled"
    :title="enabled ? `Automatic ${kind} is enabled. Click to cancel.` : enableTitle"
    @click="emit('toggle')"
  >
    <i :class="enabled ? 'fas fa-pause' : 'fas fa-play'" aria-hidden="true"></i>
  </button>
</template>

<style scoped>
.election-automation-toggle {
  flex: 0 0 42px;
}
</style>
