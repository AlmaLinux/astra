"""Election listing, detail view, and voter eligibility context."""

import datetime
from typing import cast

from django.conf import settings
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.http import Http404, HttpRequest, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from core import elections_eligibility
from core.api_pagination import paginate
from core.avatar_providers import resolve_avatar_urls_for_users
from core.election_nominators import nominator_payloads
from core.elections_eligibility import ElectionEligibilityError
from core.elections_services import manifest
from core.elections_services.ballots import (
    count_unreached_voters,
    credential_sent_to,
    election_quorum_status,
    open_vote_credentials,
    pending_voter_credentials,
)
from core.elections_services.manifest import candidate_username_by_id_map, election_count_config
from core.freeipa.user import FreeIPAUser
from core.models import (
    AuditLogEntry,
    Candidate,
    Election,
)
from core.permissions import ASTRA_ADD_ELECTION, ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE
from core.text import normalize_str
from core.user_helpers import user_list_items_for_usernames
from core.views_elections._helpers import (
    _elected_candidate_display,
    _eligible_voter_usernames,
    _get_active_election,
    _load_candidate_users,
    _tally_elected_ids,
    _vote_access,
)
from core.views_utils import get_username, json_error, json_get_only, url_template


@require_GET
def election_algorithm(request):
    """The bare URL is kept alive for the tallies that stored it; it leads to the current version."""
    return redirect("election-algorithm-version", version=manifest.ELECTION_TALLY_ALGORITHM_VERSION)


@require_GET
def election_algorithm_version(request, version: str):
    if version not in manifest.ELECTION_ALGORITHM_NAMES:
        raise Http404
    return render(
        request,
        "core/election_algorithm.html",
        {
            "version": version,
            "name": manifest.ELECTION_ALGORITHM_NAMES[version],
            "documented_versions": list(manifest.ELECTION_ALGORITHM_NAMES),
        },
    )


def _visible_election(request: HttpRequest, election_id: int) -> tuple[Election, bool]:
    """Load an election the user may see, and whether they manage elections.

    Drafts are hidden (404) from everyone but staff and election managers.
    """
    election = _get_active_election(election_id)
    can_manage_elections = request.user.has_perm(ASTRA_ADD_ELECTION)
    if election.status == Election.Status.draft and not (request.user.is_staff or can_manage_elections):
        raise Http404
    return election, can_manage_elections


def _visible_elections_queryset(*, can_manage_elections: bool):
    qs = (
        Election.objects.active()
        .only("id", "name", "description", "status", "start_datetime", "end_datetime")
        .order_by("-start_datetime", "id")
    )
    if not can_manage_elections:
        qs = qs.exclude(status=Election.Status.draft)
    return qs


def _serialize_election_list_item(
    election: Election, *, voted_at_by_election_id: dict[int, datetime.datetime | None]
) -> dict[str, object]:
    return {
        # The viewer's own, and only while voting is open.
        "can_vote": election.id in voted_at_by_election_id,
        "has_voted": voted_at_by_election_id.get(election.id) is not None,
        "id": election.id,
        "name": election.name,
        "description": election.description,
        "status": election.status,
        "start_datetime": election.start_datetime.isoformat(),
        "end_datetime": election.end_datetime.isoformat(),
    }


