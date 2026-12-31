<script setup lang="ts">
import type { ChartConfiguration } from "chart.js";
import { computed, ref } from "vue";

import { STATS_COLORS } from "../../shared/chartPalette";
import { formatUtcDate, formatUtcMonth } from "../../shared/dateFormatting";
import { minSegments } from "../../shared/minSegments";
import { chartOptions } from "../chartConfigs";
import type { StatsLoad } from "../composables/useStatsLoad";
import type { PeriodPayload } from "../payloads";
import { bucketLabels, bucketTitle, counted, duration, formatNumber, percent } from "../words";
import StatCard from "./StatCard.vue";
import StatsChart, { type ChartColumn } from "./StatsChart.vue";
import StatsLegend from "./StatsLegend.vue";
import StatsTable from "./StatsTable.vue";
import TableSwitch from "./TableSwitch.vue";
import TipTarget from "./TipTarget.vue";

const props = defineProps<{ load: StatsLoad<PeriodPayload>; phone: boolean }>();

// Below this many decisions, a ninth tenth is one request or two.
const FEW_DECISIONS = 10;
const SERIES = [
  { key: "received", label: "Received", color: STATS_COLORS.blue },
  { key: "decided", label: "Decided", color: STATS_COLORS.violet },
] as const;
const OUTCOMES = [
  { key: "approved", label: "Approved", color: STATS_COLORS.blue },
  { key: "rejected", label: "Rejected", color: STATS_COLORS.orange },
  { key: "ignored", label: "Ignored", color: STATS_COLORS.grey },
  { key: "withdrawn", label: "Withdrawn", color: STATS_COLORS.violet },
] as const;

const table = ref(false);
const buckets = computed(() => props.load.data?.buckets ?? []);
const per = computed(() => props.load.data?.bucket ?? "month");
const empty = computed(() =>
  buckets.value.some(({ received, decided }) => received || decided) ? null : "No requests in this period.",
);
const sum = (key: "received" | "decided"): number => buckets.value.reduce((total, b) => total + b[key], 0);

const config = computed<ChartConfiguration>(() => {
  const labels = props.load.data ? bucketLabels(props.load.data, { bars: true }) : [];
  return {
    type: "bar",
    data: {
      labels,
      datasets: SERIES.map(({ key, label, color }) => ({
        label,
        data: buckets.value.map((b) => b[key]),
        backgroundColor: color,
        borderRadius: 3,
        maxBarThickness: 18,
      })),
    },
    options: chartOptions(labels, props.phone, { bars: true }),
    plugins: [minSegments],
  };
});
const summary = computed(
  () =>
    `Requests received and decided per ${per.value}: ${formatNumber(sum("received"))} received, `
    + `${formatNumber(sum("decided"))} decided.`,
);
const columns = computed<ChartColumn[]>(() =>
  buckets.value.map((bucket) => ({
    title: bucketTitle(per.value, bucket.start),
    lines: SERIES.map(({ key, label }) => `${label}: ${formatNumber(bucket[key])}`),
    top: Math.max(bucket.received, bucket.decided),
  })),
);

const times = computed(() => props.load.data?.requests.decision_time);
const outcomes = computed(() => {
  const counts = props.load.data?.requests.outcomes;
  return OUTCOMES.map((outcome) => ({ ...outcome, count: counts?.[outcome.key] ?? 0 }));
});
const decided = computed(() => outcomes.value.reduce((total, { count }) => total + count, 0));

const tableColumns = computed(() => [{ day: "Day", week: "Week", month: "Month" }[per.value], "Received", "Decided"]);
const tableRows = computed(() =>
  buckets.value.map((bucket) => [
    per.value === "month" ? formatUtcMonth(bucket.start) : formatUtcDate(bucket.start),
    formatNumber(bucket.received),
    formatNumber(bucket.decided),
  ]),
);
</script>

<template>
  <StatCard title="Requests" noun="requests" :load="load" :empty="empty">
    <template #tools>
      <TableSwitch v-model="table" />
    </template>

    <StatsTable
      v-if="table"
      class="mb-3"
      :columns="tableColumns"
      :rows="tableRows"
      :total="['Together', formatNumber(sum('received')), formatNumber(sum('decided'))]"
    />
    <div class="row g-4">
      <div v-if="!table" class="col-lg-8">
        <div class="d-flex flex-wrap justify-content-between align-items-baseline column-gap-3">
          <h3 class="h6 fw-bold">Received and decided</h3>
          <StatsLegend class="mb-2" :items="[...SERIES]" />
        </div>
        <StatsChart :config="config" :label="summary" :columns="columns" :height="240" />
      </div>
      <div v-if="times?.count" :class="table ? 'col-md-6' : 'col-lg-4'">
        <p class="text-body-secondary mb-0">Half are decided within</p>
        <p class="stats-big">{{ duration(times.median_hours ?? 0) }}</p>
        <template v-if="times.count >= FEW_DECISIONS">
          <p class="text-body-secondary mb-0">9 in 10 are decided within</p>
          <p class="stats-big">{{ duration(times.p90_hours ?? 0) }}</p>
        </template>
        <p v-else class="text-body-secondary">Too few decisions in this period.</p>
        <p v-if="times.on_hold_count" class="small text-body-secondary mb-0">
          Without the time people took to answer a question:
          {{ counted(times.on_hold_count, "request") }} waited {{ duration(times.on_hold_average_hours ?? 0) }} on
          average for that.
        </p>
      </div>
      <div v-else-if="times" :class="table ? 'col-md-6' : 'col-lg-4'">
        <p class="text-body-secondary mb-0">Too few decisions in this period.</p>
      </div>
      <div v-if="decided" class="stats-outcomes" :class="table ? 'col-md-6' : 'col-12'">
        <h3 class="h6 fw-bold mb-1">What became of {{ counted(decided, "request") }}</h3>
        <div class="d-flex gap-1">
          <TipTarget
            v-for="outcome in outcomes.filter((each) => each.count)"
            :key="outcome.key"
            class="stats-segment"
            :style="{ flexGrow: outcome.count }"
            :title="outcome.label"
            :line="`${formatNumber(outcome.count)} of ${counted(decided, 'request')}, ${percent(outcome.count, decided)}`"
          >
            <div class="stats-segment-bar" :style="{ background: outcome.color }" data-tip-anchor />
          </TipTarget>
        </div>
        <StatsLegend
          :items="outcomes.map(({ label, color, count }) => ({ label, color, value: formatNumber(count) }))"
        />
      </div>
    </div>
  </StatCard>
</template>

<style scoped>
.stats-big {
  font-size: 1.65rem;
  font-weight: 700;
  line-height: 1.2;
}

/* A small outcome keeps a sliver that can be seen and pointed at. */
.stats-segment {
  flex-basis: 0;
  min-width: 0.4rem;
  padding: 0.5rem 0;
}

.stats-segment-bar {
  height: 0.6rem;
  border-radius: 3px;
}
</style>
