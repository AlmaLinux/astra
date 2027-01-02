import hashlib
import ipaddress
import logging
from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.db.models import F
from django.http import HttpRequest
from django.utils import timezone

from core.logging_extras import log_security_event
from core.models import RateLimitCounter
from core.text import normalize_str

_TABLE = connection.ops.quote_name(RateLimitCounter._meta.db_table)
logger = logging.getLogger(__name__)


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


def _normalized_key_parts(scope: str, key_parts: list[str]) -> list[str]:
    return [scope, *[_throttle_key_part(str(part).strip().lower()) for part in key_parts if str(part).strip()]]


def _rate_limit_cache_key(scope: str, key_parts: list[str]) -> str:
    material = "|".join(_normalized_key_parts(scope, key_parts)).encode("utf-8")
    digest = hashlib.sha256(material).hexdigest()
    return f"astra:rl:{scope}:{digest}"


def clear_rate_limit(*, scope: str, key_parts: list[str]) -> None:
    """Reset the `allow_request` counter for exactly these `scope` and `key_parts`."""
    RateLimitCounter.objects.filter(key=_rate_limit_cache_key(scope, key_parts)).delete()


_VALIDATION_MAIL_SCOPE = "mail.validation_to"


def _validation_mail_key_parts(address: str) -> list[str]:
    """The canonical inbox (lowercase, no `+tag`), so `a+1@` and `a+2@` share one budget."""
    local, at, domain = address.strip().lower().rpartition("@")
    return [f"{local.partition('+')[0]}{at}{domain}"]


def allow_validation_mail_to(address: str) -> bool:
    """Count one address-validation mail to `address` against its shared budget.

    Registration, resends and profile email changes all draw on the same budget, so
    neither many stage users nor many accounts can aim mail at one inbox.
    The address mailed stays as typed.
    """
    return allow_request(
        scope=_VALIDATION_MAIL_SCOPE,
        key_parts=_validation_mail_key_parts(address),
        limit=settings.AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT,
        window_seconds=settings.AUTH_RATE_LIMIT_VALIDATION_MAIL_WINDOW_SECONDS,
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
    if count_request(scope="mail.untrusted_volume", key_parts=[], window_seconds=60 * 60) == threshold:
        log_security_event(
            logger,
            logging.ERROR,
            "High volume of mail caused by untrusted users",
            event="astra.security.mail.untrusted_volume_high",
            mails_in_window=threshold,
            # Many people's doing; the address is only that of the last one.
            username="",
        )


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
    """

    if limit <= 0 or window_seconds <= 0:
        return True

    if count_request(scope=scope, key_parts=key_parts, window_seconds=window_seconds) > limit:
        return False

    # Only a client within its own budget draws on its network's, so a refused one cannot spend it.
    network_parts = _ipv6_network_parts(key_parts)
    if network_parts is None:
        return True
    network_limit = limit * settings.AUTH_RATE_LIMIT_NETWORK_MULTIPLIER
    return count_request(scope=f"{scope}.network", key_parts=network_parts, window_seconds=window_seconds) <= network_limit


def refund_request(*, scope: str, key_parts: list[str]) -> None:
    """Take back one hit from the live window, for a charge that turned out not to be needed."""
    RateLimitCounter.objects.filter(
        key=_rate_limit_cache_key(scope, key_parts), window_ends__gt=timezone.now(), count__gt=0
    ).update(count=F("count") - 1)


def count_request(*, scope: str, key_parts: list[str], window_seconds: int, sliding: bool = False) -> int:
    """Add one hit to the window and return the window's hit count including this one.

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
            RETURNING count
            """,  # noqa: S608 - table name is not user input
            [_rate_limit_cache_key(scope, key_parts), now + timedelta(seconds=window_seconds), now, now, sliding],
        )
        (count,) = cursor.fetchone()
    return count


def live_count(*, scope: str, key_parts: list[str]) -> int:
    """The hits in the live window so far."""
    counter = RateLimitCounter.objects.filter(
        key=_rate_limit_cache_key(scope, key_parts), window_ends__gt=timezone.now()
    ).first()
    return 0 if counter is None else counter.count


def is_claimed(key: str) -> bool:
    """True while a marker set by `claim_once` is still live."""
    return RateLimitCounter.objects.filter(key=key, window_ends__gt=timezone.now()).exists()


def release_claim(key: str) -> None:
    """Free a marker set by `claim_once`, for work that failed before it had any effect."""
    RateLimitCounter.objects.filter(key=key).delete()


def claim_once(key: str, *, ttl_seconds: int) -> bool:
    """Atomically claim a single-use marker; False if it is already claimed and still live."""
    now = timezone.now()
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            INSERT INTO {_TABLE} (key, count, window_ends) VALUES (%s, 1, %s)
            ON CONFLICT (key) DO UPDATE SET count = 1, window_ends = EXCLUDED.window_ends
            WHERE {_TABLE}.window_ends <= %s
            RETURNING 1
            """,  # noqa: S608 - table name is not user input
            [key, now + timedelta(seconds=ttl_seconds), now],
        )
        return cursor.fetchone() is not None
