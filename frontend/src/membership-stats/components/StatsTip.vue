<script setup lang="ts">
// The tip itself, below the point (x, y) of its positioned parent with an arrow to it. Where the
// window's edge would cut it off, it moves sideways or goes above the point. A point outside the
// window leaves the tip at that edge, without an arrow.
import { onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from "vue";

const props = defineProps<{ x: number; y: number; title: string; lines: string[] }>();

// Where the arrow sits from the tip's left edge, the room kept to the window's edges, and how far
// above the point a flipped tip ends, clear of the mark it names.
const ARROW = 18;
const MARGIN = 8;
const RISE = 16;

const tip = useTemplateRef<HTMLElement>("tip");
const shift = ref(0);
const top = ref(props.y);
const above = ref(false);
const bare = ref(false);

function place(): void {
  const element = tip.value!;
  const parent = element.offsetParent?.getBoundingClientRect() ?? { left: 0, top: 0, bottom: 0 };
  // Where the tip would be unmoved; its own box may still show the move for the previous point.
  const left = parent.left + props.x - ARROW;
  const point = parent.top + props.y;
  const overflow = left + element.offsetWidth - (document.documentElement.clientWidth - MARGIN);
  shift.value = overflow > 0 ? -Math.min(overflow, left - MARGIN) : Math.max(0, MARGIN - left);

  const height = element.offsetHeight;
  above.value = point + height > window.innerHeight - MARGIN && point - RISE - height >= MARGIN;
  const wanted = above.value ? point - RISE - height : point;
  // A chart or row scrolled out of sight takes its tip with it.
  const inSight = parent.bottom > 0 && parent.top < window.innerHeight;
  const kept = inSight ? Math.max(MARGIN, Math.min(wanted, window.innerHeight - MARGIN - height)) : wanted;
  bare.value = kept !== wanted;
  top.value = kept - parent.top;
}

// The page may still be scrolling when the tip appears, as when a focused chart comes into view.
onMounted(() => {
  place();
  window.addEventListener("scroll", place, { capture: true, passive: true });
});
onBeforeUnmount(() => window.removeEventListener("scroll", place, { capture: true }));
watch(() => [props.x, props.y, props.title, props.lines], place, { flush: "post" });
</script>

<template>
  <div
    ref="tip"
    class="stats-tip"
    aria-hidden="true"
    :class="{ 'stats-tip-above': above, 'stats-tip-bare': bare }"
    :style="{
      left: `${x - ARROW + shift}px`,
      top: `${top}px`,
      '--stats-tip-arrow': `${ARROW - shift - 6}px`,
    }"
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

.stats-tip-above::before {
  top: 100%;
  border-width: 6px 6px 0;
  border-bottom-color: transparent;
  border-top-color: var(--bs-emphasis-color);
}

.stats-tip-bare::before {
  content: none;
}
</style>
