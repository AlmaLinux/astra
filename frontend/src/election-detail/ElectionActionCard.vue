<script setup lang="ts">
import { computed } from "vue";

import { formatUtcDateTime } from "../shared/dateFormatting";
import { plural } from "../shared/plural";
import ElectionConcludeAction from "./ElectionConcludeAction.vue";
import ElectionEmailSend from "./ElectionEmailSend.vue";
import ElectionExtendAction from "./ElectionExtendAction.vue";
import ElectionStartAutomation from "./ElectionStartAutomation.vue";
import ElectionTallyAction from "./ElectionTallyAction.vue";
import type { ElectionDetailBootstrap, ElectionInfoPayload } from "./types";

// The viewer's actions plus, for election managers, the lifecycle actions the election's status allows.
const props = defineProps<{
  bootstrap: ElectionDetailBootstrap;
  election: ElectionInfoPayload;
}>();

const emit = defineEmits<{
  // The election changed on the server; reload it. `done` says what was done, unless a dialog already did.
  (event: "refresh", done: string): void;
  // The server answered with these new field values.
  (event: "update", patch: Partial<ElectionInfoPayload>): void;
}>();

const showOpenVoterState = computed(() => props.election.status === "open" && props.election.can_vote);
const showOpenIneligibleState = computed(() => props.election.status === "open" && !props.election.can_vote);
const credentialIssuedDisplay = computed(() => formatUtcDateTime(props.election.credential_issued_at));
const showManagerActions = computed(() => ["draft", "open", "closed"].includes(props.election.status));
</script>

<template>
  <div data-election-action-card-vue-root>
    <template v-if="showOpenVoterState">
      <template v-if="election.voted_at">
        <p class="mb-2"><strong>You voted on {{ formatUtcDateTime(election.voted_at) }}.</strong> You can change your vote until voting closes. Only the latest ballot counts.</p>
        <a class="btn btn-outline-primary mb-2" :href="bootstrap.voteUrl">Change your vote</a>
      </template>
      <a v-else class="btn btn-primary w-100" :href="bootstrap.voteUrl" title="Cast your ballot in this election">Vote</a>
      <p v-if="election.credential_sent_to" class="text-muted small mb-0">You'll need your voting credential, which was sent to <b>{{ election.credential_sent_to }}</b>.</p>
      <p v-else class="text-muted small mb-0 mt-2">You'll need your voting credential.</p>
      <p v-if="credentialIssuedDisplay" class="text-muted small mb-1">Voting credential issued: {{ credentialIssuedDisplay }}</p>
    </template>

    <template v-else-if="showOpenIneligibleState">
      <p class="mb-2"><strong>You're not eligible to vote in this election.</strong></p>
      <p class="text-muted small mb-2">Eligibility is based on memberships/sponsorships of the AlmaLinux OS Foundation.</p>
      <ul class="text-muted small ps-3 mb-2">
        <li>Hold an active individual membership</li>
        <li>Or be a representative of a sponsoring organization</li>
        <li>And it must have started at least {{ election.eligibility_min_membership_age_days }} {{ plural(election.eligibility_min_membership_age_days, "day") }} before the election start</li>
      </ul>
      <a class="btn btn-outline-primary w-100" :href="bootstrap.membershipRequestUrl" title="Start a membership request">Request membership</a>
    </template>

    <template v-else-if="election.election_is_finished">
      <a class="btn btn-outline-primary w-100" :href="bootstrap.auditLogUrl" title="Review the election audit log">View audit log</a>
      <a class="btn btn-outline-secondary w-100 mt-2" :href="bootstrap.publicBallotsUrl" title="Download the ballots ledger (JSON)">Download ballots (JSON)</a>
      <a class="btn btn-outline-secondary w-100 mt-2" :href="bootstrap.publicAuditUrl" title="Download the audit log (JSON)">Download audit log (JSON)</a>
    </template>

    <template v-if="bootstrap.manage && showManagerActions">
      <hr class="my-3" />

      <template v-if="election.status === 'open'">
        <ElectionEmailSend
          v-slot="{ open, busy }"
          :bootstrap="{
            ...bootstrap.manage,
            electionStatus: election.status,
            endDatetime: election.end_datetime,
            canEditSystemTemplates: Boolean(election.can_edit_system_templates),
          }"
        >
          <button
            v-if="election.pending_voter_count"
            type="button"
            class="btn btn-outline-primary w-100 mb-2"
            data-testid="send-reminder-pending-voters"
            :disabled="busy"
            @click="open({ mode: 'pending', count: election.pending_voter_count })"
          >
            Remind {{ election.pending_voter_count }} {{ plural(election.pending_voter_count, "voter") }}
          </button>
        </ElectionEmailSend>
        <ElectionExtendAction
          :election-name="election.name"
          :end-datetime="election.end_datetime"
          :viewer-timezone="election.viewer_timezone"
          :api-url="bootstrap.manage.extendApiUrl"
          @extended="emit('refresh', $event)"
        />
        <ElectionConcludeAction
          :election-name="election.name"
          :turnout-stats="election.turnout_stats"
          :auto-end-enabled="Boolean(election.auto_end_enabled)"
          :end-datetime="election.end_datetime"
          :voters-unreached="election.voters_unreached ?? 0"
          :conclude-api-url="bootstrap.manage.concludeApiUrl"
          :auto-end-api-url="bootstrap.manage.autoEndApiUrl"
          @update:auto-end-enabled="emit('update', { auto_end_enabled: $event })"
          @concluded="emit('refresh', $event)"
        />
      </template>

      <ElectionStartAutomation
        v-else-if="election.status === 'draft'"
        :bootstrap="bootstrap.manage"
        :auto-start-enabled="Boolean(election.auto_start_enabled)"
        :start-datetime="election.start_datetime"
        @update:auto-start-enabled="emit('update', { auto_start_enabled: $event })"
        @started="emit('refresh', '')"
      />

      <ElectionTallyAction
        v-else
        :election-name="election.name"
        :turnout-stats="election.turnout_stats"
        :api-url="bootstrap.manage.tallyApiUrl"
        @tallied="emit('refresh', $event)"
      />
    </template>
  </div>
</template>
