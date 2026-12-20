
import datetime
from unittest.mock import patch

from django.test import TestCase
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from post_office.models import STATUS as POST_OFFICE_STATUS
from post_office.models import Email

from core.elections_services import manifest
from core.elections_services.exports import build_public_audit_export
from core.freeipa.user import FreeIPAUser
from core.models import (
    AuditLogEntry,
    Ballot,
    Candidate,
    Election,
    ExclusionGroup,
    ExclusionGroupCandidate,
    VotingCredential,
)
from core.tests.ballot_chain import compute_chain_hash
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_email_templates,
    login_as_freeipa,
    patch_freeipa_users,
    seed_row,
)
from core.tokens import election_genesis_chain_hash


class AdminElectionLifecycleActionTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_email_templates()

    def test_admin_add_allows_zero_candidate_draft_creation(self) -> None:
        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})

        now = timezone.now()
        with patch_freeipa_users(admin_user):
            response = self.client.post(
                reverse("admin:core_election_add"),
                data={
                    "name": "Admin draft without candidates",
                    "description": "",
                    "url": "",
                    "start_datetime_0": (now + datetime.timedelta(days=1)).strftime("%Y-%m-%d"),
                    "start_datetime_1": "09:00:00",
                    "end_datetime_0": (now + datetime.timedelta(days=2)).strftime("%Y-%m-%d"),
                    "end_datetime_1": "09:00:00",
                    "number_of_seats": "1",
                    "quorum": "10",
                    "eligible_group_cn": "",
                    "voting_email_template": "",
                    "voting_email_subject": "",
                    "voting_email_html": "",
                    "voting_email_text": "",
                    "candidates-TOTAL_FORMS": "0",
                    "candidates-INITIAL_FORMS": "0",
                    "candidates-MIN_NUM_FORMS": "0",
                    "candidates-MAX_NUM_FORMS": "1000",
                    "_save": "Save",
                },
                follow=False,
            )

        self.assertEqual(response.status_code, 302)
        election = Election.objects.get(name="Admin draft without candidates")
        self.assertEqual(election.status, Election.Status.draft)
        self.assertFalse(Candidate.objects.filter(election=election).exists())

    def test_admin_change_allows_zero_candidate_draft_save(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Admin existing draft",
            description="",
            url="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=1,
            quorum=10,
            status=Election.Status.draft,
        )

        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})

        with patch_freeipa_users(admin_user):
            response = self.client.post(
                reverse("admin:core_election_change", args=[election.id]),
                data={
                    "name": "Admin existing draft updated",
                    "description": "",
                    "url": "",
                    "start_datetime_0": election.start_datetime.strftime("%Y-%m-%d"),
                    "start_datetime_1": election.start_datetime.strftime("%H:%M:%S"),
                    "end_datetime_0": election.end_datetime.strftime("%Y-%m-%d"),
                    "end_datetime_1": election.end_datetime.strftime("%H:%M:%S"),
                    "number_of_seats": str(election.number_of_seats),
                    "quorum": str(election.quorum),
                    "eligible_group_cn": "",
                    "voting_email_template": "",
                    "voting_email_subject": "",
                    "voting_email_html": "",
                    "voting_email_text": "",
                    "candidates-TOTAL_FORMS": "0",
                    "candidates-INITIAL_FORMS": "0",
                    "candidates-MIN_NUM_FORMS": "0",
                    "candidates-MAX_NUM_FORMS": "1000",
                    "_save": "Save",
                },
                follow=False,
            )

        self.assertEqual(response.status_code, 302)
        election.refresh_from_db()
        self.assertEqual(election.name, "Admin existing draft updated")
        self.assertEqual(election.status, Election.Status.draft)
        self.assertFalse(Candidate.objects.filter(election=election).exists())

    def test_admin_action_close_election_closes_and_anonymizes(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Admin close election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.open,
        )
        VotingCredential.objects.create(
            election=election,
            public_id="cred-1",
            freeipa_username="voter1",
            weight=1,
        )

        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})

        with patch_freeipa_users(admin_user):
            url = reverse("admin:core_election_changelist")
            resp = self.client.post(
                url,
                data={
                    "action": "close_elections_action",
                    "_selected_action": [str(election.id)],
                },
                follow=False,
            )

        self.assertEqual(resp.status_code, 302)
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.closed)
        credential = VotingCredential.objects.get(election=election)
        self.assertEqual(credential.public_id, "cred-1")
        self.assertIsNone(credential.freeipa_username)
        self.assertTrue(
            AuditLogEntry.objects.filter(election=election, event_type="election_closed", is_public=True).exists()
        )

    def test_admin_close_election_action_records_actor(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Admin close election actor",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.open,
        )
        VotingCredential.objects.create(
            election=election,
            public_id="cred-actor-1",
            freeipa_username="voter1",
            weight=1,
        )

        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})

        with patch_freeipa_users(admin_user):
            url = reverse("admin:core_election_changelist")
            response = self.client.post(
                url,
                data={
                    "action": "close_elections_action",
                    "_selected_action": [str(election.id)],
                },
                follow=False,
            )

        self.assertEqual(response.status_code, 302)
        closed_entry = AuditLogEntry.objects.filter(
            election=election,
            event_type="election_closed",
            is_public=True,
        ).latest("id")
        self.assertEqual(closed_entry.payload.get("actor"), "alice")

    def test_admin_action_tally_election_tallies_and_logs_public_rounds(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Admin tally election",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.closed,
        )
        c1 = seed_row(Candidate, election=election, freeipa_username="alice", nominated_by="nominator")
        c2 = seed_row(Candidate, election=election, freeipa_username="bob", nominated_by="nominator")
        ballot_hash = Ballot.compute_hash(
            election_id=election.id,
            credential_public_id="cred-x",
            ranking=[c1.id, c2.id],
            weight=1,
            nonce="0" * 32,
        )
        genesis_hash = election_genesis_chain_hash(election.id)
        chain_hash = compute_chain_hash(previous_chain_hash=genesis_hash, ballot_hash=ballot_hash)
        Ballot.objects.create(
            election=election,
            credential_public_id="cred-x",
            ranking=[c1.id, c2.id],
            weight=1,
            ballot_hash=ballot_hash,
            previous_chain_hash=genesis_hash,
            chain_hash=chain_hash,
        )

        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})

        with patch_freeipa_users(admin_user):
            url = reverse("admin:core_election_changelist")
            resp = self.client.post(
                url,
                data={
                    "action": "tally_elections_action",
                    "_selected_action": [str(election.id)],
                },
                follow=False,
            )

        self.assertEqual(resp.status_code, 302)
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.tallied)
        self.assertIn("elected", election.tally_result)

        algo = election.tally_result.get("algorithm")
        self.assertIsInstance(algo, dict)
        self.assertEqual(algo.get("name"), manifest.ELECTION_TALLY_ALGORITHM_NAME)
        self.assertEqual(algo.get("version"), manifest.ELECTION_TALLY_ALGORITHM_VERSION)

        completed = AuditLogEntry.objects.filter(
            election=election,
            event_type="tally_completed",
            is_public=True,
        ).order_by("timestamp", "id").last()
        self.assertIsNotNone(completed)
        completed_payload = completed.payload if isinstance(completed.payload, dict) else {}
        completed_algo = completed_payload.get("algorithm")
        self.assertIsInstance(completed_algo, dict)
        self.assertEqual(completed_algo.get("name"), manifest.ELECTION_TALLY_ALGORITHM_NAME)
        self.assertEqual(completed_algo.get("version"), manifest.ELECTION_TALLY_ALGORITHM_VERSION)

        public_export = build_public_audit_export(election=election)
        self.assertIsInstance(public_export.get("algorithm"), dict)
        self.assertEqual(public_export.get("algorithm", {}).get("name"), manifest.ELECTION_TALLY_ALGORITHM_NAME)
        self.assertEqual(
            public_export.get("algorithm", {}).get("version"), manifest.ELECTION_TALLY_ALGORITHM_VERSION
        )

        self.assertTrue(
            AuditLogEntry.objects.filter(election=election, event_type="tally_round", is_public=True).exists()
        )
        self.assertTrue(
            AuditLogEntry.objects.filter(election=election, event_type="tally_completed", is_public=True).exists()
        )

    def test_election_admin_status_is_readonly(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Readonly status election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.draft,
        )

        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})

        with patch_freeipa_users(admin_user):
            url = reverse("admin:core_election_change", args=[election.id])
            response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="status"')

    def test_ballots_and_voting_credentials_are_not_registered_in_admin(self) -> None:
        with self.assertRaises(NoReverseMatch):
            reverse("admin:core_votingcredential_changelist")

        with self.assertRaises(NoReverseMatch):
            reverse("admin:core_ballot_changelist")


