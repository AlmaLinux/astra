import datetime
import logging
from typing import override

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from django.utils import timezone

from core import signals as astra_signals
from core.elections_services.ballots import election_quorum_status
from core.elections_services.chain import record_chain_head_checkpoints
from core.elections_services.close_tally import close_election
from core.elections_services.start import start_scheduled_election
from core.elections_timestamping import attest_pending_entries
from core.logging_extras import current_exception_log_fields
from core.models import AuditLogEntry, Election, ElectionAutoEndDeferral
from core.signals import send_on_commit

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Run due opt-in election lifecycle transitions."

    @override
    def add_arguments(self, parser) -> None:
        parser.add_argument("--dry-run", action="store_true")

    @override
    def handle(self, *args, **options) -> None:
        dry_run = bool(options["dry_run"])
        verbosity = int(options["verbosity"])
        if not settings.ELECTION_LIFECYCLE_AUTOMATION_ENABLED:
            logger.info("election_lifecycle_automation: disabled")
            # Attestation is independent of the opt-in transitions, so it still runs.
            if not dry_run and not self._attest(verbosity=verbosity):
                raise CommandError("election_lifecycle_automation: attestation sweep failed")
            return

        now = timezone.now()
        due_starts = list(Election.objects.active().filter(
            status=Election.Status.draft,
            auto_start_enabled=True,
            start_datetime__lte=now,
        ).values("id", "name", "start_datetime"))
        due_ends = list(Election.objects.active().filter(
            status=Election.Status.open,
            auto_end_enabled=True,
            end_datetime__lte=now,
        ).values("id", "name", "end_datetime"))
        self.stdout.write(f"Due automatic starts: {len(due_starts)}")
        self.stdout.write(f"Due automatic ends: {len(due_ends)}")
        # Collected so one bad election never stalls the others, yet the run still exits non-zero.
        failures: list[str] = []
        for due_start in due_starts:
            election_id = int(due_start["id"])
            name = str(due_start["name"])
            scheduled_for = due_start["start_datetime"]
            try:
                if dry_run:
                    logger.info("election_lifecycle_automation: election_id=%s action=start evaluated_at=%s", election_id, now.isoformat())
                    if verbosity >= 2:
                        self.stdout.write(
                            f"Election {election_id} ({name}): scheduled start: {scheduled_for.isoformat()}; would start."
                        )
                else:
                    result = start_scheduled_election(election_id=election_id)
                    if result["status"] == "invalid":
                        self._report_failed_start(
                            election_id=election_id,
                            scheduled_for=scheduled_for,
                            reason=str(result.get("reason") or ""),
                        )
                    if verbosity >= 2:
                        reason = str(result.get("reason") or "").strip()
                        suffix = f" ({reason})" if reason else ""
                        self.stdout.write(
                            f"Election {election_id} ({name}): scheduled start: {scheduled_for.isoformat()}; "
                            f"start {result['status']}{suffix}."
                        )
            except Exception:
                failures.append(f"start of election {election_id}")
                logger.exception(
                    "election_lifecycle_automation: start failed election_id=%s",
                    election_id,
                    extra=current_exception_log_fields(),
                )
                self.stderr.write(
                    f"Election {election_id} ({name}): scheduled start: {scheduled_for.isoformat()}; "
                    "automatic start failed; see logs."
                )
        for due_end in due_ends:
            election_id = int(due_end["id"])
            name = str(due_end["name"])
            scheduled_for = due_end["end_datetime"]
            try:
                outcome = self._process_due_end(election_id=election_id, now=now, dry_run=dry_run)
                if verbosity >= 2:
                    self.stdout.write(
                        f"Election {election_id} ({name}): scheduled end: {scheduled_for.isoformat()}; {outcome}."
                    )
            except Exception:
                failures.append(f"end of election {election_id}")
                logger.exception(
                    "election_lifecycle_automation: end failed election_id=%s",
                    election_id,
                    extra=current_exception_log_fields(),
                )
                self.stderr.write(
                    f"Election {election_id} ({name}): scheduled end: {scheduled_for.isoformat()}; "
                    "automatic end failed; see logs."
                )

        if not due_starts and not due_ends:
            self.stdout.write(f"No election lifecycle actions are due as of {now.isoformat()}.")

        # Last, so a Rekor outage cannot delay the transitions above.
        if not dry_run and not self._attest(verbosity=verbosity):
            failures.append("attestation sweep")

        if failures:
            raise CommandError(f"election_lifecycle_automation: failed: {', '.join(failures)}")

    def _report_failed_start(self, *, election_id: int, scheduled_for: datetime.datetime, reason: str) -> None:
        """Log every failed attempt, but record and announce a schedule's failure only once.

        The draft stays due and is retried hourly; without a record nobody would learn why it
        never opened, and a notice per retry would be spam.
        """
        logger.warning(
            "election_lifecycle_automation: start refused election_id=%s scheduled_for=%s reason=%s",
            election_id,
            scheduled_for.isoformat(),
            reason,
        )
        with transaction.atomic():
            _, created = AuditLogEntry.objects.get_or_create(
                election_id=election_id,
                event_type="election_auto_start_failed",
                payload__scheduled_for=scheduled_for.isoformat(),
                defaults={"payload": {"scheduled_for": scheduled_for.isoformat(), "reason": reason}, "is_public": False},
            )
            if created:
                send_on_commit(
                    astra_signals.election_auto_start_failed,
                    sender=Election,
                    instance_kwarg="election",
                    pk=election_id,
                    reason=reason,
                )

    def _attest(self, *, verbosity: int) -> bool:
        """Write the daily chain head checkpoints, then retry every unattested audit entry; False if the sweep failed."""
        try:
            checkpoints = record_chain_head_checkpoints()
            attested = attest_pending_entries()
        except Exception:
            logger.exception("election_lifecycle_automation: attestation sweep failed", extra=current_exception_log_fields())
            self.stderr.write("Attestation sweep failed; see logs.")
            return False
        if verbosity >= 2:
            self.stdout.write(f"Chain head checkpoints written: {checkpoints}; entries attested: {attested}")
        return True

    def _process_due_end(self, *, election_id: int, now: datetime.datetime, dry_run: bool) -> str:
        election = Election.objects.filter(pk=election_id).first()
        if election is None:
            return "skipped because it no longer exists"
        quorum = election_quorum_status(election=election)
        can_close = not bool(quorum["quorum_required"]) or bool(quorum["quorum_met"])
        if dry_run:
            action = "close" if can_close else "defer_quorum"
            logger.info("election_lifecycle_automation: election_id=%s action=%s evaluated_at=%s", election_id, action, now.isoformat())
            return f"would {action.replace('_', ' ')}"
        with transaction.atomic():
            election = Election.objects.select_for_update().get(pk=election_id)
            if election.status != Election.Status.open or not election.auto_end_enabled or election.end_datetime > now:
                return "skipped because it is no longer due"
            quorum = election_quorum_status(election=election)
            if bool(quorum["quorum_required"]) and not bool(quorum["quorum_met"]):
                try:
                    with transaction.atomic():
                        ElectionAutoEndDeferral.objects.create(election=election, scheduled_for=election.end_datetime)
                except IntegrityError:
                    return "already deferred for unmet quorum"
                AuditLogEntry.objects.create(
                    election=election,
                    event_type="election_auto_end_deferred_quorum",
                    payload={"scheduled_for": election.end_datetime.isoformat(), **quorum},
                    is_public=False,
                )
                return "deferred for unmet quorum"

        # Outside the lock transaction: if close_election fails, the election_close_failed entry it
        # writes would be rolled back with that transaction. close_election locks and re-checks the
        # election itself, and the opt-in stays on until it succeeds so the next run retries.
        close_election(election=election, actor="operations_hourly", scheduled_for=election.end_datetime)
        Election.objects.filter(pk=election_id).update(auto_end_enabled=False)
        return "closed automatically"