import { afterEach, describe, expect, it, vi } from "vitest";

import { usePagedTable } from "../composables/usePagedTable";

// Serves `total` rows the way the paginated table APIs do (`core.api_pagination.paginate`).
function stubTableApi(total: number) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const params = new URL(String(input), "http://localhost").searchParams;
    const pageSize = Number(params.get("page_size"));
    const numPages = Math.max(1, Math.ceil(total / pageSize));
    // The server clamps a page past the end to the last one.
    const page = Math.min(Number(params.get("page") ?? "1"), numPages);
    const first = (page - 1) * pageSize;
    const data = Array.from({ length: Math.min(pageSize, total - first) }, (_, index) => ({ id: first + index + 1 }));
    return new Response(JSON.stringify({ data, pagination: { count: total, page, num_pages: numPages, page_size: pageSize } }));
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function searchParamsOf(call: unknown[]): URLSearchParams {
  return new URL(String(call[0]), "http://localhost").searchParams;
}

describe("usePagedTable", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("asks for one page with page, page_size and the non-empty filters only", async () => {
    const fetchMock = stubTableApi(60);
    const table = usePagedTable<{ id: number }>({
      url: "/api/v1/things",
      pageSize: 25,
      extraParams: () => ({ q: "gold", empty: "" }),
      errorMessage: "Failed to load things.",
    });

    await table.reloadForPage(2);

    const params = searchParamsOf(fetchMock.mock.calls[0]);
    expect(Object.fromEntries(params)).toEqual({ page: "2", page_size: "25", q: "gold" });
    expect(table.rows.value).toHaveLength(25);
    expect(table.totalRows.value).toBe(60);
    expect(table.currentPage.value).toBe(2);
  });

  it("follows the page the server served when the requested one was past the end", async () => {
    stubTableApi(30);
    const table = usePagedTable<{ id: number }>({
      url: "/api/v1/things",
      pageSize: 25,
      errorMessage: "Failed to load things.",
    });

    await table.reloadForPage(9);

    expect(table.currentPage.value).toBe(2);
    expect(table.rows.value).toHaveLength(5);
  });

  it("loadAll fetches every page of the largest allowed size", async () => {
    const fetchMock = stubTableApi(230);
    const table = usePagedTable<{ id: number }>({
      url: "/api/v1/things",
      pageSize: 25,
      extraParams: () => ({ q: "gold" }),
      errorMessage: "Failed to load things.",
    });

    const all = await table.loadAll();

    expect(all).toHaveLength(230);
    expect(all[229]).toEqual({ id: 230 });
    const params = fetchMock.mock.calls.map(searchParamsOf);
    expect(params.map((entry) => entry.get("page"))).toEqual(["1", "2", "3"]);
    expect(params.every((entry) => entry.get("page_size") === "100" && entry.get("q") === "gold")).toBe(true);
  });

  it("clears the rows when a page fails to load", async () => {
    stubTableApi(30);
    const table = usePagedTable<{ id: number }>({
      url: "/api/v1/things",
      pageSize: 25,
      errorMessage: "Failed to load things.",
    });
    await table.reloadForPage(1);
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 500 })));

    await table.load();

    expect(table.rows.value).toEqual([]);
    expect(table.totalRows.value).toBe(0);
    expect(table.error.value).toBe("Failed to load things.");
  });
});
