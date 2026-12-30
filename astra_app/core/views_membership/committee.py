import datetime
import logging
from collections.abc import Mapping, Sequence
from typing import Literal
from urllib.parse import urlencode

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core.api_pagination import paginate
from core.email_context import (
    freeform_message_email_context,
    membership_committee_email_context,
    organization_sponsor_email_context,
)
from core.forms_membership import MembershipRejectForm
from core.logging_extras import current_exception_log_fields
from core.membership import (
    embargoed_country_for_request,
    get_membership_review_badge_counts,
    latest_membership_request_for_target,
    latest_request_log,
    membership_request_queryset,
    visible_committee_membership_requests,
)
from core.membership_constants import MEMBERSHIP_LONG_TEXT_MAX_LENGTH
from core.membership_dues import parse_dues_usd, request_dues_payloads
from core.membership_notes import add_note, committee_wrote_email, contacted_note, round_notes
from core.membership_notifications import organization_notification_recipient
from core.membership_request_queue import (
    build_note_details,
    build_note_summary,
    build_on_hold_membership_request_queue,
    build_pending_membership_request_queue,
    resolve_requested_by,
    serialize_membership_request_row,
)
from core.membership_request_workflow import (
    _resolve_approval_template_name,
    approval_email_context,
    approval_invoice_membership,
    approve_membership_request,
    approve_on_hold_membership_request,
    ignore_membership_request,
    previous_expires_at_for_extension,
    put_membership_request_on_hold,
    reject_membership_request,
    reopen_ignored_membership_request,
)
from core.membership_targets import MembershipTargetIdentity
from core.models import MembershipLog, MembershipRequest, Note
from core.permissions import (
    ASTRA_ADD_MEMBERSHIP,
    ASTRA_ADD_SEND_MAIL,
    ASTRA_CHANGE_MEMBERSHIP,
    MEMBERSHIP_MANAGE_PERMISSIONS,
    MEMBERSHIP_PERMISSIONS,
    json_permission_required,
    json_permission_required_any,
    membership_review_permissions,
    page_permission_required_any,
)
from core.public_urls import build_public_absolute_url
from core.sponsorship_invoices import InvoiceTerm, invoice_email_parts
from core.text import normalize_str
from core.views_utils import (
    get_username,
    json_error,
    json_get_only,
    json_post_only,
    parse_page_request,
    request_data,
    url_template,
)

logger = logging.getLogger(__name__)

_MEMBERSHIP_REQUEST_ALLOWED_FILTERS: frozenset[str] = frozenset(
    {"all", "renewals", "sponsorships", "individuals", "mirrors"}
)


def _normalized_membership_bulk_action(raw_action: str, bulk_scope: str) -> str:
    if bulk_scope == "pending" and raw_action == "accept":
        return "approve"
    return raw_action


GROUP_SYNC_FAILED_WARNING = (
    "Request was approved, but FreeIPA could not be updated with the group access. "
    "The failure is noted on the request; the daily FreeIPA reconcile report will flag it."
)


def custom_email_recipient_for_request(membership_request: MembershipRequest) -> tuple[str, str] | None:
    """Return (Send Mail type, to) for a membership-request custom email.

    For org requests, prefer the representative when it resolves
    to a FreeIPA user with an email address; otherwise fall back to
    Organization.primary_contact_email().
    """

    if membership_request.is_user_target:
        return ("users", membership_request.requested_username)

    org = membership_request.requested_organization
    if org is None:
        return None

    recipient_email, representative = organization_notification_recipient(org)
    if not recipient_email:
        return None
    if representative is not None and recipient_email == representative.email:
        return ("users", representative.username)
    return ("manual", recipient_email)


def _too_long_error(label: str, text: str) -> JsonResponse | None:
    """The 400 for committee free text over the shared limit, which several actions email onward."""
    if len(text) > MEMBERSHIP_LONG_TEXT_MAX_LENGTH:
        return json_error(f"{label} must be at most {MEMBERSHIP_LONG_TEXT_MAX_LENGTH} characters.", status=400)
    return None


def _wants_custom_email(data: Mapping[str, object]) -> bool:
    return bool(normalize_str(data.get("custom_email")))


def _send_mail_handoff(
    recipient: tuple[str, str],
    *,
    template_name: str,
    context: dict[str, object],
    action_status: str = "",
    cc: Sequence[str] = (),
    attachment_tokens: Sequence[str] = (),
) -> dict[str, object]:
    """What the page needs to open Send Mail pre-filled; the keys mirror send_mail_url()'s arguments."""
    to_type, to = recipient
    return {
        "type": to_type,
        "to": to,
        "template": template_name,
        "context": context,
        "reply_to": settings.MEMBERSHIP_COMMITTEE_EMAIL,
        "cc": list(cc),
        "action_status": action_status,
        "attachments": list(attachment_tokens),
    }


