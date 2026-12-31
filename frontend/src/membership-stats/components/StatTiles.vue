<script setup lang="ts">
import { computed } from "vue";

import type { StatsLoad } from "../composables/useStatsLoad";
import type { TodayPayload } from "../payloads";
import { applicantLine, committeeLine, counted, endingLine, formatNumber, membersLine } from "../words";
import StatPlaceholder from "./StatPlaceholder.vue";

const props = defineProps<{ load: StatsLoad<TodayPayload>; requestsUrl: string }>();

const tiles = computed(() => {
  const data = props.load.data;
  return [
    { title: "Members", value: data?.members.total, line: data && membersLine(data.members) },
    {
      title: "Waiting for the committee",
      value: data?.waiting_for_committee.count,
      line: data && committeeLine(data.waiting_for_committee),
      url: data ? props.requestsUrl : "",
    },
    {
      title: "Waiting for the applicant",
      value: data?.waiting_for_applicant.count,
      line: data && applicantLine(data.waiting_for_applicant.days),
    },
    {
      title: data ? `Ending within ${counted(data.ending_soon.days, "day")}` : "Ending soon",
      value: data?.ending_soon.count,
      line: data && endingLine(data.ending_soon),
    },
  ];
});
</script>

<template>
  <div>
    <p v-if="!load.data && !load.failed" class="visually-hidden" role="status">Loading...</p>
    <div v-if="load.failed" class="alert alert-danger" role="alert">
      Unable to load the members right now.
      <button type="button" class="btn btn-link alert-link p-0 align-baseline" @click="load.load()">Try again</button>
    </div>
    <div class="stats-tiles">
      <div v-for="tile in tiles" :key="tile.title" class="stats-tile card mb-0">
        <span>{{ tile.title }}</span>
        <span class="stats-tile-value">
          <StatPlaceholder v-if="load.failed || tile.value === undefined" :failed="load.failed" />
          <template v-else>{{ formatNumber(tile.value) }}</template>
        </span>
        <template v-if="!load.failed">
          <span v-if="tile.line" class="small text-body-secondary">{{ tile.line }}</span>
          <a v-if="tile.url" class="small align-self-start" :href="tile.url">Open the requests</a>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.stats-tiles {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 1rem;
}

.stats-tile {
  padding: 0.875rem 1rem;
  gap: 0.125rem;
}

.stats-tile-value {
  font-size: 2.125rem;
  font-weight: 700;
  line-height: 1.15;
}

@media (max-width: 767.98px) {
  .stats-tiles {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.625rem;
  }

  .stats-tile {
    padding: 0.625rem 0.75rem;
  }

  .stats-tile-value {
    font-size: 1.7rem;
  }
}
</style>
