import hashlib
import hmac
import logging
import re
import unicodedata

from django.conf import settings
from django.http import HttpRequest

from core.freeipa.user import FreeIPAUser
from core.logging_extras import current_exception_log_fields
from core.rate_limit import allow_request, request_client_ip
from core.views_utils import _normalize_str

logger = logging.getLogger(__name__)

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
    """Charge one FreeIPA password check for `uid`; return (429, message) when the budget is spent.

    Every endpoint that sends a password to FreeIPA shares this bucket: FreeIPA's lockout counts
    failed checks from all of them, so separate budgets would let one client make more guesses or
    lock the account. `uid` must come from `canonical_login_uid` (or the session user).
    """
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

    secret = str(settings.SECRET_KEY).encode("utf-8")
    if client_ip:
        log_payload["ip_hash"] = hmac.new(
            key=secret,
            msg=client_ip.lower().encode("utf-8"),
            digestmod=hashlib.sha256,
        ).hexdigest()
    else:
        log_payload["ip_present"] = False

    if subject:
        log_payload["subject_hash"] = hmac.new(
            key=secret,
            msg=subject.encode("utf-8"),
            digestmod=hashlib.sha256,
        ).hexdigest()

    logger.warning("Rate limit denied", extra=log_payload)
