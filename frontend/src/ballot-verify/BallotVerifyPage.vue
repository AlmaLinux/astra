<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import type { BallotVerifyBootstrap, BallotVerifyResponse } from "./types";
import FormField from "../shared/components/FormField.vue";
import { buildVerificationSnippet } from "../shared/electionVerification";
import { useLatestRequest } from "../shared/composables/useLatestRequest";
import { formatUtcDate } from "../shared/dateFormatting";
import { postJson } from "../shared/http";
import { readRouteParams } from "../shared/routeQuery";
import { electionAlgorithmUrl, electionDetailUrl, fillUrlTemplate } from "../shared/urlTemplates";

const props = defineProps<{
  bootstrap: BallotVerifyBootstrap;
}>();

const receipt = ref("");
const result = ref<BallotVerifyResponse | null>(null);
const { isLoading, error, run } = useLatestRequest();

async function load(): Promise<void> {
  const code = receipt.value.trim();
  if (code === "") {
    result.value = null;
    return;
  }
  let failure = "";
  await run(
    async () => {
      // POST: the receipt must not appear in a URL, where logs and error reports would link it to the voter.
      const response = await postJson<BallotVerifyResponse>(
        props.bootstrap.apiUrl,
        { receipt: code },
        "Unable to verify this ballot right now.",
        "POST",
        { "X-CSRFToken": props.bootstrap.csrfToken },
      );
      if (!response.ok || response.data === null) {
        // Keep the response's own message: a rate-limited lookup (429) says why it was refused.
        failure = response.error;
        throw new Error(failure);
      }
      return response.data;
    },
    (payload) => {
      result.value = payload;
    },
    () => failure,
  );
}

// Emailed links carry the receipt in the fragment (`?receipt=` in links sent before that change).
// Take it out of the address bar at once so it does not linger in history or get shared.
onMounted(async () => {
  const fromFragment = new URLSearchParams(window.location.hash.slice(1)).get("receipt");
  const fromQuery = readRouteParams(window.location.href).get("receipt");
  const linked = (fromFragment ?? fromQuery ?? "").trim();
  if (linked === "") {
    return;
  }
  window.history.replaceState(null, document.title, window.location.pathname);
  receipt.value = linked;
  await load();
});

function auditLogHref(electionId: number): string {
  return fillUrlTemplate(props.bootstrap.auditLogUrlTemplate, "__election_id__", electionId);
}

function publicBallotsHref(electionId: number): string {
  return fillUrlTemplate(props.bootstrap.publicBallotsUrlTemplate, "__election_id__", electionId);
}

// The ballots ledger is only published once voting has ended.
// The ballots ledger and the audit log pages exist only once voting has ended (they 404 before).
function hasPublicVerification(electionStatus: string): boolean {
  return electionStatus === "closed" || electionStatus === "tallied";
}

// What matters about a recorded ballot. Until the votes are counted the box is the same for every
// ballot, so it cannot hint that one was replaced.
const answer = computed(() => {
  if (result.value?.election_status !== "tallied") {
    return { tone: "alert-info", headline: "This ballot is recorded. The votes haven't been counted yet.", advice: "" };
  }
  if (result.value.is_superseded) {
    return {
      tone: "alert-warning",
      headline: "This ballot was not counted. A later one replaced it.",
      advice:
        " The same voter voted again before the close, and only the latest ballot counts. Check the code from your newest receipt email.",
    };
  }
  return {
    tone: "alert-success",
    headline: "This ballot was counted.",
    advice:
      " The server reports this ballot as counted in the final tally. This page cannot prove that: to check the stored ranking and weight yourself, run verify-ballot-chain.py with your own ranking.",
  };
});
</script>

