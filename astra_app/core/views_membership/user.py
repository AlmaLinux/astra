import json
import logging
from dataclasses import dataclass
from typing import Literal

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET, require_safe

from core.form_payloads import form_errors_response, form_field_payload, form_payload
from core.forms_membership import (
    MembershipRequestForm,
    MembershipRequestUpdateResponsesForm,
)
from core.freeipa.user import FreeIPAUser
from core.membership_request_workflow import (
    record_membership_request_created,
    rescind_membership_request,
    resubmit_membership_request,
)
from core.membership_requests_datatables import resolve_requested_by
from core.membership_response_display import membership_request_response_items
from core.membership_response_normalization import normalize_membership_request_responses
from core.models import (
    Membership,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    MembershipTypeCategory,
    Organization,
)
from core.permissions import ASTRA_ADD_MEMBERSHIP, has_any_membership_permission, membership_review_permissions
from core.rate_limit import allow_request
from core.text import normalize_str
from core.user_helpers import try_get_user
from core.views_membership.committee import membership_request_detail_committee_payload
from core.views_utils import (
    BlockedAction,
    block_action_without_coc,
    block_action_without_country_code,
    get_username,
    json_error,
    json_get_only,
    json_post_only,
)

logger = logging.getLogger(__name__)


type MembershipRequestViewerMode = Literal["committee", "self_service"]


@dataclass(slots=True)
class MembershipRequestCreateAccessContext:
    username: str
    organization: Organization | None
    is_org_request: bool
    target_username: str | None


def _membership_request_cancel_url(*, username: str, organization: Organization | None) -> str:
    if organization is not None:
        return reverse("organization-detail", kwargs={"organization_id": organization.pk})
    return reverse("user-profile", kwargs={"username": username})


def _serialize_membership_request_form_option_groups(
    *,
    bound_field: forms.BoundField,
) -> list[dict[str, object]]:
    # Set by MembershipRequestForm on its membership type field.
    category_map_raw = bound_field.field.widget.attrs.get("data-category-map")
    category_map: dict[str, str] = json.loads(category_map_raw) if category_map_raw else {}

    groups: list[dict[str, object]] = []
    current_value = "" if bound_field.value() is None else str(bound_field.value())
    for choice in bound_field.field.choices:
        group_label = choice[0]
        group_choices = choice[1]
        if isinstance(group_choices, (list, tuple)) and group_choices and isinstance(group_choices[0], (list, tuple)):
            options = [
                {
                    "value": str(option_value),
                    "label": str(option_label),
                    "selected": str(option_value) == current_value,
                    "disabled": False,
                    "category": category_map.get(str(option_value), ""),
                }
                for option_value, option_label in group_choices
            ]
            groups.append({"label": str(group_label) or None, "options": options})
            continue

        option_value = str(group_label)
        option_label = str(group_choices)
        groups.append(
            {
                "label": None,
                "options": [
                    {
                        "value": option_value,
                        "label": option_label,
                        "selected": option_value == current_value,
                        "disabled": False,
                        "category": category_map.get(option_value, ""),
                    }
                ],
            }
        )

    return groups


def _labelled_form_field_payload(bound_field: forms.BoundField) -> dict[str, object]:
    """Membership forms render their questions' own labels and help text."""
    payload = form_field_payload(bound_field)
    # str() resolves lazily translated labels and help text.
    payload["label"] = str(bound_field.label)
    payload["help_text"] = str(bound_field.help_text)
    if payload.pop("options", None) is not None:
        # The tier select groups its options by category.
        payload["option_groups"] = _serialize_membership_request_form_option_groups(bound_field=bound_field)
    return payload