def _serialize_election_detail_page_payload(
    election: Election,
    *,
    viewer_username: str,
    can_manage_elections: bool,
    can_edit_system_templates: bool,
    can_vote: bool,
    credential_issued_at: datetime.datetime | None,
    voted_at: datetime.datetime | None,
    summary_context: dict[str, object],
) -> dict[str, object]:
    algorithm = manifest.election_algorithm(election=election)
    payload: dict[str, object] = {
        "id": election.id,
        "name": election.name,
        "description": election.description,
        "url": election.url,
        "status": election.status,
        "start_datetime": election.start_datetime.isoformat(),
        "end_datetime": election.end_datetime.isoformat(),
        "viewer_timezone": timezone.get_current_timezone_name(),
        "number_of_seats": summary_context["number_of_seats"],
        "quorum": summary_context["quorum"],
        "algorithm_name": algorithm["name"],
        "algorithm_version": algorithm["version"],
        "eligible_group_cn": election.eligible_group_cn,
        "can_vote": can_vote,
        # The viewer's own, to the minute the page shows.
        "voted_at": voted_at.replace(second=0, microsecond=0).isoformat() if voted_at is not None else None,
        # Only shown beside the Vote button, so only looked up for someone who can vote now.
        "credential_sent_to": credential_sent_to(election=election, username=viewer_username) if can_vote else None,
        "credential_issued_at": credential_issued_at.isoformat() if credential_issued_at is not None else None,
        "eligibility_min_membership_age_days": settings.ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS,
        "show_turnout_chart": summary_context["show_turnout_chart"],
        "turnout_stats": summary_context["turnout_stats"],
        "turnout_rows": summary_context["turnout_rows"],
        "exclusion_groups": summary_context["exclusion_groups"],
        "election_is_finished": summary_context["election_is_finished"],
        "tally_winners": [
            {
                "username": winner["username"],
                "full_name": winner["full_name"],
            }
            for winner in summary_context["tally_winners"]
        ],
        "empty_seats": summary_context["empty_seats"],
    }
    if can_manage_elections:
        payload["auto_start_enabled"] = election.auto_start_enabled
        payload["auto_end_enabled"] = election.auto_end_enabled
        # What a close would delete unsent, shown in its confirmation.
        payload["voters_unreached"] = (
            count_unreached_voters(election=election) if election.status == Election.Status.open else 0
        )
        # Only a count, never which voters: participation stays private even to managers.
        payload["pending_voter_count"] = (
            pending_voter_credentials(election=election).count()
            if election.status == Election.Status.open
            else None
        )
        # Who may write their own text to voters.
        payload["can_edit_system_templates"] = can_edit_system_templates
    return payload


def _election_detail_summary_context(
    *,
    election: Election,
    users_by_username: dict[str, FreeIPAUser],
    candidate_username_by_id: dict[int, str],
    can_manage_elections: bool,
) -> dict[str, object]:
    # Seats, quorum and groups come from the same source as the names: the attested manifest once
    # the election has started, not the rows a database writer could have changed since.
    count_config = election_count_config(election=election)
    exclusion_groups_payload: list[dict[str, object]] = []
    for group in sorted(count_config["exclusion_groups"], key=lambda group: group["name"]):
        usernames = sorted(
            candidate_username_by_id[candidate_id]
            for candidate_id in group["candidate_ids"]
            if candidate_id in candidate_username_by_id
        )
        if not usernames:
            continue
        exclusion_groups_payload.append(
            {
                "name": group["name"],
                "max_elected": group["max_elected"],
                "candidates": [
                    {"username": username, "full_name": users_by_username[username].full_name} for username in usernames
                ],
            }
        )

    elected_ids, empty_seats = _tally_elected_ids(election)
    tally_winners = _elected_candidate_display(
        elected_ids,
        candidate_username_by_id=candidate_username_by_id,
        users_by_username=users_by_username,
    )

    show_turnout_chart = bool(
        can_manage_elections
        and election.status in {Election.Status.open, Election.Status.closed, Election.Status.tallied}
    )

    turnout_stats: dict[str, object] | None = None
    turnout_rows: list[dict[str, object]] = []
    show_turnout_stats = election.status in {Election.Status.open, Election.Status.closed, Election.Status.tallied} and (
        can_manage_elections or election.status == Election.Status.tallied
    )
    if show_turnout_stats:
        status = election_quorum_status(election=election)
        eligible_voter_count = int(status.get("eligible_voter_count") or 0)
        eligible_vote_weight_total = int(status.get("eligible_vote_weight_total") or 0)
        required_participating_voter_count = int(status.get("required_participating_voter_count") or 0)
        required_participating_vote_weight_total = int(
            status.get("required_participating_vote_weight_total") or 0
        )
        participating_voter_count = int(status.get("participating_voter_count") or 0)
        participating_vote_weight_total = int(status.get("participating_vote_weight_total") or 0)
        quorum_met = bool(status.get("quorum_met"))
        quorum_required = bool(status.get("quorum_required"))
        quorum_percent = int(status.get("quorum_percent") or 0)

        participating_voter_percent = 0
        if eligible_voter_count > 0:
            participating_voter_percent = min(
                100,
                int((participating_voter_count * 100) / eligible_voter_count),
            )

        participating_vote_weight_percent = 0
        if eligible_vote_weight_total > 0:
            participating_vote_weight_percent = min(
                100,
                int((participating_vote_weight_total * 100) / eligible_vote_weight_total),
            )

        turnout_stats = {
            "participating_voter_count": participating_voter_count,
            "participating_vote_weight_total": participating_vote_weight_total,
            "eligible_voter_count": eligible_voter_count,
            "eligible_vote_weight_total": eligible_vote_weight_total,
            "required_participating_voter_count": required_participating_voter_count,
            "required_participating_vote_weight_total": required_participating_vote_weight_total,
            "quorum_met": quorum_met,
            "quorum_percent": quorum_percent,
            "quorum_required": quorum_required,
            "participating_voter_percent": participating_voter_percent,
            "participating_vote_weight_percent": participating_vote_weight_percent,
        }

        if show_turnout_chart:
            rows = (
                AuditLogEntry.objects.filter(election=election, event_type="ballot_submitted")
                .annotate(day=TruncDate("timestamp"))
                .values("day")
                .annotate(count=Count("id"))
                .order_by("day")
            )

            for row in rows:
                day = row.get("day")
                if not isinstance(day, datetime.date):
                    continue
                turnout_rows.append(
                    {
                        "day": day.isoformat(),
                        "count": int(row.get("count") or 0),
                    }
                )

    return {
        "show_turnout_chart": show_turnout_chart,
        "turnout_stats": turnout_stats,
        "turnout_rows": turnout_rows,
        "number_of_seats": count_config["number_of_seats"],
        "quorum": count_config["quorum"],
        "exclusion_groups": exclusion_groups_payload,
        "election_is_finished": election.status in {Election.Status.closed, Election.Status.tallied},
        "tally_winners": tally_winners,
        "empty_seats": empty_seats,
    }


