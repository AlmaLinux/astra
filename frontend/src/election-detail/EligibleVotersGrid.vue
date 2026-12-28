<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";

import SearchInput from "../shared/components/SearchInput.vue";
import VueModal from "../shared/components/VueModal.vue";
import { useLatestRequest } from "../shared/composables/useLatestRequest";
import { formatUtcDate } from "../shared/dateFormatting";
import { getJson } from "../shared/http";
import { buildRouteUrl, readPageParam, readRouteParams, syncHistory } from "../shared/routeQuery";
import WidgetGrid from "../shared/components/WidgetGrid.vue";
import WidgetUser from "../shared/components/WidgetUser.vue";
import ElectionCredentialResendControls from "./ElectionCredentialResendControls.vue";
import type { PaginationPayload } from "../shared/pagination";
import type {
  ElectionCredentialResendBootstrap,
  ElectionManageUrls,
  EligibleVotersResponse,
  IneligibleVotersResponse,
  IneligibleVoterDetails,
} from "./types";
import type { UserSummaryWithAvatar } from "../shared/types";

const props = defineProps<{
  urls: ElectionManageUrls;
  // Follows the election API, so lifecycle actions update the lists and email controls in place.
  electionStatus: string;
}>();

const eligibleItems = ref<UserSummaryWithAvatar[]>([]);
const eligiblePagination = ref<PaginationPayload | null>(null);
const eligibleUsernames = ref<string[]>([]);
const pendingVoterCount = ref<number | null>(null);
const ineligibleItems = ref<UserSummaryWithAvatar[]>([]);
const ineligiblePagination = ref<PaginationPayload | null>(null);
const ineligibleDetailsByUsername = ref<Record<string, IneligibleVoterDetails>>({});
const { isLoading: isEligibleLoading, error: eligibleError, run: runEligible } = useLatestRequest();
const { isLoading: isIneligibleLoading, error: ineligibleError, run: runIneligible } = useLatestRequest();
const eligibleQuery = ref("");
const ineligibleQuery = ref("");
const eligiblePage = ref(1);
const ineligiblePage = ref(1);
const hasLoadedEligible = ref(false);
const hasLoadedIneligible = ref(false);
const selectedIneligibleUsername = ref("");
const isIneligibleModalVisible = ref(false);

// Voters are only emailed once the election has started.
const credentialResendBootstrap = computed<ElectionCredentialResendBootstrap | null>(() => {
  if (!["open", "closed", "tallied"].includes(props.electionStatus)) {
    return null;
  }
  return {
    sendMailCredentialsApiUrl: props.urls.sendMailCredentialsApiUrl,
    credentialEmailTemplateApiUrl: props.urls.credentialEmailTemplateApiUrl,
    credentialEmailPreviewUrl: props.urls.credentialEmailPreviewUrl,
    templateSaveUrlTemplate: props.urls.templateSaveUrlTemplate,
    templateSaveAsUrl: props.urls.templateSaveAsUrl,
    reminderProgressApiUrl: props.urls.reminderProgressApiUrl,
    electionStatus: props.electionStatus,
    eligibleUsernames: eligibleUsernames.value,
    pendingVoterCount: pendingVoterCount.value,
  };
});

const selectedIneligibleDetails = computed<IneligibleVoterDetails | null>(() => {
  if (!selectedIneligibleUsername.value) {
    return null;
  }
  return ineligibleDetailsByUsername.value[selectedIneligibleUsername.value] || null;
});

function initializeStateFromLocation(): void {
  const params = readRouteParams(window.location.href);
  eligibleQuery.value = (params.get("eligible_q") || "").trim();
  ineligibleQuery.value = (params.get("ineligible_q") || "").trim();
  eligiblePage.value = readPageParam(params, "eligible_page");
  ineligiblePage.value = readPageParam(params, "ineligible_page");
}

// Both grids keep their state in the election page's URL, next to its other parameters.
function pageUrl(values: { eligible_q?: string; eligible_page?: number; ineligible_q?: string; ineligible_page?: number }): string {
  return buildRouteUrl(window.location.pathname, values, { currentUrl: window.location.href });
}

function syncLocation(): void {
  syncHistory(pageUrl({
    eligible_q: eligibleQuery.value.trim(),
    eligible_page: eligiblePage.value,
    ineligible_q: ineligibleQuery.value.trim(),
    ineligible_page: ineligiblePage.value,
  }), false);
}

function buildEligiblePageHref(pageNumber: number): string {
  return pageUrl({ eligible_q: eligibleQuery.value.trim(), eligible_page: pageNumber });
}

