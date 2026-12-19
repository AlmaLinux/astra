import { ref, type Ref } from "vue";

import { getJson } from "../http";
import { useLatestRequest } from "./useLatestRequest";

// The server refuses a larger `length` (core.views_utils.parse_datatables_request_base).
const MAX_PAGE_LENGTH = 100;

export interface DataTablesPayload<Row> {
  records_filtered: number;
  data: Row[];
}

export interface DataTablesPageOptions<Row, Payload extends DataTablesPayload<Row>> {
  url: string;
  pageSize: number;
  // The row id field, sent as the (only) column's data.
  idColumn: string;
  // The server-side ordering, sent as the column's name.
  orderName: string;
  orderDir: "asc" | "desc";
  // Filters beyond the page window; empty values are left out.
  extraParams?: () => Record<string, string>;
  errorMessage: string;
  initialPage?: number;
  // Reads the table's answer beyond its rows (e.g. filter options).
  onPayload?: (payload: Payload) => void;
}

/**
 * One page of a server-side table served by the DataTables-protocol list APIs
 * (`core.views_utils` parses the request), always one column, without the protocol's search.
 */
export function useDataTablesPage<Row, Payload extends DataTablesPayload<Row> = DataTablesPayload<Row>>(
  options: DataTablesPageOptions<Row, Payload>,
) {
  const rows = ref([]) as Ref<Row[]>;
  const totalRows = ref(0);
  const currentPage = ref(Math.max(1, options.initialPage ?? 1));
  const { isLoading, error, run } = useLatestRequest();

  function pageUrl(start: number, length: number): string {
    const params = new URLSearchParams({
      draw: "1",
      start: String(start),
      length: String(length),
      "search[value]": "",
      "search[regex]": "false",
      "order[0][column]": "0",
      "order[0][dir]": options.orderDir,
      "order[0][name]": options.orderName,
      "columns[0][data]": options.idColumn,
      "columns[0][name]": options.orderName,
      "columns[0][searchable]": "true",
      "columns[0][orderable]": "true",
      "columns[0][search][value]": "",
      "columns[0][search][regex]": "false",
    });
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
    let total = 0;
    do {
      const payload = await getJson<Payload>(pageUrl(all.length, MAX_PAGE_LENGTH));
      all.push(...payload.data);
      total = payload.records_filtered;
      // An empty page ends the loop even if the total shrank meanwhile.
      if (payload.data.length === 0) {
        break;
      }
    } while (all.length < total);
    return all;
  }

  async function load(): Promise<void> {
    const loaded = await run(
      () => getJson<Payload>(pageUrl((currentPage.value - 1) * options.pageSize, options.pageSize)),
      (payload) => {
        rows.value = payload.data;
        totalRows.value = payload.records_filtered;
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
