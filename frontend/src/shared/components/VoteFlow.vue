<script setup lang="ts">
// The vote flow of a count: the page draws the chart on the canvas. Narrow screens, where the
// chart is unreadable, and screen readers get the same figures as a table.
import { computed } from "vue";

import { sankeyRoundTable, type SankeyFlow } from "../sankeyChart";

const props = defineProps<{
  flows: SankeyFlow[];
  electedNodes: string[];
  eliminatedNodes: string[];
  canvasId: string;
  canvasLabel: string;
}>();

const table = computed(() => sankeyRoundTable(props.flows, props.electedNodes, props.eliminatedNodes));
</script>

<template>
  <div>
    <div class="vote-flow-chart d-none d-md-block" aria-hidden="true">
      <canvas :id="canvasId" data-sankey-chart :aria-label="canvasLabel" role="img"></canvas>
    </div>
    <div class="vote-flow-rounds table-responsive">
      <table class="table table-sm mb-0">
        <caption class="visually-hidden">{{ canvasLabel }}</caption>
        <thead>
          <tr>
            <th scope="col">Candidate</th>
            <th v-for="round in table.rounds" :key="round" scope="col" class="text-end text-nowrap">{{ round }}</th>
            <th scope="col">Result</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in table.rows" :key="row.candidate">
            <th scope="row" class="fw-normal">{{ row.candidate }}</th>
            <td v-for="(votes, index) in row.votes" :key="table.rounds[index]" class="text-end">{{ votes }}</td>
            <td class="text-nowrap">{{ row.result }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<style scoped>
/* Chart.js sizes the canvas to its parent, which must be positioned. */
.vote-flow-chart {
  position: relative;
  height: 400px;
}

/* Wide screens show the chart, so the table is only read out there. */
@media (min-width: 768px) {
  .vote-flow-rounds {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
  }
}
</style>
