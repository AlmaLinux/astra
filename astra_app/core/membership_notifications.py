import datetime
import logging
from collections.abc import Mapping, Sequence
from urllib.parse import urlencode

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from core.email_context import (
    format_email_datetime,
    membership_committee_email_context,
    organization_sponsor_email_context,
    user_email_context,
)
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.logging_extras import current_exception_log_fields
from core.membership_notes import CUSTOS
from core.models import FreeIPAPermissionGrant, Membership, MembershipRequest, MembershipType, Organization
from core.permissions import ASTRA_ADD_MEMBERSHIP
from core.public_urls import build_public_absolute_url
from core.sponsorship_invoices import InvoiceTerm, invoice_eligible, invoice_email_parts
from core.templated_email import queue_templated_email
from core.user_helpers import try_get_user

logger = logging.getLogger(__name__)


def membership_extend_url(*, membership_type_code: str) -> str:
    path = f"{reverse('membership-request')}?{urlencode({'membership_type': membership_type_code})}"
    return build_public_absolute_url(path=path, on_missing="relative")


def membership_requests_url() -> str:
    return build_public_absolute_url(path=reverse("membership-requests"), on_missing="relative")


def organization_membership_request_url(*, organization_id: int, membership_type_code: str | None = None) -> str:
    path = reverse("organization-membership-request", kwargs={"organization_id": organization_id})
    if membership_type_code:
        path = f"{path}?{urlencode({'membership_type': membership_type_code})}"

    return build_public_absolute_url(path=path, on_missing="relative")


def organization_notification_recipient(organization: Organization) -> tuple[str, FreeIPAUser | None]:
    """(email, representative) for notifying *organization*.

    The email is the representative's when they resolve to a FreeIPA user with one, else the
    organization's primary contact, else "" (logged). The representative is returned whenever
    they resolve, as their timezone and username still apply when the contact is emailed.
    """
    representative: FreeIPAUser | None = None
    if organization.representative:
        try:
            representative = FreeIPAUser.get(organization.representative, respect_privacy=False)
        except Exception:
            logger.exception(
                "organization_notification_recipient: representative lookup failed org_id=%s representative=%r",
                organization.pk,
                organization.representative,
                extra=current_exception_log_fields(),
            )
        if representative is not None and representative.email:
            return representative.email, representative

    email = organization.primary_contact_email()
    if not email:
        logger.warning("No notification recipient resolved for organization id=%s", organization.pk)
    return email, representative


def oldest_pending_membership_request_wait_time(pending_requests: Sequence[MembershipRequest]) -> int | None:
    """Days the oldest of `pending_requests` (ordered oldest first) has waited, once that reaches 12."""
    if not pending_requests:
        return None

    oldest_wait_time = timezone.now() - pending_requests[0].requested_at
    if oldest_wait_time < datetime.timedelta(days=12):
        return None

    return oldest_wait_time.days


def already_sent_today(
    *,
    template_name: str,
    recipient_email: str | None = None,
    extra_filters: dict[str, object] | None = None,
    today: datetime.date | None = None,
) -> bool:
    from post_office.models import Email

    target_date = today if today is not None else timezone.localdate()
    filters: dict[str, object] = {
        "context__template_name": template_name,
        "created__date": target_date,
    }
    if recipient_email:
        filters["to"] = recipient_email
    if extra_filters:
        filters |= extra_filters
    return Email.objects.filter(**filters).exists()


def would_queue_membership_notification(
    *,
    force: bool,
    template_name: str,
    recipient_email: str,
    membership_type: MembershipType,
    organization: Organization | None = None,
    today: datetime.date | None = None,
) -> bool:
    if force:
        return True

    address = str(recipient_email or "").strip()
    if not address:
        return False

    extra_filters: dict[str, object] = {
        "context__membership_type_code": membership_type.code,
    }
    if organization is not None:
        extra_filters["context__organization_id"] = organization.pk

    return not already_sent_today(
        template_name=template_name,
        recipient_email=address,
        extra_filters=extra_filters,
        today=today,
    )


