import logging
from typing import override

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import QuerySet
from django.utils import timezone

from core import signals as astra_signals
from core.freeipa.user import FreeIPAUser
from core.logging_extras import current_exception_log_fields
from core.membership import (
    FreeIPAMissingUserPolicy,
    restore_membership_group_access,
    revoke_membership_group_access,
)
from core.membership_notifications import (
    log_membership_notification_outcome,
    send_membership_notification,
    send_organization_sponsor_notification,
)
from core.models import Membership, MembershipLog
from core.operations import add_force_and_dry_run_arguments

logger = logging.getLogger(__name__)


def _as_snapshotted(lapsed: QuerySet[Membership], membership: Membership) -> QuerySet[Membership]:
    """The row if it is still lapsed with the expiry the run loaded.

    The run loads its rows once but works through them slowly (FreeIPA, email), so an
    approval, a manager's expiry change or a new request can land in between. Checking
    before the revoke and deleting through this same filter keeps a renewed row alive;
    nothing is locked across the FreeIPA calls. MembershipLog.create_for_expiry re-checks the
    same thing under the lock before it deletes the row.
    """
    return lapsed.filter(pk=membership.pk, expires_at=membership.expires_at)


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

        # A membership with an open request is not lapsed: it is left untouched (its expires_at
        # stays the real term end) until the request is decided.
        lapsed = Membership.objects.with_renewal_pending().filter(renewal_pending=False, expires_at__lte=now)
        expired = lapsed.select_related("target_organization", "membership_type")
        expired_membership_rows = list(
            expired.filter(target_organization__isnull=True).order_by("target_username", "membership_type_id")
        )
        expired_sponsorship_rows = list(
            expired.filter(target_organization__isnull=False).order_by("target_organization_id", "membership_type_id")
        )

        removed = 0
        emailed = 0
        skipped = 0
        failed = 0
        sponsorship_removed = 0
        sponsorship_emailed = 0
        sponsorship_skipped = 0
        sponsorship_failed = 0

        for membership in expired_membership_rows:
            if not _as_snapshotted(lapsed, membership).exists():
                logger.info(
                    "membership_expired_cleanup: skipped membership user=%s membership_type=%s changed since the run started",
                    membership.target_username,
                    membership.membership_type_id,
                )
                continue

            logger.info(
                "membership_expired_cleanup: processing expired membership user=%s membership_type=%s",
                membership.target_username,
                membership.membership_type_id,
            )
            try:
                fu = FreeIPAUser.get(membership.target_username, respect_privacy=False)
            except Exception:
                # Not knowing whether the user exists must never end the membership: keep the row so the
                # next run retries, instead of leaving the user in the group with no membership record.
                failed += 1
                logger.exception(
                    "membership_expired_cleanup_failure user=%s membership_type=%s reason=freeipa_lookup_failed",
                    membership.target_username,
                    membership.membership_type_id,
                    extra=current_exception_log_fields(),
                )
                continue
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
                    MembershipLog.create_for_expiry(membership=membership)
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

            if dry_run:
                logger.info(
                    "[dry-run] Would delete membership %s:%s.",
                    membership.target_username,
                    membership.membership_type_id,
                )
            elif MembershipLog.create_for_expiry(membership=membership) is None:
                logger.info(
                    "membership_expired_cleanup: kept membership %s:%s, changed while it was being handled",
                    membership.target_username,
                    membership.membership_type_id,
                )
                failed += not restore_membership_group_access(membership)
                continue
            else:
                logger.info(
                    "membership_expired_cleanup: deleted membership %s:%s",
                    membership.target_username,
                    membership.membership_type_id,
                )
            removed += 1

            # Only once the membership has really ended, and an email that cannot be queued
            # neither keeps it alive nor stops the run.
            if fu.email:
                try:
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
                except Exception:
                    failed += 1
                    logger.exception(
                        "membership_expired_cleanup_failure user=%s membership_type=%s reason=email_failed",
                        membership.target_username,
                        membership.membership_type_id,
                        extra=current_exception_log_fields(),
                    )
                    continue
                emailed += did_queue
                skipped += not did_queue
                log_membership_notification_outcome(
                    logger,
                    dry_run=dry_run,
                    queued=did_queue,
                    template_name=settings.MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                    recipient_email=fu.email,
                )

        for sponsorship in expired_sponsorship_rows:
            org = sponsorship.target_organization
            if org is None:
                continue
            membership_type = sponsorship.membership_type
            if not _as_snapshotted(lapsed, sponsorship).exists():
                logger.info(
                    "membership_expired_cleanup: skipped sponsorship org_id=%s membership_type=%s changed since the run started",
                    org.pk,
                    membership_type.code,
                )
                continue

            group_cn = membership_type.group_cn
            rep_username = org.representative

            logger.info(
                "membership_expired_cleanup: processing expired sponsorship org_id=%s membership_type=%s representative=%s",
                org.pk,
                membership_type.code,
                rep_username,
            )

            if dry_run:
                # A lookup error here ends the dry run with a traceback, which tells the operator FreeIPA is down;
                # real runs go through revoke_membership_group_access, which reports it as a failed cleanup.
                rep = FreeIPAUser.get(rep_username, respect_privacy=False) if group_cn and rep_username else None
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

            if dry_run:
                logger.info(
                    "[dry-run] Would delete sponsorship org=%s membership_type=%s.",
                    org.pk,
                    membership_type.code,
                )
            elif MembershipLog.create_for_expiry(membership=sponsorship) is None:
                logger.info(
                    "membership_expired_cleanup: kept sponsorship org=%s membership_type=%s, changed while it was being handled",
                    org.pk,
                    membership_type.code,
                )
                sponsorship_failed += not restore_membership_group_access(sponsorship)
                continue
            else:
                logger.info(
                    "membership_expired_cleanup: deleted sponsorship org=%s membership_type=%s",
                    org.pk,
                    membership_type.code,
                )
            sponsorship_removed += 1

            try:
                sponsor_notified, did_queue = send_organization_sponsor_notification(
                    sponsorship=sponsorship,
                    template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                    command_logger=logger,
                    force=force,
                    dry_run=dry_run,
                )
            except Exception:
                sponsor_notified, did_queue = False, False
                sponsorship_failed += 1
                logger.exception(
                    "organization_sponsorship_expired_cleanup_failure org_id=%s membership_type=%s reason=email_failed",
                    org.pk,
                    membership_type.code,
                    extra=current_exception_log_fields(),
                )
            if sponsor_notified:
                sponsorship_emailed += did_queue
                sponsorship_skipped += not did_queue

            if not dry_run:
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

        # After the whole run, so one stuck member never blocks the rest; the scheduler still sees the failure.
        if failed + sponsorship_failed:
            raise CommandError(f"membership_expired_cleanup: {failed + sponsorship_failed} cleanup(s) failed")
