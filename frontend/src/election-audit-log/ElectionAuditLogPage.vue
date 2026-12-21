<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from "vue";

import {
  auditEventBody,
  auditEventIcon,
  auditEventTitle,
  auditJumpLinks,
  rekorEntryUrl,
  type ElectionAuditBootstrap,
  type ElectionAuditItem,
  type ElectionAuditLogResponse,
  type ElectionAuditSummaryResponse,
} from "./types";
import { getChartConstructor } from "../shared/browserGlobals";
import { copyToClipboard } from "../shared/clipboard";
import VerificationScripts from "../shared/components/VerificationScripts.vue";
import { buildVerificationSnippet } from "../shared/electionVerification";
import { useLatestRequest } from "../shared/composables/useLatestRequest";
import { useRouteState } from "../shared/composables/useRoutedList";
import { formatUtcDate, formatUtcDateTime, parseDate } from "../shared/dateFormatting";
import { plural } from "../shared/plural";
import { getJson } from "../shared/http";
import { readPageParam, routeQuery, syncHistory } from "../shared/routeQuery";
import { buildSankeyChart, type SankeyFlow } from "../shared/sankeyChart";
import { userProfileUrl } from "../shared/urlTemplates";

const props = defineProps<{
  bootstrap: ElectionAuditBootstrap;
}>();

const items = ref<ElectionAuditItem[]>([]);
const pagination = ref<ElectionAuditLogResponse["audit_log"]["pagination"] | null>(null);
const jumpLinks = computed(() => auditJumpLinks(items.value));
const summary = ref<ElectionAuditSummaryResponse["summary"] | null>(null);
const currentPage = ref(1);
const { isLoading: auditLoading, error, run } = useLatestRequest();
const copyError = ref("");
const sankeyRenderRetryDelayMs = 50;
const sankeyRenderMaxAttempts = 20;
let sankeyChart: { destroy?: () => void } | null = null;
let sankeyRenderTimeoutId: number | null = null;
let sankeyRenderAttempt = 0;


const groupedItems = computed(() => {
  const groups: Array<{ dateLabel: string; items: ElectionAuditItem[] }> = [];
  for (const item of items.value) {
    const dateLabel = formatDateLabel(item.timestamp);
    const lastGroup = groups.at(-1);
    if (lastGroup && lastGroup.dateLabel === dateLabel) {
      lastGroup.items.push(item);
      continue;
    }
    groups.push({ dateLabel, items: [item] });
  }
  return groups;
});

const hasNewer = computed(() => pagination.value !== null && pagination.value.page > 1);
const hasOlder = computed(() => pagination.value !== null && pagination.value.page < pagination.value.num_pages);

const { routeUrl } = useRouteState({
  routeValues: () => ({ page: currentPage.value }),
  applyRoute: (params) => {
    currentPage.value = readPageParam(params);
  },
  // The summary is fetched once; back/forward and paging reuse it.
  load: (pushState) => load(pushState, summary.value === null),
});

// Audit times and day headings are in UTC, like the election window shown above them.
function formatTime(value: string | null | undefined): string {
  return parseDate(value)?.toISOString().slice(11, 19) ?? "";
}

function formatDateLabel(value: string | null | undefined): string {
  return formatUtcDate(value) || "Unknown";
}

function formatNumber4(value: number | string | null | undefined): string {
  if (value === null || value === undefined || value === "") {
    return "";
  }
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed.toFixed(4) : String(value);
}

// Version 2.0 publishes exact 9-decimal strings; rounding them to 4 places would make a decided elimination
// (1.999999996 against 2.000000000) look like a tie. Version 1.0 keeps its 4 places.
function formatCount(value: number | string | null | undefined): string {
  return props.bootstrap.algorithmVersion === "1.0" ? formatNumber4(value) : String(value ?? "");
}

function payloadValue(item: ElectionAuditItem, key: string): string {
  const value = item.payload[key];
  if (value === null || value === undefined || value === "") {
    return "";
  }
  return String(value);
}

function payloadBooleanText(item: ElectionAuditItem, key: string): string {
  return item.payload[key] ? "true" : "false";
}

