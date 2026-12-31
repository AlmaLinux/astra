<script setup lang="ts">
import type { ChartConfiguration } from "chart.js";
import { computed, ref } from "vue";

import { stackSponsorLevels, STATS_COLORS } from "../../shared/chartPalette";
import { formatUtcDate, formatUtcMonth } from "../../shared/dateFormatting";
import { minSegments } from "../../shared/minSegments";
import { bucketAxis, chartOptions, type Series } from "../chartConfigs";
import type { StatsLoad } from "../composables/useStatsLoad";
import { endLabels } from "../endLabels";
import type { PeriodPayload } from "../payloads";
import {
  bucketTitle, formatNumber, importedLine, levelName, partOf, percent, rangeWords, sinceHeading,
} from "../words";
import SegmentedSwitch from "./SegmentedSwitch.vue";
import StatCard from "./StatCard.vue";
import StatsChart, { type ChartColumn } from "./StatsChart.vue";
import StatsLegend from "./StatsLegend.vue";
import StatsTable from "./StatsTable.vue";
import TableSwitch from "./TableSwitch.vue";

const props = defineProps<{
  load: StatsLoad<PeriodPayload>;
  preset: "90" | "365" | "all" | "custom";
  today: string;
  phone: boolean;
}>();

const CATEGORIES = [
  { key: "individual", label: "Individual", color: STATS_COLORS.blue },
  { key: "mirror", label: "Mirror", color: STATS_COLORS.orange },
  { key: "sponsorship", label: "Sponsors", color: STATS_COLORS.violet },
] as const;
const VIEWS = [
  { value: "all", label: "All members" },
  { value: "levels", label: "Sponsors by level" },
] as const;

const view = ref<"all" | "levels">("all");
const table = ref(false);

const buckets = computed(() => props.load.data?.buckets ?? []);
const empty = computed(() => {
  const anyone = buckets.value.some(
    ({ members, joined, left }) => joined || left || Object.values(members).some(Boolean),
  );
  return anyone ? null : "No members in this period.";
});

// The sponsor levels bottom to top, as the chart stacks them.
const stacked = computed(() => stackSponsorLevels(props.load.data?.sponsor_levels ?? []));
const series = computed<Series[]>(() =>
  view.value === "all"
    ? CATEGORIES.map(({ key, label, color }) => ({ label, color, data: buckets.value.map((b) => b.members[key]) }))
    : stacked.value.map(({ code, name, color }) => ({
        label: levelName(name),
        color,
        data: buckets.value.map((b) => b.levels[code] ?? 0),
      })),
);
const together = computed(() =>
  buckets.value.map((_, index) => series.value.reduce((sum, { data }) => sum + data[index], 0)),
);
// No sponsor at the end of any bucket: there is no chart of levels to draw, though one may have
// joined and left within a bucket.
const noSponsors = computed(() => {
  if (view.value !== "levels" || together.value.some(Boolean)) {
    return null;
  }
  const listed = props.load.data?.sponsor_levels.some(({ joined, left }) => joined || left);
  return listed ? `No sponsorships at the end of any ${per.value}.` : "No sponsorships.";
});
const labels = computed(() => bucketAxis(props.load.data).at(1));
const legend = computed(() =>
  series.value.map(({ label, color, data }) => ({ label: `${label} ${formatNumber(data.at(-1) ?? 0)}`, color })),
);

const areaConfig = computed<ChartConfiguration>(() => {
  const options = chartOptions(bucketAxis(props.load.data), props.phone, { stacked: true });
  // One bucket has no line to draw, so its values show as points.
  const radius = buckets.value.length === 1 ? 3 : 0;
  return {
    type: "line",
    data: {
      labels: labels.value,
      datasets: series.value.map(({ label, color, data }, index) => ({
        label,
        data,
        fill: index ? "-1" : "origin",
        tension: 0,
        borderColor: color,
        backgroundColor: `${color}29`,
        borderWidth: 2,
        pointRadius: radius,
        pointHoverRadius: 4,
        pointBackgroundColor: color,
      })),
    },
    // On the right, room for the names: "Individual 1,200" is the widest to expect.
    options: { ...options, layout: { padding: { right: props.phone ? 4 : 104, top: 8 } } },
    plugins: props.phone ? [] : [endLabels],
  } as ChartConfiguration;
});

