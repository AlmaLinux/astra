from django.db.models import Q
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

from core.api_pagination import paginate
from core.freeipa_directory import (
    normalize_user_search_query,
    snapshot_freeipa_users,
    user_matches_search_query,
)
from core.membership_dues import payable_dues_usd
from core.membership_response_display import membership_request_response_items
from core.models import MembershipLog, MembershipTerminationFeedback
from core.permissions import (
    MEMBERSHIP_PERMISSIONS,
    json_permission_required_any,
    page_permission_required_any,
)
from core.text import normalize_str
from core.views_utils import (
    json_error,
    json_get_only,
    parse_page_request,
)


def _parse_membership_audit_log_request(
    request: HttpRequest,
) -> tuple[str, int, str, str, int | None]:
    page, page_size = parse_page_request(request, additional_allowed_params={"q", "username", "organization"})

    q = normalize_str(request.GET.get("q"))
    username = normalize_str(request.GET.get("username"))
    raw_org = normalize_str(request.GET.get("organization"))
    organization_id = int(raw_org) if raw_org.isdigit() else None
    if raw_org and organization_id is None:
        raise ValueError("Invalid query parameters.")

    return page, page_size, q, username, organization_id


def _usernames_matching_name(q: str) -> tuple[set[str], bool]:
    """The usernames whose name matches `q`, and whether names could be searched at all.

    One listing answers for the whole log. The names are redacted as the viewer sees them, so a
    search can't reveal a private user's name.
    """
    users = snapshot_freeipa_users()
    query = normalize_user_search_query(q)
    matches = {
        user.username.lower()
        for user in users
        if user_matches_search_query(normalized_query=query, username=user.username, full_name=user.full_name)
    }
    # A working directory always lists someone, the viewer at least.
    return matches, bool(users)


def _membership_audit_log_queryset(
    *,
    q: str,
    name_matches: set[str],
    username: str,
    organization_id: int | None,
):
    logs = MembershipLog.objects.select_related(
        "membership_type",
        "membership_request",
        "membership_request__membership_type",
        "target_organization",
        "termination_feedback",
    ).all()

    if username:
        logs = logs.filter(target_username=username)
    if organization_id is not None:
        logs = logs.for_organization(organization_id)
    if q:
        logs = logs.filter(
            Q(target_username__icontains=q)
            | Q(target_organization__name__icontains=q)
            | Q(deleted_organization_name__icontains=q)
            | Q(actor_username__icontains=q)
            | Q(membership_type__name__icontains=q)
            | Q(membership_type__code__icontains=q)
            | Q(action__icontains=q)
            | Q(invoice_number__icontains=q)
            | Q(old_representative__icontains=q)
            | Q(new_representative__icontains=q)
            | Q(target_username__in=name_matches)
            | Q(actor_username__in=name_matches)
            | Q(old_representative__in=name_matches)
            | Q(new_representative__in=name_matches)
        )
    return logs.order_by("-created_at")


_AUDIT_LOG_ACTIONS_WITH_RESPONSES = frozenset({MembershipLog.Action.requested, MembershipLog.Action.resubmitted})
_AUDIT_LOG_ACTIONS_WITH_EXPIRY = frozenset({MembershipLog.Action.approved, MembershipLog.Action.expiry_changed})
# rejection_reason also holds the RFI message of an on_hold.
_AUDIT_LOG_ACTIONS_WITH_REASON = frozenset({MembershipLog.Action.rejected, MembershipLog.Action.on_hold})


