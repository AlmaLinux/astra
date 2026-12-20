import datetime
import json
import logging
from collections.abc import Mapping

from django.core.serializers.json import DjangoJSONEncoder

from core.logging_extras import current_exception_log_fields
from core.models import AuditLogEntry, Election

logger = logging.getLogger(__name__)


def _json_safe(value: Mapping[str, object]) -> dict[str, object]:
    """*value* with Decimals, datetimes and tuples turned into JSON types, as stored in
    JSONFields (post-office email contexts, tally results)."""
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder))


def _record_election_failure(
    *,
    election: Election,
    event_type: str,
    exc: Exception,
    actor: str | None,
    scheduled_for: datetime.datetime | None = None,
) -> None:
    """Write the failure audit entry outside the failed transaction.

    A failing audit write is logged and swallowed so the caller can still raise the original error.
    A scheduled (automatic) attempt is retried hourly, so it records one entry per schedule; the
    caller logs every attempt.
    """
    payload: dict[str, object] = {"error": str(exc), "error_type": type(exc).__name__}
    if actor:
        payload["actor"] = actor
    try:
        if scheduled_for is not None:
            payload["scheduled_for"] = scheduled_for.isoformat()
            if AuditLogEntry.objects.filter(
                election=election, event_type=event_type, payload__scheduled_for=payload["scheduled_for"]
            ).exists():
                return
        AuditLogEntry.objects.create(election=election, event_type=event_type, payload=payload, is_public=False)
    except Exception:
        logger.exception(
            "Recording %s failed for election id=%s",
            event_type,
            election.id,
            extra=current_exception_log_fields(),
        )
