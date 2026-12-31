"""A year of memberships and requests, dated from today, that fills every part of the statistics page.

Every account it makes starts with `stats` and every organization with `Zz Statistics`, so they
sort after what the other E2E scenarios look for. Running it again replaces them.

The history is written as rows with chosen times: the membership workflow records everything as
happening now.
"""

import datetime
import uuid
from itertools import count, cycle
from typing import override

from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.core.management.base import CommandParser
from django.db.models import Q
from django.utils import timezone

from core.e2e_reset import E2EResetCommand
from core.freeipa.e2e_registry import add_e2e_users, ensure_e2e_actors, seed_e2e_user
from core.models import Membership, MembershipLog, MembershipRequest, Organization

_ACTOR = "regular01"
_USERNAME_PREFIX = "stats"
_ORGANIZATION_PREFIX = "Zz Statistics"
_YEAR = datetime.timedelta(days=365)
_DAY = datetime.timedelta(days=1)

type Target = str | Organization


class _History:
    """Writes requests, their log entries and the memberships in force, at the given times."""

    def __init__(self, now: datetime.datetime) -> None:
        self.now = now
        self.usernames: list[str] = []
        self._numbers = count(1)

    def month(self, ago: int, day: int) -> datetime.datetime:
        """Noon of *day* (at most 28) of the month *ago* months before this one."""
        noon = self.now.astimezone(datetime.UTC).replace(day=1, hour=12, minute=0, second=0, microsecond=0)
        return noon - relativedelta(months=ago) + (day - 1) * _DAY

    def ago(self, days: int) -> datetime.datetime:
        return self.now - days * _DAY

    def person(self) -> str:
        username = f"{_USERNAME_PREFIX}{next(self._numbers):03d}"
        self.usernames.append(username)
        return username

    def organization(self, label: str) -> Organization:
        return Organization.objects.create(name=f"{_ORGANIZATION_PREFIX} {label}", representative=self.person())

    def log(
        self,
        target: Target,
        code: str,
        action: str,
        at: datetime.datetime,
        *,
        request: MembershipRequest | None = None,
        expires_at: datetime.datetime | None = None,
        batch: uuid.UUID | None = None,
    ) -> None:
        log = MembershipLog.objects.create(
            actor_username=_ACTOR,
            target_username=target if isinstance(target, str) else "",
            target_organization=None if isinstance(target, str) else target,
            membership_type_id=code,
            membership_request=request,
            action=action,
            expires_at=expires_at,
            import_batch_id=batch,
        )
        # `created_at` is set on insert, whatever is passed in.
        MembershipLog.objects.filter(pk=log.pk).update(created_at=min(at, self.now))

    def request(
        self,
        target: Target,
        code: str,
        sent: datetime.datetime,
        *,
        status: str = MembershipRequest.Status.pending,
        decided: datetime.datetime | None = None,
        holds: tuple[tuple[datetime.datetime, datetime.datetime | None], ...] = (),
        expires_at: datetime.datetime | None = None,
        requested_at: datetime.datetime | None = None,
        batch: uuid.UUID | None = None,
    ) -> None:
        """A request with its logs; *holds* are (asked, answered) pairs, the answer None if awaited."""
        request = MembershipRequest.objects.create(
            requested_username=target if isinstance(target, str) else "",
            requested_organization=None if isinstance(target, str) else target,
            membership_type_id=code,
            responses=[{"Contributions": "Seeded for the statistics page."}],
        )
        self.log(target, code, MembershipLog.Action.requested, sent, request=request, batch=batch)
        for asked, answered in holds:
            self.log(target, code, MembershipLog.Action.on_hold, asked, request=request)
            if answered is not None:
                self.log(target, code, MembershipLog.Action.resubmitted, answered, request=request)
        MembershipRequest.objects.filter(pk=request.pk).update(
            status=status,
            requested_at=requested_at or sent,
            decided_at=decided,
            on_hold_at=holds[-1][0] if status == MembershipRequest.Status.on_hold else None,
        )
        if decided is None:
            return
        # An import dates its approval to the start of the membership.
        self.log(
            target,
            code,
            status,
            requested_at if batch and requested_at else decided,
            request=request,
            expires_at=expires_at,
            batch=batch,
        )

    def approved(
        self,
        target: Target,
        code: str,
        decided: datetime.datetime,
        *,
        sent: datetime.datetime | None = None,
        expires_at: datetime.datetime | None = None,
        holds: tuple[tuple[datetime.datetime, datetime.datetime | None], ...] = (),
    ) -> datetime.datetime:
        """An approved request; returns the expiry it gave."""
        expires_at = expires_at or decided + _YEAR
        self.request(
            target,
            code,
            sent or decided - 3 * _DAY,
            status=MembershipRequest.Status.approved,
            decided=decided,
            holds=holds,
            expires_at=expires_at,
        )
        return expires_at

    def granted(self, target: Target, code: str, at: datetime.datetime) -> None:
        """Granted by hand in the admin: a request approved as it is made, with no `requested` log."""
        request = MembershipRequest.objects.create(
            requested_username=target if isinstance(target, str) else "",
            requested_organization=None if isinstance(target, str) else target,
            membership_type_id=code,
            status=MembershipRequest.Status.approved,
            decided_at=at,
        )
        MembershipRequest.objects.filter(pk=request.pk).update(requested_at=at)
        self.log(target, code, MembershipLog.Action.approved, at, request=request, expires_at=at + _YEAR)
        self.member(target, code, since=at, expires_at=at + _YEAR)

    def imported(self, target: Target, code: str, *, start: datetime.datetime, on: datetime.datetime) -> None:
        self.request(
            target,
            code,
            on,
            status=MembershipRequest.Status.approved,
            decided=on,
            expires_at=on + _YEAR,
            requested_at=start,
            batch=uuid.uuid4(),
        )
        self.member(target, code, since=start, expires_at=on + _YEAR)

    def member(
        self,
        target: Target,
        code: str,
        *,
        since: datetime.datetime,
        expires_at: datetime.datetime,
        dues_usd: int | None = None,
    ) -> None:
        """The membership row of a term in force."""
        Membership.objects.create(
            target_username=target if isinstance(target, str) else "",
            target_organization=None if isinstance(target, str) else target,
            membership_type_id=code,
            created_at=since,
            expires_at=expires_at,
            dues_usd=dues_usd,
        )

    def joined(
        self, target: Target, code: str, at: datetime.datetime, *, dues_usd: int | None = None
    ) -> datetime.datetime:
        """Approved at *at* and still a member."""
        expires_at = self.approved(target, code, at)
        self.member(target, code, since=at, expires_at=expires_at, dues_usd=dues_usd)
        return expires_at


