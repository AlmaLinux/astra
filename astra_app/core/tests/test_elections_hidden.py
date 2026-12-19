import datetime
import hashlib
import json

from django.core.files.base import ContentFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.models import AuditLogEntry, Ballot, Candidate, Election, VotingCredential
from core.permissions import ASTRA_ADD_ELECTION
from core.tests.utils_test_data import grant_permission, login_as_freeipa, patch_freeipa_users, seed_row


class HideElectionAdminActionTests(TestCase):
    """The admin "Hide from users" action: the soft delete that keeps every stored record."""

    def _hide(self, *elections: Election):
        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        with patch_freeipa_users(admin_user):
            return self.client.post(
                reverse("admin:core_election_changelist"),
                data={
                    "action": "hide_elections_from_users_action",
                    "_selected_action": [str(election.id) for election in elections],
                },
                follow=True,
            )

    def _election(self, status: str) -> Election:
        now = timezone.now()
        return Election.objects.create(
            name=f"{status} election",
            start_datetime=now - datetime.timedelta(days=3),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=status,
        )

    def test_hiding_a_tallied_election_keeps_everything_that_was_stored(self) -> None:
        election = self._election(Election.Status.tallied)
        candidate = seed_row(Candidate, election=election, freeipa_username="bob", nominated_by="carol")
        credential = VotingCredential.objects.create(
            election=election, public_id="cred-1", freeipa_username=None, weight=1
        )
        Ballot.objects.create(
            election=election,
            credential_public_id="cred-1",
            ranking=[candidate.id],
            weight=1,
            ballot_hash="a" * 64,
            previous_chain_hash="b" * 64,
            chain_hash="c" * 64,
        )
        election.public_ballots_file.save("public-ballots.json", ContentFile(b"{}"), save=True)
        stored_name = election.public_ballots_file.name
        AuditLogEntry.objects.create(election=election, event_type="election_closed", is_public=True)

        response = self._hide(election)

        self.assertEqual(response.status_code, 200)
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.deleted)
        self.assertEqual(election.public_ballots_file.name, stored_name)
        self.assertTrue(election.public_ballots_file.storage.exists(stored_name))
        self.assertTrue(Candidate.objects.filter(pk=candidate.pk).exists())
        self.assertTrue(VotingCredential.objects.filter(pk=credential.pk).exists())
        self.assertEqual(Ballot.objects.filter(election=election).count(), 1)
        self.assertTrue(AuditLogEntry.objects.filter(election=election, event_type="election_closed").exists())

    def test_hiding_is_recorded_privately_with_the_actor_and_previous_status(self) -> None:
        election = self._election(Election.Status.closed)

        self._hide(election)

        entry = AuditLogEntry.objects.get(election=election, event_type="election_hidden")
        self.assertFalse(entry.is_public)
        self.assertEqual(entry.payload, {"actor": "alice", "previous_status": Election.Status.closed})

    def test_an_open_election_is_refused(self) -> None:
        election = self._election(Election.Status.open)

        response = self._hide(election)

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.open)
        self.assertContains(response, "Close the election before hiding it")
        self.assertFalse(AuditLogEntry.objects.filter(election=election, event_type="election_hidden").exists())

    def test_hiding_twice_does_not_log_twice(self) -> None:
        election = self._election(Election.Status.tallied)

        self._hide(election)
        self._hide(election)

        self.assertEqual(AuditLogEntry.objects.filter(election=election, event_type="election_hidden").count(), 1)


class HiddenElectionVisibilityTests(TestCase):
    """A hidden election is gone from every user-facing page and API, managers included."""

    def setUp(self) -> None:
        super().setUp()
        now = timezone.now()
        self.election = Election.objects.create(
            name="Hidden election",
            start_datetime=now - datetime.timedelta(days=3),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.deleted,
            tally_result={"quota": "1", "elected": [], "eliminated": [], "forced_excluded": [], "rounds": []},
        )
        login_as_freeipa(self.client, "manager")
        grant_permission("manager", ASTRA_ADD_ELECTION)
        self.manager = FreeIPAUser("manager", {"uid": ["manager"], "memberof_group": []})

    def test_hidden_election_is_not_listed(self) -> None:
        with patch_freeipa_users(self.manager):
            response = self.client.get(reverse("api-elections"), HTTP_ACCEPT="application/json")

        self.assertEqual(json.loads(response.content)["items"], [])

    def test_hidden_election_pages_and_exports_are_404(self) -> None:
        for route in (
            "election-detail",
            "election-vote",
            "election-audit-log",
            "election-public-ballots",
            "election-public-audit",
            "api-election-detail-page",
            "api-election-audit-log",
            "api-election-audit-summary",
        ):
            with self.subTest(route=route), patch_freeipa_users(self.manager):
                response = self.client.get(reverse(route, args=[self.election.id]), HTTP_ACCEPT="application/json")

            self.assertEqual(response.status_code, 404)

    def test_receipt_of_a_ballot_in_a_hidden_election_is_not_found(self) -> None:
        ballot_hash = hashlib.sha256(b"receipt").hexdigest()
        Ballot.objects.create(
            election=self.election,
            credential_public_id="cred-1",
            ranking=[1],
            weight=1,
            ballot_hash=ballot_hash,
            previous_chain_hash="b" * 64,
            chain_hash="c" * 64,
        )

        with patch_freeipa_users(self.manager):
            response = self.client.post(
                reverse("api-ballot-verify"),
                data=json.dumps({"receipt": ballot_hash}),
                content_type="application/json",
            )

        payload = json.loads(response.content)
        self.assertFalse(payload["found"])
        self.assertIsNone(payload["election"])