def _load_membership_request_create_access_context(
    request: HttpRequest,
    *,
    organization_id: int | None = None,
) -> MembershipRequestCreateAccessContext | BlockedAction:
    """Who may request here, or why they can't yet; raises Http404 for an organization they can't request for."""
    username = get_username(request)

    organization = None
    can_request_for_organization = request.user.has_perm(ASTRA_ADD_MEMBERSHIP)
    if organization_id is not None:
        organization = get_object_or_404(Organization, pk=organization_id)
        if username != organization.representative and not can_request_for_organization:
            raise Http404("Not found")

    is_org_request = organization is not None

    fu = FreeIPAUser.get(username)
    if fu is None:
        return BlockedAction(
            reason="Unable to load your FreeIPA profile.",
            fix_url=reverse("user-profile", kwargs={"username": username}),
        )

    representative_user: FreeIPAUser | None = fu
    if is_org_request:
        representative_username = organization.representative if organization is not None else ""
        representative_user = FreeIPAUser.get(representative_username) if representative_username else None

    action_label = "request or renew memberships"
    if is_org_request:
        action_label = "request or renew organization memberships"

    blocked = block_action_without_coc(
        request,
        username=username,
        action_label=action_label,
    )
    if blocked is not None:
        return blocked

    representative_user_data = representative_user._user_data if representative_user is not None else None
    requester_user_data = fu._user_data
    user_data_for_country_check = requester_user_data
    if is_org_request:
        is_requester_representative = organization is not None and username == organization.representative
        user_data_for_country_check = representative_user_data if is_requester_representative else requester_user_data

    blocked = block_action_without_country_code(
        request,
        user_data=user_data_for_country_check,
        action_label=action_label,
    )
    if blocked is not None:
        return blocked

    return MembershipRequestCreateAccessContext(
        username=username,
        organization=organization,
        is_org_request=is_org_request,
        target_username=None if is_org_request else username,
    )


def _build_membership_request_get_form_payload(
    request: HttpRequest,
    *,
    access_context: MembershipRequestCreateAccessContext,
) -> dict[str, object]:
    prefill_membership_type = normalize_str(request.GET.get("membership_type"))
    organization = access_context.organization
    if access_context.is_org_request and not prefill_membership_type:
        prefill_membership_type = (
            Membership.objects.filter(target_organization=organization)
            .select_related("membership_type", "membership_type__category")
            .order_by(
                "membership_type__category__sort_order",
                "membership_type__sort_order",
                "membership_type__code",
            )
            .values_list("membership_type_id", flat=True)
            .first()
            or ""
        )

    initial = {"membership_type": prefill_membership_type}
    initial.update(
        _renewal_prefill_responses(
            membership_type_code=prefill_membership_type,
            username=access_context.target_username,
            organization=organization,
        )
    )

    form = MembershipRequestForm(
        username=access_context.target_username,
        organization=organization,
        initial=initial,
    )

    no_types_available = not form.fields["membership_type"].queryset.exists()

    prefill_type_unavailable_name: str | None = None
    if prefill_membership_type and not access_context.is_org_request and not no_types_available:
        if not form.fields["membership_type"].queryset.filter(pk=prefill_membership_type).exists():
            blocked_type = (
                MembershipType.objects.filter(
                    pk=prefill_membership_type,
                    enabled=True,
                    category__is_individual=True,
                )
                .select_related("category")
                .first()
            )
            if blocked_type is not None:
                prefill_type_unavailable_name = blocked_type.name

    return {
        "organization": None if organization is None else {"id": organization.pk, "name": organization.name},
        "no_types_available": no_types_available,
        "prefill_type_unavailable_name": prefill_type_unavailable_name,
        "form": form_payload(form, _labelled_form_field_payload),
    }


def _renewal_prefill_responses(
    *,
    membership_type_code: str,
    username: str | None,
    organization: Organization | None,
) -> dict[str, str]:
    """Return initial form values from the latest request for this renewal target/type."""
    if not membership_type_code:
        return {}

    requests = MembershipRequest.objects.filter(membership_type_id=membership_type_code)
    if organization is not None:
        requests = requests.filter(requested_organization=organization)
    else:
        if not username:
            return {}
        requests = requests.filter(requested_username=username)

    latest = requests.only("responses").order_by("-requested_at", "-pk").first()
    if latest is None:
        return {}

    spec_by_name = MembershipRequestForm._question_spec_by_name()
    initial: dict[str, str] = {}
    normalized_responses = normalize_membership_request_responses(responses=latest.responses)
    for question_name, answer in normalized_responses.entries:
        spec = spec_by_name.get(question_name)
        if spec is None:
            continue
        initial[spec.field_name] = answer

    return initial


