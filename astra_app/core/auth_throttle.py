import hashlib
import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core import signing
from django.http import HttpRequest, HttpResponse

from core.freeipa.user import FreeIPAUser
from core.logging_extras import current_exception_log_fields
from core.password_reset import normalize_last_password_change
from core.rate_limit import (
    _rate_limit_cache_key,
    allow_request,
    claim_once,
    clear_rate_limit,
    count_request,
    ipv6_network,
    is_claimed,
    refund_request,
    release_claim,
    request_client_ip,
)
from core.text import normalize_str
from core.tokens import make_device_token, read_device_token

logger = logging.getLogger(__name__)

_LOGIN_SCOPE = "auth.login"
_CLIENT_SCOPE = "auth.client_failures"
_ACCOUNT_SCOPE = "auth.account_failures"
_ACCOUNT_DAILY_SCOPE = "auth.account_failures_daily"
_BLOCKED_DEVICE_SCOPE = "auth.blocked_device_failures"
_ACCOUNT_SCOPES = (_ACCOUNT_SCOPE, _ACCOUNT_DAILY_SCOPE, _BLOCKED_DEVICE_SCOPE)
_FREEIPA_CLIENT_SCOPE = "freeipa.anonymous"
_FREEIPA_USER_SCOPE = "freeipa.user"
_FREEIPA_GLOBAL_SCOPE = "freeipa.anonymous_global"
_DEVICE_COOKIE_PREFIX = "astra_device_"

# Error code the login form puts on its throttle denial so the view can answer 429.
RATE_LIMITED_ERROR_CODE = "rate_limited"

# FreeIPA's own uid pattern (ipa user "uid" parameter), applied after lowercasing. The registration
# regex is stricter and would reject admin-created or legacy accounts.
_FREEIPA_UID_RE = re.compile(r"[a-z0-9_.][a-z0-9_.-]{0,252}[a-z0-9_.$-]?")


def _normalized_identifier(identifier: object) -> str:
    return unicodedata.normalize("NFKC", normalize_str(identifier)).lower()


def _loggable(value: object) -> str:
    """`value` for a log message: "-" when empty, and never able to forge another line or flood the log."""
    # Nothing valid is longer: 254 is the most an email address can have, and a uid has less than 256.
    text = _normalized_identifier(value)[:254]
    if not text:
        return "-"
    return text if text.isprintable() else ascii(text)


def who_log_fields(*, client_ip: str, username: object) -> dict[str, str]:
    """Who a message is about. The journal prints only the message, so put both in its text as well."""
    return {"client_ip": _loggable(client_ip), "username": _loggable(username)}


def endpoint_name(request: HttpRequest) -> str:
    """The route's name, for the log."""
    return request.resolver_match.view_name if request.resolver_match is not None else request.path


def canonical_login_uid(identifier: object, *, client_ip: str = "") -> str | None:
    """Return the FreeIPA uid a typed login identifier stands for, or None if it names no account.

    FreeIPA accepts several spellings of one account (email addresses are resolved by us, but
    fullwidth characters, case and `user@REALM` principals reach it as typed), and every
    spelling would otherwise get its own throttle bucket. Anything with an `@` must be an
    email of record: principals are never passed through. The service account is no one's login:
    typing its name would let anyone lock it in FreeIPA, which stops every service call.
    """
    value = _normalized_identifier(identifier)
    if "@" in value:
        try:
            user = FreeIPAUser.find_by_email(value)
        except Exception:
            # Fail closed: an unresolvable identifier is rejected, never sent to FreeIPA as typed.
            who = who_log_fields(client_ip=client_ip, username=value)
            logger.exception(
                "Login identifier email lookup failed ip=%s username=%s",
                who["client_ip"],
                who["username"],
                extra={**who, **current_exception_log_fields()},
            )
            return None
        if user is None:
            return None
        value = normalize_str(user.username).lower()
    if not _FREEIPA_UID_RE.fullmatch(value):
        return None
    # Not in DEBUG: there the service account is the dev VM's `admin`, which people log in as.
    if not settings.DEBUG and value == normalize_str(settings.FREEIPA_SERVICE_USER).lower():
        return None
    return value