// Left hangs below the line; its axis and figures stay positive.
const movement = computed<ChartConfiguration>(() => {
  const axis = bucketAxis(props.load.data, { bars: true });
  const options = chartOptions(axis, props.phone, { stacked: true, bars: true });
  return {
    type: "bar",
    data: {
      labels: axis.at(1),
      datasets: [
        { label: "Joined", data: buckets.value.map((b) => b.joined), backgroundColor: STATS_COLORS.blue, borderRadius: 3, maxBarThickness: 20 },
        // The axis ends at the most who left, which may be less than the pixels `minSegments` gives a bar.
        { label: "Left", data: buckets.value.map((b) => -b.left), backgroundColor: STATS_COLORS.orange, borderRadius: 3, maxBarThickness: 20, clip: 4 },
      ],
    },
    plugins: [minSegments],
    options: {
      ...options,
      scales: {
        ...options.scales,
        y: {
          ...options.scales!.y,
          // Otherwise a whole empty step shows under the line, for a few who left.
          min: -Math.max(0, ...buckets.value.map((b) => b.left)),
          grid: { lineWidth: ({ tick }: { tick?: { value: number } }) => (tick && tick.value < 0 ? 0 : 1) },
          // A step at `min` would push out the one at 0 where the two are close.
          ticks: {
            precision: 0,
            maxTicksLimit: 5,
            includeBounds: false,
            callback: (value: string | number) => (Number(value) < 0 ? "" : formatNumber(Number(value))),
          },
        },
      },
    },
  };
});

const range = computed(() => {
  const data = props.load.data;
  return data ? rangeWords(data.bucket, data.from, data.to) : { span: "", at: "" };
});
const per = computed(() => props.load.data?.bucket ?? "month");
const areaSummary = computed(() => {
  const latest = series.value.map(({ label, data }) => `${label} ${formatNumber(data.at(-1) ?? 0)}`).join(", ");
  return view.value === "all"
    ? `Members per ${per.value}, ${range.value.span}: ${latest} ${range.value.at}.`
    : `Sponsors per ${per.value} by level, ${range.value.span}: ${latest} ${range.value.at}`;
});

const joinedTotal = computed(() => buckets.value.reduce((sum, b) => sum + b.joined, 0));
const leftTotal = computed(() => buckets.value.reduce((sum, b) => sum + b.left, 0));
const movementSummary = computed(
  () => `Joined and left per ${per.value}: ${formatNumber(joinedTotal.value)} joined and ${formatNumber(leftTotal.value)} left.`,
);

const areaColumns = computed<ChartColumn[]>(() =>
  buckets.value.map(({ start }, index) => {
    const total = together.value[index];
    return {
      title: bucketTitle(per.value, start, { end: true }),
      lines: [
        ...series.value.map(({ label, data }) => `${label}: ${formatNumber(data[index])}, ${percent(data[index], total)}`),
        `Together: ${formatNumber(total)}`,
      ],
      top: total,
    };
  }),
);
const movementColumns = computed<ChartColumn[]>(() =>
  buckets.value.map(({ start, joined, left }) => ({
    title: bucketTitle(per.value, start),
    lines: [`Joined: ${partOf(joined, joinedTotal.value)}`, `Left: ${partOf(left, leftTotal.value)}`],
    top: joined,
  })),
);

// The period's totals by level, highest dues first.
const levelRows = computed(() =>
  [...(props.load.data?.sponsor_levels ?? [])]
    .sort((a, b) => b.annual_dues_usd - a.annual_dues_usd)
    .map((level) => [levelName(level.name), formatNumber(level.joined), formatNumber(level.left)]),
);
const levelTotal = computed(() => {
  const levels = props.load.data?.sponsor_levels ?? [];
  return [
    "Together",
    formatNumber(levels.reduce((sum, level) => sum + level.joined, 0)),
    formatNumber(levels.reduce((sum, level) => sum + level.left, 0)),
  ];
});

