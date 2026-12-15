import re
import sys

# Bearer secrets that travel in URLs (reset/activation/email-validation tokens, invitations,
# organization claim links): whoever reads them from a log or error report can use the link.
# The claim pattern also catches a claim link carried in `?next=` (Django leaves its slashes unescaped).
_SECRET_QUERY_PARAM_RE = re.compile(r"(^|[?&])(token|invite)=[^&#]*")
_ORGANIZATION_CLAIM_TOKEN_RE = re.compile(r"(organizations(?:/|%2F)claim(?:/|%2F))[^/?&#%]+", re.IGNORECASE)


def redact_url_secrets(url: str) -> str:
    """Return `url` (a full URL, path or bare query string) with its secret parts replaced."""
    url = _SECRET_QUERY_PARAM_RE.sub(r"\1\2=[redacted]", url)
    return _ORGANIZATION_CLAIM_TOKEN_RE.sub(r"\1[redacted]", url)


def exception_log_fields(error: BaseException) -> dict[str, str]:
    return {
        "error_type": type(error).__name__,
        "error_message": str(error),
        "error_repr": repr(error),
        "error_args": repr(error.args),
    }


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
