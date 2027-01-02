import hashlib
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core import signing
from django.http import HttpRequest, HttpResponse

from config.logging_context import Count
from core.freeipa.user import FreeIPAUser
from core.logging_extras import log_security_event, remember_typed_identifier
from core.password_reset import normalize_last_password_change
from core.rate_limit import (
    ClearReason,
    ThrottleGroup,
    _rate_limit_cache_key,
    charge_counter,
    claim_once,
    claimed_until,
    clear_throttle,
    count_request,
    extend_block,
    ipv6_network,
    live_count,
    log_denied,
    refund_request,
    release_claim,
    request_client_ip,
    start_block,
)
from core.text import normalize_str, normalized_identifier
from core.tokens import make_device_token, read_device_token

logger = logging.getLogger(__name__)

_LOGIN_SCOPE = "auth.login"
_CLIENT_SCOPE = "auth.client_failures"
_ACCOUNT_SCOPE = "auth.account_failures"
_ACCOUNT_DAILY_SCOPE = "auth.account_failures_daily"
_BLOCKED_DEVICE_SCOPE = "auth.blocked_device_failures"
_FREEIPA_CLIENT_SCOPE = "freeipa.anonymous"
_FREEIPA_USER_SCOPE = "freeipa.user"
_FREEIPA_GLOBAL_SCOPE = "freeipa.anonymous_global"
_DEVICE_COOKIE_PREFIX = "astra_device_"

# Error code the login form puts on its throttle denial so the view can answer 429.
RATE_LIMITED_ERROR_CODE = "rate_limited"

# FreeIPA's own uid pattern (ipa user "uid" parameter), applied after lowercasing. The registration
# regex is stricter and would reject admin-created or legacy accounts.
_FREEIPA_UID_RE = re.compile(r"[a-z0-9_.][a-z0-9_.-]{0,252}[a-z0-9_.$-]?")


# Marks the throttle subject made of an identifier that names no account.
_UNKNOWN_SUBJECT_PREFIX = "unknown:"


def endpoint_name(request: HttpRequest) -> str:
    """The route's name, for the log."""
    return request.resolver_match.view_name if request.resolver_match is not None else request.path


def canonical_login_uid(identifier: object) -> str | None:
    """Return the FreeIPA uid a typed login identifier stands for, or None if it names no account.

    FreeIPA accepts several spellings of one account (email addresses are resolved by us, but
    fullwidth characters, case and `user@REALM` principals reach it as typed), and every
    spelling would otherwise get its own throttle bucket. Anything with an `@` must be an
    email of record: principals are never passed through. The service account is no one's login:
    typing its name would let anyone lock it in FreeIPA, which stops every service call.
    """
    typed = value = normalized_identifier(identifier)
    if "@" in value:
        try:
            user = FreeIPAUser.find_by_email(value)
        except Exception as error:  # noqa: BLE001  logged
            # Fail closed: an unresolvable identifier is rejected, never sent to FreeIPA as typed.
            log_security_event(
                logger,
                logging.ERROR,
                "Login identifier email lookup failed",
                event="astra.security.auth.identifier_lookup_failed",
                username=value,
                error=error,
                traceback=True,
            )
            return None
        value = "" if user is None else normalize_str(user.username).lower()
    uid = value if _FREEIPA_UID_RE.fullmatch(value) else None
    # Not in DEBUG: there the service account is the dev VM's `admin`, which people log in as.
    if not settings.DEBUG and uid == normalize_str(settings.FREEIPA_SERVICE_USER).lower():
        uid = None
    remember_typed_identifier(typed, username=uid)
    return uid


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

    refusal = _reserve_guesses(request, uid, mailbox_proven=mailbox_proven)
    if refusal is not None:
        refusal.budget.log_denied(refusal.count, endpoint=endpoint, username=_logged_name(uid))
        return 429, message

    allowed = charge_counter(
        group="auth",
        scope=_LOGIN_SCOPE,
        key_parts=[request_client_ip(request), uid],
        limit=settings.AUTH_RATE_LIMIT_LOGIN_LIMIT,
        window_seconds=settings.AUTH_RATE_LIMIT_LOGIN_WINDOW_SECONDS,
        username=_logged_name(uid),
        endpoint=endpoint,
        blocked=[request_client_ip(request), _logged_name(uid)],
        waived=mailbox_proven,
    )
    if allowed or mailbox_proven:
        return None

    release_password_guess_reservations(request)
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
    uid = canonical_login_uid(identifier)
    subject = uid or f"{_UNKNOWN_SUBJECT_PREFIX}{normalized_identifier(identifier)}"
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
    spent = next((b for b in _client_budgets(request) if claimed_until(_blocked_key(b.scope, b.key))), None)
    if spent is None:
        return None
    if uid is None:
        if _has_device_cookie(request):
            return None
    elif _is_trusted_device(request, uid):
        return None
    spent.log_denied(None, endpoint=endpoint, username=typed_name if uid is None else _logged_name(uid))
    return 429, message


