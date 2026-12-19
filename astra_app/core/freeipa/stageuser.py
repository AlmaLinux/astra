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

from core.freeipa.client import _with_freeipa_service_client_retry
from core.freeipa.user import FreeIPAUser

logger = logging.getLogger(__name__)

# Set by freeipa-fas; noggin writes it at registration the same way.
CREATION_TIME_ATTR = "fascreationtime"


def stage_creation_timestamp(now: datetime.datetime | None = None) -> str:
    """Return `now` (UTC) in the format noggin stores in `fascreationtime`."""
    moment = now or timezone.now()
    return f"{moment.astimezone(datetime.UTC).replace(tzinfo=None).isoformat()}Z"


def _created_at(entry: dict[str, object]) -> datetime.datetime | None:
    """The stage user's creation time, or None when it is missing or unreadable."""
    value = entry.get(CREATION_TIME_ATTR)
    if isinstance(value, list):
        value = value[0] if value else None
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    # Naive values are UTC by convention (see stage_creation_timestamp).
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.UTC)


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
    cutoff = now - datetime.timedelta(seconds=settings.REGISTRATION_STAGE_USER_MAX_AGE_SECONDS)
    deleted: list[str] = []
    stamped: list[str] = []

    def _sweep(client: ClientMeta) -> None:
        entries = client.stageuser_find(o_all=True, o_sizelimit=0, o_timelimit=0)["result"]
        for entry in entries:
            username = _uid(entry)
            created_at = _created_at(entry)
            try:
                if created_at is None:
                    stamped.append(username)
                    if not dry_run:
                        client.stageuser_mod(username, **{CREATION_TIME_ATTR: stage_creation_timestamp(now)})
                elif created_at < cutoff:
                    deleted.append(username)
                    if not dry_run:
                        client.stageuser_del(username)
            except exceptions.NotFound:
                # Activated or removed since the listing; nothing left to do.
                logger.info("Stage user %s vanished during the sweep", username)

    _with_freeipa_service_client_retry(FreeIPAUser.get_client, _sweep)
    return StageSweepResult(deleted=deleted, stamped=stamped)
