"""REST API endpoints for account invitations."""

import logging
from dataclasses import asdict
from typing import Any

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.db.models import Count, Max, Q, QuerySet
from django.db.models.functions import Lower
from django.http import HttpRequest, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from post_office.models import EmailTemplate

from core import mail_runs
from core.account_invitation_reconcile import persist_non_org_invitation_acceptance
from core.account_invitations import (
    INVITATION_CSV_OPTIONAL_COLUMNS,
    INVITATION_CSV_REQUIRED_COLUMNS,
    InvitationCsvColumnsError,
    _send_account_invitation_email,
    bulk_invitation_template_names,
    classify_invitation_upload_rows,
    dismiss_account_invitations,
    find_account_invitation_matches,
    invitation_resend_blocker,
    normalize_invitation_email,
    parse_invitation_csv,
    refresh_account_invitations,
    resolve_invitation_template_selection,
    send_account_invitation_rows,
)
from core.api_pagination import paginate
from core.form_payloads import form_errors_response
from core.forms_base import StyledForm
from core.freeipa.circuit_breaker import FREEIPA_AVAILABILITY_ERRORS
from core.freeipa.user import FreeIPAEmailIndex
from core.logging_extras import current_exception_log_fields
from core.mail_runs import MailRunActive
from core.models import AccountInvitation, AccountInvitationSend, MailRunKind
from core.permissions import ASTRA_ADD_MEMBERSHIP, json_permission_required
from core.rate_limit import charge_counter
from core.text import normalize_str
from core.views_utils import (
    MSG_SERVICE_UNAVAILABLE,
    get_username,
    json_error,
    json_get_only,
    json_post_only,
    parse_page_request,
    request_data,
)

logger = logging.getLogger(__name__)

# The uploaded rows wait here between the preview and the send step, so the send
# acts on exactly what was previewed and the client never re-submits the CSV.
_PREVIEW_SESSION_KEY = "account_invitation_preview_v1"

_TEMPLATE_SELECTION_ERRORS: dict[str, str] = {
    "no_templates": "No invitation templates are configured.",
    "template_invalid": "Select a valid email template.",
    "template_unavailable": "The selected email template is not available.",
}


