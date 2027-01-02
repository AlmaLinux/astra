import hashlib
import ipaddress
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Literal, NamedTuple

from django.conf import settings
from django.db import Error, connection, transaction
from django.db.models import F, QuerySet
from django.http import HttpRequest
from django.utils import timezone

from config.logging_context import (
    Count,
    RequestLogContext,
    get_request_log_context,
    reset_request_log_context,
    set_request_log_context,
)
from core.logging_extras import (
    account_fields,
    current_endpoint,
    current_exception_log_fields,
    log_security_event,
    loggable,
    remember_charge,
    remember_typed_identifier,
)
from core.models import RateLimitCounter, ThrottleBlock
from core.text import normalize_str

_TABLE = connection.ops.quote_name(RateLimitCounter._meta.db_table)
logger = logging.getLogger(__name__)

# The part of a throttle message's event that says what the limit guards: signing in and account
# recovery, signing up, or anything else.
type ThrottleGroup = Literal["auth", "registration", "rate_limit"]

# Who or what lifted a block before it ran out.
type ClearReason = Literal["reset", "login", "approval", "admin", "new_registration", "password_replaced"]


class Hit(NamedTuple):
    """A counter after one more hit: the window's hits including it, and when the window ends."""

    count: int
    window_ends: datetime


def request_client_ip(request: HttpRequest) -> str:
    """Return the client address for throttles and logs, or "" when unknown.

    Only the rightmost TRUSTED_PROXY_HOPS entries of X-Forwarded-For were written by our own
    proxies; anything left of them is client-controlled, so trusting it (e.g. the first entry)
    would let a client pick a fresh throttle bucket per request.
    """
    hops = settings.TRUSTED_PROXY_HOPS
    if hops > 0:
        forwarded_for = [part.strip() for part in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")]
        # A shorter header did not pass through all our proxies, so none of it is trustworthy.
        if len(forwarded_for) >= hops and forwarded_for[-hops]:
            return forwarded_for[-hops]
    return normalize_str(request.META.get("REMOTE_ADDR"))


def ipv6_network(part: str, prefix: int) -> str | None:
    """The `prefix`-bit network `part` belongs to if it is an IPv6 address, else None."""
    try:
        address = ipaddress.ip_address(part)
    except ValueError:
        return None
    if address.version != 6:
        return None
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))


def _throttle_key_part(part: str) -> str:
    # One IPv6 subscriber is handed a whole /64, so the interface bits are the client's to rotate;
    # bucket the network, or every fresh address would bring a fresh limit.
    return ipv6_network(part, 64) or part


def _ipv6_network_parts(key_parts: list[str]) -> list[str] | None:
    """`key_parts` with each IPv6 address replaced by its /48, or None when none is IPv6.

    A /48 holds 65,536 /64s, so a client with a tunnel-broker prefix could otherwise
    take a fresh per-/64 budget for every request.
    """
    networks = [ipv6_network(str(part).strip(), 48) for part in key_parts]
    if not any(networks):
        return None
    return [network or part for network, part in zip(networks, key_parts, strict=True)]


def _normalized_key_parts(key_parts: list[str]) -> list[str]:
    return [_throttle_key_part(str(part).strip().lower()) for part in key_parts if str(part).strip()]


def _rate_limit_cache_key(scope: str, key_parts: list[str]) -> str:
    material = "|".join([scope, *_normalized_key_parts(key_parts)]).encode("utf-8")
    digest = hashlib.sha256(material).hexdigest()
    return f"astra:rl:{scope}:{digest}"


def _counter_name(scope: str) -> str:
    """What the log calls a counter that is given no other name."""
    return scope.removeprefix("auth.").replace(".", "_")


def _blocked_name(key_parts: list[str]) -> str:
    """Whom a spent counter refuses, for the log."""
    return ",".join(_normalized_key_parts(key_parts)) or "everyone"


def clear_rate_limit(*, scope: str, key_parts: list[str]) -> None:
    """Reset the `allow_request` counter for exactly these `scope` and `key_parts`.

    For one that logs its blocks, use `clear_throttle`.
    """
    RateLimitCounter.objects.filter(key=_rate_limit_cache_key(scope, key_parts)).delete()


_VALIDATION_MAIL_SCOPE = "mail.validation_to"


def _validation_mail_key_parts(address: str) -> list[str]:
    """The canonical inbox (lowercase, no `+tag`), so `a+1@` and `a+2@` share one budget."""
    local, at, domain = address.strip().lower().rpartition("@")
    return [f"{local.partition('+')[0]}{at}{domain}"]


