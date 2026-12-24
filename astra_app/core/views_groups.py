import logging
from collections.abc import Callable
from typing import cast

import requests
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core.agreements import missing_required_agreements_for_user_in_group, required_agreements_for_group
from core.api_pagination import paginate
from core.auth_throttle import freeipa_cost_budget_error
from core.form_payloads import form_errors_response
from core.forms_groups import GroupEditForm
from core.freeipa.agreement import FreeIPAFASAgreement
from core.freeipa.circuit_breaker import freeipa_breaker
from core.freeipa.exceptions import FreeIPAOperationFailed
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import DegradedFreeIPAUser, FreeIPAUser
from core.freeipa.utils import normalize_freeipa_name
from core.freeipa_directory import search_freeipa_groups, search_freeipa_users
from core.logging_extras import exception_log_fields
from core.permissions import ASTRA_ADD_ELECTION, has_any_membership_permission
from core.protected_resources import membership_type_blocked_group_cns
from core.text import normalize_str
from core.user_helpers import user_list_items_for_usernames
from core.views_utils import (
    MSG_SERVICE_UNAVAILABLE,
    RequestThrottled,
    agreement_settings_url,
    chat_link_bootstrap_context,
    get_username,
    json_error,
    json_get_only,
    json_methods_only,
    json_post_only,
    request_data,
    url_template,
)

logger = logging.getLogger(__name__)


def _viewer_is_group_sponsor(request: HttpRequest, group: FreeIPAGroup) -> bool:
    """Team Leads sponsor the group directly or through a sponsor group they belong to."""
    if get_username(request) in group.sponsors:
        return True
    if not isinstance(request.user, FreeIPAUser):
        return False
    user_groups_lower = {group_name.lower() for group_name in request.user.groups_list}
    return any(group_name.lower() in user_groups_lower for group_name in group.sponsor_groups)


def viewer_may_see_unsigned_agreements(request: HttpRequest, group: FreeIPAGroup) -> bool:
    """Who has not signed an agreement is only for those who manage the group or review memberships."""
    return _viewer_is_group_sponsor(request, group) or has_any_membership_permission(request.user)


def _can_use_group_management_search(request: HttpRequest) -> bool:
    if request.user.has_perm(ASTRA_ADD_ELECTION):
        return True
    return any(group.fas_group and _viewer_is_group_sponsor(request, group) for group in FreeIPAGroup.all())


def _freeipa_operation_response(
    operation: Callable[[], object],
    *,
    failure: str,
    success: dict[str, object],
) -> JsonResponse:
    """Run a FreeIPA write and map its outcome onto the API's JSON error contract.

    FreeIPA's own refusal reason is shown to the user; anything unexpected is logged and reported generically.
    """
    try:
        operation()
    except FreeIPAOperationFailed as exc:
        return json_error(str(exc), status=400)
    except requests.exceptions.ConnectionError:
        return json_error(MSG_SERVICE_UNAVAILABLE, status=503)
    except Exception as exc:
        logger.exception("Group operation failed: %s", failure, extra=exception_log_fields(exc))
        return json_error(f"Failed to {failure} due to an internal error.", status=500)
    return JsonResponse({"ok": True, **success})


@json_get_only
def group_member_groups_search_api(request: HttpRequest) -> HttpResponse:
    if not _can_use_group_management_search(request):
        return json_error("Permission denied.", status=403)

    groups = search_freeipa_groups(normalize_str(request.GET.get("q")))[:20]
    return JsonResponse({"groups": [{"cn": group.cn, "description": group.description} for group in groups]})


@json_get_only
def group_member_users_search_api(request: HttpRequest) -> HttpResponse:
    if not _can_use_group_management_search(request):
        return json_error("Permission denied.", status=403)

    q = normalize_str(request.GET.get("q"))
    if not q:
        return JsonResponse({"users": []})

    users = search_freeipa_users(query=q, limit=20)
    return JsonResponse(
        {
            "users": [
                {"username": user.username, "full_name": user.full_name}
                for user in users
                if user.username
            ]
        }
    )


def _is_fas_group(cn: str) -> bool:
    group_obj = FreeIPAGroup.get(normalize_freeipa_name(cn))
    return bool(group_obj and group_obj.fas_group)


def _group_membership_context(request: HttpRequest, group: FreeIPAGroup) -> dict[str, object]:
    username = get_username(request)
    sponsors = set(group.sponsors)
    members = set(group.members)
    return {
        "username": username,
        "sponsors": sponsors,
        "sponsor_groups": set(group.sponsor_groups),
        "members": members,
        # Only FAS groups are listed or promotable as nested teams.
        "member_groups": {group_name for group_name in group.member_groups if _is_fas_group(group_name)},
        "is_sponsor": _viewer_is_group_sponsor(request, group),
        "is_member": username in members,
        "sponsors_list": sorted(sponsors, key=str.lower),
        "sponsor_groups_list": sorted(
            (group_name for group_name in group.sponsor_groups if _is_fas_group(group_name)),
            key=str.lower,
        ),
    }