def _application_url(membership_request: MembershipRequest) -> str:
    return build_public_absolute_url(reverse("membership-request-detail", args=[membership_request.pk]))


def _custom_email_response(
    payload: dict[str, object],
    *,
    membership_request: MembershipRequest,
    decision: str,
    actor_username: str,
    previous_expires_at: datetime.datetime | None = None,
) -> JsonResponse:
    """Answer with what Send Mail needs to write the email of a *decision* taken without its standard one.

    *decision* is the status the request went to. Everything else is read back from what the
    decision stored, so the email can as well be written later. *previous_expires_at* is the
    expiry an approval extended.
    """
    recipient = custom_email_recipient_for_request(membership_request)
    if recipient is None:
        # The action is done either way, so the committee only needs to know no email can follow.
        payload["warning"] = " ".join(
            filter(None, (str(payload.get("warning", "")), "No recipient is available for a custom email."))
        )
        payload["email_queued"] = False
        return JsonResponse(payload)

    membership_type = membership_request.membership_type
    extra_context: dict[str, str] = {}
    cc: list[str] = []
    attachment_tokens: list[str] = []
    if decision == MembershipRequest.Status.approved:
        template_name = _resolve_approval_template_name(
            membership_type=membership_type,
            is_organization_target=membership_request.is_organization_target,
            previous_expires_at=previous_expires_at,
        )
        extra_context = approval_email_context(membership_request)
        if membership_request.is_user_target:
            extra_context["group_cn"] = membership_type.group_cn
        # Like the standard approval email, a custom one carries the sponsor's invoice.
        invoice_membership = approval_invoice_membership(
            membership_request=membership_request, previous_expires_at=previous_expires_at
        )
        if invoice_membership is not None:
            # The recipient is only chosen in Send Mail, so the business contact is always copied.
            invoice_parts = invoice_email_parts(
                invoice_membership,
                InvoiceTerm.current,
                recipient="",
                cc=None,
                actor_username=actor_username,
            )
            extra_context.update(invoice_parts.context)
            cc = invoice_parts.cc or []
            if invoice_parts.attachment is not None:
                attachment_tokens.append(invoice_parts.attachment.to_token())
    else:
        rejected = decision == MembershipRequest.Status.rejected
        log = latest_request_log(
            membership_request, MembershipLog.Action.rejected if rejected else MembershipLog.Action.on_hold
        )
        message = "" if log is None else log.rejection_reason
        if rejected:
            template_name = settings.MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME
            extra_context = freeform_message_email_context(key="rejection_reason", value=message)
        else:
            template_name = settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME
            extra_context = {
                "rfi_message": message,
                "application_url": _application_url(membership_request),
                **freeform_message_email_context(key="rfi_message", value=message),
            }

    context: dict[str, object] = {
        "membership_type": membership_type.name,
        "membership_type_code": membership_type.code,
    }
    if membership_request.is_organization_target:
        org = membership_request.requested_organization
        context["organization_name"] = membership_request.organization_display_name
        if org is not None:
            context.update(organization_sponsor_email_context(organization=org))
    context.update(extra_context)
    context.setdefault("membership_request_id", str(membership_request.pk))
    context.update(membership_committee_email_context())

    payload["send_mail"] = _send_mail_handoff(
        recipient,
        template_name=template_name,
        context=context,
        action_status=decision,
        cc=cc,
        attachment_tokens=attachment_tokens,
    )
    return JsonResponse(payload)


# Per decided status: the action its note records, and the kind of the email that tells the target.
_DECISION_NOTES: dict[str, tuple[str, str]] = {
    MembershipRequest.Status.approved: ("request_approved", "approved"),
    MembershipRequest.Status.rejected: ("request_rejected", "rejected"),
    MembershipRequest.Status.on_hold: ("request_on_hold", "rfi"),
}


def _decision_round(membership_request: MembershipRequest) -> tuple[QuerySet[Note], str, str] | None:
    """The notes of the standing decision or question, with its action type and email kind."""
    words = _DECISION_NOTES.get(membership_request.status)
    if words is None:
        return None
    if membership_request.status == MembershipRequest.Status.on_hold:
        asked = latest_request_log(membership_request, MembershipLog.Action.on_hold)
        since = None if asked is None else asked.created_at
    else:
        since = membership_request.decided_at
    if since is None:
        return None
    action_type, email_kind = words
    return round_notes(membership_request, since=since), action_type, email_kind