def log_membership_notification_outcome(
    command_logger: logging.Logger,
    *,
    dry_run: bool,
    queued: bool,
    template_name: str,
    recipient_email: str,
) -> None:
    """Log what send_membership_notification did, on the calling command's logger."""
    command_logger.info(
        "%s%s %s to %s.",
        "[dry-run] " if dry_run else "",
        ("Would queue" if dry_run else "Queued") if queued else "Skipped (already queued today)",
        template_name,
        recipient_email,
    )


def admin_group_emails() -> list[str]:
    """Return the email addresses of the FreeIPA admin group, for operational alerts.

    Logs an error and returns an empty list when nobody can be reached.
    """
    admin_group_cn = settings.FREEIPA_ADMIN_GROUP
    admin_usernames: list[str] | None = None
    if admin_group_cn:
        try:
            admin_group = FreeIPAGroup.get(admin_group_cn)
            admin_usernames = sorted(admin_group.member_usernames_recursive()) if admin_group is not None else None
        except Exception:
            logger.exception(
                "admin_group_emails: group lookup failed group=%s",
                admin_group_cn,
                extra=current_exception_log_fields(),
            )
    if admin_usernames is None:
        logger.error("admin_group_emails: admin_group_missing group=%s", admin_group_cn)
        return []

    emails = _active_user_emails(admin_usernames)
    if not emails:
        logger.error("admin_group_emails: no_admin_recipients group=%s", admin_group_cn)
    return sorted(emails, key=str.lower)


def _active_user_emails(usernames: Sequence[str]) -> list[str]:
    """Deduplicated emails of the enabled users among `usernames`, in order.

    Looks users up with privacy off so private accounts are still reachable.
    """
    emails: dict[str, None] = {}
    for username in usernames:
        user = try_get_user(username, respect_privacy=False)
        if user is not None and user.is_active and user.email:
            emails[user.email] = None
    return list(emails)


def committee_recipient_emails_for_permission_graceful(*, permission: str) -> tuple[list[str], list[str]]:
    warnings: list[str] = []
    grants = list(FreeIPAPermissionGrant.objects.filter(permission=permission))
    # Same sources as FreeIPAUser.get_group_permissions: DB grants plus settings-configured groups.
    group_names = [
        *(g.principal_name for g in grants if g.principal_type == FreeIPAPermissionGrant.PrincipalType.group),
        *(name for name, perms in settings.FREEIPA_GROUP_PERMISSIONS.items() if permission in perms),
    ]
    if not grants and not group_names:
        return [], [f"No FreeIPA grants exist for permission: {permission}"]

    expanded_usernames: list[str] = [
        g.principal_name for g in grants if g.principal_type == FreeIPAPermissionGrant.PrincipalType.user
    ]
    for group_name in group_names:
        try:
            group = FreeIPAGroup.get(group_name)
            # Nested groups grant the permission too (get_group_permissions reads indirect groups).
            group_usernames = sorted(group.member_usernames_recursive()) if group is not None else None
        except Exception:
            logger.exception(
                "committee recipients: group lookup failed group=%s",
                group_name,
                extra=current_exception_log_fields(),
            )
            group_usernames = None
        if group_usernames is None:
            warnings.append(
                f"Unable to load FreeIPA group referenced by permission grant: {group_name}"
            )
            continue
        expanded_usernames.extend(group_usernames)

    recipients = _active_user_emails(expanded_usernames)

    if not recipients:
        warnings.append(f"No email addresses found for any principals with {permission}")

    return recipients, warnings


def queue_committee_digest(
    *,
    template_name: str,
    context: Mapping[str, object],
    dry_run: bool,
    command_logger: logging.Logger,
) -> bool:
    """Queue one digest email to the membership committee (everyone granted ASTRA_ADD_MEMBERSHIP).

    Logs through `command_logger` so the scheduled command's own log stream shows the outcome.
    Returns whether the email was queued (or, in a dry run, would have been).
    """
    recipients, recipient_warnings = committee_recipient_emails_for_permission_graceful(
        permission=ASTRA_ADD_MEMBERSHIP,
    )
    for warning in recipient_warnings:
        command_logger.warning("%s", warning)
    if not recipients:
        command_logger.info("[dry-run] Would skip; no recipients resolved." if dry_run else "Skipped; no recipients resolved.")
        return False

    if dry_run:
        command_logger.info(
            "[dry-run] Would queue 1 email to %s recipient(s): %s.",
            len(recipients),
            ", ".join(recipients),
        )
        return True

    queue_templated_email(
        recipients=recipients,
        sender=settings.DEFAULT_FROM_EMAIL,
        template_name=template_name,
        context={**membership_committee_email_context(), **context},
        reply_to=[settings.MEMBERSHIP_COMMITTEE_EMAIL],
    )
    command_logger.info("Queued 1 email to %s recipient(s).", len(recipients))
    return True


