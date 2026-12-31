<script setup lang="ts">
import { computed } from "vue";

import { plural } from "../../shared/plural";
import type { StatsLoad } from "../composables/useStatsLoad";
import type { TodayPayload } from "../payloads";
import { counted, formatDollars, formatNumber, levelName } from "../words";
import StatCard from "./StatCard.vue";
import StatsTable from "./StatsTable.vue";

const props = defineProps<{ load: StatsLoad<TodayPayload> }>();

const sponsorships = computed(() => props.load.data?.sponsorships);
const levels = computed(() => sponsorships.value?.levels ?? []);
const columns = computed(() => [
  "Level",
  "Sponsors",
  "Dues a year",
  `Ending within ${counted(props.load.data?.ending_soon.days ?? 0, "day")}`,
]);

const ending = (count: number, dues: number): string => (count ? `${formatNumber(count)}, ${formatDollars(dues)}` : "-");
const row = (name: string, count: number, dues: number, endingCount: number, endingDues: number): string[] => [
  name,
  formatNumber(count),
  formatDollars(dues),
  ending(endingCount, endingDues),
];

const rows = computed(() =>
  levels.value.map((level) =>
    row(levelName(level.name), level.count, level.dues_usd, level.ending_soon_count, level.ending_soon_dues_usd),
  ),
);
const total = computed(() => {
  const sum = (key: "count" | "dues_usd" | "ending_soon_count" | "ending_soon_dues_usd"): number =>
    levels.value.reduce((all, level) => all + level[key], 0);
  return row("Together", sum("count"), sum("dues_usd"), sum("ending_soon_count"), sum("ending_soon_dues_usd"));
});
</script>

<template>
  <StatCard title="Sponsorships" noun="sponsorships" :load="load" :empty="levels.length ? null : 'No sponsorships.'">
    <StatsTable :columns="columns" :rows="rows" :total="total" />
    <p v-if="sponsorships?.reduced_count" class="small text-body-secondary mt-3 mb-0">
      {{ counted(sponsorships.reduced_count, "sponsor") }} {{ plural(sponsorships.reduced_count, "pays", "pay") }} less
      than the full price, {{ formatDollars(sponsorships.reduced_by_usd) }} less a year in total.
    </p>
  </StatCard>
</template>
