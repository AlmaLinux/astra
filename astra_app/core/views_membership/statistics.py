"""The statistics page, and its data: today, renewals, a period, and the accounts.

All of it in UTC. The counts of members come from `core.membership_history`; the figures on
requests cover only what somebody sent (`MembershipRequest.objects.made_by_applicants`), not
what CSV imports and grants by hand made.
"""

import datetime
import logging
import math
import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest, HttpResponse, JsonResponse, QueryDict
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe

from core.country_codes import country_code_status_from_user_data
from core.freeipa.agreement import FreeIPAFASAgreement
from core.freeipa.exceptions import FreeIPAUnavailableError
from core.freeipa.user import FreeIPAUser
from core.membership import (
    expiring_soon_cutoff,
    requests_not_known_gone,
    visible_committee_membership_requests,
)
from core.membership_constants import MembershipCategoryCode
from core.membership_history import MembershipHistory, Term, build_membership_history
from core.membership_request_queue import load_section_users
from core.models import Membership, MembershipLog, MembershipRequest, MembershipType
from core.permissions import (
    MEMBERSHIP_PERMISSIONS,
    json_permission_required_any,
    page_permission_required_any,
)
from core.views_utils import json_error, json_get_only

logger = logging.getLogger(__name__)

_CACHE_SECONDS = 300
_WAITING_LONG_DAYS = 14
_DECIDED_STATUSES = {
    MembershipRequest.Status.approved: "approved",
    MembershipRequest.Status.rejected: "rejected",
    MembershipRequest.Status.ignored: "ignored",
    MembershipRequest.Status.rescinded: "withdrawn",
}
_TIMED_STATUSES = (
    MembershipRequest.Status.approved,
    MembershipRequest.Status.rejected,
    MembershipRequest.Status.ignored,
)
_PERIOD_PRESETS = ("90", "365", "all")


@dataclass(frozen=True, slots=True)
class _Request:
    """A request somebody made, as the figures on requests count it."""

    status: str
    received_at: datetime.datetime
    decided_at: datetime.datetime | None
    # Time spent waiting for the applicant's answer; None if never on hold.
    on_hold: datetime.timedelta | None


@dataclass(frozen=True, slots=True)
class _Snapshot:
    history: MembershipHistory
    requests: list[_Request]
    # Every sponsorship level: (code, name, standard dues), in its sort order.
    levels: list[tuple[str, str, int]]


@require_safe
@page_permission_required_any(MEMBERSHIP_PERMISSIONS)
def membership_stats(request: HttpRequest) -> HttpResponse:
    return render(request, "core/membership_stats.html")


def _time_on_hold(
    logs: Iterable[tuple[str, datetime.datetime]], *, decided_at: datetime.datetime | None
) -> datetime.timedelta | None:
    total: datetime.timedelta | None = None
    held_since: datetime.datetime | None = None
    for action, at in logs:
        if action == MembershipLog.Action.on_hold:
            held_since = held_since or at
        elif held_since is not None:
            total = (total or datetime.timedelta()) + (at - held_since)
            held_since = None
    if held_since is not None and decided_at is not None:
        total = (total or datetime.timedelta()) + (decided_at - held_since)
    return total


def _load_requests() -> list[_Request]:
    hold_logs: dict[int, list[tuple[str, datetime.datetime]]] = defaultdict(list)
    for request_id, action, created_at in (
        MembershipLog.objects.filter(
            action__in=[MembershipLog.Action.on_hold, MembershipLog.Action.resubmitted],
            membership_request__isnull=False,
        )
        .order_by("created_at", "pk")
        .values_list("membership_request_id", "action", "created_at")
    ):
        hold_logs[request_id].append((action, created_at))

    return [
        _Request(
            status=status,
            received_at=received_at,
            decided_at=decided_at,
            on_hold=_time_on_hold(hold_logs.get(pk, []), decided_at=decided_at),
        )
        for pk, status, received_at, decided_at in MembershipRequest.objects.made_by_applicants().values_list(
            "pk", "status", "received_at", "decided_at"
        )
    ]


def _snapshot() -> _Snapshot:
    """What all but the accounts are computed from, so they agree with each other while cached."""
    now = timezone.now()

    def build() -> _Snapshot:
        return _Snapshot(
            history=build_membership_history(now=now),
            requests=_load_requests(),
            levels=list(
                MembershipType.objects.filter(category_id=MembershipCategoryCode.sponsorship)
                .order_by("sort_order", "code")
                .values_list("code", "name", "annual_dues_usd")
            ),
        )

    # The day is in the key: a period may end today, which yesterday's snapshot does not reach.
    return cache.get_or_set(
        f"membership_stats:snapshot:v1:{now.astimezone(datetime.UTC).date()}", build, timeout=_CACHE_SECONDS
    )