const tableColumns = computed(() => {
  const first = { day: "Day", week: "Week", month: "Month" }[per.value];
  const rest = view.value === "all" ? ["Together", "Joined", "Left"] : ["Together"];
  return [first, ...series.value.map(({ label }) => label), ...rest];
});
const tableRows = computed(() =>
  buckets.value.map((bucket, index) => [
    per.value === "month" ? formatUtcMonth(bucket.start) : formatUtcDate(bucket.start),
    ...series.value.map(({ data }) => formatNumber(data[index])),
    formatNumber(together.value[index]),
    ...(view.value === "all" ? [formatNumber(bucket.joined), formatNumber(bucket.left)] : []),
  ]),
);

const imported = computed(() => props.load.data && importedLine(props.load.data.imported, props.today));
const importedSponsors = computed(
  () => props.load.data && importedLine(props.load.data.imported.sponsors, props.today, "sponsor"),
);
const heading = computed(() => props.load.data && sinceHeading(props.load.data, props.preset, props.today));
</script>

<template>
  <StatCard title="Members" noun="members" :load="load" :empty="empty">
    <template #tools>
      <SegmentedSwitch v-model="view" class="stats-views" label="Which members" :options="[...VIEWS]" />
      <TableSwitch v-model="table" />
    </template>

    <template v-if="table">
      <p v-if="noSponsors" class="text-body-secondary mb-0">{{ noSponsors }}</p>
      <StatsTable v-else :columns="tableColumns" :rows="tableRows" />
      <p v-if="view === 'all' && imported" class="small text-body-secondary mt-3 mb-0">{{ imported }}</p>
    </template>
    <div v-else class="row g-4">
      <div class="col-lg-7">
        <h3 class="h6 fw-bold">{{ view === "all" ? "In total" : "Sponsors in total" }}</h3>
        <p v-if="noSponsors" class="text-body-secondary mb-0">{{ noSponsors }}</p>
        <template v-else>
          <StatsLegend v-if="phone" class="mb-2" :items="legend" />
          <StatsChart :config="areaConfig" :label="areaSummary" :columns="areaColumns" :height="240" line />
        </template>
      </div>
      <div class="col-lg-5">
        <template v-if="view === 'all'">
          <div class="d-flex flex-wrap justify-content-between align-items-baseline column-gap-3">
            <h3 class="h6 fw-bold">Joined and left</h3>
            <StatsLegend
              class="mb-2"
              :items="[{ label: 'Joined', color: STATS_COLORS.blue }, { label: 'Left', color: STATS_COLORS.orange }]"
            />
          </div>
          <StatsChart :config="movement" :label="movementSummary" :columns="movementColumns" :height="240" />
          <p v-if="imported" class="small text-body-secondary mt-3 mb-0">{{ imported }}</p>
        </template>
        <template v-else>
          <h3 class="h6 fw-bold">{{ heading }}</h3>
          <StatsTable :columns="['Level', 'Joined', 'Left']" :rows="levelRows" :total="levelTotal" />
          <p v-if="importedSponsors" class="small text-body-secondary mt-3 mb-0">{{ importedSponsors }}</p>
          <p class="small text-body-secondary mt-3 mb-0">
            A sponsor who joins and then changes level counts once, at the new level. Changes of level by earlier
            sponsors aren't counted here.
          </p>
        </template>
      </div>
    </div>
  </StatCard>
</template>

<style scoped>
/* On a phone the switch has a row of its own, below the table link. */
@media (max-width: 767.98px) {
  .stats-views {
    order: 1;
    width: 100%;
  }

  .stats-views :deep(.btn) {
    flex-grow: 0;
  }
}
</style>
