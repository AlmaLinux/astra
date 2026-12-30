import logging
import secrets
from collections.abc import Callable
from functools import partial

from django.conf import settings
from django.db import transaction
from django.urls import reverse

from core.email_context import membership_committee_email_context, user_email_context
from core.logging_extras import current_exception_log_fields
from core.membership import (
    FreeIPARepresentativeSyncError,
    get_valid_memberships,
    rollback_organization_representative_groups,
    sync_organization_representative_groups,
    term_membership_request,
)
from core.membership_notes import add_note
from core.models import Membership, MembershipLog, MembershipRequest, MembershipType, Organization
from core.public_urls import build_public_absolute_url
from core.templated_email import queue_templated_email

logger = logging.getLogger(__name__)


def notify_representative_change(*, organization: Organization, old_representative: str, new_representative: str) -> None:
    """Email whoever starts or stops representing the organization, once the change is committed.

    Either name may be blank. A rolled back change sends nothing.
    """
    transaction.on_commit(
        partial(
            _email_representatives,
            organization_id=organization.pk,
            organization_name=organization.name,
            recipients=(
                (new_representative, settings.ORGANIZATION_REPRESENTATIVE_ADDED_EMAIL_TEMPLATE_NAME),
                (old_representative, settings.ORGANIZATION_REPRESENTATIVE_REMOVED_EMAIL_TEMPLATE_NAME),
            ),
        )
    )


def _email_representatives(
    *, organization_id: int, organization_name: str, recipients: tuple[tuple[str, str], ...]
) -> None:
    for username, template_name in recipients:
        if not username:
            continue
        # The change is already committed: a mail problem must not turn it into an error.
        try:
            context = user_email_context(username=username, respect_privacy=False)
            if not context["email"]:
                logger.warning(
                    "Representative email skipped, no account or address org_id=%s username=%r",
                    organization_id,
                    username,
                )
                continue
            queue_templated_email(
                recipients=[context["email"]],
                sender=settings.DEFAULT_FROM_EMAIL,
                template_name=template_name,
                context={
                    **context,
                    **membership_committee_email_context(),
                    "organization_name": organization_name,
                    "organization_url": build_public_absolute_url(
                        reverse("organization-detail", args=[organization_id]), on_missing="relative"
                    ),
                },
                reply_to=[settings.MEMBERSHIP_COMMITTEE_EMAIL],
            )
        except Exception:
            logger.exception(
                "Failed to queue representative email org_id=%s username=%r",
                organization_id,
                username,
                extra=current_exception_log_fields(),
            )


def _record_representative_change(
    *,
    organization: Organization,
    memberships: list[Membership],
    old_representative: str,
    new_representative: str,
    actor_username: str,
) -> None:
    """Log the change on every open request and running membership of the organization, and
    note it on their requests."""
    affected: list[tuple[MembershipType, MembershipRequest | None]] = [
        (request.membership_type, request)
        for request in MembershipRequest.objects.open().select_related("membership_type").filter(
            requested_organization=organization,
        )
    ]
    for membership in memberships:
        term_request = term_membership_request(
            membership_type=membership.membership_type,
            target_organization=organization,
        )
        # A membership granted outside the request workflow may have no request; it still changed hands.
        if term_request is None or all(request != term_request for _, request in affected):
            affected.append((membership.membership_type, term_request))

    MembershipLog.objects.bulk_create(
        [
            MembershipLog(
                actor_username=actor_username,
                target_organization=organization,
                membership_type=membership_type,
                membership_request=request,
                action=MembershipLog.Action.representative_changed,
                old_representative=old_representative,
                new_representative=new_representative,
            )
            for membership_type, request in affected
        ]
    )
    for _, request in affected:
        if request is not None:
            add_note(
                membership_request=request,
                username=actor_username,
                action={"type": "representative_changed", "old": old_representative, "new": new_representative},
            )


def apply_organization_representative_transition(
    *,
    organization_id: int,
    new_representative: str,
    caller_label: str,
    actor_username: str,
    persist_changes: Callable[[Organization], None],
) -> Organization:
    old_representative = ""
    targeted_group_cns_tuple: tuple[str, ...] = ()
    had_active_groups = False
    changed = False
    sync_journal = None
    persistence_failed = False

    try:
        with transaction.atomic():
            locked_organization = Organization.objects.select_for_update().get(pk=organization_id)
            old_representative = locked_organization.representative
            valid_memberships = get_valid_memberships(organization=locked_organization)
            targeted_group_cns_tuple = tuple(
                dict.fromkeys(
                    membership.membership_type.group_cn
                    for membership in valid_memberships
                    if membership.membership_type.group_cn
                )
            )
            had_active_groups = bool(targeted_group_cns_tuple)
            changed = old_representative != new_representative

            locked_organization.representative = new_representative
            if changed:
                # Retires any claim link emailed earlier, which would otherwise work again if the
                # representative is later cleared.
                locked_organization.claim_secret = secrets.token_urlsafe(32)

            if changed and had_active_groups:
                try:
                    sync_journal = sync_organization_representative_groups(
                        old_representative=old_representative,
                        new_representative=new_representative,
                        group_cns=targeted_group_cns_tuple,
                    )
                except FreeIPARepresentativeSyncError as exc:
                    rollback_organization_representative_groups(
                        old_representative=old_representative,
                        new_representative=new_representative,
                        journal=exc.journal,
                    )
                    logger.warning(
                        "organization representative transition caller=%s org_id=%s result=sync_failed rollback_result=attempted had_active_groups=%s group_count=%s",
                        caller_label,
                        organization_id,
                        had_active_groups,
                        len(targeted_group_cns_tuple),
                    )
                    raise

            try:
                persist_changes(locked_organization)
                # Part of persisting: if the record fails, the FreeIPA groups are rolled back too.
                if changed:
                    _record_representative_change(
                        organization=locked_organization,
                        memberships=valid_memberships,
                        old_representative=old_representative,
                        new_representative=new_representative,
                        actor_username=actor_username,
                    )
                    notify_representative_change(
                        organization=locked_organization,
                        old_representative=old_representative,
                        new_representative=new_representative,
                    )
            except Exception:
                persistence_failed = True
                raise

            logger.info(
                "organization representative transition caller=%s org_id=%s result=success changed=%s had_active_groups=%s group_count=%s",
                caller_label,
                organization_id,
                changed,
                had_active_groups,
                len(targeted_group_cns_tuple),
            )
    except Exception:
        if not persistence_failed:
            raise

        rollback_result = "not_needed"
        if changed and sync_journal is not None:
            rollback_organization_representative_groups(
                old_representative=old_representative,
                new_representative=new_representative,
                journal=sync_journal,
            )
            rollback_result = "attempted"
        logger.exception(
            "organization representative transition caller=%s org_id=%s result=persistence_failed rollback_result=%s had_active_groups=%s group_count=%s",
            caller_label,
            organization_id,
            rollback_result,
            had_active_groups,
            len(targeted_group_cns_tuple),
            extra=current_exception_log_fields(),
        )
        raise

    return locked_organization