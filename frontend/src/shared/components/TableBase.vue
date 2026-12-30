<script setup lang="ts">
import { computed, useSlots } from "vue";

import { useBulkSelection } from "../composables/useBulkSelection";
import { vStackedTable } from "../stackedTable";
import BulkActionForm, { type BulkActionOption } from "./BulkActionForm.vue";
import PaginationNav from "./PaginationNav.vue";

export interface ColumnDef {
  key: string;
  label: string;
  width?: string;
  noWrap?: boolean;
  align?: "left" | "center" | "right";
  // A heading for screen readers only, e.g. over a column of buttons.
  hideLabel?: boolean;
}

export interface BulkSubmitPayload {
  action: string;
  selectedIds: string[];
  scope?: string;
}

const props = withDefaults(defineProps<{
  rows: readonly unknown[];
  count: number;
  currentPage: number;
  pageSize: number;
  isLoading: boolean;
  error: string | null;
  loadingMessage?: string;
  checkboxClass: string;
  selectAllAriaLabel?: string;
  columns: ColumnDef[];
  emptyMessage?: string;
  getRowId: (row: unknown) => string | number;
  paginationAriaLabel: string;
  buildPageHref: (pageNumber: number) => string;
  bulkActions?: BulkActionOption[];
  bulkActionPlaceholder?: string;
  bulkSubmitTitle?: string;
  bulkFormId?: string;
  bulkScope?: string;
  bulkError?: string;
  bulkValidationMessage?: string;
  bulkSubmitting?: boolean;
  headerError?: string;
  headerSuccess?: string;
  showSelection?: boolean;
  // Show each row as a block on a phone (see stackedTable.ts).
  stacked?: boolean;
}>(), {
  showSelection: true,
  stacked: false,
});

const emit = defineEmits<{
  (event: "page-change", value: number): void;
  (event: "bulk-submit", payload: BulkSubmitPayload): void;
}>();

const slots = useSlots();

const {
  selectedIds, selectedAction, validationError, allSelected, blockedReason, pagination,
  rowId: rowIdString, changePage: onPageChange, submit: submitBulkAction,
} = useBulkSelection({
  rows: () => props.rows,
  getRowId: (row) => props.getRowId(row),
  count: () => props.count,
  currentPage: () => props.currentPage,
  pageSize: () => props.pageSize,
  submitting: () => props.bulkSubmitting,
  validationMessage: () => props.bulkValidationMessage,
  onPageChange: (page) => emit("page-change", page),
  onSubmit: (action, ids) => emit("bulk-submit", { action, scope: props.bulkScope, selectedIds: ids }),
});

const showSelection = computed(() => props.showSelection);
const colspan = computed(() => props.columns.length + (showSelection.value ? 1 : 0));
const hasBulkActions = computed(() => (props.bulkActions?.length || 0) > 0);
const selectAllAriaLabel = computed(() => props.selectAllAriaLabel || "Select all rows");
const effectiveBulkError = computed(() => props.bulkError || validationError.value);
const showFooter = computed(() => props.count > 0 || Boolean(slots["footer-meta"]));

function alignClass(col: ColumnDef): string {
  if (col.align === "center") {
    return "text-center";
  }
  if (col.align === "right") {
    return "text-end";
  }
  return "";
}

// Every slot but the row cells is optional (the template has fallbacks or hides the area).
defineSlots<{
  // Tabs above the table, in the card's header.
  "tabs"?(): any;
  "header-tools"?(): any;
  "header-meta"?(): any;
  "row-cells"(props: { row: unknown }): any;
  "empty-state"?(): any;
  "footer-meta"?(props: { selectedCount: number }): any;
}>();
</script>

<template>
  <div class="card">
    <div v-if="slots.tabs" class="card-header border-bottom-0 pb-0">
      <slot name="tabs" />
    </div>
    <div class="card-header">
        <div class="d-flex align-items-center justify-content-between flex-wrap" style="gap: 0.5rem;">
          <div class="d-flex align-items-center flex-wrap" style="gap: 0.5rem;">
            <BulkActionForm
              v-if="hasBulkActions"
              v-model:action="selectedAction"
              :actions="bulkActions!"
              :selected-ids="selectedIds"
              :blocked-reason="blockedReason"
              :busy="bulkSubmitting"
              :placeholder="bulkActionPlaceholder"
              :submit-title="bulkSubmitTitle"
              :form-id="bulkFormId"
              :scope="bulkScope"
              @submit="submitBulkAction"
            />
            <div v-if="effectiveBulkError" class="small text-danger">{{ effectiveBulkError }}</div>
            <div v-if="headerError" class="small text-danger">{{ headerError }}</div>
            <div v-if="headerSuccess" class="small text-success">{{ headerSuccess }}</div>
            <slot name="header-tools" />
          </div>
          <slot name="header-meta">
            <div class="text-muted">{{ count }}</div>
          </slot>
        </div>
      </div>

      <div class="card-body p-0">
        <div class="table-responsive">
          <table v-stacked-table="stacked" class="table table-striped mb-0 w-100">
            <thead>
              <tr>
                <th v-if="showSelection" style="width: 40px;" class="text-center stack-select">
                  <label class="d-inline-flex align-items-center gap-2 m-0">
                    <input v-model="allSelected" type="checkbox" :class="checkboxClass" :aria-label="selectAllAriaLabel">
                    <span v-if="stacked" class="d-md-none fw-normal">Select all</span>
                  </label>
                </th>
                <th
                  v-for="col in columns"
                  :key="col.key"
                  :style="col.width ? `width: ${col.width}` : undefined"
                  :class="[col.noWrap ? 'text-nowrap' : '', alignClass(col)]"
                >
                  <span v-if="col.hideLabel" class="visually-hidden">{{ col.label }}</span>
                  <template v-else>{{ col.label }}</template>
                </th>
              </tr>
            </thead>

            <tbody>
              <tr v-if="error">
                <td :colspan="colspan" class="p-3 text-muted">{{ error }}</td>
              </tr>
              <tr v-else-if="isLoading">
                <td :colspan="colspan" class="p-3 text-muted">{{ loadingMessage || 'Loading...' }}</td>
              </tr>
              <tr v-else-if="rows.length === 0">
                <td :colspan="colspan" class="p-3 text-muted">
                  <slot name="empty-state">{{ emptyMessage || 'No items.' }}</slot>
                </td>
              </tr>

              <template v-for="row in rows" :key="rowIdString(row)">
                <tr>
                  <td v-if="showSelection" class="text-center align-top stack-select">
                    <input
                      v-model="selectedIds"
                      :class="checkboxClass"
                      type="checkbox"
                      name="selected"
                      :value="rowIdString(row)"
                      :aria-label="`Select row ${rowIdString(row)}`"
                    >
                  </td>
                  <slot name="row-cells" :row="row" />
                </tr>
              </template>
            </tbody>
          </table>
        </div>

        <PaginationNav
          v-if="showFooter"
          class="border-top p-2"
          :pagination="pagination"
          :build-page-href="buildPageHref"
          :aria-label="paginationAriaLabel"
          @page-change="onPageChange"
        >
          <slot name="footer-meta" :selected-count="selectedIds.length" />
        </PaginationNav>
      </div>
    </div>
</template>
