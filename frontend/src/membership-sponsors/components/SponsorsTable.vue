<script setup lang="ts">
import { computed, ref } from "vue";

import { copyToClipboard } from "../../shared/clipboard";
import SearchInput from "../../shared/components/SearchInput.vue";
import TableBase from "../../shared/components/TableBase.vue";
import { csvLine } from "../../shared/csv";
import { formatDateInputValue, formatUtcDate } from "../../shared/dateFormatting";
import { formatUsd } from "../../shared/membershipPresentation";
import { plural } from "../../shared/plural";
import { organizationDetailUrl, userProfileUrl } from "../../shared/urlTemplates";
import { userLabel } from "../../shared/userLabel";
import type { SponsorRow } from "../types";

const props = defineProps<{
  rows: SponsorRow[];
  count: number;
  currentPage: number;
  pageSize: number;
  q: string;
  isLoading: boolean;
  error: string;
  buildPageHref: (pageNumber: number) => string;
  // Every sponsor matching the search, so exports aren't limited to the visible page.
  loadAllRows: () => Promise<SponsorRow[]>;
}>();

const emit = defineEmits<{
  (event: "page-change", value: number): void;
  (event: "search", value: string): void;
}>();

const searchText = ref(props.q);
const exportError = ref("");

interface ColumnState {
  key: "organization" | "representative" | "sponsorship_level" | "dues" | "expires";
  label: string;
  visible: boolean;
}

const columnState = ref<ColumnState[]>([
  { key: "organization", label: "Organization", visible: true },
  { key: "representative", label: "Representative", visible: true },
  { key: "sponsorship_level", label: "Sponsorship Level", visible: true },
  { key: "dues", label: "Dues", visible: true },
  { key: "expires", label: "Expires", visible: true },
]);

const columns = computed(() => {
  return columnState.value
    .filter((column) => column.visible)
    .map((column) => {
      if (column.key === "expires") {
        return { key: column.key, label: column.label, width: "1%", noWrap: true };
      }
      return { key: column.key, label: column.label };
    });
});

function rowId(row: unknown): string | number {
  return (row as SponsorRow).membership_id;
}

function asRow(row: unknown): SponsorRow {
  return row as SponsorRow;
}

// The page and the CSV differ only in the date: spreadsheets sort and parse the ISO day.
function expiresText(row: SponsorRow, formatDate: (value: string) => string): string {
  return `${formatDate(row.expires_at)} (${row.days_left} ${plural(row.days_left, "day")} left)`;
}

function representativeHref(row: SponsorRow): string {
  if (!row.representative.username) {
    return "";
  }
  return userProfileUrl(row.representative.username);
}

function submitSearch(): void {
  emit("search", searchText.value.trim());
}

function toggleColumn(key: ColumnState["key"]): void {
  for (const column of columnState.value) {
    if (column.key === key) {
      column.visible = !column.visible;
      break;
    }
  }
}

function buildCsv(rows: SponsorRow[]): string {
  const visibleColumns = columnState.value.filter((column) => column.visible);
  // The dues cell splits in two so spreadsheets get the amount as a plain number.
  const labels = visibleColumns.flatMap((column) => {
    return column.key === "dues" ? ["Amount (USD)", "Amount Adjustment Reason"] : [column.label];
  });
  const lines = rows.map((row) => {
    const values = visibleColumns.flatMap((column): Array<string | number> => {
      if (column.key === "organization") {
        return [row.organization.name];
      }
      if (column.key === "representative") {
        // Empty rather than a "-" placeholder, which the formula guard would turn into "'-".
        return [userLabel(row.representative.username, row.representative.full_name)];
      }
      if (column.key === "sponsorship_level") {
        return [row.sponsorship_level];
      }
      if (column.key === "dues") {
        return [row.dues_usd, row.dues_reason ?? ""];
      }
      return [expiresText(row, formatDateInputValue)];
    });
    return csvLine(values);
  });
  return [csvLine(labels), ...lines].join("\n");
}

// Both exports cover every sponsor matching the search; an export of the visible page alone
// would look complete while silently leaving rows out.
async function buildFullCsv(): Promise<string | null> {
  exportError.value = "";
  try {
    return buildCsv(await props.loadAllRows());
  } catch {
    exportError.value = "Could not load all sponsors for the export. Please try again.";
    return null;
  }
}

