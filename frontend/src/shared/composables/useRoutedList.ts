import { onBeforeUnmount, onMounted } from "vue";

import { getJson } from "../http";
import { buildRouteUrl, readRouteParams, routeQuery, syncHistory } from "../routeQuery";
import { useLatestRequest } from "./useLatestRequest";

type RouteValues = Record<string, string | number>;

export interface RouteStateOptions {
  // The page's state as URL query values (`buildRouteUrl` leaves the defaults out).
  routeValues: () => RouteValues;
  // Restores that state from the URL's query, on mount and on back/forward.
  applyRoute: (params: URLSearchParams) => void;
  // Loads the page for the current state; `pushState` is true for user navigation.
  load: (pushState: boolean) => Promise<unknown>;
}

/** A page that keeps its state in its URL query, so links, reloads and back/forward restore it. */
export function useRouteState(options: RouteStateOptions) {
  function routeUrl(overrides: RouteValues = {}): string {
    return buildRouteUrl(window.location.pathname, { ...options.routeValues(), ...overrides });
  }

  async function restoreAndLoad(): Promise<void> {
    options.applyRoute(readRouteParams(window.location.href));
    await options.load(false);
  }

  function onPopState(): void {
    void restoreAndLoad();
  }

  onMounted(async () => {
    window.addEventListener("popstate", onPopState);
    await restoreAndLoad();
  });
  onBeforeUnmount(() => window.removeEventListener("popstate", onPopState));

  return { routeUrl };
}

export interface RoutedListOptions<Payload> extends Omit<RouteStateOptions, "load"> {
  // The list's /api/v1 endpoint; it takes the page's URL query as is.
  apiUrl: string;
  onPayload: (payload: Payload) => void;
  errorMessage: string;
}

/** A routed page served by one list endpoint. */
export function useRoutedList<Payload>(options: RoutedListOptions<Payload>) {
  const { isLoading, error, run } = useLatestRequest();
  const { routeUrl } = useRouteState({ ...options, load });

  async function load(pushState: boolean): Promise<boolean> {
    return run(
      () => getJson<Payload>(`${options.apiUrl}${routeQuery(routeUrl())}`),
      (payload) => {
        options.onPayload(payload);
        // After the payload, so the URL records the page the server actually served.
        syncHistory(routeUrl(), pushState);
      },
      options.errorMessage,
    );
  }

  return { isLoading, error, routeUrl, load };
}
