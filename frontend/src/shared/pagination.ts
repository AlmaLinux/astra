/** The page position an /api/v1 list returns (core.api_pagination.paginate). */
export interface PaginationPayload {
  count: number;
  page: number;
  num_pages: number;
  page_size: number;
}

export interface PageWindow {
  pageNumbers: number[];
  showFirst: boolean;
  showLast: boolean;
}

/** Every page up to 10 pages; beyond that, two pages either side of `page` plus first/last links. */
export function pageWindow(page: number, numPages: number): PageWindow {
  const start = numPages <= 10 ? 1 : Math.max(1, page - 2);
  const end = numPages <= 10 ? numPages : Math.min(numPages, page + 2);
  const pageNumbers: number[] = [];
  for (let pageNumber = start; pageNumber <= end; pageNumber += 1) {
    pageNumbers.push(pageNumber);
  }
  return { pageNumbers, showFirst: start > 1, showLast: end < numPages };
}
