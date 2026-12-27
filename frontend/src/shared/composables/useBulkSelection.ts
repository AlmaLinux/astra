import { computed, ref, watch } from "vue";

import type { PaginationPayload } from "../pagination";

export interface BulkSelectionOptions {
  // The rows of the page on screen; only these can be selected.
  rows: () => readonly unknown[];
  getRowId: (row: unknown) => string | number;
  count: () => number;
  currentPage: () => number;
  pageSize: () => number;
  submitting: () => boolean | undefined;
  validationMessage?: () => string | undefined;
  onPageChange: (page: number) => void;
  onSubmit: (action: string, selectedIds: string[]) => void;
}

/** The selection, bulk action and paging state of one server-paged list. */
export function useBulkSelection(options: BulkSelectionOptions) {
  const selectedIds = ref<string[]>([]);
  const selectedAction = ref("");
  const validationError = ref("");

  function rowId(row: unknown): string {
    return String(options.getRowId(row));
  }

  watch(
    options.rows,
    (rows) => {
      const validIds = new Set(rows.map(rowId));
      selectedIds.value = selectedIds.value.filter((selectedId) => validIds.has(selectedId));
    },
    { deep: true },
  );

  watch(
    [selectedAction, selectedIds],
    () => {
      validationError.value = "";
    },
    { deep: true },
  );

  const allSelected = computed({
    get: () => options.rows().length > 0 && options.rows().every((row) => selectedIds.value.includes(rowId(row))),
    set: (value: boolean) => {
      selectedIds.value = value ? options.rows().map(rowId) : [];
    },
  });

  const blockedReason = computed(() => {
    if (selectedIds.value.length === 0) {
      return "Select one or more rows first.";
    }
    return selectedAction.value ? "" : "Choose a bulk action first.";
  });

  const pagination = computed<PaginationPayload>(() => ({
    count: options.count(),
    page: options.currentPage(),
    num_pages: Math.max(1, Math.ceil(options.count() / options.pageSize())),
    page_size: options.pageSize(),
  }));

  // A bulk action must never reach rows that are no longer on screen.
  function changePage(page: number): void {
    selectedIds.value = [];
    options.onPageChange(page);
  }

  function submit(): void {
    if (!selectedAction.value || selectedIds.value.length === 0) {
      validationError.value = options.validationMessage?.() || "Please select an action and at least one row.";
      return;
    }
    if (options.submitting()) {
      return;
    }
    validationError.value = "";
    options.onSubmit(selectedAction.value, [...selectedIds.value]);
  }

  return { selectedIds, selectedAction, validationError, allSelected, blockedReason, pagination, rowId, changePage, submit };
}
