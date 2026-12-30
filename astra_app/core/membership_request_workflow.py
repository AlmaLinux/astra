import dataclasses
import datetime
import logging
import uuid
from collections.abc import Callable
from typing import Any, Literal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.dispatch import Signal
from django.utils import timezone
from post_office.models import Email, EmailTemplate

from core import signals as astra_signals
from core.agreements import missing_required_agreements_for_user_in_group
from core.country_codes import country_name_from_code
from core.email_context import (
    freeform_message_email_context,
    membership_committee_email_context,
    membership_term_email_context,
    organization_sponsor_email_context,
    user_email_context,
)
from core.freeipa.user import FreeIPAUser
from core.logging_extras import current_exception_log_fields
from core.membership import (
    embargoed_country_for_request,
    membership_request_queryset,
    membership_target_identity,
    remove_previous_tier_group,
    sync_organization_representative_membership_groups,
)
from core.membership_dues import (
    dues_waiver_review_message,
    payable_dues_usd,
    record_dues_change,
    resolve_approval_dues,
)
from core.membership_notes import CUSTOS, add_note
from core.membership_notifications import organization_notification_recipient
from core.membership_response_normalization import normalize_membership_request_responses
from core.membership_targets import MembershipTargetIdentity
from core.mirror_membership_validation import (
    mirror_answers_fingerprint,
    mirror_request_answers_from_responses,
)
from core.models import (
    Membership,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    MembershipTypeCategory,
    Organization,
)
from core.signals import send_on_commit
from core.sponsorship_invoices import InvoiceTerm, invoice_eligible, invoice_email_parts
from core.templated_email import queue_templated_email
from core.user_helpers import try_get_user
from core.views_utils import advisory_xact_lock

logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True, slots=True)
class MembershipTarget:
    """Resolved notification target for a membership request.

    Encapsulates the user-vs-org differences so workflow functions can
    operate on a single code path.
    """

    email: str
    email_context: dict[str, object]
    target_username: str
    target_organization: Organization | None


def build_membership_target(membership_request: MembershipRequest) -> MembershipTarget:
    """Resolve the notification target from a membership request."""
    if membership_request.is_user_target:
        # A failed lookup reads as a missing recipient: the decision is already made and must not be undone
        # or turned into a 500 by the email that follows it.
        user = try_get_user(membership_request.requested_username, respect_privacy=False)
        return MembershipTarget(
            email=user.email if user is not None else "",
            email_context=(
                user_email_context(username=membership_request.requested_username, user=user)
                if user is not None
                else {}
            ),
            target_username=membership_request.requested_username,
            target_organization=None,
        )
    org = membership_request.requested_organization
    if org is not None:
        org_email, _representative = organization_notification_recipient(org)
        return MembershipTarget(
            email=org_email,
            email_context=organization_sponsor_email_context(organization=org),
            target_username="",
            target_organization=org,
        )
    # Orphaned org request: org FK is None but code/name may exist on the request.
    return MembershipTarget(
        email="",
        email_context={
            "organization_name": membership_request.organization_display_name,
        },
        target_username="",
        target_organization=None,
    )


@transaction.atomic
def ignore_open_membership_requests_for_target(
    *,
    actor_username: str | None = None,
    username: str | None = None,
    organization: Organization | None = None,
) -> int:
    """Ignore any pending or on-hold requests for a target that is being deleted."""

    target = membership_target_identity(username=username, organization=organization)
    if target is None:
        return 0
    open_requests = (
        membership_request_queryset().open().filter(**target.for_membership_request_filter()).order_by("pk")
    )

    ignored_count = 0
    for membership_request in open_requests:
        ignore_membership_request(
            membership_request=membership_request,
            actor_username=actor_username or CUSTOS,
        )
        ignored_count += 1

    return ignored_count


def _ensure_configured_email_template_exists(*, template_name: str) -> None:
    name = str(template_name or "").strip()
    if not name:
        raise ValidationError("Configured email template name is empty")

    if not EmailTemplate.objects.filter(name=name).exists():
        raise ValidationError(
            f"Configured email template {name!r} was not found. "
            "Please recreate it (or update the relevant setting / membership type template)."
        )


def _resolve_approval_template_name(
    *,
    membership_type: MembershipType,
    is_organization_target: bool,
    previous_expires_at: datetime.datetime | None,
) -> str:
    """Resolve the email template for an approval notification."""
    if previous_expires_at is not None:
        # The target decides, not the category: mirror memberships can be held by users too.
        if is_organization_target:
            return settings.ORGANIZATION_SPONSORSHIP_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME
        return settings.MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME
    if membership_type.acceptance_template_id is not None:
        return membership_type.acceptance_template.name
    return settings.MEMBERSHIP_REQUEST_APPROVED_EMAIL_TEMPLATE_NAME


def lock_membership_request(pk: int) -> MembershipRequest:
    """Re-read a request under a row lock.

    Callers must be inside a transaction and check status on the returned row, not on
    the instance they were handed, which may be stale.
    """

    return (
        MembershipRequest.objects.select_related("membership_type", "requested_organization")
        .select_for_update(of=("self",))
        .get(pk=pk)
    )


def _try_add_note(
    *,
    membership_request: MembershipRequest,
    username: str,
    action: dict[str, Any],
    log_prefix: str,
    content: str | None = None,
) -> None:
    """Persist an action note, logging and swallowing failures."""
    try:
        add_note(membership_request=membership_request, username=username, content=content, action=action)
    except Exception:
        logger.exception(
            "%s: failed to record note request_id=%s",
            log_prefix,
            membership_request.pk,
            extra=current_exception_log_fields(),
        )