def allow_validation_mail_to(address: str, *, group: ThrottleGroup, username: str, endpoint: str = "") -> bool:
    """Count one address-validation mail to `address` against its shared budget.

    Registration, resends and profile email changes all draw on the same budget, so
    neither many stage users nor many accounts can aim mail at one inbox.
    The address mailed stays as typed.
    """
    return charge_counter(
        group=group,
        scope=_VALIDATION_MAIL_SCOPE,
        key_parts=_validation_mail_key_parts(address),
        limit=settings.AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT,
        window_seconds=settings.AUTH_RATE_LIMIT_VALIDATION_MAIL_WINDOW_SECONDS,
        username=username,
        endpoint=endpoint,
    )


def refund_validation_mail_to(address: str) -> None:
    """Take back an `allow_validation_mail_to` charge for a mail that will not be sent."""
    refund_request(scope=_VALIDATION_MAIL_SCOPE, key_parts=_validation_mail_key_parts(address))


def count_untrusted_mail() -> None:
    """Count one queued mail that an anonymous visitor or a self-registered account caused.

    Such mail decides the SES bounce and complaint rates, and SES pauses an account that lets them
    climb. This only alerts, once per hourly window: refusing here would let a stranger cut off
    everyone's password resets.
    """
    threshold = settings.MAIL_UNTRUSTED_VOLUME_ALERT_THRESHOLD
    # The upsert hands each count to one caller, so exactly one of them sees the threshold.
    if count_request(scope="mail.untrusted_volume", key_parts=[], window_seconds=60 * 60).count == threshold:
        log_security_event(
            logger,
            logging.ERROR,
            "High volume of mail caused by untrusted users",
            event="astra.security.mail.untrusted_volume_high",
            mails_in_window=threshold,
            # Many people's doing; the address is only that of the last one.
            username="",
            counts=False,
        )


def _budgets(scope: str, key_parts: list[str], limit: int) -> list[tuple[str, list[str], int]]:
    """What one request is charged to: its own counter and, for an IPv6 address, its /48's.

    Only a client within its own budget may draw on its network's, or a refused one could spend it.
    """
    budgets = [(scope, key_parts, limit)]
    network_parts = _ipv6_network_parts(key_parts)
    if network_parts is not None:
        budgets.append((f"{scope}.network", network_parts, limit * settings.AUTH_RATE_LIMIT_NETWORK_MULTIPLIER))
    return budgets


def allow_request(
    *,
    scope: str,
    key_parts: list[str],
    limit: int,
    window_seconds: int,
) -> bool:
    """Return True if the request is allowed under the configured rate limit.

    Fixed window: the first hit opens it and rejected hits do not extend it. The counter is
    bumped by one atomic upsert, so parallel requests cannot all read the same count. Database
    errors propagate (fail closed), since these limits guard credentials.

    - `scope` identifies the endpoint/operation.
    - `key_parts` should include stable identity elements (e.g. election id, username, IP).

    It says nothing in the log, which suits only what refuses nobody, and the limits on voting: a
    line with a name and a time would tell who voted when. Everything else uses `charge_counter`.
    """

    if limit <= 0 or window_seconds <= 0:
        return True

    return all(
        count_request(scope=scope, key_parts=key_parts, window_seconds=window_seconds).count <= limit
        for scope, key_parts, limit in _budgets(scope, key_parts, limit)
    )


def charge_counter(
    *,
    group: ThrottleGroup,
    scope: str,
    key_parts: list[str],
    limit: int,
    window_seconds: int,
    username: str,
    endpoint: str = "",
    counter: str = "",
    blocked: list[str] | None = None,
    block_level: int = logging.WARNING,
    waived: bool = False,
) -> bool:
    """`allow_request`, which also logs who is refused and keeps the count for the request's messages.

    `username` is the account the request is for, or what was typed to name one. The messages call the
    counter `counter`, by default after its `scope`, and the route `endpoint`, by default its name.
    `blocked` replaces `key_parts` in them, when those hold a secret such as a link's token.
    `waived` is for a caller that lets the request through whatever the answer: it is no refusal.
    """
    if limit <= 0 or window_seconds <= 0:
        return True

    counter = counter or _counter_name(scope)
    return all(
        judge_hit(
            count_request(scope=scope, key_parts=key_parts, window_seconds=window_seconds),
            group=group,
            counter=name.replace(".", "_"),
            blocked=_blocked_name(shown_parts),
            limit=limit,
            window_seconds=window_seconds,
            username=username,
            endpoint=endpoint or current_endpoint(),
            block_level=block_level,
            waived=waived,
        )
        for (scope, key_parts, limit), (name, shown_parts, _limit) in zip(
            _budgets(scope, key_parts, limit),
            _budgets(counter, key_parts if blocked is None else blocked, limit),
            strict=True,
        )
    )