def freeipa_cost_budget_error(
    request: HttpRequest,
    *,
    endpoint: str,
    message: str,
    group: ThrottleGroup = "auth",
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
    Anonymous routes pass the account the request names as `typed_name`, which is only logged; `group`
    is the one its messages belong to.

    `site_wide_ceiling` adds a ceiling over all clients, only for routes cheap to deny (agreement
    pages, registration resend); login must not use it, since spending it would lock everyone out.
    Each `endpoint` has its own ceiling, so one route's flood cannot lock out another.
    The client's own budget is charged first, so a client already refused cannot eat the ceiling.
    """
    if username:
        scope, counter, key = _FREEIPA_USER_SCOPE, "freeipa_user", username
    else:
        scope, counter, key = _FREEIPA_CLIENT_SCOPE, "freeipa_client", request_client_ip(request)
    route = endpoint.replace("-", "_")
    if own_client_budget:
        scope, counter = f"{scope}.{endpoint}", f"{counter}_{route}"
    budgets = [
        (
            scope,
            counter,
            [key],
            settings.AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT,
            settings.AUTH_RATE_LIMIT_FREEIPA_CLIENT_WINDOW_SECONDS,
        )
    ]
    if site_wide_ceiling:
        budgets.append(
            (
                f"{_FREEIPA_GLOBAL_SCOPE}.{endpoint}",
                f"freeipa_global_{route}",
                [],
                settings.AUTH_RATE_LIMIT_FREEIPA_GLOBAL_LIMIT,
                settings.AUTH_RATE_LIMIT_FREEIPA_GLOBAL_WINDOW_SECONDS,
            )
        )

    allowed = all(
        charge_counter(
            group=group,
            scope=scope,
            counter=counter,
            key_parts=key_parts,
            limit=limit,
            window_seconds=window_seconds,
            username=username or typed_name,
            endpoint=endpoint,
        )
        for scope, counter, key_parts, limit, window_seconds in budgets
    )
    return None if allowed else (429, message)


def _logged_name(subject: str) -> str:
    """What the log calls a throttle subject: the account, or what was typed when it names none."""
    return subject.removeprefix(_UNKNOWN_SUBJECT_PREFIX)


def _blocked_key(scope: str, key: str) -> str:
    return _rate_limit_cache_key(f"{scope}.blocked", [key])


@dataclass(frozen=True)
class _FailureBudget:
    # What the log calls it.
    name: str
    scope: str
    key: str
    limit: int
    window_seconds: int
    # FreeIPA counts an account's failures in a window that restarts with each one, so budgets
    # protecting it must too, and so must their blocks: a fixed one admits a second burst while
    # FreeIPA is still counting the first.
    sliding: bool = False
    block_level: int = logging.WARNING

    def charge(self) -> int:
        return count_request(
            scope=self.scope, key_parts=[self.key], window_seconds=self.window_seconds, sliding=self.sliding
        ).count

    def refund(self) -> None:
        refund_request(scope=self.scope, key_parts=[self.key])

    def log_denied(self, count: int | None, *, endpoint: str, username: str) -> None:
        """Log that this budget refused a guess; `count` is None when it was already blocked."""
        log_denied(
            group="auth",
            counter=self.name,
            count=count,
            limit=self.limit,
            window_seconds=self.window_seconds,
            username=username,
            endpoint=endpoint,
        )

    def settle_failure(self, count: int, *, endpoint: str, uid: str) -> None:
        """Record that the `count`-th charge was a wrong password; at the limit, block for one more window.

        `endpoint` and `uid` are those of this guess, for the log: a client's budget is spent on
        many accounts and an account's by many clients.

        The block starts at the tripping failure, not at the window's start. FreeIPA keeps counting
        until a quiet interval passes, so a block that ended with the window would let guesses paced
        just inside each window add up to its lockout anyway. For the same reason a `sliding`
        budget's block starts over at every further failure.
        """
        marker = _blocked_key(self.scope, self.key)
        if count < self.limit and not (self.sliding and claimed_until(marker)):
            return
        if self.sliding:
            # The marker is a counter row: a sliding hit extends it, and counts 1 when it is new.
            hit = count_request(
                scope=f"{self.scope}.blocked",
                key_parts=[self.key],
                window_seconds=self.window_seconds,
                sliding=True,
            )
            if hit.count > 1:
                extend_block(block=self.name, blocked=_logged_name(self.key), until=hit.window_ends)
                return
            until = hit.window_ends
        else:
            until = claim_once(marker, ttl_seconds=self.window_seconds)
        if until is not None:
            start_block(
                group="auth",
                block=self.name,
                blocked=_logged_name(self.key),
                count=count,
                limit=self.limit,
                until=until,
                username=_logged_name(uid),
                endpoint=endpoint,
                level=self.block_level,
            )

    def clear(self, *, reason: ClearReason) -> bool:
        """Forget the wrong passwords for the account this budget belongs to; True if it was blocked."""
        marker = _blocked_key(self.scope, self.key)
        was_blocked = claimed_until(marker) is not None
        release_claim(marker)
        clear_throttle(scope=self.scope, key_parts=[self.key], counter=self.name, reason=reason, username=self.key)
        return was_blocked


def _client_budgets(request: HttpRequest) -> list[_FailureBudget]:
    """The client's budget (an IPv6 address is bucketed by its /64) and, for IPv6, its /48's."""
    client_ip = request_client_ip(request)
    window_seconds = settings.AUTH_RATE_LIMIT_CLIENT_FAILURE_WINDOW_SECONDS
    budgets = [
        _FailureBudget(
            "client",
            _CLIENT_SCOPE,
            ipv6_network(client_ip, 64) or client_ip,
            limit=settings.AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT,
            window_seconds=window_seconds,
        )
    ]
    site = ipv6_network(client_ip, 48)
    if site is not None:
        budgets.append(
            _FailureBudget(
                "client_network",
                f"{_CLIENT_SCOPE}_network",
                site,
                limit=settings.AUTH_RATE_LIMIT_CLIENT_NETWORK_FAILURE_LIMIT,
                window_seconds=window_seconds,
            )
        )
    return budgets


def _short_budget(name: str, scope: str, uid: str, *, limit: int) -> _FailureBudget:
    """A budget that keeps the account below FreeIPA's own lockout."""
    return _FailureBudget(
        name,
        scope,
        uid,
        limit=limit,
        window_seconds=settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS,
        sliding=True,
    )


def _account_budgets(uid: str) -> list[_FailureBudget]:
    """The account's short and daily budgets."""
    return [
        _short_budget("account", _ACCOUNT_SCOPE, uid, limit=settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT),
        _daily_budget(uid),
    ]


def _daily_budget(uid: str) -> _FailureBudget:
    # Fixed window: a sliding one would let occasional typos over a month add up to a block.
    return _FailureBudget(
        "account_day",
        _ACCOUNT_DAILY_SCOPE,
        uid,
        limit=settings.AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT,
        window_seconds=settings.AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_WINDOW_SECONDS,
        # Someone is being kept out for a day, which typos alone do not cause.
        block_level=logging.ERROR,
    )


def _blocked_device_budget(uid: str) -> _FailureBudget:
    """What the account's trusted devices share while its short block is on."""
    return _short_budget("device", _BLOCKED_DEVICE_SCOPE, uid, limit=1)


@dataclass(frozen=True)
class _Reservation:
    """A charge, and the count it brought the budget to."""

    budget: _FailureBudget
    count: int


@dataclass(frozen=True)
class _Refusal:
    budget: _FailureBudget
    # None when the budget was blocked, so nothing was charged.
    count: int | None = None


def _reservations(request: HttpRequest) -> list[_Reservation]:
    # Request-scoped: they must be settled or refunded before the response is sent.
    return vars(request).setdefault("_password_guess_reservations", [])


def _reserve_guesses(request: HttpRequest, uid: str, *, mailbox_proven: bool) -> _Refusal | None:
    """Charge the account's budgets for one password check about to be sent to FreeIPA.

    Returns what refuses it, holding nothing, when the check must not be made. A blocked budget is not
    charged, and only the owner's trusted device gets past its block (a password reset too, past
    the daily one). While the short block is on, all the account's trusted devices share a single
    failure per window: any more could complete FreeIPA's count and lock the account for everyone.
    """
    budgets: list[_FailureBudget] = []
    for budget in _account_budgets(uid):
        if not claimed_until(_blocked_key(budget.scope, budget.key)):
            budgets.append(budget)
        elif budget.scope == _ACCOUNT_DAILY_SCOPE and mailbox_proven:
            continue
        elif not _is_trusted_device(request, uid):
            return _Refusal(budget)
        elif budget.scope == _ACCOUNT_SCOPE:
            device_budget = _blocked_device_budget(uid)
            if claimed_until(_blocked_key(device_budget.scope, device_budget.key)):
                return _Refusal(device_budget)
            budgets.append(device_budget)

    reservations = _reservations(request)
    for budget in budgets:
        count = budget.charge()
        if count > budget.limit:
            budget.refund()
            release_password_guess_reservations(request)
            return _Refusal(budget, count)
        reservations.append(_Reservation(budget, count))
    return None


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
    client_charges = [_Reservation(budget, budget.charge()) for budget in _client_budgets(request)]
    reservations = _reservations(request)
    account_charges: list[_Reservation] = []
    for budget in _account_budgets(uid):
        reservation = next((r for r in reservations if r.budget == budget), None)
        if reservation is None:
            reservation = _Reservation(budget, budget.charge())
        else:
            reservations.remove(reservation)
        account_charges.append(reservation)
    # What is left is a trusted device's charge on a blocked account.
    account_charges += reservations
    reservations.clear()

    endpoint = endpoint_name(request)
    # Between charging and settling: it needs the counts, and comes before the blocks they start.
    log_security_event(
        logger,
        logging.INFO,
        "Wrong password counted",
        event="astra.security.auth.wrong_password",
        endpoint=endpoint,
        **{c.budget.name: Count(c.count, c.budget.limit) for c in (*account_charges, *client_charges)},
        username=_logged_name(uid),
        counts=False,
    )
    for charge in (*client_charges, *account_charges):
        charge.budget.settle_failure(charge.count, endpoint=endpoint, uid=uid)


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


def clear_client_attempts(request: HttpRequest, uid: str, *, reason: ClearReason) -> None:
    """Forget this client's attempts at `uid`, once it has shown it is the owner.

    The IPv6 site's count stays: it bounds a client that owns many addresses.
    """
    clear_throttle(scope=_LOGIN_SCOPE, key_parts=[request_client_ip(request), uid], reason=reason, username=uid)


def daily_failures(request: HttpRequest, uid: str) -> Count:
    """The wrong passwords `uid`'s daily count holds, without the charge this request still has reserved."""
    reserved = any(r.budget.scope == _ACCOUNT_DAILY_SCOPE and r.budget.key == uid for r in _reservations(request))
    return Count(
        live_count(scope=_ACCOUNT_DAILY_SCOPE, key_parts=[uid]) - reserved,
        settings.AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT,
    )


def record_completed_login(request: HttpRequest, uid: str) -> None:
    """Start over what a full login makes moot: this client's attempts and the account's daily count.

    Without the latter, an owner under attack could sign in from a known browser and still be
    refused on a new one. The short budget stays: FreeIPA may still be counting those failures.
    """
    clear_client_attempts(request, uid, reason="login")
    _daily_budget(uid).clear(reason="login")


def clear_account_block(uid: str, *, reason: ClearReason) -> bool:
    """Forget `uid`'s failure counts and their blocks; True if it was blocked.

    For when the owner is known to be at the keyboard (a completed password reset) or an admin says so.
    """
    were_blocked = [budget.clear(reason=reason) for budget in (*_account_budgets(uid), _blocked_device_budget(uid))]
    return any(were_blocked)