def _try_record_email_note(
    *,
    membership_request: MembershipRequest,
    actor_username: str,
    sent_email: Email | None,
    email_kind: str,
    log_prefix: str,
) -> None:
    """Record a 'contacted' note if an email was successfully sent."""
    if sent_email is not None:
        _try_add_note(
            membership_request=membership_request,
            username=actor_username,
            action={"type": "contacted", "kind": email_kind, "email_id": sent_email.id},
            log_prefix=log_prefix,
        )


def _send_membership_request_notification(
    *,
    target: MembershipTarget,
    membership_type: MembershipType,
    template_name: str,
    extra_context: dict[str, object] | None = None,
    log_context: dict[str, object],
    invoice_membership: Membership | None = None,
    invoice_actor_username: str = "",
) -> object | None:
    if not target.email:
        request_id = log_context["request_id"]
        action = log_context["action"]
        warning_extra = {
            "event": "astra.membership.email.skipped_missing_recipient",
            "component": "membership",
            "outcome": "warning",
            "template_name": template_name,
            "target_kind": "organization" if target.target_organization is not None else "user",
            "target_username": target.target_username,
            "target_organization_id": target.target_organization.pk if target.target_organization is not None else None,
        }
        warning_extra.update(log_context)
        logger.warning(
            "Membership email skipped because recipient email is missing request_id=%s action=%s target_kind=%s target_username=%s target_organization_id=%s template_name=%s",
            request_id,
            action,
            "organization" if target.target_organization is not None else "user",
            target.target_username,
            target.target_organization.pk if target.target_organization is not None else None,
            template_name,
            extra=warning_extra,
        )
        return None

    context: dict[str, object] = {
        **target.email_context,
        **membership_committee_email_context(),
        "membership_type": membership_type.name,
        "membership_type_code": membership_type.code,
    }
    if extra_context:
        context.update(extra_context)

    cc: list[str] | None = None
    attachments: dict[str, object] | None = None
    if invoice_membership is not None:
        invoice_parts = invoice_email_parts(
            invoice_membership,
            InvoiceTerm.current,
            recipient=target.email,
            cc=cc,
            actor_username=invoice_actor_username,
        )
        cc = invoice_parts.cc
        attachments = invoice_parts.attachments
        context.update(invoice_parts.context)

    return queue_templated_email(
        recipients=[target.email],
        sender=settings.DEFAULT_FROM_EMAIL,
        template_name=template_name,
        context=context,
        cc=cc,
        reply_to=[settings.MEMBERSHIP_COMMITTEE_EMAIL],
        attachments=attachments,
    )


def emit_membership_request_signal_on_commit(
    *,
    membership_request: MembershipRequest,
    actor_username: str,
    user_signal: Signal,
    organization_signal: Signal,
) -> None:
    if membership_request.is_organization_target:
        send_on_commit(
            organization_signal,
            sender=MembershipRequest,
            instance_kwarg="membership_request",
            pk=membership_request.pk,
            actor=actor_username,
            organization_id=membership_request.requested_organization_id,
        )
        return

    send_on_commit(
        user_signal,
        sender=MembershipRequest,
        instance_kwarg="membership_request",
        pk=membership_request.pk,
        actor=actor_username,
    )


def approval_invoice_membership(
    *,
    membership_request: MembershipRequest,
    previous_expires_at: datetime.datetime | None,
) -> Membership | None:
    """Return the just-granted membership whose invoice belongs with the approval email.

    New sponsors are only invoiced once approved. Renewals are not: their reminders
    carried the invoice, and the renewal is approved once it is paid.
    """
    if membership_request.requested_organization is None or previous_expires_at is not None:
        return None
    membership = Membership.for_target(
        membership_request.membership_type, target_organization=membership_request.requested_organization
    )
    return membership if membership is not None and invoice_eligible(membership) else None


def approval_email_context(membership_request: MembershipRequest) -> dict[str, str]:
    """What an approval email says was granted, read from the membership the approval stored."""
    membership = Membership.for_target(
        membership_request.membership_type,
        target_username=membership_request.requested_username,
        target_organization=membership_request.requested_organization,
    )
    return {} if membership is None else membership_term_email_context(membership=membership)


def previous_expires_at_for_extension(
    *,
    membership_request: MembershipRequest,
    membership_type: MembershipType,
) -> datetime.datetime | None:
    """Return the expiry for a membership in force if it can be extended.

    "In force" includes a lapsed membership an open request holds (`active()`), so a renewal
    approved late is still a renewal. With no row, or one that is no longer in force, return
    None so approval starts a new term.
    """
    current = Membership.for_target(
        membership_type,
        target_username=membership_request.requested_username,
        target_organization=membership_request.requested_organization,
    )
    if current is None or not Membership.objects.filter(pk=current.pk).active().exists():
        return None
    return current.expires_at


def preview_approval_terms(membership_request: MembershipRequest) -> tuple[datetime.datetime | None, int]:
    """What approving *membership_request* (possibly unsaved) would write: the expiry, and the yearly dues.

    The expiry is None for a term that starts at the approval, so its date is not known yet.
    """
    membership_type = membership_request.membership_type
    expires_at = MembershipLog.extended_expiry_at(
        approved_at=timezone.now(),
        previous_expires_at=previous_expires_at_for_extension(
            membership_request=membership_request,
            membership_type=membership_type,
        ),
    )
    dues_usd, _change = resolve_approval_dues(membership_request=membership_request, dues_usd=None, reason="")
    return expires_at, payable_dues_usd(membership_type, dues_usd)