function payloadCandidates(item: ElectionAuditItem): Array<{ id: unknown; freeipa_username: unknown; tiebreak_uuid: unknown }> {
  const candidates = item.payload.candidates;
  return Array.isArray(candidates) ? candidates : [];
}

function textLines(value: string | null | undefined): string[] {
  const text = String(value || "");
  if (!text) {
    return [];
  }
  return text.split(/\r?\n/);
}

function shortHash(value: string | null | undefined): string {
  if (!value) {
    return "";
  }
  if (value.length <= 16) {
    return value;
  }
  return `${value.slice(0, 16)}…`;
}

async function copyText(text: string): Promise<void> {
  const trimmed = text.trim();
  if (!trimmed) {
    return;
  }
  copyError.value = (await copyToClipboard(trimmed)) ? "" : "Could not copy to the clipboard. Select the text and copy it manually.";
}

function destroySankeyChart(): void {
  sankeyChart?.destroy?.();
  sankeyChart = null;
}

function cancelQueuedSankeyChartRender(): void {
  if (sankeyRenderTimeoutId === null) {
    return;
  }
  window.clearTimeout(sankeyRenderTimeoutId);
  sankeyRenderTimeoutId = null;
}

function queueSankeyChartRender(resetAttempts = true): void {
  cancelQueuedSankeyChartRender();
  if (resetAttempts) {
    sankeyRenderAttempt = 0;
  }
  if (sankeyRenderAttempt >= sankeyRenderMaxAttempts) {
    return;
  }
  const delay = resetAttempts ? 0 : sankeyRenderRetryDelayMs;
  sankeyRenderTimeoutId = window.setTimeout(() => {
    sankeyRenderTimeoutId = null;
    sankeyRenderAttempt += 1;
    void renderSankeyChart();
  }, delay);
}

async function renderSankeyChart(): Promise<void> {
  destroySankeyChart();

  const flows = summary.value?.sankey_flows || [];
  if (flows.length === 0) {
    return;
  }

  await nextTick();

  const canvas = document.getElementById("tally-sankey-chart") as HTMLCanvasElement | null;
  const chartFactory = getChartConstructor();
  if (!canvas || !canvas.getContext || !chartFactory) {
    queueSankeyChartRender(false);
    return;
  }

  sankeyChart = buildSankeyChart(
    chartFactory,
    canvas,
    flows as SankeyFlow[],
    summary.value?.sankey_elected_nodes || [],
    summary.value?.sankey_eliminated_nodes || [],
  );
  if (sankeyChart) {
    sankeyRenderAttempt = 0;
    return;
  }
  queueSankeyChartRender(false);
}

async function load(pushState: boolean, includeSummary = false): Promise<void> {
  if (includeSummary) {
    // The summary only feeds the optional flow chart, so a failure leaves the chart out quietly.
    void getJson<ElectionAuditSummaryResponse>(props.bootstrap.summaryApiUrl).then(
      (payload) => {
        summary.value = payload.summary;
        queueSankeyChartRender();
      },
      () => undefined,
    );
  }

  const auditOk = await run(
    () => getJson<ElectionAuditLogResponse>(`${props.bootstrap.apiUrl}${routeQuery(routeUrl())}`),
    (payload) => {
      items.value = payload.audit_log.items;
      pagination.value = payload.audit_log.pagination;
      currentPage.value = payload.audit_log.pagination.page;
      // A reload keeps the jump-link anchor; paging starts the new page at its top.
      syncHistory(pushState ? routeUrl() : `${routeUrl()}${window.location.hash}`, pushState);
    },
    "Unable to load the election audit log right now.",
  );
  if (auditOk && summary.value) {
    queueSankeyChartRender();
  }
}

function jumpToAnchor(anchor: string): void {
  if (!anchor) {
    return;
  }
  window.history.pushState(null, "", `${routeUrl()}#${encodeURIComponent(anchor)}`);
  document.getElementById(anchor)?.scrollIntoView({ block: "start", behavior: "smooth" });
}

async function onPageChange(pageNumber: number): Promise<void> {
  currentPage.value = pageNumber;
  await load(true);
}

onBeforeUnmount(() => {
  cancelQueuedSankeyChartRender();
  sankeyRenderAttempt = 0;
  destroySankeyChart();
});
</script>

