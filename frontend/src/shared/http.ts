import { readCsrfToken } from "./csrf";
import { leavePage } from "./leaving";
import { loginUrl } from "./urlTemplates";

/**
 * The JSON contract of the /api/v1/ mutation endpoints: `{ok: true, ...data}` on success,
 * `{ok: false, error?, errors?}` on failure. `errors` maps form field names (`__all__` for
 * form-wide errors) to messages.
 */
export interface ApiFormResult<T> {
  ok: boolean;
  data: T | null;
  error: string;
  errors: Record<string, string[]>;
}

type ApiFormPayload = { ok?: boolean; error?: string; errors?: Record<string, string[]> };

/** A non-2xx answer from `getJson`, carrying the parsed JSON error payload when there was one. */
export class HttpError extends Error {
  constructor(
    readonly status: number,
    readonly payload: unknown,
  ) {
    super(`HTTP ${status}`);
  }
}

/**
 * A 429 or 503 without a JSON body comes from Cloudflare, the proxy or an overloaded app, so ask
 * the user to wait: "try again" would add to the load.
 */
function bareFallback(status: number, payload: unknown, fallback: string): string {
  return payload === null && (status === 429 || status === 503)
    ? "The site is busy or you've made too many requests. Please wait a minute and try again."
    : fallback;
}

/**
 * A failure payload's `error` message. Takes the payload or what `getJson` threw; anything
 * else (e.g. a network error) gives `fallback`.
 */
export function errorMessage(failure: unknown, fallback: string): string {
  if (failure instanceof HttpError) {
    return errorMessage(failure.payload, bareFallback(failure.status, failure.payload, fallback));
  }
  if (failure !== null && typeof failure === "object" && !(failure instanceof Error)) {
    const { error } = failure as { error?: unknown };
    if (typeof error === "string" && error) {
      return error;
    }
  }
  return fallback;
}

/**
 * An API answered 403 "Authentication required." (core/middleware.py): the session expired, which
 * no page can recover from, so every page lands on the login form and returns here afterwards.
 * The login pages are skipped because their own API calls are anonymous.
 */
function redirectToLoginIfSessionExpired(status: number, payload: unknown): void {
  if (status !== 403 || errorMessage(payload, "") !== "Authentication required.") {
    return;
  }
  const login = loginUrl();
  if (window.location.pathname.startsWith(login)) {
    return;
  }
  const next = new URLSearchParams({ next: `${window.location.pathname}${window.location.search}` });
  // Without a question, unsaved changes or not: nothing here can be saved any more.
  leavePage(`${login}?${next}`);
}

/** GET a JSON API; a non-2xx answer throws `HttpError`, network and parse failures throw as-is. */
export async function getJson<T>(url: string): Promise<T> {
  const response = await fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    redirectToLoginIfSessionExpired(response.status, payload);
    throw new HttpError(response.status, payload);
  }
  return (await response.json()) as T;
}

async function send<T>(
  method: "POST" | "PUT",
  url: string,
  body: BodyInit | undefined,
  headers: Record<string, string>,
  fallbackError: string,
): Promise<ApiFormResult<T>> {
  // The CSRF token must not leak to another origin, whatever URL a caller was handed.
  if (new URL(url, window.location.href).origin !== new URL(window.location.href).origin) {
    return { ok: false, data: null, error: fallbackError, errors: {} };
  }
  let response: Response;
  let payload: (T & ApiFormPayload) | null;
  try {
    response = await fetch(url, {
      method,
      body,
      headers: { Accept: "application/json", "X-CSRFToken": readCsrfToken(), ...headers },
      credentials: "same-origin",
    });
    payload = await (response.json() as Promise<T & ApiFormPayload>).catch(() => null);
  } catch {
    return { ok: false, data: null, error: fallbackError, errors: {} };
  }

  if (response.ok && payload !== null && payload.ok !== false) {
    return { ok: true, data: payload, error: "", errors: {} };
  }
  redirectToLoginIfSessionExpired(response.status, payload);
  const fieldErrors = payload?.errors ?? null;
  return {
    ok: false,
    data: payload,
    // Field errors already explain a rejection, so the fallback is only for bare failures.
    error: fieldErrors ? (payload?.error ?? "") : errorMessage(payload, bareFallback(response.status, payload, fallbackError)),
    errors: fieldErrors ?? {},
  };
}

export function postForm<T = Record<string, unknown>>(
  url: string,
  body: FormData | URLSearchParams,
  fallbackError = "Something went wrong. Please try again.",
): Promise<ApiFormResult<T>> {
  return send<T>("POST", url, body, {}, fallbackError);
}

/**
 * POST (or PUT) `body` JSON-encoded, or an empty body when it is undefined; same result contract
 * as `postForm`.
 */
export function postJson<T = Record<string, unknown>>(
  url: string,
  body: unknown,
  fallbackError = "Something went wrong. Please try again.",
  method: "POST" | "PUT" = "POST",
  // Overrides the defaults, e.g. a page-provided `X-CSRFToken` when there is no CSRF cookie yet.
  headers: Record<string, string> = {},
): Promise<ApiFormResult<T>> {
  if (body === undefined) {
    return send<T>(method, url, undefined, headers, fallbackError);
  }
  return send<T>(method, url, JSON.stringify(body), { "Content-Type": "application/json", ...headers }, fallbackError);
}

interface RefusableField {
  name: string;
  errors: string[];
  id?: string;
  widget?: string;
}

// Hidden inputs, and controls in a part the page has withdrawn. Closed tabs and collapsed sections
// don't count: they are closed by class, and the user can open them.
function isOutOfView(field: RefusableField): boolean {
  const control = field.id ? document.getElementById(field.id) : null;
  return field.widget === "hidden" || Boolean(control?.closest('[hidden], [style*="display: none"]'));
}

/**
 * Put an API rejection's errors on a server-described form's fields. Returns what to show above the
 * form: the form-wide errors and those no field on view can show.
 */
export function applyFieldErrors(fields: RefusableField[], errors: Record<string, string[]>): string[] {
  const unseen = new Map(Object.entries(errors));
  unseen.delete("__all__");
  for (const field of fields) {
    field.errors = [...(errors[field.name] ?? [])];
    if (!isOutOfView(field)) {
      unseen.delete(field.name);
    }
  }
  return [...(errors.__all__ ?? []), ...[...unseen.values()].flat()];
}