def _group_edit_payload(group: FreeIPAGroup) -> dict[str, object]:
    return {
        "cn": group.cn,
        "description": group.description or "",
        "fas_url": group.fas_url or "",
        "fas_mailing_list": group.fas_mailing_list or "",
        "fas_discussion_url": group.fas_discussion_url or "",
        "fas_irc_channels": list(group.fas_irc_channels or []),
    }


def _serialize_group_leader_items(leader_entries: list[dict[str, str]]) -> list[dict[str, object]]:
    user_items = {
        item["username"]: item
        for item in user_list_items_for_usernames(
            [entry["username"] for entry in leader_entries if entry["kind"] == "user"]
        )
    }
    return [
        {"kind": "group", "cn": entry["cn"]}
        if entry["kind"] == "group"
        else {"kind": "user", **user_items[entry["username"]]}
        for entry in leader_entries
    ]


def _group_or_404(request: HttpRequest, name: str) -> FreeIPAGroup:
    cn = normalize_freeipa_name(name)
    if not cn:
        raise Http404("Group not found")

    # Any name in the URL is a FreeIPA lookup, so real lookups (not cached hits or misses) are charged.
    if not FreeIPAGroup.is_cached(cn):
        cost_error = freeipa_cost_budget_error(
            request,
            endpoint="group",
            message="Too many requests. Please try again later.",
            username=get_username(request),
        )
        if cost_error is not None:
            raise RequestThrottled(cost_error[1])

    group = FreeIPAGroup.get(cn)
    if not group or not group.fas_group:
        raise Http404("Group not found")

    return group


def _group_info_payload(request: HttpRequest, group: FreeIPAGroup) -> dict[str, object]:
    username = get_username(request)
    users_by_agreement: dict[str, set[str]] = {}
    for agreement_cn in required_agreements_for_group(group.cn):
        agreement = FreeIPAFASAgreement.get(agreement_cn)
        users_by_agreement[agreement_cn] = set(agreement.users) if agreement else set()

    is_sponsor = _viewer_is_group_sponsor(request, group)
    unsigned_usernames = (
        sorted(
            (
                member_username
                for member_username in set(group.members) | set(group.sponsors)
                if any(member_username not in users for users in users_by_agreement.values())
            ),
            key=str.lower,
        )
        if viewer_may_see_unsigned_agreements(request, group)
        else []
    )
    return {
        **_group_edit_payload(group),
        "member_count": group.member_count_recursive(fas_only=True),
        "is_member": username in group.members,
        "is_sponsor": is_sponsor,
        "required_agreements": [
            {"cn": agreement_cn, "signed": username in users} for agreement_cn, users in users_by_agreement.items()
        ],
        "unsigned_usernames": unsigned_usernames,
    }


@require_safe
def groups(request: HttpRequest) -> HttpResponse:
    return render(request, "core/groups.html")


@require_safe
def group_detail(request: HttpRequest, name: str) -> HttpResponse:
    group = _group_or_404(request, name)

    return render(
        request,
        "core/group_detail.html",
        {
            "group": group,
            "group_edit_url_template": url_template("group-edit", name="group_name"),
            "user_search_api_url": reverse("api-group-member-users-search"),
            "group_search_api_url": reverse("api-group-member-groups-search"),
            "agreement_detail_url_template": agreement_settings_url("__agreement_cn__"),
            "agreements_list_url": agreement_settings_url(None),
            **chat_link_bootstrap_context(),
        },
    )


@require_safe
def group_edit(request: HttpRequest, name: str) -> HttpResponse:
    group = _group_or_404(request, name)
    if not _viewer_is_group_sponsor(request, group):
        raise PermissionDenied("Only sponsors can edit group info.")

    return render(
        request,
        "core/group_edit.html",
        {
            "group": group,
            **chat_link_bootstrap_context(),
        },
    )


@json_get_only
def groups_api(request: HttpRequest) -> JsonResponse:
    q = normalize_str(request.GET.get("q"))
    page_obj, pagination = paginate(search_freeipa_groups(q), normalize_str(request.GET.get("page")) or None, 30)
    return JsonResponse(
        {
            "q": q,
            "items": [
                {
                    "cn": group.cn,
                    "description": group.description,
                    "member_count": group.member_count_recursive(),
                }
                for group in page_obj.object_list
            ],
            "pagination": pagination,
        }
    )


