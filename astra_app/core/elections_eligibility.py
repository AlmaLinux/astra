import datetime
import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Literal, TypedDict

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from core.election_nominators import organization_nominator_identifier, parse_nominator_identifier
from core.freeipa.exceptions import FreeIPAMisconfiguredError, FreeIPAUnavailableError
from core.freeipa.group import FreeIPAGroup, get_freeipa_group_for_elections
from core.freeipa_directory import snapshot_freeipa_users
from core.models import Election, Membership

FREEIPA_UNAVAILABLE_MESSAGE = "FreeIPA is currently unavailable. Try again later."
COMMITTEE_GROUP_MISSING_MESSAGE = (
    "Election committee group is not available in FreeIPA. Contact an administrator."
)
ELIGIBLE_GROUP_MISSING_MESSAGE = "Eligible voters group is not available in FreeIPA. Contact an administrator."

logger = logging.getLogger(__name__)

_ELIGIBILITY_FACTS_CACHE_TTL_SECONDS = 30
# Marker and facts keys are written via separate cache.set calls. Under cache
# eviction pressure, one may outlive the other, so stale facts can persist for
# at most one additional TTL window after a state transition.
_ELIGIBILITY_FACTS_CACHEABLE_STATES = {Election.Status.draft, Election.Status.open}