def _realign_membership_term_start(
    *,
    membership: Membership,
    starts_at: datetime.datetime,
) -> MembershipLog:
    membership = (
        Membership.objects.select_related("membership_type", "target_organization")
        .select_for_update(of=("self",))
        .get(pk=membership.pk)
    )

    log_filters = membership.target_identity.for_membership_filter()
    approval_log = (
        MembershipLog.objects.select_for_update(of=("self",))
        .filter(
            **log_filters,
            membership_type=membership.membership_type,
            action=MembershipLog.Action.approved,
            created_at__gte=membership.created_at,
        )
        .order_by("created_at", "pk")
        .first()
    )
    if approval_log is None:
        raise ValidationError("Unable to locate the approval log for the current membership term")

    MembershipLog.objects.filter(pk=approval_log.pk).update(created_at=starts_at)
    Membership.objects.filter(pk=membership.pk).update(created_at=starts_at)

    approval_log.created_at = starts_at
    membership.created_at = starts_at
    return approval_log


def _execute_membership_grant(
    *,
    actor_username: str,
    membership_type: MembershipType,
    approved_at: datetime.datetime,
    previous_expires_at: datetime.datetime | None,
    log_prefix: str,
    dues_usd: int | None | Literal["carry"] = "carry",
    target_username: str = "",
    target_organization: Organization | None = None,
    membership_request: MembershipRequest,
    on_group_add_success: Callable[[], None] | None = None,
    on_group_sync_failed: Callable[[], None] | None = None,
    import_batch_id: uuid.UUID | None = None,
    verify_representative: bool = True,
) -> MembershipLog:
    """Record the approval and, after commit, grant the FreeIPA group access.

    The approval stands even if FreeIPA fails after commit (the committee decision is recorded
    first by design): the failure is noted on the request and reported to *on_group_sync_failed*.
    """
    if (not target_username) == (target_organization is None):
        raise ValueError("Provide exactly one of target_username or target_organization")

    request_id = membership_request.pk
    group_add_payload: tuple[str, str] | None = None
    representative_sync_payload: tuple[str, tuple[str, ...], str | None] | None = None

    # Read before the approval replaces the membership; a tier change leaves the old tier's group behind.
    old_membership = (
        Membership.objects.select_related("membership_type")
        .filter(
            **MembershipTargetIdentity.from_target_fields(
                username=target_username, organization=target_organization
            ).for_membership_filter(),
            membership_type__category=membership_type.category,
        )
        .first()
    )
    old_group_cn_for_cleanup: str | None = None
    if old_membership is not None:
        old_group_cn = old_membership.membership_type.group_cn
        if old_group_cn and old_group_cn != membership_type.group_cn:
            old_group_cn_for_cleanup = old_group_cn

    def report_group_sync_failure(group_cn: str) -> None:
        _try_add_note(
            membership_request=membership_request,
            username=actor_username,
            action={"type": "freeipa_group_add_failed", "group_cn": group_cn},
            log_prefix=log_prefix,
        )
        if on_group_sync_failed is not None:
            on_group_sync_failed()

    if target_organization is not None:
        new_group_cn = membership_type.group_cn
        representative_username = target_organization.representative
        if new_group_cn and representative_username:
            if verify_representative:
                missing_agreements = missing_required_agreements_for_user_in_group(
                    representative_username,
                    new_group_cn,
                )
                if missing_agreements:
                    missing_list = ", ".join(missing_agreements)
                    raise ValidationError(
                        "Representative must sign required agreements before approval: "
                        f"{missing_list}"
                    )

                try:
                    representative = FreeIPAUser.get(representative_username, respect_privacy=False)
                except Exception:
                    logger.exception(
                        "%s: FreeIPAUser.get failed (org representative) request_id=%s org_id=%s representative=%r",
                        log_prefix,
                        request_id,
                        target_organization.pk,
                        representative_username,
                        extra=current_exception_log_fields(),
                    )
                    raise

                if representative is None:
                    raise ValidationError("Unable to load the organization representative from FreeIPA")
                representative_username = representative.username

            representative_sync_payload = (
                representative_username,
                (new_group_cn,),
                old_group_cn_for_cleanup,
            )
    else:
        if not membership_type.group_cn:
            raise ValidationError("This membership type is not linked to a group")

        missing_agreements = missing_required_agreements_for_user_in_group(
            target_username,
            membership_type.group_cn,
        )
        if missing_agreements:
            missing_list = ", ".join(missing_agreements)
            raise ValidationError(
                "User must sign required agreements before approval: "
                f"{missing_list}"
            )

        try:
            user = FreeIPAUser.get(target_username, respect_privacy=False)
        except Exception:
            logger.exception(
                "%s: FreeIPAUser.get failed request_id=%s target=%r",
                log_prefix,
                request_id,
                target_username,
                extra=current_exception_log_fields(),
            )
            raise
        if user is None:
            raise ValidationError("Unable to load the requested user from FreeIPA")

        group_add_payload = (target_username, membership_type.group_cn)

    log = MembershipLog.create_for_approval(
        actor_username=actor_username,
        membership_type=membership_type,
        approved_at=approved_at,
        previous_expires_at=previous_expires_at,
        dues_usd=dues_usd,
        target_username=target_username,
        target_organization=target_organization,
        membership_request=membership_request,
        import_batch_id=import_batch_id,
    )

    if group_add_payload is not None:
        username_to_add, group_cn_to_add = group_add_payload

        def _on_commit_add_user_to_group() -> None:
            try:
                user_for_group_add = FreeIPAUser.get(username_to_add, respect_privacy=False)
            except Exception:
                logger.exception(
                    "%s: on_commit FreeIPAUser.get failed request_id=%s target=%r",
                    log_prefix,
                    request_id,
                    username_to_add,
                    extra=current_exception_log_fields(),
                )
                report_group_sync_failure(group_cn_to_add)
                return

            if user_for_group_add is None:
                logger.warning(
                    "%s: on_commit user missing for group add request_id=%s target=%r",
                    log_prefix,
                    request_id,
                    username_to_add,
                )
                report_group_sync_failure(group_cn_to_add)
                return

            # FreeIPA's "already a member" reply is not raised (see _raise_if_freeipa_failed),
            # so every exception here is a real failure.
            try:
                user_for_group_add.add_to_group(group_name=group_cn_to_add)
            except Exception:
                logger.exception(
                    "%s: on_commit add_to_group failed request_id=%s target=%r group_cn=%r",
                    log_prefix,
                    request_id,
                    user_for_group_add.username,
                    group_cn_to_add,
                    extra=current_exception_log_fields(),
                )
                report_group_sync_failure(group_cn_to_add)
                return

            if old_group_cn_for_cleanup:
                remove_previous_tier_group(
                    username=username_to_add,
                    group_cn=old_group_cn_for_cleanup,
                    membership_request_id=request_id,
                    log_prefix=log_prefix,
                )

            if on_group_add_success is not None:
                try:
                    on_group_add_success()
                except Exception:
                    logger.exception(
                        "%s: on_commit post-group-add callback failed request_id=%s target=%r group_cn=%r",
                        log_prefix,
                        request_id,
                        username_to_add,
                        group_cn_to_add,
                        extra=current_exception_log_fields(),
                    )

        transaction.on_commit(_on_commit_add_user_to_group)

    if representative_sync_payload is not None:
        representative_username, group_cns, old_group_cn_to_remove = representative_sync_payload

        def _on_commit_sync_representative_groups() -> None:
            if not sync_organization_representative_membership_groups(
                representative_username=representative_username,
                group_cns=group_cns,
                old_group_cn_to_remove=old_group_cn_to_remove,
                membership_request_id=request_id,
                log_prefix=log_prefix,
            ):
                report_group_sync_failure(",".join(group_cns))

        transaction.on_commit(_on_commit_sync_representative_groups)

    return log


