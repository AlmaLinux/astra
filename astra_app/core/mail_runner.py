"""Deliver persisted bulk email runs (see ``core.mail_runs``).

Each pass takes one batch of pending recipients per unfinished run, renders it
and commits the emails together with the recipients' new state, so a process
that dies at any point leaves every recipient either emailed or still pending.
The next pass, in any process, carries on from there.
"""

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from types import SimpleNamespace

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from post_office.models import Attachment, Email

from core.account_invitations import _send_account_invitation_email, invitation_resend_blocker
from core.cache_tools import state_cache
from core.elections_services.close_tally import CLOSED_BEFORE_DELIVERY_FAILURE
from core.elections_services.emails import (
    resolve_election_email_recipients,
    send_voting_credential_email,
)
from core.elections_services.start import finish_election_start
from core.freeipa.circuit_breaker import is_freeipa_availability_error
from core.logging_extras import current_exception_log_fields
from core.mail_runs import MailRunProgress, progress_of
from core.membership_notes import add_note
from core.models import (
    AccountInvitation,
    Election,
    MailRun,
    MailRunKind,
    MailRunRecipient,
    MembershipRequest,
    VotingCredential,
)
from core.templated_email import bulk_run, bulk_save_emails, queue_composed_email

logger = logging.getLogger(__name__)

# Emails are rendered and persisted in batches so that progress is observable
# (and memory bounded) for a large recipient list. It can never be finer than
# what has actually been written to the mail queue.
MAIL_BATCH_SIZE = 10

# One pass gives up after this long and leaves the rest to the next timer tick,
# so a huge run never trips the service's start timeout.
MAX_RUNTIME_SECONDS = 600

# A run waiting for FreeIPA logs once per this long, so a long outage stays visible without a line per pass.
WAITING_LOG_INTERVAL_SECONDS = 15 * 60


class MailRecipientSkipped(Exception):
    """The recipient cannot be emailed (for instance, no address); the run carries on."""


class MailRecipientFailed(Exception):
    """The recipient's email could not be queued; the run carries on."""


type PrepareRecipient = Callable[[MailRunRecipient], Email | None]


@dataclass(frozen=True, slots=True)
class MailRunHandler:
    """What one kind of run does that the others don't."""

    # Does the per-batch setup, then returns what renders one recipient's unsaved
    # Email, or None when preparing it sent the mail itself.
    prepare_batch: Callable[[MailRun, Sequence[MailRunRecipient]], PrepareRecipient]
    # Runs in the batch's transaction, once the emails have ids.
    after_batch: Callable[[MailRun, Sequence[MailRunRecipient]], None] | None = None
    # Runs exactly once, in the transaction that finishes the run.
    finish: Callable[[MailRun, MailRunProgress], None] | None = None


def _prepare_send_mail(run: MailRun, rows: Sequence[MailRunRecipient]) -> PrepareRecipient:
    spec = run.spec

    def prepare(row: MailRunRecipient) -> Email:
        context = row.recipient["context"]
        if not context.get("email"):
            raise MailRecipientSkipped
        email = queue_composed_email(
            recipients=[context["email"]],
            sender=settings.DEFAULT_FROM_EMAIL,
            subject_source=spec["subject"],
            text_source=spec["text_content"],
            html_source=spec["html_content"],
            context=context,
            cc=spec["cc"],
            bcc=spec["bcc"],
            reply_to=spec["reply_to"],
            priority="low",
            commit=False,
        )
        # Makes the mail store attributable to the sender even after log rotation.
        email.context = {"send_mail_actor": run.actor}
        return email if isinstance(email, Email) else None

    return prepare


