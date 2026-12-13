import datetime
import logging
from typing import override

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from core import signals as astra_signals
from core.freeipa.user import FreeIPAUser
from core.membership import (
    FreeIPAMissingUserPolicy,
    memberships_with_open_request,
    revoke_membership_group_access,
)
from core.membership_notifications import (
    log_membership_notification_outcome,
    send_membership_notification,
    send_organization_sponsor_notification,
)
from core.models import Membership
from core.operations import add_force_and_dry_run_arguments

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Remove expired memberships: drop FreeIPA group membership, delete "
        "Membership rows, and send "
        "expired emails via django-post-office."
    )

    @override
    def add_arguments(self, parser) -> None:
        add_force_and_dry_run_arguments(parser)

    @override
    def handle(self, *args, **options) -> None:
        force: bool = bool(options.get("force"))
        dry_run: bool = bool(options.get("dry_run"))

        now = timezone.now()

        logger.info(
            "membership_expired_cleanup: start force=%s dry_run=%s",
            force,
            dry_run,
        )

        expired = Membership.objects.select_related("target_organization", "membership_type").filter(expires_at__lte=now)
        expired_membership_rows = list(
            expired.filter(target_organization__isnull=True).order_by("target_username", "membership_type_id")
        )
        expired_sponsorship_rows = list(
            expired.filter(target_organization__isnull=False).order_by("target_organization_id", "membership_type_id")
        )
        with_open_request = memberships_with_open_request([*expired_membership_rows, *expired_sponsorship_rows])
        # Memberships with an open request get a day's grace so the request can still be decided.
        preserved_expires_at = now + datetime.timedelta(days=1)

        removed = 0
        emailed = 0
        skipped = 0
        failed = 0
        sponsorship_removed = 0
        sponsorship_emailed = 0
        sponsorship_skipped = 0
        sponsorship_failed = 0

        for membership in expired_membership_rows:
            if membership.pk in with_open_request:
                logger.info(
                    "membership_expired_cleanup: skipped expired membership user=%s membership_category=%s due to open membership request; preserving through %s",
                    membership.target_username,
                    membership.membership_type.category_id,
                    preserved_expires_at,
                )
                if not dry_run:
                    membership.expires_at = preserved_expires_at
                    membership.save(update_fields=["expires_at"])
                continue

            fu = FreeIPAUser.get(membership.target_username, respect_privacy=False)
            logger.info(
                "membership_expired_cleanup: processing expired membership user=%s membership_type=%s",
                membership.target_username,
                membership.membership_type_id,
            )
            if fu is None:
                logger.debug(
                    "membership_expired_cleanup_freeipa_user_missing user=%s membership_type=%s group_cn=%s",
                    membership.target_username,
                    membership.membership_type_id,
                    membership.membership_type.group_cn,
                )
                logger.info(
                    "membership_expired_cleanup: FreeIPA user missing for %s membership_type=%s",
                    membership.target_username,
                    membership.membership_type_id,
                )
                if dry_run:
                    logger.info(
                        "[dry-run] Would delete membership %s:%s.",
                        membership.target_username,
                        membership.membership_type_id,
                    )
                else:
                    membership.delete()
                removed += 1
                continue

            group_cn = membership.membership_type.group_cn
            if dry_run:
                if group_cn:
                    logger.info(
                        "[dry-run] Would remove user %s from group %s.",
                        membership.target_username,
                        group_cn,
                    )
            elif not revoke_membership_group_access(
                membership, missing_user_policy=FreeIPAMissingUserPolicy.treat_as_noop
            ):
                failed += 1
                logger.error(
                    "membership_expired_cleanup_failure user=%s membership_type=%s group_cn=%s reason=freeipa_remove_failed",
                    membership.target_username,
                    membership.membership_type_id,
                    group_cn,
                )
                continue

            if fu.email:
                did_queue = send_membership_notification(
                    recipient_email=fu.email,
                    membership_type=membership.membership_type,
                    template_name=settings.MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                    expires_at=membership.expires_at,
                    username=membership.target_username,
                    force=force,
                    dry_run=dry_run,
                    tz_name=fu.timezone,
                )
                emailed += did_queue
                skipped += not did_queue
                log_membership_notification_outcome(
                    logger,
                    dry_run=dry_run,
                    queued=did_queue,
                    template_name=settings.MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                    recipient_email=fu.email,
                )

            if dry_run:
                logger.info(
                    "[dry-run] Would delete membership %s:%s.",
                    membership.target_username,
                    membership.membership_type_id,
                )
                removed += 1
            else:
                membership.delete()
                removed += 1
                logger.info(
                    "membership_expired_cleanup: deleted membership %s:%s",
                    membership.target_username,
                    membership.membership_type_id,
                )

        for sponsorship in expired_sponsorship_rows:
            org = sponsorship.target_organization
            if org is None:
                continue
            membership_type = sponsorship.membership_type
            if sponsorship.pk in with_open_request:
                logger.info(
                    "membership_expired_cleanup: skipped expired sponsorship org_id=%s membership_category=%s due to open membership request; preserving through %s",
                    org.pk,
                    membership_type.category_id,
                    preserved_expires_at,
                )
                if not dry_run:
                    sponsorship.expires_at = preserved_expires_at
                    sponsorship.save(update_fields=["expires_at"])
                continue

            group_cn = membership_type.group_cn
            rep_username = org.representative

            logger.info(
                "membership_expired_cleanup: processing expired sponsorship org_id=%s membership_type=%s representative=%s",
                org.pk,
                membership_type.code,
                rep_username,
            )

            rep = FreeIPAUser.get(rep_username, respect_privacy=False) if group_cn and rep_username else None
            if dry_run:
                # The same outcome as the treat_as_error policy below: a representative
                # missing from FreeIPA blocks the cleanup.
                removal_failed = bool(group_cn and rep_username and rep is None)
                if rep is not None:
                    logger.info("[dry-run] Would remove representative %s from group %s.", rep_username, group_cn)
            else:
                removal_failed = not revoke_membership_group_access(
                    sponsorship, missing_user_policy=FreeIPAMissingUserPolicy.treat_as_error
                )

            if removal_failed:
                sponsorship_failed += 1
                logger.error(
                    "organization_sponsorship_expired_cleanup_failure org_id=%s membership_type=%s group_cn=%s representative=%s",
                    org.pk,
                    membership_type.code,
                    group_cn,
                    rep_username,
                )
                # Posted on every retry: the sponsor keeps its access until someone fixes FreeIPA.
                if not dry_run:
                    astra_signals.organization_membership_expired.send(
                        sender=astra_signals.MembershipExpirationCommand,
                        membership=sponsorship,
                        sponsor_notified=False,
                        cleanup_failed=True,
                    )
                continue

            sponsor_notified, did_queue = send_organization_sponsor_notification(
                sponsorship=sponsorship,
                template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                command_logger=logger,
                force=force,
                dry_run=dry_run,
            )
            if sponsor_notified:
                sponsorship_emailed += did_queue
                sponsorship_skipped += not did_queue

            if dry_run:
                logger.info(
                    "[dry-run] Would delete sponsorship org=%s membership_type=%s.",
                    org.pk,
                    membership_type.code,
                )
                sponsorship_removed += 1
            else:
                sponsorship.delete()
                sponsorship_removed += 1
                logger.info(
                    "membership_expired_cleanup: deleted sponsorship org=%s membership_type=%s",
                    org.pk,
                    membership_type.code,
                )
                astra_signals.organization_membership_expired.send(
                    sender=astra_signals.MembershipExpirationCommand,
                    membership=sponsorship,
                    sponsor_notified=sponsor_notified,
                    cleanup_failed=False,
                )

        membership_summary = (
            f"Removed {removed} membership(s); queued {emailed} email(s); skipped {skipped}; failed {failed}."
        )
        sponsorship_summary = (
            "Removed "
            f"{sponsorship_removed} sponsorship(s); queued {sponsorship_emailed} email(s); "
            f"skipped {sponsorship_skipped}; failed {sponsorship_failed}."
        )
        if dry_run:
            logger.info("[dry-run] %s", membership_summary)
            logger.info("[dry-run] %s", sponsorship_summary)
        else:
            logger.info(membership_summary)
            logger.info(sponsorship_summary)
            if removed + sponsorship_removed > 0:
                astra_signals.membership_expired.send(
                    sender=astra_signals.MembershipExpirationCommand,
                    count=removed + sponsorship_removed,
                )
