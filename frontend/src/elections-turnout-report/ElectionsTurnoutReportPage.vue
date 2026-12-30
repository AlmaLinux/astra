<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, useTemplateRef } from "vue";

import { Chart } from "../shared/chart";
import { seriesColor } from "../shared/chartPalette";
import { formatUtcDate } from "../shared/dateFormatting";
import { getJson } from "../shared/http";
import { vStackedTable } from "../shared/stackedTable";
import type { ElectionsTurnoutReportBootstrap, ElectionsTurnoutReportResponse, ElectionsTurnoutReportRow } from "./types";
import { electionDetailUrl } from "../shared/urlTemplates";

const props = defineProps<{
  bootstrap: ElectionsTurnoutReportBootstrap;
}>();

const rows = ref<ElectionsTurnoutReportRow[]>([]);
const chartData = ref<{ labels: string[]; count_turnout: number[]; weight_turnout: number[] } | null>(null);
const isLoading = ref(false);
const error = ref("");
const chartCanvas = useTemplateRef<HTMLCanvasElement>("chartCanvas");

let chartInstance: { destroy?: () => void } | null = null;

function startDateText(row: ElectionsTurnoutReportRow): string {
  return formatUtcDate(row.election.start_datetime);
}

function chartLabel(row: ElectionsTurnoutReportRow): string {
  return `${startDateText(row)}: ${row.election.name}`;
}

function chartPayloadFromRows(nextRows: ElectionsTurnoutReportRow[]): {
  labels: string[];
  count_turnout: number[];
  weight_turnout: number[];
} {
  return {
    labels: nextRows.map(chartLabel),
    count_turnout: nextRows.map((row) => row.turnout_count_pct),
    weight_turnout: nextRows.map((row) => row.turnout_weight_pct),
  };
}

function destroyChart(): void {
  chartInstance?.destroy?.();
  chartInstance = null;
}

function renderChart(): void {
  destroyChart();
  const payload = chartData.value;
  const canvas = chartCanvas.value;
  if (!payload || !canvas || payload.labels.length === 0) {
    return;
  }

  const context = canvas.getContext("2d");
  if (!context) {
    return;
  }

  chartInstance = new Chart(context, {
    type: "bar",
    data: {
      labels: payload.labels,
      datasets: [
        {
          label: "Turnout % (count)",
          data: payload.count_turnout,
          backgroundColor: seriesColor(0),
          borderColor: seriesColor(0),
          borderWidth: 1,
        },
        {
          label: "Turnout % (weight)",
          data: payload.weight_turnout,
          backgroundColor: seriesColor(1),
          borderColor: seriesColor(1),
          borderWidth: 1,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: {
        x: {
          ticks: {
            // A phone-wide chart has room for the date only; the tooltip names the election.
            callback(value: number | string) {
              const index = Number(value);
              return this.chart.width < 576 ? startDateText(rows.value[index]) : this.getLabelForValue(index);
            },
          },
        },
        y: {
          beginAtZero: true,
          max: 100,
          ticks: {
            callback(value: number | string) {
              return `${value}%`;
            },
          },
        },
      },
      plugins: {
        tooltip: {
          callbacks: {
            title(items) {
              const row = rows.value[items[0].dataIndex];
              return [row.election.name, startDateText(row)];
            },
            label(context) {
              return `${context.dataset.label}: ${context.parsed.y}%`;
            },
          },
        },
      },
    },
  });
}

async function load(): Promise<void> {
  isLoading.value = true;
  error.value = "";

  try {
    const payload = await getJson<ElectionsTurnoutReportResponse>(props.bootstrap.apiUrl);
    rows.value = payload.rows;
    chartData.value = chartPayloadFromRows(payload.rows);
    await nextTick();
    renderChart();
  } catch {
    error.value = "Unable to load the turnout report right now.";
  } finally {
    isLoading.value = false;
  }
}

onMounted(async () => {
  await load();
});

onBeforeUnmount(() => {
  destroyChart();
});
</script>

<template>
  <div data-elections-turnout-report-vue-root>
    <div v-if="error" class="alert alert-danger">{{ error }}</div>
    <div v-else>
      <div class="row">
        <div class="col-12">
          <div class="card">
            <div class="card-header">
              <h3 class="card-title">Cross-election turnout comparison</h3>
            </div>
            <div class="card-body p-0">
              <div v-if="isLoading" class="p-3 text-muted">Loading turnout report...</div>
              <div v-else class="table-responsive">
                <table v-stacked-table="'wide'" class="table table-sm table-striped table-hover mb-0">
                  <thead>
                    <tr>
                      <th>Election</th>
                      <th class="text-nowrap">Start date</th>
                      <th>Status</th>
                      <th class="text-end">Eligible voters</th>
                      <th class="text-end">Eligible weight</th>
                      <th class="text-end">Participating voters</th>
                      <th class="text-end">Participating weight</th>
                      <th class="text-end">Turnout % (count)</th>
                      <th class="text-end">Turnout % (weight)</th>
                      <th class="text-end">Candidates / seats</th>
                      <th class="text-end">Contest ratio</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="row in rows" :key="row.election.id">
                      <td class="stack-first stack-title"><a :href="electionDetailUrl(row.election.id)">{{ row.election.name }}</a></td>
                      <td class="text-nowrap stack-aside">{{ startDateText(row) }}</td>
                      <td data-stack-label="Status">{{ row.election.status }}</td>
                      <td class="text-end" data-stack-label="Eligible voters">{{ row.eligible_count }}</td>
                      <td class="text-end" data-stack-label="Eligible weight">{{ row.eligible_weight }}</td>
                      <td class="text-end" data-stack-label="Participating voters">{{ row.participating_count }}</td>
                      <td class="text-end" data-stack-label="Participating weight">{{ row.participating_weight }}</td>
                      <td class="text-end" data-stack-label="Turnout % (count)">
                        <template v-if="row.credentials_issued">{{ row.turnout_count_pct }}%</template>
                        <span v-else class="text-muted">credentials not yet issued</span>
                      </td>
                      <td class="text-end" data-stack-label="Turnout % (weight)">
                        <template v-if="row.credentials_issued">{{ row.turnout_weight_pct }}%</template>
                        <span v-else class="text-muted">credentials not yet issued</span>
                      </td>
                      <td class="text-end" data-stack-label="Candidates / seats">{{ row.candidates_count }} / {{ row.seats }}</td>
                      <td class="text-end" data-stack-label="Contest ratio">{{ row.contest_ratio }}</td>
                    </tr>
                    <tr v-if="rows.length === 0">
                      <td colspan="11" class="text-center text-muted">No non-draft elections are available yet.</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div v-if="rows.length > 0" class="row">
        <div class="col-12">
          <div class="card">
            <div class="card-header">
              <h3 class="card-title">Turnout trend by election</h3>
            </div>
            <div class="card-body">
              <div class="chart">
                <canvas ref="chartCanvas" style="min-height: 320px; height: 320px; max-height: 320px; max-width: 100%;"></canvas>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>