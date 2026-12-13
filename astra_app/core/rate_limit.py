import hashlib

from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest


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


def _normalized_key_parts(scope: str, key_parts: list[str]) -> list[str]:
    return [scope, *[str(part).strip().lower() for part in key_parts if str(part).strip()]]


def _rate_limit_cache_key(scope: str, key_parts: list[str]) -> str:
    material = "|".join(_normalized_key_parts(scope, key_parts)).encode("utf-8")
    digest = hashlib.sha256(material).hexdigest()
    return f"astra:rl:{scope}:{digest}"


def clear_rate_limit(*, scope: str, key_parts: list[str]) -> None:
    """Reset the `allow_request` counter for exactly these `scope` and `key_parts`."""
    cache.delete(_rate_limit_cache_key(scope, key_parts))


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
    if cache.add(cache_key, 1, timeout=window_seconds):
        return True

    try:
        count = int(cache.incr(cache_key))
    except ValueError:
        cache.set(cache_key, 1, timeout=window_seconds)
        return True

    ttl_updated = False
    try:
        ttl_updated = bool(cache.touch(cache_key, timeout=window_seconds))
    except Exception:
        ttl_updated = False

    if not ttl_updated:
        cache.set(cache_key, count, timeout=window_seconds)

    return count <= limit
