import datetime
import logging
import re
import sys

from config.logging_context import Count, get_request_log_context
from core.text import normalized_identifier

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


# Sentences, which the message shows in quotes with their spaces kept.
_SENTENCE_FIELDS = frozenset({"change", "error"})


def loggable(value: object, *, sentence: bool = False) -> str:
    """`value` for a log message: "-" when empty, and never able to forge a field or a line or to flood the log."""
    if isinstance(value, datetime.datetime):
        return value.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    # 254 is the most an email address can have, and a uid has less than 256.
    text = str(value)[: 1000 if sentence else 254]
    if not text:
        return "-"
    # With neither "=" nor a bare space, no value reads as another `name=value`.
    special = '="' if sentence else "= "
    return "".join(
        rf"\x{ord(char):02x}" if char in special
        else char if char.isprintable()
        else char.encode("unicode_escape").decode("ascii")
        for char in text
    )


def remember_typed_identifier(typed: object, *, username: str | None) -> None:
    """Note for this request's security messages which account (None: none) a typed name or address stands for."""
    context = get_request_log_context()
    if context is not None:
        context["typed"] = normalized_identifier(typed)
        context["typed_account"] = username


def remember_recovery_refusal(reason: str) -> None:
    """Note why the account this request looked up gets no recovery link; the visitor is never told."""
    context = get_request_log_context()
    if context is not None:
        context["recovery_refusal"] = reason


def recovery_refusal() -> str:
    context = get_request_log_context()
    return "no_account" if context is None else context.get("recovery_refusal", "no_account")


def remember_charge(counter: str, charge: Count) -> None:
    """Note how much of `counter` is used after this request's hit, for the messages that follow."""
    context = get_request_log_context()
    if context is not None:
        context.setdefault("charged", {})[counter] = charge


def charged_counts() -> dict[str, Count]:
    """What this request was charged so far, by counter."""
    context = get_request_log_context()
    return {} if context is None else dict(context.get("charged", {}))


def current_endpoint() -> str:
    """The name of the route being served, or "" outside a request."""
    context = get_request_log_context()
    return "" if context is None else context.get("endpoint", "")


def account_fields(username: object, typed: object = "") -> tuple[str, str, bool]:
    """The account a message names, what was typed for it, and whether that names no account."""
    name = normalized_identifier(username)
    typed_name = normalized_identifier(typed)
    context = get_request_log_context()
    if context is not None and "typed" in context and "typed_account" in context:
        account = context["typed_account"]
        if name == context["typed"] and account is None:
            return name, name, True
        if name in (context["typed"], account):
            return account or name, typed_name or context["typed"], False
    return name, typed_name or name, False


def log_security_event(
    logger: logging.Logger,
    level: int,
    message: str,
    *,
    event: str,
    username: object,
    typed: object = "",
    error: BaseException | None = None,
    traceback: bool = False,
    counts: bool = True,
    stacklevel: int = 1,
    **fields: object,
) -> None:
    """Write one security message; nothing else builds these lines.

        Wrong password counted event=astra.security.auth.wrong_password endpoint=login client_ip=203.0.113.5 user_id=alice typed=alice@example.org

    The journal prints only the message, so everything is in its text, and again as fields for Sentry.
    `event` starts with `astra.security.`. `username` is the account, or what was typed to name one,
    and is logged as `user_id`, the name that every other message has for it; `actor` is who was signed in, if
    somebody else. Once a request has resolved a typed identifier (`remember_typed_identifier`) every message gives the
    account and adds `typed=`, or `resolved=no` if it names none. The address comes from the request.
    A field that is None is left out, and a `Count` reads `account=3/4`. What the request was charged so far
    follows the fields, except without `counts`: for a message about one counter, or about none of them.
    `error` adds its text, or its traceback with `traceback`.

    Never pass a password, OTP code, link token, session key or device cookie: the journal filters nothing,
    and Sentry gets every field whose name is not that of a known secret (config.settings).
    """
    context = get_request_log_context()
    name, typed_name, unresolved = account_fields(username, typed)
    if counts:
        fields |= {counter: charge for counter, charge in charged_counts().items() if counter not in fields}
    if error is not None and not traceback:
        fields["error"] = error
    if unresolved:
        fields["resolved"] = "no"
    signed_in = None if context is None else context["user_id"]
    if signed_in is not None and signed_in != name:
        # Somebody else's account: an administrator at work.
        fields["actor"] = signed_in

    extra: dict[str, object] = {"event": event, "component": event.split(".")[2]}
    parts = []
    for field, value in fields.items():
        if value is None:
            continue
        if isinstance(value, Count):
            parts.append(f"{field}={value.count}/{value.limit}")
            extra |= {f"{field}_count": value.count, f"{field}_limit": value.limit}
            continue
        sentence = field in _SENTENCE_FIELDS
        text = loggable(value, sentence=sentence)
        parts.append(f'{field}="{text}"' if sentence else f"{field}={text}")
        extra[field] = value if isinstance(value, int) else text

    who = {"client_ip": loggable((context and context["client_ip"]) or ""), "user_id": loggable(name)}
    parts += [f"{field}={text}" for field, text in who.items()]
    if typed_name != name:
        who["typed"] = loggable(typed_name)
        parts.append(f"typed={who['typed']}")
    # Sentry's own name for it, which the SDK would set to who is signed in.
    who["user.id"] = who["user_id"]

    logger.log(
        level,
        # Sentry groups errors by this text, which must not differ between two of the same event.
        f"{message} event={event} %s",
        " ".join(parts),
        extra={**extra, **who, **({} if error is None else exception_log_fields(error))},
        exc_info=error if traceback else None,
        stacklevel=stacklevel + 1,
    )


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
