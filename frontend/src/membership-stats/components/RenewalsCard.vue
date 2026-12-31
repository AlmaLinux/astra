<script setup lang="ts">
import type { ChartConfiguration } from "chart.js";
import { computed, ref } from "vue";

import { barTotals } from "../../shared/barTotals";
import { STATS_COLORS } from "../../shared/chartPalette";
import { readChartThemeColors } from "../../shared/chartTheme";
import { formatUtcMonth } from "../../shared/dateFormatting";
import { minSegments } from "../../shared/minSegments";
import { plural } from "../../shared/plural";
import { chartOptions, type Series } from "../chartConfigs";
import type { StatsLoad } from "../composables/useStatsLoad";
import type { RenewalsPayload } from "../payloads";
import { counted, formatNumber, monthLabels, monthTotal, percent, renewalsSentence } from "../words";
import StatCard from "./StatCard.vue";
import StatsChart, { type ChartColumn } from "./StatsChart.vue";
import StatsLegend from "./StatsLegend.vue";
import StatsTable from "./StatsTable.vue";
import TableSwitch from "./TableSwitch.vue";

const props = defineProps<{ load: StatsLoad<RenewalsPayload>; phone: boolean }>();

// Bottom to top.
const STATES = [
  { key: "renewed", label: "Renewed", color: STATS_COLORS.blue },
  { key: "ended", label: "Ended", color: STATS_COLORS.orange },
  { key: "asked", label: "Has asked to renew", color: STATS_COLORS.violet },
  { key: "not_yet", label: "Hasn't yet", color: STATS_COLORS.grey },
] as const;

const table = ref(false);
const months = computed(() => props.load.data?.months ?? []);
const totals = computed(() => months.value.map(monthTotal));
const empty = computed(() =>
  totals.value.some(Boolean) ? null : "No memberships end in the next 12 months.",
);
const sentence = computed(() => props.load.data && renewalsSentence(props.load.data));

const shown = computed(() => STATES.filter(({ key }) => months.value.some((month) => month[key] > 0)));
const series = computed<Series[]>(() =>
  shown.value.map(({ key, label, color }) => ({ label, color, data: months.value.map((month) => month[key]) })),
);
const labels = computed(() => monthLabels(months.value.map(({ month }) => month)));

const config = computed<ChartConfiguration>(() => {
  // Whether nothing is stacked on the segment of series `index` in this column.
  const topmost = (index: number, column: number): boolean =>
    series.value.slice(index + 1).every((above) => above.data[column] === 0);
  const starts = months.value.map(({ month }) => month);
  const axis = { at: (step: number) => monthLabels(starts, step), months: true };
  const options = chartOptions(axis, props.phone, { stacked: true, bars: true });
  return {
    type: "bar",
    data: {
      labels: labels.value,
      datasets: series.value.map(({ label, color, data }, index) => ({
        label,
        data,
        backgroundColor: color,
        maxBarThickness: 28,
        // A gap in the card's colour keeps one segment apart from the one above it.
        borderColor: () => readChartThemeColors().surface,
        borderWidth: ({ dataIndex }: { dataIndex: number }) => ({ top: topmost(index, dataIndex) ? 0 : 2 }),
        borderRadius: ({ dataIndex }: { dataIndex: number }) =>
          topmost(index, dataIndex) ? { topLeft: 4, topRight: 4, bottomLeft: 0, bottomRight: 0 } : 0,
      })),
    },
    // Room above the tallest bar for its total.
    options: { ...options, layout: { padding: { top: 18 } } },
    plugins: [minSegments, barTotals],
  };
});

const summary = computed(
  () =>
    "Memberships that end each month: "
    + labels.value.map((label, index) => `${label}: ${formatNumber(totals.value[index])}`).join("; "),
);

const columns = computed<ChartColumn[]>(() =>
  months.value.map((month, index) => ({
    title: formatUtcMonth(month.month),
    lines: [
      `${counted(totals.value[index], "membership")} ${plural(totals.value[index], "ends", "end")}`,
      ...shown.value
        .filter(({ key }) => month[key] > 0)
        .map(({ key, label }) => `${label}: ${formatNumber(month[key])}, ${percent(month[key], totals.value[index])}`),
    ],
    top: totals.value[index],
  })),
);

const tableRows = computed(() =>
  months.value.map((month, index) => [
    formatUtcMonth(month.month),
    formatNumber(totals.value[index]),
    ...STATES.map(({ key }) => formatNumber(month[key])),
  ]),
);
const tableTotal = computed(() => {
  const sum = (values: number[]): string => formatNumber(values.reduce((total, value) => total + value, 0));
  return ["Together", sum(totals.value), ...STATES.map(({ key }) => sum(months.value.map((month) => month[key])))];
});
</script>

<template>
  <StatCard title="Renewals by month" noun="renewals" :load="load" :empty="empty">
    <template #tools>
      <TableSwitch v-model="table" />
    </template>
    <p v-if="sentence">
      <strong>{{ sentence.lead }}</strong> {{ sentence.rest.join(" ") }}
    </p>
    <StatsTable
      v-if="table"
      :columns="['Month', 'Memberships that end', ...STATES.map((state) => state.label)]"
      :rows="tableRows"
      :total="tableTotal"
    />
    <template v-else>
      <StatsLegend class="mb-3" :items="shown" />
      <StatsChart :config="config" :label="summary" :columns="columns" :height="240" />
      <p class="small text-body-secondary mt-3 mb-0">
        Members can renew in the last {{ load.data?.expiring_soon_days }} days, so later months fill up as they come closer.
      </p>
    </template>
  </StatCard>
</template>