def password_guess_rate_limit_error(
    request: HttpRequest,
    *,
    uid: str,
    endpoint: str,
    message: str,
    mailbox_proven: bool = False,
    signed_in: bool = False,
) -> tuple[int, str] | None:
    """Charge one FreeIPA password check for `uid`; return (429, message) when a budget is spent.

    `signed_in` is for re-checking the session user's own password: the session already names the
    account, so the client's budget, which strangers on the same address can spend, does not refuse
    it. The account's budgets still bound the guesses.

    `mailbox_proven` is for the password reset, whose link only the mailbox owner holds and which
    caps its own attempts: what strangers can spend (the day-long account block, the client's
    failures) and this client's attempts do not refuse it, but its guesses count towards all of them.
    The short account block stays, since it is what keeps FreeIPA's own lockout from being reached.

    Every endpoint that sends a password to FreeIPA shares these buckets: FreeIPA's lockout counts
    failed checks from all of them, so separate budgets would let one client make more guesses or
    lock the account. `uid` must come from `canonical_login_uid` (or the session user).

    Three budgets apply: the client's failures across all usernames (waived for a trusted device of
    this account), the account's failures across all clients (see `_reserve_guesses`), and this
    client's attempts at this account. The account's budgets are charged here, before the FreeIPA
    call, so checks in flight together cannot overshoot them. The charge is kept when the caller reports a
    wrong password with `record_password_failure` and refunded at the end of the request otherwise
    (`PasswordGuessReservationMiddleware`).
    """
    if not (signed_in or mailbox_proven):
        client_error = client_budget_error(request, endpoint=endpoint, message=message, uid=uid)
        if client_error is not None:
            return client_error

    if not _reserve_guesses(request, uid, mailbox_proven=mailbox_proven):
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
    allowed = allow_request(
        scope=_LOGIN_SCOPE,
        key_parts=[client_ip, uid],
        limit=limit,
        window_seconds=window_seconds,
    )
    if allowed or mailbox_proven:
        return None

    release_password_guess_reservations(request)
    emit_rate_limit_denial_log(
        request,
        endpoint=endpoint,
        limit=limit,
        window_seconds=window_seconds,
        subject=uid,
    )
    return 429, message


def charge_login_attempt(
    request: HttpRequest,
    identifier: object,
    *,
    endpoint: str,
    message: str,
) -> tuple[str | None, tuple[int, str] | None]:
    """Resolve a typed identifier and charge the attempt as one password check; returns (uid, error).

    Every endpoint that takes a username and a password goes through here. An identifier that names
    no account (an email of nobody, a malformed name) is charged to a stable subject made of what
    was typed, exactly as a real uid is, so the attempt that gets throttled does not tell whether
    an address is registered. It is never sent to FreeIPA.

    `error` is the (status, message) to answer with when a budget is spent. Otherwise a None `uid`
    means no account: the attempt is already counted as a wrong password and held back to the cost
    of a real check, and the caller answers with its ordinary invalid-credentials error.
    """
    started = time.monotonic()
    uid = canonical_login_uid(identifier, client_ip=request_client_ip(request))
    subject = uid or f"unknown:{_normalized_identifier(identifier)}"
    error = password_guess_rate_limit_error(request, uid=subject, endpoint=endpoint, message=message)
    if error is not None:
        return None, error
    if uid is None:
        record_password_failure(request, subject)
        time.sleep(max(0.0, settings.AUTH_UNKNOWN_LOGIN_MIN_SECONDS - (time.monotonic() - started)))
    return uid, None