def send_membership_notification(
    *,
    recipient_email: str,
    membership_type: MembershipType,
    template_name: str,
    expires_at: datetime.datetime | None,
    username: str | None = None,
    organization: Organization | None = None,
    membership: Membership | None = None,
    days: int | None = None,
    force: bool = False,
    dry_run: bool = False,
    tz_name: str | None = None,
) -> bool:
    """Queue a templated email via django-post-office.

    Passing an organization's paid *membership* attaches its renewal invoice and
    copies the business contact.

    Returns True if an email was queued, False if skipped (e.g. deduped). With
    *dry_run*, queues nothing and returns whether it would have.
    """

    address = str(recipient_email or "").strip()
    if not address:
        return False

    today = timezone.localdate()
    if not would_queue_membership_notification(
        force=force,
        template_name=template_name,
        recipient_email=address,
        membership_type=membership_type,
        organization=organization,
        today=today,
    ):
        return False
    if dry_run:
        return True

    if organization is not None:
        target_context = {
            **organization_sponsor_email_context(organization=organization),
            "extend_url": organization_membership_request_url(
                organization_id=organization.pk,
                membership_type_code=membership_type.code,
            ),
        }
        committee_email = settings.MEMBERSHIP_COMMITTEE_EMAIL
        cc = [committee_email] if committee_email else None
        reply_to = [committee_email] if committee_email else None
    else:
        if username is None:
            return False

        target_context = {
            **user_email_context(username=username, respect_privacy=False),
            "extend_url": membership_extend_url(membership_type_code=membership_type.code),
        }
        cc = None
        reply_to = [settings.MEMBERSHIP_COMMITTEE_EMAIL]

    context: dict[str, object] = {
        **target_context,
        **membership_committee_email_context(),
        "membership_type": membership_type.name,
        "membership_type_code": membership_type.code,
        "expires_at": format_email_datetime(expires_at, tz_name),
        "days": days,
    }

    attachments: dict[str, object] | None = None
    if membership is not None and invoice_eligible(membership):
        # Renewal reminders are only sent by the scheduled expiration jobs.
        invoice_parts = invoice_email_parts(
            membership,
            InvoiceTerm.renewal,
            recipient=address,
            cc=cc,
            actor_username=CUSTOS,
        )
        cc = invoice_parts.cc
        attachments = invoice_parts.attachments
        context |= invoice_parts.context

    queue_templated_email(
        recipients=[address],
        sender=settings.DEFAULT_FROM_EMAIL,
        template_name=template_name,
        context=context,
        cc=cc,
        reply_to=reply_to,
        attachments=attachments,
    )

    return True


def send_organization_sponsor_notification(
    *,
    sponsorship: Membership,
    template_name: str,
    command_logger: logging.Logger,
    days: int | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> tuple[bool, bool]:
    """Email *sponsorship*'s organization (see organization_notification_recipient) in the
    representative's timezone, logging the outcome on the calling command's logger.

    Returns (whether anyone could be emailed, whether the email was queued).
    """
    organization = sponsorship.target_organization
    recipient_email, representative = organization_notification_recipient(organization)
    if not recipient_email:
        return False, False

    queued = send_membership_notification(
        recipient_email=recipient_email,
        membership_type=sponsorship.membership_type,
        template_name=template_name,
        expires_at=sponsorship.expires_at,
        organization=organization,
        membership=sponsorship,
        days=days,
        force=force,
        dry_run=dry_run,
        tz_name=None if representative is None else representative.timezone,
    )
    log_membership_notification_outcome(
        command_logger, dry_run=dry_run, queued=queued, template_name=template_name, recipient_email=recipient_email
    )
    return True, queued
