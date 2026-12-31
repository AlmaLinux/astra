<script setup lang="ts">
// The tip itself, below the point (x, y) of its positioned parent with an arrow to it, moved
// sideways where it would be cut off by the window's edge.
import { nextTick, ref, useTemplateRef, watch } from "vue";

const props = defineProps<{ x: number; y: number; title: string; lines: string[] }>();

// Where the arrow sits from the tip's left edge, and the room kept to the window's edges.
const ARROW = 18;
const MARGIN = 8;

const tip = useTemplateRef<HTMLElement>("tip");
const shift = ref(0);

watch(
  () => [props.x, props.title, props.lines],
  async () => {
    shift.value = 0;
    await nextTick();
    const box = tip.value?.getBoundingClientRect();
    if (box) {
      const overflow = box.right - (document.documentElement.clientWidth - MARGIN);
      shift.value = overflow > 0 ? -Math.min(overflow, box.left - MARGIN) : Math.max(0, MARGIN - box.left);
    }
  },
  { immediate: true, flush: "post" },
);
</script>

<template>
  <div
    ref="tip"
    class="stats-tip"
    aria-hidden="true"
    :style="{ left: `${x - ARROW + shift}px`, top: `${y}px`, '--stats-tip-arrow': `${ARROW - shift - 6}px` }"
  >
    <span class="fw-bold">{{ title }}</span>
    <span v-for="line in lines" :key="line">{{ line }}</span>
  </div>
</template>

<style scoped>
.stats-tip {
  position: absolute;
  z-index: 20;
  display: flex;
  flex-direction: column;
  width: max-content;
  padding: 0.4rem 0.65rem;
  border-radius: 0.375rem;
  background: var(--bs-emphasis-color);
  color: var(--bs-body-bg);
  font-size: 0.875rem;
  font-weight: 400;
  line-height: 1.35;
  text-align: start;
  white-space: nowrap;
  box-shadow: var(--bs-box-shadow-sm);
  pointer-events: none;
}

.stats-tip::before {
  content: "";
  position: absolute;
  top: -6px;
  left: var(--stats-tip-arrow);
  border: solid transparent;
  border-width: 0 6px 6px;
  border-bottom-color: var(--bs-emphasis-color);
}
</style>
