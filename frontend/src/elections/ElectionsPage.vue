<script setup lang="ts">
import { computed, ref } from "vue";

import { electionStatus, type ElectionsBootstrap, type ElectionsResponse, type ElectionListItem } from "./types";
import PaginationNav from "../shared/components/PaginationNav.vue";
import { useRoutedList } from "../shared/composables/useRoutedList";
import { formatUtcDate, localTimeNote, localWindowNotes } from "../shared/dateFormatting";
import type { PaginationPayload } from "../shared/pagination";
import { readPageParam } from "../shared/routeQuery";
import { electionDetailUrl, fillUrlTemplate } from "../shared/urlTemplates";

const props = defineProps<{
  bootstrap: ElectionsBootstrap;
}>();

const rows = ref<ElectionListItem[]>([]);
const currentPage = ref(1);
const pagination = ref<PaginationPayload | null>(null);
const { isLoading, error, routeUrl, load } = useRoutedList<ElectionsResponse>({
  apiUrl: props.bootstrap.apiUrl,
  routeValues: () => ({ page: currentPage.value }),
  applyRoute: (params) => {
    currentPage.value = readPageParam(params);
  },
  onPayload: (payload) => {
    rows.value = payload.items;
    pagination.value = payload.pagination;
    currentPage.value = payload.pagination.page;
  },
  errorMessage: "Unable to load elections right now.",
});

// The API pages the whole list, so a page may hold none of a card's elections; such a card is left out.
const cards = computed(() =>
  [
    { title: "Open elections", statuses: ["open"] },
    { title: "Drafts", statuses: ["draft"] },
    { title: "Past elections", statuses: ["closed", "tallied"] },
  ]
    .map((card) => ({ ...card, rows: rows.value.filter((row) => card.statuses.includes(row.status)) }))
    .filter((card) => card.rows.length > 0),
);

function pageHref(page: number): string {
  return routeUrl({ page });
}

async function onPageChange(pageNumber: number): Promise<void> {
  currentPage.value = pageNumber;
  await load(true);
}

function electionHref(row: ElectionListItem): string {
  // The API lists drafts to election managers only, and drafts are edited rather than viewed.
  if (row.status === "draft") {
    return fillUrlTemplate(props.bootstrap.editUrlTemplate, "__election_id__", row.id);
  }
  return electionDetailUrl(row.id);
}

// The dates shown, and as their tooltip the time each of them means for the viewer.
function dateLine(row: ElectionListItem): { text: string; localTime: string } {
  if (row.status === "draft") {
    return { text: `Planned start ${formatUtcDate(row.start_datetime)}`, localTime: localTimeNote(row.start_datetime) };
  }
  if (row.status === "open" && !electionStatus(row.status, row.end_datetime).isPastEnd) {
    return { text: `Until ${formatUtcDate(row.end_datetime)}`, localTime: localTimeNote(row.end_datetime) };
  }
  return {
    text: `${formatUtcDate(row.start_datetime)} to ${formatUtcDate(row.end_datetime)}`,
    localTime: localWindowNotes(row.start_datetime, row.end_datetime).join("\n"),
  };
}

function badges(row: ElectionListItem): { label: string; class: string; icon?: string }[] {
  const status = electionStatus(row.status, row.end_datetime);
  if (row.status !== "open") {
    return [status];
  }
  // "Open" goes without saying beside what the viewer can do or has done.
  const shown: { label: string; class: string; icon?: string }[] = status.isPastEnd ? [status] : [];
  if (row.has_voted) {
    shown.push({ label: "You voted", class: "text-bg-success", icon: "fa-check" });
  } else if (row.can_vote) {
    shown.push({ label: "You can vote", class: "text-bg-primary" });
  }
  return shown.length > 0 ? shown : [status];
}
</script>

<template>
  <div data-elections-vue-root>
    <div v-if="error" class="alert alert-danger">{{ error }}</div>
    <div v-else-if="isLoading || pagination === null" class="text-muted mb-3">Loading elections...</div>
    <div v-else-if="rows.length === 0" class="text-muted mb-3">No elections yet.</div>
    <template v-else>
      <div v-for="card in cards" :key="card.title" class="card">
        <div class="card-header">
          <h3 class="card-title">{{ card.title }}</h3>

          <div v-if="card.title === 'Drafts'" class="card-tools me-0 small text-muted">Only election managers see these</div>
          <div v-if="card.title === 'Past elections'" class="card-tools">
            <button type="button" class="btn btn-tool" data-lte-toggle="card-collapse" title="Show or hide past elections">
              <i data-lte-icon="expand" class="fas fa-plus"></i>
              <i data-lte-icon="collapse" class="fas fa-minus"></i>
            </button>
          </div>
        </div>
        <div class="card-body p-0">
          <div class="list-group list-group-flush">
            <a
              v-for="election in card.rows"
              :key="election.id"
              class="list-group-item list-group-item-action d-flex justify-content-between align-items-center gap-2"
              :href="electionHref(election)"
            >
              <div>
                <div class="fw-bold text-body">{{ election.name }}</div>
                <div class="text-muted small" :title="dateLine(election).localTime || undefined">{{ dateLine(election).text }}</div>
              </div>
              <div class="d-flex flex-wrap justify-content-end gap-1 flex-shrink-0">
                <span v-for="badge in badges(election)" :key="badge.label" class="badge" :class="badge.class">
                  <i v-if="badge.icon" class="fas me-1" :class="badge.icon" aria-hidden="true"></i>{{ badge.label }}
                </span>
              </div>
            </a>
          </div>
        </div>
        <div v-if="card.title === 'Open elections'" class="card-footer text-muted small">
          Note: Election administrators may extend the end date if quorum is not reached.
        </div>
      </div>
    </template>
    <!-- The API pages the whole list, all three cards together, newest first. -->
    <PaginationNav class="mb-3" :pagination="pagination" :build-page-href="pageHref" @page-change="onPageChange" />
  </div>
</template>