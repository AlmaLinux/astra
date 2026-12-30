"""Election voting: ballot parsing, vote submission, and vote page."""

import hmac
import logging
import random

from django.conf import settings
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from core.elections_eligibility import has_vote_bearing_membership_in_force, vote_weight_breakdown_for_username
from core.elections_services import (
    ElectionNotOpenError,
    InvalidBallotError,
    InvalidCredentialError,
    emails,
)
from core.elections_services.ballots import VOTE_SUBMIT_RATE_LIMIT_SCOPE, credential_sent_to, submit_ballot
from core.elections_services.manifest import candidate_username_by_id_map, election_algorithm
from core.freeipa.user import DegradedFreeIPAUser, FreeIPAUser
from core.logging_extras import current_exception_log_fields
from core.models import Candidate, Election, VotingCredential
from core.rate_limit import allow_request
from core.text import normalize_str
from core.views_elections._helpers import (
    _get_active_election,
    _load_candidate_users,
    _vote_access,
)
from core.views_utils import (
    BlockedAction,
    block_action_without_coc,
    get_username,
    json_error,
    json_get_only,
    json_post_only,
    request_data,
)

logger = logging.getLogger(__name__)


def _vote_blocked(request) -> BlockedAction | None:
    username = get_username(request)
    if not username:
        return None
    return block_action_without_coc(request, username=username, action_label="vote in elections")


def _parse_vote_payload(request, *, election: Election) -> tuple[str, list[int]]:
    data = request_data(request)
    credential_public_id = normalize_str(data.get("credential_public_id"))
    ranking_raw = data.get("ranking")
    if isinstance(ranking_raw, str):
        ranking_raw = ranking_raw.strip()
    if not ranking_raw:
        ranking_raw = normalize_str(data.get("ranking_usernames"))

    if not credential_public_id:
        raise ValueError("credential_public_id is required")

    if isinstance(ranking_raw, list):
        if not all(isinstance(x, int | str) for x in ranking_raw):
            raise ValueError("ranking must be a list of candidate IDs")
        ranking = [int(x) for x in ranking_raw]
    elif isinstance(ranking_raw, str):
        # Allow comma-separated input.
        parts = [p.strip() for p in ranking_raw.split(",") if p.strip()]
        if not parts:
            ranking = []
        else:
            # First try numeric IDs (JS path).
            try:
                ranking = [int(p) for p in parts]
            except ValueError:
                # No-JS fallback: accept comma-separated FreeIPA usernames.
                # Resolve them to candidate IDs at submit-time.
                ranking = []
                usernames = [p.lower() for p in parts]
                by_username = {
                    username.lower(): candidate_id
                    for candidate_id, username in candidate_username_by_id_map(election=election).items()
                }
                unknown = sorted({u for u in usernames if u not in by_username})
                if unknown:
                    raise ValueError("Invalid ranking: contains usernames that are not candidates") from None

                for u in usernames:
                    ranking.append(by_username[u])
    else:
        raise ValueError("ranking must be a list")

    if not ranking:
        raise ValueError("ranking is required")

    return credential_public_id, ranking