def create_approved_membership_request(
    *,
    actor_username: str,
    membership_type: MembershipType,
    decided_at: datetime.datetime,
    requested_at: datetime.datetime | None = None,
    target_username: str = "",
    target_organization: Organization | None = None,
    responses: list[dict[str, str]] | None = None,
) -> MembershipRequest:
    """Record a membership granted outside the request workflow (admin grants, imports).

    Every membership then has a request, which its committee notes and history belong to.
    """
    membership_request = MembershipRequest.objects.create(
        requested_username=target_username,
        requested_organization=target_organization,
        membership_type=membership_type,
        status=MembershipRequest.Status.approved,
        decided_at=decided_at,
        decided_by_username=actor_username,
        responses=responses or [],
    )
    if requested_at is not None:
        # requested_at is auto_now_add, so it can only be backdated after creation.
        MembershipRequest.objects.filter(pk=membership_request.pk).update(requested_at=requested_at)
        membership_request.requested_at = requested_at
    return membership_request


@transaction.atomic
def grant_direct_membership(
    *,
    actor_username: str,
    membership_type: MembershipType,
    starts_at: datetime.datetime | None,
    expires_at: datetime.datetime | None,
    target_username: str = "",
    target_organization: Organization | None = None,
    approved_at: datetime.datetime | None = None,
    previous_expires_at: datetime.datetime | None = None,
    responses: list[dict[str, str]] | None = None,
    note: str = "",
    import_batch_id: uuid.UUID | None = None,
    verify_representative: bool = True,
) -> Membership:
    """Grant a membership outside the request workflow (admin grants, CSV imports).

    The approval happens at *approved_at* (default: *starts_at*, else now) and extends
    *previous_expires_at*; *starts_at* and *expires_at* then override the term the approval
    computed (None keeps it). An import (*import_batch_id*) is recorded and signalled like a
    request submitted and approved by the importer, and every log is tagged with its batch.
    *verify_representative* False skips the organization representative's agreements check and
    directory lookup.
    """
    if approved_at is None:
        approved_at = starts_at or timezone.now()
    membership_request = create_approved_membership_request(
        actor_username=actor_username,
        membership_type=membership_type,
        decided_at=approved_at,
        requested_at=starts_at,
        target_username=target_username,
        target_organization=target_organization,
        responses=responses,
    )
    if import_batch_id is not None:
        MembershipLog.create_for_request(
            membership_request=membership_request,
            actor_username=actor_username,
            import_batch_id=import_batch_id,
        )
    approval_log = _execute_membership_grant(
        actor_username=actor_username,
        membership_type=membership_type,
        approved_at=approved_at,
        previous_expires_at=previous_expires_at,
        log_prefix="grant_direct_membership",
        target_username=target_username,
        target_organization=target_organization,
        membership_request=membership_request,
        import_batch_id=import_batch_id,
        verify_representative=verify_representative,
    )

    membership = update_direct_membership_dates(
        actor_username=actor_username,
        membership=Membership.objects.get(
            **approval_log.target_identity.for_membership_filter(),
            membership_type=membership_type,
        ),
        starts_at=starts_at,
        expires_at=expires_at,
        membership_request=membership_request,
        import_batch_id=import_batch_id,
    )

    if note:
        add_note(membership_request=membership_request, username=actor_username, content=note)
    if import_batch_id is not None:
        for user_signal, organization_signal in (
            (astra_signals.membership_request_submitted, astra_signals.organization_membership_request_submitted),
            (astra_signals.membership_request_approved, astra_signals.organization_membership_request_approved),
        ):
            emit_membership_request_signal_on_commit(
                membership_request=membership_request,
                actor_username=actor_username,
                user_signal=user_signal,
                organization_signal=organization_signal,
            )

    return membership


