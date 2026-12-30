<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";

import VoteFlow from "../shared/components/VoteFlow.vue";
import { buildSankeyChart } from "../shared/sankeyChart";
import { readJsonScript } from "../shared/jsonScript";
import type { DebugSankeyBootstrap, DebugSankeyFlow } from "./types";

const props = defineProps<{
  bootstrap: DebugSankeyBootstrap;
}>();

const flows = ref<DebugSankeyFlow[]>([]);
const electedNodes = ref<string[]>([]);
const eliminatedNodes = ref<string[]>([]);
let sankeyChart: { destroy?: () => void } | null = null;
const root = ref<HTMLElement | null>(null);

function destroySankeyChart(): void {
  sankeyChart?.destroy?.();
  sankeyChart = null;
}

async function renderSankeyChart(): Promise<void> {
  destroySankeyChart();
  if (flows.value.length === 0) {
    return;
  }

  await nextTick();

  const canvas = root.value?.querySelector("canvas");
  if (!canvas) {
    return;
  }

  sankeyChart = buildSankeyChart(canvas, flows.value, electedNodes.value, eliminatedNodes.value);
}

onMounted(() => {
  flows.value = readJsonScript<DebugSankeyFlow[]>(document, `#${props.bootstrap.flowsJsonId}`) ?? [];
  electedNodes.value = readJsonScript<string[]>(document, `#${props.bootstrap.electedJsonId}`) ?? [];
  eliminatedNodes.value = readJsonScript<string[]>(document, `#${props.bootstrap.eliminatedJsonId}`) ?? [];
  void renderSankeyChart();
});

onBeforeUnmount(() => {
  destroySankeyChart();
});
</script>

<template>
  <div ref="root" data-debug-sankey-vue-root>
    <VoteFlow
      v-if="flows.length > 0"
      class="mb-3"
      :flows="flows"
      :elected-nodes="electedNodes"
      :eliminated-nodes="eliminatedNodes"
      canvas-id="debug-sankey-chart"
      canvas-label="Sankey debug view"
    />
    <p v-else class="text-muted mb-3">No Sankey data available.</p>
  </div>
</template>