def client_budget_error(
    request: HttpRequest, *, endpoint: str, message: str, uid: str | None = None, typed_name: str = ""
) -> tuple[int, str] | None:
    """Refuse a client whose failed-guess budget is spent, unless it is the account owner's browser.

    Many people can share one address, so a trusted device for `uid` passes. Without a `uid` this
    is the cheap check to run before any lookup: it lets through every browser holding a signed
    device cookie, so that the account can be resolved and the call repeated with its `uid`.
    `typed_name` is only logged.
    """
    spent = next((b for b in _client_budgets(request) if is_claimed(_blocked_key(b.scope, b.key))), None)
    if spent is None:
        return None
    if uid is None:
        if _has_device_cookie(request):
            return None
    elif _is_trusted_device(request, uid):
        return None
    emit_rate_limit_denial_log(
        request,
        endpoint=endpoint,
        limit=spent.limit,
        window_seconds=spent.window_seconds,
        subject=uid or typed_name,
    )
    return 429, message


def freeipa_cost_budget_error(
    request: HttpRequest,
    *,
    endpoint: str,
    message: str,
    username: str = "",
    typed_name: str = "",
    own_client_budget: bool = False,
    site_wide_ceiling: bool = False,
) -> tuple[int, str] | None:
    """Charge one FreeIPA round trip that a request can provoke at will; (429, message) once spent.

    Every anonymous route that costs FreeIPA work calls this before it, whatever its own throttle is
    keyed on. It is separate from the password-guess budgets and does not change them.

    Signing in and account recovery share one budget per client. Other routes must not be able to
    spend it, since that would shut everyone behind the address out: pages anyone can request take
    `own_client_budget` (one per `endpoint`), and routes for signed-in users pass `username`.
    Anonymous routes pass the account the request names as `typed_name`, which is only logged.

    `site_wide_ceiling` adds a ceiling over all clients, only for routes cheap to deny (agreement
    pages, registration resend); login must not use it, since spending it would lock everyone out.
    Each `endpoint` has its own ceiling, so one route's flood cannot lock out another.
    The client's own budget is charged first, so a client already refused cannot eat the ceiling.
    """
    if username:
        scope, key = _FREEIPA_USER_SCOPE, username
    else:
        scope, key = _FREEIPA_CLIENT_SCOPE, request_client_ip(request)
    if own_client_budget:
        scope = f"{scope}.{endpoint}"
    budgets = [
        (
            scope,
            [key],
            settings.AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT,
            settings.AUTH_RATE_LIMIT_FREEIPA_CLIENT_WINDOW_SECONDS,
        )
    ]
    if site_wide_ceiling:
        budgets.append(
            (
                f"{_FREEIPA_GLOBAL_SCOPE}.{endpoint}",
                [],
                settings.AUTH_RATE_LIMIT_FREEIPA_GLOBAL_LIMIT,
                settings.AUTH_RATE_LIMIT_FREEIPA_GLOBAL_WINDOW_SECONDS,
            )
        )

    for scope, key_parts, limit, window_seconds in budgets:
        if not allow_request(scope=scope, key_parts=key_parts, limit=limit, window_seconds=window_seconds):
            emit_rate_limit_denial_log(
                request,
                endpoint=endpoint,
                limit=limit,
                window_seconds=window_seconds,
                subject=username or typed_name,
            )
            return 429, message
    return None


def _blocked_key(scope: str, key: str) -> str:
    return _rate_limit_cache_key(f"{scope}.blocked", [key])


