import hashlib
import hmac
import logging
import re
import unicodedata
from dataclasses import dataclass

from django.conf import settings
from django.core import signing
from django.http import HttpRequest, HttpResponse

from core.freeipa.user import FreeIPAUser
from core.logging_extras import current_exception_log_fields
from core.password_reset import normalize_last_password_change
from core.rate_limit import _rate_limit_cache_key, allow_request, claim_once, is_claimed, request_client_ip
from core.tokens import make_device_token, read_device_token
from core.views_utils import _normalize_str

logger = logging.getLogger(__name__)

_CLIENT_SCOPE = "auth.client_failures"
_ACCOUNT_SCOPE = "auth.account_failures"
_DEVICE_SCOPE = "auth.device_failures"
_FREEIPA_CLIENT_SCOPE = "freeipa.anonymous"
_FREEIPA_GLOBAL_SCOPE = "freeipa.anonymous_global"

# Error code the login form puts on its throttle denial so the view can answer 429.
RATE_LIMITED_ERROR_CODE = "rate_limited"

# FreeIPA's own uid pattern (ipa user "uid" parameter), applied after lowercasing. The registration
# regex is stricter and would reject admin-created or legacy accounts.
_FREEIPA_UID_RE = re.compile(r"[a-z0-9_.][a-z0-9_.-]{0,252}[a-z0-9_.$-]?")


def canonical_login_uid(identifier: object) -> str | None:
    """Return the FreeIPA uid a typed login identifier stands for, or None if it names no account.

    FreeIPA accepts several spellings of one account (email addresses are resolved by us, but
    fullwidth characters, case and `user@REALM` principals reach it as typed), and every
    spelling would otherwise get its own throttle bucket. Anything with an `@` must be an
    email of record: principals are never passed through.
    """
    value = unicodedata.normalize("NFKC", _normalize_str(identifier)).lower()
    if "@" in value:
        try:
            user = FreeIPAUser.find_by_email(value)
        except Exception:
            # Fail closed: an unresolvable identifier is rejected, never sent to FreeIPA as typed.
            logger.exception("Login identifier email lookup failed", extra=current_exception_log_fields())
            return None
        if user is None:
            return None
        return _normalize_str(user.username).lower() or None
    return value if _FREEIPA_UID_RE.fullmatch(value) else None


def password_guess_rate_limit_error(
    request: HttpRequest,
    *,
    uid: str,
    endpoint: str,
    message: str,
) -> tuple[int, str] | None:
    """Charge one FreeIPA password check for `uid`; return (429, message) when a budget is spent.

    Every endpoint that sends a password to FreeIPA shares these buckets: FreeIPA's lockout counts
    failed checks from all of them, so separate budgets would let one client make more guesses or
    lock the account. `uid` must come from `canonical_login_uid` (or the session user).

    Three budgets apply: the client's failures across all usernames, the account's failures across
    all clients (waived for a valid device cookie, which has its own), and this client's attempts
    at this account. Callers report wrong passwords with `record_password_failure`.
    """
    client_error = client_budget_error(request, endpoint=endpoint, message=message)
    if client_error is not None:
        return client_error

    if _account_blocked(request, uid):
        emit_rate_limit_denial_log(
            request,
            endpoint=endpoint,
            limit=settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT,
            window_seconds=settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS,
            subject=uid,
        )
        return 429, message

    client_ip = request_client_ip(request)
    limit = settings.AUTH_RATE_LIMIT_LOGIN_LIMIT
    window_seconds = settings.AUTH_RATE_LIMIT_LOGIN_WINDOW_SECONDS
    if allow_request(
        scope="auth.login",
        key_parts=[client_ip, uid],
        limit=limit,
        window_seconds=window_seconds,
    ):
        return None

    emit_rate_limit_denial_log(
        request,
        endpoint=endpoint,
        limit=limit,
        window_seconds=window_seconds,
        subject=uid,
    )
    return 429, message


def client_budget_error(request: HttpRequest, *, endpoint: str, message: str) -> tuple[int, str] | None:
    """Refuse a client whose failed-guess budget is spent; cheap enough to run before any lookup."""
    if not is_claimed(_blocked_key(_CLIENT_SCOPE, request_client_ip(request))):
        return None
    emit_rate_limit_denial_log(
        request,
        endpoint=endpoint,
        limit=settings.AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT,
        window_seconds=settings.AUTH_RATE_LIMIT_CLIENT_FAILURE_WINDOW_SECONDS,
        subject="",
    )
    return 429, message


def freeipa_cost_budget_error(
    request: HttpRequest,
    *,
    endpoint: str,
    message: str,
    site_wide_ceiling: bool = False,
) -> tuple[int, str] | None:
    """Charge one anonymous FreeIPA round trip to the client's shared budget; (429, message) once spent.

    Every anonymous route that costs FreeIPA work calls this before it, whatever its own throttle is
    keyed on. It is separate from the password-guess budgets and does not change them.

    `site_wide_ceiling` adds a ceiling over all clients, only for routes cheap to deny (agreement
    pages, registration resend); login must not use it, since spending it would lock everyone out.
    The client's own budget is charged first, so a client already refused cannot eat the ceiling.
    """
    budgets = [
        (
            _FREEIPA_CLIENT_SCOPE,
            [request_client_ip(request)],
            settings.AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT,
            settings.AUTH_RATE_LIMIT_FREEIPA_CLIENT_WINDOW_SECONDS,
        )
    ]
    if site_wide_ceiling:
        budgets.append(
            (
                _FREEIPA_GLOBAL_SCOPE,
                [],
                settings.AUTH_RATE_LIMIT_FREEIPA_GLOBAL_LIMIT,
                settings.AUTH_RATE_LIMIT_FREEIPA_GLOBAL_WINDOW_SECONDS,
            )
        )

    for scope, key_parts, limit, window_seconds in budgets:
        if not allow_request(scope=scope, key_parts=key_parts, limit=limit, window_seconds=window_seconds):
            emit_rate_limit_denial_log(
                request, endpoint=endpoint, limit=limit, window_seconds=window_seconds, subject=""
            )
            return 429, message
    return None


