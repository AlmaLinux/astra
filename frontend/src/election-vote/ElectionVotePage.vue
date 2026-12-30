<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, useTemplateRef } from "vue";

import { copyToClipboard } from "../shared/clipboard";
import FormField from "../shared/components/FormField.vue";
import { formatUtcDateTime, localWindowNotes } from "../shared/dateFormatting";
import { errorMessage, getJson, postJson } from "../shared/http";
import { plural } from "../shared/plural";
import { electionAlgorithmUrl } from "../shared/urlTemplates";
import { userLabel } from "../shared/userLabel";

import CandidateRow from "./CandidateRow.vue";
import {
  type ElectionVoteBootstrap,
  type ElectionVoteCandidate,
  type ElectionVotePayload,
  type VoteBreakdownRow,
  type VoteSubmitSuccess,
} from "./types";

const props = defineProps<{
  bootstrap: ElectionVoteBootstrap;
}>();

const isLoading = ref(true);
const loadError = ref("");
const election = ref<ElectionVotePayload["election"] | null>(null);
const candidates = ref<ElectionVoteCandidate[]>([]);
const voteWeightBreakdown = ref<VoteBreakdownRow[]>([]);
const credentialSentTo = ref<string | null>(null);
const credentialPublicId = ref("");
const ranking = ref<ElectionVoteCandidate[]>([]);
const rankingUsernameFallback = ref("");
// Kept here, so a statement stays open when its candidate moves into or out of the ranking.
const openStatements = reactive(new Set<number>());
const resultMessage = ref("");
const resultIsError = ref(false);
const isSubmitting = ref(false);
// What the server answered, with the ranking that was sent. Held in memory only: a ranking must not
// reach the address, the browser's storage or any request but the vote.
const receipt = ref<(VoteSubmitSuccess & { ranking: string[] }) | null>(null);
const hasVoted = ref(false);
const showVoteBreakdown = ref(false);
const receiptInput = ref<HTMLTextAreaElement | null>(null);
const receiptStatus = useTemplateRef<HTMLElement>("receiptStatus");
const receiptDetails = useTemplateRef<HTMLDetailsElement>("receiptDetails");
const form = useTemplateRef<HTMLFormElement>("form");
// Rises when the page is left, so that an answer arriving afterwards is not shown.
let visit = 0;

const availableCandidates = computed(() =>
  candidates.value.filter((candidate) => !ranking.value.some((rankedCandidate) => rankedCandidate.id === candidate.id)),
);
const receiptCodes = computed(() =>
  receipt.value === null
    ? []
    : [
        { label: "Submission nonce", value: receipt.value.nonce },
        { label: "Previous ledger hash", value: receipt.value.previous_chain_hash },
        { label: "Ledger hash", value: receipt.value.chain_hash },
      ],
);
const credentialHelp = computed(() =>
  credentialSentTo.value
    ? `It was emailed to ${credentialSentTo.value}. Keep it private.`
    : "Paste the credential you received. Keep it private.",
);
const deadlinePassed = computed(() => election.value !== null && new Date(election.value.end_datetime) < new Date());
const hasRankingInput = computed(() => ranking.value.length > 0 || rankingUsernameFallback.value.trim() !== "");

// What the voter still has to do, or "" when the ballot is complete.
const missingStep = computed(() => {
  if (!hasRankingInput.value) {
    return "Add at least one candidate to your ranking first.";
  }
  return credentialPublicId.value.trim() ? "" : "Enter your voting credential first.";
});
const submitLabel = computed(() => {
  if (isSubmitting.value) {
    return "Submitting...";
  }
  return hasVoted.value ? "Submit replacement ballot" : "Submit vote";
});
// A fragment, so the receipt never reaches the server's access logs or error reports.
const verifyReceiptHref = computed(
  () => `${props.bootstrap.verifyUrl}#receipt=${encodeURIComponent(receipt.value?.ballot_hash ?? "")}`,
);