@dataclass(frozen=True)
class _FailureBudget:
    scope: str
    key: str
    limit: int
    window_seconds: int
    alert_event: str
    # FreeIPA counts an account's failures in a window that restarts with each one, so budgets
    # protecting it must too, and so must their blocks: a fixed one admits a second burst while
    # FreeIPA is still counting the first.
    sliding: bool = False
    alert_level: int = logging.WARNING

    def charge(self) -> int:
        return count_request(
            scope=self.scope, key_parts=[self.key], window_seconds=self.window_seconds, sliding=self.sliding
        )

    def refund(self) -> None:
        refund_request(scope=self.scope, key_parts=[self.key])

    def settle_failure(self, count: int, *, client_ip: str, uid: str) -> None:
        """Record that the `count`-th charge was a wrong password; at the limit, block for one more window.

        `client_ip` and `uid` are those of this guess, for the log: a client's budget is spent on
        many accounts and an account's by many clients.

        The block starts at the tripping failure, not at the window's start. FreeIPA keeps counting
        until a quiet interval passes, so a block that ended with the window would let guesses paced
        just inside each window add up to its lockout anyway. For the same reason a `sliding`
        budget's block starts over at every further failure.
        """
        marker = _blocked_key(self.scope, self.key)
        if count < self.limit and not (self.sliding and is_claimed(marker)):
            return
        if self.sliding:
            # The marker is a counter row: a sliding hit extends it, and counts 1 when it is new.
            hits = count_request(
                scope=f"{self.scope}.blocked",
                key_parts=[self.key],
                window_seconds=self.window_seconds,
                sliding=True,
            )
            newly_blocked = hits == 1
        else:
            newly_blocked = claim_once(marker, ttl_seconds=self.window_seconds)
        if newly_blocked:
            who = who_log_fields(client_ip=client_ip, username=uid)
            blocked = _loggable(self.key)
            logger.log(
                self.alert_level,
                # The journal prints only the message: the event tells the budgets apart there.
                "Password-guess budget exhausted event=%s blocked=%s ip=%s username=%s",
                self.alert_event,
                blocked,
                who["client_ip"],
                who["username"],
                extra={"event": self.alert_event, "component": "auth", "blocked": blocked, **who},
            )


def _client_budgets(request: HttpRequest) -> list[_FailureBudget]:
    """The client's budget (an IPv6 address is bucketed by its /64) and, for IPv6, its /48's."""
    client_ip = request_client_ip(request)
    common = {
        "window_seconds": settings.AUTH_RATE_LIMIT_CLIENT_FAILURE_WINDOW_SECONDS,
        "alert_event": "astra.security.auth.client_budget_exhausted",
    }
    budgets = [
        _FailureBudget(
            _CLIENT_SCOPE,
            ipv6_network(client_ip, 64) or client_ip,
            limit=settings.AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT,
            **common,
        )
    ]
    site = ipv6_network(client_ip, 48)
    if site is not None:
        budgets.append(
            _FailureBudget(
                f"{_CLIENT_SCOPE}_network",
                site,
                limit=settings.AUTH_RATE_LIMIT_CLIENT_NETWORK_FAILURE_LIMIT,
                **common,
            )
        )
    return budgets


def _short_budget(scope: str, uid: str, *, limit: int) -> _FailureBudget:
    """A budget that keeps the account below FreeIPA's own lockout."""
    return _FailureBudget(
        scope,
        uid,
        limit=limit,
        window_seconds=settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS,
        alert_event="astra.security.auth.account_budget_exhausted",
        sliding=True,
    )


def _account_budgets(uid: str) -> list[_FailureBudget]:
    """The account's short and daily budgets."""
    return [
        _short_budget(_ACCOUNT_SCOPE, uid, limit=settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT),
        # Fixed window: a sliding one would let occasional typos over a month add up to a block.
        _FailureBudget(
            _ACCOUNT_DAILY_SCOPE,
            uid,
            limit=settings.AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT,
            window_seconds=settings.AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_WINDOW_SECONDS,
            alert_event="astra.security.auth.account_daily_budget_exhausted",
            # Someone is being kept out for a day, which typos alone do not cause.
            alert_level=logging.ERROR,
        ),
    ]


@dataclass(frozen=True)
class _Reservation:
    budget: _FailureBudget
    count: int


def _reservations(request: HttpRequest) -> list[_Reservation]:
    # Request-scoped: they must be settled or refunded before the response is sent.
    return vars(request).setdefault("_password_guess_reservations", [])