def _today_utc(now: datetime.datetime) -> datetime.date:
    return now.astimezone(datetime.UTC).date()


def _midnight(day: datetime.date) -> datetime.datetime:
    return datetime.datetime.combine(day, datetime.time.min, tzinfo=datetime.UTC)


def _member_counts(history: MembershipHistory, *, at: datetime.datetime) -> tuple[Counter[str], Counter[str]]:
    """Members by category, and by membership type."""
    counted = [term for term in history.terms if term.counted_at(at, now=history.now)]
    return Counter(term.category_id for term in counted), Counter(term.level_at(at) for term in counted)


def _waiting_requests(status: str) -> list[MembershipRequest]:
    """The requests the committee's queue of *status* lists."""
    requests = list(MembershipRequest.objects.select_related("requested_organization").filter(status=status))
    users = load_section_users(requests, status=status, include_rows=False)
    if users is None:
        logger.error("Statistics counts waiting requests without FreeIPA")
        return list(requests_not_known_gone().filter(status=status))
    return visible_committee_membership_requests(requests, live_usernames=users)


def _waiting_payloads(now: datetime.datetime) -> tuple[dict[str, object], dict[str, object]]:
    """Read on every request, not cached: the tiles must agree with the queue they link to."""
    today = _today_utc(now)

    def days_since(since: datetime.datetime) -> int:
        return max((today - _today_utc(since)).days, 0)

    pending = _waiting_requests(MembershipRequest.Status.pending)
    answered_at: dict[int, datetime.datetime] = dict(
        MembershipLog.objects.filter(
            action=MembershipLog.Action.resubmitted, membership_request__in=[request.pk for request in pending]
        )
        .order_by("created_at", "pk")
        .values_list("membership_request_id", "created_at")
    )
    pending_days = [days_since(answered_at.get(request.pk, request.requested_at)) for request in pending]
    on_hold_days = sorted(
        days_since(request.on_hold_at or request.requested_at)
        for request in _waiting_requests(MembershipRequest.Status.on_hold)
    )
    return (
        {
            "count": len(pending_days),
            "over_14_days": sum(days > _WAITING_LONG_DAYS for days in pending_days),
            "oldest_days": max(pending_days, default=None),
        },
        {"count": len(on_hold_days), "days": on_hold_days},
    )


def _sponsorships_payload(snapshot: _Snapshot, *, ending_by: datetime.datetime) -> dict[str, object]:
    sponsors = [
        membership
        for membership in snapshot.history.current
        if membership.category_id == MembershipCategoryCode.sponsorship
    ]
    levels: list[dict[str, object]] = []
    for code, name, _standard_dues in sorted(snapshot.levels, key=lambda level: -level[2]):
        held = [membership for membership in sponsors if membership.type_code == code]
        if not held:
            continue
        ending = [membership for membership in held if membership.expires_at <= ending_by]
        levels.append(
            {
                "code": code,
                "name": name,
                "count": len(held),
                "dues_usd": sum(membership.dues_usd for membership in held),
                "ending_soon_count": len(ending),
                "ending_soon_dues_usd": sum(membership.dues_usd for membership in ending),
            }
        )
    reductions = [
        membership.standard_dues_usd - membership.dues_usd
        for membership in sponsors
        if membership.dues_usd < membership.standard_dues_usd
    ]
    return {"levels": levels, "reduced_count": len(reductions), "reduced_by_usd": sum(reductions)}


@json_get_only
@json_permission_required_any(MEMBERSHIP_PERMISSIONS)
def stats_membership_today_api(request: HttpRequest) -> HttpResponse:
    snapshot = _snapshot()
    history = snapshot.history
    ending_by = expiring_soon_cutoff(now=history.now)
    ending = [membership for membership in history.current if membership.expires_at <= ending_by]
    pending, on_hold = _waiting_payloads(timezone.now())
    return JsonResponse(
        {
            "members": {
                "total": _member_counts(history, at=history.now)[0].total(),
                "total_30_days_ago": _member_counts(history, at=history.now - datetime.timedelta(days=30))[0].total(),
            },
            "waiting_for_committee": pending,
            "waiting_for_applicant": on_hold,
            "ending_soon": {
                "days": settings.MEMBERSHIP_EXPIRING_SOON_DAYS,
                "count": len(ending),
                "renewal_requested": sum(membership.renewal_pending for membership in ending),
            },
            "sponsorships": _sponsorships_payload(snapshot, ending_by=ending_by),
        }
    )


