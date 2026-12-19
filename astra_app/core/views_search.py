from django.http import HttpRequest, JsonResponse

from core.freeipa_directory import search_freeipa_groups, search_freeipa_users
from core.permissions import can_view_user_directory, has_any_membership_permission
from core.text import normalize_str
from core.views_utils import json_get_only


@json_get_only
def global_search_api(request: HttpRequest) -> JsonResponse:
    q = normalize_str(request.GET.get("q"))
    if not q:
        return JsonResponse({"users": [], "groups": []})

    has_directory_access = can_view_user_directory(request.user)
    matched_users = search_freeipa_users(query=q, limit=100) if has_directory_access else []
    matched_usernames = {user.username for user in matched_users if user.username}

    groups = search_freeipa_groups(q, member_usernames=matched_usernames)[:7]
    response_payload: dict[str, list[dict]] = {
        "groups": [{"cn": group.cn, "description": group.description} for group in groups],
    }

    if has_directory_access:
        users_out = [
            {"username": str(user.username), "full_name": str(user.full_name)}
            for user in matched_users[:7]
        ]
        response_payload["users"] = users_out

        # Local import avoids creating a hard import cycle between view modules.
        from core.views_organizations import _filter_organization_queryset_by_search, organizations_visible_to

        can_manage_memberships = has_any_membership_permission(request.user)
        orgs_out = list(
            _filter_organization_queryset_by_search(
                organizations_visible_to(can_manage_memberships=can_manage_memberships),
                q=q,
                can_manage_memberships=can_manage_memberships,
                matched_representative_usernames=matched_usernames,
            )
            .values("id", "name")
            .order_by("name")[:7]
        )
        response_payload["orgs"] = orgs_out

    return JsonResponse(response_payload)