def _reserve_guesses(request: HttpRequest, uid: str, *, mailbox_proven: bool) -> bool:
    """Charge the account's budgets for one password check about to be sent to FreeIPA.

    Returns False, holding nothing, when the check must be refused. A blocked budget is not
    charged, and only the owner's trusted device gets past its block (a password reset too, past
    the daily one). While the short block is on, all the account's trusted devices share a single
    failure per window: any more could complete FreeIPA's count and lock the account for everyone.
    """
    budgets: list[_FailureBudget] = []
    for budget in _account_budgets(uid):
        if not is_claimed(_blocked_key(budget.scope, budget.key)):
            budgets.append(budget)
        elif budget.scope == _ACCOUNT_DAILY_SCOPE and mailbox_proven:
            continue
        elif not _is_trusted_device(request, uid):
            return False
        elif budget.scope == _ACCOUNT_SCOPE:
            device_budget = _short_budget(_BLOCKED_DEVICE_SCOPE, uid, limit=1)
            if is_claimed(_blocked_key(device_budget.scope, device_budget.key)):
                return False
            budgets.append(device_budget)

    reservations = _reservations(request)
    for budget in budgets:
        count = budget.charge()
        if count > budget.limit:
            budget.refund()
            release_password_guess_reservations(request)
            return False
        reservations.append(_Reservation(budget, count))
    return True


def release_password_guess_reservations(request: HttpRequest) -> None:
    """Refund the charges `password_guess_rate_limit_error` took that no wrong password settled."""
    reservations = _reservations(request)
    while reservations:
        reservations.pop().budget.refund()


def record_password_failure(request: HttpRequest, uid: str) -> None:
    """Count a wrong password for `uid` against the client and the account.

    Settles the charges taken before the check; an account budget that was not charged then (it
    was blocked, or the caller does not pre-check) is charged now.
    """
    client_ip = request_client_ip(request)
    who = who_log_fields(client_ip=client_ip, username=uid)
    endpoint = endpoint_name(request)
    # One line for all that spends the budgets, so that the log can tell who spent them.
    logger.info(
        "Wrong password counted event=astra.security.auth.wrong_password endpoint=%s ip=%s username=%s",
        endpoint,
        who["client_ip"],
        who["username"],
        extra={"event": "astra.security.auth.wrong_password", "component": "auth", "endpoint": endpoint, **who},
    )
    for budget in _client_budgets(request):
        budget.settle_failure(budget.charge(), client_ip=client_ip, uid=uid)
    reservations = _reservations(request)
    for budget in _account_budgets(uid):
        reservation = next((r for r in reservations if r.budget == budget), None)
        if reservation is None:
            budget.settle_failure(budget.charge(), client_ip=client_ip, uid=uid)
        else:
            reservations.remove(reservation)
            budget.settle_failure(reservation.count, client_ip=client_ip, uid=uid)
    # What is left is a trusted device's charge on a blocked account.
    while reservations:
        reservation = reservations.pop()
        reservation.budget.settle_failure(reservation.count, client_ip=client_ip, uid=uid)


def device_cookie_name(uid: str) -> str:
    # One cookie per account, so a shared browser keeps the bypass for each of its users.
    return f"{_DEVICE_COOKIE_PREFIX}{hashlib.sha256(uid.encode()).hexdigest()[:16]}"


def set_device_cookie(response: HttpResponse, user: FreeIPAUser) -> None:
    """Mark this browser as one `user` has logged in from; `_is_trusted_device` honours it.

    Signed, bound to the uid and to the password it was issued under, so a password change
    revokes every device.
    """
    lpc = normalize_last_password_change(user.last_password_change)
    response.set_cookie(
        device_cookie_name(user.username),
        make_device_token({"uid": user.username, "lpc": lpc}),
        max_age=settings.AUTH_DEVICE_COOKIE_MAX_AGE_SECONDS,
        httponly=True,
        secure=settings.SESSION_COOKIE_SECURE,
        samesite="Lax",
    )


