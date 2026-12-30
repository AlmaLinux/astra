<script lang="ts">
export interface Confirmation {
  // Bold, ahead of the text.
  lead?: string;
  text?: string;
  link?: { href: string; label: string };
}
</script>

<script setup lang="ts">
// The green line that says what an action did. `show` brings it into view and gives it the focus,
// each time it is called, the same words included.
import { nextTick, ref, shallowRef } from "vue";

import { bringIntoView } from "../bringIntoView";

// Attributes belong to the line: the live region around it is there with nothing to say.
defineOptions({ inheritAttrs: false });

const notice = shallowRef<Confirmation | null>(null);
// A new element for every confirmation, so the live region announces a repeated one too.
const shown = ref(0);
const line = ref<HTMLElement | null>(null);

defineExpose({
  clear(): void {
    notice.value = null;
  },
  async show(value: Confirmation | string): Promise<void> {
    notice.value = typeof value === "string" ? { text: value } : value;
    shown.value += 1;
    // Also lets a dialog that is closing hand the focus back first.
    await nextTick();
    if (line.value) {
      bringIntoView(line.value);
    }
  },
});
</script>

<template>
  <!-- The live region is there before the message, so screen readers announce it. -->
  <div role="status">
    <div
      v-if="notice"
      :key="shown"
      ref="line"
      v-bind="$attrs"
      class="alert alert-success d-flex flex-wrap justify-content-between gap-2"
      tabindex="-1"
    >
      <span><strong v-if="notice.lead">{{ notice.lead }}</strong> {{ notice.text }}</span>
      <a v-if="notice.link" class="alert-link" :href="notice.link.href">{{ notice.link.label }}</a>
    </div>
  </div>
</template>