@json_get_only
def group_detail_info_api(request: HttpRequest, name: str) -> JsonResponse:
    return JsonResponse({"group": _group_info_payload(request, _group_or_404(request, name))})


@json_get_only
def group_detail_leaders_api(request: HttpRequest, name: str) -> JsonResponse:
    group = _group_or_404(request, name)
    membership_ctx = _group_membership_context(request, group)

    leader_entries = [
        {"kind": "group", "cn": sponsor_group}
        for sponsor_group in membership_ctx["sponsor_groups_list"]
    ] + [
        {"kind": "user", "username": sponsor_username}
        for sponsor_username in membership_ctx["sponsors_list"]
    ]

    leaders_page, leaders_pagination = paginate(leader_entries, request.GET.get("page"), 30)

    return JsonResponse(
        {
            "leaders": {
                "items": _serialize_group_leader_items(leaders_page.object_list),
                "pagination": leaders_pagination,
            }
        }
    )


@json_get_only
def group_detail_members_api(request: HttpRequest, name: str) -> JsonResponse:
    group = _group_or_404(request, name)
    membership_ctx = _group_membership_context(request, group)
    members_q = normalize_str(request.GET.get("q"))

    members_all = sorted(membership_ctx["members"], key=lambda value: value.lower())
    members_filtered = [
        username
        for username in members_all
        if (not members_q) or (members_q.lower() in username.lower())
    ]
    members_page, members_pagination = paginate(members_filtered, request.GET.get("page"), 30)
    sponsor_usernames = set(membership_ctx["sponsors_list"])
    member_group_items = [
        {"cn": group_name}
        for group_name in sorted(cast(set[str], membership_ctx["member_groups"]), key=lambda value: value.lower())
    ]

    return JsonResponse(
        {
            "members": {
                "q": members_q,
                "items": [
                    {**item, "is_leader": item["username"] in sponsor_usernames}
                    for item in user_list_items_for_usernames(members_page.object_list)
                ],
                "pagination": members_pagination,
            },
            "member_groups": {
                "items": member_group_items,
            },
        }
    )


