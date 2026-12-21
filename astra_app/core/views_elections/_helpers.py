"""Shared private helpers used across election view sub-modules."""

import datetime
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from django.http import Http404

from core import elections_eligibility
from core.elections_eligibility import ElectionEligibilityError
from core.elections_services.emails import _election_email_context, election_vote_url
from core.elections_services.manifest import election_count_config
from core.email_context import election_committee_email_context, user_email_context
from core.freeipa.user import FreeIPAUser
from core.models import Candidate, Election, ElectionRoll, VotingCredential
from core.user_helpers import try_get_many
from core.views_utils import get_username


def _get_active_election(election_id: int, *, fields: list[str] | None = None) -> Election:
    """Load an active election by PK or raise Http404."""
    qs = Election.objects.active().filter(pk=election_id)
    # The tally (every round's totals) is large and few callers read it; those load it on first access.
    qs = qs.only(*fields) if fields else qs.defer("tally_result")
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


def _tally_round_marks(records: Iterable[Mapping[str, object]]) -> list[tuple[set[int], set[int]]]:
    """For each tally round record, in count order: who is elected and who is out of the count so far.

    A candidate leaves the count by elimination, by an exclusion group limit, or at the end of the count
    (`defeated_remaining`), and stays out in every later round, where the record still lists them at 0 votes.
    """
    marks: list[tuple[set[int], set[int]]] = []
    elected: set[int] = set()
    out: set[int] = set()
    for record in records:
        forced = record.get("forced_exclusions")
        elected.update(_candidate_ids(record.get("elected")))
        out.update(
            _candidate_ids([record.get("eliminated")]),
            _candidate_ids([fx.get("candidate_id") for fx in forced if isinstance(fx, dict)] if isinstance(forced, list) else []),
            _candidate_ids(record.get("defeated_remaining")),
        )
        marks.append((set(elected), set(out)))
    return marks


def _by_candidate_id(value: object) -> dict[int, str]:
    """A tally payload's ``{candidate id: decimal string}`` mapping, skipping malformed keys."""
    result: dict[int, str] = {}
    if isinstance(value, dict):
        for raw_id, number in value.items():
            try:
                result[int(raw_id)] = str(number)
            except (TypeError, ValueError):
                continue
    return result


def _tally_round_rows(
    payload: Mapping[str, object],
    *,
    elected_ids: set[int],
    eliminated_ids: set[int],
    candidate_username_by_id: Mapping[int, str],
) -> list[dict[str, object]]:
    """One row per candidate in a tally round, highest retained total first."""
    retained_totals = _by_candidate_id(payload.get("retained_totals"))
    retention_factors = _by_candidate_id(payload.get("retention_factors"))

    def sort_key(cid: int) -> tuple[Decimal, str]:
        try:
            retained = Decimal(retained_totals[cid])
        except InvalidOperation:
            retained = Decimal(0)
        return (retained, candidate_username_by_id.get(cid, str(cid)).lower())

    return [
        {
            "candidate_id": cid,
            "candidate_username": candidate_username_by_id.get(cid, ""),
            "retained_total": retained_totals[cid],
            "retention_factor": retention_factors.get(cid, ""),
            "is_elected": cid in elected_ids,
            "is_eliminated": cid in eliminated_ids,
        }
        for cid in sorted(retained_totals, key=sort_key, reverse=True)
    ]


def _tally_elected_ids(election: Election) -> tuple[list[int], int]:
    """Extract elected candidate IDs and empty seat count from tally results.

    Returns (elected_ids, empty_seats). Empty seats is 0 unless the
    election is in tallied status.
    """
    elected_ids = _candidate_ids((election.tally_result or {}).get("elected"))
    empty_seats = 0
    if election.status == Election.Status.tallied:
        empty_seats = election_count_config(election=election)["number_of_seats"] - len(elected_ids)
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


def _eligible_voter_usernames(*, election: Election, q: str) -> list[str]:
    """Usernames of the election's eligible voters containing ``q`` (case-insensitive)."""
    # Once an election has been started, the ElectionRoll is the source of
    # truth for who was eligible (it's a snapshot taken at credential issuance
    # and survives anonymization).  Fall back to computing from current
    # memberships only for drafts (no roll yet) or legacy elections started
    # before the roll migration.
    # election_id, not election: an unsaved election (pk None) simply has no roll.
    roll = ElectionRoll.objects.filter(election_id=election.pk)
    if roll.exists():
        return list(
            roll.filter(freeipa_username__icontains=q).order_by("freeipa_username").values_list("freeipa_username", flat=True)
        )
    q_lower = q.lower()
    return [
        voter.username
        for voter in elections_eligibility.eligible_voters_from_memberships(election=election)
        if q_lower in voter.username.lower()
    ]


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
    selected recipient), but only for someone on the election's electorate:
    otherwise any manager could read any user's name and email. Falls back to
    the logged-in user when omitted or not a voter.

    A new election's preview passes an unsaved Election (id 0 or None).
    """
    own_username = get_username(request) or "preview"
    username = own_username
    if preview_username and preview_username.lower() != own_username:
        try:
            on_electorate = preview_username.lower() in _eligible_voter_usernames(election=election, q="")
        except ElectionEligibilityError:
            # FreeIPA is unavailable: the electorate cannot be checked, so show the manager's own context.
            on_electorate = False
        if on_electorate:
            username = preview_username.lower()
    ctx = {
        **user_email_context(username=username),
        **election_committee_email_context(),
        **_election_email_context(election=election),
        # An unsaved election has no vote page yet; id 0 stands in so the URL can be shown.
        "vote_url": election_vote_url(election=Election(id=election.id or 0)),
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
    # A failed lookup keeps the stubs too, so election pages stay available during a FreeIPA outage.
    found = try_get_many(usernames)
    return {
        username: found.get(username.lower()) or FreeIPAUser(username, {"uid": [username], "memberof_group": []})
        for username in sorted(usernames)
    }


def _candidate_id_rows(candidate_username_by_id: Mapping[int, str]) -> list[dict[str, object]]:
    """The username-to-ID mapping voters paste into verify-ballot-hash.py, sorted by username."""
    return [
        {"id": candidate_id, "username": username}
        for candidate_id, username in sorted(candidate_username_by_id.items(), key=lambda row: row[1].lower())
    ]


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
