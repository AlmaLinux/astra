"""Who was a member when: the membership log replayed once per holder and category.

`build_membership_history` is the one source of every count of members, past and present. A holder's
memberships in a category are a sequence of terms; renewals and changes of type or level continue a
term. The replay is then checked against `Membership.objects.active()`, which decides the present.
"""

import datetime
import logging
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field

from core.membership import expiring_soon_cutoff
from core.membership_dues import effective_dues_usd
from core.membership_log_side_effects import TERM_ENDING_ACTIONS
from core.models import Membership, MembershipLog, MembershipRequest

logger = logging.getLogger(__name__)

# (holder, membership type category).
type TermKey = tuple[str, str]
# When a request was sent and decided (None: undecided).
type RequestSpan = tuple[datetime.datetime, datetime.datetime | None]


@dataclass(slots=True)
class Term:
    """An uninterrupted membership of one holder in one category."""

    started_at: datetime.datetime
    expires_at: datetime.datetime
    # (since when, membership type code), oldest first.
    levels: list[tuple[datetime.datetime, str]]
    category_id: str
    imported: bool = False
    ended_at: datetime.datetime | None = None
    terminated_early: bool = False
    # Earlier ends that an approval carried the term past.
    renewed_ends: list[datetime.datetime] = field(default_factory=list)
    # Open in the log, but no membership row is left: counted in the past only.
    without_row: bool = False

    def level_at(self, when: datetime.datetime) -> str:
        return next((code for since, code in reversed(self.levels) if since <= when), self.levels[0][1])

    def counted_at(self, when: datetime.datetime, *, now: datetime.datetime) -> bool:
        if self.without_row and when >= now:
            return False
        return self.started_at <= when and (self.ended_at is None or self.ended_at > when)


@dataclass(frozen=True, slots=True)
class CurrentMembership:
    """A membership in force, as `Membership.objects.active()` has it."""

    category_id: str
    type_code: str
    expires_at: datetime.datetime
    dues_usd: int
    standard_dues_usd: int
    renewal_pending: bool


@dataclass(frozen=True, slots=True)
class MembershipHistory:
    now: datetime.datetime
    terms: list[Term]
    current: list[CurrentMembership]


def _holder(username: str, organization_id: int | None, deleted_organization_id: int | None) -> str:
    # A deleted organization is followed through the id it had.
    return f"user:{username}" if username else f"org:{organization_id or deleted_organization_id}"


def _end_of(term: Term, requests: Collection[RequestSpan]) -> datetime.datetime | None:
    """When the term ends if nothing else happens; None while an undecided request holds it.

    A request sent before the term ran out keeps it in force until it is decided, as
    `Membership.objects.active()` does.
    """
    expires_at = term.expires_at
    holding = [decided for sent, decided in requests if sent < expires_at and (decided is None or decided > expires_at)]
    decisions = [decided for decided in holding if decided is not None]
    if len(decisions) < len(holding):
        return None
    return max([expires_at, *decisions])