@transaction.atomic
def update_direct_membership_dates(
    *,
    actor_username: str,
    membership: Membership,
    starts_at: datetime.datetime | None,
    expires_at: datetime.datetime | None,
    membership_request: MembershipRequest | None = None,
    import_batch_id: uuid.UUID | None = None,
) -> Membership:
    """Move the current term's start and expiry (None keeps it), logging both so the history
    agrees with the row. *membership_request* is the term's request when the caller has it."""
    membership = Membership.objects.select_related("membership_type", "target_organization").get(pk=membership.pk)

    if starts_at is not None and membership.created_at != starts_at:
        _realign_membership_term_start(membership=membership, starts_at=starts_at)
        membership.refresh_from_db()

    if expires_at is not None and membership.expires_at != expires_at:
        MembershipLog.create_for_expiry_change(
            actor_username=actor_username,
            membership_type=membership.membership_type,
            expires_at=expires_at,
            target_username=membership.target_username,
            target_organization=membership.target_organization,
            membership_request=membership_request,
            import_batch_id=import_batch_id,
        )
        membership.refresh_from_db()

    return membership


def record_membership_request_created(
    *,
    membership_request: MembershipRequest,
    actor_username: str,
    send_submitted_email: bool,
) -> Exception | None:
    """Record the initial request audit log and optionally email the requester.

    Returns the email failure, if any, once everything else is recorded: the request exists
    either way, so the caller decides how to tell the requester.
    """

    membership_type = membership_request.membership_type
    log_prefix = "record_membership_request_created"

    _try_add_note(
        membership_request=membership_request,
        username=actor_username,
        action={"type": "request_created"},
        log_prefix=log_prefix,
    )
    # Put any current or previous dues waiver in front of the committee reviewing this.
    waiver_message = dues_waiver_review_message(membership_request)
    if waiver_message is not None:
        _try_add_note(
            membership_request=membership_request,
            username=CUSTOS,
            content=waiver_message,
            action={"type": "dues_waiver_review"},
            log_prefix=log_prefix,
        )

    # An email failure must not lose the audit log or the signals, so it is returned last.
    email_error: Exception | None = None
    sent_email = None
    if send_submitted_email:
        try:
            sent_email = _send_membership_request_notification(
                target=build_membership_target(membership_request),
                membership_type=membership_type,
                template_name=settings.MEMBERSHIP_REQUEST_SUBMITTED_EMAIL_TEMPLATE_NAME,
                log_context={"request_id": membership_request.pk, "action": "submitted"},
            )
        except Exception as e:
            logger.exception(
                "%s: sending submitted email failed request_id=%s",
                log_prefix,
                membership_request.pk,
                extra=current_exception_log_fields(),
            )
            email_error = e

    _try_record_email_note(
        membership_request=membership_request,
        actor_username=actor_username,
        sent_email=sent_email,
        email_kind="submitted",
        log_prefix=log_prefix,
    )

    MembershipLog.create_for_request(membership_request=membership_request, actor_username=actor_username)

    # Mirror validation is scheduled by the receivers of these signals.
    emit_membership_request_signal_on_commit(
        membership_request=membership_request,
        actor_username=actor_username,
        user_signal=astra_signals.membership_request_submitted,
        organization_signal=astra_signals.organization_membership_request_submitted,
    )

    return email_error


