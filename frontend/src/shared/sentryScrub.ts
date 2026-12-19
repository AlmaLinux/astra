// Query parameters whose values must not reach Sentry: the ballot receipt ties a signed-in voter
// to a ballot in the public ballot export, and tokens/invites are bearer secrets. The server
// scrubs the same names in core/logging_extras.py.
const SECRET_QUERY_PARAM_RE = /(^|[?&])(token|invite|receipt)=[^&#\s"']*/gi;

function scrubValue(value: unknown): unknown {
  if (typeof value === "string") {
    return value.replace(SECRET_QUERY_PARAM_RE, "$1$2=[redacted]");
  }
  if (Array.isArray(value)) {
    return value.map(scrubValue);
  }
  if (value !== null && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([key, entry]) => [key, scrubValue(entry)]));
  }
  return value;
}

// Used as both `beforeSend` and `beforeSendTransaction`. Walks the whole event because URLs
// appear in the request, breadcrumbs, spans and trace context alike.
export function scrubSentryEvent<T>(event: T): T {
  return scrubValue(event) as T;
}