def judge_hit(
    hit: Hit,
    *,
    group: ThrottleGroup,
    counter: str,
    blocked: str,
    limit: int,
    window_seconds: int,
    username: str,
    endpoint: str,
    block_level: int = logging.WARNING,
    waived: bool = False,
) -> bool:
    """Whether `hit` is within the limit, logging the refusal when it isn't and the block when it starts."""
    remember_charge(counter, Count(hit.count, limit))
    if hit.count <= limit:
        return True
    # The upsert hands each count to one caller, so exactly one of them starts the block.
    if hit.count == limit + 1:
        start_block(
            group=group,
            block=counter,
            blocked=blocked,
            count=hit.count,
            limit=limit,
            until=hit.window_ends,
            username=username,
            endpoint=endpoint,
            level=block_level,
        )
    if not waived:
        log_denied(
            group=group,
            counter=counter,
            count=hit.count,
            limit=limit,
            window_seconds=window_seconds,
            username=username,
            endpoint=endpoint,
        )
    return False


def log_denied(
    *,
    group: ThrottleGroup,
    counter: str,
    count: int | None,
    limit: int,
    window_seconds: int,
    username: str,
    endpoint: str,
) -> None:
    """Log one refused request; `count` is None when a block refused it before anything was charged."""
    log_security_event(
        logger,
        logging.WARNING,
        "Rate limit denied",
        event=f"astra.security.{group}.denied",
        endpoint=endpoint,
        counter=counter,
        count=count,
        limit=limit,
        window=window_seconds,
        username=username,
        counts=False,
    )


def start_block(
    *,
    group: ThrottleGroup,
    block: str,
    blocked: str,
    count: int,
    limit: int,
    until: datetime,
    username: str,
    endpoint: str,
    level: int,
) -> None:
    """Log the start of a block that a counter put on `blocked`, and remember it so that its end is logged too."""
    context = get_request_log_context()
    name, _typed, unresolved = account_fields(username)
    with _log_table_failure(), transaction.atomic():
        _row, is_new = ThrottleBlock.objects.get_or_create(
            block=block,
            blocked=loggable(blocked),
            ends_at=until,
            defaults={
                "group": group,
                "client_ip": (context and context["client_ip"]) or "",
                "username": loggable(name),
                "username_resolved": not unresolved,
                "endpoint": endpoint,
                "started_at": timezone.now(),
            },
        )
        if not is_new:
            return
    log_security_event(
        logger,
        level,
        "Block started",
        event=f"astra.security.{group}.block_started",
        block=block,
        blocked=blocked,
        count=count,
        limit=limit,
        until=until,
        endpoint=endpoint,
        username=username,
        counts=False,
    )


def extend_block(*, block: str, blocked: str, until: datetime) -> None:
    """Move the end of a block that goes on longer than its start said."""
    with _log_table_failure(), transaction.atomic():
        # Two failures at once can get here in either order.
        ThrottleBlock.objects.filter(
            block=block, blocked=loggable(blocked), ends_at__gt=timezone.now(), ends_at__lt=until
        ).update(ends_at=until)


def clear_throttle(
    *, scope: str, key_parts: list[str], reason: ClearReason, username: str, counter: str = ""
) -> None:
    """Forget a counter that can block somebody, and log the end of the block if it had started one.

    `username` is the account that gets in again, and `counter` what the log calls the counter.
    """
    clear_rate_limit(scope=scope, key_parts=key_parts)
    rows = ThrottleBlock.objects.filter(
        block=counter or _counter_name(scope), blocked=loggable(_blocked_name(key_parts))
    ).select_for_update()
    _end_blocks(rows, reason=reason, username=username)


def expire_blocks() -> None:
    """Log the end of each block that ran out, once even if two jobs run at the same time."""
    rows = ThrottleBlock.objects.filter(ends_at__lte=timezone.now()).select_for_update(skip_locked=True)
    _end_blocks(rows, reason="expired")


