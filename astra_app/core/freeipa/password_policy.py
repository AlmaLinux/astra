import logging

from django.core.cache import cache

from core.freeipa.client import _with_freeipa_service_client_retry
from core.freeipa.user import FreeIPAUser
from core.logging_extras import current_exception_log_fields

logger = logging.getLogger(__name__)

# Short, so a policy change shows up quickly while form renders still skip FreeIPA.
_MIN_LENGTH_CACHE_SECONDS = 300


def password_min_length(username: str | None = None) -> int | None:
    """FreeIPA's minimum password length: the global policy, or the one in force for `username`.

    Returns None when FreeIPA cannot be asked, so forms fall back to leaving the check to FreeIPA
    rather than blocking sign-up and resets. Failures are not cached.
    """
    cache_key = f"astra:freeipa:pwpolicy_min_length:{username or ''}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    try:
        policy = _with_freeipa_service_client_retry(
            FreeIPAUser.get_client,
            lambda client: client.pwpolicy_show(o_user=username),
        )["result"]
        min_length = int(policy["krbpwdminlength"][0])
    except Exception:  # noqa: BLE001  logged; callers fall back to no known minimum length
        logger.warning("Could not read FreeIPA password policy", exc_info=True, extra=current_exception_log_fields())
        return None

    cache.set(cache_key, min_length, timeout=_MIN_LENGTH_CACHE_SECONDS)
    return min_length
