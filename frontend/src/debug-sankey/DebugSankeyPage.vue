<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";

import { getChartConstructor } from "../shared/browserGlobals";
import { buildSankeyChart } from "../shared/sankeyChart";
import { readJsonScript } from "../shared/jsonScript";
import type { DebugSankeyBootstrap, DebugSankeyFlow } from "./types";

const props = defineProps<{
  bootstrap: DebugSankeyBootstrap;
}>();

const flows = ref<DebugSankeyFlow[]>([]);
const electedNodes = ref<string[]>([]);
const eliminatedNodes = ref<string[]>([]);
const chartCanvas = ref<HTMLCanvasElement | null>(null);
let sankeyChart: { destroy?: () => void } | null = null;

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

  const chartFactory = getChartConstructor();
  const canvas = chartCanvas.value;
  if (!chartFactory || !canvas) {
    return;
  }

  sankeyChart = buildSankeyChart(chartFactory, canvas, flows.value, electedNodes.value, eliminatedNodes.value);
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
  <div data-debug-sankey-vue-root>
    <div v-if="flows.length > 0" class="chart mb-3">
      <canvas
        id="debug-sankey-chart"
        ref="chartCanvas"
        aria-label="Sankey debug view"
        role="img"
      ></canvas>
    </div>
    <p v-else class="text-muted mb-3">No Sankey data available.</p>
  </div>
</template>