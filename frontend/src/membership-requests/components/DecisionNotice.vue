<script setup lang="ts">
// Says which decision was just taken, and takes the focus: the buttons pressed for it are gone.
import { nextTick, ref } from "vue";

import { membershipRequestDetailUrl } from "../../shared/urlTemplates";
import type { DecisionNotice } from "../types";

const props = defineProps<{
  // The request's own page has no need to link to itself.
  linkRequest?: boolean;
}>();

const notice = ref<DecisionNotice | null>(null);
const alert = ref<HTMLElement | null>(null);

defineExpose({
  clear(): void {
    notice.value = null;
  },
  async show(value: DecisionNotice | null): Promise<void> {
    notice.value = value;
    await nextTick();
    alert.value?.focus();
  },
});
</script>

<template>
  <!-- The live region is there before the message, so screen readers announce it. -->
  <div role="status">
    <div
      v-if="notice"
      ref="alert"
      class="alert alert-success d-flex flex-wrap justify-content-between gap-2"
      tabindex="-1"
      data-test="decision-notice"
    >
      <span><strong>{{ notice.lead }}</strong> {{ notice.rest }}</span>
      <a
        v-if="props.linkRequest && notice.requestId !== undefined"
        class="alert-link"
        :href="membershipRequestDetailUrl(notice.requestId)"
      >View request #{{ notice.requestId }}</a>
    </div>
  </div>
</template>
