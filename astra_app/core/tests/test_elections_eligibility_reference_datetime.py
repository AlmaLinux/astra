
import datetime
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone

from core.elections_eligibility import eligible_voters_from_memberships, vote_weight_breakdown_for_username
from core.elections_services.start import election_start_preview, open_election_for_start
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.models import (
    AuditLogEntry,
    Candidate,
    Election,
    Membership,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    VotingCredential,
)
from core.tests.utils_test_data import (
    FAR_FUTURE,
    deliver_mail_runs_inline,
    ensure_core_categories,
    patch_election_groups,
    patch_freeipa_users,
    seed_row,
)


def setUpModule() -> None:
    ensure_core_categories()


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=30)
class ElectionEligibilityReferenceDatetimeTests(TestCase):
    def test_draft_election_uses_max_start_and_now(self) -> None:
        now = datetime.datetime(2026, 1, 20, 12, 0, 0, tzinfo=datetime.UTC)
        start_dt = now - datetime.timedelta(days=10)

        election = Election.objects.create(
            name="Draft eligibility election",
            description="",
            start_datetime=start_dt,
            end_datetime=now + datetime.timedelta(days=10),
            number_of_seats=1,
            status=Election.Status.draft,
        )

        voter_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        Membership.objects.create(
            target_username="alice",
            membership_type=voter_type,
            # Created 36 days before 'now': eligible by now-based cutoff (now-30),
            # but would be ineligible by start-based cutoff (start-30 == now-40).
            created_at=now - datetime.timedelta(days=36),
            expires_at=now + datetime.timedelta(days=365),
        )

        with patch("django.utils.timezone.now", autospec=True, return_value=now):
            eligible = eligible_voters_from_memberships(election=election)

        self.assertEqual([v.username for v in eligible], ["alice"])

    def test_started_election_uses_start_datetime(self) -> None:
        now = datetime.datetime(2026, 1, 20, 12, 0, 0, tzinfo=datetime.UTC)
        start_dt = now - datetime.timedelta(days=10)

        election = Election.objects.create(
            name="Started eligibility election",
            description="",
            start_datetime=start_dt,
            end_datetime=now + datetime.timedelta(days=10),
            number_of_seats=1,
            status=Election.Status.open,
        )

        voter_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        Membership.objects.create(
            target_username="alice",
            membership_type=voter_type,
            created_at=now - datetime.timedelta(days=36),
            expires_at=now + datetime.timedelta(days=365),
        )

        with patch("django.utils.timezone.now", autospec=True, return_value=now):
            eligible = eligible_voters_from_memberships(election=election)

        self.assertEqual([v.username for v in eligible], [])

    def test_started_election_treats_expiry_at_reference_as_expired(self) -> None:
        now = datetime.datetime(2026, 1, 20, 12, 0, 0, tzinfo=datetime.UTC)

        election = Election.objects.create(
            name="Boundary eligibility election",
            description="",
            start_datetime=now,
            end_datetime=now + datetime.timedelta(days=10),
            number_of_seats=1,
            status=Election.Status.open,
        )

        voter_type = MembershipType.objects.create(
            code="voter-boundary",
            name="Voter Boundary",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        Membership.objects.create(
            target_username="alice",
            membership_type=voter_type,
            created_at=now - datetime.timedelta(days=60),
            expires_at=election.start_datetime,
        )

        eligible = eligible_voters_from_memberships(election=election)

        self.assertEqual([v.username for v in eligible], [])

    def test_member_past_term_end_votes_only_while_a_renewal_request_is_open(self) -> None:
        now = datetime.datetime(2026, 1, 20, 12, 0, 0, tzinfo=datetime.UTC)
        election = Election.objects.create(
            name="Held eligibility election",
            description="",
            start_datetime=now,
            end_datetime=now + datetime.timedelta(days=10),
            number_of_seats=1,
            status=Election.Status.open,
        )
        voter_type = MembershipType.objects.create(
            code="voter-held",
            name="Voter Held",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        # Term ended long ago and the cleanup left the row alone: nothing extended it.
        Membership.objects.create(
            target_username="alice",
            membership_type=voter_type,
            created_at=now - datetime.timedelta(days=400),
            expires_at=now - datetime.timedelta(days=200),
        )

        def voters() -> list[str]:
            return [v.username for v in eligible_voters_from_memberships(election=election, require_fresh=True)]

        self.assertEqual(voters(), [])

        renewal = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=voter_type,
            status=MembershipRequest.Status.on_hold,
        )
        self.assertEqual(voters(), ["alice"])

        renewal.status = MembershipRequest.Status.rejected
        renewal.save(update_fields=["status"])
        self.assertEqual(voters(), [])

    def test_previews_with_different_start_dates_do_not_share_cached_facts(self) -> None:
        now = timezone.now()
        voter_type = MembershipType.objects.create(
            code="voter-preview", name="Voter Preview", votes=1, category_id="individual", enabled=True
        )
        Membership.objects.create(
            target_username="alice",
            membership_type=voter_type,
            created_at=now - datetime.timedelta(days=400),
            expires_at=now + datetime.timedelta(days=20),
        )

        def preview(start_in_days: int) -> list[str]:
            # Unsaved, as the new-election editor builds it: id None for every preview.
            election = Election(
                start_datetime=now + datetime.timedelta(days=start_in_days),
                end_datetime=now + datetime.timedelta(days=start_in_days + 5),
                status=Election.Status.draft,
            )
            return [v.username for v in eligible_voters_from_memberships(election=election)]

        self.assertEqual(preview(10), ["alice"])
        self.assertEqual(preview(40), [])

    def test_editing_a_drafts_start_date_is_not_judged_on_facts_cached_for_the_old_one(self) -> None:
        now = timezone.now()
        voter_type = MembershipType.objects.create(
            code="voter-edit", name="Voter Edit", votes=1, category_id="individual", enabled=True
        )
        Membership.objects.create(
            target_username="alice",
            membership_type=voter_type,
            created_at=now - datetime.timedelta(days=400),
            expires_at=now + datetime.timedelta(days=20),
        )
        election = Election.objects.create(
            name="Draft being edited",
            start_datetime=now + datetime.timedelta(days=10),
            end_datetime=now + datetime.timedelta(days=15),
            status=Election.Status.draft,
        )
        self.assertEqual([v.username for v in eligible_voters_from_memberships(election=election)], ["alice"])

        election.start_datetime = now + datetime.timedelta(days=40)

        self.assertEqual([v.username for v in eligible_voters_from_memberships(election=election)], [])


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
class ElectionEligibilityMembershipAgeCutoffTests(TestCase):
    def test_started_election_membership_age_uses_utc_cutoff_day(self) -> None:
        today = datetime.date(2026, 6, 14)
        election_start = datetime.datetime.combine(
            today - datetime.timedelta(days=10),
            datetime.time(15, 42),
            tzinfo=datetime.UTC,
        )
        election = Election.objects.create(
            name="Membership age cutoff election",
            description="",
            start_datetime=election_start,
            end_datetime=election_start + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.open,
        )

        voter_type = MembershipType.objects.create(
            code="cutoff-voter",
            name="Cutoff Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        membership_starts_by_username = {
            "started-11-days-ago": election_start - datetime.timedelta(days=1),
            "started-11-days-ago-noon": datetime.datetime(2026, 6, 3, 12, 0, 0, tzinfo=datetime.UTC),
            "started-11-days-ago-afternoon": datetime.datetime(2026, 6, 3, 16, 0, 0, tzinfo=datetime.UTC),
            "started-10-days-ago-noon": datetime.datetime(2026, 6, 4, 12, 0, 0, tzinfo=datetime.UTC),
        }

        for username, start_at in membership_starts_by_username.items():
            Membership.objects.create(
                target_username=username,
                membership_type=voter_type,
                created_at=start_at,
                expires_at=election_start + datetime.timedelta(days=365),
            )

        eligible = eligible_voters_from_memberships(election=election)

        self.assertEqual(
            [(v.username, v.weight) for v in eligible],
            [("started-11-days-ago", 1), ("started-11-days-ago-afternoon", 1), ("started-11-days-ago-noon", 1)],
        )


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=40)
class ElectionEligibilityRenewalPreservesCreatedAtTests(TestCase):
    def test_uninterrupted_membership_renewal_does_not_break_election_eligibility(self) -> None:
        start_at = datetime.datetime(2026, 1, 1, 12, 0, 0, tzinfo=datetime.UTC)
        extend_at = datetime.datetime(2026, 2, 1, 12, 0, 0, tzinfo=datetime.UTC)

        voter_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        with patch("django.utils.timezone.now", autospec=True, return_value=start_at):
            first_log = MembershipLog.create_for_approval(
                actor_username="reviewer",
                target_username="alice",
                membership_type=voter_type,
                approved_at=start_at,
                previous_expires_at=None,
                membership_request=None,
            )

        previous_expires_at = first_log.expires_at
        assert previous_expires_at is not None

        with patch("django.utils.timezone.now", autospec=True, return_value=extend_at):
            MembershipLog.create_for_approval(
                actor_username="reviewer",
                target_username="alice",
                membership_type=voter_type,
                approved_at=extend_at,
                previous_expires_at=previous_expires_at,
                membership_request=None,
            )

        membership = Membership.objects.get(target_username="alice", membership_type=voter_type)
        self.assertEqual(membership.created_at, start_at)

        # Eligible at Feb 10 by uninterrupted term start (Jan 1), but would be
        # ineligible if created_at were reset to the renewal timestamp (Feb 1).
        election_start = datetime.datetime(2026, 2, 10, 12, 0, 0, tzinfo=datetime.UTC)
        election = Election.objects.create(
            name="Renewal eligibility election",
            description="",
            start_datetime=election_start,
            end_datetime=election_start + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.open,
        )

        eligible = eligible_voters_from_memberships(election=election)

        self.assertEqual([(v.username, v.weight) for v in eligible], [("alice", 1)])


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=30)
class ElectionStartReferenceDatetimeTests(TestCase):
    """Validation, issuance and later readers all use the moment the election actually opens."""

    def setUp(self) -> None:
        super().setUp()
        self.now = timezone.now()
        voter_type = MembershipType.objects.create(
            code="voter", name="Voter", votes=1, category_id="individual", enabled=True
        )
        days = datetime.timedelta
        # username -> (membership created, membership expires)
        memberships = {
            "nominator": (self.now - days(days=300), FAR_FUTURE),
            "alice": (self.now - days(days=300), FAR_FUTURE),
            "bob": (self.now - days(days=300), FAR_FUTURE),
            # Too new today, old enough 14 days from now.
            "too_new": (self.now - days(days=25), FAR_FUTURE),
            # A member today, expired 14 days from now.
            "expiring": (self.now - days(days=300), self.now + days(days=7)),
            # Expired since a week ago; was a member then.
            "lapsed": (self.now - days(days=300), self.now - days(days=3)),
            # Reached the minimum age only after a week ago.
            "matured": (self.now - days(days=32), FAR_FUTURE),
        }
        for username, (created_at, expires_at) in memberships.items():
            Membership.objects.create(
                target_username=username, membership_type=voter_type, created_at=created_at, expires_at=expires_at
            )
        self.users = [
            FreeIPAUser(name, {"uid": [name], "memberof_group": [], "mail": [f"{name}@example.com"]})
            for name in memberships
        ]

    def _start(self, *, start_offset: datetime.timedelta, scheduled: bool) -> tuple[Election, set[str]]:
        election = Election.objects.create(
            name="Reference election",
            description="",
            start_datetime=self.now + start_offset,
            end_datetime=self.now + datetime.timedelta(days=30),
            number_of_seats=1,
            status=Election.Status.draft,
            auto_start_enabled=scheduled,
        )
        for username in ("alice", "bob"):
            seed_row(Candidate, election=election, freeipa_username=username, nominated_by="nominator")
        with (
            patch_freeipa_users(*self.users),
            patch_election_groups(FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []})),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            deliver_mail_runs_inline(),
            patch("core.mail_runner.send_voting_credential_email", autospec=True, return_value=None),
        ):
            result = open_election_for_start(
                election_id=election.id, scheduled=scheduled, actor="manager"
            )
        self.assertEqual(result.status, "opened", result.reasons)
        election.refresh_from_db()
        holders = set(VotingCredential.objects.filter(election=election).values_list("freeipa_username", flat=True))
        return election, holders

    def test_manual_start_before_the_configured_date_uses_today(self) -> None:
        election, holders = self._start(start_offset=datetime.timedelta(days=14), scheduled=False)

        self.assertNotIn("too_new", holders)
        self.assertIn("expiring", holders)
        self.assertGreaterEqual(election.start_datetime, self.now)
        self.assertLess(election.start_datetime, self.now + datetime.timedelta(days=1))

    def test_manual_start_after_the_configured_date_uses_today(self) -> None:
        _, holders = self._start(start_offset=-datetime.timedelta(days=7), scheduled=False)

        self.assertNotIn("lapsed", holders)
        self.assertIn("matured", holders)

    def _manual_start_of_a_14_day_draft(self, *, candidate: str, nominator: str):
        election = Election.objects.create(
            name="Early start election",
            description="",
            start_datetime=self.now + datetime.timedelta(days=14),
            end_datetime=self.now + datetime.timedelta(days=30),
            number_of_seats=1,
            status=Election.Status.draft,
        )
        seed_row(Candidate, election=election, freeipa_username=candidate, nominated_by=nominator)
        with (
            patch_freeipa_users(*self.users),
            patch_election_groups(FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []})),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            deliver_mail_runs_inline(),
            patch("core.mail_runner.send_voting_credential_email", autospec=True, return_value=None),
        ):
            return open_election_for_start(election_id=election.id, scheduled=False, actor="manager")

    def test_a_manual_early_start_judges_candidates_and_nominators_as_of_today(self) -> None:
        # `too_new` is old enough only 14 days from now, `expiring` is a member only until then.
        for what, candidate, nominator, opens in (
            ("a candidate who will mature", "too_new", "nominator", False),
            ("a candidate who will lapse", "expiring", "nominator", True),
            ("a nominator who will mature", "alice", "too_new", False),
            ("a nominator who will lapse", "alice", "expiring", True),
        ):
            with self.subTest(what):
                result = self._manual_start_of_a_14_day_draft(candidate=candidate, nominator=nominator)

                self.assertEqual(result.status, "opened" if opens else "invalid", result.reasons)
                if not opens:
                    self.assertTrue(any("not eligible" in reason for reason in result.reasons), result.reasons)

    def test_the_start_dialog_counts_the_electorate_a_start_would_issue(self) -> None:
        election = Election.objects.create(
            name="Preview election",
            description="",
            start_datetime=self.now + datetime.timedelta(days=14),
            end_datetime=self.now + datetime.timedelta(days=30),
            number_of_seats=1,
            status=Election.Status.draft,
        )
        seed_row(Candidate, election=election, freeipa_username="alice", nominated_by="nominator")
        # Another member who only matures within the 14 days, so counting then would overshoot today's electorate
        # (`expiring` and `too_new` alone would cancel out).
        Membership.objects.create(
            target_username="too_new_2",
            membership_type=MembershipType.objects.get(code="voter"),
            created_at=self.now - datetime.timedelta(days=20),
            expires_at=FAR_FUTURE,
        )

        with patch_freeipa_users(*self.users):
            preview = election_start_preview(election=election)
        _, holders = self._start(start_offset=datetime.timedelta(days=14), scheduled=False)

        self.assertEqual(preview.eligible_voter_count, len(holders))
        self.assertEqual(election.start_datetime, self.now + datetime.timedelta(days=14))

    def test_late_scheduled_start_uses_the_actual_open_time_and_reports_the_configured_one(self) -> None:
        configured = self.now - datetime.timedelta(days=7)
        election, holders = self._start(start_offset=-datetime.timedelta(days=7), scheduled=True)

        self.assertNotIn("lapsed", holders)
        self.assertIn("matured", holders)
        self.assertGreater(election.start_datetime, configured)
        started = AuditLogEntry.objects.get(election=election, event_type="election_started")
        self.assertEqual(started.payload["scheduled_for"], configured.isoformat())
        self.assertEqual(started.payload["transitioned_at"], election.start_datetime.isoformat())

    def test_later_readers_agree_with_the_issued_credentials(self) -> None:
        election, holders = self._start(start_offset=datetime.timedelta(days=14), scheduled=False)

        for username in ("too_new", "expiring"):
            weight = vote_weight_breakdown_for_username(election=election, username=username)
            self.assertEqual(bool(weight), username in holders, username)