def _usual_decisions_per_month(requests: Collection[_Request], *, today: datetime.date) -> int | None:
    """The median of the last 12 complete months since the first request; None with fewer than 3."""
    if not requests:
        return None
    this_month = today.replace(day=1)
    month = max(
        _today_utc(min(request.received_at for request in requests)).replace(day=1),
        this_month - relativedelta(months=12),
    )
    decided = Counter(
        _today_utc(request.decided_at).replace(day=1)
        for request in requests
        if request.decided_at is not None and request.status in _DECIDED_STATUSES
    )
    counts: list[int] = []
    while month < this_month:
        counts.append(decided[month])
        month += relativedelta(months=1)
    if len(counts) < 3:
        return None
    return math.floor(statistics.median(counts) + 0.5)


def _term_ends(history: MembershipHistory) -> list[tuple[datetime.datetime, str]]:
    """Every end by expiry, past or coming, and what became of it."""
    ends: list[tuple[datetime.datetime, str]] = []
    for term in history.terms:
        ends.extend((end, "renewed") for end in term.renewed_ends)
        if term.ended_at is not None and not term.terminated_early:
            ends.append((term.expires_at, "ended"))
    ends.extend(
        (membership.expires_at, "asked" if membership.renewal_pending else "not_yet") for membership in history.current
    )
    return ends


@json_get_only
@json_permission_required_any(MEMBERSHIP_PERMISSIONS)
def stats_membership_renewals_api(request: HttpRequest) -> HttpResponse:
    snapshot = _snapshot()
    now = snapshot.history.now
    today = _today_utc(now)
    this_month = today.replace(day=1)
    ends = _term_ends(snapshot.history)

    first_month = this_month
    if ends:
        earliest = _today_utc(min(end for end, _state in ends)).replace(day=1)
        first_month = max(this_month - relativedelta(months=3), earliest)
    months = [first_month + relativedelta(months=offset) for offset in range(12)]
    by_month = Counter((_today_utc(end).replace(day=1), state) for end, state in ends)
    ran_out = [(end, state) for end, state in ends if end <= now and _today_utc(end) >= first_month]
    ran_out_states = Counter(state for _end, state in ran_out)

    year_ago = today - datetime.timedelta(days=364)
    received = [_today_utc(request.received_at) for request in snapshot.requests]
    covered_since = max(min(received), year_ago) if received else None

    return JsonResponse(
        {
            # The server's UTC day, the last one the period API accepts. The snapshot is cached
            # per day, so this is never behind it.
            "today": today.isoformat(),
            "months": [
                {
                    "month": f"{month:%Y-%m}",
                    **{state: by_month[month, state] for state in ("renewed", "ended", "asked", "not_yet")},
                }
                for month in months
            ],
            # Ends that have passed, from the first month on.
            "ran_out": {
                **{state: ran_out_states[state] for state in ("renewed", "ended", "asked")},
                "asked_months": sorted({f"{_today_utc(end):%Y-%m}" for end, state in ran_out if state == "asked"}),
            },
            "expiring_soon_days": settings.MEMBERSHIP_EXPIRING_SOON_DAYS,
            "usual_decisions_per_month": _usual_decisions_per_month(snapshot.requests, today=today),
            "received_last_year": {
                "requests": sum(day >= year_ago for day in received),
                "days": 0 if covered_since is None else (today - covered_since).days + 1,
            },
        }
    )


def _parse_period(params: QueryDict, *, today: datetime.date) -> tuple[str, datetime.date | None, datetime.date]:
    """(preset or "", start if custom, end); raises ValueError on anything else."""
    days = params.get("days")
    bounds = (params.get("from"), params.get("to"))
    if bounds == (None, None):
        preset = "365" if days is None else days
        if preset not in _PERIOD_PRESETS:
            raise ValueError("Invalid days parameter.")
        return preset, None, today

    # `date.fromisoformat` alone also reads week dates and dates without dashes.
    if days is not None or not all(value and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) for value in bounds):
        raise ValueError("Give either days, or from and to as YYYY-MM-DD.")
    start, end = (datetime.date.fromisoformat(value) for value in bounds if value)
    if not start <= end <= today:
        raise ValueError("The period must not end before it starts or after today.")
    return "", start, end