def _untold_decision(membership_request: MembershipRequest) -> str | None:
    """The status of a decision whose email the committee chose to write and nobody has sent yet."""
    decision_round = _decision_round(membership_request)
    if decision_round is None:
        return None
    notes, action_type, email_kind = decision_round
    if not committee_wrote_email(notes, action_type=action_type) or contacted_note(notes, kind=email_kind):
        return None
    return membership_request.status


def _email_queued(membership_request: MembershipRequest) -> bool:
    """Whether the standard email of the decision just taken is on its way."""
    membership_request.refresh_from_db()
    decision_round = _decision_round(membership_request)
    return decision_round is not None and contacted_note(decision_round[0], kind=decision_round[2]) is not None


@require_safe
@page_permission_required_any({ASTRA_ADD_MEMBERSHIP})
def membership_requests(request: HttpRequest) -> HttpResponse:
    # Adding memberships implies reading and writing notes, so the queue's note widgets need no flags.
    return render(
        request,
        "core/membership_requests.html",
        {
            "clear_filter_url": reverse("membership-requests"),
            "membership_requests_bulk_url": reverse("api-membership-requests-bulk"),
            "membership_request_approve_template": url_template("api-membership-request-approve", pk="request_id"),
            "membership_request_approve_on_hold_template": url_template(
                "api-membership-request-approve-on-hold", pk="request_id"
            ),
            "membership_request_reject_template": url_template("api-membership-request-reject", pk="request_id"),
            "membership_request_rfi_template": url_template("api-membership-request-rfi", pk="request_id"),
            "membership_request_ignore_template": url_template("api-membership-request-ignore", pk="request_id"),
            # Where an action taken with custom_email hands off to write that email.
            "membership_requests_send_mail_url": reverse("send-mail"),
            "membership_request_note_add_template": url_template("api-membership-request-notes-add", pk="request_id"),
            "membership_request_note_summary_template": url_template(
                "api-membership-request-notes-summary", pk="request_id"
            ),
            "membership_request_note_detail_template": url_template("api-membership-request-notes", pk="request_id"),
            "membership_requests_can_send_mail": request.user.has_perm(ASTRA_ADD_SEND_MAIL),
            "membership_requests_can_set_dues": request.user.has_perm(ASTRA_CHANGE_MEMBERSHIP),
        },
    )


def _membership_action_target_label(membership_request: MembershipRequest) -> str:
    return (
        membership_request.requested_username
        if membership_request.is_user_target
        else (membership_request.organization_display_name or "organization")
    )


def _load_membership_request_for_action_api(
    pk: int,
    *,
    already_status: str,
    already_label: str,
) -> MembershipRequest | JsonResponse:
    membership_request = membership_request_queryset().filter(pk=pk).first()
    if membership_request is None:
        return json_error("Membership request not found.", status=404)

    if membership_request.status == already_status:
        return JsonResponse(
            {
                "ok": True,
                "message": f"Request for {_membership_action_target_label(membership_request)} is already {already_label}.",
            }
        )

    return membership_request


@json_get_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def membership_requests_pending_api(request: HttpRequest) -> JsonResponse:
    try:
        page, page_size = parse_page_request(request, additional_allowed_params={"queue_filter"})
    except ValueError as exc:
        return json_error(str(exc), status=400)
    selected_filter = normalize_str(request.GET.get("queue_filter")).lower() or "all"
    if selected_filter not in _MEMBERSHIP_REQUEST_ALLOWED_FILTERS:
        return json_error("Invalid query parameters.", status=400)

    snapshot = build_pending_membership_request_queue(
        selected_filter=selected_filter,
        visible_membership_requests=visible_committee_membership_requests,
        resolve_requested_by_func=resolve_requested_by,
        include_rows=True,
    )
    pending_rows = list(snapshot["pending_rows"])
    page_obj, pagination = paginate(pending_rows, page, page_size)
    return JsonResponse(
        {
            "data": [serialize_membership_request_row(row=row) for row in page_obj],
            "pagination": pagination,
            "pending_filter": {"selected": selected_filter, "options": snapshot["filter_options"]},
        }
    )


