<script setup lang="ts">
import { computed, ref, useSlots, watch } from "vue";

import type { PaginationPayload } from "../pagination";
import GuardedButton from "./GuardedButton.vue";
import PaginationNav from "./PaginationNav.vue";

export interface ColumnDef {
  key: string;
  label: string;
  width?: string;
  noWrap?: boolean;
  align?: "left" | "center" | "right";
}

export interface BulkActionOption {
  value: string;
  label: string;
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
}>(), {
  showSelection: true,
});

const emit = defineEmits<{
  (event: "page-change", value: number): void;
  (event: "bulk-submit", payload: BulkSubmitPayload): void;
}>();

const selectedIds = ref<string[]>([]);
const selectedAction = ref("");
const localBulkError = ref("");
const slots = useSlots();

const showSelection = computed(() => props.showSelection);
const colspan = computed(() => props.columns.length + (showSelection.value ? 1 : 0));
const hasBulkActions = computed(() => (props.bulkActions?.length || 0) > 0);
const bulkActionPlaceholder = computed(() => props.bulkActionPlaceholder || "Bulk action…");
const bulkSubmitTitle = computed(() => props.bulkSubmitTitle || "Apply selected action to checked rows");

const bulkBlockedReason = computed(() => {
  if (selectedIds.value.length === 0) {
    return "Select one or more rows first.";
  }
  return selectedAction.value ? "" : "Choose a bulk action first.";
});
const selectAllAriaLabel = computed(() => props.selectAllAriaLabel || "Select all rows");
const effectiveBulkError = computed(() => props.bulkError || localBulkError.value);
const pagination = computed<PaginationPayload>(() => ({
  count: props.count,
  page: props.currentPage,
  num_pages: Math.max(1, Math.ceil(props.count / props.pageSize)),
  page_size: props.pageSize,
}));
const showFooter = computed(() => props.count > 0 || Boolean(slots["footer-meta"]));

function rowIdString(row: unknown): string {
  return String(props.getRowId(row));
}

watch(
  () => props.rows,
  (rows) => {
    const validIds = new Set(rows.map((row) => rowIdString(row)));
    selectedIds.value = selectedIds.value.filter((selectedId) => validIds.has(selectedId));
  },
  { deep: true },
);

watch(selectedAction, () => {
  if (localBulkError.value) {
    localBulkError.value = "";
  }
});

watch(
  selectedIds,
  () => {
    if (localBulkError.value) {
      localBulkError.value = "";
    }
  },
  { deep: true },
);

const allSelected = computed({
  get: () => props.rows.length > 0 && props.rows.every((row) => selectedIds.value.includes(rowIdString(row))),
  set: (value: boolean) => {
    if (value) {
      selectedIds.value = props.rows.map((row) => rowIdString(row));
      return;
    }
    selectedIds.value = [];
  },
});

function onPageChange(pageNumber: number): void {
  selectedIds.value = [];
  emit("page-change", pageNumber);
}

function submitBulkAction(): void {
  if (!selectedAction.value || selectedIds.value.length === 0 || props.bulkSubmitting) {
    if (!selectedAction.value || selectedIds.value.length === 0) {
      localBulkError.value = props.bulkValidationMessage || "Please select an action and at least one row.";
    }
    return;
  }

  localBulkError.value = "";
  emit("bulk-submit", {
    action: selectedAction.value,
    scope: props.bulkScope,
    selectedIds: [...selectedIds.value],
  });
}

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
  "header-tools"?(): any;
  "header-meta"?(): any;
  "row-cells"(props: { row: unknown }): any;
  "empty-state"?(): any;
  "footer-meta"?(props: { selectedCount: number }): any;
}>();
</script>

<template>
  <div class="card">
    <div class="card-header">
        <div class="d-flex align-items-center justify-content-between flex-wrap" style="gap: 0.5rem;">
          <div class="d-flex align-items-center flex-wrap" style="gap: 0.5rem;">
            <form
              v-if="hasBulkActions"
              :id="bulkFormId"
              class="d-flex flex-wrap align-items-center gap-2"
              @submit.prevent="submitBulkAction"
            >
              <input v-if="bulkScope" type="hidden" name="bulk_scope" :value="bulkScope">
              <div class="input-group input-group-sm w-auto">
                <select v-model="selectedAction" name="bulk_action" class="form-select form-select-sm" aria-label="Bulk action">
                  <option value="">{{ bulkActionPlaceholder }}</option>
                  <option v-for="option in bulkActions" :key="option.value" :value="option.value">{{ option.label }}</option>
                </select>
                <GuardedButton
                  type="submit"
                  class="btn btn-outline-secondary"
                  wrapper-class="d-flex"
                  :blocked-reason="bulkBlockedReason"
                  :busy="bulkSubmitting"
                  :title="bulkSubmitTitle"
                >Apply</GuardedButton>
              </div>
              <input v-for="rowId in selectedIds" :key="rowId" type="hidden" name="selected" :value="rowId">
            </form>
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
          <table class="table table-striped mb-0 w-100">
            <thead>
              <tr>
                <th v-if="showSelection" style="width: 40px;" class="text-center">
                  <input v-model="allSelected" type="checkbox" :class="checkboxClass" :aria-label="selectAllAriaLabel">
                </th>
                <th
                  v-for="col in columns"
                  :key="col.key"
                  :style="col.width ? `width: ${col.width}` : undefined"
                  :class="[col.noWrap ? 'text-nowrap' : '', alignClass(col)]"
                >
                  {{ col.label }}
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
                  <td v-if="showSelection" class="text-center align-top">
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
