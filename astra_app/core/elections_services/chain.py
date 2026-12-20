import datetime

from django.utils import timezone

from core.elections_timestamping import attestation_configured
from core.models import AuditLogEntry, Ballot, Election

# The daily checkpoint commits to the chain head as it stood at this UTC hour. Midnight, so a
# checkpoint only repeats the date boundary the public export already shows; any other hour would
# split each day's ballots into two halves.
CHAIN_HEAD_CHECKPOINT_UTC_HOUR = 0
CHAIN_HEAD_CHECKPOINT_EDGE_MARGIN = datetime.timedelta(hours=24)


def record_chain_head_checkpoints() -> int:
    """Publish each open election's ballot chain head once a day, and only when it has moved.

    The first sweep at or after ``CHAIN_HEAD_CHECKPOINT_UTC_HOUR`` writes the day's checkpoint for the
    head as it was at that hour. Neither the head nor the time of the sweep depends on when anyone
    voted, so a checkpoint cannot pin a ballot to the hour it was cast (the first ballot included).
    Rekor attests these rows (via the hourly sweep, which keeps the work off the vote path), so a
    ballot rewritten between the start and close attestations is caught by the next checkpoint.
    A slot less than ``CHAIN_HEAD_CHECKPOINT_EDGE_MARGIN`` after the start or before the end writes
    nothing: it would pin the ballots of the first or last window of voting to a time of day.
    Does nothing when attestation is not configured. Returns how many were written.
    """
    if not attestation_configured():
        return 0
    now = timezone.now().astimezone(datetime.UTC)
    slot = now.replace(hour=CHAIN_HEAD_CHECKPOINT_UTC_HOUR, minute=0, second=0, microsecond=0)
    if slot > now:
        slot -= datetime.timedelta(days=1)
    written = 0
    elections = Election.objects.filter(
        status=Election.Status.open,
        start_datetime__lte=slot - CHAIN_HEAD_CHECKPOINT_EDGE_MARGIN,
        end_datetime__gte=slot + CHAIN_HEAD_CHECKPOINT_EDGE_MARGIN,
    ).only("id")
    for election in elections:
        chain_head = (
            Ballot.objects.for_election(election=election)
            .filter(created_at__lt=slot)
            .order_by("-id")
            .values_list("chain_hash", flat=True)
            .first()
        )
        if chain_head is None:
            continue
        last = (
            AuditLogEntry.objects.filter(election=election, event_type="chain_head_checkpoint")
            .only("timestamp", "payload")
            .order_by("-id")
            .first()
        )
        if last is not None and (last.payload["chain_head"] == chain_head or last.timestamp >= slot):
            continue
        AuditLogEntry.objects.create(
            election=election,
            event_type="chain_head_checkpoint",
            payload={"chain_head": chain_head},
            is_public=True,
        )
        written += 1
    return written
