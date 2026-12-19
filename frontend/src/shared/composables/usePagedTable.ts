import { ref, type Ref } from "vue";

import { getJson } from "../http";
import type { PaginationPayload } from "../pagination";
import { useLatestRequest } from "./useLatestRequest";

// The server refuses a larger `page_size` (core.views_utils.MAX_PAGE_SIZE).
const MAX_PAGE_SIZE = 100;

/** A table list API's answer: one page of rows and its position. */
export interface PagedTablePayload<Row> {
  data: Row[];
  pagination: PaginationPayload;
}

export interface PagedTableOptions<Row, Payload extends PagedTablePayload<Row>> {
  url: string;
  pageSize: number;
  // Filters beyond the page window; empty values are left out.
  extraParams?: () => Record<string, string>;
  errorMessage: string;
  initialPage?: number;
  // Reads the table's answer beyond its rows (e.g. filter options).
  onPayload?: (payload: Payload) => void;
}

/** One page of a server-side table served by a `page` / `page_size` list API. */
export function usePagedTable<Row, Payload extends PagedTablePayload<Row> = PagedTablePayload<Row>>(
  options: PagedTableOptions<Row, Payload>,
) {
  const rows = ref([]) as Ref<Row[]>;
  const totalRows = ref(0);
  const currentPage = ref(Math.max(1, options.initialPage ?? 1));
  const { isLoading, error, run } = useLatestRequest();

  function pageUrl(page: number, pageSize: number): string {
    const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
    for (const [name, value] of Object.entries(options.extraParams?.() ?? {})) {
      if (value) {
        params.set(name, value);
      }
    }
    return `${options.url}?${params.toString()}`;
  }

  /** Every row matching the current filters, fetched in pages of the server's largest allowed size. Throws on a failed request. */
  async function loadAll(): Promise<Row[]> {
    const all: Row[] = [];
    let page = 1;
    let numPages = 1;
    while (page <= numPages) {
      const payload = await getJson<Payload>(pageUrl(page, MAX_PAGE_SIZE));
      all.push(...payload.data);
      numPages = payload.pagination.num_pages;
      page += 1;
    }
    return all;
  }

  async function load(): Promise<void> {
    const loaded = await run(
      () => getJson<Payload>(pageUrl(currentPage.value, options.pageSize)),
      (payload) => {
        rows.value = payload.data;
        totalRows.value = payload.pagination.count;
        // The server clamps a page past the end (e.g. after the last row of a page was handled).
        currentPage.value = payload.pagination.page;
        options.onPayload?.(payload);
      },
      options.errorMessage,
    );
    if (!loaded) {
      // Rows of another page under the error would invite bulk actions on the wrong requests.
      rows.value = [];
      totalRows.value = 0;
    }
  }

  async function reloadForPage(page: number): Promise<void> {
    currentPage.value = Math.max(1, page);
    await load();
  }

  return { rows, totalRows, currentPage, isLoading, error, load, loadAll, reloadForPage };
}
