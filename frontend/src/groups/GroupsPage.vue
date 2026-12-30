<script setup lang="ts">
import { computed, ref } from "vue";

import SearchInput from "../shared/components/SearchInput.vue";
import TableBase from "../shared/components/TableBase.vue";
import { useRoutedList } from "../shared/composables/useRoutedList";
import type { PaginationPayload } from "../shared/pagination";
import { readPageParam } from "../shared/routeQuery";
import type { GroupListItem, GroupsBootstrap, GroupsResponse } from "./types";
import { groupDetailUrl } from "../shared/urlTemplates";

const props = defineProps<{
  bootstrap: GroupsBootstrap;
}>();

const rows = ref<GroupListItem[]>([]);
const pagination = ref<PaginationPayload | null>(null);
const currentPage = ref(1);
const q = ref("");
const { isLoading, error, routeUrl, load } = useRoutedList<GroupsResponse>({
  apiUrl: props.bootstrap.apiUrl,
  routeValues: () => ({ q: q.value, page: currentPage.value }),
  applyRoute: (params) => {
    q.value = params.get("q") || "";
    currentPage.value = readPageParam(params);
  },
  onPayload: (payload) => {
    rows.value = payload.items;
    pagination.value = payload.pagination;
    currentPage.value = payload.pagination.page;
    q.value = payload.q;
  },
  errorMessage: "Unable to load groups right now.",
});

const columns = computed(() => [
  { key: "group", label: "Group" },
  { key: "description", label: "Description" },
  { key: "members", label: "Members", width: "110px", align: "right" as const },
]);

function pageHref(page: number): string {
  return routeUrl({ page });
}

function asRow(row: unknown): GroupListItem {
  return row as GroupListItem;
}

function getRowId(row: unknown): string {
  return asRow(row).cn;
}

async function onPageChange(pageNumber: number): Promise<void> {
  currentPage.value = pageNumber;
  await load(true);
}

async function submitSearch(): Promise<void> {
  currentPage.value = 1;
  await load(true);
}
</script>

<template>
  <div data-groups-vue-root>
    <!-- Before the first answer the count is 0, so the placeholder page size is never used. -->
    <TableBase
      :rows="rows"
      :count="pagination?.count ?? 0"
      :current-page="currentPage"
      :page-size="pagination?.page_size ?? 1"
      :is-loading="isLoading"
      :error="error"
      loading-message="Loading groups..."
      checkbox-class="groups-checkbox"
      :columns="columns"
      :get-row-id="getRowId"
      pagination-aria-label="Groups pagination"
      :build-page-href="pageHref"
      empty-message="No groups found."
      :show-selection="false"
      stacked
      @page-change="onPageChange"
    >
      <template #header-meta>
        <SearchInput
          v-model="q"
          name="q"
          placeholder="Search groups..."
          label="Search groups"
          submit-title="Search groups"
          @submit="submitSearch"
        />
      </template>

      <template #row-cells="{ row }">
        <td class="stack-title">
          <a :href="groupDetailUrl(asRow(row).cn)">{{ asRow(row).cn }}</a>
        </td>
        <td class="text-muted">{{ asRow(row).description }}</td>
        <td class="text-end" data-stack-label="Members">
          <span class="badge text-bg-secondary">{{ asRow(row).member_count }}</span>
        </td>
      </template>
    </TableBase>
  </div>
</template>
