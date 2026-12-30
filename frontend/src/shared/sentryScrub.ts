// Browser counterpart of core/logging_extras.py (`_SECRET_QUERY_PARAM_RE`,
// `_ORGANIZATION_CLAIM_TOKEN_RE`): same parameter names, same handling of the percent-encoded
// `?next=` URL the login redirect builds. Both are tested against
// astra_app/core/tests/data/url_secret_redaction.json. Differences: this pattern also stops a value
// at whitespace and quotes because it runs over free text (messages, JSON-ish breadcrumbs), and
// browser URLs carry the fragment, where the voting credential and ballot receipt live.
const SECRET_QUERY_PARAM_RE = /(^|[?&#]|%3F|%26|%23)(token|invite|receipt|credential)(=|%3D)(?:(?!%26)[^&#\s"'])*/gi;
const ORGANIZATION_CLAIM_TOKEN_RE = /(organizations(?:\/|%2F)claim(?:\/|%2F))[^/?&#%\s"']+/gi;
// The SDK describes a clicked or measured element with these attributes, and on the ballot they name
// the candidate being ranked: a trail of clicks would spell out the ranking. The description may be
// cut short, so the closing quote is optional.
const ELEMENT_NAME_RE = /\[(aria-label|title|alt)="(?:(?!"\]).)*(?:"\]|$)/g;

function scrubValue(value: unknown): unknown {
  if (typeof value === "string") {
    return value
      .replace(ELEMENT_NAME_RE, "[$1]")
      .replace(SECRET_QUERY_PARAM_RE, "$1$2$3[redacted]")
      .replace(ORGANIZATION_CLAIM_TOKEN_RE, "$1[redacted]");
  }
  if (Array.isArray(value)) {
    return value.map(scrubValue);
  }
  // Event payloads are plain JSON-shaped data. Class instances are SDK state (transaction events
  // carry the live, cyclic Scope objects), which must pass through by reference.
  if (value !== null && typeof value === "object" && Object.getPrototypeOf(value) === Object.prototype) {
    return Object.fromEntries(Object.entries(value).map(([key, entry]) => [key, scrubValue(entry)]));
  }
  return value;
}

// Walks the whole event because URLs appear in the request, Referer, transaction name, tags,
// breadcrumbs, spans, trace context and replay URL lists alike. Used for `beforeSend`,
// `beforeSendTransaction`, `beforeBreadcrumb`, replay recording events and as an event processor
// (replay events skip `beforeSend` but do run event processors).
export function scrubSentryEvent<T>(event: T): T {
  return scrubValue(event) as T;
}