@json_get_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def membership_requests_on_hold_api(request: HttpRequest) -> JsonResponse:
    try:
        page, page_size = parse_page_request(request)
    except ValueError as exc:
        return json_error(str(exc), status=400)

    snapshot = build_on_hold_membership_request_queue(
        visible_membership_requests=visible_committee_membership_requests,
        resolve_requested_by_func=resolve_requested_by,
        include_rows=True,
    )
    on_hold_rows = list(snapshot["on_hold_rows"])
    page_obj, pagination = paginate(on_hold_rows, page, page_size)
    return JsonResponse(
        {"data": [serialize_membership_request_row(row=row) for row in page_obj], "pagination": pagination}
    )


def _membership_notes_target(data: Mapping[str, object]) -> MembershipTargetIdentity | JsonResponse:
    """The user or organization whose notes an aggregate notes API reads or writes."""
    target_type = normalize_str(data.get("target_type")).lower()
    target = normalize_str(data.get("target"))
    if not target_type or not target:
        return json_error("Missing target.", status=400)
    if target_type == "user":
        return MembershipTargetIdentity.for_user(target)
    if target_type == "org":
        try:
            return MembershipTargetIdentity.for_organization(organization_id=int(target))
        except ValueError:
            return json_error("Invalid target.", status=400)
    return json_error("Invalid target type.", status=400)


def membership_notes_bootstrap(request: HttpRequest, *, target_type: Literal["user", "org"], target: str) -> dict[str, object]:
    """What a user's or organization's notes card needs: its API URLs and whether the viewer may write."""
    target_params = urlencode({"target_type": target_type, "target": target})
    return {
        "summary_url": f"{reverse('api-membership-notes-aggregate-summary')}?{target_params}",
        "detail_url": f"{reverse('api-membership-notes-aggregate')}?{target_params}",
        "add_url": reverse("api-membership-notes-aggregate-add"),
        "can_write": membership_review_permissions(request.user)["membership_can_write"],
    }


def _membership_notes_queryset(request: HttpRequest, pk: int | None) -> QuerySet[Note] | JsonResponse:
    """Notes of request *pk*, or of all the requests of the ?target_type=&target= user or organization."""
    notes = Note.objects.order_by("timestamp", "pk")
    if pk is not None:
        if not MembershipRequest.objects.filter(pk=pk).exists():
            return json_error("Membership request not found.", status=404)
        return notes.filter(membership_request_id=pk)

    target = _membership_notes_target(request.GET)
    if isinstance(target, JsonResponse):
        return target
    return notes.filter(membership_request__in=MembershipRequest.objects.filter(**target.for_membership_request_filter()))


@json_get_only
@json_permission_required_any(MEMBERSHIP_PERMISSIONS)
def membership_notes_summary_api(request: HttpRequest, pk: int | None = None) -> JsonResponse:
    """Note count and votes of request *pk*, or of a user's or organization's requests."""
    notes = _membership_notes_queryset(request, pk)
    if isinstance(notes, JsonResponse):
        return notes
    return JsonResponse(
        build_note_summary(
            notes=list(notes.only("pk", "timestamp", "username", "action")),
            current_username=get_username(request, allow_user_fallback=False),
        )
    )


@json_get_only
@json_permission_required_any(MEMBERSHIP_PERMISSIONS)
def membership_notes_api(request: HttpRequest, pk: int | None = None) -> JsonResponse:
    """The notes timeline of request *pk*, or of a user's or organization's requests."""
    notes = _membership_notes_queryset(request, pk)
    if isinstance(notes, JsonResponse):
        return notes
    return JsonResponse(
        build_note_details(
            notes=list(notes),
            current_username=get_username(request, allow_user_fallback=False),
            membership_request_id=pk,
        )
    )


_NOTE_VOTES: dict[str, str] = {"vote_approve": "approve", "vote_disapprove": "disapprove"}


