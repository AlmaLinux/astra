<script setup lang="ts">
import { onMounted, ref } from "vue";

import SponsorsTable from "./components/SponsorsTable.vue";
import { useDataTablesPage } from "../shared/composables/useDataTablesPage";
import { buildRouteUrl, readPageParam, readRouteParams, syncHistory } from "../shared/routeQuery";
import type { MembershipSponsorsBootstrap, SponsorRow } from "./types";

const props = defineProps<{
  bootstrap: MembershipSponsorsBootstrap;
}>();

const q = ref(props.bootstrap.initialQ);
const table = useDataTablesPage<SponsorRow>({
  url: props.bootstrap.apiUrl,
  pageSize: props.bootstrap.pageSize,
  idColumn: "membership_id",
  orderName: "expires_at",
  orderDir: "asc",
  extraParams: () => ({ q: q.value }),
  errorMessage: "Failed to load sponsors.",
});

function buildPageHref(page: number): string {
  return buildRouteUrl(window.location.pathname, { q: q.value, page });
}

async function showPage(page: number): Promise<void> {
  await table.reloadForPage(page);
  syncHistory(buildPageHref(table.currentPage.value), false);
}

onMounted(async () => {
  const params = readRouteParams(window.location.href);
  q.value = params.get("q") || q.value;
  await showPage(readPageParam(params));
});

async function onSearch(nextQ: string): Promise<void> {
  q.value = nextQ;
  await showPage(1);
}
</script>

<template>
  <div data-membership-sponsors-vue-root>
    <SponsorsTable
      :rows="table.rows.value"
      :count="table.totalRows.value"
      :current-page="table.currentPage.value"
      :page-size="bootstrap.pageSize"
      :q="q"
      :is-loading="table.isLoading.value"
      :error="table.error.value"
      :build-page-href="buildPageHref"
      :load-all-rows="table.loadAll"
      @page-change="showPage"
      @search="onSearch"
    />
  </div>
</template>