def _add_send_mail_notes(run: MailRun, rows: Sequence[MailRunRecipient]) -> None:
    """Note the membership request's custom email on its target's timeline."""
    noted = [row for row in rows if row.recipient["note"] and row.email_id is not None]
    if not noted:
        return
    membership_request = MembershipRequest.objects.filter(pk=run.spec["membership_request_id"]).first()
    if membership_request is None:
        return
    for row in noted:
        try:
            add_note(
                membership_request=membership_request,
                username=run.actor,
                action={"type": "contacted", "kind": run.spec["email_kind"], "email_id": row.email_id},
            )
        except Exception:
            logger.exception(
                "Send mail email-note failed membership_request_id=%s",
                membership_request.pk,
                extra=current_exception_log_fields(),
            )


def _prepare_invitation_resend(run: MailRun, rows: Sequence[MailRunRecipient]) -> PrepareRecipient:
    invitations = AccountInvitation.objects.in_bulk(row.recipient["invitation_id"] for row in rows)
    now = timezone.now()

    def prepare(row: MailRunRecipient) -> None:
        invitation = invitations.get(row.recipient["invitation_id"])
        if invitation is None or invitation_resend_blocker(invitation) is not None:
            raise MailRecipientSkipped
        result = _send_account_invitation_email(
            invitation=invitation,
            actor_username=run.actor,
            template_name=invitation.email_template_name,
            now=now,
        )
        if result != "queued":
            # The helper already recorded the failed send; surface it in the run totals.
            raise MailRecipientFailed(result)
        # The helper saved the email itself, so it must not be returned (it would be inserted again);
        # the send it just recorded names it, and the batch links it to the row from there.
        row.email_id = (
            invitation.sends.filter(sent_at=now).order_by("-pk").values_list("post_office_email_id", flat=True).first()
        )

    return prepare


def _prepare_election_email(run: MailRun, rows: Sequence[MailRunRecipient]) -> PrepareRecipient:
    spec = run.spec
    election = Election.objects.get(pk=int(run.scope))
    usernames = [row.recipient["username"] for row in rows]
    # The secret credential is looked up at render time rather than stored with the run, so
    # nothing here outlives the anonymization at close. A closed election has no credentials
    # left to look up, and its resend carries none.
    targets: Sequence[object]
    if spec["include_credentials"]:
        targets = list(
            VotingCredential.objects.filter(election=election, freeipa_username__in=usernames).only(
                "freeipa_username", "public_id"
            )
        )
    else:
        targets = [SimpleNamespace(freeipa_username=username, public_id="") for username in usernames]
    resolved, _unresolved = resolve_election_email_recipients(targets=targets)
    recipients = {recipient.username: recipient for recipient in resolved}

    def prepare(row: MailRunRecipient) -> Email | None:
        recipient = recipients.get(row.recipient["username"])
        if recipient is None:
            raise MailRecipientSkipped
        return send_voting_credential_email(
            election=election,
            username=recipient.username,
            email=recipient.email,
            credential_public_id=recipient.credential_public_id,
            tz_name=recipient.tz_name,
            user=recipient.user,
            subject_template=spec["subject_template"],
            html_template=spec["html_template"],
            text_template=spec["text_template"],
            include_credentials=spec["include_credentials"],
            priority=spec["priority"],
            commit=False,
        )

    return prepare


def _finish_election_start(run: MailRun, progress: MailRunProgress) -> None:
    finish_election_start(election=Election.objects.get(pk=int(run.scope)), delivery=progress, actor=run.actor)


HANDLERS: dict[MailRunKind, MailRunHandler] = {
    MailRunKind.send_mail: MailRunHandler(_prepare_send_mail, after_batch=_add_send_mail_notes),
    MailRunKind.invitation_resend: MailRunHandler(_prepare_invitation_resend),
    MailRunKind.election_start: MailRunHandler(_prepare_election_email, finish=_finish_election_start),
    MailRunKind.election_reminder: MailRunHandler(_prepare_election_email),
}