<template>
  <div data-ballot-verify-vue-root>
    <div class="row justify-content-center">
      <div class="col-md-10 col-lg-8">
        <div class="card">
          <div class="card-header">
            <h3 class="card-title">Ballot receipt verification</h3>
          </div>

          <div class="card-body">
            <form class="mb-4" novalidate @submit.prevent="load">
              <FormField label="Ballot receipt code" input-id="id_receipt" help-text="The 64 characters from your receipt email.">
                <input
                  id="id_receipt"
                  v-model="receipt"
                  type="text"
                  class="form-control"
                  name="receipt"
                  placeholder="64-character lowercase hex"
                  autocomplete="off"
                  spellcheck="false"
                />
              </FormField>

              <button type="submit" class="btn btn-primary" title="Check this ballot receipt code in the ballot ledger">Verify</button>
            </form>

            <div v-if="isLoading" class="text-muted">Verifying ballot receipt code...</div>
            <div v-else-if="error !== ''" class="alert alert-danger">{{ error }}</div>
            <template v-else-if="result">
              <div v-if="!result.is_valid_receipt" class="alert alert-danger" role="alert">
                <strong>Invalid ballot receipt code.</strong> Please enter a 64-character lowercase hex value.
              </div>
              <div v-else-if="!result.found" class="alert alert-danger" role="alert" data-ballot-answer>
                <strong>No ballot has this receipt code.</strong> <span class="d-block">Check that you copied all 64 characters, or use the code from your newest receipt email.</span>
              </div>
              <template v-else>
                <div class="alert" :class="answer.tone" role="alert" data-ballot-answer>
                  <strong>{{ answer.headline }}</strong> <span class="d-block">It was recorded on {{ formatUtcDate(result.submitted_date) }} for {{ result.election?.name }}.{{ answer.advice }}</span>
                </div>

                <details class="mb-3">
                  <summary class="mb-2" style="color: var(--bs-link-color)">Details and public ledger</summary>
                  <h5>Ballot status</h5>
                  <p>Yes: a ballot with this receipt code is recorded for this election.</p>

                  <!-- For a counted ballot, the box above says it. -->
                  <template v-if="result.election_status !== 'tallied' || result.is_superseded">
                    <h5>Tally status</h5>
                    <p v-if="result.election_status === 'open'">
                      This election is still open, so the final tally is not available yet. We will not report whether any ballot is included in the final tally until after the election closes.
                    </p>
                    <template v-else-if="result.election_status === 'closed'">
                      <p v-if="result.is_superseded">
                        This ballot was replaced by a later submission from the same voter and will not be included in the upcoming tally.
                      </p>
                      <p v-else>This ballot is recorded and locked and will be included in the upcoming tally.</p>
                    </template>
                    <p v-else-if="result.election_status === 'tallied'">
                      This ballot was replaced by a later submission from the same voter and was not included in the final tally.
                    </p>
                  </template>

                  <template v-if="result.election && hasPublicVerification(result.election_status)">
                    <h5>Public verification</h5>
                    <ul>
                      <li><a :href="publicBallotsHref(result.election.id)">Public ballots ledger (JSON)</a></li>
                      <li><a :href="auditLogHref(result.election.id)">Audit log</a></li>
                    </ul>
                  </template>

                  <h5>Ballot information</h5>
                  <ul>
                    <li><strong>Election:</strong> <a v-if="result.election" :href="electionDetailUrl(result.election.id)">{{ result.election.name }}</a></li>
                    <li><strong>Election status:</strong> {{ result.election_status }}</li>
                    <li><strong>Submission date:</strong> {{ formatUtcDate(result.submitted_date) }}</li>
                    <li v-if="result.is_superseded !== null">
                      <strong>Ballot status:</strong>
                      {{ result.is_superseded ? 'Superseded (replaced by a later submission)' : 'Final ballot submission' }}
                    </li>
                    <li v-if="result.election">
                      <strong>Counting rules:</strong>{{ " " }}
                      <a :href="electionAlgorithmUrl(result.election.algorithm_version)">version {{ result.election.algorithm_version }}</a>
                    </li>
                  </ul>

                  <template v-if="result.election">
                    <h5>Copy/paste constants for local verification</h5>
                    <p class="text-muted">
                      Copy/paste the block below into <strong><a :href="bootstrap.verifyBallotHashUrl" download>verify-ballot-hash.py</a></strong>. It includes the election ID, candidate username-to-ID mapping, and where to find your voting credential. You still need to enter your own vote choices in the script (vote choices are secret and are not shown on this page).
                    </p>
                    <pre class="bg-body-tertiary text-body p-3" style="white-space: pre-wrap; overflow-wrap: anywhere"><code>{{ buildVerificationSnippet(result.election, result.candidates) }}</code></pre>
                    <p class="text-muted">
                      For <strong>verify-ballot-chain.py</strong>, set <code>election_id</code> to the same value and enter your own ranking and the weight from your receipt email.
                    </p>
                  </template>
                </details>
              </template>
            </template>

            <details>
              <summary class="mb-2" style="color: var(--bs-link-color)">Check the count yourself (scripts)</summary>
              <p class="text-muted">
                Enter the 64-character ballot receipt code you received after submitting your ballot. This page confirms whether a ballot with that code is recorded. It does not show your selections, your identity, or exact timestamps.
              </p>

              <p class="text-muted">
                After the election closes, we will publish an anonymized ballots ledger and a public audit log so the final result can be independently verified. The result is counted with Meek STV; see <a :href="bootstrap.algorithmUrl">Election algorithm</a> for the rules and how to check them.
              </p>

              <div class="alert alert-info">
                <strong>Local verification scripts</strong>
                <ul>
                  <li><a :href="bootstrap.verifyBallotHashUrl" download>Download verify-ballot-hash.py</a>: your receipt details produce the receipt code you were given. It says nothing about what the server stored.</li>
                  <li><a :href="bootstrap.verifyBallotChainUrl" download>Download verify-ballot-chain.py</a>: after the election closes, the published ballots form one unbroken chain that matches the recorded start and close, and your own ballot is in it with the ranking and weight you cast. Only this script checks the stored ranking.</li>
                  <li><a :href="bootstrap.verifyAuditLogUrl" download>Download verify-audit-log.py</a>: after the election closes, the published audit log matches what was recorded in Rekor under Astra's key.</li>
                </ul>
              </div>
            </details>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>