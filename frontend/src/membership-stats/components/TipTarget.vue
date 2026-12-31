<script setup lang="ts">
// A row or segment with a tip: the whole of it reacts to the pointer and a tap. The keyboard has a
// focusable element of its own that lets clicks pass, so that a click never moves the focus (the
// date picker returns it to its button unless something focusable was clicked).
import { reactive, useTemplateRef } from "vue";

import { useTip } from "../composables/useTip";
import StatsTip from "./StatsTip.vue";

defineProps<{ title: string; lines: string[] }>();

const root = useTemplateRef<HTMLElement>("root");
const at = reactive({ x: 0, y: 0 });
const tip = useTip();

/** The tip hangs below the end of the bar marked with `data-tip-anchor`. */
function show(): void {
  const box = root.value?.getBoundingClientRect();
  const bar = root.value?.querySelector("[data-tip-anchor]")?.getBoundingClientRect();
  if (box && bar) {
    at.x = Math.max(bar.right - box.left - 4, 4);
    at.y = bar.bottom - box.top + 8;
  }
  tip.show();
}
</script>

<template>
  <div ref="root" class="stats-tip-target" @pointerenter="show" @pointerleave="tip.leave" @click="show">
    <slot />
    <span
      class="stats-tip-focus"
      tabindex="0"
      role="img"
      :aria-label="`${title}: ${lines.join(', ')}`"
      @focus="show"
      @blur="tip.hide"
    />
    <StatsTip v-if="tip.open.value" :x="at.x" :y="at.y" :title="title" :lines="lines" />
  </div>
</template>

<style scoped>
.stats-tip-target {
  position: relative;
}

.stats-tip-focus {
  position: absolute;
  inset: 0;
  border-radius: 0.25rem;
  pointer-events: none;
}

.stats-tip-focus:focus-visible {
  outline: 2px solid var(--bs-primary);
  outline-offset: 2px;
}
</style>