def _device_token_payload(raw: str) -> dict[str, Any] | None:
    try:
        return read_device_token(raw)
    except signing.BadSignature:
        return None


def _has_device_cookie(request: HttpRequest) -> bool:
    """True if the browser holds a signed device cookie, for whichever account."""
    return any(
        name.startswith(_DEVICE_COOKIE_PREFIX) and _device_token_payload(raw) is not None
        for name, raw in request.COOKIES.items()
    )


def _is_trusted_device(request: HttpRequest, uid: str) -> bool:
    """True if the browser holds a device cookie for `uid` issued under the account's current password."""
    raw = request.COOKIES.get(device_cookie_name(uid))
    payload = _device_token_payload(raw) if raw else None
    if payload is None or payload.get("uid") != uid:
        return False
    try:
        user = FreeIPAUser.get(uid, respect_privacy=False)
    except Exception:  # noqa: BLE001  fail closed; FreeIPAUser.get has already logged it
        return False
    return user is not None and normalize_last_password_change(user.last_password_change) == payload["lpc"]


def _clear_budget(scope: str, uid: str) -> None:
    clear_rate_limit(scope=scope, key_parts=[uid])
    release_claim(_blocked_key(scope, uid))


def clear_client_attempts(request: HttpRequest, uid: str) -> None:
    """Forget this client's attempts at `uid`, once it has shown it is the owner.

    The IPv6 site's count stays: it bounds a client that owns many addresses.
    """
    clear_rate_limit(scope=_LOGIN_SCOPE, key_parts=[request_client_ip(request), uid])


def record_completed_login(request: HttpRequest, uid: str) -> None:
    """Start over what a full login makes moot: this client's attempts and the account's daily count.

    Without the latter, an owner under attack could sign in from a known browser and still be
    refused on a new one. The short budget stays: FreeIPA may still be counting those failures.
    """
    clear_client_attempts(request, uid)
    _clear_budget(_ACCOUNT_DAILY_SCOPE, uid)


def clear_account_block(uid: str, *, reason: str, client_ip: str = "") -> None:
    """Forget `uid`'s failure counts and their blocks.

    For when the owner is known to be at the keyboard (a completed password reset, from
    `client_ip`) or an admin says so.
    """
    for scope in _ACCOUNT_SCOPES:
        _clear_budget(scope, uid)
    who = who_log_fields(client_ip=client_ip, username=uid)
    logger.warning(
        "Account login block cleared event=astra.security.auth.account_block_cleared reason=%s ip=%s username=%s",
        reason,
        who["client_ip"],
        who["username"],
        extra={
            "event": "astra.security.auth.account_block_cleared",
            "component": "auth",
            "reason": reason,
            **who,
        },
    )


def emit_rate_limit_denial_log(
    request: HttpRequest,
    *,
    endpoint: str,
    limit: int,
    window_seconds: int,
    subject: str,
) -> None:
    """Log one refused request.

    `subject` is the account it was for, or what was typed to name one. It is logged as it is, so
    never pass a secret such as a link's token.
    """
    who = who_log_fields(client_ip=request_client_ip(request), username=subject)

    log_payload: dict[str, str | int | None] = {
        **who,
        "event": "astra.security.rate_limit.denied",
        "component": "auth",
        "outcome": "denied",
        "endpoint": endpoint,
        "http_method": request.method,
        "limit": limit,
        "window_seconds": window_seconds,
    }

    request_id = normalize_str(request.META.get("HTTP_X_REQUEST_ID"))
    if not request_id:
        request_id = normalize_str(request.headers.get("X-Request-ID"))
    if request_id:
        log_payload["request_id"] = request_id

    logger.warning(
        "Rate limit denied event=astra.security.rate_limit.denied endpoint=%s ip=%s username=%s",
        endpoint,
        who["client_ip"],
        who["username"],
        extra=log_payload,
    )