def _resolve_start(
    preset: str, start: datetime.date | None, *, end: datetime.date, first: datetime.date | None
) -> datetime.date:
    if preset == "90":
        start = end - datetime.timedelta(days=89)
    elif preset == "365":
        start = end.replace(day=1) - relativedelta(months=11)
    elif preset == "all":
        start = first or end
    assert start is not None
    # No empty lead-in before the first membership or request.
    if first is not None and start < first <= end:
        return first
    return start


def _bucket_kind(start: datetime.date, end: datetime.date) -> str:
    days = (end - start).days + 1
    if days <= 31:
        return "day"
    return "week" if days <= 120 else "month"


def _bucket_starts(start: datetime.date, end: datetime.date, *, kind: str) -> list[datetime.date]:
    starts = [start]
    while True:
        previous = starts[-1]
        match kind:
            case "day":
                following = previous + datetime.timedelta(days=1)
            case "week":
                following = previous + datetime.timedelta(days=7 - previous.weekday())
            case _:
                following = previous.replace(day=1) + relativedelta(months=1)
        if following > end:
            return starts
        starts.append(following)


def _decision_time(requests: Iterable[_Request]) -> dict[str, int | None]:
    """How long the committee took, without the time it waited for the applicant."""
    hours: list[int] = []
    on_hold: list[datetime.timedelta] = []
    for request in requests:
        if request.status not in _TIMED_STATUSES or request.decided_at is None:
            continue
        waited = request.decided_at - request.received_at - (request.on_hold or datetime.timedelta())
        hours.append(max(int(waited.total_seconds()), 0) // 3600)
        if request.on_hold is not None:
            on_hold.append(request.on_hold)
    hours.sort()
    return {
        "count": len(hours),
        "median_hours": round(statistics.median(hours)) if hours else None,
        # Nearest rank.
        "p90_hours": hours[math.ceil(0.9 * len(hours)) - 1] if hours else None,
        "on_hold_count": len(on_hold),
        "on_hold_average_hours": (
            round(sum(on_hold, datetime.timedelta()).total_seconds() / len(on_hold) / 3600) if on_hold else None
        ),
    }


def _imported(terms: Collection[Term]) -> dict[str, object]:
    """How many of the terms an import started, and in which months."""
    return {"count": len(terms), "months": sorted({f"{_today_utc(term.started_at):%Y-%m}" for term in terms})}


def _period_payload(snapshot: _Snapshot, *, preset: str, start: datetime.date | None, end: datetime.date) -> dict[str, object]:
    history = snapshot.history
    firsts = [term.started_at for term in history.terms] + [request.received_at for request in snapshot.requests]
    start = _resolve_start(preset, start, end=end, first=_today_utc(min(firsts)) if firsts else None)
    kind = _bucket_kind(start, end)
    starts = _bucket_starts(start, end, kind=kind)

    def bucket_of(moment: datetime.datetime | None) -> datetime.date | None:
        """The start of the bucket the moment falls in; None outside the period."""
        if moment is None:
            return None
        day = _today_utc(moment)
        if not start <= day <= end:
            return None
        return next(bucket for bucket in reversed(starts) if bucket <= day)

    joined_terms: list[tuple[datetime.date, Term]] = []
    imported_terms: list[Term] = []
    left_terms: list[tuple[datetime.date, Term]] = []
    for term in history.terms:
        if (bucket := bucket_of(term.started_at)) is not None:
            if term.imported:
                imported_terms.append(term)
            else:
                joined_terms.append((bucket, term))
        if (bucket := bucket_of(term.ended_at)) is not None:
            left_terms.append((bucket, term))

    joined = Counter(bucket for bucket, _term in joined_terms)
    left = Counter(bucket for bucket, _term in left_terms)
    received = Counter(bucket_of(request.received_at) for request in snapshot.requests)
    decided_requests = [
        request
        for request in snapshot.requests
        if request.status in _DECIDED_STATUSES and bucket_of(request.decided_at) is not None
    ]
    decided = Counter(bucket_of(request.decided_at) for request in decided_requests)
    outcomes = Counter(_DECIDED_STATUSES[request.status] for request in decided_requests)

    buckets: list[dict[str, object]] = []
    for bucket, following in zip(starts, [*starts[1:], end + datetime.timedelta(days=1)], strict=True):
        # Members at the bucket's last moment (now, if it is not over), so that what happens at the
        # next one's first midnight is counted there, as `joined` and `left` count it.
        at = min(history.now, _midnight(following) - datetime.timedelta.resolution)
        categories, types = _member_counts(history, at=at)
        buckets.append(
            {
                "start": bucket.isoformat(),
                "members": {**dict.fromkeys(MembershipCategoryCode, 0), **categories},
                "levels": {code: types[code] for code, _name, _dues in snapshot.levels},
                "joined": joined[bucket],
                "left": left[bucket],
                "received": received[bucket],
                "decided": decided[bucket],
            }
        )

    # A sponsor joins at the level held at the end of the period (the last one, if it left before),
    # and leaves at the one it had last. `at` is that end after the loop.
    joined_levels = Counter(term.level_at(at) for _bucket, term in joined_terms)
    left_levels = Counter(term.levels[-1][1] for _bucket, term in left_terms)
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "bucket": kind,
        "buckets": buckets,
        "sponsor_levels": [
            {
                "code": code,
                "name": name,
                "annual_dues_usd": dues,
                "joined": joined_levels[code],
                "left": left_levels[code],
            }
            for code, name, dues in snapshot.levels
        ],
        "imported": {
            **_imported(imported_terms),
            "sponsors": _imported(
                [term for term in imported_terms if term.category_id == MembershipCategoryCode.sponsorship]
            ),
        },
        "requests": {
            "outcomes": {outcome: outcomes[outcome] for outcome in _DECIDED_STATUSES.values()},
            "decision_time": _decision_time(decided_requests),
        },
    }