@require_GET
def membership_request(request: HttpRequest, organization_id: int | None = None) -> HttpResponse:
    access_context = _load_membership_request_create_access_context(request, organization_id=organization_id)
    if isinstance(access_context, BlockedAction):
        return access_context.page_response(request)

    organization = access_context.organization
    if organization is not None:
        api_url = reverse("api-organization-membership-request-form-detail", args=[organization.pk])
        submit_url = reverse("api-organization-membership-request-submit", args=[organization.pk])
    else:
        api_url = reverse("api-membership-request-form-detail")
        submit_url = reverse("api-membership-request-submit")
    if query_string := request.GET.urlencode():
        api_url = f"{api_url}?{query_string}"

    return render(
        request,
        "core/membership_request.html",
        {
            "membership_request_form_title": "Request Membership",
            "membership_request_form_api_url": api_url,
            "membership_request_form_cancel_url": _membership_request_cancel_url(
                username=access_context.username,
                organization=organization,
            ),
            "membership_request_form_submit_url": submit_url,
            "membership_request_form_privacy_policy_url": reverse("privacy-policy"),
        },
    )


def _existing_open_request(
    *, category: MembershipTypeCategory, requested_username: str, organization: Organization | None
) -> MembershipRequest | None:
    """The target's open request in *category*, the one-open-request-per-category rule."""
    return (
        MembershipRequest.objects.open()
        .filter(
            membership_type__category=category,
            requested_username=requested_username,
            requested_organization=organization,
        )
        .order_by("-requested_at", "-pk")
        .first()
    )


def _submit_rate_limited(username: str) -> bool:
    """Count a submit or rescind against the user's shared budget; True once it is spent."""
    return not allow_request(
        scope="membership_request.submit",
        key_parts=[username],
        limit=settings.MEMBERSHIP_REQUEST_SUBMIT_RATE_LIMIT_LIMIT,
        window_seconds=settings.MEMBERSHIP_REQUEST_SUBMIT_RATE_LIMIT_WINDOW_SECONDS,
    )


_RATE_LIMITED_MESSAGE = "Too many membership request changes. Please wait a while and try again."


def _already_pending_response(existing_request: MembershipRequest) -> JsonResponse:
    return JsonResponse(
        {
            "ok": False,
            "error": "A membership request is already pending for that category.",
            "existing_request_id": existing_request.pk,
        },
        status=409,
    )


@json_post_only
def membership_request_submit_api(request: HttpRequest, organization_id: int | None = None) -> JsonResponse:
    access_context = _load_membership_request_create_access_context(request, organization_id=organization_id)
    if isinstance(access_context, BlockedAction):
        return json_error(access_context.reason, status=403)

    organization = access_context.organization
    is_org_request = access_context.is_org_request
    requested_username = "" if is_org_request else access_context.username

    # One open request per category: a second one is refused whatever else the submission
    # gets wrong, so the requester is pointed at the request that already exists.
    posted_type = (
        MembershipType.objects.select_related("category")
        .filter(pk=normalize_str(request.POST.get("membership_type")))
        .first()
    )
    if posted_type is not None:
        existing_request = _existing_open_request(
            category=posted_type.category, requested_username=requested_username, organization=organization
        )
        if existing_request is not None:
            return _already_pending_response(existing_request)

    form = MembershipRequestForm(request.POST, username=access_context.target_username, organization=organization)
    if not form.is_valid():
        return form_errors_response(form)
    membership_type: MembershipType = form.cleaned_data["membership_type"]
    category = membership_type.category
    if not membership_type.enabled or not (category.is_organization if is_org_request else category.is_individual):
        form.add_error("membership_type", "That membership type is not available.")
        return form_errors_response(form)
    if not membership_type.group_cn:
        form.add_error("membership_type", "That membership type is not currently linked to a group.")
        return form_errors_response(form)

    # Counted only for submissions that would create a request, not for refused or invalid ones.
    if _submit_rate_limited(access_context.username):
        return json_error(_RATE_LIMITED_MESSAGE, status=429)

    with transaction.atomic():
        # The check above ran unlocked and the unique constraints are per type, not per category,
        # so concurrent submits are serialised per target and category and the check repeated.
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                [f"membership_request:{requested_username}:{organization.pk if organization else ''}:{category.pk}"],
            )
        existing_request = _existing_open_request(
            category=category, requested_username=requested_username, organization=organization
        )
        if existing_request is not None:
            return _already_pending_response(existing_request)

        membership_request = MembershipRequest.objects.create(
            requested_username=requested_username,
            requested_organization=organization,
            membership_type=membership_type,
            status=MembershipRequest.Status.pending,
            responses=form.responses(),
        )
        email_error = record_membership_request_created(
            membership_request=membership_request,
            actor_username=access_context.username,
            send_submitted_email=True,
        )

    payload: dict[str, object] = {"ok": True, "id": membership_request.pk}
    if email_error is not None:
        payload["warning"] = "Your request was submitted, but the confirmation email could not be sent."
    return JsonResponse(payload)