<template>
  <div data-election-audit-log-vue-root>
    <div v-if="copyError" class="alert alert-warning" role="alert">{{ copyError }}</div>
    <div v-if="error" class="alert alert-danger">{{ error }}</div>
    <div v-else class="row">
      <div class="col-lg-4">
        <div class="card card-outline card-primary">
          <div class="card-header">
            <h3 class="card-title">Election</h3>
          </div>
          <div class="card-body">
            <dl class="row mb-0">
              <dt class="col-sm-5">Name</dt>
              <dd class="col-sm-7">{{ bootstrap.name }}</dd>
              <dt class="col-sm-5">Status</dt>
              <dd class="col-sm-7">{{ bootstrap.status }}</dd>
              <dt class="col-sm-5">Voting window</dt>
              <dd class="col-sm-7">{{ formatUtcDateTime(bootstrap.startDatetime) }} → {{ formatUtcDateTime(bootstrap.endDatetime) }}</dd>
              <dt class="col-sm-5">Seats</dt>
              <dd class="col-sm-7">{{ bootstrap.numberOfSeats }}</dd>
              <dt class="col-sm-5">Unique voters</dt>
              <dd class="col-sm-7">{{ summary?.ballots_cast ?? 0 }}</dd>
              <dt class="col-sm-5">Votes cast</dt>
              <dd class="col-sm-7">{{ summary?.votes_cast ?? 0 }}</dd>
              <dt class="col-sm-5">Counting method</dt>
              <dd class="col-sm-7">{{ bootstrap.algorithmName }}</dd>
              <dt class="col-sm-5">Algorithm version</dt>
              <dd class="col-sm-7">{{ bootstrap.algorithmVersion }}</dd>
              <dt class="col-sm-5">Specification</dt>
              <dd class="col-sm-7"><a :href="bootstrap.algorithmUrl">Election algorithm, version {{ bootstrap.algorithmVersion }}</a></dd>
              <dt class="col-sm-5" title="The quota is recalculated at every step; this is the last one.">Quota (final)</dt>
              <dd class="col-sm-7">{{ formatCount(summary?.quota) }}</dd>
            </dl>

            <hr class="my-3">

            <a class="btn btn-outline-primary w-100" :href="bootstrap.detailUrl" title="Return to election details">Back to election page</a>
          </div>
        </div>

        <div v-if="bootstrap.status === 'tallied' && summary" class="card card-outline card-success">
          <div class="card-header">
            <h3 class="card-title">Tally summary</h3>
          </div>
          <div class="card-body">
            <template v-if="summary.tally_elected_users.length > 0">
              <p class="mb-2"><strong>Elected:</strong></p>
              <ul class="ps-3 ms-2">
                <li v-for="winner in summary.tally_elected_users" :key="winner.username">
                  {{ winner.full_name }} (<a :href="userProfileUrl(winner.username)">{{ winner.username }}</a>)
                </li>
              </ul>
              <p v-if="summary.empty_seats > 0"><strong>Empty seats:</strong> {{ summary.empty_seats }}</p>
            </template>
            <p v-else class="mb-0">No elected list was recorded.</p>
          </div>
        </div>

        <div class="card card-outline card-secondary" data-election-audit-verification>
          <div class="card-header">
            <h3 class="card-title">Verify this election</h3>
          </div>
          <div class="card-body">
            <p>
              The scripts read <code>public-ballots.json</code> and <code>public-audit.json</code> from the folder they run in: keep these downloads there.
            </p>
            <a class="btn btn-outline-secondary w-100" :href="bootstrap.publicBallotsUrl" title="Download ballots (JSON)">Download ballots (JSON)</a>
            <a class="btn btn-outline-secondary w-100 mt-2 mb-3" :href="bootstrap.publicAuditUrl" title="Download audit log (JSON)">Download audit log (JSON)</a>

            <h5>Verification scripts</h5>
            <VerificationScripts :urls="bootstrap" />

            <template v-if="summary">
              <h5>Copy/paste constants for local verification</h5>
              <p class="text-muted">
                Copy/paste the block below into <code>verify-ballot-hash.py</code>. You still need to enter your own vote choices and the details from your receipt email.
              </p>
              <pre class="bg-body-tertiary text-body p-3"><code>{{ buildVerificationSnippet({ id: bootstrap.electionId, name: bootstrap.name }, summary.candidates) }}</code></pre>
              <p class="text-muted mb-0">
                For <code>verify-ballot-chain.py</code>, set <code>election_id</code> to the same value and enter your own ranking and the weight from your receipt email.
              </p>
            </template>
          </div>
        </div>
      </div>

      <div class="col-lg-8">
        <div class="card card-outline card-info">
          <div class="card-header">
            <h3 class="card-title">Timeline</h3>
          </div>
          <div class="card-body">
            <div id="timeline-top" class="d-flex flex-wrap align-items-center justify-content-between mb-2">
              <div class="btn-group btn-group-sm mb-2" role="group" aria-label="Jump to">
                <a v-for="jump in jumpLinks" :key="jump.anchor" class="btn btn-outline-secondary" :href="`#${jump.anchor}`" :title="`Jump to ${jump.label}`" @click.prevent="jumpToAnchor(jump.anchor)">{{ jump.label }}</a>
              </div>

              <div v-if="hasNewer || hasOlder" class="btn-group btn-group-sm mb-2" role="group" aria-label="Timeline navigation">
                <a v-if="hasNewer" class="btn btn-outline-secondary" :href="routeUrl({ page: currentPage - 1 })" title="Show newer timeline events" @click.prevent="onPageChange(currentPage - 1)">Newer</a>
                <a v-if="hasOlder" class="btn btn-outline-secondary" :href="routeUrl({ page: currentPage + 1 })" title="Load older timeline events" @click.prevent="onPageChange(currentPage + 1)">Load older</a>
              </div>
            </div>

            <div v-if="auditLoading" class="text-muted">Loading audit log...</div>
            <div v-else class="timeline">
              <template v-if="groupedItems.length > 0">
                <template v-for="group in groupedItems" :key="group.dateLabel">
                  <div class="time-label">
                    <span class="text-bg-success">{{ group.dateLabel }}</span>
                  </div>
                  <div v-for="(item, itemIndex) in group.items" :key="`${item.event_type}-${item.timestamp}-${itemIndex}`">
                  <i :class="`timeline-icon ${auditEventIcon(item)}`"></i>
                  <div class="timeline-item" :id="jumpLinks.find((jump) => jump.item === item)?.anchor">
                    <span class="time"><i class="fas fa-clock"></i> {{ formatTime(item.timestamp) }}</span>
                    <h3 class="timeline-header">{{ auditEventTitle(item) }}</h3>
                    <div class="timeline-body">
                      <template v-if="item.event_type === 'tally_round'">
                        <p v-if="payloadValue(item, 'quota')" class="mb-2"><strong>Quota at this step:</strong> {{ formatCount(payloadValue(item, "quota")) }}</p>
                        <p v-if="item.summary_text" class="mb-2">
                          <template v-for="(line, lineIndex) in textLines(item.summary_text)" :key="`summary-${lineIndex}`">
                            {{ line }}<br v-if="lineIndex < textLines(item.summary_text).length - 1">
                          </template>
                        </p>
                      </template>

                      <template v-else-if="item.event_type === 'ballots_submitted_summary'">
                        <p class="mb-2"><strong>{{ item.ballots_count }}</strong> {{ plural(item.ballots_count ?? 0, "ballot") }} submitted.</p>
                      </template>

                      <template v-else-if="item.event_type === 'election_end_extended'">
                        <p class="mb-2"><strong>Election end was extended</strong></p>
                        <dl class="row mb-2">
                          <template v-if="payloadValue(item, 'previous_end_datetime')"><dt class="col-sm-5">Previous end</dt><dd class="col-sm-7">{{ payloadValue(item, "previous_end_datetime") }}</dd></template>
                          <template v-if="payloadValue(item, 'new_end_datetime')"><dt class="col-sm-5">New end</dt><dd class="col-sm-7">{{ payloadValue(item, "new_end_datetime") }}</dd></template>
                        </dl>
                      </template>

                      <template v-else-if="item.event_type === 'quorum_reached'">
                        <p class="mb-2"><strong>Quorum reached</strong></p>
                        <dl class="row mb-2">
                          <template v-if="payloadValue(item, 'quorum_percent')"><dt class="col-sm-5">Quorum percent</dt><dd class="col-sm-7">{{ payloadValue(item, "quorum_percent") }}%</dd></template>
                          <template v-if="payloadValue(item, 'required_participating_voter_count')"><dt class="col-sm-5">Voters required</dt><dd class="col-sm-7">{{ payloadValue(item, "required_participating_voter_count") }}</dd></template>
                          <template v-if="payloadValue(item, 'required_participating_vote_weight_total')"><dt class="col-sm-5">Vote weight required</dt><dd class="col-sm-7">{{ payloadValue(item, "required_participating_vote_weight_total") }}</dd></template>
                          <template v-if="payloadValue(item, 'participating_voter_count')"><dt class="col-sm-5">Voters participated</dt><dd class="col-sm-7">{{ payloadValue(item, "participating_voter_count") }}</dd></template>
                          <template v-if="payloadValue(item, 'participating_vote_weight_total')"><dt class="col-sm-5">Vote weight participated</dt><dd class="col-sm-7">{{ payloadValue(item, "participating_vote_weight_total") }}</dd></template>
                          <template v-if="payloadValue(item, 'eligible_voter_count')"><dt class="col-sm-5">Eligible voters</dt><dd class="col-sm-7">{{ payloadValue(item, "eligible_voter_count") }}</dd></template>
                        </dl>
                      </template>

                      <template v-else-if="item.event_type === 'election_started'">
                        <p class="mb-2">
                          <strong>Genesis chain head:</strong>
                          <code class="ms-2" :title="payloadValue(item, 'genesis_chain_hash')">{{ shortHash(payloadValue(item, "genesis_chain_hash")) }}</code>
                          <button type="button" class="btn btn-outline-secondary btn-sm py-0 px-1 ms-2 js-copy-hash" :data-hash="payloadValue(item, 'genesis_chain_hash')" aria-label="Copy genesis chain head" title="Copy genesis chain head" @click="copyText(payloadValue(item, 'genesis_chain_hash'))"><i class="fas fa-copy" aria-hidden="true"></i></button>
                        </p>
                        <dl v-if="payloadValue(item, 'config_manifest_sha256')" class="row mb-2">
                          <dt class="col-sm-5">Chain version</dt>
                          <dd class="col-sm-7">{{ payloadValue(item, "chain_version") }}</dd>
                          <dt class="col-sm-5">Configuration digest</dt>
                          <dd class="col-sm-7">
                            <code :title="payloadValue(item, 'config_manifest_sha256')">{{ shortHash(payloadValue(item, "config_manifest_sha256")) }}</code>
                            <button type="button" class="btn btn-outline-secondary btn-sm py-0 px-1 ms-2 js-copy-hash" :data-hash="payloadValue(item, 'config_manifest_sha256')" aria-label="Copy configuration digest" title="Copy configuration digest" @click="copyText(payloadValue(item, 'config_manifest_sha256'))"><i class="fas fa-copy" aria-hidden="true"></i></button>
                          </dd>
                          <dt class="col-sm-5">Seats / quorum</dt>
                          <dd class="col-sm-7">{{ payloadValue(item, "number_of_seats") }} / {{ payloadValue(item, "quorum") }}%</dd>
                        </dl>
                        <template v-if="payloadCandidates(item).length > 0">
                          <p class="mb-1"><strong>Candidates and tie-break identifiers:</strong></p>
                          <p v-if="bootstrap.algorithmVersion === '1.0'" class="text-muted mb-1" style="font-size:0.85em;">Used only when a tie remains after the other tie-break rules: the higher identifier is elected first, the lower one is eliminated first.</p>
                          <p v-else class="text-muted mb-1" style="font-size:0.85em;">Drawn when the election started. Every tie is settled by these: the lowest identifier is eliminated first; when exclusion groups make the order of election matter, the highest is elected first among exactly equal votes.</p>
                          <table class="table table-sm table-borderless mb-2" style="font-size:0.85em;">
                            <thead><tr><th>Username</th><th>ID</th><th>Tie-break UUID</th></tr></thead>
                            <tbody>
                              <tr v-for="candidate in payloadCandidates(item)" :key="String(candidate.id)">
                                <td>{{ candidate.freeipa_username }}</td>
                                <td>{{ candidate.id }}</td>
                                <td><code>{{ candidate.tiebreak_uuid }}</code></td>
                              </tr>
                            </tbody>
                          </table>
                        </template>
                      </template>

                      <template v-else-if="item.event_type === 'chain_head_checkpoint'">
                        <p class="mb-2">
                          <strong>Chain head at {{ formatTime(item.timestamp) }} UTC:</strong>
                          <code class="ms-2" :title="payloadValue(item, 'chain_head')">{{ shortHash(payloadValue(item, "chain_head")) }}</code>
                          <button type="button" class="btn btn-outline-secondary btn-sm py-0 px-1 ms-2 js-copy-hash" :data-hash="payloadValue(item, 'chain_head')" aria-label="Copy chain head" title="Copy chain head" @click="copyText(payloadValue(item, 'chain_head'))"><i class="fas fa-copy" aria-hidden="true"></i></button>
                        </p>
                      </template>

                      <template v-else-if="item.event_type === 'election_closed'">
                        <p class="mb-2">
                          <strong>Final chain head:</strong>
                          <code class="ms-2" :title="payloadValue(item, 'chain_head')">{{ shortHash(payloadValue(item, "chain_head")) }}</code>
                          <button type="button" class="btn btn-outline-secondary btn-sm py-0 px-1 ms-2 js-copy-hash" :data-hash="payloadValue(item, 'chain_head')" aria-label="Copy final chain head" title="Copy final chain head" @click="copyText(payloadValue(item, 'chain_head'))"><i class="fas fa-copy" aria-hidden="true"></i></button>
                        </p>
                        <template v-if="item.payload.credentials_affected !== undefined || item.payload.emails_scrubbed !== undefined">
                          <p class="mb-2"><strong>Credentials anonymized:</strong> {{ payloadBooleanText(item, "credentials_affected") }}</p>
                          <p class="mb-2"><strong>Emails scrubbed:</strong> {{ payloadBooleanText(item, "emails_scrubbed") }}</p>
                        </template>
                      </template>

                      <template v-else-if="item.event_type === 'election_anonymized'">
                        <p class="mb-2">Voter credentials anonymized and sensitive emails scrubbed.</p>
                        <dl class="row mb-0">
                          <dt class="col-sm-6">Credentials anonymized</dt>
                          <dd class="col-sm-6">{{ payloadValue(item, "credentials_affected") || 0 }}</dd>
                          <dt class="col-sm-6">Emails scrubbed</dt>
                          <dd class="col-sm-6">{{ payloadValue(item, "emails_scrubbed") || 0 }}</dd>
                          <template v-if="item.payload.scrub_anomaly === true"><dt class="col-sm-6">Scrub anomaly detected</dt><dd class="col-sm-6">true</dd></template>
                        </dl>
                      </template>

                      <template v-else-if="item.event_type === 'tally_completed'">
                        <template v-if="item.elected_users && item.elected_users.length > 0">
                          <p class="mb-2"><strong>Elected:</strong></p>
                          <ul class="ps-3 ms-2">
                            <li v-for="winner in item.elected_users" :key="winner.username">
                              {{ winner.full_name }} (<a :href="userProfileUrl(winner.username)">{{ winner.username }}</a>)
                            </li>
                          </ul>
                        </template>
                        <p v-if="summary && summary.empty_seats > 0" class="mt-2"><strong>Empty seats:</strong> {{ summary.empty_seats }}</p>
                        <div v-if="summary && summary.sankey_flows.length > 0" class="mt-3">
                          <div class="chart election-sankey-chart">
                            <canvas
                              id="tally-sankey-chart"
                              data-sankey-chart
                              aria-label="Vote flow by round"
                              role="img"
                            ></canvas>
                          </div>
                        </div>
                      </template>

                      <template v-else>
                        <p v-if="auditEventBody(item)" class="mb-2">{{ auditEventBody(item) }}</p>
                        <p v-if="item.summary_text" class="mb-2">
                          <template v-for="(line, lineIndex) in textLines(item.summary_text)" :key="`summary-${lineIndex}`">
                            {{ line }}<br v-if="lineIndex < textLines(item.summary_text).length - 1">
                          </template>
                        </p>
                        <p v-if="item.audit_text" class="mb-2">
                          <template v-for="(line, lineIndex) in textLines(item.audit_text)" :key="`audit-${lineIndex}`">
                            {{ line }}<br v-if="lineIndex < textLines(item.audit_text).length - 1">
                          </template>
                        </p>
                      </template>

                      <div v-if="item.round_rows && item.round_rows.length > 0" class="table-responsive">
                        <table class="table table-sm table-striped mb-2">
                          <thead>
                            <tr>
                              <th>Candidate</th>
                              <th class="text-end">Retained total</th>
                              <th class="text-end">Retention factor</th>
                              <th>Status</th>
                            </tr>
                          </thead>
                          <tbody>
                            <tr v-for="row in item.round_rows" :key="row.candidate_id">
                              <td>
                                <a v-if="row.candidate_username" :href="userProfileUrl(row.candidate_username)">{{ row.candidate_username }}</a>
                                <span v-else>{{ row.candidate_id }}</span>
                              </td>
                              <td class="text-end">{{ formatCount(row.retained_total) }}</td>
                              <td class="text-end">{{ formatCount(row.retention_factor) }}</td>
                              <td>
                                <span v-if="row.is_elected" class="badge text-bg-success">elected</span>
                                <span v-else-if="row.is_eliminated" class="badge text-bg-danger">eliminated</span>
                                <span v-else class="badge text-bg-secondary">continuing</span>
                              </td>
                            </tr>
                          </tbody>
                        </table>
                      </div>
                      <div v-if="item.event_type === 'tally_round' && item.audit_text" class="mb-0">
                        <template v-for="(line, lineIndex) in textLines(item.audit_text)" :key="`audit-${lineIndex}`">
                          {{ line }}<br v-if="lineIndex < textLines(item.audit_text).length - 1">
                        </template>
                      </div>
                      <ul v-if="item.event_type !== 'tally_completed' && item.elected_users && item.elected_users.length > 0" class="ps-3">
                        <li v-for="winner in item.elected_users" :key="winner.username">
                          {{ winner.full_name }} (<a :href="userProfileUrl(winner.username)">{{ winner.username }}</a>)
                        </li>
                      </ul>
                      <p v-if="item.rekor" class="mb-0 mt-2 text-muted" data-rekor-status>
                        <template v-if="item.rekor.is_recorded">
                          Recorded in Rekor<template v-if="item.rekor.integrated_time"> on {{ formatUtcDate(item.rekor.integrated_time) }}</template><template v-if="item.rekor.log_index !== null && item.rekor.log_index !== undefined">, entry
                            <a v-if="rekorEntryUrl(item.rekor)" :href="rekorEntryUrl(item.rekor)" target="_blank" rel="noopener noreferrer">{{ item.rekor.log_index }}</a>
                            <template v-else>{{ item.rekor.log_index }}</template></template>.
                        </template>
                        <template v-else>Not yet recorded in Rekor.</template>
                      </p>
                    </div>
                  </div>
                  </div>
                </template>
              </template>
              <p v-else class="text-muted mb-0">No audit events recorded.</p>

              <div>
                <i class="timeline-icon fas fa-clock text-bg-secondary"></i>
              </div>
            </div>

            <div class="d-flex flex-wrap align-items-center justify-content-between mt-3">
              <a class="btn btn-link px-0" href="#timeline-top" title="Jump to the top of the timeline" @click.prevent="jumpToAnchor('timeline-top')">Back to top</a>

              <div v-if="hasNewer || hasOlder" class="btn-group btn-group-sm" role="group" aria-label="Timeline navigation">
                <a v-if="hasNewer" class="btn btn-outline-secondary" :href="routeUrl({ page: currentPage - 1 })" title="Show newer timeline events" @click.prevent="onPageChange(currentPage - 1)">Newer</a>
                <a v-if="hasOlder" class="btn btn-outline-secondary" :href="routeUrl({ page: currentPage + 1 })" title="Load older timeline events" @click.prevent="onPageChange(currentPage + 1)">Load older</a>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>