@json_post_only
@json_permission_required_any(MEMBERSHIP_MANAGE_PERMISSIONS)
def membership_notes_add_api(request: HttpRequest, pk: int | None = None) -> JsonResponse:
    """Add a note to request *pk*, or to the latest request of the POSTed user or organization.

    Votes belong to one request, so the user and organization timelines take messages only.
    """
    data = request_data(request)
    if pk is not None:
        membership_request = membership_request_queryset().filter(pk=pk).first()
        if membership_request is None:
            return json_error("Membership request not found.", status=404)
    else:
        target = _membership_notes_target(data)
        if isinstance(target, JsonResponse):
            return target
        # Prefer the request still under review; otherwise the latest one.
        membership_request = latest_membership_request_for_target(
            target=target,
            statuses=MembershipRequest.OPEN_STATUSES,
        ) or latest_membership_request_for_target(target=target)
        if membership_request is None:
            return json_error("No matching membership request.", status=404)

    note_action = normalize_str(data.get("note_action")).lower()
    message = str(data.get("message") or "")
    if too_long := _too_long_error("Note", message):
        return too_long
    vote =_NOTE_VOTES.get(note_action) if pk is not None else None
    if vote is None and note_action not in {"", "message"}:
        return json_error("Invalid note action.", status=400)
    if vote is None and not message.strip():
        return json_error("Note text is required.", status=400)

    actor_username = get_username(request)
    try:
        add_note(
            membership_request=membership_request,
            username=actor_username,
            content=message,
            action={"type": "vote", "value": vote} if vote is not None else None,
        )
    except Exception:
        logger.exception(
            "Failed to add membership note request_pk=%s actor=%s",
            membership_request.pk,
            actor_username,
            extra=current_exception_log_fields(),
        )
        return json_error("Failed to add note.", status=500)
    return JsonResponse({"ok": True})


def membership_request_detail_committee_payload(
    *,
    request: HttpRequest,
    membership_request: MembershipRequest,
) -> dict[str, object]:
    """What the committee sees on a request's detail page beyond the request itself."""
    req = membership_request

    # The Contact button's Send Mail handoff.
    contact: dict[str, object] | None = None
    if request.user.has_perm(ASTRA_ADD_SEND_MAIL):
        recipient = custom_email_recipient_for_request(req)
        if recipient is not None:
            contact = _send_mail_handoff(recipient, template_name="", context={"membership_request_id": str(req.pk)})

    embargoed_match = embargoed_country_for_request(req)
    compliance_warning = (
        None
        if embargoed_match is None
        else {"country_code": embargoed_match.code, "country_label": embargoed_match.label}
    )

    # Viewing requests doesn't include deciding them.
    can_decide = request.user.has_perm(ASTRA_ADD_MEMBERSHIP)
    return {
        "reopen": {
            "show": req.status == MembershipRequest.Status.ignored and can_decide,
        },
        "untold_decision": _untold_decision(req),
        # The menu's numbers, which an action on this page changes.
        "review_counts": get_membership_review_badge_counts() if can_decide else None,
        "compliance_warning": compliance_warning,
        "contact": contact,
        "dues": request_dues_payloads([req]).get(req.pk),
        "actions": {
            "can_send_mail": request.user.has_perm(ASTRA_ADD_SEND_MAIL),
            "show_on_hold_approve": req.status == MembershipRequest.Status.on_hold,
            "can_set_dues": request.user.has_perm(ASTRA_CHANGE_MEMBERSHIP),
        }
        if can_decide
        else None,
    }


MEMBERSHIP_REQUEST_BULK_ALLOWED_STATUSES: dict[str, set[str]] = {
    "pending": {MembershipRequest.Status.pending},
    "on_hold": {MembershipRequest.Status.on_hold},
}

MEMBERSHIP_REQUEST_BULK_ALLOWED_ACTIONS: dict[str, set[str]] = {
    "pending": {"approve", "reject", "ignore"},
    "on_hold": {"approve", "reject", "ignore"},
}


def _approval_dues_input(request: HttpRequest, data: Mapping[str, object]) -> tuple[int | None, str]:
    """Committee-set dues for an approval: (dues_usd or None for no decision, reason)."""
    dues_usd = parse_dues_usd(data.get("dues_usd"))
    # Dues are part of the membership terms, so they need the same permission as editing expiry.
    if dues_usd is not None and not request.user.has_perm(ASTRA_CHANGE_MEMBERSHIP):
        raise ValidationError("You do not have permission to set sponsorship dues.")
    return dues_usd, str(data.get("dues_reason") or "")


def _split_discounted_renewals(reqs: list[MembershipRequest]) -> tuple[list[MembershipRequest], list[int]]:
    """Bulk approval skips discounted renewals: the in-kind agreement needs individual confirmation."""
    discounted = {pk for pk, dues in request_dues_payloads(reqs).items() if dues["current_usd"] is not None}
    return [req for req in reqs if req.pk not in discounted], [req.pk for req in reqs if req.pk in discounted]