def _seed_individuals(history: _History) -> None:
    # Joiners in every month, some of whom were asked a question first.
    for months_ago in range(11, 0, -1):
        for index in range(2 + months_ago % 3):
            decided = history.month(months_ago, 8 + 3 * index)
            sent = decided - (2 + 5 * index) * _DAY
            holds = ((sent + _DAY, sent + 2 * _DAY),) if index == 1 and months_ago % 2 == 0 else ()
            person = history.person()
            expires_at = history.approved(person, "individual", decided, sent=sent, holds=holds)
            history.member(person, "individual", since=decided, expires_at=expires_at)
            if months_ago % 4 == 0 and index == 0:
                history.joined(person, "mirror", decided)

    # Enough in the last 30 days for the total to have risen, whatever left.
    for days in (1, 4, 9, 15, 22, 28):
        history.joined(history.person(), "individual", history.ago(days))

    for months_ago, status in zip(
        (10, 8, 6, 5, 3, 1),
        cycle(
            (
                MembershipRequest.Status.rejected,
                MembershipRequest.Status.ignored,
                MembershipRequest.Status.rescinded,
            )
        ),
        strict=False,
    ):
        history.request(
            history.person(),
            "individual",
            history.month(months_ago, 2),
            status=status,
            decided=history.month(months_ago, 20),
        )
    # Rejected while the question was still unanswered.
    history.request(
        history.person(),
        "individual",
        history.month(4, 3),
        status=MembershipRequest.Status.rejected,
        decided=history.month(4, 24),
        holds=((history.month(4, 6), None),),
    )

    def earlier(expires_at: datetime.datetime) -> str:
        """Somebody whose first year ends at *expires_at*."""
        person = history.person()
        history.approved(person, "individual", expires_at - _YEAR, expires_at=expires_at)
        return person

    # Ran out and left.
    for expires_at in (history.month(3, 10), history.month(2, 12)):
        person = earlier(expires_at)
        history.log(person, "individual", MembershipLog.Action.expired, expires_at + _DAY)

    # Came back later: left, then joined again.
    person = earlier(history.month(3, 5))
    history.log(person, "individual", MembershipLog.Action.expired, history.month(3, 6))
    history.joined(person, "individual", history.month(1, 5))

    # Renewed before the end, and after it while the request held the membership.
    for expires_at, sent, decided in (
        (history.month(2, 15), history.month(3, 18), history.month(3, 20)),
        (history.month(3, 8), history.month(3, 1), history.month(3, 25)),
    ):
        person = earlier(expires_at)
        renewed_until = history.approved(person, "individual", decided, sent=sent, expires_at=expires_at + _YEAR)
        history.member(person, "individual", since=expires_at - _YEAR, expires_at=renewed_until)

    # Ran out last month, held by a request that still waits (41 days).
    expires_at = history.month(1, 28)
    person = earlier(expires_at)
    history.request(person, "individual", history.ago(41))
    history.member(person, "individual", since=expires_at - _YEAR, expires_at=expires_at)

    # Ends soon and has asked to renew (3 days).
    expires_at = history.now + 30 * _DAY
    person = earlier(expires_at)
    history.member(person, "individual", since=expires_at - _YEAR, expires_at=expires_at)
    history.request(person, "individual", history.ago(3))

    # Terminated early.
    person = history.person()
    history.approved(person, "individual", history.month(9, 4))
    history.log(person, "individual", MembershipLog.Action.terminated, history.month(4, 3))

    history.request(history.person(), "individual", history.ago(20))
    for sent, asked in ((8, 5), (30, 19)):
        history.request(
            history.person(),
            "individual",
            history.ago(sent),
            status=MembershipRequest.Status.on_hold,
            holds=((history.ago(asked), None),),
        )

    history.granted(history.person(), "individual", history.month(5, 18))

    # Two import batches.
    for months_ago, size in ((7, 6), (2, 4)):
        for index in range(size):
            history.imported(
                history.person(),
                "individual",
                start=history.month(months_ago + 3 + index, 4),
                on=history.month(months_ago, 12),
            )

    for months_ago in (10, 6, 1):
        history.joined(history.person(), "mirror", history.month(months_ago, 14))