class AdminStartedElectionGuardTests(TestCase):
    """The admin bypasses the views, so it must not let a started election's count configuration change."""

    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_email_templates()
        login_as_freeipa(self.client, "alice")
        self.admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})

    def _started(self, status: str) -> tuple[Election, Candidate, ExclusionGroup]:
        now = timezone.now()
        election = Election.objects.create(
            name="Guarded election",
            description="before",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=2,
            quorum=10,
            status=Election.Status.draft,
        )
        candidate = Candidate.objects.create(
            election=election, freeipa_username="alice", nominated_by="nom", description="before"
        )
        group = ExclusionGroup.objects.create(election=election, name="Employees", max_elected=1)
        ExclusionGroupCandidate.objects.create(exclusion_group=group, candidate=candidate)
        Election.objects.filter(pk=election.pk).update(status=status)
        election.refresh_from_db()
        return election, candidate, group

    def _election_form(self, election: Election, **overrides: str) -> dict[str, str]:
        return {
            "name": election.name,
            "description": election.description,
            "url": "",
            "start_datetime_0": election.start_datetime.strftime("%Y-%m-%d"),
            "start_datetime_1": election.start_datetime.strftime("%H:%M:%S"),
            "end_datetime_0": election.end_datetime.strftime("%Y-%m-%d"),
            "end_datetime_1": election.end_datetime.strftime("%H:%M:%S"),
            "number_of_seats": str(election.number_of_seats),
            "quorum": str(election.quorum),
            "eligible_group_cn": "",
            "voting_email_subject": "",
            "voting_email_html": "",
            "voting_email_text": "",
            "candidates-TOTAL_FORMS": "0",
            "candidates-INITIAL_FORMS": "0",
            "candidates-MIN_NUM_FORMS": "0",
            "candidates-MAX_NUM_FORMS": "1000",
            "_save": "Save",
            **overrides,
        }

    def test_started_election_change_form_only_applies_descriptive_fields(self) -> None:
        for status in (Election.Status.open, Election.Status.closed, Election.Status.tallied):
            with self.subTest(status=status):
                election, _candidate, _group = self._started(status)
                tampered = self._election_form(
                    election,
                    name="Renamed by admin",
                    url="https://example.com/info",
                    number_of_seats="1",
                    quorum="0",
                    eligible_group_cn="everyone",
                    voting_email_subject="Phish",
                    end_datetime_0="2099-01-01",
                    auto_end_enabled="on",
                )
                with patch_freeipa_users(self.admin_user):
                    response = self.client.post(
                        reverse("admin:core_election_change", args=[election.id]), data=tampered
                    )

                self.assertEqual(response.status_code, 302)
                after = Election.objects.get(pk=election.pk)
                self.assertEqual(after.name, "Renamed by admin")
                self.assertEqual(after.url, "https://example.com/info")
                for field in ("number_of_seats", "quorum", "eligible_group_cn", "end_datetime", "auto_end_enabled"):
                    self.assertEqual(getattr(after, field), getattr(election, field), field)
                self.assertEqual(after.voting_email_subject, election.voting_email_subject)
                Election.objects.filter(pk=election.pk).delete()

    def test_draft_change_form_still_edits_the_count_configuration(self) -> None:
        election, _candidate, _group = self._started(Election.Status.draft)
        with patch_freeipa_users(self.admin_user):
            response = self.client.post(
                reverse("admin:core_election_change", args=[election.id]),
                data=self._election_form(election, number_of_seats="3", quorum="20"),
            )

        self.assertEqual(response.status_code, 302)
        election.refresh_from_db()
        self.assertEqual((election.number_of_seats, election.quorum), (3, 20))

    def test_result_and_artifact_fields_are_never_editable_in_the_admin(self) -> None:
        for status in (Election.Status.draft, Election.Status.tallied):
            with self.subTest(status=status):
                election, _candidate, _group = self._started(status)
                with patch_freeipa_users(self.admin_user):
                    response = self.client.get(reverse("admin:core_election_change", args=[election.id]))
                for field in ("tally_result", "public_ballots_file", "artifacts_generated_at"):
                    self.assertNotContains(response, f'name="{field}"')
                Election.objects.filter(pk=election.pk).delete()

    def test_started_election_cannot_be_deleted_from_the_admin(self) -> None:
        election, _candidate, _group = self._started(Election.Status.closed)
        with patch_freeipa_users(self.admin_user):
            response = self.client.post(
                reverse("admin:core_election_delete", args=[election.id]), data={"post": "yes"}
            )
            self.assertEqual(response.status_code, 403)

            changelist = self.client.get(reverse("admin:core_election_changelist"))
            self.assertNotContains(changelist, 'value="delete_selected"')
            bulk = self.client.post(
                reverse("admin:core_election_changelist"),
                data={"action": "delete_selected", "_selected_action": [str(election.id)], "post": "yes"},
            )
        self.assertEqual(bulk.status_code, 302)
        self.assertTrue(Election.objects.filter(pk=election.pk).exists())

    def test_draft_election_can_still_be_deleted_from_the_admin(self) -> None:
        election, _candidate, _group = self._started(Election.Status.draft)
        with patch_freeipa_users(self.admin_user):
            response = self.client.post(
                reverse("admin:core_election_delete", args=[election.id]), data={"post": "yes"}
            )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Election.objects.filter(pk=election.pk).exists())

    def test_candidate_change_form_only_applies_description_and_url(self) -> None:
        election, candidate, _group = self._started(Election.Status.open)
        with patch_freeipa_users(self.admin_user):
            response = self.client.post(
                reverse("admin:core_candidate_change", args=[candidate.id]),
                data={
                    "election": str(election.id),
                    "freeipa_username": "mallory",
                    "nominated_by": "mallory",
                    "description": "after",
                    "url": "https://example.com/c",
                    "_save": "Save",
                },
            )

        self.assertEqual(response.status_code, 302)
        candidate.refresh_from_db()
        self.assertEqual((candidate.freeipa_username, candidate.nominated_by), ("alice", "nom"))
        self.assertEqual(candidate.description, "after")

    def test_candidate_cannot_be_added_to_a_started_election_from_the_admin(self) -> None:
        election, _candidate, _group = self._started(Election.Status.open)
        with patch_freeipa_users(self.admin_user):
            response = self.client.post(
                reverse("admin:core_candidate_add"),
                data={
                    "election": str(election.id),
                    "freeipa_username": "carol",
                    "nominated_by": "nom",
                    "description": "",
                    "url": "",
                    "_save": "Save",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Candidate.objects.filter(election=election, freeipa_username="carol").exists())

    def test_candidate_inline_on_started_election_cannot_add_rename_or_delete(self) -> None:
        election, candidate, _group = self._started(Election.Status.open)
        with patch_freeipa_users(self.admin_user):
            response = self.client.post(
                reverse("admin:core_election_change", args=[election.id]),
                data=self._election_form(
                    election,
                    **{
                        "candidates-TOTAL_FORMS": "2",
                        "candidates-INITIAL_FORMS": "1",
                        "candidates-0-id": str(candidate.id),
                        "candidates-0-election": str(election.id),
                        "candidates-0-freeipa_username": "mallory",
                        "candidates-0-nominated_by": "mallory",
                        "candidates-0-description": "after",
                        "candidates-0-url": "",
                        "candidates-1-election": str(election.id),
                        "candidates-1-freeipa_username": "carol",
                        "candidates-1-nominated_by": "nom",
                        "candidates-1-description": "",
                        "candidates-1-url": "",
                        "candidates-0-DELETE": "on",
                    },
                ),
            )

        self.assertIn(response.status_code, (200, 302))
        self.assertEqual(list(Candidate.objects.filter(election=election).values_list("freeipa_username", flat=True)), ["alice"])

    def test_exclusion_group_on_started_election_is_read_only_in_the_admin(self) -> None:
        election, candidate, group = self._started(Election.Status.closed)
        with patch_freeipa_users(self.admin_user):
            change = self.client.post(
                reverse("admin:core_exclusiongroup_change", args=[group.id]),
                data={
                    "election": str(election.id),
                    "name": "Renamed",
                    "max_elected": "2",
                    "group_candidates-TOTAL_FORMS": "0",
                    "group_candidates-INITIAL_FORMS": "0",
                    "group_candidates-MIN_NUM_FORMS": "0",
                    "group_candidates-MAX_NUM_FORMS": "1000",
                    "_save": "Save",
                },
            )
            delete = self.client.post(
                reverse("admin:core_exclusiongroup_delete", args=[group.id]), data={"post": "yes"}
            )
            add = self.client.post(
                reverse("admin:core_exclusiongroup_add"),
                data={
                    "election": str(election.id),
                    "name": "Extra",
                    "max_elected": "1",
                    "group_candidates-TOTAL_FORMS": "0",
                    "group_candidates-INITIAL_FORMS": "0",
                    "group_candidates-MIN_NUM_FORMS": "0",
                    "group_candidates-MAX_NUM_FORMS": "1000",
                    "_save": "Save",
                },
            )

        self.assertEqual(delete.status_code, 403)
        self.assertEqual(add.status_code, 200)
        self.assertEqual(change.status_code, 302)
        group.refresh_from_db()
        self.assertEqual((group.name, group.max_elected), ("Employees", 1))
        self.assertEqual(ExclusionGroup.objects.filter(election=election).count(), 1)
        self.assertTrue(ExclusionGroupCandidate.objects.filter(exclusion_group=group, candidate=candidate).exists())

    def test_exclusion_group_membership_inline_is_locked_on_started_election(self) -> None:
        _election, candidate, group = self._started(Election.Status.open)
        membership = ExclusionGroupCandidate.objects.get(exclusion_group=group)
        with patch_freeipa_users(self.admin_user):
            self.client.post(
                reverse("admin:core_exclusiongroup_change", args=[group.id]),
                data={
                    "election": str(group.election_id),
                    "name": group.name,
                    "max_elected": str(group.max_elected),
                    "group_candidates-TOTAL_FORMS": "1",
                    "group_candidates-INITIAL_FORMS": "1",
                    "group_candidates-MIN_NUM_FORMS": "0",
                    "group_candidates-MAX_NUM_FORMS": "1000",
                    "group_candidates-0-id": str(membership.id),
                    "group_candidates-0-exclusion_group": str(group.id),
                    "group_candidates-0-candidate": str(candidate.id),
                    "group_candidates-0-DELETE": "on",
                    "_save": "Save",
                },
            )
        self.assertTrue(ExclusionGroupCandidate.objects.filter(pk=membership.pk).exists())


class AdminElectionPrivacyTests(TestCase):
    """Superusers see when and where an election email went, never its credential or receipt."""

    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_email_templates()
        self.admin_user = FreeIPAUser(
            "alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": ["admins"]}
        )
        login_as_freeipa(self.client, "alice")

    def _email(self, *, context: dict[str, object] | None) -> Email:
        return Email.objects.create(
            from_email="noreply@example.com",
            to="voter@example.com",
            subject="Your vote receipt",
            message="TEXT-SECRET receipt ballot_hash",
            html_message='<p>HTML-SECRET <img src="cid:0123456789abcdef0123456789abcdef"></p>',
            context=context,
            status=Email.STATUS_CHOICES[0][0],
            backend_alias="default",
        )

    def _get(self, path: str):
        with patch_freeipa_users(self.admin_user):
            return self.client.get(path)

    def test_election_email_change_view_redacts_the_body_but_keeps_recipient_and_subject(self) -> None:
        email = self._email(context={"election_id": 7, "username": "voter"})

        resp = self._get(reverse("admin:post_office_email_change", args=[email.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "voter@example.com")
        self.assertContains(resp, "Your vote receipt")
        self.assertNotContains(resp, "TEXT-SECRET")
        self.assertNotContains(resp, "HTML-SECRET")

    def test_election_email_html_preview_and_inline_images_are_not_served(self) -> None:
        email = self._email(context={"election_id": 7, "username": "voter"})

        for path in (
            reverse("admin:post_office_email_preview", args=[email.pk]),
            reverse("admin:post_office_email_image", args=[email.pk, "0123456789abcdef0123456789abcdef"]),
        ):
            with self.subTest(path=path):
                resp = self._get(path)

                self.assertEqual(resp.status_code, 404)
                self.assertNotContains(resp, "HTML-SECRET", status_code=404)

    def test_election_email_changelist_still_lists_recipient_and_subject(self) -> None:
        email = self._email(context={"election_id": 7, "username": "voter"})

        resp = self._get(reverse("admin:post_office_email_changelist"))

        self.assertContains(resp, email.subject)
        self.assertContains(resp, "voter@example.com")

    def test_election_emails_cannot_be_readdressed_resent_or_requeued_in_the_admin(self) -> None:
        # The stored body is sent as stored: a changed `bcc` plus Resend would mail a voter's receipt or credential.
        email = self._email(context={"election_id": 7, "username": "voter"})
        Email.objects.filter(pk=email.pk).update(status=POST_OFFICE_STATUS.failed)
        change_url = reverse("admin:post_office_email_change", args=[email.pk])

        with patch_freeipa_users(self.admin_user), patch("post_office.models.Email.dispatch") as dispatch:
            edit = self.client.post(change_url, {"to": "voter@example.com", "bcc": "attacker@example.com"})
            resend = self.client.post(reverse("admin:resend", args=[email.pk]))
            requeue = self.client.post(
                reverse("admin:post_office_email_changelist"),
                {"action": "requeue", "_selected_action": [str(email.pk)]},
            )

        self.assertEqual(edit.status_code, 403)
        self.assertEqual(resend.status_code, 302)
        self.assertEqual(requeue.status_code, 302)
        dispatch.assert_not_called()
        email.refresh_from_db()
        self.assertEqual((email.bcc, email.status), ([], POST_OFFICE_STATUS.failed))

    def test_other_emails_stay_editable_and_requeueable_in_the_admin(self) -> None:
        email = self._email(context={"name": "Alice"})
        Email.objects.filter(pk=email.pk).update(status=POST_OFFICE_STATUS.failed)

        with patch_freeipa_users(self.admin_user):
            self.client.post(
                reverse("admin:post_office_email_changelist"),
                {"action": "requeue", "_selected_action": [str(email.pk)]},
            )

        email.refresh_from_db()
        self.assertEqual(email.status, POST_OFFICE_STATUS.queued)

    def test_other_emails_keep_their_body_in_the_admin(self) -> None:
        email = self._email(context={"name": "Alice"})

        resp = self._get(reverse("admin:post_office_email_change", args=[email.pk]))

        self.assertContains(resp, "TEXT-SECRET")

    def test_ballot_submitted_audit_rows_are_not_listed_or_viewable_in_the_admin(self) -> None:
        election = Election.objects.create(
            name="Open election",
            description="",
            start_datetime=timezone.now() - datetime.timedelta(days=1),
            end_datetime=timezone.now() + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        ballot_entry = AuditLogEntry.objects.create(
            election=election, event_type="ballot_submitted", payload={"ballot_hash": "h" * 64}, is_public=False
        )
        other_entry = AuditLogEntry.objects.create(
            election=election, event_type="election_started", payload={}, is_public=True
        )

        changelist = self._get(reverse("admin:core_auditlogentry_changelist"))
        ballot_view = self._get(reverse("admin:core_auditlogentry_change", args=[ballot_entry.pk]))
        other_view = self._get(reverse("admin:core_auditlogentry_change", args=[other_entry.pk]))

        self.assertEqual(changelist.status_code, 200)
        self.assertNotContains(changelist, "ballot_submitted</a>")
        self.assertContains(changelist, "election_started")
        self.assertEqual(ballot_view.status_code, 302)
        self.assertEqual(other_view.status_code, 200)