def _serialize_membership_audit_log_row(log: MembershipLog) -> dict[str, object]:
    if log.target_username:
        target = {"kind": "user", "id": None, "name": log.target_username, "deleted": False}
    elif log.target_organization is not None:
        target = {
            "kind": "organization",
            "id": log.target_organization.pk,
            "name": log.target_organization.name,
            "deleted": False,
        }
    else:
        target = {"kind": "organization", "id": None, "name": log.deleted_organization_name, "deleted": True}

    request_payload: dict[str, object] | None = None
    if log.membership_request_id is not None and log.membership_request is not None:
        request_payload = {
            "request_id": log.membership_request_id,
            # Later actions only link to the request; its answers belong to the request's own actions.
            "responses": (
                membership_request_response_items(log.membership_request)
                if log.action in _AUDIT_LOG_ACTIONS_WITH_RESPONSES
                else []
            ),
        }

    dues: dict[str, int] | None = None
    if log.action == MembershipLog.Action.dues_changed:
        dues = {
            "old_usd": payable_dues_usd(log.membership_type, log.previous_dues_usd),
            "new_usd": payable_dues_usd(log.membership_type, log.dues_usd),
            "default_usd": log.membership_type.annual_dues_usd,
        }

    termination_reason_category: str | None = None
    if log.action == MembershipLog.Action.terminated:
        try:
            termination_reason_category = log.termination_feedback.reason_category
        except MembershipTerminationFeedback.DoesNotExist:
            # Only members leaving on their own say why; committee terminations don't.
            pass

    # The term end matters where a term is set; elsewhere expires_at is unchanged or the action time.
    term_expires_at = log.expires_at if log.action in _AUDIT_LOG_ACTIONS_WITH_EXPIRY else None

    invoice: dict[str, str | int | bool | None] | None = None
    if log.invoice_number:
        invoice = {
            "number": log.invoice_number,
            "organization_id": log.target_organization_id,
            # The PDF lives under the organization's token, so it's unreachable once the org is deleted.
            "available": log.target_organization_id is not None,
        }

    row: dict[str, object] = {
        "log_id": log.pk,
        "actor_username": log.actor_username,
        "target": target,
        "membership_name": log.membership_type.name,
        "action": log.action,
        "request": request_payload,
        "invoice": invoice,
        "representative": (
            {"old": log.old_representative, "new": log.new_representative}
            if log.action == MembershipLog.Action.representative_changed
            # Rows from before old/new were recorded can't say who changed.
            and (log.old_representative or log.new_representative)
            else None
        ),
        "reason": (log.rejection_reason or None) if log.action in _AUDIT_LOG_ACTIONS_WITH_REASON else None,
        "previous_expires_at": (
            log.previous_expires_at.isoformat()
            if log.action == MembershipLog.Action.expiry_changed and log.previous_expires_at is not None
            else None
        ),
        "dues": dues,
        "termination_reason_category": termination_reason_category,
    }
    row["created_at"] = log.created_at.isoformat()
    row["expires_at"] = term_expires_at.isoformat() if term_expires_at is not None else None
    return row


@require_safe
@page_permission_required_any(MEMBERSHIP_PERMISSIONS)
def membership_audit_log(request: HttpRequest) -> HttpResponse:
    q = normalize_str(request.GET.get("q"))
    username = normalize_str(request.GET.get("username"))
    raw_org = normalize_str(request.GET.get("organization"))
    organization_id = int(raw_org) if raw_org.isdigit() else None

    filter_label = ""
    if username:
        filter_label = username
    elif organization_id is not None:
        filter_label = f"org:{organization_id}"

    return render(
        request,
        "core/membership_audit_log_vue.html",
        {
            "initial_q": q,
            "initial_username": username,
            "initial_organization": str(organization_id) if organization_id is not None else "",
            "filter_label": filter_label,
        },
    )


@json_get_only
@json_permission_required_any(MEMBERSHIP_PERMISSIONS)
def membership_audit_log_detail_api(request: HttpRequest) -> JsonResponse:
    try:
        page, page_size, q, username, organization_id = _parse_membership_audit_log_request(request)
    except ValueError as exc:
        return json_error(str(exc), status=400)

    name_matches, names_searched = _usernames_matching_name(q) if q else (set(), True)
    logs = _membership_audit_log_queryset(
        q=q,
        name_matches=name_matches,
        username=username,
        organization_id=organization_id,
    )
    page_obj, pagination = paginate(logs, page, page_size)
    return JsonResponse(
        {
            "data": [_serialize_membership_audit_log_row(log) for log in page_obj],
            "pagination": pagination,
            "names_searched": names_searched,
        }
    )