function download(filename: string, content: string, mimeType: string): void {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  URL.revokeObjectURL(url);
}

async function copyRows(): Promise<void> {
  const csv = await buildFullCsv();
  if (csv !== null && !(await copyToClipboard(csv))) {
    exportError.value = "Could not copy to the clipboard. Select the text and copy it manually.";
  }
}

async function exportCsv(): Promise<void> {
  const csv = await buildFullCsv();
  if (csv !== null) {
    download("sponsors.csv", csv, "text/csv;charset=utf-8");
  }
}

function printTable(): void {
  window.print();
}

defineSlots<{
  "header-tools"(): any;
  "header-meta"(): any;
  "row-cells"(props: { row: unknown }): any;
}>();
</script>

<template>
  <TableBase
    :rows="rows"
    :count="count"
    :current-page="currentPage"
    :is-loading="isLoading"
    :error="error"
    loading-message="Loading sponsors..."
    checkbox-class="sponsors-checkbox"
    :columns="columns"
    :page-size="pageSize"
    :get-row-id="rowId"
    pagination-aria-label="Sponsors pagination"
    :build-page-href="buildPageHref"
    empty-message="No active sponsors found."
    :show-selection="false"
    @page-change="emit('page-change', $event)"
  >
    <template #header-tools>
      <div class="btn-group btn-group-sm" role="group" aria-label="Sponsors export controls">
        <button data-export-copy type="button" class="btn btn-outline-secondary" title="Copy" @click="copyRows">Copy</button>
        <button data-export-csv type="button" class="btn btn-outline-secondary" title="CSV" @click="exportCsv">CSV</button>
        <button data-export-print type="button" class="btn btn-outline-secondary" title="Print" @click="printTable">Print</button>
      </div>
      <span v-if="exportError" class="small text-danger ms-2" role="alert">{{ exportError }}</span>
      <div class="dropdown d-inline-block ms-2">
        <button
          data-colvis-toggle
          class="btn btn-outline-secondary btn-sm dropdown-toggle"
          type="button"
          data-bs-toggle="dropdown"
          aria-haspopup="true"
          aria-expanded="false"
          title="Column visibility"
        >Columns</button>
        <div class="dropdown-menu p-2" style="min-width: 220px;">
          <div v-for="column in columnState" :key="column.key" class="form-check">
            <input
              :id="`sponsors-col-${column.key}`"
              class="form-check-input"
              type="checkbox"
              :checked="column.visible"
              @change="toggleColumn(column.key)"
            >
            <label class="form-check-label" :for="`sponsors-col-${column.key}`">{{ column.label }}</label>
          </div>
        </div>
      </div>
    </template>

    <template #header-meta>
      <SearchInput
        v-model="searchText"
        data-sponsors-search-form
        name="q"
        width="260px"
        label="Search sponsors"
        submit-title="Search sponsors"
        @submit="submitSearch"
      />
    </template>

    <template #row-cells="{ row }">
      <td v-if="columnState.find((item) => item.key === 'organization')?.visible">
        <a :href="organizationDetailUrl(asRow(row).organization.id)">{{ asRow(row).organization.name }}</a>
      </td>
      <td v-if="columnState.find((item) => item.key === 'representative')?.visible">
        <template v-if="asRow(row).representative.username">
          <a :href="representativeHref(asRow(row))">{{ userLabel(asRow(row).representative.username, asRow(row).representative.full_name) }}</a>
        </template>
        <template v-else>-</template>
      </td>
      <td v-if="columnState.find((item) => item.key === 'sponsorship_level')?.visible">
        {{ asRow(row).sponsorship_level }}
      </td>
      <td v-if="columnState.find((item) => item.key === 'dues')?.visible" data-sponsor-dues>
        {{ formatUsd(asRow(row).dues_usd) }}
        <div v-if="asRow(row).dues_reason" class="small text-muted" data-sponsor-dues-reason>{{ asRow(row).dues_reason }}</div>
      </td>
      <td
        v-if="columnState.find((item) => item.key === 'expires')?.visible"
        class="text-nowrap"
        style="width: 1%;"
      >
        <span v-if="asRow(row).is_expiring_soon" class="text-danger">{{ expiresText(asRow(row), formatUtcDate) }}</span>
        <template v-else>{{ expiresText(asRow(row), formatUtcDate) }}</template>
      </td>
    </template>
  </TableBase>
</template>
