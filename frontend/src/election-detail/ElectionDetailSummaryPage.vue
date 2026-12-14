<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";

import { electionStatusLabel } from "../elections/types";
import { getChartConstructor } from "../shared/browserGlobals";
import { seriesColor } from "../shared/chartPalette";
import UserNameLink from "../shared/components/UserNameLink.vue";
import { useLatestRequest } from "../shared/composables/useLatestRequest";
import { shiftIsoDay } from "../shared/dateFormatting";
import { getJson } from "../shared/http";
import { plural } from "../shared/plural";
import { buildRouteUrl, readPageParam, readRouteParams, routeQuery, syncHistory } from "../shared/routeQuery";
import { userProfileUrl } from "../shared/urlTemplates";
import { userLabel } from "../shared/userLabel";
import ElectionActionCard from "./ElectionActionCard.vue";
import ElectionInterruptedStartWarning from "./ElectionInterruptedStartWarning.vue";
import ElectionTurnoutSummary from "./ElectionTurnoutSummary.vue";
import EligibleVotersGrid from "./EligibleVotersGrid.vue";
import {
  formatElectionDateTime,
  viewerDateTime,
  type ElectionExclusionGroup,
  type ElectionCandidateItem,
  type ElectionCandidatesResponse,
  type ElectionDetailBootstrap,
  type ElectionInfoPayload,
  type ElectionInfoResponse,
} from "./types";

const props = defineProps<{
  bootstrap: ElectionDetailBootstrap;
}>();

const election = ref<ElectionInfoPayload | null>(null);
const candidateRows = ref<ElectionCandidateItem[]>([]);
const currentCandidatePage = ref(1);
const { error, run: runInfo } = useLatestRequest();
const { isLoading: candidatesLoading, error: candidatesError, run: runCandidates } = useLatestRequest();
const turnoutChartCanvas = ref<HTMLCanvasElement | null>(null);
let turnoutChart: { destroy?: () => void } | null = null;
let popStateHandler: (() => void) | null = null;

type TurnoutChartPayload = {
  labels: string[];
  counts: number[];
};

function applyRoute(): void {
  currentCandidatePage.value = readPageParam(readRouteParams(window.location.href), "candidate_page");
}

function formatElectionDay(value: string, timezoneName: string): string {
  return viewerDateTime(value, timezoneName)?.day ?? "";
}

function turnoutChartPayload(payload: ElectionInfoPayload | null): TurnoutChartPayload {
  if (!payload?.show_turnout_chart) {
    return { labels: [], counts: [] };
  }

  const countsByDay = new Map<string, number>();
  for (const row of payload.turnout_rows) {
    countsByDay.set(row.day, row.count);
  }

  const startDay = formatElectionDay(payload.start_datetime, payload.viewer_timezone);
  const endSource = payload.status === "open" ? new Date().toISOString() : payload.end_datetime;
  const endDay = formatElectionDay(endSource, payload.viewer_timezone);
  if (!startDay || !endDay || endDay < startDay) {
    return { labels: [], counts: [] };
  }

  const labels: string[] = [];
  const counts: number[] = [];
  for (let cursor = startDay; cursor && cursor <= endDay; cursor = shiftIsoDay(cursor, 1)) {
    labels.push(cursor);
    counts.push(countsByDay.get(cursor) ?? 0);
  }

  return { labels, counts };
}

function formatVotingWindow(payload: ElectionInfoPayload): string {
  return `${formatElectionDateTime(payload.start_datetime, payload.viewer_timezone)} → ${formatElectionDateTime(payload.end_datetime, payload.viewer_timezone)}`;
}

function naturalJoin(items: string[]): string {
  if (items.length === 0) {
    return "";
  }
  if (items.length === 1) {
    return items[0] || "";
  }
  if (items.length === 2) {
    return `${items[0]} and ${items[1]}`;
  }
  return `${items.slice(0, -1).join(", ")}, and ${items[items.length - 1]}`;
}

function exclusionGroupMessage(group: ElectionExclusionGroup): string {
  const who = naturalJoin(group.candidates.map((candidate) => userLabel(candidate.username, candidate.full_name)));
  return `${who} belong to the ${group.name} exclusion group: only ${group.max_elected} ${plural(group.max_elected, "candidate")} of the group can be elected.`;
}

function descriptionLines(value: string): string[] {
  return value.split(/\r?\n/);
}

function applyUpdate(patch: Partial<ElectionInfoPayload>): void {
  if (election.value !== null) {
    Object.assign(election.value, patch);
  }
}

