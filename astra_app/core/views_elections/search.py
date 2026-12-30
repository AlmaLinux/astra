"""Election editor pickers (eligible users, nominators, groups) and the credential email preview.

The views that read the editor's date fields take them as UTC, as the editor labels them.
"""

import datetime

from django.http import Http404, HttpRequest, JsonResponse
from django.utils import timezone

from core import elections_eligibility
from core.election_nominators import organization_nominator_identifier
from core.elections_eligibility import ElectionEligibilityError
from core.forms_elections import parse_datetime_local_value
from core.freeipa_directory import search_freeipa_groups
from core.models import Election, Organization
from core.permissions import ASTRA_ADD_ELECTION, json_permission_required
from core.templated_email import render_templated_email_preview_response
from core.text import normalize_str
from core.user_helpers import full_names_by_username
from core.views_elections._helpers import _election_email_preview_context, _get_active_election
from core.views_utils import json_error, json_get_only, json_post_only

_SEARCH_LIMIT = 20


def _parse_search_start_datetime(request: HttpRequest) -> datetime.datetime | None:
    """Parse start_datetime from GET params, defaulting to now. Returns None for invalid dates."""
    raw = normalize_str(request.GET.get("start_datetime"))
    if not raw:
        return timezone.now()
    return parse_datetime_local_value(raw)


def _user_search_results(eligible_usernames: set[str], q: str) -> list[dict[str, str]]:
    q_lower = q.lower()
    matches = [username for username in sorted(eligible_usernames, key=str.lower) if q_lower in username.lower()][
        :_SEARCH_LIMIT
    ]
    # Blank when FreeIPA can't say, so the picker falls back to the username.
    full_names = full_names_by_username(matches)
    return [{"username": username, "full_name": full_names.get(username.lower(), "")} for username in matches]


def _organization_search_results(eligible_organization_ids: set[int], q: str) -> list[dict[str, str]]:
    q_lower = q.lower()
    organizations = (
        Organization.objects.filter(pk__in=eligible_organization_ids)
        .only("id", "name")
        .order_by("name", "id")
    )

    results: list[dict[str, str]] = []
    for organization in organizations:
        identifier = organization_nominator_identifier(organization_id=organization.id)
        if q_lower and q_lower not in organization.name.lower() and q_lower not in identifier.lower():
            continue
        results.append({"id": identifier, "name": organization.name})
        if len(results) >= _SEARCH_LIMIT:
            break
    return results


def _resolve_election_for_search(
    request: HttpRequest,
    election_id: int,
    *,
    extra_fields: tuple[str, ...] = (),
    eligible_group_cn_override: str = "",
) -> Election | None:
    """Resolve an Election for the user-search endpoints.

    Returns an Election instance, or None if election_id == 0 and the
    start_datetime param is invalid (caller should return empty results).
    """
    if election_id == 0:
        start_dt = _parse_search_start_datetime(request)
        if start_dt is None:
            return None
        return Election(
            name="", description="", url="",
            start_datetime=start_dt, end_datetime=start_dt,
            number_of_seats=1, status=Election.Status.draft,
            eligible_group_cn=eligible_group_cn_override,
        )
    fields = ("id", "start_datetime", *extra_fields)
    election = (
        Election.objects.active()
        .filter(pk=election_id)
        .only(*fields)
        .first()
    )
    if election is None:
        raise Http404
    return election