def _blocked_key(scope: str, key: str) -> str:
    return _rate_limit_cache_key(f"{scope}.blocked", [key])


def _record_failure(scope: str, key: str, *, limit: int, window_seconds: int, alert_event: str) -> None:
    """Count one failed guess; when it is the `limit`-th, block `key` for one more `window_seconds`.

    The block starts at the tripping failure, not at the window's start. FreeIPA keeps counting
    until a quiet interval passes, so a block that ended with the window would let guesses paced
    just inside each window add up to its lockout anyway.
    """
    # allow_request admits `limit - 1` hits and refuses exactly the limit-th.
    if allow_request(scope=scope, key_parts=[key], limit=limit - 1, window_seconds=window_seconds):
        return
    if claim_once(_blocked_key(scope, key), ttl_seconds=window_seconds):
        logger.warning(
            "Password-guess budget exhausted",
            extra={"event": alert_event, "component": "auth", "subject_hash": _hash(key)},
        )


def record_client_failure(request: HttpRequest) -> None:
    """Charge the client's budget for a guess that never reached a password check (unknown identifier)."""
    _record_failure(
        _CLIENT_SCOPE,
        request_client_ip(request),
        limit=settings.AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT,
        window_seconds=settings.AUTH_RATE_LIMIT_CLIENT_FAILURE_WINDOW_SECONDS,
        alert_event="astra.security.auth.client_budget_exhausted",
    )


def record_password_failure(request: HttpRequest, uid: str) -> None:
    """Count a wrong password for `uid` against the client, the account and, if any, the device."""
    record_client_failure(request)
    account_limits = {
        "limit": settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT,
        "window_seconds": settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS,
        "alert_event": "astra.security.auth.account_budget_exhausted",
    }
    _record_failure(_ACCOUNT_SCOPE, uid, **account_limits)
    device = _device(request, uid)
    if device is not None:
        _record_failure(_DEVICE_SCOPE, device.key, **account_limits)


@dataclass(frozen=True)
class _Device:
    key: str
    last_password_change: str


def device_cookie_name(uid: str) -> str:
    # One cookie per account, so a shared browser keeps the bypass for each of its users.
    return f"astra_device_{hashlib.sha256(uid.encode()).hexdigest()[:16]}"


def set_device_cookie(response: HttpResponse, *, uid: str, last_password_change: str) -> None:
    """Mark this browser as one `uid` has logged in from; `_account_blocked` honours it.

    Signed, bound to the uid and to the password it was issued under, so a password change
    revokes every device.
    """
    response.set_cookie(
        device_cookie_name(uid),
        make_device_token({"uid": uid, "lpc": last_password_change}),
        max_age=settings.AUTH_DEVICE_COOKIE_MAX_AGE_SECONDS,
        httponly=True,
        secure=settings.SESSION_COOKIE_SECURE,
        samesite="Lax",
    )


def _device(request: HttpRequest, uid: str) -> _Device | None:
    raw = request.COOKIES.get(device_cookie_name(uid))
    if not raw:
        return None
    try:
        payload = read_device_token(raw)
    except signing.BadSignature:
        return None
    if payload.get("uid") != uid:
        return None
    return _Device(key=f"{uid}:{hashlib.sha256(raw.encode()).hexdigest()}", last_password_change=payload["lpc"])


def _account_blocked(request: HttpRequest, uid: str) -> bool:
    if not is_claimed(_blocked_key(_ACCOUNT_SCOPE, uid)):
        return False

    # The owner's browser is let through on its own budget, so an attacker holding the account
    # budget closed cannot lock the owner out of Astra.
    device = _device(request, uid)
    if device is None:
        return True
    try:
        user = FreeIPAUser.get(uid, respect_privacy=False)
    except Exception:  # noqa: BLE001  fail closed; FreeIPAUser.get has already logged it
        return True
    if user is None or normalize_last_password_change(user.last_password_change) != device.last_password_change:
        return True
    return is_claimed(_blocked_key(_DEVICE_SCOPE, device.key))


def _hash(value: str) -> str:
    return hmac.new(
        key=str(settings.SECRET_KEY).encode("utf-8"),
        msg=value.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).hexdigest()


def emit_rate_limit_denial_log(
    request: HttpRequest,
    *,
    endpoint: str,
    limit: int,
    window_seconds: int,
    subject: str,
) -> None:
    client_ip = request_client_ip(request)

    log_payload: dict[str, str | int | bool] = {
        "event": "astra.security.rate_limit.denied",
        "component": "auth",
        "outcome": "denied",
        "endpoint": endpoint,
        "http_method": request.method,
        "limit": limit,
        "window_seconds": window_seconds,
    }

    request_id = _normalize_str(request.META.get("HTTP_X_REQUEST_ID"))
    if not request_id:
        request_id = _normalize_str(request.headers.get("X-Request-ID"))
    if request_id:
        log_payload["request_id"] = request_id

    if client_ip:
        log_payload["ip_hash"] = _hash(client_ip.lower())
    else:
        log_payload["ip_present"] = False

    if subject:
        log_payload["subject_hash"] = _hash(subject)

    logger.warning("Rate limit denied", extra=log_payload)
