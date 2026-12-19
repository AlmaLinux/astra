import re
import sys

# Bearer secrets that travel in URLs (reset/activation/email-validation tokens, invitations,
# organization claim links): whoever reads them from a log or error report can use the link.
# Ballot receipts are not usable but tie a voter to a ballot in the public ballot export.
# The login redirect carries the original URL percent-encoded in `?next=`, so the query parameters
# of that URL show up with `%3F`/`%26` before the name and `%3D` after it; the claim pattern
# likewise accepts an encoded slash. The value of an encoded parameter ends at the next `%26`.
# The voting credential and ballot receipt travel in the URL fragment (`#credential=`, `#receipt=`),
# which browsers never send to the server but which the login redirect can carry into `?next=`.
# frontend/src/shared/sentryScrub.ts applies the same rules to browser Sentry events; both are
# tested against astra_app/core/tests/data/url_secret_redaction.json.
_SECRET_QUERY_PARAM_RE = re.compile(
    r"(^|[?&#]|%3F|%26|%23)(token|invite|receipt|credential)(=|%3D)(?:(?!%26)[^&#])*", re.IGNORECASE
)
_ORGANIZATION_CLAIM_TOKEN_RE = re.compile(r"(organizations(?:/|%2F)claim(?:/|%2F))[^/?&#%]+", re.IGNORECASE)


def redact_url_secrets(url: str) -> str:
    """Return `url` (a full URL, path or bare query string) with its secret parts replaced."""
    url = _SECRET_QUERY_PARAM_RE.sub(r"\1\2\3[redacted]", url)
    return _ORGANIZATION_CLAIM_TOKEN_RE.sub(r"\1[redacted]", url)


def exception_log_fields(error: BaseException) -> dict[str, str]:
    return {
        "error_type": type(error).__name__,
        "error_message": str(error),
        "error_repr": repr(error),
        "error_args": repr(error.args),
    }


def auth_log_extra(
    *,
    event: str,
    outcome: str,
    username: str | None = None,
    endpoint: str | None = None,
    error: BaseException | None = None,
) -> dict[str, str]:
    payload: dict[str, str] = {
        "event": event,
        "component": "auth",
        "outcome": outcome,
    }
    if username:
        payload["username"] = username
    if endpoint:
        payload["endpoint"] = endpoint
    if error is not None:
        payload.update(exception_log_fields(error))
    return payload


def current_exception_log_fields() -> dict[str, str]:
    """Return structured error fields for the current exception.

    Intended for use with ``logger.exception(..., extra=...)`` so logs always
    include normalized exception details even when the caller doesn't have a
    named exception variable.
    """

    exc = sys.exception()
    if exc is None:
        return {}
    return exception_log_fields(exc)