@json_post_only
def group_action_api(request: HttpRequest, name: str) -> JsonResponse:
    group = _group_or_404(request, name)

    if isinstance(request.user, DegradedFreeIPAUser) or freeipa_breaker.is_open():
        return json_error(MSG_SERVICE_UNAVAILABLE, status=503)

    payload = request_data(request)
    action = normalize_str(payload.get("action")).lower()
    target = normalize_freeipa_name(payload.get("username"))
    target_group = normalize_freeipa_name(payload.get("group_name"))

    membership_ctx = _group_membership_context(request, group)
    username = membership_ctx["username"]
    is_sponsor = bool(membership_ctx["is_sponsor"])
    is_member = bool(membership_ctx["is_member"])
    sponsors = membership_ctx["sponsors"]
    members = membership_ctx["members"]
    sponsor_groups = membership_ctx["sponsor_groups"]
    member_groups = membership_ctx["member_groups"]

    if action == "leave":
        if not is_member:
            return json_error("You are not a member of this group.", status=400)
        return _freeipa_operation_response(
            lambda: cast(FreeIPAUser, request.user).remove_from_group(group.cn),
            failure="leave group",
            success={"message": "You have left the group."},
        )

    if action == "stop_sponsoring":
        if not is_sponsor:
            return json_error("You are not a Team Lead of this group.", status=403)
        return _freeipa_operation_response(
            lambda: group.remove_sponsor(username),
            failure="update sponsor status",
            success={"message": "You are no longer a Team Lead of this group."},
        )

    user_actions = {"add_member", "remove_member", "promote_member", "demote_sponsor"}
    group_actions = {"add_member_group", "remove_member_group", "promote_member_group", "demote_sponsor_group"}
    if action not in user_actions | group_actions:
        return json_error("Invalid action.", status=400)
    if not is_sponsor:
        return json_error("Only Team Leads can manage group members.", status=403)
    if action in user_actions and not target:
        return json_error("Please provide a username.", status=400)
    if action in group_actions and not target_group:
        return json_error("Please provide a group name.", status=400)
    # Nesting runs as the service account, so the UI's rule that only FAS groups are shown is
    # enforced here; adding a group checks it itself, with its own error.
    if action in group_actions - {"add_member_group"}:
        nested = FreeIPAGroup.get(target_group)
        if nested is None or not nested.fas_group:
            return json_error(f"{target_group} is not a FAS group.", status=403)

    match action:
        case "add_member":
            if target == username:
                return json_error("You can't add yourself to a group.", status=400)
            missing = missing_required_agreements_for_user_in_group(target, *group.lineage)
            if missing:
                return json_error(
                    "User must sign required agreement(s) before joining: " + ", ".join(missing),
                    status=400,
                )
            return _freeipa_operation_response(
                lambda: group.add_member(target),
                failure="add member",
                success={"message": f"Added {target} to the group."},
            )
        case "remove_member":
            return _freeipa_operation_response(
                lambda: group.remove_member(target),
                failure="remove member",
                success={"message": f"Removed {target} from the group."},
            )
        case "promote_member":
            if target in sponsors:
                return json_error(f"{target} is already a Team Lead of this group.", status=400)
            if target not in members:
                return json_error("User must be a member before being promoted to Team Lead.", status=400)
            return _freeipa_operation_response(
                lambda: group.add_sponsor(target),
                failure="update sponsor status",
                success={"message": f"Promoted {target} to Team Lead."},
            )
        case "demote_sponsor":
            if target == username:
                return json_error("Use the Team membership box to stop being a Team Lead.", status=400)
            if target not in sponsors:
                return json_error("User is not a Team Lead of this group.", status=400)
            return _freeipa_operation_response(
                lambda: group.remove_sponsor(target),
                failure="update sponsor status",
                success={"message": f"Removed {target} as a Team Lead."},
            )
        case "add_member_group":
            # Nesting runs as the service account, so apply the add_member rules to the whole subtree here.
            child = FreeIPAGroup.get(target_group)
            if child is None or not child.fas_group:
                return json_error(f"{target_group} is not a FAS group.", status=400)
            if target_group == normalize_freeipa_name(group.cn):
                return json_error("You can't add a group to itself.", status=400)
            if username in child.member_usernames_recursive():
                return json_error("You can't add yourself to a group.", status=400)
            # Members of a nested group inherit the parent's permission grants, so a Team Lead of the
            # child could otherwise hand out privileges they were never given.
            if not request.user.is_superuser and not membership_type_blocked_group_cns().isdisjoint(
                normalize_freeipa_name(cn) for cn in group.lineage
            ):
                return json_error("Only admins can add groups to a group that confers permissions.", status=403)
            # FreeIPA does not enforce agreements for indirect members, so nesting would bypass them.
            if required_agreements_for_group(*group.lineage):
                return json_error("Groups that require an agreement can't contain other groups.", status=400)
            return _freeipa_operation_response(
                lambda: group.add_member_group(target_group),
                failure="add member group",
                success={"message": f"Added {target_group} to the group."},
            )
        case "remove_member_group":
            return _freeipa_operation_response(
                lambda: group.remove_member_group(target_group),
                failure="remove member group",
                success={"message": f"Removed {target_group} from the group."},
            )
        case "promote_member_group":
            if target_group in sponsor_groups:
                return json_error(f"{target_group} is already a Team Lead of this group.", status=400)
            if target_group not in member_groups:
                return json_error("Group must be a member before being promoted to Team Lead.", status=400)
            return _freeipa_operation_response(
                lambda: group.add_sponsor_group(target_group),
                failure="update sponsor status",
                success={"message": f"Promoted {target_group} to Team Lead."},
            )
        case _:  # demote_sponsor_group
            if target_group not in sponsor_groups:
                return json_error("Group is not a Team Lead of this group.", status=400)
            return _freeipa_operation_response(
                lambda: group.remove_sponsor_group(target_group),
                failure="update sponsor status",
                success={"message": f"Removed {target_group} as a Team Lead."},
            )


@json_methods_only("GET", "PUT")
def group_edit_api(request: HttpRequest, name: str) -> JsonResponse:
    group = _group_or_404(request, name)
    if not _viewer_is_group_sponsor(request, group):
        return json_error("Only sponsors can edit group info.", status=403)

    if request.method == "GET":
        return JsonResponse({"group": _group_edit_payload(group)})

    payload = request_data(request)
    if not payload:
        return json_error("Invalid request payload.", status=400)

    form = GroupEditForm(
        {
            "description": str(payload.get("description") or ""),
            "fas_url": str(payload.get("fas_url") or ""),
            "fas_mailing_list": str(payload.get("fas_mailing_list") or ""),
            "fas_discussion_url": str(payload.get("fas_discussion_url") or ""),
            "fas_irc_channels": str(payload.get("fas_irc_channels") or ""),
        }
    )
    if not form.is_valid():
        return form_errors_response(form)

    group.description = form.cleaned_data["description"]
    group.fas_url = form.cleaned_data["fas_url"] or None
    group.fas_mailing_list = form.cleaned_data["fas_mailing_list"] or None
    group.fas_discussion_url = form.cleaned_data["fas_discussion_url"] or None
    group.fas_irc_channels = list(form.cleaned_data["fas_irc_channels"])

    return _freeipa_operation_response(
        group.save,
        failure="save group info",
        success={"group": _group_edit_payload(group)},
    )