def _seed_sponsors(history: _History) -> None:
    # Renewed before its first year was over.
    platinum = history.organization("Platinum 1")
    expires_at = history.month(1, 20)
    history.approved(platinum, "platinum", expires_at - _YEAR, expires_at=expires_at)
    renewed_until = history.approved(platinum, "platinum", history.month(2, 20), expires_at=expires_at + _YEAR)
    history.member(platinum, "platinum", since=expires_at - _YEAR, expires_at=renewed_until)
    history.joined(history.organization("Platinum 2"), "platinum", history.month(6, 9))

    # Ending soon: one has asked to renew, one pays less than the price.
    asks = history.organization("Gold 1")
    expires_at = history.now + 45 * _DAY
    history.approved(asks, "gold", expires_at - _YEAR, expires_at=expires_at)
    history.member(asks, "gold", since=expires_at - _YEAR, expires_at=expires_at)
    history.request(asks, "gold", history.ago(2))
    history.joined(history.organization("Gold 2"), "gold", history.month(10, 9), dues_usd=5_000)

    # Another level long before the end, and another one shortly before it.
    for label, joined_at, changed_at in (
        ("Gold 3", history.month(9, 7), history.month(4, 11)),
        ("Gold 4", history.now - _YEAR + 40 * _DAY, history.ago(2)),
    ):
        organization = history.organization(label)
        history.approved(organization, "silver", joined_at)
        renewed_until = history.approved(organization, "gold", changed_at)
        history.member(organization, "gold", since=joined_at, expires_at=renewed_until)

    history.joined(history.organization("Silver 1"), "silver", history.month(5, 16))
    history.imported(history.organization("Silver 2"), "silver", start=history.month(8, 1), on=history.month(2, 12))
    history.joined(history.organization("Ruby 1"), "ruby", history.month(8, 18))

    left = history.organization("Ruby 2")
    expires_at = history.month(2, 6)
    history.approved(left, "ruby", expires_at - _YEAR, expires_at=expires_at)
    history.log(left, "ruby", MembershipLog.Action.expired, expires_at + _DAY)


def _seed_accounts(history: _History) -> None:
    """Accounts for everybody above, and some who never applied, with and without agreement and country."""
    members = list(history.usernames)
    applicants_to_be = [history.person() for _index in range(5)]
    without_country = [history.person() for _index in range(3)]
    unsigned = [history.person() for _index in range(3)]
    for _index in range(2):
        # Neither: only the account.
        history.person()
    add_e2e_users(history.usernames)

    countries = cycle(("US", "US", "US", "DE", "DE", "FR", "CH", "GB", "IN", "BR", "JP", "ES", "NL", "CA", "XX"))
    signed: dict[str, list[str]] = {}
    for index, username in enumerate((*members, *applicants_to_be)):
        # Some members gave no country.
        if index % 9 == 8 and username in members:
            signed.setdefault("", []).append(username)
        else:
            signed.setdefault(next(countries), []).append(username)
    for country, usernames in signed.items():
        ensure_e2e_actors(usernames, country=country)
    ensure_e2e_actors(without_country, country="")
    for username in unsigned:
        seed_e2e_user(username, **{settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR: "IT"})


def _clear() -> None:
    organizations = Organization.objects.filter(name__startswith=_ORGANIZATION_PREFIX)
    seeded = Q(target_username__startswith=_USERNAME_PREFIX) | Q(target_organization__in=organizations)
    MembershipLog.objects.filter(seeded).delete()
    Membership.objects.filter(seeded).delete()
    MembershipRequest.objects.filter(
        Q(requested_username__startswith=_USERNAME_PREFIX) | Q(requested_organization__in=organizations)
    ).delete()
    organizations.delete()


class Command(E2EResetCommand):
    help = "Reset the data behind the membership statistics page."

    @override
    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--clear", action="store_true", help="Only remove what an earlier run made.")

    @override
    def handle(self, *args: object, **options: object) -> None:
        self.clear_only = bool(options["clear"])
        super().handle(*args, **options)

    @override
    def reset(self) -> dict[str, object]:
        _clear()
        if self.clear_only:
            return {"scenario": "statistics", "status": "cleared"}
        history = _History(timezone.now())
        _seed_individuals(history)
        _seed_sponsors(history)
        _seed_accounts(history)
        return {"scenario": "statistics", "status": "reset", "accounts": len(history.usernames)}
