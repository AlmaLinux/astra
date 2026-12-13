import { ref, type Ref } from "vue";

import { getJson } from "../http";
import { useLatestRequest } from "./useLatestRequest";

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

  async function load(): Promise<void> {
    const params = new URLSearchParams({
      draw: "1",
      start: String((currentPage.value - 1) * options.pageSize),
      length: String(options.pageSize),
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

    const loaded = await run(
      () => getJson<Payload>(`${options.url}?${params.toString()}`),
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

  return { rows, totalRows, currentPage, isLoading, error, load, reloadForPage };
}