def _render_batch(
    run: MailRun, rows: Sequence[MailRunRecipient], prepare: PrepareRecipient
) -> list[tuple[MailRunRecipient, Email]]:
    """Render each row's email and set the row's new state; the emails are not saved yet.

    Meant to run inside `bulk_run()`, which reads each inline image and layout once per batch
    instead of once per recipient.
    """
    queued: list[tuple[MailRunRecipient, Email]] = []
    for row in rows:
        try:
            # A savepoint, so a database error in one recipient doesn't poison the batch.
            with transaction.atomic():
                email = prepare(row)
        except MailRecipientSkipped:
            row.state = MailRunRecipient.State.skipped
            continue
        except Exception:
            logger.exception("mail run %s: preparing an email failed", run.pk, extra=current_exception_log_fields())
            row.state = MailRunRecipient.State.failed
            continue
        row.state = MailRunRecipient.State.queued
        if email is not None:
            queued.append((row, email))
    return queued


def _deliver_batch(
    run: MailRun,
    handler: MailRunHandler,
    rows: Sequence[MailRunRecipient],
    queued: Sequence[tuple[MailRunRecipient, Email]],
) -> None:
    attachments = Attachment.objects.filter(pk__in=run.spec.get("attachment_ids", []))
    bulk_save_emails([email for _row, email in queued], attachments=list(attachments))
    for row, email in queued:
        row.email = email
    MailRunRecipient.objects.bulk_update(rows, ["state", "email"])
    if handler.after_batch is not None:
        handler.after_batch(run, rows)


_ELECTION_RUN_KINDS = {MailRunKind.election_start, MailRunKind.election_reminder}


def _process_batch(run_id: int) -> bool:
    """Advance one run by a batch, or finish it. False when there is nothing to do right now."""
    unlocked = MailRun.objects.filter(pk=run_id, finished_at__isnull=True).first()
    if unlocked is None:
        return False
    carries_credentials = unlocked.kind in _ELECTION_RUN_KINDS and unlocked.spec["include_credentials"]
    handler = HANDLERS[MailRunKind(unlocked.kind)]

    # The per-batch setup (for an election run, the FreeIPA lookups) goes before any lock: the election
    # row lock stalls every ballot submission. So does rendering, which reads images from storage; a
    # credential run renders before the lock too. The lock only has to guarantee that no credential
    # email is saved after a close scrubbed them, so it re-checks the status and saves.
    preview_rows = list(unlocked.recipients.filter(state=MailRunRecipient.State.pending).order_by("pk")[:MAIL_BATCH_SIZE])
    prepare: PrepareRecipient | None = handler.prepare_batch(unlocked, preview_rows) if preview_rows else None

    # One memo of inline images and layouts for the batch, whichever side of the lock renders it.
    with bulk_run():
        rendered = _render_batch(unlocked, preview_rows, prepare) if carries_credentials and prepare else None
        return _lock_and_deliver(run_id, unlocked.scope, handler, carries_credentials, preview_rows, prepare, rendered)


