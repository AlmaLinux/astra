<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, useTemplateRef } from "vue";

import { copyToClipboard } from "../shared/clipboard";
import FormField from "../shared/components/FormField.vue";
import { formatUtcDateTime } from "../shared/dateFormatting";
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
const ballotHash = ref("");
const nonce = ref("");
const previousChainHash = ref("");
const chainHash = ref("");
const showVoteBreakdown = ref(false);
const receiptInput = ref<HTMLInputElement | null>(null);
const form = useTemplateRef<HTMLFormElement>("form");

const availableCandidates = computed(() =>
  candidates.value.filter((candidate) => !ranking.value.some((rankedCandidate) => rankedCandidate.id === candidate.id)),
);
const hasReceipt = computed(() => ballotHash.value !== "");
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
  if (hasReceipt.value) {
    return "Submit replacement ballot";
  }
  return "Submit vote";
});
const verifyReceiptHref = computed(() => {
  if (ballotHash.value === "") {
    return props.bootstrap.verifyUrl;
  }
  // A fragment, so the receipt never reaches the server's access logs or error reports.
  return `${props.bootstrap.verifyUrl}#receipt=${encodeURIComponent(ballotHash.value)}`;
});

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

function clearReceipt(): void {
  ballotHash.value = "";
  nonce.value = "";
  previousChainHash.value = "";
  chainHash.value = "";
}

function setReceipt(payload: VoteSubmitSuccess): void {
  ballotHash.value = payload.ballot_hash;
  nonce.value = payload.nonce;
  previousChainHash.value = payload.previous_chain_hash;
  chainHash.value = payload.chain_hash;
}

function toggleStatement(candidateId: number): void {
  if (!openStatements.delete(candidateId)) {
    openStatements.add(candidateId);
  }
}

type CandidateAction ="add" | "up" | "down" | "remove";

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
  if (ballotHash.value === "") {
    return;
  }

  if (await copyToClipboard(ballotHash.value)) {
    setResult("Ballot receipt code copied to clipboard.", false);
    return;
  }
  // Leave the receipt selected so the voter can copy it by hand.
  receiptInput.value?.focus();
  receiptInput.value?.select();
  setResult("Copy failed. Please copy the ballot receipt code manually.", true);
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

  const result = await postJson<VoteSubmitSuccess>(
    props.bootstrap.submitApiUrl,
    {
      credential_public_id: credentialPublicId.value.trim(),
      ranking: ranking.value.map((candidate) => candidate.id),
      ranking_usernames: rankingUsernameFallback.value.trim(),
    },
    "Vote submission failed.",
  );
  isSubmitting.value = false;
  if (!result.ok || result.data === null) {
    setResult(result.error, true);
    clearReceipt();
    return;
  }

  setReceipt(result.data);
  if (result.data.email_queued) {
    setResult("Your vote was recorded. A ballot receipt email was sent to your email address.", false);
  } else {
    setResult("Your vote was recorded. (A ballot receipt email could not be sent.)", false);
  }
}

onMounted(async () => {
  prefillCredentialFromHash();
  await load();
});
</script>

<template>
  <div data-election-vote-vue-root>
    <div v-if="isLoading" class="text-muted mb-3">Loading ballot...</div>
    <div v-else-if="loadError" class="alert alert-danger">{{ loadError }}</div>
    <template v-else-if="election !== null">
      <div class="text-muted small mb-3">
        Voting window: {{ formatUtcDateTime(election.start_datetime) }} → {{ formatUtcDateTime(election.end_datetime) }}
        <br />
        Note: Election administrators may extend the end date if quorum is not reached.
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
                        data-action="election-up"
                        :data-candidate-id="candidate.id"
                        :aria-label="`Move ${userLabel(candidate.username, candidate.full_name)} up`"
                        @click="moveCandidate(index, -1)"
                      >↑</button>
                      <button
                        type="button"
                        class="btn btn-sm btn-outline-secondary"
                        data-action="election-down"
                        :data-candidate-id="candidate.id"
                        :aria-label="`Move ${userLabel(candidate.username, candidate.full_name)} down`"
                        @click="moveCandidate(index, 1)"
                      >↓</button>
                    </template>
                    <button
                      type="button"
                      class="btn btn-sm btn-outline-secondary"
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
              <FormField label="Voting credential" input-id="election-credential" required :help-text="credentialHelp">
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
              <div class="mb-3">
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

              <div id="election-vote-result" :class="['alert', resultMessage === '' ? 'd-none' : '', resultIsError ? 'alert-danger' : 'alert-success']" role="alert">
                {{ resultMessage }}
              </div>

              <div id="election-receipt-box" :class="hasReceipt ? '' : 'd-none'">
                <FormField class="mb-0" label="Ballot receipt code" input-id="election-receipt">
                  <div class="input-group">
                    <input id="election-receipt" ref="receiptInput" class="form-control" :value="ballotHash" type="text" readonly />
                    <button id="election-receipt-copy" type="button" class="btn btn-outline-secondary" title="Copy ballot receipt code to clipboard" @click="copyReceipt">Copy</button>
                  </div>
                </FormField>
                <div class="mt-2">
                  <a id="election-receipt-verify" :href="verifyReceiptHref" target="_blank" rel="noopener noreferrer">Verify this ballot receipt code</a>
                </div>
                <FormField class="mt-2 mb-0" label="Submission nonce" input-id="election-nonce">
                  <input id="election-nonce" class="form-control" :value="nonce" type="text" readonly />
                </FormField>
                <FormField class="mt-2 mb-0" label="Previous ledger hash" input-id="election-previous-chain-hash">
                  <input
                    id="election-previous-chain-hash"
                    class="form-control"
                    :value="previousChainHash"
                    type="text"
                    readonly
                  />
                </FormField>
                <FormField
                  class="mt-2 mb-3"
                  label="Current ledger hash"
                  input-id="election-chain-hash"
                  help-text="Keep these values, your voting credential and the ranking you submitted. With them you can later check on your own computer that your ballot was stored and counted exactly as you cast it. Do not share them: together they show how you voted."
                >
                  <input id="election-chain-hash" class="form-control" :value="chainHash" type="text" readonly />
                </FormField>
              </div>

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

              <p class="text-muted small mt-3 mb-2">You can vote again until voting closes. Only your latest ballot counts.</p>

              <details>
                <!-- The colour links have in both themes; .link-primary stays dark blue on the dark page. -->
                <summary class="small" style="color: var(--bs-link-color)">Type the ranking instead</summary>
                <p class="text-muted mt-2 mb-2">If you can't use the ranking UI, enter usernames as comma-separated values (first choice first).</p>
                <input v-model="rankingUsernameFallback" class="form-control" type="text" name="ranking_usernames" placeholder="e.g. alice,bob,charlie" />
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