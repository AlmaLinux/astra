import logging
from typing import Any, override

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.account_invitations import refresh_account_invitations

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Refresh account invitation status from FreeIPA."

    @override
    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--actor",
            dest="actor",
            default="system",
            help="Username recorded as the refresh actor (default: system).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would change without updating invitations or firing acceptance signals.",
        )

    @override
    def handle(self, *args: Any, **options: Any) -> None:
        actor = str(options.get("actor") or "").strip() or "system"
        dry_run = bool(options["dry_run"])
        summary = refresh_account_invitations(actor_username=actor, now=timezone.now(), dry_run=dry_run)
        total_checked = summary.pending_checked + summary.accepted_checked
        total_updated = summary.pending_updated + summary.accepted_updated
        logger.info(
            "%sChecked %s invitations (pending=%s, accepted=%s). %s %s invitations.",
            "[dry-run] " if dry_run else "",
            total_checked,
            summary.pending_checked,
            summary.accepted_checked,
            "Would update" if dry_run else "Updated",
            total_updated,
        )
        # After the whole run, so one failed lookup never blocks the other invitations.
        if summary.failed:
            raise CommandError(f"account_invitations_refresh: {summary.failed} invitation(s) could not be checked")