function prefillCredentialFromHash(): void {
  const hash = window.location.hash.trim();
  if (hash === "" || hash === "#") {
    return;
  }

  const params = new URLSearchParams(hash.slice(1));
  const credential = params.get("credential")?.trim() ?? "";
  if (credential === "") {
    return;
  }

  credentialPublicId.value = credential;

  try {
    window.history.replaceState(null, document.title, window.location.pathname + window.location.search);
  } catch {
    // Leave the fragment intact if history replacement is unavailable.
  }
}

function setResult(message: string, isError: boolean): void {
  resultMessage.value = message;
  resultIsError.value = isError;
}

/** Who the ballot about to be sent ranks, read as the server reads it: the list, else what was typed. */
function rankedNames(): string[] {
  const typed = rankingUsernameFallback.value
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
  const byId = typed.every((part) => /^\d+$/.test(part));
  const chosen = ranking.value.length
    ? ranking.value
    : typed.map((part) =>
        candidates.value.find((candidate) =>
          byId ? candidate.id === Number(part) : candidate.username.toLowerCase() === part.toLowerCase(),
        ),
      );
  return chosen.map((candidate, index) => (candidate ? userLabel(candidate.username, candidate.full_name) : typed[index]));
}

// The browser can bring a left page back with Back, after its voter signed out.
function forgetBallot(): void {
  visit += 1;
  ranking.value = [];
  rankingUsernameFallback.value = "";
  credentialPublicId.value = "";
  receipt.value = null;
  hasVoted.value = false;
  isSubmitting.value = false;
  setResult("", false);
}

function toggleStatement(candidateId: number): void {
  if (!openStatements.delete(candidateId)) {
    openStatements.add(candidateId);
  }
}

type CandidateAction = "add" | "up" | "down" | "remove";

/** Once the list has re-rendered, which drops the focus of a button that moved or went. */
async function focusCandidate(candidateId: number, action: CandidateAction): Promise<void> {
  await nextTick();
  form.value?.querySelector<HTMLElement>(`[data-action="election-${action}"][data-candidate-id="${candidateId}"]`)?.focus();
}

function addCandidate(candidate: ElectionVoteCandidate): void {
  if (ranking.value.some((rankedCandidate) => rankedCandidate.id === candidate.id)) {
    return;
  }
  ranking.value = [...ranking.value, candidate];
  // Added last, so "up" is its move; a lone candidate has only "remove".
  void focusCandidate(candidate.id, ranking.value.length > 1 ? "up" : "remove");
}

function moveCandidate(index: number, direction: -1 | 1): void {
  const nextIndex = index + direction;
  if (nextIndex < 0 || nextIndex >= ranking.value.length) {
    return;
  }

  const nextRanking = [...ranking.value];
  const [candidate] = nextRanking.splice(index, 1);
  nextRanking.splice(nextIndex, 0, candidate);
  ranking.value = nextRanking;
  void focusCandidate(candidate.id, direction === -1 ? "up" : "down");
}

function removeCandidate(candidateId: number): void {
  const index = ranking.value.findIndex((candidate) => candidate.id === candidateId);
  ranking.value = ranking.value.filter((candidate) => candidate.id !== candidateId);
  const neighbour = ranking.value[index] ?? ranking.value[index - 1];
  if (neighbour) {
    void focusCandidate(neighbour.id, "remove");
  } else {
    void focusCandidate(candidateId, "add");
  }
}

async function copyReceipt(): Promise<void> {
  if (receipt.value === null) {
    return;
  }

  if (await copyToClipboard(receipt.value.ballot_hash)) {
    setResult("Ballot receipt code copied to clipboard.", false);
    return;
  }
  // Leave the receipt selected so the voter can copy it by hand.
  receiptInput.value?.focus();
  receiptInput.value?.select();
  setResult("Copy failed. Please copy the ballot receipt code manually.", true);
}

async function copyRankingAndCodes(): Promise<void> {
  if (election.value === null || receipt.value === null) {
    return;
  }

  const text = [
    election.value.name,
    "",
    "Your ranking",
    ...receipt.value.ranking.map((name, index) => `${index + 1}. ${name}`),
    "",
    `Ballot receipt code: ${receipt.value.ballot_hash}`,
    ...receiptCodes.value.map((code) => `${code.label}: ${code.value}`),
  ].join("\n");
  if (await copyToClipboard(text)) {
    setResult("Ranking and codes copied to clipboard.", false);
    return;
  }
  if (receiptDetails.value) {
    receiptDetails.value.open = true;
  }
  setResult("Copy failed. Please copy the values manually.", true);
}

