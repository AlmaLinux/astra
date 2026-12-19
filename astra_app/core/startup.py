import hashlib
import logging
import time
from pathlib import Path

import requests
from django.conf import settings
from django.core.cache import cache
from python_freeipa import exceptions

from core.freeipa.agreement import FreeIPAFASAgreement
from core.freeipa.exceptions import FreeIPAUnavailableError
from core.freeipa.group import FreeIPAGroup
from core.protected_resources import membership_type_group_cns

logger = logging.getLogger(__name__)

_COC_TEXT_PATH = Path(__file__).resolve().parent / "almalinux_community_code_of_conduct.txt"

_membership_groups_synced: bool = False

_STARTUP_MAX_ATTEMPTS: int = 3
_STARTUP_RETRY_BASE_DELAY_SECONDS: float = 5.0


def _ensure_group(cn: str, *, fas_group: bool) -> None:
    group = FreeIPAGroup.get(cn)
    if group is None:
        logger.info("Startup: creating missing group %r (fas_group=%s)", cn, fas_group)
        FreeIPAGroup.create(cn=cn, fas_group=fas_group)
    elif bool(group.fas_group) != fas_group:
        raise ValueError(
            f"Group {cn!r} must {'be' if fas_group else 'not be'} a FAS group; refusing to start",
        )


def _ensure_coc_agreement() -> None:
    """Create the Code of Conduct agreement if missing; never touches an existing one (it holds the signatures)."""
    cn = settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN
    if FreeIPAFASAgreement.get(cn) is not None:
        return

    logger.info("Startup: creating missing agreement %r", cn)
    try:
        FreeIPAFASAgreement.create(cn, description=_COC_TEXT_PATH.read_text(encoding="utf-8"))
    except exceptions.DuplicateEntry:
        # Another worker booting at the same time created it first.
        pass


def ensure_membership_type_groups_exist() -> None:
    """Ensure the groups and agreement the app relies on exist in FreeIPA.

    Membership-type groups must exist and not be FAS groups; the election and
    membership committee groups must be FAS groups; the Code of Conduct agreement
    must exist. Migrations used to do this and wiped every agreement when run on
    an empty database, so none of it is deleted or modified here, only created.

    A membership-type group that is a FAS group is chosen in the admin, so it is
    logged at ERROR level and skipped rather than stopping every worker from booting;
    the committee groups come from settings, where a mismatch still refuses to start.

    Retries up to _STARTUP_MAX_ATTEMPTS times with exponential backoff on
    transient FreeIPA failures. If all attempts fail, logs at ERROR level
    (alertable) and returns — startup continues without the sync. There is no
    retry after boot (the caller is wsgi.py only, nothing runs on a request): the
    sync is only attempted again the next time a worker boots, and a failed or
    problematic sync is never remembered in the cache below, so that boot tries again.

    A successful sync is remembered in the shared cache (default TTL, one hour
    in production), so a worker respawned by max_requests or a timeout doesn't
    repeat the FreeIPA round-trips (which take minutes to give up on when
    FreeIPA is slow) before it can serve; it re-syncs at most hourly.
    """

    global _membership_groups_synced
    if _membership_groups_synced:
        return

    group_cns = sorted(membership_type_group_cns())
    fas_group_cns = [settings.FREEIPA_ELECTION_COMMITTEE_GROUP, settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]
    coc_cn = settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN

    # Keyed by everything synced, so a changed configuration is synced anyway.
    key_material = "\n".join([",".join(group_cns), ",".join(fas_group_cns), coc_cn])
    cache_key = f"startup-membership-groups-synced:{hashlib.sha256(key_material.encode()).hexdigest()}"
    if cache.get(cache_key):
        _membership_groups_synced = True
        return

    last_exc: Exception | None = None
    for attempt in range(1, _STARTUP_MAX_ATTEMPTS + 1):
        try:
            bad_group_chosen = False
            for cn in group_cns:
                try:
                    _ensure_group(cn, fas_group=False)
                except ValueError as exc:
                    logger.error("Startup: membership type group is unusable until fixed in the admin: %s", exc)
                    bad_group_chosen = True
            for cn in fas_group_cns:
                _ensure_group(cn, fas_group=True)
            _ensure_coc_agreement()

            _membership_groups_synced = True
            if not bad_group_chosen:
                cache.set(cache_key, True)
            return
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, FreeIPAUnavailableError) as exc:
            last_exc = exc
            if attempt < _STARTUP_MAX_ATTEMPTS:
                delay = _STARTUP_RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1))
                logger.warning(
                    "Startup: FreeIPA unavailable (attempt %d/%d); retrying in %.0fs",
                    attempt,
                    _STARTUP_MAX_ATTEMPTS,
                    delay,
                    exc_info=True,
                )
                time.sleep(delay)

    logger.error(
        "Startup: FreeIPA unavailable after %d attempts; skipping membership group sync."
        " Will retry when a worker next boots.",
        _STARTUP_MAX_ATTEMPTS,
        exc_info=last_exc,
    )