@json_post_only
def election_vote_submit(request, election_id: int):
    username = get_username(request)
    if not username:
        return json_error("Authentication required.", status=403)

    election = _get_active_election(election_id, fields=["id", "name", "status"])

    try:
        credential_public_id, ranking = _parse_vote_payload(request, election=election)
    except ValueError as exc:
        return json_error(str(exc), status=400)

    blocked = _vote_blocked(request)
    if blocked is not None:
        return json_error(blocked.reason, status=403)

    if not allow_request(
        scope=VOTE_SUBMIT_RATE_LIMIT_SCOPE,
        key_parts=[str(election.id), username],
        limit=settings.ELECTION_RATE_LIMIT_VOTE_SUBMIT_LIMIT,
        window_seconds=settings.ELECTION_RATE_LIMIT_VOTE_SUBMIT_WINDOW_SECONDS,
    ):
        return json_error("Too many vote submissions. Please try again later.", status=429)

    # VotingCredential confirms eligibility at issuance; we also re-verify active
    # membership here to prevent revoked users from voting.
    try:
        user_credential = VotingCredential.objects.only("public_id", "weight").get(
            election_id=election.id,
            freeipa_username=username,
        )
    except VotingCredential.DoesNotExist:
        return json_error("Not eligible to vote in this election.", status=403)

    if int(user_credential.weight or 0) <= 0:
        return json_error("Not eligible to vote in this election.", status=403)

    # Bytes: compare_digest refuses a str with other than ASCII characters.
    if not hmac.compare_digest(str(user_credential.public_id).encode(), str(credential_public_id).encode()):
        # The same answer for an unknown credential as for someone else's: only the voter's own is read.
        sent_to = credential_sent_to(election=election, username=username)
        return json_error(
            "This isn't your credential for this election. Each election has its own. "
            f"Use the newest email about {election.name}" + (f", sent to {sent_to}." if sent_to else "."),
            status=400,
        )

    if not has_vote_bearing_membership_in_force(username=username):
        return json_error("Your membership is no longer active. You are not eligible to vote.", status=403)

    try:
        receipt = submit_ballot(
            election=election,
            credential_public_id=credential_public_id,
            ranking=ranking,
        )
    except (InvalidBallotError, InvalidCredentialError, ElectionNotOpenError) as exc:
        return json_error(str(exc), status=400)

    request_user = request.user
    receipt_user: FreeIPAUser | DegradedFreeIPAUser | None = None
    if isinstance(request_user, (FreeIPAUser, DegradedFreeIPAUser)):
        receipt_user = request_user

    voter_email = receipt_user.email if receipt_user is not None else ""
    email_queued = False
    if voter_email:
        tz_name = receipt_user.timezone if isinstance(receipt_user, FreeIPAUser) else None
        try:
            # The ballot is already committed, so a mail failure cannot undo it.
            email_queued = emails.send_vote_receipt_email(
                election=election,
                username=username,
                email=voter_email,
                receipt=receipt,
                tz_name=tz_name,
                user=receipt_user,
            )
        except Exception:
            logger.exception(
                "send_vote_receipt_email failed for election_id=%s username=%s",
                election.id,
                username,
                extra=current_exception_log_fields(),
            )

    return JsonResponse(
        {
            "ok": True,
            "election_id": election.id,
            "receipt_sent_to": voter_email if email_queued else None,
            "ballot_hash": receipt.ballot.ballot_hash,
            "nonce": receipt.nonce,
            "previous_chain_hash": receipt.ballot.previous_chain_hash,
            "chain_hash": receipt.ballot.chain_hash,
        }
    )


@never_cache
@require_GET
def election_vote(request, election_id: int):
    election = _get_active_election(election_id)
    if election.status in {Election.Status.closed, Election.Status.tallied}:
        return render(
            request,
            "core/election_vote_closed.html",
            {
                "election": election,
                "ballot_verify_url": reverse("ballot-verify"),
            },
            status=410,
        )
    if election.status != Election.Status.open:
        raise Http404

    blocked = _vote_blocked(request)
    if blocked is not None:
        return blocked.page_response(request)

    return render(
        request,
        "core/election_vote.html",
        {
            "election": election,
            "ballot_verify_url": reverse("ballot-verify"),
        },
    )


@never_cache
@json_get_only
def election_vote_api(request, election_id: int):
    election = _get_active_election(election_id)
    if election.status != Election.Status.open:
        raise Http404

    blocked = _vote_blocked(request)
    if blocked is not None:
        return json_error(blocked.reason, status=403)

    username = get_username(request)
    vote_access = _vote_access(election=election, username=username)
    breakdown = vote_weight_breakdown_for_username(election=election, username=username) if vote_access.can_vote else []

    # The slate and names the election started with (the manifest's, once started), shuffled so the
    # ballot shows no candidate in a privileged position.
    username_by_id = candidate_username_by_id_map(election=election)
    candidate_ids = list(username_by_id)
    random.shuffle(candidate_ids)
    users_by_username = _load_candidate_users(set(username_by_id.values()))
    algorithm = election_algorithm(election=election)
    rows_by_id = Candidate.objects.only("description", "url").in_bulk(candidate_ids)

    return JsonResponse(
        {
            "election": {
                "id": election.id,
                "name": election.name,
                "start_datetime": election.start_datetime.isoformat(),
                "end_datetime": election.end_datetime.isoformat(),
                "can_submit_vote": vote_access.can_vote,
                "voter_votes": vote_access.votes,
                "algorithm_name": algorithm["name"],
                "algorithm_version": algorithm["version"],
            },
            "vote_weight_breakdown": [
                {
                    "votes": line.votes,
                    "membership_type_name": line.membership_type_name,
                    "org_name": line.org_name or None,
                }
                for line in breakdown
            ],
            "credential_sent_to": credential_sent_to(election=election, username=username),
            "candidates": [
                {
                    "id": candidate_id,
                    "username": username_by_id[candidate_id],
                    "full_name": users_by_username[username_by_id[candidate_id]].full_name,
                    "description": rows_by_id[candidate_id].description,
                    "url": rows_by_id[candidate_id].url,
                }
                for candidate_id in candidate_ids
            ],
        }
    )
