import hashlib
import ipaddress

from django.conf import settings
from django.core.cache import caches
from django.http import HttpRequest
from django.utils.connection import ConnectionProxy

# Throttle counters and single-use markers, safe from culls of the general cache (see settings.CACHES).
security_cache = ConnectionProxy(caches, "security")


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
    return str(request.META.get("REMOTE_ADDR") or "").strip()


def _throttle_key_part(part: str) -> str:
    # One IPv6 subscriber is handed a whole /64, so the interface bits are the client's to rotate;
    # bucket the network, or every fresh address would bring a fresh limit.
    try:
        address = ipaddress.ip_address(part)
    except ValueError:
        return part
    if address.version == 6:
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return part


def _normalized_key_parts(scope: str, key_parts: list[str]) -> list[str]:
    return [scope, *[_throttle_key_part(str(part).strip().lower()) for part in key_parts if str(part).strip()]]


def _rate_limit_cache_key(scope: str, key_parts: list[str]) -> str:
    material = "|".join(_normalized_key_parts(scope, key_parts)).encode("utf-8")
    digest = hashlib.sha256(material).hexdigest()
    return f"astra:rl:{scope}:{digest}"


def clear_rate_limit(*, scope: str, key_parts: list[str]) -> None:
    """Reset the `allow_request` counter for exactly these `scope` and `key_parts`."""
    security_cache.delete(_rate_limit_cache_key(scope, key_parts))


def allow_validation_mail_to(address: str) -> bool:
    """Count one address-validation mail to `address` against its shared budget.

    Registration, resends and profile email changes all draw on the same budget, so
    neither many stage users nor many accounts can aim mail at one inbox.
    """
    return allow_request(
        scope="mail.validation_to",
        key_parts=[address],
        limit=settings.AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT,
        window_seconds=settings.AUTH_RATE_LIMIT_VALIDATION_MAIL_WINDOW_SECONDS,
    )


def allow_request(
    *,
    scope: str,
    key_parts: list[str],
    limit: int,
    window_seconds: int,
) -> bool:
    """Return True if the request is allowed under the configured rate limit.

    This uses Django's cache as a shared counter. Keys are hashed to avoid
    cache backend key-length limitations.

    - `scope` identifies the endpoint/operation.
    - `key_parts` should include stable identity elements (e.g. election id, username, IP).
    """

    if limit <= 0 or window_seconds <= 0:
        return True

    cache_key = _rate_limit_cache_key(scope, key_parts)
    if security_cache.add(cache_key, 1, timeout=window_seconds):
        return True

    try:
        count = int(security_cache.incr(cache_key))
    except ValueError:
        security_cache.set(cache_key, 1, timeout=window_seconds)
        return True

    ttl_updated = False
    try:
        ttl_updated = bool(security_cache.touch(cache_key, timeout=window_seconds))
    except Exception:
        ttl_updated = False

    if not ttl_updated:
        security_cache.set(cache_key, count, timeout=window_seconds)

    return count <= limit