def _raw_datetime(value: timezone.datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat()


def _existing_invitations_by_normalized_email(emails: set[str]) -> dict[str, AccountInvitation]:
    normalized_emails = {normalize_invitation_email(email) for email in emails if normalize_invitation_email(email)}
    if not normalized_emails:
        return {}

    invitations = AccountInvitation.objects.annotate(normalized_email=Lower("email")).filter(
        normalized_email__in=normalized_emails
    )
    existing: dict[str, AccountInvitation] = {}
    for invitation in invitations:
        normalized = normalize_invitation_email(invitation.email)
        if normalized:
            # Legacy rows may carry mixed-case emails; keep matching keyed by
            # normalized lowercase email so CSV imports remain case-insensitive.
            existing[normalized] = invitation
    return existing


def _format_invitation_row(invitation: AccountInvitation) -> dict[str, Any]:
    row: dict[str, Any] = {
        "invitation_id": invitation.pk,
        "email": invitation.email,
        "full_name": invitation.full_name or "",
        "note": invitation.note or "",
        "invited_by_username": invitation.invited_by_username,
        "invited_at": _raw_datetime(invitation.invited_at),
        "send_count": invitation.send_count,
        "last_sent_at": _raw_datetime(invitation.last_sent_at),
        "status": "pending" if invitation.accepted_at is None else "accepted",
    }

    if invitation.accepted_at is not None:
        row["accepted_at"] = _raw_datetime(invitation.accepted_at)
        row["accepted_username"] = invitation.accepted_username
        row["freeipa_matched_usernames"] = invitation.freeipa_matched_usernames or []

    if invitation.organization_id:
        row["organization_id"] = invitation.organization_id
        row["organization_name"] = invitation.organization.name

    return row


def _invitations_page_response(request: HttpRequest, queryset: QuerySet[AccountInvitation]) -> JsonResponse:
    try:
        page, page_size = parse_page_request(request, additional_allowed_params={"q"})
    except ValueError as exc:
        return json_error(str(exc), status=400)

    if q := normalize_str(request.GET.get("q")):
        queryset = queryset.filter(Q(full_name__icontains=q) | Q(email__icontains=q) | Q(note__icontains=q))

    # _format_invitation_row reads the send stats annotated on the page.
    queued = Q(sends__result=AccountInvitationSend.Result.queued)
    invitations = queryset.select_related("organization").annotate(
        send_count=Count("sends", filter=queued),
        last_sent_at=Max("sends__sent_at", filter=queued),
    )
    page_obj, pagination = paginate(invitations, page, page_size)
    return JsonResponse(
        {"data": [_format_invitation_row(invitation) for invitation in page_obj], "pagination": pagination}
    )


@json_get_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def account_invitations_pending_detail_api(request: HttpRequest) -> JsonResponse:
    queryset = AccountInvitation.objects.filter(
        accepted_at__isnull=True,
        dismissed_at__isnull=True,
    ).order_by("-invited_at")
    return _invitations_page_response(request, queryset)


@json_get_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def account_invitations_accepted_detail_api(request: HttpRequest) -> JsonResponse:
    queryset = AccountInvitation.objects.filter(
        accepted_at__isnull=False,
        dismissed_at__isnull=True,
    ).order_by("-accepted_at")
    return _invitations_page_response(request, queryset)


class AccountInvitationUploadForm(StyledForm):
    csv_file = forms.FileField()
    # Set when the file's headings lack the email column; the page words that one itself.
    columns_error: InvitationCsvColumnsError | None = None

    def clean_csv_file(self) -> list[dict[str, str]]:
        """Replace the upload with its parsed rows, so every CSV problem is a field error."""
        uploaded: UploadedFile = self.cleaned_data["csv_file"]
        if uploaded.size > settings.ACCOUNT_INVITATION_MAX_UPLOAD_BYTES:
            raise ValidationError("CSV file is too large.")
        try:
            text = uploaded.read().decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValidationError("CSV file must be UTF-8 encoded.") from exc
        try:
            return parse_invitation_csv(text, max_rows=settings.ACCOUNT_INVITATION_MAX_CSV_ROWS)
        except InvitationCsvColumnsError as exc:
            self.columns_error = exc
            raise ValidationError(str(exc)) from exc
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def account_invitations_upload_api(request: HttpRequest) -> JsonResponse:
    """Classify an uploaded CSV for preview and keep its rows for the send step."""
    email_templates = list(EmailTemplate.objects.filter(name__in=bulk_invitation_template_names()).order_by("name"))
    form = AccountInvitationUploadForm(request.POST, request.FILES)
    if form.is_valid() and not email_templates:
        form.add_error("csv_file", "No invitation templates are configured.")
    if form.columns_error is not None:
        return JsonResponse(
            {
                "ok": False,
                "missing_column": {
                    "found": form.columns_error.found,
                    "required": INVITATION_CSV_REQUIRED_COLUMNS,
                    "optional": INVITATION_CSV_OPTIONAL_COLUMNS,
                },
            },
            status=400,
        )
    if form.errors:
        return form_errors_response(form)

    rows: list[dict[str, str]] = form.cleaned_data["csv_file"]
    existing = _existing_invitations_by_normalized_email({row["email"] for row in rows})
    classified_rows, counts = classify_invitation_upload_rows(
        rows,
        existing_invitations=existing,
        freeipa_lookup=FreeIPAEmailIndex().usernames_for,
    )
    request.session[_PREVIEW_SESSION_KEY] = {"rows": rows}

    return JsonResponse(
        {
            "ok": True,
            "rows": [
                {
                    "email": row.email,
                    "full_name": row.full_name,
                    "note": row.note,
                    "status": row.status,
                    "reason": row.reason,
                    "freeipa_usernames": row.freeipa_usernames,
                }
                for row in classified_rows
            ],
            "counts": counts,
            "email_templates": [
                {"name": template.name, "description": template.description} for template in email_templates
            ],
        }
    )


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def account_invitations_send_api(request: HttpRequest) -> JsonResponse:
    """Queue invitations for the previewed rows, re-classifying them against current data."""
    actor_username = get_username(request)
    if not charge_counter(
        group="rate_limit",
        scope="account_invitation_bulk_send",
        key_parts=[actor_username],
        limit=settings.ACCOUNT_INVITATION_BULK_SEND_LIMIT,
        window_seconds=settings.ACCOUNT_INVITATION_BULK_SEND_WINDOW_SECONDS,
        username=actor_username,
    ):
        return json_error("Too many send attempts. Try again shortly.", status=429)

    preview = request.session.get(_PREVIEW_SESSION_KEY)
    if preview is None:
        return json_error("Invitation preview data is missing. Please upload the CSV again.", status=400)
    rows: list[dict[str, str]] = preview["rows"]

    requested_template_name = normalize_str(request.POST.get("email_template"))
    if requested_template_name == settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME:
        return json_error("The organization claim template cannot be used for CSV bulk invitations.", status=400)
    template_name, template_error = resolve_invitation_template_selection(
        template_names=bulk_invitation_template_names(),
        selected_name=requested_template_name,
        allow_default=False,
    )
    if template_error is not None:
        return json_error(_TEMPLATE_SELECTION_ERRORS[template_error], status=400)

    now = timezone.now()
    existing = _existing_invitations_by_normalized_email({row["email"] for row in rows})

    def _send_email(invitation: AccountInvitation) -> str:
        return _send_account_invitation_email(
            invitation=invitation,
            actor_username=actor_username,
            template_name=template_name,
            now=now,
        )

    summary = send_account_invitation_rows(
        rows=rows,
        actor_username=actor_username,
        template_name=template_name,
        now=now,
        existing_invitations=existing,
        freeipa_lookup=FreeIPAEmailIndex().usernames_for,
        send_email=_send_email,
    )
    request.session.pop(_PREVIEW_SESSION_KEY, None)

    logger.info(
        "Account invitation bulk send queued=%s existing=%s invalid=%s duplicate=%s skipped_org_linked=%s config_error=%s failed=%s",
        summary.queued,
        summary.existing,
        summary.invalid,
        summary.duplicate,
        summary.skipped_org_linked,
        summary.config_error,
        summary.failed,
    )
    return JsonResponse({"ok": True, **asdict(summary)})


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def account_invitations_refresh_api(request: HttpRequest) -> JsonResponse:
    """Check pending and accepted invitations against FreeIPA and update their acceptance."""
    try:
        summary = refresh_account_invitations(actor_username=get_username(request), now=timezone.now())
        return JsonResponse({
            "ok": True,
            "pending_checked": summary.pending_checked,
            "accepted_checked": summary.accepted_checked,
            "updated": summary.pending_updated + summary.accepted_updated,
        })
    except Exception:
        logger.exception(
            "Failed to refresh invitations",
            extra=current_exception_log_fields(),
        )
        return json_error("Failed to refresh invitations", status=500)


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def account_invitations_resend_api(request: HttpRequest, pk: int) -> JsonResponse:
    """Resend one invitation; `result` is "accepted" when its email already has an account."""
    invitation = get_object_or_404(AccountInvitation, pk=pk)

    try:
        username = get_username(request)
        now = timezone.now()

        matches = find_account_invitation_matches(invitation.email)
        if matches:
            # Updates the instance too, so accepted_at below reflects the transition.
            persist_non_org_invitation_acceptance(
                invitation=invitation,
                matched_usernames=matches,
                actor_username=username,
                now=now,
            )
        if invitation.accepted_at:
            return JsonResponse({"ok": True, "result": "accepted"})
        if (blocker := invitation_resend_blocker(invitation)) is not None:
            return json_error(blocker, status=400)

        allowed = charge_counter(
            group="rate_limit",
            scope="account_invitation_resend",
            key_parts=[username, str(invitation.pk)],
            limit=settings.ACCOUNT_INVITATION_RESEND_LIMIT,
            window_seconds=settings.ACCOUNT_INVITATION_RESEND_WINDOW_SECONDS,
            username=username,
        )
        if not allowed:
            return json_error("Too many resend attempts. Try again shortly.", status=429)

        result = _send_account_invitation_email(
            invitation=invitation,
            actor_username=username,
            template_name=invitation.email_template_name,
            now=now,
        )
        if result != "queued":
            return json_error("Failed to resend invitation", status=500)

        return JsonResponse({"ok": True, "result": "queued"})

    except FREEIPA_AVAILABILITY_ERRORS:
        # The acceptance pre-check could not reach FreeIPA; nothing was sent.
        logger.warning("FreeIPA unavailable while resending invitation %s", pk, exc_info=True)
        return json_error(MSG_SERVICE_UNAVAILABLE, status=503)
    except Exception:
        logger.exception(
            f"Failed to resend invitation {pk}",
            extra=current_exception_log_fields(),
        )
        return json_error("Failed to resend invitation", status=500)


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def account_invitations_dismiss_api(request: HttpRequest, pk: int) -> JsonResponse:
    invitation = get_object_or_404(AccountInvitation, pk=pk)

    try:
        dismiss_account_invitations(
            invitations=[invitation],
            actor_username=get_username(request),
            now=timezone.now(),
        )
        return JsonResponse({"ok": True})
    except Exception:
        logger.exception(
            f"Failed to dismiss invitation {pk}",
            extra=current_exception_log_fields(),
        )
        return json_error("Failed to dismiss invitation", status=500)


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def account_invitations_bulk_api(request: HttpRequest) -> JsonResponse:
    """
    Perform bulk actions on invitations.

    JSON body:
        - bulk_action: "resend" or "dismiss"
        - bulk_scope: "pending" or "accepted"
        - selected: list of invitation IDs
    """
    try:
        payload = request_data(request)
        bulk_action = str(payload.get("bulk_action", "")).strip()
        bulk_scope = str(payload.get("bulk_scope", "")).strip()
        selected_ids = payload.get("selected", [])
        if not isinstance(selected_ids, list):
            return json_error("Invalid selected IDs format", status=400)

        if bulk_action not in ("resend", "dismiss"):
            return json_error("Invalid bulk_action", status=400)

        if bulk_scope not in ("pending", "accepted"):
            return json_error("Invalid bulk_scope", status=400)

        try:
            selected_ids = [int(id_) for id_ in selected_ids]
        except (ValueError, TypeError):
            return json_error("Invalid invitation IDs", status=400)
        if not selected_ids:
            return json_error("Select at least one invitation.", status=400)

        username = get_username(request)

        if bulk_action == "dismiss":
            queryset = AccountInvitation.objects.filter(
                pk__in=selected_ids,
                accepted_at__isnull=bulk_scope == "pending",
                dismissed_at__isnull=True,
            )
            dismissed = dismiss_account_invitations(
                invitations=queryset,
                actor_username=username,
                now=timezone.now(),
            )
            return JsonResponse({"ok": True, "dismissed": dismissed})

        if bulk_scope != "pending":
            return json_error("Resend only works on pending invitations", status=400)

        if not charge_counter(
            group="rate_limit",
            scope="account_invitation_bulk_resend",
            key_parts=[username],
            limit=settings.ACCOUNT_INVITATION_RESEND_LIMIT,
            window_seconds=settings.ACCOUNT_INVITATION_BULK_SEND_WINDOW_SECONDS,
            username=username,
        ):
            return json_error("Too many resend attempts. Try again shortly.", status=429)

        invitation_ids = list(
            AccountInvitation.objects.filter(
                pk__in=selected_ids,
                accepted_at__isnull=True,
                dismissed_at__isnull=True,
            ).values_list("pk", flat=True)
        )

        # Resending a full page of invitations queues hundreds of emails, so
        # the runner does it off the request and reports progress.
        try:
            run = mail_runs.start(
                kind=MailRunKind.invitation_resend,
                scope=username,
                actor=username,
                spec={},
                recipients=[{"invitation_id": invitation_id} for invitation_id in invitation_ids],
            )
        except MailRunActive:
            return json_error("Your previous resend is still in progress.", status=409)

        return JsonResponse({"ok": True, "mail_progress": asdict(mail_runs.progress_of(run))})

    except Exception:
        logger.exception(
            "Bulk invitation action failed",
            extra=current_exception_log_fields(),
        )
        return json_error("Bulk action failed", status=500)
