// List pages keep their state (search terms, page numbers) in the page URL's query string, so
// links, reloads and the back button restore it. These helpers read and write that state.

// Lets `new URL` parse the relative URLs the pages pass in; only path and query are kept.
const BASE_URL = "https://example.test";

export function readRouteParams(currentUrl: string): URLSearchParams {
  return new URL(currentUrl, BASE_URL).searchParams;
}

/** A 1-based page number from the query; anything missing or invalid is page 1. */
export function readPageParam(params: URLSearchParams, name = "page"): number {
  const page = Number.parseInt(params.get(name) || "1", 10);
  return Number.isNaN(page) || page < 1 ? 1 : page;
}

/**
 * `pathname?query` for the given values. Values at their default (an empty string, page 1, or
 * the value in `defaults`) are left out so URLs stay short. Starting from `currentUrl` keeps
 * query parameters the caller does not manage.
 */
export function buildRouteUrl(
  pathname: string,
  values: Record<string, string | number>,
  options: { defaults?: Record<string, string | number>; currentUrl?: string } = {},
): string {
  const url = new URL(options.currentUrl || pathname, BASE_URL);
  for (const [name, value] of Object.entries(values)) {
    const isDefault = value === "" || (typeof value === "number" && value <= 1) || value === options.defaults?.[name];
    if (isDefault) {
      url.searchParams.delete(name);
    } else {
      url.searchParams.set(name, String(value));
    }
  }
  return `${url.pathname}${url.search}`;
}

/** The query string (with its `?`, or empty) of a URL built by `buildRouteUrl`. */
export function routeQuery(routeUrl: string): string {
  const index = routeUrl.indexOf("?");
  return index === -1 ? "" : routeUrl.slice(index);
}

/** Record `url` in the browser history: a new entry for user navigation, a replacement otherwise. */
export function syncHistory(url: string, push: boolean): void {
  if (push) {
    window.history.pushState(null, "", url);
  } else {
    window.history.replaceState(null, "", url);
  }
}
