"""Start and observe persisted bulk email runs.

Any operator action that queues hundreds of rendered emails -- opening an
election, reminding an electorate, the Send Mail tool, resending invitations --
takes minutes. The HTTP request therefore only records a ``MailRun`` with one
row per recipient; ``core.mail_runner`` (the ``process_mail_runs`` command)
renders the mail in committed batches, and the operator's browser polls the
progress computed here from those rows.

A run is addressed by its *kind* plus a *scope*: the election id for election
runs, and the operator's username for runs that belong to a person rather than
an object.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone
from post_office.models import STATUS as POST_OFFICE_STATUS

from core.models import MailRun, MailRunKind, MailRunRecipient

# How long a finished run stays on offer, so the operator can read its outcome
# after a slow delivery without it being pinned forever.
FINISHED_RUN_VISIBLE_FOR = timedelta(hours=1)


class MailRunActive(Exception):
    """A run of this kind and scope has not finished yet."""


@dataclass(frozen=True, slots=True)
class MailRunProgress:
    state: Literal["running", "done", "failed"]
    total: int
    processed: int
    # Handed to the post_office queue, which is not the same as delivered: the three
    # counts below say what became of the queued emails (post_office's own status).
    emailed: int
    skipped: int
    # Could not be rendered or queued at all.
    failures: int
    delivered: int
    # Still waiting for (or between) delivery attempts.
    pending_delivery: int
    # Out of retries. Nothing sends these again by itself.
    delivery_failed: int
    # Why the runner gave up on a failed run.
    failure: str = ""
    # A queued recipient whose email row is gone (an election close, mail retention) counts in
    # ``emailed`` only: its outcome is unknown, and claiming it was delivered would be a guess.


def start(
    *,
    kind: MailRunKind,
    scope: str,
    actor: str,
    spec: Mapping[str, object],
    recipients: Iterable[Mapping[str, object]],
) -> MailRun:
    """Record a run and its recipients; the runner does the rest.

    Safe to call inside a transaction: a refused run only rolls back to its own savepoint.
    """
    try:
        with transaction.atomic():
            run = MailRun.objects.create(kind=kind, scope=scope, actor=actor, spec=dict(spec))
            MailRunRecipient.objects.bulk_create(
                (MailRunRecipient(run=run, recipient=dict(recipient)) for recipient in recipients),
                batch_size=1000,
            )
    except IntegrityError as exc:
        raise MailRunActive(f"A {kind} run for {scope} is still in progress.") from exc
    return run


def progress_of(run: MailRun) -> MailRunProgress:
    # One pass over the recipients, joined to their emails. A status of None is an email that
    # post_office has not dispatched yet.
    counts = run.recipients.aggregate(
        total=Count("pk"),
        pending=Count("pk", filter=Q(state=MailRunRecipient.State.pending)),
        queued=Count("pk", filter=Q(state=MailRunRecipient.State.queued)),
        skipped=Count("pk", filter=Q(state=MailRunRecipient.State.skipped)),
        failed=Count("pk", filter=Q(state=MailRunRecipient.State.failed)),
        delivered=Count("pk", filter=Q(email__status=POST_OFFICE_STATUS.sent)),
        delivery_failed=Count("pk", filter=Q(email__status=POST_OFFICE_STATUS.failed)),
        pending_delivery=Count(
            "pk",
            filter=Q(email__isnull=False)
            & (Q(email__status__in=[POST_OFFICE_STATUS.queued, POST_OFFICE_STATUS.requeued]) | Q(email__status=None)),
        ),
    )
    state: Literal["running", "done", "failed"] = "running"
    if run.failure:
        state = "failed"
    elif run.finished_at is not None:
        state = "done"
    return MailRunProgress(
        state=state,
        failure=run.failure,
        total=counts["total"],
        processed=counts["total"] - counts["pending"],
        emailed=counts["queued"],
        skipped=counts["skipped"],
        failures=counts["failed"],
        delivered=counts["delivered"],
        pending_delivery=counts["pending_delivery"],
        delivery_failed=counts["delivery_failed"],
    )


def read(*, scope: str, kind: MailRunKind) -> MailRunProgress | None:
    """Progress of the latest run the operator can still see, if any."""
    run = (
        MailRun.objects.filter(kind=kind, scope=scope)
        .filter(
            Q(finished_at__isnull=True)
            | Q(finished_at__gte=timezone.now() - FINISHED_RUN_VISIBLE_FOR, acknowledged_at__isnull=True)
        )
        .order_by("-pk")
        .first()
    )
    return progress_of(run) if run is not None else None


def acknowledge(*, scope: str, kind: MailRunKind) -> None:
    """Stop offering finished runs once the operator has seen their outcome."""
    MailRun.objects.filter(kind=kind, scope=scope, finished_at__isnull=False, acknowledged_at__isnull=True).update(
        acknowledged_at=timezone.now()
    )
