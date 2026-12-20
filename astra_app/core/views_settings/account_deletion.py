import logging

from django.db import IntegrityError, transaction
from django.http import HttpRequest, JsonResponse
from django.utils import timezone

from core import signals as astra_signals
from core.account_deletion import get_account_deletion_blockers
from core.form_payloads import form_errors_response
from core.forms_selfservice import AccountDeletionRequestForm, MembershipTerminationForm
from core.membership import get_valid_memberships, terminate_membership
from core.models import (
    AccountDeletionRequest,
    MembershipLog,
    MembershipTerminationFeedback,
    MembershipType,
)
from core.signals import membership_self_terminated, send_on_commit
from core.views_settings._helpers import (
    _active_account_deletion_request,
    _allow_destructive_action,
    _reauthenticate,
)
from core.views_utils import get_username, json_error, json_post_only

logger = logging.getLogger(__name__)


@json_post_only
def settings_membership_terminate_api(request: HttpRequest, membership_type_code: str) -> JsonResponse:
    username = get_username(request)
    if not _allow_destructive_action(
        request,
        scope="settings_membership_terminate",
        username=username,
        limit=5,
        window_seconds=3600,
    ):
        return json_error("Too many membership termination attempts. Please try again later.", status=429)

    membership_type = MembershipType.objects.filter(code=membership_type_code, enabled=True).first()
    active_membership = None
    if membership_type is not None:
        active_membership = next(
            (
                membership
                for membership in get_valid_memberships(username=username)
                if membership.membership_type.code == membership_type.code
            ),
            None,
        )
    if membership_type is None or active_membership is None:
        return json_error("That membership is no longer active.", status=404)

    form = MembershipTerminationForm(request.POST)
    if not form.is_valid():
        return form_errors_response(form)

    if (reauth_error := _reauthenticate(request, form, password_field="current_password")) is not None:
        return reauth_error

    try:
        with transaction.atomic():
            # Revoking never raises, so the except below only sees local persistence failures.
            log = terminate_membership(
                membership=active_membership,
                actor_username=username,
                reason_category=form.cleaned_data["reason_category"],
            )
            if log is None:
                return json_error("Failed to remove your membership from FreeIPA.", status=502)
            feedback = MembershipTerminationFeedback.objects.create(
                membership_log=log,
                reason_category=form.cleaned_data["reason_category"],
                reason_text=form.cleaned_data["reason_text"],
            )
            transaction.on_commit(
                lambda: membership_self_terminated.send(
                    sender=MembershipLog,
                    actor=username,
                    username=username,
                    membership_type=membership_type,
                    termination_feedback=feedback,
                )
            )
    except Exception:
        logger.critical(
            "Membership self-termination partial failure username=%s group_cn=%s: "
            "FreeIPA removal succeeded but local persistence failed; manual reconciliation required",
            username,
            membership_type.group_cn,
            exc_info=True,
        )
        return json_error(
            "We removed your membership in FreeIPA, but failed to finish recording the change locally. "
            "Please contact support so we can reconcile it.",
            status=500,
        )

    return JsonResponse({"ok": True})


@json_post_only
def settings_account_deletion_request_api(request: HttpRequest) -> JsonResponse:
    username = get_username(request)
    already_requested = JsonResponse({"ok": True, "created": False})
    if _active_account_deletion_request(username) is not None:
        return already_requested

    if not _allow_destructive_action(
        request,
        scope="settings_account_deletion_request",
        username=username,
        limit=3,
        window_seconds=3600,
    ):
        return json_error("Too many account deletion requests. Please try again later.", status=429)

    form = AccountDeletionRequestForm(request.POST)
    if not form.is_valid():
        return form_errors_response(form)

    if (reauth_error := _reauthenticate(request, form, password_field="current_password")) is not None:
        return reauth_error

    blocker_codes, _warnings = get_account_deletion_blockers(username)
    try:
        with transaction.atomic():
            # Lock out a concurrent submission that slipped past the check above.
            if (
                AccountDeletionRequest.objects.select_for_update()
                .filter(username=username, status__in=AccountDeletionRequest.ACTIVE_STATUSES)
                .exists()
            ):
                return already_requested
            created_request = AccountDeletionRequest.objects.create(
                username=username,
                status=AccountDeletionRequest.Status.pending_review,
                reason_category=form.cleaned_data["reason_category"],
                reason_text=form.cleaned_data["reason_text"],
                manual_review_required=bool(blocker_codes),
                blocker_codes=blocker_codes,
                fresh_auth_at=timezone.now(),
            )
            send_on_commit(
                astra_signals.account_deletion_requested,
                sender=AccountDeletionRequest,
                instance_kwarg="account_deletion_request",
                pk=created_request.pk,
                actor=username,
            )
    except IntegrityError:
        return already_requested

    return JsonResponse({"ok": True, "created": True})


@json_post_only
def settings_account_deletion_cancel_api(request: HttpRequest) -> JsonResponse:
    username = get_username(request)
    try:
        with transaction.atomic():
            active_request = (
                AccountDeletionRequest.objects.select_for_update()
                .filter(
                    username=username,
                    status__in=(
                        AccountDeletionRequest.Status.pending_review,
                        AccountDeletionRequest.Status.pending_privilege_check,
                    ),
                )
                .order_by("-created_at", "-pk")
                .first()
            )
            if active_request is None:
                return json_error("There is no pending account deletion request to cancel.", status=404)

            active_request.status = AccountDeletionRequest.Status.cancelled
            active_request.save(update_fields=["status", "reason_cleanup_due_at", "updated_at"])
            send_on_commit(
                astra_signals.account_deletion_cancelled,
                sender=AccountDeletionRequest,
                instance_kwarg="account_deletion_request",
                pk=active_request.pk,
                actor=username,
            )
    except IntegrityError:
        return json_error("Unable to cancel your account deletion request right now.", status=409)

    return JsonResponse({"ok": True})
