"""Ballot verification view."""

import re

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from core.elections_services.manifest import candidate_username_by_id_map, election_algorithm
from core.models import Ballot, Election
from core.rate_limit import allow_request, request_client_ip
from core.text import normalize_str
from core.views_elections._helpers import _candidate_id_rows
from core.views_utils import get_username, json_error, json_post_only, request_data, url_template

_RECEIPT_RE = re.compile(r"^[0-9a-f]{64}$")


@never_cache
@require_GET
def ballot_verify(request: HttpRequest) -> HttpResponse:
    return render(
        request,
        "core/ballot_verify.html",
        {
            "election_audit_log_url_template": url_template("election-audit-log", election_id="election_id"),
            "election_public_ballots_url_template": url_template("election-public-ballots", election_id="election_id"),
        },
    )


@never_cache
@json_post_only
def ballot_verify_api(request: HttpRequest) -> JsonResponse:
    # POST with the receipt in the body: a URL (query string) would put the voter's ballot hash
    # in access logs and error reports next to their identity.
    receipt = normalize_str(request_data(request).get("receipt")).lower()

    payload: dict[str, object] = {
        "is_valid_receipt": bool(_RECEIPT_RE.fullmatch(receipt)),
        "found": False,
        "election": None,
        "election_status": "",
        "submitted_date": "",
        "is_superseded": False,
        # Username-to-ID mapping the voter needs to recompute their ballot hash locally.
        "candidates": [],
    }

    # Signed-in voters are counted by name, so others on their address cannot use up their checks.
    username = get_username(request)
    if receipt and not allow_request(
        scope="elections.ballot_verify",
        key_parts=["user", username] if username else [request_client_ip(request)],
        limit=settings.ELECTION_RATE_LIMIT_BALLOT_VERIFY_LIMIT,
        window_seconds=settings.ELECTION_RATE_LIMIT_BALLOT_VERIFY_WINDOW_SECONDS,
    ):
        return json_error("Too many verification requests. Please wait a moment and try again.", status=429)

    ballot = (
        Ballot.objects.select_related("election")
        .only(
            "created_at",
            "superseded_by_id",
            "election__id",
            "election__name",
            "election__status",
            "election__number_of_seats",
            "election__quorum",
            "election__tally_result",
            "election__chain_version",
            "election__config_manifest",
        )
        .filter(ballot_hash=receipt)
        # A hidden election must not surface here either, even to the voter who holds its receipt.
        .exclude(election__status=Election.Status.deleted)
        .first()
        if payload["is_valid_receipt"]
        else None
    )
    if ballot is not None:
        election = ballot.election
        payload.update(
            {
                "found": True,
                "election": {
                    "id": election.id,
                    "name": election.name,
                    "algorithm_version": election_algorithm(election=election)["version"],
                },
                "election_status": election.status,
                "submitted_date": ballot.created_at.date().isoformat(),
                # Voting again is a voter's protection against pressure, which only works if the holder
                # of the first receipt cannot see the replacement while voting is open.
                "is_superseded": (
                    ballot.superseded_by_id is not None
                    if election.status in {Election.Status.closed, Election.Status.tallied}
                    else None
                ),
                "candidates": _candidate_id_rows(candidate_username_by_id_map(election=election)),
            }
        )

    return JsonResponse(payload)