def _split_embargoed(reqs: list[MembershipRequest]) -> tuple[list[MembershipRequest], list[int], list[int]]:
    """Bulk approval asks nobody, so it skips embargoed requests and those whose country can't be read."""
    clear: list[MembershipRequest] = []
    embargoed: list[int] = []
    unknown: list[int] = []
    for req in reqs:
        try:
            match = embargoed_country_for_request(req)
        except Exception:
            logger.exception("Embargo check failed request_id=%s", req.pk, extra=current_exception_log_fields())
            unknown.append(req.pk)
            continue
        if match is None:
            clear.append(req)
        else:
            embargoed.append(req.pk)
    return clear, embargoed, unknown


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def membership_request_approve_api(request: HttpRequest, pk: int) -> JsonResponse:
    req_or_error = _load_membership_request_for_action_api(
        pk,
        already_status=MembershipRequest.Status.approved,
        already_label="approved",
    )
    if isinstance(req_or_error, JsonResponse):
        return req_or_error

    req = req_or_error
    data = request_data(request)
    custom_email = _wants_custom_email(data)
    membership_type = req.membership_type
    # Read before approving, which extends the membership this compares against.
    previous_expires_at = previous_expires_at_for_extension(membership_request=req, membership_type=membership_type)
    group_sync_failures: list[bool] = []
    try:
        dues_usd, dues_reason = _approval_dues_input(request, data)
        approve_membership_request(
            membership_request=req,
            actor_username=get_username(request),
            send_approved_email=not custom_email,
            on_group_sync_failed=lambda: group_sync_failures.append(True),
            dues_usd=dues_usd,
            dues_reason=dues_reason,
            embargo_confirmed=bool(normalize_str(data.get("embargo_confirmed"))),
            custom_email=custom_email,
        )
    except ValidationError as exc:
        return json_error(exc.messages[0], status=400)
    except Exception:
        logger.exception(
            "Failed to approve membership request pk=%s",
            req.pk,
            extra=current_exception_log_fields(),
        )
        return json_error("Failed to approve the request.", status=500)

    payload: dict[str, object] = {"ok": True, "message": f"Approved request for {_membership_action_target_label(req)}."}
    if group_sync_failures:
        payload["warning"] = GROUP_SYNC_FAILED_WARNING
    if not custom_email:
        payload["email_queued"] = _email_queued(req)
        return JsonResponse(payload)

    return _custom_email_response(
        payload,
        membership_request=req,
        decision=MembershipRequest.Status.approved,
        actor_username=get_username(request),
        previous_expires_at=previous_expires_at,
    )


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def membership_request_approve_on_hold_api(request: HttpRequest, pk: int) -> JsonResponse:
    req = _load_membership_request_for_action_api(
        pk,
        already_status=MembershipRequest.Status.approved,
        already_label="approved",
    )
    if isinstance(req, JsonResponse):
        return req

    justification = normalize_str(request_data(request).get("justification"))
    if not justification:
        return json_error("Override justification is required.", status=400)
    if too_long := _too_long_error("Override justification", justification):
        return too_long

    group_sync_failures: list[bool] = []
    try:
        approve_on_hold_membership_request(
            request_id=req.pk,
            actor_username=get_username(request),
            justification=justification,
            on_group_sync_failed=lambda: group_sync_failures.append(True),
            embargo_confirmed=bool(normalize_str(request_data(request).get("embargo_confirmed"))),
        )
    except ValidationError as exc:
        return json_error(exc.messages[0], status=400)
    except Exception:
        logger.exception(
            "Failed to approve on-hold membership request pk=%s",
            req.pk,
            extra=current_exception_log_fields(),
        )
        return json_error("Failed to approve the on-hold request.", status=500)

    payload: dict[str, object] = {
        "ok": True,
        "message": f"Approved on-hold request for {_membership_action_target_label(req)}.",
        "email_queued": _email_queued(req),
    }
    if group_sync_failures:
        payload["warning"] = GROUP_SYNC_FAILED_WARNING
    return JsonResponse(payload)


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def membership_request_reject_api(request: HttpRequest, pk: int) -> JsonResponse:
    req_or_error = _load_membership_request_for_action_api(
        pk,
        already_status=MembershipRequest.Status.rejected,
        already_label="rejected",
    )
    if isinstance(req_or_error, JsonResponse):
        return req_or_error

    req = req_or_error
    data = request_data(request)
    custom_email = _wants_custom_email(data)
    form = MembershipRejectForm(data)
    if not form.is_valid():
        return json_error("Invalid rejection reason.", status=400)

    reason = form.cleaned_data["reason"]
    try:
        _log, email_error = reject_membership_request(
            membership_request=req,
            actor_username=get_username(request),
            rejection_reason=reason,
            send_rejected_email=not custom_email,
            custom_email=custom_email,
        )
    except ValidationError as exc:
        return json_error(exc.messages[0], status=400)

    payload: dict[str, object] = {
        "ok": True,
        "message": f"Rejected request for {_membership_action_target_label(req)}.",
    }
    if custom_email:
        return _custom_email_response(
            payload,
            membership_request=req,
            decision=MembershipRequest.Status.rejected,
            actor_username=get_username(request),
        )
    payload["email_queued"] = _email_queued(req)
    if email_error is not None:
        payload["warning"] = "Request was rejected, but the email could not be sent."
    return JsonResponse(payload)


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def membership_request_rfi_api(request: HttpRequest, pk: int) -> JsonResponse:
    req_or_error = _load_membership_request_for_action_api(
        pk,
        already_status=MembershipRequest.Status.on_hold,
        already_label="on hold",
    )
    if isinstance(req_or_error, JsonResponse):
        return req_or_error

    req = req_or_error
    data = request_data(request)
    custom_email = _wants_custom_email(data)
    rfi_message = normalize_str(data.get("rfi_message"))
    if too_long := _too_long_error("Message", rfi_message):
        return too_long
    try:
        _log, email_error = put_membership_request_on_hold(
            membership_request=req,
            actor_username=get_username(request),
            rfi_message=rfi_message,
            send_rfi_email=not custom_email,
            application_url=_application_url(req),
        )
    except ValidationError as exc:
        return json_error(exc.messages[0], status=400)

    payload: dict[str, object] = {
        "ok": True,
        "message": f"Sent Request for Information for {_membership_action_target_label(req)}.",
    }
    if custom_email:
        return _custom_email_response(
            payload,
            membership_request=req,
            decision=MembershipRequest.Status.on_hold,
            actor_username=get_username(request),
        )
    payload["email_queued"] = _email_queued(req)
    if email_error is not None:
        payload["warning"] = "Request was put on hold, but the email could not be sent."
    return JsonResponse(payload)


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def membership_request_ignore_api(request: HttpRequest, pk: int) -> JsonResponse:
    req_or_error = _load_membership_request_for_action_api(
        pk,
        already_status=MembershipRequest.Status.ignored,
        already_label="ignored",
    )
    if isinstance(req_or_error, JsonResponse):
        return req_or_error

    req = req_or_error
    try:
        ignore_membership_request(membership_request=req, actor_username=get_username(request))
    except ValidationError as exc:
        return json_error(exc.messages[0], status=400)

    return JsonResponse({"ok": True, "message": f"Ignored request for {_membership_action_target_label(req)}."})


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def membership_request_write_email_api(request: HttpRequest, pk: int) -> JsonResponse:
    """The Send Mail handoff of a decision taken with a custom email that nobody has sent yet.

    A POST because a sponsor's approval email may have its invoice generated for it.
    """
    req = membership_request_queryset().filter(pk=pk).first()
    if req is None:
        return json_error("Membership request not found.", status=404)
    if _untold_decision(req) is None:
        return json_error("There is no email left to write for this request.", status=400)

    approved_note = (
        req.notes.filter(action__type="request_approved", timestamp__gte=req.decided_at).last()
        if req.status == MembershipRequest.Status.approved
        else None
    )
    previous_expires_at = None if approved_note is None else approved_note.action.get("previous_expires_at")
    return _custom_email_response(
        {"ok": True},
        membership_request=req,
        decision=req.status,
        actor_username=get_username(request),
        previous_expires_at=(
            None if previous_expires_at is None else datetime.datetime.fromisoformat(previous_expires_at)
        ),
    )


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def membership_request_reopen_api(request: HttpRequest, pk: int) -> JsonResponse:
    req = membership_request_queryset().filter(pk=pk).first()
    if req is None:
        return json_error("Membership request not found.", status=404)

    try:
        reopen_ignored_membership_request(membership_request=req, actor_username=get_username(request))
    except ValidationError as exc:
        return json_error(exc.messages[0], status=400)
    except IntegrityError:
        return json_error(
            "Cannot reopen: another open request for this target already exists.",
            status=400,
        )
    except Exception:
        logger.exception(
            "Failed to reopen membership request pk=%s",
            req.pk,
            extra=current_exception_log_fields(),
        )
        return json_error("Failed to reopen the request.", status=500)

    return JsonResponse({"ok": True, "message": f"Reopened request for {_membership_action_target_label(req)}."})


