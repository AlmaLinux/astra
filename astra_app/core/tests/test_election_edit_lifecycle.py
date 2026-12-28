import datetime
from typing import Any
from unittest.mock import patch

from django.conf import settings
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.elections_eligibility import COMMITTEE_GROUP_MISSING_MESSAGE
from core.elections_services.start import start_scheduled_election
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.models import (
    AuditLogEntry,
    Candidate,
    Election,
    ExclusionGroup,
    MailRun,
    Membership,
    MembershipType,
    Organization,
    VotingCredential,
)
from core.permissions import ASTRA_ADD_ELECTION
from core.tests.test_election_email_tracking_check import TRACKING_HTML
from core.tests.utils_test_data import (
    FAR_FUTURE,
    deliver_mail_runs_inline,
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    patch_election_groups,
    patch_freeipa_users,
    seed_row,
)

ADMIN_USER = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
class ElectionStartLifecycleTests(TestCase):
    """The draft -> open transition, driven through the start API the UI uses."""

    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        self.now = timezone.now()
        self.enterContext(self._committee_group_patch(member_usernames=[]))
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        self.individual_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            description="",
            category_id="individual",
            sort_order=1,
            enabled=True,
            votes=1,
        )

    def _draft_election(self, **overrides: Any) -> Election:
        defaults: dict[str, Any] = {
            "name": "Draft election",
            "description": "",
            "url": "",
            "start_datetime": self.now + datetime.timedelta(days=1),
            "end_datetime": self.now + datetime.timedelta(days=2),
            "number_of_seats": 1,
            "status": Election.Status.draft,
            "voting_email_subject": "Hello {{ username }}",
            "voting_email_html": "<p>Hi {{ username }}</p>",
            "voting_email_text": "Hi {{ username }}",
        }
        return Election.objects.create(**{**defaults, **overrides})

    def _member(self, username: str, *, membership_type: MembershipType | None = None) -> None:
        """Seed a membership old enough to clear the eligibility cutoff."""
        Membership.objects.create(
            target_username=username,
            membership_type=membership_type or self.individual_type,
            created_at=self.now - datetime.timedelta(days=200),
            expires_at=FAR_FUTURE,
        )

    def _committee_group_patch(self, *, member_usernames: list[str]):
        return patch_election_groups(
            FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": member_usernames})
        )

    def _start(self, election: Election) -> HttpResponse:
        return self.client.post(reverse("api-election-start", args=[election.id]))

    def _assert_start_blocked(self, response: HttpResponse, *, expected: str) -> None:
        self.assertEqual(response.status_code, 400)
        errors = response.json()["errors"]["__all__"]
        self.assertTrue(any(expected in error for error in errors), errors)

    def test_start_opens_election_issues_credentials_and_uses_snapshot_templates(self) -> None:
        started_at = self.now + datetime.timedelta(hours=3)
        election = self._draft_election()
        seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")
        for username in ("voter1", "alice", "nominator"):
            self._member(username)

        voter_user = FreeIPAUser("voter1", {"uid": ["voter1"], "memberof_group": [], "mail": ["voter1@example.com"]})

        with (
            patch_freeipa_users(ADMIN_USER, voter_user),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            deliver_mail_runs_inline(),
            patch("core.elections_services.start.timezone.now", return_value=started_at),
            patch(
                "core.mail_runner.send_voting_credential_email",
                autospec=True,
                return_value=None,
            ) as send_credential_email_mock,
        ):
            response = self._start(election)

        self.assertEqual(response.status_code, 200)
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.open)
        self.assertEqual(election.start_datetime, started_at)
        self.assertEqual(election.start_datetime.tzinfo, timezone.UTC)
        self.assertTrue(VotingCredential.objects.filter(election=election, freeipa_username="voter1").exists())

        # Snapshot templates should flow through the composed credential email path.
        self.assertEqual(send_credential_email_mock.call_args.kwargs["subject_template"], election.voting_email_subject)
        self.assertEqual(send_credential_email_mock.call_args.kwargs["html_template"], election.voting_email_html)
        self.assertEqual(send_credential_email_mock.call_args.kwargs["text_template"], election.voting_email_text)

    def test_start_is_atomic_on_credential_issuance_failure(self) -> None:
        election = self._draft_election()
        seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")
        for username in ("voter1", "alice", "nominator"):
            self._member(username)

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER),
            patch(
                "core.elections_services.start.issue_credentials_at_start_transition",
                side_effect=RuntimeError("credential issue failed"),
            ),
            self.assertRaises(RuntimeError),
        ):
            self._start(election)

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.draft)
        self.assertEqual(VotingCredential.objects.filter(election=election).count(), 0)

    def test_start_audit_entry_records_the_operator_as_actor(self) -> None:
        election = self._draft_election()
        seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")
        for username in ("voter1", "alice", "nominator"):
            self._member(username)

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            deliver_mail_runs_inline(),
        ):
            response = self._start(election)

        self.assertEqual(response.status_code, 200)
        audit = AuditLogEntry.objects.get(election=election, event_type="election_started")
        self.assertIsInstance(audit.payload, dict)
        self.assertEqual(audit.payload.get("actor"), "admin")

    def test_start_blocks_election_without_candidates(self) -> None:
        election = self._draft_election()
        self._member("voter1")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER):
            response = self._start(election)

        self._assert_start_blocked(response, expected="Add at least one candidate")
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.draft)

    def test_start_blocks_a_snapshot_that_could_report_who_opened_the_email(self) -> None:
        # A snapshot saved before the check existed would otherwise go to every voter at start.
        for html in TRACKING_HTML:
            with self.subTest(html=html):
                election = self._draft_election(voting_email_html=html)
                seed_row(Candidate, election=election, freeipa_username="alice", nominated_by="nominator")
                for username in ("voter1", "alice", "nominator"):
                    Membership.objects.get_or_create(
                        target_username=username,
                        membership_type=self.individual_type,
                        defaults={
                            "created_at": self.now - datetime.timedelta(days=200),
                            "expires_at": FAR_FUTURE,
                        },
                    )

                with patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER):
                    response = self._start(election)

                self._assert_start_blocked(response, expected="could report")
                election.refresh_from_db()
                self.assertEqual(election.status, Election.Status.draft)

    def test_start_blocks_self_nominating_candidate(self) -> None:
        election = self._draft_election()
        seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="alice")
        self._member("voter1")
        self._member("alice")

        with (
            self._committee_group_patch(member_usernames=[]),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER),
        ):
            response = self._start(election)

        self._assert_start_blocked(response, expected="Candidates cannot nominate themselves")
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.draft)
        self.assertFalse(VotingCredential.objects.filter(election=election).exists())

    def test_start_blocks_committee_member_candidates(self) -> None:
        election = self._draft_election()
        seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")
        for username in ("voter1", "alice", "nominator"):
            self._member(username)

        with (
            self._committee_group_patch(member_usernames=["alice"]),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER),
        ):
            response = self._start(election)

        self._assert_start_blocked(response, expected="Election committee members cannot be candidates")
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.draft)

    def test_start_blocks_committee_member_nominators(self) -> None:
        election = self._draft_election()
        seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="bob")
        for username in ("voter1", "alice", "bob"):
            self._member(username)

        with (
            self._committee_group_patch(member_usernames=["bob"]),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER),
        ):
            response = self._start(election)

        self._assert_start_blocked(response, expected="Election committee members cannot nominate candidates")
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.draft)

    def test_start_blocks_ineligible_candidates(self) -> None:
        election = self._draft_election()
        seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")
        self._member("voter1")
        self._member("nominator")

        with (
            self._committee_group_patch(member_usernames=[]),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER),
        ):
            response = self._start(election)

        self._assert_start_blocked(response, expected="Candidate is not eligible")
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.draft)

    def test_start_blocks_election_without_eligible_voters(self) -> None:
        election = self._draft_election()
        seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")

        with (
            self._committee_group_patch(member_usernames=[]),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER),
        ):
            response = self._start(election)

        self._assert_start_blocked(response, expected="No eligible voters were found for this election.")
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.draft)

    def _assert_start_blocked_without_credentials(self, election: Election, *, expected: str) -> None:
        seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")
        for username in ("voter1", "alice", "nominator"):
            self._member(username)

        with (
            self._committee_group_patch(member_usernames=[]),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER),
        ):
            response = self._start(election)

        self._assert_start_blocked(response, expected=expected)
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.draft)
        self.assertFalse(VotingCredential.objects.filter(election=election).exists())

    def test_start_leaves_nothing_behind_when_eligibility_cannot_be_checked(self) -> None:
        election = self._draft_election()
        seed_row(Candidate, election=election, freeipa_username="alice", nominated_by="nominator")
        for username in ("voter1", "alice", "nominator"):
            self._member(username)

        # No committee group, so nobody can be checked for disqualification.
        with patch_election_groups(), patch_freeipa_users(ADMIN_USER):
            response = self._start(election)

        self._assert_start_blocked(response, expected=COMMITTEE_GROUP_MISSING_MESSAGE)
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.draft)
        self.assertFalse(VotingCredential.objects.filter(election=election).exists())
        self.assertFalse(AuditLogEntry.objects.filter(election=election).exists())
        self.assertFalse(MailRun.objects.exists())

    def test_a_scheduled_start_skips_an_election_that_is_not_due_or_not_opted_in(self) -> None:
        # The job listed it as due; the manager changed it before the locked re-read.
        for label, changes in (
            ("opted out", {"auto_start_enabled": False, "start_datetime": self.now - datetime.timedelta(hours=1)}),
            ("moved later", {"auto_start_enabled": True}),
        ):
            with self.subTest(label):
                election = self._draft_election(**changes)

                self.assertEqual(start_scheduled_election(election_id=election.id), {"status": "skipped"})

                election.refresh_from_db()
                self.assertEqual(election.status, Election.Status.draft)
                self.assertFalse(AuditLogEntry.objects.filter(election=election).exists())

    def test_start_blocks_exclusion_group_allowing_more_winners_than_seats(self) -> None:
        election = self._draft_election(number_of_seats=2)
        seed_row(ExclusionGroup,election=election, name="Employees of X", max_elected=3)

        self._assert_start_blocked_without_credentials(election, expected="Employees of X")

    def test_start_blocks_end_in_the_past(self) -> None:
        election = self._draft_election(end_datetime=self.now - datetime.timedelta(hours=1))

        self._assert_start_blocked_without_credentials(election, expected="end date")

    def test_start_blocks_more_seats_than_the_tally_supports(self) -> None:
        election = self._draft_election(number_of_seats=10_001)

        self._assert_start_blocked_without_credentials(election, expected="seats")

    def _organization_nominated_election(
        self,
        *,
        organization_expires_at: datetime.datetime,
    ) -> tuple[Election, str]:
        election = self._draft_election()
        organization = Organization.objects.create(name="Infra Foundation", representative="")
        organization_nominator_id = f"org:{organization.id}"
        seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by=organization_nominator_id,
        )
        sponsor_type = MembershipType.objects.create(
            code="sponsor",
            name="Sponsor",
            description="",
            category_id="sponsorship",
            sort_order=1,
            enabled=True,
            votes=1,
        )
        self._member("voter1")
        self._member("alice")
        Membership.objects.create(
            target_organization=organization,
            membership_type=sponsor_type,
            created_at=self.now - datetime.timedelta(days=200),
            expires_at=organization_expires_at,
        )
        return election, organization_nominator_id

    def test_start_accepts_a_valid_organization_nominator(self) -> None:
        election, _ = self._organization_nominated_election(organization_expires_at=FAR_FUTURE)

        with (
            self._committee_group_patch(member_usernames=[]),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            deliver_mail_runs_inline(),
        ):
            response = self._start(election)

        self.assertEqual(response.status_code, 200)
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.open)

    def test_start_rejects_expired_organization_nominator_without_leaking_its_identifier(self) -> None:
        election, organization_nominator_id = self._organization_nominated_election(organization_expires_at=self.now)

        with (
            self._committee_group_patch(member_usernames=[]),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER),
        ):
            response = self._start(election)

        self.assertEqual(response.status_code, 400)
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.draft)

        nominator_errors = [
            error
            for error in response.json()["errors"]["__all__"]
            if error.startswith("One or more nominators are not eligible for this election:")
        ]
        self.assertEqual(len(nominator_errors), 1)
        self.assertNotIn(organization_nominator_id, nominator_errors[0])
        self.assertIn("Infra Foundation", nominator_errors[0])