@cache_control(private=True, no_cache=True)
@json_get_only
def membership_request_form_detail_api(
    request: HttpRequest,
    organization_id: int | None = None,
) -> JsonResponse:
    access_context = _load_membership_request_create_access_context(request, organization_id=organization_id)
    if isinstance(access_context, BlockedAction):
        return json_error(access_context.reason, status=403)

    return JsonResponse(_build_membership_request_get_form_payload(request, access_context=access_context))


def _user_can_access_membership_request(*, username: str, membership_request: MembershipRequest) -> bool:
    # get_username() already lowercases.
    if not username:
        return False

    if membership_request.requested_username:
        return membership_request.requested_username == username

    org = membership_request.requested_organization
    return org is not None and org.representative == username


@dataclass(slots=True)
class MembershipRequestDetailAccess:
    membership_request: MembershipRequest
    username: str
    viewer_mode: MembershipRequestViewerMode
    # A requester on the committee gets the self-service controls too.
    can_view_as_self: bool


def _membership_request_detail_access(request: HttpRequest, *, pk: int) -> MembershipRequestDetailAccess:
    """How the viewer may see the request; others get Http404 so its existence isn't leaked."""
    username = get_username(request)
    membership_request = get_object_or_404(
        MembershipRequest.objects.select_related("membership_type", "requested_organization"),
        pk=pk,
    )
    # Any membership permission is an effective view grant, as on the queue that links here.
    can_view_as_committee = has_any_membership_permission(request.user)
    can_view_as_self = _user_can_access_membership_request(username=username, membership_request=membership_request)
    if not can_view_as_committee and not can_view_as_self:
        raise Http404("Not found")

    return MembershipRequestDetailAccess(
        membership_request=membership_request,
        username=username,
        viewer_mode="committee" if can_view_as_committee else "self_service",
        can_view_as_self=can_view_as_self,
    )


def _serialize_update_form(*, form: MembershipRequestUpdateResponsesForm) -> dict[str, object]:
    return form_payload(form, _labelled_form_field_payload)


def _membership_request_detail_back_link_url(access: MembershipRequestDetailAccess) -> str:
    if access.viewer_mode == "committee":
        return reverse("membership-requests")
    organization = access.membership_request.requested_organization
    if organization is not None:
        return reverse("organization-detail", kwargs={"organization_id": organization.pk})
    return reverse("user-profile", kwargs={"username": access.username})


def _serialize_membership_request_target(
    *,
    membership_request: MembershipRequest,
    requested_by_username: str,
) -> dict[str, object]:
    show = bool(
        membership_request.is_organization_target
        or not requested_by_username
        or membership_request.target_identifier != requested_by_username
    )
    if not show:
        return {
            "show": False,
            "kind": "user",
            "name": "",
            "full_name": "",
            "username": "",
            "organization_id": None,
            "deleted": False,
        }

    if membership_request.is_organization_target:
        organization = membership_request.requested_organization
        return {
            "show": True,
            "kind": "organization",
            "name": membership_request.organization_display_name,
            "full_name": "",
            "username": "",
            "organization_id": organization.pk if organization is not None else None,
            "deleted": organization is None,
        }

    target_user = FreeIPAUser.get(membership_request.requested_username, respect_privacy=False)
    return {
        "show": True,
        "kind": "user",
        "name": "",
        "full_name": target_user.full_name if target_user is not None else "",
        "username": membership_request.requested_username,
        "organization_id": None,
        "deleted": target_user is None,
    }