@transaction.atomic
def approve_membership_request(
    *,
    membership_request: MembershipRequest,
    actor_username: str,
    send_approved_email: bool,
    allow_on_hold_override: bool = False,
    on_hold_override_justification: str = "",
    decided_at: datetime.datetime | None = None,
    on_group_add_success: Callable[[], None] | None = None,
    on_group_sync_failed: Callable[[], None] | None = None,
    dues_usd: int | None = None,
    dues_reason: str = "",
    embargo_confirmed: bool = False,
    custom_email: bool = False,
) -> MembershipLog:
    """Approve a membership request using the same code path as the UI.

    This function applies FreeIPA side-effects and records the approval log.
    It updates the request status fields and optionally emails the requester.
    *dues_usd* is the committee's decision on a sponsor's dues for the new term
    (None: keep a same-tier waiver); changing them requires *dues_reason*.
    An embargoed country refuses the approval unless *embargo_confirmed*.
    *custom_email* records that the committee writes the approval email itself.
    """

    membership_request = lock_membership_request(membership_request.pk)
    membership_type = membership_request.membership_type
    decided = decided_at or timezone.now()
    log_prefix = "approve_membership_request"

    original_status = membership_request.status
    allowed_statuses = {MembershipRequest.Status.pending}
    if allow_on_hold_override:
        allowed_statuses.add(MembershipRequest.Status.on_hold)
    if original_status not in allowed_statuses:
        if allow_on_hold_override:
            raise ValidationError("Only pending or on-hold requests can be approved")
        raise ValidationError("Only pending requests can be approved")

    if membership_request.is_organization_target:
        org = membership_request.requested_organization
        if org is None:
            raise ValidationError("Organization not found")

    previous_expires_at = previous_expires_at_for_extension(
        membership_request=membership_request,
        membership_type=membership_type,
    )
    # Validated before anything changes, so a missing reason rejects the approval.
    log_dues_usd, dues_change = resolve_approval_dues(
        membership_request=membership_request,
        dues_usd=dues_usd,
        reason=dues_reason,
    )

    membership_request.status = MembershipRequest.Status.approved
    membership_request.on_hold_at = None
    membership_request.decided_at = decided
    membership_request.decided_by_username = actor_username
    membership_request.save(update_fields=["status", "on_hold_at", "decided_at", "decided_by_username"])

    log = _execute_membership_grant(
        actor_username=actor_username,
        membership_type=membership_type,
        approved_at=decided,
        previous_expires_at=previous_expires_at,
        log_prefix=log_prefix,
        target_username=membership_request.requested_username,
        target_organization=membership_request.requested_organization,
        membership_request=membership_request,
        on_group_add_success=on_group_add_success,
        on_group_sync_failed=on_group_sync_failed,
        dues_usd=log_dues_usd,
    )

    # After the grant's own checks; refusing here still rolls all of it back, and the group
    # access is only given on commit.
    try:
        embargo = embargoed_country_for_request(membership_request)
    except Exception:
        # The approval goes on as far as FreeIPA lets it; bulk approval, which asks nobody, skips instead.
        logger.exception(
            "%s: embargo check failed request_id=%s",
            log_prefix,
            membership_request.pk,
            extra=current_exception_log_fields(),
        )
        embargo = None
    if embargo is not None and not embargo_confirmed:
        raise ValidationError(
            f"Compliance warning: the declared country of residence, {country_name_from_code(embargo.code)}, "
            "is on the list of embargoed countries."
        )

    if dues_change is not None:
        record_dues_change(
            organization=membership_request.requested_organization,
            membership_type=membership_type,
            old_dues_usd=dues_change.old_dues_usd,
            new_dues_usd=dues_change.new_dues_usd,
            reason=dues_change.reason,
            actor_username=actor_username,
            membership_request=membership_request,
        )

    sent_email = None
    if send_approved_email:
        template_name = _resolve_approval_template_name(
            membership_type=membership_type,
            is_organization_target=membership_request.is_organization_target,
            previous_expires_at=previous_expires_at,
        )
        target = build_membership_target(membership_request)
        if target.email:
            _ensure_configured_email_template_exists(template_name=template_name)
        invoice_membership = approval_invoice_membership(
            membership_request=membership_request,
            previous_expires_at=previous_expires_at,
        )
        try:
            sent_email = _send_membership_request_notification(
                target=target,
                membership_type=membership_type,
                template_name=template_name,
                extra_context=approval_email_context(membership_request),
                log_context={
                    "request_id": membership_request.pk,
                    "action": "approved",
                },
                invoice_membership=invoice_membership,
                invoice_actor_username=actor_username,
            )
        except Exception:
            logger.exception(
                "%s: sending approved email failed request_id=%s",
                log_prefix,
                membership_request.pk,
                extra=current_exception_log_fields(),
            )
            raise

    approved_action: dict[str, object] = {"type": "request_approved"}
    if embargo is not None:
        approved_action["embargoed_country"] = embargo.code
    if custom_email:
        approved_action["custom_email"] = True
        # The email written later has to know it is about a renewal.
        if previous_expires_at is not None:
            approved_action["previous_expires_at"] = previous_expires_at.isoformat()
    _try_add_note(
        membership_request=membership_request,
        username=actor_username,
        action=approved_action,
        log_prefix=log_prefix,
    )
    if original_status == MembershipRequest.Status.on_hold:
        note_action: dict[str, str] = {"type": "on_hold_override_approved", "by": actor_username}
        if on_hold_override_justification:
            note_action["actors_note"] = on_hold_override_justification
        _try_add_note(
            membership_request=membership_request,
            username=actor_username,
            action=note_action,
            log_prefix=log_prefix,
        )
    _try_record_email_note(
        membership_request=membership_request,
        actor_username=actor_username,
        sent_email=sent_email,
        email_kind="approved",
        log_prefix=log_prefix,
    )

    emit_membership_request_signal_on_commit(
        membership_request=membership_request,
        actor_username=actor_username,
        user_signal=astra_signals.membership_request_approved,
        organization_signal=astra_signals.organization_membership_request_approved,
    )

    return log


def approve_on_hold_membership_request(
    *,
    request_id: int,
    actor_username: str,
    justification: str,
    send_approved_email: bool = True,
    on_group_sync_failed: Callable[[], None] | None = None,
    embargo_confirmed: bool = False,
) -> MembershipLog:
    membership_request = MembershipRequest.objects.select_related("membership_type", "requested_organization").get(pk=request_id)

    if membership_request.status != MembershipRequest.Status.on_hold:
        raise ValidationError("Only on-hold requests can be approved with override")

    if not justification:
        raise ValidationError("Override justification is required")

    return approve_membership_request(
        membership_request=membership_request,
        actor_username=actor_username,
        send_approved_email=send_approved_email,
        allow_on_hold_override=True,
        on_hold_override_justification=justification,
        on_group_sync_failed=on_group_sync_failed,
        embargo_confirmed=embargo_confirmed,
    )


@transaction.atomic
def reject_membership_request(
    *,
    membership_request: MembershipRequest,
    actor_username: str,
    rejection_reason: str,
    send_rejected_email: bool,
    decided_at: datetime.datetime | None = None,
    custom_email: bool = False,
) -> tuple[MembershipLog, Exception | None]:
    membership_request = lock_membership_request(membership_request.pk)
    membership_type = membership_request.membership_type
    decided = decided_at or timezone.now()
    log_prefix = "reject_membership_request"

    if membership_request.status not in MembershipRequest.OPEN_STATUSES:
        raise ValidationError("Only pending or on-hold requests can be rejected")

    if rejection_reason:
        existing = membership_request.responses
        if isinstance(existing, list):
            responses = list(existing)
        else:
            responses = []

        # Preserve the applicant's original answers; store the committee's reason
        # as an additional response item so it is visible on request detail pages.
        responses.append({"Rejection reason": rejection_reason})
        membership_request.responses = responses

    target = build_membership_target(membership_request)

    membership_request.status = MembershipRequest.Status.rejected
    membership_request.decided_at = decided
    membership_request.decided_by_username = actor_username
    membership_request.save(update_fields=["responses", "status", "decided_at", "decided_by_username"])

    email_error: Exception | None = None
    sent_email = None
    if send_rejected_email:
        try:
            sent_email = _send_membership_request_notification(
                target=target,
                membership_type=membership_type,
                template_name=settings.MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME,
                extra_context=freeform_message_email_context(key="rejection_reason", value=rejection_reason),
                log_context={
                    "request_id": membership_request.pk,
                    "action": "rejected",
                },
            )

        except Exception as e:
            logger.exception(
                "%s: sending rejected email failed request_id=%s",
                log_prefix,
                membership_request.pk,
                extra=current_exception_log_fields(),
            )
            email_error = e

    log = MembershipLog.create_for_request(
        membership_request=membership_request,
        actor_username=actor_username,
        action=MembershipLog.Action.rejected,
        rejection_reason=rejection_reason,
    )

    _try_add_note(
        membership_request=membership_request,
        username=actor_username,
        action={"type": "request_rejected", "custom_email": True} if custom_email else {"type": "request_rejected"},
        log_prefix=log_prefix,
    )
    _try_record_email_note(
        membership_request=membership_request,
        actor_username=actor_username,
        sent_email=sent_email,
        email_kind="rejected",
        log_prefix=log_prefix,
    )

    emit_membership_request_signal_on_commit(
        membership_request=membership_request,
        actor_username=actor_username,
        user_signal=astra_signals.membership_request_rejected,
        organization_signal=astra_signals.organization_membership_request_rejected,
    )

    return log, email_error