def _lock_and_deliver(
    run_id: int,
    run_scope: str,
    handler: MailRunHandler,
    carries_credentials: bool,
    preview_rows: Sequence[MailRunRecipient],
    prepare: PrepareRecipient | None,
    rendered: list[tuple[MailRunRecipient, Email]] | None,
) -> bool:
    """The locked part of a batch: see a close, save what was rendered, or finish the run."""
    with transaction.atomic():
        # The election lock comes before the run lock, as in close_election: a close that wins the
        # lock is seen here, and one that loses waits until this batch has committed.
        election_status = (
            Election.objects.select_for_update().values_list("status", flat=True).get(pk=int(run_scope))
            if carries_credentials
            else None
        )
        # Skipping a locked run leaves it to the pass that holds it.
        run = MailRun.objects.select_for_update(skip_locked=True).filter(pk=run_id, finished_at__isnull=True).first()
        if run is None:
            return False
        if carries_credentials and election_status != Election.Status.open:
            # Credentials are anonymized once the election is closed: nothing may be rendered for it any more.
            run.finished_at = timezone.now()
            run.failure = CLOSED_BEFORE_DELIVERY_FAILURE
            run.save(update_fields=["finished_at", "failure"])
            return True
        rows = list(run.recipients.filter(state=MailRunRecipient.State.pending).order_by("pk")[:MAIL_BATCH_SIZE])
        if rows:
            if [row.pk for row in rows] != [row.pk for row in preview_rows]:
                if rendered is not None:
                    # Another pass delivered some of them in between: nothing was saved, the next pass renders again.
                    return True
                # Prepare again, under the lock.
                prepare = handler.prepare_batch(run, rows)
            batch_rows = preview_rows if rendered is not None else rows
            queued = rendered if rendered is not None else _render_batch(run, rows, prepare)
            _deliver_batch(run, handler, batch_rows, queued)
            if run.failed_passes:
                run.failed_passes = 0
                run.save(update_fields=["failed_passes"])
            return True

        run.finished_at = timezone.now()
        run.failed_passes = 0
        run.save(update_fields=["finished_at", "failed_passes"])
        if handler.finish is not None:
            handler.finish(run, progress_of(run))
        return True


def _record_failed_pass(run_id: int, exc: Exception) -> None:
    """Count a raising pass, and give up on the run once they keep coming.

    A failed run is finished, which frees its kind and scope; its pending recipients stay
    pending, so ``requeue_mail_run`` can resume it once the cause is fixed.
    """
    with transaction.atomic():
        run = MailRun.objects.select_for_update().filter(pk=run_id, finished_at__isnull=True).first()
        if run is None:
            return
        run.failed_passes += 1
        update_fields = ["failed_passes"]
        if run.failed_passes >= settings.MAIL_RUN_MAX_FAILED_PASSES:
            run.finished_at = timezone.now()
            run.failure = f"{type(exc).__name__}: {exc}"[:255]
            update_fields += ["finished_at", "failure"]
            logger.error(
                "Mail run failed",
                extra={
                    "event": "astra.mail_run.failed",
                    "component": "mail_run",
                    "outcome": "failed",
                    "run_id": run.pk,
                    "run_kind": run.kind,
                    "run_scope": run.scope,
                    "failed_passes": run.failed_passes,
                    "exception_type": type(exc).__name__,
                    "pending_recipients": run.recipients.filter(state=MailRunRecipient.State.pending).count(),
                },
            )
        run.save(update_fields=update_fields)


def deliver_one_round() -> bool:
    """Give every unfinished run one batch, so a long run never starves a short one. False when idle."""
    progressed = False
    for run_id in MailRun.objects.filter(finished_at__isnull=True).order_by("pk").values_list("pk", flat=True):
        try:
            progressed |= _process_batch(run_id)
        except Exception as exc:
            if is_freeipa_availability_error(exc):
                # An outage is not the run's fault: it waits the outage out instead of burning
                # its failure budget. Every pass is a fresh process, so the cache dedupes the log.
                if state_cache.add(f"mail_run_waiting_for_freeipa:{run_id}", True, timeout=WAITING_LOG_INTERVAL_SECONDS):
                    logger.warning(
                        "mail run %s: waiting for FreeIPA: %s",
                        run_id,
                        exc,
                        extra={"event": "astra.mail_run.waiting_for_freeipa", "component": "mail_run", "run_id": run_id},
                    )
                continue
            # Retried on the next pass until the failure limit gives up on it.
            logger.exception("mail run %s: processing failed", run_id, extra=current_exception_log_fields())
            _record_failed_pass(run_id, exc)
    return progressed


def process_mail_runs(*, max_seconds: float = MAX_RUNTIME_SECONDS) -> None:
    """Deliver every unfinished run until none has work left or the time budget is spent."""
    deadline = time.monotonic() + max_seconds
    while time.monotonic() < deadline and deliver_one_round():
        pass
