<script setup lang="ts">
import { computed, ref } from "vue";

import MailProgressModal from "../mail-progress/MailProgressModal.vue";
import { useMailProgress } from "../mail-progress/useMailProgress";
import VueModal from "../shared/components/VueModal.vue";
import { getJson, postJson } from "../shared/http";
import { plural } from "../shared/plural";
import type {
  ElectionStartAutomationBootstrap,
  ElectionStartPreview,
  ElectionStartPreviewResponse,
  ElectionStartResponse,
} from "./types";
import ElectionAutomationToggle from "./ElectionAutomationToggle.vue";
import { useAutomationToggle } from "./useAutomationToggle";

const props = defineProps<{ bootstrap: ElectionStartAutomationBootstrap; autoStartEnabled: boolean }>();
const emit = defineEmits<{
  (event: "update:autoStartEnabled", enabled: boolean): void;
  // Starting opens voting across the whole page (actions, voter lists, emails), not just this card.
  (event: "started"): void;
}>();
const busy = ref(false);
const error = ref("");
const {
  busy: isTogglingAutoStart,
  error: autoStartError,
  toggle: toggleAutoStart,
} = useAutomationToggle(props.bootstrap.autoStartApiUrl, "auto_start_enabled", (enabled) => emit("update:autoStartEnabled", enabled));

const preview = ref<ElectionStartPreview | null>(null);
const errors = ref<string[]>([]);

// Starting a large election queues one credential email per voter, which takes
// a while; the modal reports delivery progress so the operator can see that it
// is running instead of clicking Start again.
const starting = ref(false);
const { progress, percent, finished, failed, track } = useMailProgress(
  props.bootstrap.startProgressApiUrl,
  () => finish(),
);

// Names every cause of a vacancy: too few candidates, the exclusion group limits, or both.
const vacancyWarning = computed((): string => {
  const current = preview.value;
  if (current === null || current.fillable_seat_count >= current.number_of_seats) {
    return "";
  }
  const vacantSeats = current.number_of_seats - current.fillable_seat_count;
  const outcome = `finish with ${vacantSeats} vacant ${plural(vacantSeats, "seat")}`;
  const limits = `exclusion group limits allow at most ${current.fillable_seat_count} ${plural(current.fillable_seat_count, "winner")}`;
  if (current.candidate_count >= current.number_of_seats) {
    return `The ${limits}, so this election will ${outcome}.`;
  }
  const shortfall = `This election has ${current.number_of_seats} ${plural(current.number_of_seats, "seat")} but only ${current.candidate_count} ${plural(current.candidate_count, "candidate")}`;
  // The limits cost seats too when they allow fewer winners than there are candidates.
  return current.fillable_seat_count < current.candidate_count
    ? `${shortfall}, and the ${limits}, so it will ${outcome}.`
    : `${shortfall}, so it will ${outcome}.`;
});

async function post(url: string): Promise<ElectionStartResponse | null> {
  const result = await postJson<ElectionStartResponse>(url, undefined, "Unable to start the election.");
  if (!result.ok) {
    errors.value = result.errors.__all__ ?? [result.error];
    return null;
  }
  return result.data;
}

async function openConfirmation(): Promise<void> {
  // Repeated clicks while a start is being confirmed or run must do nothing.
  if (busy.value || isTogglingAutoStart.value || starting.value || preview.value !== null) {
    return;
  }
  busy.value = true;
  error.value = "";
  autoStartError.value = "";
  errors.value = [];
  try {
    const payload = await getJson<ElectionStartPreviewResponse>(props.bootstrap.startPreviewApiUrl);
    if (!payload.ok || !payload.start_preview) {
      error.value = "Unable to prepare the election start.";
      return;
    }
    preview.value = payload.start_preview;
  } catch {
    error.value = "Unable to prepare the election start.";
  } finally {
    busy.value = false;
  }
}

function cancelConfirmation(): void {
  if (starting.value) {
    return;
  }
  preview.value = null;
  errors.value = [];
}

async function startElection(): Promise<void> {
  if (busy.value || starting.value) {
    return;
  }
  busy.value = true;
  starting.value = true;
  errors.value = [];
  progress.value = null;

  try {
    const payload = await post(props.bootstrap.startApiUrl);
    if (payload === null) {
      starting.value = false;
      return;
    }
    if (payload.mail_progress == null) {
      // No delivery to follow (the election was already started elsewhere).
      emit("started");
      return;
    }
    track(payload.mail_progress);
  } catch {
    errors.value = ["Unable to start the election."];
    starting.value = false;
  } finally {
    busy.value = false;
  }
}

function finish(): void {
  emit("started");
}
</script>

<template>
  <div data-election-start-automation-vue-root>
    <p v-if="error || autoStartError" class="alert alert-danger" role="alert">{{ error || autoStartError }}</p>
    <div class="btn-group w-100" role="group" aria-label="Election start actions">
      <button type="button" class="btn btn-success" :disabled="busy || isTogglingAutoStart || starting" :aria-disabled="busy || isTogglingAutoStart || starting" title="Start the election now" @click="openConfirmation">
        {{ starting ? "Starting..." : "Start Election" }}
      </button>
      <ElectionAutomationToggle
        kind="start"
        :enabled="autoStartEnabled"
        :disabled="busy || isTogglingAutoStart || starting"
        enable-title="Start automatically at the scheduled start time."
        @toggle="toggleAutoStart"
      />
    </div>

    <VueModal
      v-if="preview && !progress"
      id="start-election-modal"
      title="Start election?"
      :dismissible="!starting"
      @close="cancelConfirmation"
    >
      <div v-if="errors.length > 0" class="alert alert-danger" role="alert">
        <p v-for="message in errors" :key="message" class="mb-0">{{ message }}</p>
      </div>

      <p class="mb-2">This will open the election and email voting credentials to all eligible voters.</p>
      <p class="mb-2">Starting also fixes the seats, quorum, candidates and exclusion groups and records them publicly. They cannot be changed afterwards.</p>
      <p v-if="vacancyWarning" class="text-danger mb-2"><strong>Warning:</strong> {{ vacancyWarning }}</p>
      <p class="small mb-0">
        Eligible voters: <strong class="js-eligible-voters-count">{{ preview.eligible_voter_count }}</strong>
      </p>
      <template #footer>
        <button type="button" class="btn btn-outline-secondary" :disabled="starting" title="Close dialog without starting" @click="cancelConfirmation">Cancel</button>
        <button id="start-election-submit" type="button" class="btn btn-success" :disabled="busy || starting" :aria-disabled="busy || starting" title="Start the election and send credentials" @click="startElection">
          Start election &amp; send credentials
        </button>
      </template>
    </VueModal>

    <MailProgressModal
      v-if="progress"
      :progress="progress"
      :percent="percent"
      :finished="finished"
      :failed="failed"
      running-title="Starting election..."
      finished-title="Election started"
      description="The election is open. Voting credentials are being emailed to all eligible voters. This can take a few minutes."
      continue-label="Continue"
      unit="credential email"
      @continue="finish"
    />
  </div>
</template>