@transaction.atomic
def ignore_membership_request(
    *,
    membership_request: MembershipRequest,
    actor_username: str,
    decided_at: datetime.datetime | None = None,
) -> MembershipLog:
    membership_request = lock_membership_request(membership_request.pk)
    decided = decided_at or timezone.now()
    log_prefix = "ignore_membership_request"

    if membership_request.status not in MembershipRequest.OPEN_STATUSES:
        raise ValidationError("Only pending or on-hold requests can be ignored")

    membership_request.status = MembershipRequest.Status.ignored
    membership_request.decided_at = decided
    membership_request.decided_by_username = actor_username
    membership_request.save(update_fields=["status", "decided_at", "decided_by_username"])

    log = MembershipLog.create_for_request(
        membership_request=membership_request,
        actor_username=actor_username,
        action=MembershipLog.Action.ignored,
    )

    _try_add_note(
        membership_request=membership_request,
        username=actor_username,
        action={"type": "request_ignored"},
        log_prefix=log_prefix,
    )

    return log


def open_request_in_category(
    *, target: MembershipTargetIdentity, category: MembershipTypeCategory
) -> MembershipRequest | None:
    """The target's open request in *category*: the rule is one open request per target and category."""
    return (
        MembershipRequest.objects.open()
        .filter(membership_type__category=category, **target.for_membership_request_filter())
        .order_by("-requested_at", "-pk")
        .first()
    )


def lock_category_and_find_open_request(
    *, target: MembershipTargetIdentity, category: MembershipTypeCategory
) -> MembershipRequest | None:
    """`open_request_in_category` under a lock that serialises writers per target and category.

    The unique constraints are per type, so only this lock keeps concurrent submits and reopens
    from each creating an open request. Call it inside the transaction that does the write: the
    lock is held until that transaction ends.
    """
    with advisory_xact_lock(f"membership_request:{target.kind}:{target.identifier}:{category.pk}"):
        return open_request_in_category(target=target, category=category)


@transaction.atomic
def reopen_ignored_membership_request(
    *,
    membership_request: MembershipRequest,
    actor_username: str,
) -> MembershipLog:
    """Reopen an ignored membership request, returning it to pending.

    Transition: ignored -> pending.
    Raises ValidationError if the request is not ignored, or if another
    open request already exists for the same target and membership category.
    """
    membership_request = lock_membership_request(membership_request.pk)
    if membership_request.status != MembershipRequest.Status.ignored:
        raise ValidationError("Only ignored requests can be reopened")

    membership_type = membership_request.membership_type
    log_prefix = "reopen_ignored_membership_request"

    # The ignored request itself is not open, so any hit is another request.
    if lock_category_and_find_open_request(
        target=membership_request.target_identity, category=membership_type.category
    ):
        raise ValidationError("Cannot reopen: an open request already exists in this category.")

    membership_request.status = MembershipRequest.Status.pending
    membership_request.decided_at = None
    membership_request.decided_by_username = ""
    membership_request.on_hold_at = None
    membership_request.save(update_fields=["status", "decided_at", "decided_by_username", "on_hold_at"])

    log = MembershipLog.create_for_request(
        membership_request=membership_request,
        actor_username=actor_username,
        action=MembershipLog.Action.reopened,
    )

    _try_add_note(
        membership_request=membership_request,
        username=actor_username,
        action={"type": "request_reopened"},
        log_prefix=log_prefix,
    )

    return log


