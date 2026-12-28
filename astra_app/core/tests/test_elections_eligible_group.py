
import datetime
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from core.elections_eligibility import eligible_voters_from_memberships
from core.freeipa.exceptions import FreeIPAMisconfiguredError
from core.models import Election, Membership, MembershipType
from core.tests.utils_test_data import FAR_FUTURE


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=90)
class ElectionEligibleGroupTests(TestCase):
    def test_eligible_voters_filtered_to_group_members(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Restricted election",
            description="",
            start_datetime=now,
            end_datetime=now + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.draft,
            eligible_group_cn="fas-restricted",
        )

        voter_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        eligible_created_at = election.start_datetime - datetime.timedelta(days=120)
        for username in ("alice", "bob"):
            Membership.objects.create(
                target_username=username,
                membership_type=voter_type,
                created_at=eligible_created_at,
                expires_at=FAR_FUTURE,
            )

        group = SimpleNamespace(
            cn="fas-restricted",
            fas_group=True,
            description="",
            members=["alice"],
            member_groups=[],
        )

        def _get_group(*, cn: str, require_fresh: bool = False):
            if str(cn) != group.cn:
                raise FreeIPAMisconfiguredError("Unknown group")
            return group

        with patch("core.elections_eligibility.get_freeipa_group_for_elections", side_effect=_get_group):
            eligible = eligible_voters_from_memberships(election=election)

        eligible_usernames = {v.username for v in eligible}
        self.assertEqual(eligible_usernames, {"alice"})

    def test_a_restriction_to_a_group_without_members_lets_nobody_vote(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Restricted election",
            description="",
            start_datetime=now,
            end_datetime=now + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.draft,
            eligible_group_cn="fas-empty",
        )
        voter_type = MembershipType.objects.create(
            code="voter", name="Voter", votes=1, category_id="individual", enabled=True
        )
        Membership.objects.create(
            target_username="alice",
            membership_type=voter_type,
            created_at=now - datetime.timedelta(days=120),
            expires_at=FAR_FUTURE,
        )
        empty = SimpleNamespace(cn="fas-empty", members=[], member_groups=[])

        with patch("core.elections_eligibility.get_freeipa_group_for_elections", return_value=empty):
            self.assertEqual(eligible_voters_from_memberships(election=election), [])

    def test_eligible_voters_include_nested_group_members(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Restricted election",
            description="",
            start_datetime=now,
            end_datetime=now + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.draft,
            eligible_group_cn="fas-root",
        )

        voter_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        eligible_created_at = election.start_datetime - datetime.timedelta(days=120)
        for username in ("alice", "bob"):
            Membership.objects.create(
                target_username=username,
                membership_type=voter_type,
                created_at=eligible_created_at,
                expires_at=FAR_FUTURE,
            )

        root = SimpleNamespace(
            cn="fas-root",
            fas_group=True,
            description="",
            members=["alice"],
            member_groups=["fas-child"],
        )
        child = SimpleNamespace(
            cn="fas-child",
            fas_group=True,
            description="",
            members=["bob"],
            # Groups that contain each other must not be followed for ever.
            member_groups=["fas-root"],
        )

        def _get_group(*, cn: str, require_fresh: bool = False):
            if cn == "fas-root":
                return root
            if cn == "fas-child":
                return child
            return None

        with patch("core.elections_eligibility.get_freeipa_group_for_elections", side_effect=_get_group):
            eligible = eligible_voters_from_memberships(election=election)

        eligible_usernames = {v.username for v in eligible}
        self.assertEqual(eligible_usernames, {"alice", "bob"})