def _replay(now: datetime.datetime) -> tuple[list[tuple[TermKey, Term]], dict[TermKey, Term]]:
    """Every term the log knows, oldest first per key, and the ones still open."""
    requested_at_by_request: dict[int, datetime.datetime] = {}
    for request_id, created_at in (
        MembershipLog.objects.filter(action=MembershipLog.Action.requested, membership_request__isnull=False)
        .order_by("created_at", "pk")
        .values_list("membership_request_id", "created_at")
    ):
        requested_at_by_request.setdefault(request_id, created_at)

    made_by_applicants = set(MembershipRequest.objects.made_by_applicants().values_list("pk", flat=True))
    requests: dict[TermKey, list[RequestSpan]] = defaultdict(list)
    requests_by_id: dict[int, RequestSpan] = {}
    for membership_request in MembershipRequest.objects.select_related("membership_type"):
        # `requested_at` is backdated by imports; the log keeps when the request really arrived.
        sent_at = requested_at_by_request.get(membership_request.pk, membership_request.requested_at)
        decided_at = None
        if membership_request.status not in MembershipRequest.OPEN_STATUSES:
            decided_at = membership_request.decided_at or sent_at
        key = (
            _holder(
                membership_request.requested_username,
                membership_request.requested_organization_id,
                membership_request.deleted_organization_id,
            ),
            membership_request.membership_type.category_id,
        )
        requests[key].append((sent_at, decided_at))
        requests_by_id[membership_request.pk] = (sent_at, membership_request.decided_at)

    events: list[tuple[datetime.datetime, int, bool, MembershipLog]] = []
    for log in MembershipLog.objects.filter(
        action__in=[
            MembershipLog.Action.approved,
            MembershipLog.Action.expiry_changed,
            MembershipLog.Action.dues_changed,
            *TERM_ENDING_ACTIONS,
        ]
    ).select_related("membership_type"):
        happened_at = log.created_at
        imported = log.import_batch_id is not None
        request = requests_by_id.get(log.membership_request_id) if log.membership_request_id else None
        if log.action == MembershipLog.Action.approved and request is not None:
            # Imports and start date corrections backdate the approval log, never the decision.
            sent_at, decided_at = request
            imported = log.membership_request_id not in made_by_applicants
            happened_at = sent_at if imported else decided_at or happened_at
        events.append((min(happened_at, now), log.pk, imported, log))

    terms: list[tuple[TermKey, Term]] = []
    open_terms: dict[TermKey, Term] = {}
    for happened_at, _log_id, imported, log in sorted(events, key=lambda event: event[:2]):
        key = (
            _holder(log.target_username, log.target_organization_id, log.deleted_organization_id),
            log.membership_type.category_id,
        )
        term = open_terms.get(key)
        type_code = log.membership_type_id

        if log.action == MembershipLog.Action.approved:
            if term is not None:
                ends_at = _end_of(term, requests[key])
                if ends_at is not None and ends_at < happened_at:
                    term.ended_at = ends_at
                    term = None
            if term is None:
                term = open_terms[key] = Term(
                    started_at=happened_at,
                    expires_at=log.expires_at,
                    levels=[(happened_at, type_code)],
                    category_id=key[1],
                    imported=imported,
                )
                terms.append((key, term))
                continue
            same_type = term.levels[-1][1] == type_code
            # Another type long before the end replaces the end; anything else renews at it.
            if log.expires_at > term.expires_at and (
                same_type or term.expires_at <= expiring_soon_cutoff(now=happened_at)
            ):
                term.renewed_ends.append(term.expires_at)
            if not same_type:
                term.levels.append((happened_at, type_code))
            term.expires_at = log.expires_at
        elif log.action in TERM_ENDING_ACTIONS:
            # Ending another type of the category leaves the held one alone, as the side effects do.
            if term is None or term.levels[-1][1] != type_code:
                continue
            ends_at = _end_of(term, requests[key])
            ran_out = ends_at is not None and ends_at <= happened_at
            term.ended_at = ends_at if ran_out else happened_at
            term.terminated_early = log.action == MembershipLog.Action.terminated and term.ended_at < term.expires_at
            del open_terms[key]
        elif log.expires_at is None:
            continue
        elif term is None:
            if log.expires_at > happened_at:
                term = open_terms[key] = Term(
                    started_at=happened_at,
                    expires_at=log.expires_at,
                    levels=[(happened_at, type_code)],
                    category_id=key[1],
                )
                terms.append((key, term))
        elif log.expires_at != term.expires_at:
            if log.expires_at <= term.started_at:
                # Dated to before it began here: it was never in force.
                term.ended_at = term.started_at
                del open_terms[key]
                continue
            # An expiry moved into the past ends the term now, not back then.
            term.expires_at = max(log.expires_at, happened_at)
            term.renewed_ends = [end for end in term.renewed_ends if end < log.expires_at]

    for key, term in list(open_terms.items()):
        ends_at = _end_of(term, requests[key])
        if ends_at is not None and ends_at <= now:
            term.ended_at = ends_at
            del open_terms[key]

    return terms, open_terms


def build_membership_history(*, now: datetime.datetime) -> MembershipHistory:
    """The replayed terms, with the present corrected to what is in force where they disagree."""
    terms, open_terms = _replay(now)
    last_terms = dict(terms)
    current: list[CurrentMembership] = []
    unknown_to_history = 0
    for row in Membership.objects.active(at=now).with_renewal_pending().select_related("membership_type"):
        key = (_holder(row.target_username, row.target_organization_id, None), row.membership_type.category_id)
        type_code = row.membership_type_id
        current.append(
            CurrentMembership(
                category_id=key[1],
                type_code=type_code,
                expires_at=row.expires_at,
                dues_usd=effective_dues_usd(row),
                standard_dues_usd=row.membership_type.annual_dues_usd,
                renewal_pending=row.renewal_pending,
            )
        )

        term = open_terms.pop(key, None)
        if term is None or term.levels[-1][1] != type_code:
            unknown_to_history += 1
        if term is None:
            last = last_terms.get(key)
            if last is not None and not last.terminated_early and last.expires_at == row.expires_at:
                # Held by a request sent after it ran out: it never left.
                term = last
                term.ended_at = None
            else:
                started_at = min(row.created_at, now)
                if last is not None and last.ended_at is not None:
                    # One membership per category at a time.
                    started_at = max(started_at, last.ended_at)
                term = Term(
                    started_at=started_at,
                    expires_at=row.expires_at,
                    levels=[(started_at, type_code)],
                    category_id=key[1],
                )
                terms.append((key, term))
        term.levels[-1] = (term.levels[-1][0], type_code)
        term.expires_at = row.expires_at

    for term in open_terms.values():
        term.without_row = True
    if open_terms or unknown_to_history:
        logger.warning(
            "Membership history disagrees with the memberships in force: "
            "%d open in the history only, %d in force that the history does not have so",
            len(open_terms),
            unknown_to_history,
        )

    return MembershipHistory(
        now=now,
        # A term closed where it opened was never in force.
        terms=[term for _key, term in terms if term.ended_at is None or term.ended_at > term.started_at],
        current=current,
    )