@json_post_only
@json_permission_required(ASTRA_ADD_ELECTION)
@timezone.override(datetime.UTC)
def election_email_render_preview_api(request: HttpRequest, election_id: int) -> JsonResponse:
    if election_id == 0:
        start_dt = parse_datetime_local_value(str(request.POST.get("start_datetime") or "")) or timezone.now()
        end_dt = parse_datetime_local_value(str(request.POST.get("end_datetime") or "")) or start_dt
        number_of_seats_raw = normalize_str(request.POST.get("number_of_seats"))
        try:
            number_of_seats = int(number_of_seats_raw)
        except ValueError:
            number_of_seats = 1

        election = Election(
            id=0,
            name=str(request.POST.get("name") or ""),
            description=str(request.POST.get("description") or ""),
            url=str(request.POST.get("url") or ""),
            start_datetime=start_dt,
            end_datetime=end_dt,
            number_of_seats=number_of_seats,
            status=Election.Status.draft,
            eligible_group_cn=str(request.POST.get("eligible_group_cn") or ""),
        )
    else:
        election = _get_active_election(election_id)

        # Allow the live preview to reflect unsaved edits on the page.
        name_raw = str(request.POST.get("name") or "")
        if name_raw:
            election.name = name_raw
        description_raw = str(request.POST.get("description") or "")
        if description_raw:
            election.description = description_raw
        url_raw = str(request.POST.get("url") or "")
        if url_raw:
            election.url = url_raw

        start_dt = parse_datetime_local_value(str(request.POST.get("start_datetime") or ""))
        if start_dt is not None:
            election.start_datetime = start_dt
        end_dt = parse_datetime_local_value(str(request.POST.get("end_datetime") or ""))
        if end_dt is not None:
            election.end_datetime = end_dt

        number_of_seats_raw = normalize_str(request.POST.get("number_of_seats"))
        if number_of_seats_raw:
            try:
                election.number_of_seats = int(number_of_seats_raw)
            except ValueError:
                pass
        eligible_group_raw = str(request.POST.get("eligible_group_cn") or "")
        if eligible_group_raw or "eligible_group_cn" in request.POST:
            election.eligible_group_cn = eligible_group_raw

    preview_username = normalize_str(request.POST.get("preview_username")) or None

    context = _election_email_preview_context(
        request=request, election=election, preview_username=preview_username,
    )

    return render_templated_email_preview_response(request=request, context=context)


@json_get_only
@json_permission_required(ASTRA_ADD_ELECTION)
@timezone.override(datetime.UTC)
def election_eligible_users_search_api(request: HttpRequest, election_id: int) -> JsonResponse:
    """Candidate picker search, or with count_only the size of the electorate."""
    eligible_group_cn = normalize_str(request.GET.get("eligible_group_cn"))

    election = _resolve_election_for_search(
        request, election_id, extra_fields=("eligible_group_cn",),
    )
    if election is None:
        return JsonResponse({"users": []})

    # Allow the edit UI to preview eligibility before the draft is saved,
    # including clearing the field (empty string).
    group_override: str | None = None
    if "eligible_group_cn" in request.GET:
        group_override = eligible_group_cn

    count_only = normalize_str(request.GET.get("count_only"))
    try:
        if count_only in {"1", "true", "True", "yes", "on"}:
            eligible_voters = elections_eligibility.eligible_voters_from_memberships(
                election=election,
                eligible_group_cn=group_override,
            )
            return JsonResponse({"count": len(eligible_voters)})

        eligible_usernames = elections_eligibility.eligible_candidate_usernames(
            election=election,
            eligible_group_cn=group_override,
        )
    except ElectionEligibilityError as exc:
        return json_error(str(exc), status=exc.status_code)

    q = normalize_str(request.GET.get("q"))
    return JsonResponse({"users": _user_search_results(eligible_usernames, q)})


@json_get_only
@json_permission_required(ASTRA_ADD_ELECTION)
@timezone.override(datetime.UTC)
def election_nomination_users_search_api(request: HttpRequest, election_id: int) -> JsonResponse:
    """Nominator picker search: users and organizations.

    Nomination eligibility is based on membership age/status only and must not
    be filtered by the election's optional eligible-group voting restriction.
    """
    election = _resolve_election_for_search(
        request, election_id, eligible_group_cn_override="",
    )
    if election is None:
        return JsonResponse({"users": [], "organizations": []})

    try:
        eligible_usernames = elections_eligibility.eligible_nominator_usernames(election=election)
        eligible_organization_ids = elections_eligibility.eligible_nominator_organization_ids(election=election)
    except ElectionEligibilityError as exc:
        return json_error(str(exc), status=exc.status_code)

    q = normalize_str(request.GET.get("q"))
    return JsonResponse(
        {
            "users": _user_search_results(eligible_usernames, q),
            "organizations": _organization_search_results(eligible_organization_ids, q),
        }
    )


@json_get_only
@json_permission_required(ASTRA_ADD_ELECTION)
def election_eligible_groups_search_api(request: HttpRequest) -> JsonResponse:
    """Picker search for the group an election's electorate can be restricted to."""
    groups = search_freeipa_groups(normalize_str(request.GET.get("q")),fas_only=False)[:_SEARCH_LIMIT]
    return JsonResponse({"groups": [{"cn": group.cn, "description": group.description} for group in groups]})