function buildIneligiblePageHref(pageNumber: number): string {
  return pageUrl({ ineligible_q: ineligibleQuery.value.trim(), ineligible_page: pageNumber });
}

function eligibleVoterItem(item: unknown): UserSummaryWithAvatar {
  return item as UserSummaryWithAvatar;
}

async function loadEligible(nextPage = eligiblePage.value): Promise<void> {
  eligiblePage.value = nextPage;
  const apiUrl = buildRouteUrl(props.urls.eligibleVotersApiUrl, { q: eligibleQuery.value.trim(), page: nextPage });
  await runEligible(
    () => getJson<EligibleVotersResponse>(apiUrl),
    (payload) => {
      eligibleItems.value = payload.eligible_voters.items;
      eligiblePagination.value = payload.eligible_voters.pagination;
      eligibleUsernames.value = payload.eligible_voters.usernames;
      pendingVoterCount.value = payload.eligible_voters.pending_voter_count;
      hasLoadedEligible.value = true;
      syncLocation();
    },
    "Unable to load eligible voters right now.",
  );
}

async function loadIneligible(nextPage = ineligiblePage.value): Promise<void> {
  ineligiblePage.value = nextPage;
  const apiUrl = buildRouteUrl(props.urls.ineligibleVotersApiUrl, { q: ineligibleQuery.value.trim(), page: nextPage });
  await runIneligible(
    () => getJson<IneligibleVotersResponse>(apiUrl),
    (payload) => {
      ineligibleItems.value = payload.ineligible_voters.items;
      ineligiblePagination.value = payload.ineligible_voters.pagination;
      ineligibleDetailsByUsername.value = payload.ineligible_voters.details_by_username;
      hasLoadedIneligible.value = true;
      syncLocation();
    },
    "Unable to load ineligible voters right now.",
  );
}

async function loadEligiblePage(pageNumber: number): Promise<void> {
  await loadEligible(pageNumber);
}

async function loadIneligiblePage(pageNumber: number): Promise<void> {
  await loadIneligible(pageNumber);
}

async function submitEligibleSearch(): Promise<void> {
  eligibleQuery.value = eligibleQuery.value.trim();
  await loadEligible(1);
}

async function submitIneligibleSearch(): Promise<void> {
  ineligibleQuery.value = ineligibleQuery.value.trim();
  await loadIneligible(1);
}

async function handleEligibleCardToggle(): Promise<void> {
  if (!hasLoadedEligible.value) {
    await loadEligible();
  }
}

async function handleIneligibleCardToggle(): Promise<void> {
  if (!hasLoadedIneligible.value) {
    await loadIneligible();
  }
}

function reasonText(reason: string): string {
  if (reason === "no_membership") return "No qualifying membership or sponsorship found.";
  if (reason === "expired") return "Membership or sponsorship was not active at the reference date.";
  if (reason === "too_new") return "Membership or sponsorship is active, but too new at the reference date.";
  return reason;
}

function detailValue(value: number | string | null): string {
  return value === null ? "" : String(value);
}

function openIneligibleDetails(username: string): void {
  if (!ineligibleDetailsByUsername.value[username]) {
    return;
  }
  selectedIneligibleUsername.value = username;
  isIneligibleModalVisible.value = true;
}

function hideIneligibleDetails(): void {
  isIneligibleModalVisible.value = false;
}

function handleIneligibleUserClick(event: Event, item: UserSummaryWithAvatar): void {
  const target = event.target as HTMLElement | null;
  const link = target?.closest("a[href]");
  if (!link) {
    return;
  }
  event.preventDefault();
  openIneligibleDetails(item.username);
}

// A start snapshots the electorate and issues credentials, and closing ends participation: refresh
// whatever list is already showing. Unopened lists load fresh when their card is expanded.
watch(() => props.electionStatus, async () => {
  await Promise.all([
    hasLoadedEligible.value ? loadEligible() : null,
    hasLoadedIneligible.value ? loadIneligible() : null,
  ]);
});

onMounted(async () => {
  initializeStateFromLocation();
});
</script>