class StartedElectionEditRedirectTests(TestCase):
    """The edit route is read-only once an election has been started."""

    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()

    def _open_election(self, *, name: str) -> Election:
        now = timezone.now()
        return Election.objects.create(
            name=name,
            description="",
            url="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=1,
            status=Election.Status.open,
        )

    def test_started_election_edit_redirects_to_detail_and_refuses_saves(self) -> None:
        election = self._open_election(name="Started election")
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        detail_url = reverse("election-detail", args=[election.id])

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER):
            get_response = self.client.get(reverse("election-edit", args=[election.id]))
            save_response = self.client.post(
                reverse("api-election-save-draft", args=[election.id]),
                data={"name": "Renamed election"},
            )

        self.assertRedirects(get_response, detail_url, fetch_redirect_response=False)
        self.assertEqual(save_response.status_code, 400)
        self.assertFalse(save_response.json()["ok"])
        election.refresh_from_db()
        self.assertEqual(election.name, "Started election")


class DraftExclusionGroupCapSaveTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        self.enterContext(
            patch_election_groups(FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []}))
        )
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

    def _save(self, election: Election, *, seats: int, group_max: int) -> HttpResponse:
        now = timezone.now()
        data = {
            "email_save_mode": "keep_existing",
            "name": election.name,
            "description": "",
            "url": "",
            "start_datetime": (now + datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
            "end_datetime": (now + datetime.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
            "number_of_seats": str(seats),
            "quorum": "10",
            "candidates-TOTAL_FORMS": "0",
            "candidates-INITIAL_FORMS": "0",
            "candidates-MIN_NUM_FORMS": "0",
            "candidates-MAX_NUM_FORMS": "1000",
            "groups-TOTAL_FORMS": "1",
            "groups-INITIAL_FORMS": "0",
            "groups-MIN_NUM_FORMS": "0",
            "groups-MAX_NUM_FORMS": "1000",
            "groups-0-name": "Employees of X",
            "groups-0-max_elected": str(group_max),
            "groups-0-DELETE": "",
        }
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=ADMIN_USER):
            return self.client.post(reverse("api-election-save-draft", args=[election.id]), data=data)

    def _draft(self) -> Election:
        now = timezone.now()
        return Election.objects.create(
            name="Draft",
            description="",
            url="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=2,
            status=Election.Status.draft,
        )

    def test_save_rejects_group_allowing_more_winners_than_seats(self) -> None:
        election = self._draft()

        response = self._save(election, seats=2, group_max=3)

        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.json()["group_errors"][0]["max_elected"])
        self.assertFalse(ExclusionGroup.objects.filter(election=election).exists())

    def test_save_accepts_group_cap_equal_to_seats(self) -> None:
        election = self._draft()

        response = self._save(election, seats=2, group_max=2)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(ExclusionGroup.objects.get(election=election).max_elected, 2)