@never_cache
@require_GET
def elections_list(request):
    return render(
        request,
        "core/elections_list.html",
        {
            "can_manage_elections": request.user.has_perm(ASTRA_ADD_ELECTION),
            "election_edit_url_template": url_template("election-edit", election_id="election_id"),
        },
    )


@never_cache
@json_get_only
def elections_api(request: HttpRequest) -> JsonResponse:
    elections = list(_visible_elections_queryset(can_manage_elections=request.user.has_perm(ASTRA_ADD_ELECTION)))
    page_obj, pagination = paginate(elections, request.GET.get("page"), 30)
    voted_at_by_election_id = dict(
        open_vote_credentials(
            username=get_username(request), election_ids=[election.id for election in page_obj.object_list]
        ).values_list("election_id", "voted_at")
    )

    return JsonResponse(
        {
            "items": [
                _serialize_election_list_item(election, voted_at_by_election_id=voted_at_by_election_id)
                for election in page_obj.object_list
            ],
            "pagination": pagination,
        }
    )


@never_cache
@require_GET
def election_detail(request, election_id: int):
    election, can_manage_elections = _visible_election(request, election_id)

    # Lifecycle actions update the page in place, so the shell must not depend on the status.
    return render(
        request,
        "core/election_detail.html",
        {
            "election": election,
            "can_manage_elections": can_manage_elections,
            "email_template_save_url_template": url_template("api-email-template-edit", template_id="template_id"),
        },
    )