function changeVote(): void {
  receipt.value = null;
  setResult("", false);
}

async function load(): Promise<void> {
  isLoading.value = true;
  loadError.value = "";

  try {
    const payload = await getJson<ElectionVotePayload>(props.bootstrap.apiUrl);
    election.value = payload.election;
    candidates.value = payload.candidates;
    voteWeightBreakdown.value = payload.vote_weight_breakdown;
    credentialSentTo.value = payload.credential_sent_to;
  } catch (error) {
    // The API explains refusals (code of conduct, election closed); show that reason.
    loadError.value = errorMessage(error, "Unable to load the ballot right now.");
  } finally {
    isLoading.value = false;
  }
}

async function submitVote(): Promise<void> {
  if (election.value === null || missingStep.value) {
    return;
  }

  isSubmitting.value = true;
  setResult("", false);
  // Taken now: the list can still be rearranged while the ballot is on its way.
  const sent = rankedNames();
  const sentFrom = visit;

  const result = await postJson<VoteSubmitSuccess>(
    props.bootstrap.submitApiUrl,
    {
      credential_public_id: credentialPublicId.value.trim(),
      ranking: ranking.value.map((candidate) => candidate.id),
      ranking_usernames: rankingUsernameFallback.value.trim(),
    },
    "Vote submission failed.",
  );
  if (sentFrom !== visit) {
    return;
  }
  isSubmitting.value = false;
  if (!result.ok || result.data === null) {
    setResult(result.error, true);
    receipt.value = null;
    return;
  }

  receipt.value = { ...result.data, ranking: sent };
  hasVoted.value = true;
  // The button that was pressed is gone.
  await nextTick();
  receiptStatus.value?.focus();
}

onMounted(async () => {
  window.addEventListener("pagehide", forgetBallot);
  prefillCredentialFromHash();
  await load();
});
onUnmounted(() => window.removeEventListener("pagehide", forgetBallot));
</script>

