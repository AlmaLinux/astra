<script setup lang="ts">
// A Chart.js chart with the page's own tips. The whole column above and below a label reacts to
// the pointer and a tap; the keyboard walks the columns with the arrow keys on an element of its
// own, which lets clicks pass so that a click never moves the focus.
import type { Chart as ChartInstance, ChartConfiguration, Plugin } from "chart.js";
import { computed, onBeforeUnmount, onMounted, reactive, ref, shallowRef, useTemplateRef, watch } from "vue";

import { Chart } from "../../shared/chart";
import { useTip } from "../composables/useTip";
import StatsTip from "./StatsTip.vue";

export interface ChartColumn {
  title: string;
  lines: string[];
  // The value up to which the column is drawn; its tip hangs below that point.
  top: number;
}

const props = defineProps<{
  config: ChartConfiguration;
  // What a screen reader says for the picture: its name and a one-sentence summary.
  label: string;
  columns: ChartColumn[];
  // Lines run from edge to edge and mark the pointed-at values; bars stand in bands of their own.
  line?: boolean;
  height: number;
}>();

const canvas = useTemplateRef<HTMLCanvasElement>("canvas");
const chart = shallowRef<ChartInstance | null>(null);
// The plot inside the canvas, as Chart.js last laid it out.
const area = reactive({ left: 0, width: 0, top: 0, bottom: 0 });
const active = ref(0);
const tip = useTip();

const layoutWatcher: Plugin = {
  id: "statsLayout",
  afterLayout(drawn) {
    const { left, right, top, bottom } = drawn.chartArea;
    Object.assign(area, { left, width: right - left, top, bottom });
  },
};

function draw(): void {
  chart.value?.destroy();
  chart.value = new Chart(canvas.value!, {
    ...props.config,
    plugins: [...(props.config.plugins ?? []), layoutWatcher],
  } as ChartConfiguration);
}

onMounted(draw);
watch(() => props.config, draw, { flush: "post" });
onBeforeUnmount(() => chart.value?.destroy());

/** The middle of a column, in pixels from the canvas's left edge, and the width it reacts on. */
function column(index: number): { center: number; width: number } {
  const count = props.columns.length;
  const width = props.line ? area.width / Math.max(count - 1, 1) : area.width / count;
  return { center: area.left + width * (index + (props.line ? 0 : 0.5)), width };
}

function hitStyle(index: number): Record<string, string> {
  const { center, width } = column(index);
  const left = Math.max(center - width / 2, area.left);
  const right = Math.min(center + width / 2, area.left + area.width);
  return { left: `${left}px`, width: `${right - left}px`, top: `${area.top}px`, bottom: "0" };
}

const at = computed(() => {
  const entry = props.columns[active.value];
  const y = entry ? (chart.value?.scales?.y?.getPixelForValue(entry.top) ?? area.top) : 0;
  return { x: column(active.value).center, y: Math.min(y + 10, area.bottom + 4) };
});

/** A line chart marks the values the tip is about. */
function mark(open: boolean): void {
  const drawn = chart.value;
  if (props.line && drawn) {
    drawn.setActiveElements(
      open ? drawn.data?.datasets.map((_, datasetIndex) => ({ datasetIndex, index: active.value })) ?? [] : [],
    );
    drawn.update("none");
  }
}
watch([tip.open, active], () => mark(tip.open.value));

function show(index: number): void {
  active.value = index;
  tip.show();
}

function onKey(event: KeyboardEvent): void {
  const last = props.columns.length - 1;
  const next = {
    ArrowLeft: active.value - 1,
    ArrowDown: active.value - 1,
    ArrowRight: active.value + 1,
    ArrowUp: active.value + 1,
    Home: 0,
    End: last,
  }[event.key];
  if (next !== undefined) {
    event.preventDefault();
    show(Math.min(Math.max(next, 0), last));
  }
}

// Fewer columns than before, after a change of period.
watch(
  () => props.columns.length,
  (length) => {
    active.value = Math.min(active.value, length - 1);
  },
);

const spoken = computed(() => {
  const entry = props.columns[active.value];
  return entry ? `${entry.title}: ${entry.lines.join(", ")}` : "";
});
</script>

<template>
  <div class="stats-chart" :style="{ height: `${height}px` }" @pointerleave="tip.leave">
    <canvas ref="canvas" role="img" :aria-label="label" />
    <div aria-hidden="true">
      <div
        v-for="(entry, index) in columns"
        :key="index"
        class="stats-hit"
        :style="hitStyle(index)"
        @pointerenter="show(index)"
        @click="show(index)"
      />
    </div>
    <span
      class="stats-chart-keys"
      tabindex="0"
      role="slider"
      :aria-label="`${label.split(':')[0]}, one at a time`"
      aria-valuemin="1"
      :aria-valuemax="columns.length"
      :aria-valuenow="active + 1"
      :aria-valuetext="spoken"
      @focus="show(active)"
      @blur="tip.hide"
      @keydown="onKey"
    />
    <StatsTip
      v-if="tip.open.value && columns[active]"
      :x="at.x"
      :y="at.y"
      :title="columns[active].title"
      :lines="columns[active].lines"
    />
  </div>
</template>

<style scoped>
.stats-chart {
  position: relative;
}

.stats-hit {
  position: absolute;
}

.stats-chart-keys {
  position: absolute;
  inset: 0;
  border-radius: 0.25rem;
  pointer-events: none;
}

.stats-chart-keys:focus-visible {
  outline: 2px solid var(--bs-primary);
  outline-offset: 2px;
}
</style>
