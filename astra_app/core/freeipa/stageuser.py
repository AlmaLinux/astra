"""Stage-user lifetime: dating new registrations and sweeping abandoned ones.

`sweep_stage_users` is the one place stage users are deleted; add further stale-entry rules
there rather than writing another sweep.
"""

import datetime
import logging
from dataclasses import dataclass

from django.conf import settings
from django.utils import timezone
from python_freeipa import ClientMeta, exceptions

from core.freeipa.client import with_freeipa_service_client_retry
from core.freeipa.user import FreeIPAUser

logger = logging.getLogger(__name__)

# Set by freeipa-fas; noggin writes it at registration the same way.
CREATION_TIME_ATTR = "fascreationtime"
# LDAP generalized time: FreeIPA's DateTime params accept it on write (fractional seconds are
# rejected) and return it on read, as {"__datetime__": "<value>"}.
_GENERALIZED_TIME_FORMAT = "%Y%m%d%H%M%SZ"


def stage_creation_timestamp(now: datetime.datetime | None = None) -> str:
    """Return `now` as a `fascreationtime` value."""
    moment = now or timezone.now()
    return moment.astimezone(datetime.UTC).strftime(_GENERALIZED_TIME_FORMAT)


def _created_at(entry: dict[str, object]) -> datetime.datetime | None:
    """The stage user's creation time, or None when it is missing or unreadable."""
    value = entry.get(CREATION_TIME_ATTR)
    if isinstance(value, list):
        value = value[0] if value else None
    if not isinstance(value, dict) or not isinstance(value.get("__datetime__"), str):
        return None
    try:
        return datetime.datetime.strptime(value["__datetime__"], _GENERALIZED_TIME_FORMAT).replace(tzinfo=datetime.UTC)
    except ValueError:
        return None


def stage_user_expires_at(entry: dict[str, object]) -> datetime.datetime | None:
    """When the sweep may delete the stage user, or None when it has no creation time yet."""
    created_at = _created_at(entry)
    if created_at is None:
        return None
    return created_at + datetime.timedelta(seconds=settings.REGISTRATION_STAGE_USER_MAX_AGE_SECONDS)


def _uid(entry: dict[str, object]) -> str:
    uid = entry["uid"]
    return str(uid[0] if isinstance(uid, list) else uid)


@dataclass(frozen=True, slots=True)
class StageSweepResult:
    deleted: list[str]
    stamped: list[str]


def sweep_stage_users(*, dry_run: bool) -> StageSweepResult:
    """Delete stage users older than REGISTRATION_STAGE_USER_MAX_AGE_SECONDS.

    Deleting also releases the username and email an abandoned (or squatting) registration held.
    Stage users without a readable creation time (created before registration dated them) cannot
    be aged, so they are stamped with the current time and age out on a later sweep.
    """
    now = timezone.now()
    deleted: list[str] = []
    stamped: list[str] = []

    def _sweep(client: ClientMeta) -> None:
        entries = client.stageuser_find(o_all=True, o_sizelimit=0, o_timelimit=0)["result"]
        for entry in entries:
            username = _uid(entry)
            expires_at = stage_user_expires_at(entry)
            try:
                if expires_at is None:
                    stamped.append(username)
                    if not dry_run:
                        client.stageuser_mod(username, **{CREATION_TIME_ATTR: stage_creation_timestamp(now)})
                elif expires_at < now:
                    deleted.append(username)
                    if not dry_run:
                        client.stageuser_del(username)
            except exceptions.NotFound:
                # Activated or removed since the listing; nothing left to do.
                logger.info("Stage user %s vanished during the sweep", username)

    with_freeipa_service_client_retry(FreeIPAUser.get_client, _sweep)
    return StageSweepResult(deleted=deleted, stamped=stamped)