def _committee_detail_bootstrap(*, request: HttpRequest, membership_request: MembershipRequest) -> dict[str, object]:
    return {
        "reopen_url": reverse("api-membership-request-reopen", args=[membership_request.pk]),
        "note_summary_url": reverse("api-membership-request-notes-summary", args=[membership_request.pk]),
        "note_detail_url": reverse("api-membership-request-notes", args=[membership_request.pk]),
        "note_add_url": reverse("api-membership-request-notes-add", args=[membership_request.pk]),
        "notes_can_write": membership_review_permissions(request.user)["membership_can_write"],
        "approve_url": reverse("api-membership-request-approve", args=[membership_request.pk]),
        "approve_on_hold_url": reverse("api-membership-request-approve-on-hold", args=[membership_request.pk]),
        "reject_url": reverse("api-membership-request-reject", args=[membership_request.pk]),
        "rfi_url": reverse("api-membership-request-rfi", args=[membership_request.pk]),
        "ignore_url": reverse("api-membership-request-ignore", args=[membership_request.pk]),
        # Where an action taken with custom_email hands off to write that email.
        "send_mail_url": reverse("send-mail"),
    }


def _self_service_detail_payload(
    *,
    membership_request: MembershipRequest,
    username: str,
) -> dict[str, object]:
    freeipa_user = try_get_user(username)
    user_email =freeipa_user.email if freeipa_user is not None else ""
    can_resubmit = membership_request.status == MembershipRequest.Status.on_hold
    update_form: dict[str, object] | None = None
    if can_resubmit:
        update_form = _serialize_update_form(form=MembershipRequestUpdateResponsesForm(membership_request=membership_request))

    return {
        "can_resubmit": can_resubmit,
        "can_rescind": membership_request.status in MembershipRequest.OPEN_STATUSES,
        "committee_email": settings.MEMBERSHIP_COMMITTEE_EMAIL,
        "user_email": user_email,
        "form": update_form,
    }


def _self_service_detail_bootstrap(*, membership_request: MembershipRequest) -> dict[str, object]:
    return {
        "rescind_url": reverse("api-membership-request-rescind", args=[membership_request.pk]),
        "resubmit_url": reverse("api-membership-request-resubmit", args=[membership_request.pk]),
    }


def _membership_request_detail_payload(request: HttpRequest, access: MembershipRequestDetailAccess) -> dict[str, object]:
    membership_request = access.membership_request
    request_payload: dict[str, object] = {
        "id": membership_request.pk,
        "status": membership_request.status,
        "requested_at": membership_request.requested_at.isoformat() if membership_request.requested_at else None,
        "on_hold_at": membership_request.on_hold_at.isoformat() if membership_request.on_hold_at else None,
        "membership_type": {
            "code": membership_request.membership_type.code,
            "name": membership_request.membership_type.name,
            "category": membership_request.membership_type.category_id,
        },
        "responses": membership_request_response_items(membership_request),
    }
    payload: dict[str, object] = {
        "viewer": {
            "mode": access.viewer_mode,
        },
        "request": request_payload,
    }

    if access.viewer_mode == "committee":
        requested_log = (
            membership_request.logs.filter(action=MembershipLog.Action.requested)
            .only("actor_username", "created_at")
            .order_by("created_at", "pk")
            .first()
        )
        requested_by_username = requested_log.actor_username if requested_log is not None else ""
        requested_by_full_name, requested_by_deleted = resolve_requested_by(requested_by_username)
        request_payload["decided_at"] = membership_request.decided_at.isoformat() if membership_request.decided_at else None
        request_payload["decided_by_username"] = membership_request.decided_by_username
        request_payload["requested_by"] = {
            "show": bool(requested_by_username),
            "username": requested_by_username,
            "full_name": requested_by_full_name,
            "deleted": requested_by_deleted,
        }
        payload["committee"] = membership_request_detail_committee_payload(
            request=request,
            membership_request=membership_request,
        )
    else:
        # Self-service viewers aren't told who filed the request; the target shows unless it's themselves.
        requested_by_username = access.username
        request_payload["requested_by"] = {"show": False, "username": "", "full_name": "", "deleted": False}
    request_payload["requested_for"] = _serialize_membership_request_target(
        membership_request=membership_request,
        requested_by_username=requested_by_username,
    )

    if access.can_view_as_self:
        payload["self_service"] = _self_service_detail_payload(
            membership_request=membership_request,
            username=access.username,
        )
    return payload