function destroyTurnoutChart(): void {
  turnoutChart?.destroy?.();
  turnoutChart = null;
}

async function renderTurnoutChart(): Promise<void> {
  destroyTurnoutChart();
  const payload = turnoutChartPayload(election.value);
  if (!election.value?.show_turnout_chart || !payload || payload.labels.length === 0) {
    return;
  }

  await nextTick();

  const chartFactory = getChartConstructor();
  const canvas = turnoutChartCanvas.value;
  if (!chartFactory || !canvas) {
    return;
  }

  const context = canvas.getContext("2d");
  if (!context) {
    return;
  }

  turnoutChart = new chartFactory(context, {
    type: "bar",
    data: {
      labels: payload.labels,
      datasets: [
        {
          label: "Ballots submitted",
          backgroundColor: seriesColor(0),
          borderColor: seriesColor(0),
          data: payload.counts,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: {
        y: {
          beginAtZero: true,
          ticks: {
            precision: 0,
          },
        },
      },
      plugins: {
        legend: {
          display: false,
        },
      },
    },
  });
}

async function load(): Promise<void> {
  const failureMessage = "Unable to load election details right now.";
  const candidatesQuery = routeQuery(buildRouteUrl("/", { page: currentCandidatePage.value }));
  const [infoOk, candidatesOk] = await Promise.all([
    runInfo(
      () => getJson<ElectionInfoResponse>(props.bootstrap.infoApiUrl),
      (payload) => {
        election.value = payload.election;
      },
      failureMessage,
    ),
    runCandidates(
      () => getJson<ElectionCandidatesResponse>(`${props.bootstrap.candidatesApiUrl}${candidatesQuery}`),
      (payload) => {
        candidateRows.value = payload.candidates.items;
        currentCandidatePage.value = payload.candidates.pagination.page;
      },
      "Unable to load candidates right now.",
    ),
  ]);
  if (!candidatesOk) {
    error.value = failureMessage;
  }
  if (!infoOk || !candidatesOk) {
    return;
  }
  // Normalises the candidate page; other query parameters on the page URL are kept.
  syncHistory(buildRouteUrl(window.location.pathname, { candidate_page: currentCandidatePage.value }, { currentUrl: window.location.href }), false);
  await renderTurnoutChart();
}

onMounted(async () => {
  applyRoute();
  popStateHandler = () => {
    applyRoute();
    void load();
  };
  window.addEventListener("popstate", popStateHandler);
  await load();
});

onBeforeUnmount(() => {
  if (popStateHandler !== null) {
    window.removeEventListener("popstate", popStateHandler);
    popStateHandler = null;
  }
  destroyTurnoutChart();
});
</script>

<template>
  <div data-election-detail-vue-root>
    <div v-if="error" class="alert alert-danger">{{ error }}</div>

    <template v-else-if="election">
      <div data-election-detail-status-card>
        <div class="card card-outline card-primary">
          <div class="card-body">
            <dl class="row mb-0">
              <dt class="col-sm-4">Status</dt>
              <dd class="col-sm-8">{{ electionStatusLabel(election.status) }}</dd>
              <dt class="col-sm-4">Voting window</dt>
              <dd class="col-sm-8">
                {{ formatVotingWindow(election) }}
                <i
                  v-if="election.status === 'open'"
                  class="fas fa-info-circle text-muted"
                  data-bs-toggle="tooltip"
                  title="Election administrators may extend the end date if quorum is not reached."
                ></i>
              </dd>
              <dt class="col-sm-4">Seats</dt>
              <dd class="col-sm-8">{{ election.number_of_seats }}</dd>
            </dl>

            <p v-if="election.description">{{ election.description }}</p>

            <p v-if="election.url" class="mb-2">
              <a :href="election.url" target="_blank" rel="noopener noreferrer">{{ election.url }}</a>
            </p>
          </div>
        </div>
      </div>

      <Teleport v-if="bootstrap.manage" to="[data-election-detail-interrupted-start]">
        <ElectionInterruptedStartWarning
          v-if="election.interrupted_start"
          :missing-count="election.interrupted_start.missing_email_count"
          :start-recorded="election.interrupted_start.start_recorded"
          :complete-api-url="bootstrap.manage.completeStartApiUrl"
          :progress-api-url="bootstrap.manage.reminderProgressApiUrl"
        />
      </Teleport>

      <Teleport to="[data-election-detail-actions]">
        <ElectionActionCard :bootstrap="bootstrap" :election="election" @refresh="load" @update="applyUpdate" />
      </Teleport>

      <Teleport to="[data-election-detail-wide-sections]">
        <div v-if="election.status === 'tallied'" class="col-12">
          <div class="card card-success">
            <div class="card-header">
              <h3 class="card-title">Results</h3>
            </div>
            <div class="card-body">
              <div v-if="election.tally_winners.length > 0">
                <h5 class="mb-2"><strong>Elected</strong></h5>
                <ul>
                  <li v-for="winner in election.tally_winners" :key="winner.username">
                    <UserNameLink :username="winner.username" :full-name="winner.full_name" :href="userProfileUrl(winner.username)" />
                  </li>
                </ul>
                <p v-if="election.empty_seats > 0"><strong>Empty seats:</strong> {{ election.empty_seats }}</p>
              </div>

              <div v-if="election.turnout_stats">
                <h5 class="mb-2"><strong>Participation</strong></h5>
                <ElectionTurnoutSummary :stats="election.turnout_stats" />
              </div>
            </div>
          </div>
        </div>

        <div v-if="turnoutChartPayload(election).labels.length > 0" class="col-12">
          <div class="card card-outline card-secondary">
            <div class="card-header">
              <h3 class="card-title">Participation{{ election.status === "open" ? " so far" : "" }}</h3>
            </div>
            <div class="card-body">
              <div class="row">
                <div v-if="election.status === 'open' && election.turnout_stats" class="col-12 col-lg-4">
                  <ElectionTurnoutSummary :stats="election.turnout_stats" />
                </div>

                <div class="col-12" :class="{ 'col-lg-8 mt-3 mt-lg-0': election.status === 'open' }">
                  <p class="mb-2"><strong>Ballots submitted over time (including superseded ballots)</strong></p>
                  <div class="chart">
                    <canvas ref="turnoutChartCanvas" style="min-height: 250px; height: 250px; max-height: 250px; max-width: 100%;"></canvas>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div class="col-12">
          <div class="card card-outline card-success">
            <div class="card-header">
              <h3 class="card-title">Candidates</h3>
            </div>
            <div class="card-body">
              <div v-if="candidatesError" class="text-muted">{{ candidatesError }}</div>
              <div v-else-if="candidatesLoading" class="text-muted">Loading candidates...</div>
              <div v-else class="row">
                <div v-for="candidate in candidateRows" :key="candidate.id" class="col-12 col-md-6 col-xl-6 mb-3">
                  <div class="card card-primary h-100">
                    <div class="card-header">
                      <h3 class="card-title mb-0">
                        <UserNameLink :username="candidate.username" :full-name="candidate.full_name" :href="userProfileUrl(candidate.username)" />
                      </h3>
                    </div>
                    <div class="card-body">
                      <div v-if="candidate.avatar_url" style="float:left; margin-right:1rem; margin-bottom:0.5rem;">
                        <img
                          :src="candidate.avatar_url"
                          class="rounded-circle"
                          style="width:120px;height:120px;object-fit:cover;"
                          alt="Avatar"
                          :title="candidate.full_name"
                        >
                      </div>
                      <p v-if="candidate.description" class="mb-2">
                        <template v-for="(line, index) in descriptionLines(candidate.description)" :key="`${candidate.id}-${index}`">
                          <br v-if="index > 0">
                          {{ line }}
                        </template>
                      </p>

                      <p v-if="candidate.url" class="mb-2">
                        <a :href="candidate.url" target="_blank" rel="noopener noreferrer">{{ candidate.url }}</a>
                      </p>

                      <hr class="candidate-card-divider" />
                      <p class="mb-0" data-candidate-nominator>
                        <strong>Nominated by:</strong> <template v-if="candidate.nominator_kind === 'organization'">{{ candidate.nominator_name || candidate.nominated_by }}</template><UserNameLink
                          v-else-if="candidate.nominated_by"
                          :username="candidate.nominated_by"
                          :full-name="candidate.nominator_name"
                          :href="userProfileUrl(candidate.nominated_by)"
                        />
                      </p>
                    </div>
                  </div>
                </div>
              </div>

              <div v-if="election.exclusion_groups.length > 0" class="card card-outline card-danger mt-3">
                <div class="card-body">
                  <p v-for="group in election.exclusion_groups" :key="group.name" class="mb-2">{{ exclusionGroupMessage(group) }}</p>
                </div>
              </div>
            </div>
          </div>
        </div>
      </Teleport>

      <Teleport v-if="bootstrap.manage" to="[data-election-detail-voters]">
        <EligibleVotersGrid :urls="bootstrap.manage" :election-status="election.status" />
      </Teleport>
    </template>
  </div>
</template>

<style scoped>
.candidate-card-divider {
  clear: both;
}
</style>