@never_cache
@json_get_only
def election_detail_page_api(request: HttpRequest, election_id: int) -> JsonResponse:
    election, can_manage_elections = _visible_election(request, election_id)
    username = get_username(request)
    vote_access = _vote_access(election=election, username=username)
    candidate_username_by_id = candidate_username_by_id_map(election=election)
    summary_context = _election_detail_summary_context(
        election=election,
        users_by_username=_load_candidate_users(set(candidate_username_by_id.values())),
        candidate_username_by_id=candidate_username_by_id,
        can_manage_elections=can_manage_elections,
    )

    return JsonResponse(
        {
            "election": _serialize_election_detail_page_payload(
                election,
                viewer_username=username,
                can_manage_elections=can_manage_elections,
                can_edit_system_templates=request.user.has_perm(ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE),
                can_vote=vote_access.can_vote,
                credential_issued_at=vote_access.credential_issued_at,
                voted_at=vote_access.voted_at,
                summary_context=summary_context,
            )
        }
    )


@json_get_only
def election_detail_candidates_api(request: HttpRequest, election_id: int) -> JsonResponse:
    election, _ = _visible_election(request, election_id)
    # Only the slate the election started with, under the names it started with (the manifest's, once started).
    username_by_id = candidate_username_by_id_map(election=election)
    candidates = sorted(
        Candidate.objects.filter(election=election, id__in=username_by_id),
        key=lambda candidate: (username_by_id[candidate.id], candidate.id),
    )
    page_obj, pagination = paginate(candidates, request.GET.get("page"), 30)
    page_candidates = cast(list[Candidate], page_obj.object_list)
    users_by_username = _load_candidate_users({username_by_id[candidate.id] for candidate in page_candidates})
    nominators = nominator_payloads(candidate.nominated_by for candidate in page_candidates)
    avatar_url_by_username, _avatar_resolution_count, _avatar_fallback_count = resolve_avatar_urls_for_users(
        list(users_by_username.values()),
        width=120,
        height=120,
    )

    return JsonResponse(
        {
            "candidates": {
                "items": [
                    {
                        "id": candidate.id,
                        "username": username_by_id[candidate.id],
                        "full_name": users_by_username[username_by_id[candidate.id]].full_name,
                        "avatar_url": avatar_url_by_username.get(username_by_id[candidate.id], ""),
                        "description": candidate.description,
                        "url": candidate.url,
                        **nominators[candidate.nominated_by],
                    }
                    for candidate in page_candidates
                ],
                "pagination": pagination,
            }
        }
    )


@json_get_only
def election_detail_eligible_voters_api(request: HttpRequest, election_id: int) -> JsonResponse:
    election, can_manage_elections = _visible_election(request, election_id)
    if not can_manage_elections:
        return json_error("Permission denied.", status=403)

    try:
        usernames = _eligible_voter_usernames(election=election, q=normalize_str(request.GET.get("q")))
    except ElectionEligibilityError as exc:
        return json_error(str(exc), status=exc.status_code)
    page_obj, pagination = paginate(usernames, request.GET.get("page"), 24)

    # Only a count, never which voters: participation stays private even to managers.
    pending_voter_count = (
        pending_voter_credentials(election=election).count()
        if election.status == Election.Status.open
        else None
    )

    return JsonResponse(
        {
            "eligible_voters": {
                "items": user_list_items_for_usernames(page_obj.object_list),
                "usernames": usernames,
                "pagination": pagination,
                "pending_voter_count": pending_voter_count,
            },
        }
    )


@json_get_only
def election_detail_ineligible_voters_api(request: HttpRequest, election_id: int) -> JsonResponse:
    election, can_manage_elections = _visible_election(request, election_id)
    if not can_manage_elections:
        return json_error("Permission denied.", status=403)

    try:
        ineligible_voters = elections_eligibility.ineligible_voters_with_reasons(election=election)
    except ElectionEligibilityError as exc:
        return json_error(str(exc), status=exc.status_code)
    # Ineligible usernames are already lowercase.
    q = normalize_str(request.GET.get("q")).lower()
    ineligible_voters = [voter for voter in ineligible_voters if q in voter["username"]]
    page_obj, pagination = paginate(ineligible_voters, request.GET.get("page"), 24)

    return JsonResponse(
        {
            "ineligible_voters": {
                "items": user_list_items_for_usernames([voter["username"] for voter in page_obj.object_list]),
                "details_by_username": {
                    voter["username"]: {key: value for key, value in voter.items() if key != "username"}
                    for voter in ineligible_voters
                },
                "pagination": pagination,
            },
        }
    )
