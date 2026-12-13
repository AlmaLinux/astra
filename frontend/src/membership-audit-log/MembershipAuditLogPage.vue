<script setup lang="ts">
import { onMounted, ref } from "vue";

import AuditLogTable from "./components/AuditLogTable.vue";
import { useDataTablesPage } from "../shared/composables/useDataTablesPage";
import { buildRouteUrl, readPageParam, readRouteParams, syncHistory } from "../shared/routeQuery";
import type { AuditLogRow, MembershipAuditLogBootstrap } from "./types";

const props = defineProps<{
  bootstrap: MembershipAuditLogBootstrap;
}>();

const q = ref(props.bootstrap.initialQ);
// The user/organization scope is fixed by the page; only the search and page change.
const scope = { username: props.bootstrap.initialUsername, organization: props.bootstrap.initialOrganization };
const table = useDataTablesPage<AuditLogRow>({
  url: props.bootstrap.apiUrl,
  pageSize: props.bootstrap.pageSize,
  idColumn: "log_id",
  orderName: "created_at",
  orderDir: "desc",
  extraParams: () => ({ q: q.value, ...scope }),
  errorMessage: "Failed to load membership audit log.",
});

function buildPageHref(page: number): string {
  return buildRouteUrl(window.location.pathname, { q: q.value, page, ...scope });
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
  <div data-membership-audit-log-vue-root>
    <AuditLogTable
      :rows="table.rows.value"
      :count="table.totalRows.value"
      :current-page="table.currentPage.value"
      :page-size="bootstrap.pageSize"
      :q="q"
      :is-loading="table.isLoading.value"
      :error="table.error.value"
      :build-page-href="buildPageHref"
      @page-change="showPage"
      @search="onSearch"
    />
  </div>
</template>
