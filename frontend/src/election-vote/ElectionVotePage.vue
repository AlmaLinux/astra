<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import { copyToClipboard } from "../shared/clipboard";
import FormField from "../shared/components/FormField.vue";
import GuardedButton from "../shared/components/GuardedButton.vue";
import { formatUtcDateTime } from "../shared/dateFormatting";
import { errorMessage, getJson, postJson } from "../shared/http";
import { plural } from "../shared/plural";
import { electionAlgorithmUrl } from "../shared/urlTemplates";
import { userLabel } from "../shared/userLabel";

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
const credentialPublicId = ref("");
const ranking = ref<ElectionVoteCandidate[]>([]);
const rankingUsernameFallback = ref("");
const resultMessage = ref("");
const resultIsError = ref(false);
const isSubmitting = ref(false);
const ballotHash = ref("");
const nonce = ref("");
const previousChainHash = ref("");
const chainHash = ref("");
const showVoteBreakdown = ref(false);
const receiptInput = ref<HTMLInputElement | null>(null);

const availableCandidates = computed(() =>
  candidates.value.filter((candidate) => !ranking.value.some((rankedCandidate) => rankedCandidate.id === candidate.id)),
);
const hasReceipt = computed(() => ballotHash.value !== "");
const deadlinePassed = computed(() => election.value !== null && new Date(election.value.end_datetime) < new Date());
const hasRankingInput = computed(() => ranking.value.length > 0 || rankingUsernameFallback.value.trim() !== "");

// Why the ballot can't be submitted yet, or "" when it can.
const blockedReason = computed(() => {
  if (!hasRankingInput.value) {
    return "Add a candidate to your ranking first.";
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

function addCandidate(candidate: ElectionVoteCandidate): void {
  if (ranking.value.some((rankedCandidate) => rankedCandidate.id === candidate.id)) {
    return;
  }
  ranking.value = [...ranking.value, candidate];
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
}

function removeCandidate(candidateId: number): void {
  ranking.value = ranking.value.filter((candidate) => candidate.id !== candidateId);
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
  } catch (error) {
    // The API explains refusals (code of conduct, election closed); show that reason.
    loadError.value = errorMessage(error, "Unable to load the ballot right now.");
  } finally {
    isLoading.value = false;
  }
}

async function submitVote(): Promise<void> {
  if (election.value === null || blockedReason.value) {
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
    <div class="row">
      <div class="col-lg-7">
        <div class="card card-primary">
          <div class="card-header">
            <h3 class="card-title">Ballot</h3>
          </div>
          <div class="card-body">
            <div v-if="isLoading" class="text-muted">Loading ballot...</div>
            <div v-else-if="loadError" class="alert alert-danger mb-3">{{ loadError }}</div>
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

              <form id="election-vote-form" method="post" :action="props.bootstrap.submitApiUrl" :data-verify-url="props.bootstrap.verifyUrl" @submit.prevent="submitVote">
              <FormField label="Voting credential" input-id="election-credential" required help-text="Paste the credential you received. Keep it private.">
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
                <small class="form-text text-muted mb-3">
                  Submitting again replaces your previous ballot. Only your latest ballot submitted before voting closes is counted.
                </small>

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

              <div class="mb-3">
                <span id="election-ranking-label" class="form-label d-block">Ranking</span>
                <div id="election-ranking-list" class="mb-2" role="group" aria-labelledby="election-ranking-label">
                  <div
                    v-for="(candidate, index) in ranking"
                    :key="candidate.id"
                    class="d-flex align-items-center justify-content-between border rounded px-2 py-1 mb-2"
                  >
                    <div class="d-flex align-items-center text-truncate pe-2">
                      <span class="badge text-bg-secondary me-2">{{ index + 1 }}</span>
                      <span class="text-truncate">{{ userLabel(candidate.username, candidate.full_name) }}</span>
                    </div>
                    <div>
                      <button type="button" class="btn btn-sm btn-outline-secondary me-1" @click="moveCandidate(index, -1)">↑</button>
                      <button type="button" class="btn btn-sm btn-outline-secondary me-1" @click="moveCandidate(index, 1)">↓</button>
                      <button type="button" class="btn btn-sm btn-outline-danger" @click="removeCandidate(candidate.id)">Remove</button>
                    </div>
                  </div>
                </div>
                <input id="election-ranking-input" type="hidden" name="ranking" :value="ranking.map((candidate) => candidate.id).join(',')" />
                <div id="election-ranking-hint" class="text-muted small" :class="{ 'd-none': hasRankingInput }">Add a candidate to your ranking from the "Candidates" box.</div>
                <div id="election-ranking-order" class="text-muted small" :class="{ 'd-none': !hasRankingInput }">Use the buttons on the right to order your ranking.</div>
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

              <GuardedButton
                id="election-submit-button"
                type="submit"
                class="btn btn-primary w-100"
                wrapper-class="d-block mt-2"
                :blocked-reason="blockedReason"
                :busy="isSubmitting || !election.can_submit_vote"
                title="Submit your ballot"
              >
                {{ submitLabel }}
              </GuardedButton>

              <div class="mt-3">
                <details>
                  <summary class="text-muted">No-JS fallback</summary>
                  <p class="text-muted mb-2">If you can't use the ranking UI, enter usernames as comma-separated values (first choice first).</p>
                  <input v-model="rankingUsernameFallback" class="form-control" type="text" name="ranking_usernames" placeholder="e.g. alice,bob,charlie" />
                </details>
              </div>
              </form>
            </template>
          </div>
        </div>
      </div>

      <div class="col-lg-5">
        <div class="card card-primary">
          <div class="card-header">
            <h3 class="card-title">Candidates</h3>
          </div>
          <div class="card-body">
            <div v-if="isLoading" class="text-muted">Loading candidates...</div>
            <template v-else-if="election !== null">
              <div v-for="candidate in candidates" :key="candidate.id" class="d-flex align-items-center justify-content-between mb-2">
                <div class="text-truncate pe-2">
                  <div class="fw-bold">{{ userLabel(candidate.username, candidate.full_name) }}</div>
                </div>
                <button
                  type="button"
                  class="btn btn-sm btn-outline-primary"
                  data-action="election-add"
                  :data-candidate-id="candidate.id"
                  :data-candidate-label="userLabel(candidate.username, candidate.full_name)"
                  title="Add this candidate to your ranking"
                  :disabled="!availableCandidates.some((availableCandidate) => availableCandidate.id === candidate.id)"
                  @click="addCandidate(candidate)"
                >
                  Add to ranking
                </button>
              </div>
            </template>
          </div>
        </div>
      </div>

      <div class="row">
        <div class="col-12 col-md-6">
          <div class="card card-outline card-info">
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
          <div class="card card-outline card-info">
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
                Votes are counted using <strong>Meek STV (High-Precision Variant), version {{ election.algorithm_version }}</strong>.
                Vote shares are calculated to 80 significant digits, and totals within a millionth of a vote of each other are treated as tied and settled by published tie-break rules, so rounding never decides a result. The same ballots always give the same result.
                Once the election is concluded, the ballots (without names) and every step of the count are published so that anyone can check them.
                See <a :href="electionAlgorithmUrl(election.algorithm_version)">how the count works and how to check it</a>.
              </p>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>