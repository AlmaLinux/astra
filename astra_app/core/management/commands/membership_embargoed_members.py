import logging
from typing import override

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from core.country_codes import (
    country_name_from_code,
    embargoed_country_codes_from_settings,
    embargoed_country_match_from_user_data,
)
from core.freeipa.user import FreeIPAUser
from core.membership_notifications import already_sent_today, queue_committee_digest
from core.models import Membership
from core.operations import add_force_and_dry_run_arguments

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Notify the Membership Committee about active members in embargoed countries."

    @override
    def add_arguments(self, parser) -> None:
        add_force_and_dry_run_arguments(parser)

    @override
    def handle(self, *args, **options) -> None:
        force: bool = bool(options.get("force"))
        dry_run: bool = bool(options.get("dry_run"))

        embargoed_codes = embargoed_country_codes_from_settings()
        if not embargoed_codes:
            logger.info("No embargoed country codes configured.")
            return

        logger.info(
            "membership_embargoed_members: start embargoed_codes=%s force=%s dry_run=%s",
            len(embargoed_codes),
            force,
            dry_run,
        )

        now = timezone.now()
        memberships = (
            Membership.objects.active(at=now)
            .order_by("target_username")
            .values_list("target_username", flat=True)
        )
        all_freeipa_users = {user.username: user for user in FreeIPAUser.all(respect_privacy=False) if user.username}

        embargoed_members: list[dict[str, str]] = []
        seen_usernames: set[str] = set()
        for username in memberships:
            if not username or username in seen_usernames:
                continue
            seen_usernames.add(username)

            user = all_freeipa_users.get(username)
            if user is None:
                continue

            embargoed_match = embargoed_country_match_from_user_data(
                user_data=user._user_data,
                embargoed_codes=embargoed_codes,
            )
            if embargoed_match is None:
                continue

            embargoed_members.append(
                {
                    "username": username,
                    "full_name": user.full_name or username,
                    "country_code": embargoed_match.code,
                    "country_name": country_name_from_code(embargoed_match.code),
                }
            )

        if not embargoed_members:
            logger.info("No active members from embargoed countries.")
            return

        template_name = settings.MEMBERSHIP_COMMITTEE_EMBARGOED_MEMBERS_EMAIL_TEMPLATE_NAME
        if not force and already_sent_today(template_name=template_name):
            logger.info(
                "[dry-run] Would skip; email already queued today." if dry_run else "Skipped; email already queued today."
            )
            return

        embargoed_members.sort(key=lambda row: (row["country_code"], row["username"]))

        queued = queue_committee_digest(
            template_name=template_name,
            context={
                "embargoed_count": len(embargoed_members),
                "embargoed_members": embargoed_members,
            },
            dry_run=dry_run,
            command_logger=logger,
        )
        if queued:
            logger.info(
                "%s %s embargoed member(s).",
                "[dry-run] Would include" if dry_run else "Included",
                len(embargoed_members),
            )