@require_GET
def membership_request_detail(request: HttpRequest, pk: int) -> HttpResponse:
    """Canonical membership request detail view.

    Serves both committee and self-service viewers at /membership/request/<pk>/.
    Unauthorized viewers receive 404 to avoid request-existence leakage.
    """

    access = _membership_request_detail_access(request, pk=pk)
    membership_request = access.membership_request
    context: dict[str, object] = {
        "membership_request": membership_request,
        "viewer_mode": access.viewer_mode,
        "membership_request_detail_api_url": reverse("api-membership-request-detail", args=[membership_request.pk]),
        "back_link_url": _membership_request_detail_back_link_url(access),
    }
    if access.viewer_mode == "committee":
        context.update(_committee_detail_bootstrap(request=request, membership_request=membership_request))
    if access.can_view_as_self:
        context.update(_self_service_detail_bootstrap(membership_request=membership_request))
    return render(request, "core/membership_request_detail.html", context)


@cache_control(private=True, no_cache=True)
@json_get_only
def membership_request_detail_api(request: HttpRequest, pk: int) -> JsonResponse:
    access = _membership_request_detail_access(request, pk=pk)
    return JsonResponse(_membership_request_detail_payload(request, access))


@require_safe
def membership_request_detail_legacy_redirect(request: HttpRequest, pk: int) -> HttpResponse:
    _membership_request_detail_access(request, pk=pk)
    return redirect("membership-request-detail", pk=pk)


def _load_own_membership_request(request: HttpRequest, pk: int) -> tuple[str, MembershipRequest] | JsonResponse:
    """The requester's (username, request) for a self-service action, or the API's refusal."""
    username = get_username(request)
    req = MembershipRequest.objects.select_related("membership_type", "requested_organization").filter(pk=pk).first()
    # Requests the viewer can't access are reported as missing so their existence isn't leaked.
    if req is None or not _user_can_access_membership_request(username=username, membership_request=req):
        return json_error("Membership request not found.", status=404)
    return username, req


@json_post_only
def membership_request_rescind_api(request: HttpRequest, pk: int) -> JsonResponse:
    loaded = _load_own_membership_request(request, pk)
    if isinstance(loaded, JsonResponse):
        return loaded
    username, req = loaded
    if _submit_rate_limited(username):
        return json_error(_RATE_LIMITED_MESSAGE, status=429)

    try:
        rescind_membership_request(membership_request=req, actor_username=username)
    except ValidationError as exc:
        return json_error(exc.messages[0], status=400)

    return JsonResponse({"ok": True})


@json_post_only
def membership_request_resubmit_api(request: HttpRequest, pk: int) -> JsonResponse:
    """Update an on-hold request's answers and send it back for review."""
    loaded = _load_own_membership_request(request, pk)
    if isinstance(loaded, JsonResponse):
        return loaded
    username, req = loaded

    form = MembershipRequestUpdateResponsesForm(request.POST, membership_request=req)
    if form.is_valid():
        try:
            resubmit_membership_request(
                membership_request=req,
                actor_username=username,
                updated_responses=form.responses(),
            )
        except ValidationError as exc:
            form.add_error(None, exc.messages[0])
        else:
            return JsonResponse({"ok": True})
    return form_errors_response(form)


__all__ = [
    "membership_request",
    "membership_request_detail",
    "membership_request_detail_api",
    "membership_request_detail_legacy_redirect",
    "membership_request_rescind_api",
    "membership_request_resubmit_api",
    "membership_request_submit_api",
]
