<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from "vue";

import { electionStatus } from "../elections/types";
import { seriesColor } from "../shared/chartPalette";
import ConfirmationNotice from "../shared/components/ConfirmationNotice.vue";
import ExternalLink from "../shared/components/ExternalLink.vue";
import UserNameLink from "../shared/components/UserNameLink.vue";
import { useLatestRequest } from "../shared/composables/useLatestRequest";
import { useRouteState } from "../shared/composables/useRoutedList";
import { formatUtcDate, formatUtcDateTime, localWindowNotes, shiftIsoDay } from "../shared/dateFormatting";
import { getJson } from "../shared/http";
import { plural } from "../shared/plural";
import { buildRouteUrl, readPageParam, routeQuery, syncHistory } from "../shared/routeQuery";
import { electionAlgorithmUrl, userProfileUrl } from "../shared/urlTemplates";
import { userLabel } from "../shared/userLabel";
import ElectionActionCard from "./ElectionActionCard.vue";
import ElectionTurnoutSummary from "./ElectionTurnoutSummary.vue";
import EligibleVotersGrid from "./EligibleVotersGrid.vue";
import {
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
const confirmation = ref<InstanceType<typeof ConfirmationNotice> | null>(null);
const currentCandidatePage = ref(1);
const { error, run: runInfo } = useLatestRequest();
const { isLoading: candidatesLoading, error: candidatesError, run: runCandidates } = useLatestRequest();
const turnoutChartCanvas = ref<HTMLCanvasElement | null>(null);
let turnoutChart: { destroy?: () => void } | null = null;

type TurnoutChartPayload = {
  labels: string[];
  counts: number[];
};

// `load` normalises the URL itself (keeping other query parameters), so the pushState flag is unused.
useRouteState({
  routeValues: () => ({ candidate_page: currentCandidatePage.value }),
  applyRoute: (params) => {
    currentCandidatePage.value = readPageParam(params, "candidate_page");
  },
  load,
});

const status = computed(() => election.value && electionStatus(election.value.status, election.value.end_datetime));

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
    labels.push(formatUtcDate(cursor));
    counts.push(countsByDay.get(cursor) ?? 0);
  }

  return { labels, counts };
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