def _end_blocks(rows: QuerySet[ThrottleBlock], *, reason: Literal["expired"] | ClearReason, username: str = "") -> None:
    """Delete the rows of blocks that are over, and then log them: `expired` if they ran out first, else `reason`."""
    now = timezone.now()
    with _log_table_failure():
        with transaction.atomic():
            ended = list(rows.order_by("started_at", "pk"))
            ThrottleBlock.objects.filter(pk__in=[row.pk for row in ended]).delete()
        for row in ended:
            if row.ends_at > now:
                _log_block_cleared(row, reason=reason, ended=now, username=username)
                continue
            # Nobody lifted it, so the line is about the request that caused it, not the one that found it.
            token = set_request_log_context(
                RequestLogContext(
                    client_ip=row.client_ip or None, user_id=None, request_id=None, request_path="", request_method=""
                )
            )
            try:
                if not row.username_resolved:
                    remember_typed_identifier(row.username, username=None)
                _log_block_cleared(row, reason="expired", ended=row.ends_at, username=row.username)
            finally:
                reset_request_log_context(token)


def _log_block_cleared(row: ThrottleBlock, *, reason: str, ended: datetime, username: str) -> None:
    log_security_event(
        logger,
        logging.WARNING if reason == "admin" else logging.INFO,
        "Block cleared",
        event=f"astra.security.{row.group}.block_cleared",
        block=row.block,
        blocked=row.blocked,
        reason=reason,
        started=row.started_at,
        ended=ended,
        username=username,
        counts=False,
    )


@contextmanager
def _log_table_failure() -> Iterator[None]:
    """Log a failure of the ThrottleBlock table, which must change no answer.

    Use it around `transaction.atomic()`, or the failed statement would spoil a transaction the caller is in.
    """
    try:
        yield
    except Error:
        logger.exception("The table of throttle blocks could not be used", extra=current_exception_log_fields())


def refund_request(*, scope: str, key_parts: list[str]) -> None:
    """Take back one hit from the live window, for a charge that turned out not to be needed."""
    RateLimitCounter.objects.filter(
        key=_rate_limit_cache_key(scope, key_parts), window_ends__gt=timezone.now(), count__gt=0
    ).update(count=F("count") - 1)


def count_request(*, scope: str, key_parts: list[str], window_seconds: int, sliding: bool = False) -> Hit:
    """Add one hit to the window.

    The window is fixed by default. A `sliding` window restarts at every hit, so it only closes
    after `window_seconds` without one; use it to mirror a counter that behaves that way upstream.
    """
    now = timezone.now()
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            INSERT INTO {_TABLE} (key, count, window_ends) VALUES (%s, 1, %s)
            ON CONFLICT (key) DO UPDATE SET
                count = CASE WHEN {_TABLE}.window_ends <= %s THEN 1 ELSE {_TABLE}.count + 1 END,
                window_ends = CASE WHEN {_TABLE}.window_ends <= %s OR %s THEN EXCLUDED.window_ends
                                   ELSE {_TABLE}.window_ends END
            RETURNING count, window_ends
            """,  # noqa: S608 - table name is not user input
            [_rate_limit_cache_key(scope, key_parts), now + timedelta(seconds=window_seconds), now, now, sliding],
        )
        return Hit(*cursor.fetchone())


def live_count(*, scope: str, key_parts: list[str]) -> int:
    """The hits in the live window so far."""
    counter = RateLimitCounter.objects.filter(
        key=_rate_limit_cache_key(scope, key_parts), window_ends__gt=timezone.now()
    ).first()
    return 0 if counter is None else counter.count


def claimed_until(key: str) -> datetime | None:
    """When a marker set by `claim_once` ends; None if it is not live."""
    return (
        RateLimitCounter.objects.filter(key=key, window_ends__gt=timezone.now())
        .values_list("window_ends", flat=True)
        .first()
    )


def release_claim(key: str) -> None:
    """Free a marker set by `claim_once`, for work that failed before it had any effect."""
    RateLimitCounter.objects.filter(key=key).delete()


def claim_once(key: str, *, ttl_seconds: int) -> datetime | None:
    """Atomically claim a single-use marker and return when the claim ends; None if it is already claimed and still live."""
    now = timezone.now()
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            INSERT INTO {_TABLE} (key, count, window_ends) VALUES (%s, 1, %s)
            ON CONFLICT (key) DO UPDATE SET count = 1, window_ends = EXCLUDED.window_ends
            WHERE {_TABLE}.window_ends <= %s
            RETURNING window_ends
            """,  # noqa: S608 - table name is not user input
            [key, now + timedelta(seconds=ttl_seconds), now],
        )
        row = cursor.fetchone()
        return None if row is None else row[0]