@transaction.atomic
def put_membership_request_on_hold(
    *,
    membership_request: MembershipRequest,
    actor_username: str,
    rfi_message: str,
    send_rfi_email: bool,
    application_url: str,
    held_at: datetime.datetime | None = None,
) -> tuple[MembershipLog, Exception | None]:
    """Move a pending request to on-hold and (optionally) email an RFI.

    Valid transitions:
    - pending -> on_hold
    """

    membership_request = lock_membership_request(membership_request.pk)
    membership_type = membership_request.membership_type
    now = held_at or timezone.now()
    log_prefix = "put_membership_request_on_hold"

    if membership_request.status != MembershipRequest.Status.pending:
        raise ValidationError("Only pending requests can be put on hold")

    # The standard RFI email exists to ask something; a custom email is written separately in Send Mail.
    if send_rfi_email and not rfi_message:
        raise ValidationError("Enter the message for the request for information.")

    membership_request.status = MembershipRequest.Status.on_hold
    membership_request.on_hold_at = now
    membership_request.save(update_fields=["status", "on_hold_at"])

    target = build_membership_target(membership_request)

    email_error: Exception | None = None
    sent_email = None
    if send_rfi_email and target.email:
        try:
            sent_email = _send_membership_request_notification(
                target=target,
                membership_type=membership_type,
                template_name=settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME,
                extra_context={
                    **freeform_message_email_context(key="rfi_message", value=rfi_message),
                    "application_url": application_url,
                },
                log_context={
                    "request_id": membership_request.pk,
                    "action": "rfi",
                },
            )
        except Exception as e:
            logger.exception(
                "%s: sending RFI email failed request_id=%s",
                log_prefix,
                membership_request.pk,
                extra=current_exception_log_fields(),
            )
            email_error = e
    elif send_rfi_email:
        _send_membership_request_notification(
            target=target,
            membership_type=membership_type,
            template_name=settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME,
            log_context={
                "request_id": membership_request.pk,
                "action": "rfi",
            },
        )

    log = MembershipLog.create_for_request(
        membership_request=membership_request,
        actor_username=actor_username,
        action=MembershipLog.Action.on_hold,
        # Persist the RFI message on the log so it can be surfaced later (e.g.
        # in the committee minutes). The field is a generic reason column shared
        # with rejections.
        rejection_reason=rfi_message,
    )

    _try_add_note(
        membership_request=membership_request,
        username=actor_username,
        # A custom email replaces the message with wording this log never sees.
        action={"type": "request_on_hold"} if send_rfi_email else {"type": "request_on_hold", "custom_email": True},
        log_prefix=log_prefix,
    )
    _try_record_email_note(
        membership_request=membership_request,
        actor_username=actor_username,
        sent_email=sent_email,
        email_kind="rfi",
        log_prefix=log_prefix,
    )

    emit_membership_request_signal_on_commit(
        membership_request=membership_request,
        actor_username=actor_username,
        user_signal=astra_signals.membership_rfi_sent,
        organization_signal=astra_signals.organization_membership_rfi_sent,
    )

    return log, email_error


@transaction.atomic
def resubmit_membership_request(
    *,
    membership_request: MembershipRequest,
    actor_username: str,
    updated_responses: list[dict[str, str]],
    resubmitted_at: datetime.datetime | None = None,
) -> MembershipLog:
    """Update a request's answers and move it from on-hold back to pending."""

    membership_request = lock_membership_request(membership_request.pk)

    if membership_request.status != MembershipRequest.Status.on_hold:
        raise ValidationError("Only on-hold requests can be resubmitted")

    normalized_existing_responses = normalize_membership_request_responses(responses=membership_request.responses)
    normalized_updated_responses = normalize_membership_request_responses(responses=updated_responses)
    normalized_existing_response_list = normalized_existing_responses.as_responses()
    normalized_updated_response_list = normalized_updated_responses.as_responses()
    existing_mirror_answers = mirror_request_answers_from_responses(
        membership_type=membership_request.membership_type,
        responses=normalized_existing_response_list,
    )
    updated_mirror_answers = mirror_request_answers_from_responses(
        membership_type=membership_request.membership_type,
        responses=normalized_updated_response_list,
    )

    unchanged_responses = normalized_existing_response_list == normalized_updated_response_list
    unchanged_mirror_answers = (
        existing_mirror_answers is not None
        and updated_mirror_answers is not None
        and mirror_answers_fingerprint(existing_mirror_answers) == mirror_answers_fingerprint(updated_mirror_answers)
    )

    if unchanged_responses or unchanged_mirror_answers:
        raise ValidationError("Please update your request before resubmitting it")

    membership_request.responses = normalized_updated_response_list
    membership_request.status = MembershipRequest.Status.pending
    membership_request.on_hold_at = None
    try:
        with transaction.atomic():
            membership_request.save(update_fields=["responses", "status", "on_hold_at"])
    except IntegrityError as exc:
        raise ValidationError(
            "Cannot resubmit: a conflicting open request exists for this target and membership type."
        ) from exc

    log = MembershipLog.create_for_request(
        membership_request=membership_request,
        actor_username=actor_username,
        action=MembershipLog.Action.resubmitted,
    )

    _try_add_note(
        membership_request=membership_request,
        username=actor_username,
        action={"type": "request_resubmitted", "old_responses": normalized_existing_response_list},
        log_prefix="resubmit_membership_request",
    )

    # Mirror validation is rescheduled by the receivers of these signals.
    emit_membership_request_signal_on_commit(
        membership_request=membership_request,
        actor_username=actor_username,
        user_signal=astra_signals.membership_rfi_replied,
        organization_signal=astra_signals.organization_membership_rfi_replied,
    )

    return log


@transaction.atomic
def rescind_membership_request(
    *,
    membership_request: MembershipRequest,
    actor_username: str,
    rescinded_at: datetime.datetime | None = None,
) -> MembershipLog:
    """Allow the requester to rescind a pending request."""

    membership_request = lock_membership_request(membership_request.pk)
    now = rescinded_at or timezone.now()

    if membership_request.status not in MembershipRequest.OPEN_STATUSES:
        raise ValidationError("Only pending or on-hold requests can be withdrawn")

    membership_request.status = MembershipRequest.Status.rescinded
    membership_request.decided_at = now
    membership_request.decided_by_username = actor_username
    membership_request.save(update_fields=["status", "decided_at", "decided_by_username"])

    log = MembershipLog.create_for_request(
        membership_request=membership_request,
        actor_username=actor_username,
        action=MembershipLog.Action.rescinded,
    )

    _try_add_note(
        membership_request=membership_request,
        username=actor_username,
        action={"type": "request_rescinded"},
        log_prefix="rescind_membership_request",
    )

    emit_membership_request_signal_on_commit(
        membership_request=membership_request,
        actor_username=actor_username,
        user_signal=astra_signals.membership_request_rescinded,
        organization_signal=astra_signals.organization_membership_request_rescinded,
    )

    return log
