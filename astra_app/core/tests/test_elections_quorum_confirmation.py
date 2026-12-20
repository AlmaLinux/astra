import datetime
import json
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.elections_services import ElectionError
from core.elections_services.close_tally import close_election, tally_election
from core.freeipa.user import FreeIPAUser
from core.models import Ballot, Candidate, Election, VotingCredential
from core.permissions import ASTRA_ADD_ELECTION
from core.tests.ballot_chain import compute_chain_hash
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_email_templates,
    grant_permission,
    login_as_freeipa,
    seed_row,
)
from core.tokens import election_genesis_chain_hash


def setUpModule() -> None:
    ensure_core_categories()
    ensure_email_templates()


def _election(*, status: str, quorum: int, ballots: int, voters: int = 4) -> Election:
    """An election of ``voters`` equal-weight voters, ``ballots`` of whom have voted for the first candidate."""
    now = timezone.now()
    election = Election.objects.create(
        name="Quorum confirmation election",
        description="",
        start_datetime=now - datetime.timedelta(days=2),
        end_datetime=now - datetime.timedelta(days=1),
        number_of_seats=1,
        quorum=quorum,
        status=status,
    )
    alice = seed_row(Candidate, election=election, freeipa_username="alice", nominated_by="nominator")
    seed_row(Candidate, election=election, freeipa_username="bob", nominated_by="nominator")
    for n in range(voters):
        VotingCredential.objects.create(election=election, public_id=f"cred-{n}", freeipa_username=f"voter{n}", weight=1)
    for n in range(ballots):
        ballot_hash = Ballot.compute_hash(
            election_id=election.id,
            credential_public_id=f"cred-{n}",
            ranking=[alice.id],
            weight=1,
            nonce="0" * 32,
        )
        previous = Ballot.objects.latest_chain_head_hash_for_election(election=election) or election_genesis_chain_hash(
            election.id
        )
        Ballot.objects.create(
            election=election,
            credential_public_id=f"cred-{n}",
            ranking=[alice.id],
            weight=1,
            ballot_hash=ballot_hash,
            previous_chain_hash=previous,
            chain_hash=compute_chain_hash(previous_chain_hash=previous, ballot_hash=ballot_hash),
        )
    return election


class TallyGuardTests(TestCase):
    def test_zero_ballot_election_is_never_tallied(self) -> None:
        # Brief 092: with no ballots the "winners" would be picked by tie-break uuid. Not even a
        # confirmation lets it through, and quorum is not required here so only the zero count applies.
        election = _election(status=Election.Status.closed, quorum=0, ballots=0)

        with self.assertRaisesRegex(ElectionError, "no ballots"):
            tally_election(election=election, confirm_without_quorum=True)

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.closed)
        self.assertFalse(election.tally_result)

    def test_unmet_quorum_needs_confirmation_to_tally(self) -> None:
        election = _election(status=Election.Status.closed, quorum=50, ballots=1)

        with self.assertRaisesRegex(ElectionError, "Quorum is not met: 1 of 2 required voters"):
            tally_election(election=election)

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.closed)

        tally_election(election=election, confirm_without_quorum=True)

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.tallied)

    def test_met_quorum_tallies_without_confirmation(self) -> None:
        election = _election(status=Election.Status.closed, quorum=50, ballots=2)

        tally_election(election=election)

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.tallied)

    def test_unmet_quorum_needs_confirmation_to_close(self) -> None:
        election = _election(status=Election.Status.open, quorum=50, ballots=1)

        with self.assertRaisesRegex(ElectionError, "Quorum is not met"):
            close_election(election=election)

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.open)

        close_election(election=election, confirm_without_quorum=True)

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.closed)

    def test_tally_reads_ballots_in_a_fixed_order(self) -> None:
        # Brief 092 item 4: the totals are sums of rounded products, so summation order changes the
        # published digits. The export is in id order and a verifier must be able to match it.
        election = _election(status=Election.Status.closed, quorum=0, ballots=2)

        with CaptureQueriesContext(connection) as queries:
            tally_election(election=election)

        ballot_reads = [q["sql"] for q in queries if 'FROM "core_ballot"' in q["sql"] and '"ranking"' in q["sql"]]
        self.assertTrue(ballot_reads)
        self.assertTrue(all('ORDER BY "core_ballot"."id"' in sql for sql in ballot_reads), ballot_reads)


class ConcludeAndTallyApiQuorumTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        patcher = patch("core.freeipa.user.FreeIPAUser.get", return_value=admin)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _post(self, route: str, election: Election, **body: object) -> object:
        return self.client.post(
            reverse(route, args=[election.id]),
            data=json.dumps({"confirm": election.name, **body}),
            content_type="application/json",
        )

    def test_conclude_without_quorum_is_rejected_until_confirmed(self) -> None:
        election = _election(status=Election.Status.open, quorum=50, ballots=1)

        response = self._post("api-election-conclude", election, skip_tally=True)

        self.assertEqual(response.status_code, 400)
        self.assertIn("Quorum is not met", response.json()["error"])
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.open)

        response = self._post("api-election-conclude", election, skip_tally=True, confirm_without_quorum=True)

        self.assertEqual(response.status_code, 200)
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.closed)

    def test_confirmed_conclude_also_tallies_without_quorum(self) -> None:
        election = _election(status=Election.Status.open, quorum=50, ballots=1)

        response = self._post("api-election-conclude", election, confirm_without_quorum=True)

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["tally_error"])
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.tallied)

    def test_conclude_with_zero_ballots_closes_but_reports_why_it_was_not_tallied(self) -> None:
        election = _election(status=Election.Status.open, quorum=0, ballots=0)

        response = self._post("api-election-conclude", election)

        self.assertEqual(response.status_code, 200)
        self.assertIn("no ballots", response.json()["tally_error"])
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.closed)

    def test_tally_without_quorum_is_rejected_until_confirmed(self) -> None:
        election = _election(status=Election.Status.closed, quorum=50, ballots=1)

        response = self._post("api-election-tally", election)

        self.assertEqual(response.status_code, 400)
        self.assertIn("Quorum is not met", response.json()["error"])

        response = self._post("api-election-tally", election, confirm_without_quorum=True)

        self.assertEqual(response.status_code, 200)
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.tallied)
