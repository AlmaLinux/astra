"""Election reporting views."""

from django.db.models import Count
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

from core.elections_services.ballots import election_quorum_status
from core.elections_services.manifest import election_count_config
from core.models import Election
from core.permissions import ASTRA_ADD_ELECTION, json_permission_required, page_permission_required_any
from core.views_utils import json_get_only


def _percent(part: int, whole: int) -> float:
    if whole <= 0:
        return 0.0
    return round((part * 100.0) / whole, 2)


def _build_elections_turnout_report_rows() -> list[dict[str, object]]:
    elections = list(
        Election.objects.active()
        .filter(status__in=[Election.Status.open, Election.Status.closed, Election.Status.tallied])
        .annotate(credentials_count=Count("credentials", distinct=True))
        .order_by("-start_datetime", "id")
    )

    report_rows: list[dict[str, object]] = []

    for election in elections:
        status = election_quorum_status(election=election)
        eligible_count = int(status.get("eligible_voter_count") or 0)
        eligible_weight = int(status.get("eligible_vote_weight_total") or 0)
        participating_count = int(status.get("participating_voter_count") or 0)
        participating_weight = int(status.get("participating_vote_weight_total") or 0)

        # The attested manifest's slate and seats once started, like every other page.
        count_config = election_count_config(election=election)
        candidates_count = len(count_config["candidates"])
        seats = int(count_config["number_of_seats"] or 0)

        report_rows.append(
            {
                "election": {
                    "id": election.id,
                    "name": election.name,
                    "status": election.status,
                    "start_datetime": election.start_datetime.isoformat() if election.start_datetime else "",
                },
                "eligible_count": eligible_count,
                "eligible_weight": eligible_weight,
                "participating_count": participating_count,
                "participating_weight": participating_weight,
                "turnout_count_pct": _percent(participating_count, eligible_count),
                "turnout_weight_pct": _percent(participating_weight, eligible_weight),
                "candidates_count": candidates_count,
                "seats": seats,
                "contest_ratio": round(candidates_count / seats, 2) if seats > 0 else 0.0,
                "credentials_issued": int(election.credentials_count or 0) > 0,
            }
        )

    return report_rows


@require_GET
@page_permission_required_any({ASTRA_ADD_ELECTION})
def elections_turnout_report(request: HttpRequest) -> HttpResponse:
    return render(request, "core/elections_turnout_report.html")


@json_get_only
@json_permission_required(ASTRA_ADD_ELECTION)
def elections_turnout_report_detail_api(request: HttpRequest) -> JsonResponse:
    return JsonResponse({"rows": _build_elections_turnout_report_rows()})