@json_get_only
@json_permission_required_any(MEMBERSHIP_PERMISSIONS)
def stats_membership_period_api(request: HttpRequest) -> HttpResponse:
    # The snapshot is what is cached; each period is computed from it.
    snapshot = _snapshot()
    try:
        preset, start, end = _parse_period(request.GET, today=_today_utc(snapshot.history.now))
    except ValueError as exc:
        return json_error(str(exc), status=400)
    return JsonResponse(_period_payload(snapshot, preset=preset, start=start, end=end))


def _country_list(country_by_username: dict[str, str], usernames: Collection[str]) -> dict[str, object]:
    counts = Counter(country_by_username[name] for name in usernames if name in country_by_username)
    return {
        "total": len(usernames),
        "without_country": len(usernames) - counts.total(),
        "countries": [
            {"code": code, "count": count} for code, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        ],
    }


def _build_accounts_payload() -> dict[str, object]:
    # FreeIPAUser.all answers an outage with an empty list, and the directory is never empty:
    # raising answers 503, as other pages do, instead of a page of zeros.
    users = {user.username: user for user in FreeIPAUser.all(respect_privacy=False)}
    code_of_conduct = next(
        (
            agreement
            for agreement in FreeIPAFASAgreement.all()
            if agreement.cn == settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN
        ),
        None,
    )
    if not users or code_of_conduct is None:
        raise FreeIPAUnavailableError("FreeIPA did not list the accounts or the Code of Conduct")

    # Individual and mirror memberships are the ones people hold.
    held: dict[str, set[str]] = defaultdict(set)
    for username, category_id in (
        Membership.objects.active()
        .exclude(target_username="")
        .filter(membership_type__category_id__in=[MembershipCategoryCode.individual, MembershipCategoryCode.mirror])
        .values_list("target_username", "membership_type__category_id")
    ):
        held[username].add(category_id)
    users |= FreeIPAUser.get_many(held.keys() - users.keys(), respect_privacy=False)

    active = {username for username, user in users.items() if user.is_active}
    countries: dict[str, str] = {}
    for username in active:
        status = country_code_status_from_user_data(users[username]._user_data)
        if status.is_valid and status.code:
            countries[username] = status.code
    signed = active & set(code_of_conduct.users)
    individual = {username for username in active if MembershipCategoryCode.individual in held.get(username, set())}
    applied = set(
        MembershipRequest.objects.open()
        .filter(membership_type__category_id=MembershipCategoryCode.individual)
        .values_list("requested_username", flat=True)
    )
    both = signed & countries.keys()

    return {
        "steps": {
            "accounts": len(active),
            "signed_coc": len(signed),
            "gave_country": len(countries),
            "both": len(both),
            "individual_members": len(individual),
        },
        "could_apply": len(both - individual - applied),
        "countries": {
            "members": _country_list(countries, active & held.keys()),
            "accounts": _country_list(countries, active),
        },
    }


@json_get_only
@json_permission_required_any(MEMBERSHIP_PERMISSIONS)
def stats_membership_accounts_api(request: HttpRequest) -> HttpResponse:
    return JsonResponse(
        cache.get_or_set("membership_stats:accounts:v1", _build_accounts_payload, timeout=_CACHE_SECONDS)
    )