@json_post_only
@json_permission_required(ASTRA_ADD_MEMBERSHIP)
def membership_requests_bulk_api(request: HttpRequest) -> JsonResponse:
    data = request_data(request)

    bulk_scope = normalize_str(data.get("bulk_scope")).lower() or "pending"

    if bulk_scope not in MEMBERSHIP_REQUEST_BULK_ALLOWED_STATUSES:
        bulk_scope = "pending"

    allowed_statuses = MEMBERSHIP_REQUEST_BULK_ALLOWED_STATUSES[bulk_scope]
    allowed_actions = MEMBERSHIP_REQUEST_BULK_ALLOWED_ACTIONS[bulk_scope]

    raw_action = normalize_str(data.get("bulk_action"))
    action = _normalized_membership_bulk_action(raw_action, bulk_scope)

    selected_raw = data.get("selected")
    selected_ids: list[int] = []
    # The UI posts a JSON list; anything else counts as no selection.
    for value in selected_raw if isinstance(selected_raw, list) else []:
        try:
            selected_ids.append(int(value))
        except (TypeError, ValueError):
            continue

    if not selected_ids:
        return json_error("Select one or more requests first.", status=400)

    if action not in allowed_actions:
        if bulk_scope == "on_hold":
            return json_error("Choose a valid bulk action for on-hold requests.", status=400)
        return json_error("Choose a valid bulk action.", status=400)

    justification = ""
    if bulk_scope == "on_hold" and action == "approve":
        justification = normalize_str(data.get("justification"))
        if not justification:
            return json_error("Override justification is required.", status=400)
        if too_long := _too_long_error("Override justification", justification):
            return too_long

    actor_username = get_username(request)
    reqs_all = list(membership_request_queryset().filter(pk__in=selected_ids).order_by("pk"))
    if not reqs_all:
        return json_error("No matching requests were found.", status=404)

    target_status = {
        "approve": MembershipRequest.Status.approved,
        "reject": MembershipRequest.Status.rejected,
        "ignore": MembershipRequest.Status.ignored,
    }[action]
    already_in_target = [req for req in reqs_all if req.status == target_status]

    reqs = [req for req in reqs_all if req.status in allowed_statuses]
    # Requests already in the target status are answered like any other bulk run (nothing done,
    # `already_in_target` set), so the pages need only one answer shape.
    if not reqs and not already_in_target:
        if bulk_scope == "on_hold":
            return json_error("No matching on-hold requests were found.", status=400)
        return json_error("No matching pending requests were found.", status=400)

    skipped_discounted: list[int] = []
    skipped_embargoed: list[int] = []
    skipped_country_unknown: list[int] = []
    if action == "approve":
        reqs, skipped_discounted = _split_discounted_renewals(reqs)
        reqs, skipped_embargoed, skipped_country_unknown = _split_embargoed(reqs)

    done = 0
    failures = 0
    group_sync_failures = 0

    def count_group_sync_failure() -> None:
        nonlocal group_sync_failures
        group_sync_failures += 1

    for req in reqs:
        try:
            if action == "approve" and bulk_scope == "on_hold":
                approve_on_hold_membership_request(
                    request_id=req.pk,
                    actor_username=actor_username,
                    justification=justification,
                    on_group_sync_failed=count_group_sync_failure,
                )
            elif action == "approve":
                approve_membership_request(membership_request=req, actor_username=actor_username, send_approved_email=True)
            elif action == "reject":
                _log, email_error = reject_membership_request(
                    membership_request=req,
                    actor_username=actor_username,
                    rejection_reason="",
                    send_rejected_email=True,
                )
                # Rejected all the same, so it also counts as done.
                failures += email_error is not None
            else:
                ignore_membership_request(membership_request=req, actor_username=actor_username)
        except Exception:
            logger.exception(
                "Bulk %s failed for membership request pk=%s",
                action,
                req.pk,
                extra=current_exception_log_fields(),
            )
            failures += 1
            continue
        done += 1

    return JsonResponse(
        {
            "ok": True,
            "approved": done if action == "approve" else 0,
            "rejected": done if action == "reject" else 0,
            "ignored": done if action == "ignore" else 0,
            "failures": failures,
            "group_sync_failures": group_sync_failures,
            "already_in_target": len(already_in_target),
            "skipped_discounted": skipped_discounted,
            "skipped_embargoed": skipped_embargoed,
            "skipped_country_unknown": skipped_country_unknown,
        }
    )


__all__ = [
    "membership_request_approve_api",
    "membership_request_approve_on_hold_api",
    "membership_request_ignore_api",
    "membership_request_reject_api",
    "membership_request_reopen_api",
    "membership_request_rfi_api",
    "membership_requests_bulk_api",
    "membership_requests",
]