<template>
  <div data-election-vote-vue-root>
    <div v-if="isLoading" class="text-muted mb-3">Loading ballot...</div>
    <div v-else-if="loadError" class="alert alert-danger">{{ loadError }}</div>
    <template v-else-if="election !== null">
      <div class="text-muted small mb-3">
        <div>Voting window: {{ formatUtcDateTime(election.start_datetime) }} → {{ formatUtcDateTime(election.end_datetime) }}</div>
        <div v-for="note in localWindowNotes(election.start_datetime, election.end_datetime)" :key="note">{{ note }}</div>
        <div>Note: Election administrators may extend the end date if quorum is not reached.</div>
      </div>
      <!-- The API serves open elections only, and a manager closes them: the end date alone does not. -->
      <div v-if="deadlinePassed" class="alert alert-warning" role="status" data-election-deadline-passed>
        Voting was scheduled to end at {{ formatUtcDateTime(election.end_datetime) }} and is still open.
        Ballots are accepted until an election administrator concludes the election.
      </div>

      <form id="election-vote-form" ref="form" class="row" @submit.prevent="submitVote">
        <div class="col-lg-6">
          <div class="card">
            <div class="card-header">
              <h3 id="election-ranking-label" class="card-title">1. Rank the candidates</h3>
            </div>
            <div class="card-body p-0">
              <div id="election-ranking-list" class="list-group list-group-flush" role="group" aria-labelledby="election-ranking-label">
                <CandidateRow
                  v-for="(candidate, index) in ranking"
                  :key="candidate.id"
                  :candidate="candidate"
                  :number="index + 1"
                  :open="openStatements.has(candidate.id)"
                  @toggle="toggleStatement(candidate.id)"
                >
                  <template v-if="ranking.length > 1">
                    <button
                      type="button"
                      class="btn btn-sm btn-outline-secondary"
                      :disabled="receipt !== null"
                      data-action="election-up"
                      :data-candidate-id="candidate.id"
                      :aria-label="`Move ${userLabel(candidate.username, candidate.full_name)} up`"
                      @click="moveCandidate(index, -1)"
                    >↑</button>
                    <button
                      type="button"
                      class="btn btn-sm btn-outline-secondary"
                      :disabled="receipt !== null"
                      data-action="election-down"
                      :data-candidate-id="candidate.id"
                      :aria-label="`Move ${userLabel(candidate.username, candidate.full_name)} down`"
                      @click="moveCandidate(index, 1)"
                    >↓</button>
                  </template>
                  <button
                    type="button"
                    class="btn btn-sm btn-outline-secondary"
                    :disabled="receipt !== null"
                    data-action="election-remove"
                    :data-candidate-id="candidate.id"
                    :aria-label="`Remove ${userLabel(candidate.username, candidate.full_name)}`"
                    @click="removeCandidate(candidate.id)"
                  >Remove</button>
                </CandidateRow>
              </div>
              <div class="list-group list-group-flush" :class="{ 'border-top': ranking.length > 0 && availableCandidates.length > 0 }">
                <CandidateRow
                  v-for="candidate in availableCandidates"
                  :key="candidate.id"
                  :candidate="candidate"
                  :open="openStatements.has(candidate.id)"
                  @toggle="toggleStatement(candidate.id)"
                >
                  <button
                    type="button"
                    class="btn btn-sm btn-outline-primary"
                    :disabled="receipt !== null"
                    data-action="election-add"
                    :data-candidate-id="candidate.id"
                    :data-candidate-label="userLabel(candidate.username, candidate.full_name)"
                    :aria-label="`Add ${userLabel(candidate.username, candidate.full_name)} to ranking`"
                    @click="addCandidate(candidate)"
                  >
                    Add to ranking
                  </button>
                </CandidateRow>
              </div>
              <input id="election-ranking-input" type="hidden" name="ranking" :value="ranking.map((candidate) => candidate.id).join(',')" />
            </div>
          </div>
        </div>

        <div class="col-lg-6">
          <div class="card">
            <div class="card-header">
              <h3 class="card-title">2. Submit</h3>
            </div>
            <div class="card-body">
              <FormField v-if="receipt === null" label="Voting credential" input-id="election-credential" required :help-text="credentialHelp">
                <input
                  id="election-credential"
                  v-model="credentialPublicId"
                  class="form-control"
                  type="text"
                  name="credential_public_id"
                  autocomplete="off"
                  required
                />
              </FormField>
              <div v-if="receipt === null" class="mb-3">
                <template v-if="election.voter_votes !== null">
                  <p v-if="election.voter_votes > 0" class="form-text mb-0">
                    You have <strong>{{ election.voter_votes }}</strong> {{ plural(election.voter_votes ?? 0, "vote") }} for this election.
                    <span v-if="election.voter_votes > 1 && voteWeightBreakdown.length > 0" class="position-relative d-inline-block">
                      <button
                        id="vote-breakdown-tooltip"
                        type="button"
                        class="btn btn-link p-0 align-baseline border-0"
                        style="font-size: inherit; vertical-align: baseline;"
                        data-bs-placement="right"
                        aria-label="How your vote count is computed"
                        aria-describedby="vote-breakdown-tooltip-content"
                        :aria-expanded="showVoteBreakdown"
                        @click="showVoteBreakdown = !showVoteBreakdown"
                        @mouseenter="showVoteBreakdown = true"
                        @mouseleave="showVoteBreakdown = false"
                        @focus="showVoteBreakdown = true"
                        @blur="showVoteBreakdown = false"
                      >
                        <i class="fas fa-info-circle text-muted" aria-hidden="true"></i>
                      </button>
                      <div
                        id="vote-breakdown-tooltip-content"
                        class="tooltip vote-breakdown-tooltip bs-tooltip-end"
                        :class="{ show: showVoteBreakdown }"
                        role="tooltip"
                        :style="{ position: 'absolute', left: '1.25rem', top: '-0.65rem', zIndex: 1070, minWidth: '18rem', pointerEvents: 'none' }"
                      >
                        <div class="tooltip-arrow"></div>
                        <div class="tooltip-inner text-start">
                          <div class="vote-breakdown-lines">
                            <div v-for="(row, index) in voteWeightBreakdown" :key="`${row.membership_type_name}-${row.org_name ?? 'none'}-${row.votes}`" class="vote-breakdown-line">
                              <span class="vote-breakdown-votes">{{ index === 0 ? "" : "+ " }}{{ row.votes }}</span>
                              <span class="vote-breakdown-sep">:</span>
                              <span class="vote-breakdown-text">{{ row.org_name ? "Representative of " : "" }}{{ row.membership_type_name }} member{{ row.org_name ? ` (${row.org_name})` : "" }}</span>
                            </div>

                            <div class="border-top my-1"></div>

                            <div class="vote-breakdown-total">
                              <span class="vote-breakdown-votes">{{ election.voter_votes }}</span>
                              <span class="vote-breakdown-sep">:</span>
                              <span class="vote-breakdown-text">Total {{ plural(election.voter_votes ?? 0, "Vote") }}</span>
                            </div>
                          </div>
                        </div>
                      </div>
                    </span>
                  </p>
                  <small v-if="election.voter_votes > 1" class="text-muted">
                    These votes are applied as extra weight to your single ranked ballot.
                  </small>
                  <p v-if="election.voter_votes === 0" class="form-text">You do not appear to be eligible for this election.</p>
                </template>
              </div>

              <div v-if="receipt !== null" id="election-receipt-box">
                <div ref="receiptStatus" class="alert alert-success" role="status" tabindex="-1">
                  <strong>Your vote was recorded.</strong>
                  {{ receipt.receipt_sent_to ? `We emailed a receipt to ${receipt.receipt_sent_to}.` : "(A ballot receipt email could not be sent.)" }}
                </div>
                <p class="fw-bold mb-1">Your ranking</p>
                <ol class="ps-3" data-cast-ranking>
                  <li v-for="name in receipt.ranking" :key="name">{{ name }}</li>
                </ol>
                <FormField label="Ballot receipt code" input-id="election-receipt">
                  <div class="input-group">
                    <!-- Wraps, so that all of the code is on view. Three rows where the browser can't size it to its text. -->
                    <textarea id="election-receipt" ref="receiptInput" class="form-control font-monospace" :value="receipt.ballot_hash" rows="3" style="field-sizing: content; resize: none;" readonly></textarea>
                    <button id="election-receipt-copy" type="button" class="btn btn-outline-secondary" title="Copy ballot receipt code to clipboard" @click="copyReceipt">Copy</button>
                  </div>
                  <template #help>
                    With it you can <a id="election-receipt-verify" :href="verifyReceiptHref" target="_blank" rel="noopener noreferrer">check that your ballot is recorded</a>.
                  </template>
                </FormField>
                <p class="small">Keep a copy: this page shows it only once.</p>
                <details id="election-receipt-details" ref="receiptDetails" class="mb-3">
                  <summary style="color: var(--bs-link-color)">For checking the count yourself</summary>
                  <dl class="small mt-2 mb-2">
                    <template v-for="code in receiptCodes" :key="code.label">
                      <dt>{{ code.label }}</dt>
                      <dd class="font-monospace text-break">{{ code.value }}</dd>
                    </template>
                  </dl>
                  <p class="small text-muted mb-0">
                    Keep these values, your voting credential and the ranking you submitted. With them you can later check on your own computer that your ballot was stored and counted exactly as you cast it. Do not share them: together they show how you voted.
                  </p>
                </details>
              </div>

              <div id="election-vote-result" :class="['alert', resultMessage === '' ? 'd-none' : '', resultIsError ? 'alert-danger' : 'alert-success']" role="alert">
                {{ resultMessage }}
              </div>

              <div v-if="receipt !== null" class="d-flex flex-wrap gap-2">
                <button id="election-receipt-copy-all" type="button" class="btn btn-sm btn-outline-secondary" @click="copyRankingAndCodes">Copy ranking and all codes</button>
                <button id="election-change-vote" type="button" class="btn btn-sm btn-outline-primary" @click="changeVote">Change your vote</button>
              </div>
              <template v-else>
                <!-- Always here, so that screen readers announce what appears in it. -->
                <p id="election-missing-step" class="fw-bold mb-2" role="status">
                  <template v-if="missingStep">
                    <i class="fas fa-exclamation-triangle me-2" aria-hidden="true"></i>{{ missingStep }}
                  </template>
                </p>
                <button
                  id="election-submit-button"
                  type="submit"
                  class="btn btn-primary w-100"
                  :disabled="Boolean(missingStep) || isSubmitting || !election.can_submit_vote"
                  aria-describedby="election-missing-step"
                >
                  {{ submitLabel }}
                </button>
              </template>

              <p class="text-muted small mt-3 mb-2">You can vote again until voting closes. Only your latest ballot counts.</p>

              <details v-if="receipt === null">
                <!-- The colour links have in both themes; .link-primary stays dark blue on the dark page. -->
                <summary class="small" style="color: var(--bs-link-color)">Type the ranking instead</summary>
                <p class="text-muted mt-2 mb-2">If you can't use the ranking UI, enter usernames as comma-separated values (first choice first).</p>
                <input v-model="rankingUsernameFallback" class="form-control" type="text" name="ranking_usernames" autocomplete="off" placeholder="e.g. alice,bob,charlie" />
              </details>
            </div>
          </div>
        </div>
      </form>
    </template>

    <div class="row">
      <div class="col-12 col-md-6">
        <div class="card">
          <div class="card-header">
            <h3 class="card-title">How ranking works</h3>
          </div>
          <div class="card-body">
            <p class="mb-2">Rank candidates in order of preference.</p>
            <ul>
              <li>Your 1st choice counts first.</li>
              <li>If your top choice is elected with enough support, or is eliminated, your vote can transfer to your next ranked choice.</li>
              <li>If you stop ranking, your vote will no longer transfer.</li>
              <li>All rankings are treated equally: ranking additional candidates does not disadvantage your higher preferences.</li>
            </ul>
            <p class="mt-2 mb-2">Votes are weighted according to membership or sponsorship level. You submit one ranked ballot, and all rankings follow the same rules.</p>
            <p class="mb-0 text-muted">
              Ballots are published without names, but each one is published together with its weight so anyone can recount the result.
              A ballot with an uncommon weight, such as one carrying a sponsorship level's votes, may therefore be traceable to the sponsor's representative.
            </p>
          </div>
        </div>
      </div>

      <div class="col-12 col-md-6">
        <div class="card">
          <div class="card-header">
            <h3 class="card-title">How winners are chosen</h3>
          </div>
          <div class="card-body">
            <p class="mb-2">
              This election uses a ranked-choice system called
              <strong><a href="https://en.wikipedia.org/wiki/Single_transferable_vote">Single Transferable Vote (STV)</a></strong>,
              designed to select multiple winners fairly.
            </p>
            <ul class="mb-3">
              <li>A candidate is elected once their support passes the quota, a share of the votes that depends on the number of seats.</li>
              <li>If a candidate has more support than needed, the extra portion of votes is shared with voters' next choices.</li>
              <li>If a candidate is eliminated, their votes are transferred to the next ranked candidates.</li>
              <li>This continues until all seats are filled or no candidates remain. A seat can stay empty, for example when an exclusion group limit applies.</li>
            </ul>
            <p v-if="election" class="mb-0">
              Votes are counted using <strong>{{ election.algorithm_name }}, version {{ election.algorithm_version }}</strong>.
              Vote shares are calculated to 9 decimal places exactly as the published PR Foundation reference rule specifies, and ties are settled by a lot drawn when the election started. The same ballots always give the same result.
              Once the election is concluded, the ballots (without names) and every step of the count are published so that anyone can check them.
              See <a :href="electionAlgorithmUrl(election.algorithm_version)">how the count works and how to check it</a>.
            </p>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>