<template>
  <div data-election-eligible-voters-vue-root>
    <div class="row">
      <div class="col-12">
        <div id="eligible-voters-card" class="card collapsed-card election-voter-card election-collapsible-card">
          <div class="card-header">
            <h3 class="card-title">Eligible voters</h3>

            <div class="card-tools">
              <SearchInput
                v-model="eligibleQuery"
                class="js-card-search"
                name="eligible_q"
                placeholder="Search users..."
                label="Search users"
                submit-title="Search eligible voters"
                @submit="submitEligibleSearch"
              />

              <button type="button" class="btn btn-tool" data-lte-toggle="card-collapse" title="Expand or collapse this section" @click="handleEligibleCardToggle">
                <i data-lte-icon="expand" class="fas fa-plus"></i>
                <i data-lte-icon="collapse" class="fas fa-minus"></i>
              </button>
            </div>
          </div>

          <div class="card-body" style="display: none;">
            <ElectionCredentialResendControls
              v-if="credentialResendBootstrap"
              class="mb-3"
              :bootstrap="credentialResendBootstrap"
            />

            <WidgetGrid
              :items="eligibleItems"
              :is-loading="isEligibleLoading"
              :error="eligibleError"
              empty-message="No eligible voters."
              :pagination="eligiblePagination"
              :build-page-href="buildEligiblePageHref"
              @page-change="loadEligiblePage"
            >
              <template #item="{ item }">
                <WidgetUser
                  :username="eligibleVoterItem(item).username"
                  :full-name="eligibleVoterItem(item).full_name"
                  :avatar-url="eligibleVoterItem(item).avatar_url || undefined"
                />
              </template>
            </WidgetGrid>
          </div>
        </div>
      </div>
    </div>

    <div class="row">
      <div class="col-12">
        <div id="ineligible-voters-card" class="card collapsed-card election-voter-card election-collapsible-card">
          <div class="card-header">
            <h3 class="card-title">Ineligible voters</h3>

            <div class="card-tools">
              <SearchInput
                v-model="ineligibleQuery"
                class="js-card-search"
                name="ineligible_q"
                placeholder="Search users..."
                label="Search users"
                submit-title="Search ineligible voters"
                @submit="submitIneligibleSearch"
              />

              <button type="button" class="btn btn-tool" data-lte-toggle="card-collapse" title="Expand or collapse this section" @click="handleIneligibleCardToggle">
                <i data-lte-icon="expand" class="fas fa-plus"></i>
                <i data-lte-icon="collapse" class="fas fa-minus"></i>
              </button>
            </div>
          </div>

          <div class="card-body" style="display: none;">
            <WidgetGrid
              :items="ineligibleItems"
              :is-loading="isIneligibleLoading"
              :error="ineligibleError"
              empty-message="No ineligible voters found."
              :pagination="ineligiblePagination"
              :build-page-href="buildIneligiblePageHref"
              @page-change="loadIneligiblePage"
            >
              <template #item="{ item }">
                <div @click.capture="handleIneligibleUserClick($event, eligibleVoterItem(item))">
                  <WidgetUser
                    :username="eligibleVoterItem(item).username"
                    :full-name="eligibleVoterItem(item).full_name"
                    :avatar-url="eligibleVoterItem(item).avatar_url || undefined"
                  />
                </div>
              </template>
            </WidgetGrid>
          </div>
        </div>
      </div>
    </div>

    <VueModal
      v-if="isIneligibleModalVisible"
      id="ineligible-voter-modal"
      title="Ineligible voter details"
      @close="hideIneligibleDetails"
    >
      <div class="mb-2"><strong class="js-ineligible-username">{{ selectedIneligibleUsername }}</strong></div>

      <div class="text-muted small mb-3 js-ineligible-reason">
        {{ selectedIneligibleDetails ? reasonText(selectedIneligibleDetails.reason) : "" }}
      </div>

      <dl class="row mb-0">
        <dt class="col-sm-5">Membership start</dt>
        <!-- The API says "Unknown" when there is no membership to date. -->
        <dd class="col-sm-7 js-ineligible-term-start">{{ formatUtcDate(selectedIneligibleDetails?.term_start_date) || selectedIneligibleDetails?.term_start_date }}</dd>

        <dt class="col-sm-5">Election start</dt>
        <dd class="col-sm-7 js-ineligible-election-start">{{ formatUtcDate(selectedIneligibleDetails?.election_start_date) }}</dd>

        <dt class="col-sm-5">Days of membership at election start</dt>
        <dd class="col-sm-7 js-ineligible-days-at-start">{{ selectedIneligibleDetails ? detailValue(selectedIneligibleDetails.days_at_start) : "" }}</dd>

        <dt class="col-sm-5">Days short</dt>
        <dd class="col-sm-7 js-ineligible-days-short">{{ selectedIneligibleDetails ? detailValue(selectedIneligibleDetails.days_short) : "" }}</dd>
      </dl>
      <template #footer>
        <button type="button" class="btn btn-outline-secondary" title="Close voter details" @click="hideIneligibleDetails">Close</button>
      </template>
    </VueModal>
  </div>
</template>