class ElectionEligibilityError(RuntimeError):
    def __init__(self, message: str, *, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class EligibleVoter:
    username: str
    weight: int


@dataclass(frozen=True)
class CandidateValidationResult:
    eligible_candidates: set[str]
    eligible_nominators: set[str]
    disqualified_candidates: set[str]
    disqualified_nominators: set[str]
    ineligible_candidates: set[str]
    ineligible_nominators: set[str]


@dataclass(frozen=True)
class EligibilityFacts:
    """What a user's vote-bearing memberships (at least one) mean for an election."""

    weight: int
    # When the earliest of those memberships started.
    term_start_at: datetime.datetime
    has_active_vote_eligible_at_reference: bool


@dataclass(frozen=True)
class VoteWeightLine:
    """A single membership contributing to a voter's weight."""

    membership_type_name: str
    # The represented organization's name; "" for the voter's own membership.
    org_name: str
    votes: int


def _election_reference_datetime(*, election: Election) -> datetime.datetime:
    reference_datetime = election.start_datetime
    if election.status == Election.Status.draft:
        reference_datetime = max(election.start_datetime, timezone.now())
    return reference_datetime


def _utc_date(value: datetime.datetime) -> datetime.date:
    """The UTC calendar day: eligibility counts UTC days, whatever timezone a viewer has active."""
    return value.astimezone(datetime.UTC).date()


def _membership_age_cutoff(*, reference_datetime: datetime.datetime) -> datetime.datetime:
    """Return midnight UTC on the last eligible membership-start date."""
    cutoff_date = _utc_date(reference_datetime) - datetime.timedelta(
        days=int(settings.ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS)
    )
    return datetime.datetime.combine(cutoff_date, datetime.time.min, tzinfo=datetime.UTC)


def _membership_is_old_enough(*, created_at: datetime.datetime | None, cutoff: datetime.datetime) -> bool:
    if created_at is None:
        return False

    created_at_utc_day = datetime.datetime.combine(_utc_date(created_at), datetime.time.min, tzinfo=datetime.UTC)
    return created_at_utc_day <= cutoff


def _in_force_at(membership: Membership, *, reference_datetime: datetime.datetime) -> bool:
    """Unexpired at the reference time, or lapsed with a renewal request still undecided.

    A first-ever request has no membership row, so it never makes anyone eligible.
    """
    return membership.expires_at > reference_datetime or membership.renewal_pending


def _counts_at(membership: Membership, *, reference_datetime: datetime.datetime, cutoff: datetime.datetime) -> bool:
    """Whether a vote-bearing membership contributes its votes to an election at this reference time."""
    return _in_force_at(membership, reference_datetime=reference_datetime) and _membership_is_old_enough(
        created_at=membership.created_at,
        cutoff=cutoff,
    )


def _vote_bearing_memberships(*, username: str | None = None) -> Iterator[tuple[str, Membership]]:
    """Yield ``(voter username, membership)`` for every membership whose type carries votes.

    Individual memberships vote through their member and organization memberships through the
    organization's representative, so a representative's username may be "" (none set).
    Individual memberships come first; each group is in display order. ``username`` limits
    the result to one voter.
    """
    memberships = (
        Membership.objects.with_renewal_pending()
        .select_related("membership_type", "target_organization")
        .filter(membership_type__enabled=True, membership_type__votes__gt=0)
        .order_by(
            "membership_type__category__sort_order",
            "membership_type__sort_order",
            "membership_type__code",
            "pk",
        )
    )
    individual = memberships.filter(membership_type__category__is_individual=True).exclude(target_username="")
    organization = memberships.filter(
        target_organization__isnull=False,
        membership_type__category__is_organization=True,
    )
    if username is not None:
        individual = individual.filter(target_username=username)
        organization = organization.filter(target_organization__representative=username)

    for membership in individual:
        yield membership.target_username, membership
    for membership in organization:
        yield membership.target_organization.representative, membership


def has_vote_bearing_membership_in_force(*, username: str) -> bool:
    """Whether the user holds a vote-bearing membership now, as the election rolls count them."""
    now = timezone.now()
    return any(
        _in_force_at(membership, reference_datetime=now)
        for _voter, membership in _vote_bearing_memberships(username=username)
    )


def _eligibility_facts_cache_key(*, election_id: int, election_state: str) -> str:
    return f"election_eligibility_facts:v1:election:{election_id}:state:{election_state}"


def _eligibility_facts_state_cache_key(*, election_id: int) -> str:
    return f"election_eligibility_facts:v1:election:{election_id}:state_marker"


def _compute_eligibility_facts_by_username(*, election: Election) -> dict[str, EligibilityFacts]:
    reference_datetime = _election_reference_datetime(election=election)
    cutoff = _membership_age_cutoff(reference_datetime=reference_datetime)

    weights_by_username: dict[str, int] = {}
    term_start_by_username: dict[str, datetime.datetime] = {}
    has_active_vote_eligible_at_reference: set[str] = set()

    for username, membership in _vote_bearing_memberships():
        if not username:
            continue

        start_at = membership.created_at
        if username not in term_start_by_username or start_at < term_start_by_username[username]:
            term_start_by_username[username] = start_at

        if _in_force_at(membership, reference_datetime=reference_datetime):
            has_active_vote_eligible_at_reference.add(username)

        if _counts_at(membership, reference_datetime=reference_datetime, cutoff=cutoff):
            weights_by_username[username] = weights_by_username.get(username, 0) + membership.membership_type.votes

    return {
        username: EligibilityFacts(
            weight=weights_by_username.get(username, 0),
            term_start_at=term_start_at,
            has_active_vote_eligible_at_reference=username in has_active_vote_eligible_at_reference,
        )
        for username, term_start_at in term_start_by_username.items()
    }


def _eligibility_facts_by_username(
    *,
    election: Election,
    require_fresh: bool = False,
) -> dict[str, EligibilityFacts]:
    election_state = str(election.status)
    state_marker_key = _eligibility_facts_state_cache_key(election_id=election.id)
    previous_state = cache.get(state_marker_key)
    if isinstance(previous_state, str) and previous_state and previous_state != election_state:
        cache.delete(
            _eligibility_facts_cache_key(
                election_id=election.id,
                election_state=previous_state,
            )
        )

    if election_state not in _ELIGIBILITY_FACTS_CACHEABLE_STATES:
        cache.delete(state_marker_key)
        return _compute_eligibility_facts_by_username(election=election)

    cache_key = _eligibility_facts_cache_key(
        election_id=election.id,
        election_state=election_state,
    )
    # The facts depend on the start date, which an unsaved preview (id None, shared key) or an edited
    # draft changes without changing the key; an entry only serves the start date it was built for.
    cached = None if require_fresh else cache.get(cache_key)
    if isinstance(cached, tuple) and cached[0] == election.start_datetime:
        return cached[1]

    facts = _compute_eligibility_facts_by_username(election=election)
    cache.set(cache_key, (election.start_datetime, facts), timeout=_ELIGIBILITY_FACTS_CACHE_TTL_SECONDS)
    cache.set(state_marker_key, election_state, timeout=_ELIGIBILITY_FACTS_CACHE_TTL_SECONDS)
    return facts


def _raise_unavailable(exc: Exception) -> None:
    raise ElectionEligibilityError(FREEIPA_UNAVAILABLE_MESSAGE, status_code=503) from exc


def _raise_misconfigured(message: str, exc: Exception | None = None) -> None:
    if exc is None:
        raise ElectionEligibilityError(message, status_code=400)
    raise ElectionEligibilityError(message, status_code=400) from exc


def _get_required_group(*, group_cn: str, require_fresh: bool, missing_message: str) -> FreeIPAGroup:
    try:
        return get_freeipa_group_for_elections(cn=group_cn, require_fresh=require_fresh)
    except FreeIPAUnavailableError as exc:
        _raise_unavailable(exc)
    except FreeIPAMisconfiguredError as exc:
        _raise_misconfigured(missing_message, exc)


def _freeipa_group_recursive_member_usernames(
    *,
    group_cn: str,
    require_fresh: bool,
    missing_message: str,
) -> set[str]:
    if not group_cn:
        return set()

    seen_groups: set[str] = set()
    members: set[str] = set()
    pending: list[str] = [group_cn]

    while pending:
        cn = pending.pop()
        cn_key = cn.lower()
        if cn_key in seen_groups:
            continue
        seen_groups.add(cn_key)

        group = _get_required_group(group_cn=cn, require_fresh=require_fresh, missing_message=missing_message)
        members.update(username.lower() for username in group.members)
        pending.extend(group.member_groups)

    return members


def eligible_voters_from_memberships(
    *,
    election: Election,
    eligible_group_cn: str | None = None,
    require_fresh: bool = False,
) -> list[EligibleVoter]:
    facts_by_username = _eligibility_facts_by_username(election=election, require_fresh=require_fresh)
    eligible = [
        EligibleVoter(username=username, weight=facts.weight)
        for username, facts in sorted(facts_by_username.items())
        if facts.weight > 0
    ]

    group_cn = (election.eligible_group_cn if eligible_group_cn is None else eligible_group_cn).strip()
    if not group_cn:
        return eligible

    eligible_usernames = _freeipa_group_recursive_member_usernames(
        group_cn=group_cn,
        require_fresh=require_fresh,
        missing_message=ELIGIBLE_GROUP_MISSING_MESSAGE,
    )
    if not eligible_usernames:
        return []

    return [v for v in eligible if v.username.lower() in eligible_usernames]


def vote_weight_breakdown_for_username(*, election: Election, username: str) -> list[VoteWeightLine]:
    """Return per-membership vote weight breakdown for the given username.

    Applies the same eligibility criteria as canonical vote weight computation:
    membership must be active at the election reference datetime and at least
    ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS old.

    Returns individual memberships before organization memberships and includes
    only memberships that contribute votes.
    """
    if not username:
        return []

    reference_datetime = _election_reference_datetime(election=election)
    cutoff = _membership_age_cutoff(reference_datetime=reference_datetime)

    return [
        VoteWeightLine(
            membership_type_name=membership.membership_type.name,
            org_name=membership.target_organization.name if membership.target_organization is not None else "",
            votes=membership.membership_type.votes,
        )
        for _username, membership in _vote_bearing_memberships(username=username)
        if _counts_at(membership, reference_datetime=reference_datetime, cutoff=cutoff)
    ]


def election_committee_disqualification(
    *,
    candidate_usernames: Iterable[str],
    nominator_usernames: Iterable[str],
    require_fresh: bool = False,
) -> tuple[set[str], set[str]]:
    committee_group = settings.FREEIPA_ELECTION_COMMITTEE_GROUP
    if not committee_group:
        _raise_misconfigured(COMMITTEE_GROUP_MISSING_MESSAGE)

    committee_usernames = _freeipa_group_recursive_member_usernames(
        group_cn=committee_group,
        require_fresh=require_fresh,
        missing_message=COMMITTEE_GROUP_MISSING_MESSAGE,
    )
    if not committee_usernames:
        return set(), set()

    candidate_conflicts = {username for username in candidate_usernames if username.lower() in committee_usernames}
    nominator_conflicts = {username for username in nominator_usernames if username.lower() in committee_usernames}

    return candidate_conflicts, nominator_conflicts


def eligible_candidate_usernames(
    *,
    election: Election,
    eligible_group_cn: str | None = None,
    require_fresh: bool = False,
) -> set[str]:
    eligible_voters = eligible_voters_from_memberships(
        election=election,
        eligible_group_cn=eligible_group_cn,
        require_fresh=require_fresh,
    )
    if not eligible_voters:
        return set()

    disqualified_candidates, _disqualified_nominators = election_committee_disqualification(
        candidate_usernames=(voter.username for voter in eligible_voters),
        nominator_usernames=(),
        require_fresh=require_fresh,
    )
    disqualified_lower = {username.lower() for username in disqualified_candidates}
    return {
        voter.username
        for voter in eligible_voters
        if voter.username.lower() not in disqualified_lower
    }


def eligible_nominator_usernames(*, election: Election, require_fresh: bool = False) -> set[str]:
    return eligible_candidate_usernames(
        election=election,
        eligible_group_cn="",
        require_fresh=require_fresh,
    )


def eligible_nominator_organization_ids(*, election: Election, require_fresh: bool = False) -> set[int]:
    reference_datetime = _election_reference_datetime(election=election)
    cutoff = _membership_age_cutoff(reference_datetime=reference_datetime)

    # Organizations nominate in their own right, whether or not a representative is set.
    return {
        membership.target_organization_id
        for _username, membership in _vote_bearing_memberships()
        if membership.target_organization_id is not None
        and _counts_at(membership, reference_datetime=reference_datetime, cutoff=cutoff)
    }


def validate_candidates_for_election(
    *,
    election: Election,
    candidate_usernames: Iterable[str],
    nominator_usernames: Iterable[str],
    eligible_group_cn: str | None = None,
    require_fresh: bool = False,
) -> CandidateValidationResult:
    candidates = list(candidate_usernames)
    nominators = list(nominator_usernames)

    user_nominators: list[str] = []
    for nominator in nominators:
        parsed = parse_nominator_identifier(nominator)
        if parsed.organization_id is not None:
            continue
        if parsed.username:
            user_nominators.append(parsed.username)

    eligible_candidates = eligible_candidate_usernames(
        election=election,
        eligible_group_cn=eligible_group_cn,
        require_fresh=require_fresh,
    )
    eligible_user_nominators = eligible_nominator_usernames(
        election=election,
        require_fresh=require_fresh,
    )
    eligible_org_nominator_ids = eligible_nominator_organization_ids(
        election=election,
        require_fresh=require_fresh,
    )
    eligible_org_nominators = {
        organization_nominator_identifier(organization_id=organization_id)
        for organization_id in eligible_org_nominator_ids
    }
    eligible_nominators = eligible_user_nominators | eligible_org_nominators

    disqualified_candidates, disqualified_nominators = election_committee_disqualification(
        candidate_usernames=candidates,
        nominator_usernames=user_nominators,
        require_fresh=require_fresh,
    )

    ineligible_candidates = {u for u in candidates if u not in eligible_candidates}
    ineligible_nominators = {u for u in nominators if u not in eligible_nominators}

    return CandidateValidationResult(
        eligible_candidates=eligible_candidates,
        eligible_nominators=eligible_nominators,
        disqualified_candidates=disqualified_candidates,
        disqualified_nominators=disqualified_nominators,
        ineligible_candidates=ineligible_candidates,
        ineligible_nominators=ineligible_nominators,
    )


class IneligibleVoter(TypedDict):
    username: str
    reason: Literal["no_membership", "expired", "too_new"]
    # ISO date, or "Unknown" without a vote-bearing term.
    term_start_date: str
    election_start_date: str
    # "" when unknown or not applicable.
    days_at_start: int | Literal[""]
    days_short: int | Literal[""]


def ineligible_voters_with_reasons(*, election: Election) -> list[IneligibleVoter]:
    """Compute the sorted list of ineligible voters with structured reason data.

    Reason values:
    - "no_membership": user has no vote-bearing membership/sponsorship at all
    - "expired": membership/sponsorship expired before the reference datetime
    - "too_new": membership/sponsorship is too recent to meet the minimum age
    """
    reference_datetime = _election_reference_datetime(election=election)
    facts_by_username = _eligibility_facts_by_username(election=election)

    # Determine the electorate: group members if eligible_group_cn is set, else all FreeIPA users.
    group_cn = election.eligible_group_cn
    if group_cn:
        electorate = _freeipa_group_recursive_member_usernames(
            group_cn=group_cn,
            require_fresh=False,
            missing_message=ELIGIBLE_GROUP_MISSING_MESSAGE,
        )
    else:
        electorate = {u.username.lower() for u in snapshot_freeipa_users() if u.username}

    min_age_days = int(settings.ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS)
    election_start_day = _utc_date(election.start_datetime)
    reference_day = _utc_date(reference_datetime)

    result: list[IneligibleVoter] = []
    for username in sorted(electorate):
        facts = facts_by_username.get(username)
        if facts is not None and facts.weight > 0:
            continue

        term_start_date: str = "Unknown"
        days_at_start: int | Literal[""] = ""
        days_short: int | Literal[""] = ""

        reason: Literal["no_membership", "expired", "too_new"]
        if facts is None:
            reason = "no_membership"
        else:
            term_start_day = _utc_date(facts.term_start_at)
            term_start_date = term_start_day.isoformat()
            days_at_start = (election_start_day - term_start_day).days
            if not facts.has_active_vote_eligible_at_reference:
                reason = "expired"
            else:
                reason = "too_new"
                days_short = max(0, min_age_days - (reference_day - term_start_day).days)

        result.append(
            {
                "username": username,
                "reason": reason,
                "term_start_date": term_start_date,
                "election_start_date": election_start_day.isoformat(),
                "days_at_start": days_at_start,
                "days_short": days_short,
            }
        )

    return result
