"""Shared private helpers used across election view sub-modules."""

import datetime
from collections.abc import Iterable
from dataclasses import dataclass

from django.http import Http404

from core import elections_services
from core.email_context import election_committee_email_context, user_email_context
from core.freeipa.user import FreeIPAUser
from core.models import Candidate, Election, VotingCredential
from core.user_helpers import try_get_user
from core.views_utils import get_username


def _get_active_election(election_id: int, *, fields: list[str] | None = None) -> Election:
    """Load an active election by PK or raise Http404."""
    qs = Election.objects.active().filter(pk=election_id)
    if fields:
        qs = qs.only(*fields)
    election = qs.first()
    if election is None:
        raise Http404
    return election


@dataclass(frozen=True)
class VoteAccess:
    """The viewer's voting credential in an election.

    `votes` is None when the election isn't open or there is no logged-in user, and 0 without a credential.
    """

    votes: int | None
    credential_issued_at: datetime.datetime | None

    @property
    def can_vote(self) -> bool:
        return self.votes is not None and self.votes > 0


def _vote_access(*, election: Election, username: str) -> VoteAccess:
    if election.status != Election.Status.open or not username:
        return VoteAccess(votes=None, credential_issued_at=None)
    credential = (
        VotingCredential.objects.filter(election=election, freeipa_username=username)
        .only("weight", "created_at")
        .first()
    )
    if credential is None:
        return VoteAccess(votes=0, credential_issued_at=None)
    return VoteAccess(votes=int(credential.weight or 0), credential_issued_at=credential.created_at)


def _candidate_ids(value: object) -> list[int]:
    """Candidate IDs from a tally payload list, skipping malformed entries."""
    ids: list[int] = []
    if isinstance(value, list):
        for raw_id in value:
            try:
                ids.append(int(raw_id))
            except (TypeError, ValueError):
                continue
    return ids


def _tally_elected_ids(election: Election) -> tuple[list[int], int]:
    """Extract elected candidate IDs and empty seat count from tally results.

    Returns (elected_ids, empty_seats). Empty seats is 0 unless the
    election is in tallied status.
    """
    elected_ids = _candidate_ids((election.tally_result or {}).get("elected"))
    empty_seats = 0
    if election.status == Election.Status.tallied:
        empty_seats = election.number_of_seats - len(elected_ids)
    return elected_ids, empty_seats


def _elected_candidate_display(
    elected_ids: list[int],
    *,
    candidate_username_by_id: dict[int, str],
    users_by_username: dict[str, FreeIPAUser] | None = None,
) -> list[dict[str, str]]:
    """Build display dicts for elected candidates.

    Each dict contains username and full_name so shared election read-model
    helpers stay free of internal HTML page routes.
    """
    result: list[dict[str, str]] = []
    for cid in elected_ids:
        username = candidate_username_by_id.get(cid, "")
        if not username:
            continue
        full_name = username
        if users_by_username is not None:
            user = users_by_username.get(username)
            full_name = user.full_name if user is not None else username
        result.append({"username": username, "full_name": full_name})
    return result


def _election_email_preview_context(
    *,
    request,
    election: Election,
    preview_username: str | None = None,
) -> dict[str, object]:
    """Build the full email preview context for election credential templates.

    Includes: user context, committee context, 7 election fields, vote_url,
    and placeholder values for the two secret per-recipient variables.

    ``preview_username`` overrides the user shown in the preview (e.g. the
    selected recipient).  Falls back to the logged-in user when omitted.

    A new election's preview passes an unsaved Election (id 0 or None).
    """
    username = preview_username or get_username(request) or "preview"
    ctx = {
        **user_email_context(username=username),
        **election_committee_email_context(),
        **elections_services._election_email_context(election=election),
        # An unsaved election has no vote page yet; id 0 stands in so the URL can be shown.
        "vote_url": elections_services.election_vote_url(request=request, election=Election(id=election.id or 0)),
    }

    # Credential variables are only relevant while the election is open (or not yet saved, so
    # the template being composed can use them). For closed/tallied elections they are omitted
    # entirely so templates can be composed without stale credential placeholders.
    if election.status == Election.Status.open or election.pk is None:
        ctx["credential_public_id"] = "(credential — hidden in preview)"
        ctx["vote_url_with_credential_fragment"] = "(hidden in preview)"

    return ctx


# Keys in the preview context that are secret per-recipient values and
# must NOT be exposed in the variable list or used for real previews.
CREDENTIAL_EMAIL_SECRET_VARIABLES: frozenset[str] = frozenset({
    "credential_public_id",
    "vote_url_with_credential_fragment",
})


def _load_candidate_users(usernames: set[str]) -> dict[str, FreeIPAUser]:
    """Load FreeIPA users for candidate/nominator usernames, with stable fallbacks.

    If FreeIPA doesn't return a user (e.g. account deleted), a minimal
    FreeIPAUser is constructed so rendering stays consistent.
    """
    result: dict[str, FreeIPAUser] = {}
    for username in sorted(usernames):
        # A failed lookup keeps the stub too, so election pages stay available during a FreeIPA outage.
        user = try_get_user(username)
        if user is None:
            user = FreeIPAUser(username, {"uid": [username], "memberof_group": []})
        result[username] = user
    return result


def _candidate_usernames(
    candidates: Iterable[Candidate], *, include_nominators: bool = False,
) -> set[str]:
    """Collect candidate usernames, optionally including nominators."""
    usernames: set[str] = set()
    for candidate in candidates:
        usernames.add(candidate.freeipa_username)
        if include_nominators:
            usernames.add(candidate.nominated_by)
    usernames.discard("")
    return usernames
