<script setup lang="ts">
import { computed, ref } from "vue";

import { electionStatusLabel, type ElectionsBootstrap, type ElectionsResponse, type ElectionListItem } from "./types";
import PaginationNav from "../shared/components/PaginationNav.vue";
import { useRoutedList } from "../shared/composables/useRoutedList";
import { formatUtcDateTime } from "../shared/dateFormatting";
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

const openRows = computed(() => rows.value.filter((row) => row.status === "open" || row.status === "draft"));
const pastRows = computed(() => rows.value.filter((row) => row.status === "closed" || row.status === "tallied"));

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

function formatWindow(row: ElectionListItem): string {
  return `${formatUtcDateTime(row.start_datetime)} → ${formatUtcDateTime(row.end_datetime)}`;
}

function statusBadgeClass(status: string): string {
  if (status === "draft") {
    return "badge text-bg-warning";
  }
  if (status === "open") {
    return "badge text-bg-success";
  }
  return "badge text-bg-secondary";
}

</script>

<template>
  <div data-elections-vue-root>
    <div class="row">
      <div class="col-lg-12">
        <div class="card card-outline card-primary">
          <div class="card-header">
            <h3 class="card-title">Open elections</h3>
          </div>
          <div class="card-body">
            <div class="list-group">
              <div v-if="error" class="list-group-item text-muted mb-0">{{ error }}</div>
              <div v-else-if="isLoading" class="list-group-item text-muted mb-0">Loading elections...</div>
              <template v-else-if="openRows.length > 0">
                <a
                  v-for="election in openRows"
                  :key="election.id"
                  class="list-group-item list-group-item-action d-flex justify-content-between align-items-center"
                  :href="electionHref(election)"
                >
                  <div>
                    <div class="fw-bold">{{ election.name }}</div>
                    <div class="text-muted small">{{ formatWindow(election) }}</div>
                  </div>
                  <span :class="statusBadgeClass(election.status)">{{ electionStatusLabel(election.status) }}</span>
                </a>
              </template>
              <div v-else class="list-group-item text-muted mb-0">No open elections.</div>
            </div>

            <div class="text-muted small mb-2">
              Note: Election administrators may extend the end date if quorum is not reached.
            </div>
          </div>
        </div>

        <div class="card card-outline card-secondary mb-0">
          <div class="card-header">
            <h3 class="card-title">Past elections</h3>

            <div class="card-tools">
              <button type="button" class="btn btn-tool" data-lte-toggle="card-collapse" title="Show or hide past elections">
                <i data-lte-icon="expand" class="fas fa-plus"></i>
                <i data-lte-icon="collapse" class="fas fa-minus"></i>
              </button>
            </div>
          </div>
          <div class="card-body">
            <div class="list-group">
              <div v-if="error" class="list-group-item text-muted mb-0">{{ error }}</div>
              <div v-else-if="isLoading" class="list-group-item text-muted mb-0">Loading elections...</div>
              <template v-else-if="pastRows.length > 0">
                <a
                  v-for="election in pastRows"
                  :key="election.id"
                  class="list-group-item list-group-item-action d-flex justify-content-between align-items-center"
                  :href="electionHref(election)"
                >
                  <div>
                    <div class="fw-bold">{{ election.name }}</div>
                    <div class="text-muted small">{{ formatWindow(election) }}</div>
                  </div>
                  <span class="badge text-bg-secondary">{{ electionStatusLabel(election.status) }}</span>
                </a>
              </template>
              <div v-else class="list-group-item text-muted mb-0">No past elections.</div>
            </div>
            <!-- The API pages the whole list, open and past elections together, newest first. -->
            <PaginationNav class="mt-2" :pagination="pagination" :build-page-href="pageHref" @page-change="onPageChange" />
          </div>
        </div>
      </div>
    </div>
  </div>
</template>