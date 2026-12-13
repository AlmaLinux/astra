import logging
from typing import override

from django.conf import settings
from django.core.management.base import BaseCommand

from core.freeipa.user import FreeIPAUser
from core.membership import visible_committee_membership_requests
from core.membership_notifications import (
    membership_requests_url,
    oldest_pending_membership_request_wait_time,
    queue_committee_digest,
)
from core.models import MembershipRequest

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Notify the Membership Committee when pending membership requests exist."

    @override
    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show what would be done without mutating data or sending email.",
        )

    @override
    def handle(self, *args, **options) -> None:
        dry_run: bool = bool(options.get("dry_run"))

        live_users_by_username = {freeipa_user.username: freeipa_user for freeipa_user in FreeIPAUser.all() if freeipa_user.username}
        pending_requests = visible_committee_membership_requests(
            MembershipRequest.objects.select_related("requested_organization")
            .filter(status=MembershipRequest.Status.pending)
            .order_by("requested_at", "pk"),
            live_users_by_username=live_users_by_username,
        )
        if not pending_requests:
            logger.info("No pending membership requests.")
            return

        logger.info(
            "membership_pending_requests: start pending_count=%s dry_run=%s",
            len(pending_requests),
            dry_run,
        )

        context: dict[str, object] = {
            "pending_count": len(pending_requests),
            "requests_url": membership_requests_url(),
        }
        oldest_wait_time = oldest_pending_membership_request_wait_time(pending_requests)
        if oldest_wait_time is not None:
            context["oldest_wait_time"] = oldest_wait_time

        queue_committee_digest(
            template_name=settings.MEMBERSHIP_COMMITTEE_PENDING_REQUESTS_EMAIL_TEMPLATE_NAME,
            context=context,
            dry_run=dry_run,
            command_logger=logger,
        )