async function onElectionChanged(done: string): Promise<void> {
  await load();
  await confirmation.value?.show(done);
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

  // Chart.js is fetched only for an election that draws the chart; most of this page's views have none.
  const { Chart } = await import("../shared/chart");
  await nextTick();

  // Another render may have drawn while Chart.js loaded; a page left meanwhile has no canvas.
  destroyTurnoutChart();
  const canvas = turnoutChartCanvas.value;
  if (!canvas) {
    return;
  }

  const context = canvas.getContext("2d");
  if (!context) {
    return;
  }

  turnoutChart = new Chart(context, {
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

onBeforeUnmount(() => {
  destroyTurnoutChart();
});
</script>

<template>
  <div data-election-detail-vue-root>
    <div v-if="error" class="alert alert-danger">{{ error }}</div>

    <template v-else-if="election">
      <ConfirmationNotice ref="confirmation" />
      <div data-election-detail-status-card>
        <div class="card">
          <div class="card-body">
            <div v-if="status?.isPastEnd" class="alert alert-warning">
              <!-- A ballot is accepted until the election is closed, so a voter isn't told voting has ended. -->
              <b>{{ election.can_vote ? "The end date has passed, but you can still vote." : "Voting has ended." }}</b>
              The election committee will conclude it, or extend it if too few people voted.
            </div>
            <div v-else-if="election.status === 'closed'" class="alert alert-info">
              <b>Voting is closed.</b> The results appear here once the votes are counted.
            </div>

            <dl class="row mb-0">
              <dt class="col-sm-4">Status</dt>
              <dd class="col-sm-8"><span class="badge" :class="status?.class">{{ status?.label }}</span></dd>
              <dt class="col-sm-4">Voting window</dt>
              <dd class="col-sm-8">
                {{ formatUtcDateTime(election.start_datetime) }} to {{ formatUtcDateTime(election.end_datetime) }}
                <i
                  v-if="election.status === 'open' && !status?.isPastEnd"
                  class="fas fa-info-circle text-muted"
                  data-bs-toggle="tooltip"
                  title="Election administrators may extend the end date if quorum is not reached."
                ></i>
                <div v-for="note in localWindowNotes(election.start_datetime, election.end_datetime)" :key="note" class="small text-muted">{{ note }}</div>
              </dd>
              <dt class="col-sm-4">Seats</dt>
              <dd class="col-sm-8">{{ election.number_of_seats }}</dd>
            </dl>

            <p v-if="election.description">{{ election.description }}</p>

            <p v-if="election.url" class="mb-2">
              <ExternalLink :url="election.url" new-tab />
            </p>
          </div>
        </div>
      </div>

      <Teleport to="[data-election-detail-actions]">
        <ElectionActionCard :bootstrap="bootstrap" :election="election" @refresh="onElectionChanged" @update="applyUpdate" />
      </Teleport>

      <Teleport to="[data-election-detail-counting]">
        <p class="mb-2">
          Winners are selected using <strong>{{ election.algorithm_name }}, version {{ election.algorithm_version }}</strong>, a ranked-choice, multi-winner method.
        </p>
        <ul class="mb-3">
          <li><strong>How it works:</strong> you rank candidates. Votes start with your top choice and can transfer to your next choices as candidates are elected or eliminated.</li>
          <li v-if="election.algorithm_version === '1.0'"><strong>How it is calculated:</strong> vote shares are calculated to 80 significant digits, and ties are settled by fixed, published tie-break rules.</li>
          <li v-else><strong>How it is calculated:</strong> vote shares are calculated to 9 decimal places exactly as the published PR Foundation reference rule specifies, and ties are settled by a lot drawn when the election started.</li>
          <li><strong>Why you can check it:</strong> the candidates and their tie-break identifiers are published when the election starts. After it is concluded, the ballots (without names) and every step of the count are published<template v-if="election.algorithm_version !== '1.0'">, and anyone can recount them with an independent program</template>. The audit log shows whether the key records were also written to Rekor, a public log that AlmaLinux cannot edit.</li>
        </ul>
        <p class="mb-2">
          See <a :href="electionAlgorithmUrl(election.algorithm_version)">Election algorithm, version {{ election.algorithm_version }}</a> for the exact rules and how to verify a result.
          The <strong>audit log</strong> and the downloadable <strong>ballots ledger (JSON)</strong> and <strong>audit log (JSON)</strong> are linked from this page once the election is concluded.
        </p>
      </Teleport>

      <Teleport to="[data-election-detail-wide-sections]">
        <div v-if="election.status === 'tallied'" class="col-12">
          <div class="card">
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
          <div class="card" data-election-participation-card>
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
          <div class="card" data-election-candidates-card>
            <div class="card-header">
              <h3 class="card-title">Candidates</h3>
            </div>
            <div class="card-body">
              <div v-if="candidatesError" class="text-muted">{{ candidatesError }}</div>
              <div v-else-if="candidatesLoading" class="text-muted">Loading candidates...</div>
              <div v-else class="row">
                <div v-for="candidate in candidateRows" :key="candidate.id" class="col-12 col-md-6 col-xl-6 mb-3">
                  <div class="card h-100" data-candidate-card>
                    <div class="card-body d-flex align-items-start gap-3">
                      <img
                        v-if="candidate.avatar_url"
                        :src="candidate.avatar_url"
                        class="rounded-circle flex-shrink-0"
                        style="width:64px;height:64px;object-fit:cover;"
                        alt="Avatar"
                        :title="candidate.full_name"
                      >
                      <div class="text-break" style="min-width: 0;">
                        <h5 class="fw-bold mb-1" data-candidate-name>
                          <UserNameLink :username="candidate.username" :full-name="candidate.full_name" :href="userProfileUrl(candidate.username)" />
                        </h5>
                        <p v-if="candidate.description" class="mb-1">
                          <template v-for="(line, index) in descriptionLines(candidate.description)" :key="`${candidate.id}-${index}`">
                            <br v-if="index > 0">
                            {{ line }}
                          </template>
                        </p>

                        <p v-if="candidate.url" class="mb-1">
                          <ExternalLink :url="candidate.url" new-tab />
                        </p>

                        <p class="small text-muted mb-0" data-candidate-nominator>
                          Nominated by <template v-if="candidate.nominator_kind === 'organization'">{{ candidate.nominator_name || candidate.nominated_by }}</template><UserNameLink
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
              </div>

              <div v-if="election.exclusion_groups.length > 0" class="card mt-3">
                <div class="card-body">
                  <p v-for="group in election.exclusion_groups" :key="group.name" class="mb-2">{{ exclusionGroupMessage(group) }}</p>
                </div>
              </div>
            </div>
          </div>
        </div>
      </Teleport>

      <Teleport v-if="bootstrap.manage" to="[data-election-detail-voters]">
        <EligibleVotersGrid
          :urls="bootstrap.manage"
          :election-status="election.status"
          :end-datetime="election.end_datetime"
          :can-edit-system-templates="Boolean(election.can_edit_system_templates)"
        />
      </Teleport>
    </template>
  </div>
</template>
