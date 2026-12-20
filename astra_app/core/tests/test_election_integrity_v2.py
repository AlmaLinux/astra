"""The integrity gaps of chain version 2 the security review found, each as a behaviour test.

Covers what the ranking digest in the chain, the attested manifest as the count's source, the
database-level insert checks and the one-way status add.
"""

import datetime
import hashlib
import importlib.util
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import override
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse

from core.election_chain import election_genesis_hash
from core.elections_meek import tally_meek
from core.elections_services import ElectionError
from core.elections_services.ballots import submit_ballot
from core.elections_services.close_tally import close_election, tally_election
from core.elections_services.exports import build_public_audit_export, build_public_ballots_export
from core.elections_timestamping import get_public_payload
from core.models import (
    AuditLogEntry,
    Ballot,
    Candidate,
    Election,
    VotingCredential,
)
from core.tests.test_election_close_privacy import _DraftElectionCase
from core.tests.utils_test_data import patch_freeipa_users, seed_row
from core.tokens import election_chain_next_hash


@contextmanager
def election_freeze_trigger_disabled() -> Iterator[None]:
    """Play the writer the freeze trigger stops (a database owner could drop it), to test what comes next."""
    # ALTER TABLE refuses while the test's own transaction has deferred foreign key checks pending.
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("ALTER TABLE core_election DISABLE TRIGGER core_election_freeze_started_trg")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute("ALTER TABLE core_election ENABLE TRIGGER core_election_freeze_started_trg")


def _load_chain_verifier():
    path = Path(__file__).resolve().parents[1] / "static" / "verify-ballot-chain.py"
    spec = importlib.util.spec_from_file_location("verify_ballot_chain_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _StartedElectionCase(_DraftElectionCase):
    """A started (chain version 2) election with a credential per voter, and no ballots yet."""

    def setUp(self) -> None:
        super().setUp()
        # A second candidate, so that a seat count changed behind the manifest's back changes the result.
        seed_row(Candidate, election=self.election, freeipa_username="voter1", nominated_by="nominator")
        self._start()
        self.election.refresh_from_db()
        self.alice = Candidate.objects.get(election=self.election, freeipa_username="alice")
        self.credentials = list(VotingCredential.objects.filter(election=self.election).order_by("id"))

    def _vote(self, credential: VotingCredential | None = None, ranking: list[int] | None = None) -> Ballot:
        credential = credential or self.credentials[0]
        return submit_ballot(
            election=self.election, credential_public_id=credential.public_id, ranking=ranking or [self.alice.id]
        ).ballot

    def _head(self) -> str:
        return Ballot.objects.latest_chain_head_hash_for_election(election=self.election) or election_genesis_hash(
            election=self.election
        )

    def _insert(self, **overrides: object) -> Ballot:
        """A ballot row that is valid unless the overrides say otherwise, written straight to the table."""
        credential = self.credentials[0]
        fields: dict[str, object] = {
            "election": self.election,
            "credential_public_id": credential.public_id,
            "ranking": [self.alice.id],
            "weight": credential.weight,
            "ballot_hash": hashlib.sha256(b"row").hexdigest(),
            "previous_chain_hash": self._head(),
            "chain_hash": hashlib.sha256(b"chain").hexdigest(),
        }
        fields.update(overrides)
        with transaction.atomic():
            return Ballot.objects.create(**fields)


class ChainCommitsToRankingTests(_StartedElectionCase):
    def test_a_started_election_chain_hash_commits_to_the_ranking_and_weight(self) -> None:
        ballot = self._vote()

        content = hashlib.sha256(
            json.dumps(
                {"ranking": [self.alice.id], "supersedes": "", "weight": ballot.weight},
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        self.assertEqual(
            ballot.chain_hash,
            hashlib.sha256(f"{ballot.previous_chain_hash}:{ballot.ballot_hash}:{content}".encode()).hexdigest(),
        )

    def test_the_ballots_export_carries_the_candidate_ids_the_verifier_recomputes_from(self) -> None:
        self._vote()
        close_election(election=self.election)

        (row,) = build_public_ballots_export(election=Election.objects.get(pk=self.election.pk))["ballots"]

        self.assertEqual(row["ranking"], ["alice"])
        self.assertEqual(row["ranking_candidate_ids"], [self.alice.id])

    def test_a_legacy_election_keeps_the_original_chain_formula(self) -> None:
        legacy = Election.objects.create(
            name="Legacy",
            start_datetime=self.election.start_datetime,
            end_datetime=self.election.end_datetime,
            status=Election.Status.open,
        )
        candidate = seed_row(Candidate, election=legacy, freeipa_username="alice", nominated_by="nominator")
        credential = VotingCredential.objects.create(
            election=legacy, public_id="legacy-cred", freeipa_username="voter1", weight=1
        )

        ballot = submit_ballot(
            election=legacy, credential_public_id=credential.public_id, ranking=[candidate.id]
        ).ballot

        self.assertEqual(
            ballot.chain_hash,
            election_chain_next_hash(previous_chain_hash=ballot.previous_chain_hash, ballot_hash=ballot.ballot_hash),
        )


class CountComesFromTheManifestTests(_StartedElectionCase):
    def test_the_manifest_records_the_electorate_size_and_weight(self) -> None:
        manifest = self.election.config_manifest

        self.assertEqual(manifest["credential_count"], len(self.credentials))
        self.assertEqual(manifest["eligible_weight_total"], sum(c.weight for c in self.credentials))

    def test_the_tally_uses_the_manifest_seats_not_the_live_row(self) -> None:
        self._vote()
        close_election(election=self.election)
        with election_freeze_trigger_disabled():
            Election.objects.filter(pk=self.election.pk).update(number_of_seats=2)

        result = tally_election(election=Election.objects.get(pk=self.election.pk))

        self.assertEqual(result["elected"], [self.alice.id])
        self.assertEqual(Election.objects.get(pk=self.election.pk).config_manifest["number_of_seats"], 1)

    def test_the_tally_uses_the_manifests_tally_rule_not_the_current_constants(self) -> None:
        self._vote()
        close_election(election=self.election)
        attested = self.election.config_manifest["tally_rule"]

        # A later release changes the parameters; a recount must still use the attested ones.
        with (
            patch("core.elections_services.manifest.MEEK_DEFAULT_MAX_ITERATIONS", 7),
            patch("core.elections_meek.tally_meek", wraps=tally_meek) as spy,
        ):
            result = tally_election(election=Election.objects.get(pk=self.election.pk))

        self.assertEqual(spy.call_args.kwargs["max_iterations"], attested["max_iterations"])
        self.assertEqual(result["algorithm"]["max_iterations"], attested["max_iterations"])
        self.assertNotIn("epsilon", result["algorithm"])
        self.assertNotIn("tie_tolerance", result["algorithm"])

    def test_a_new_tally_points_at_the_page_of_the_version_that_counted_it(self) -> None:
        self._vote()
        close_election(election=self.election)

        result = tally_election(election=Election.objects.get(pk=self.election.pk))

        self.assertEqual(
            result["algorithm"]["specification"]["url_path"],
            reverse("election-algorithm-version", args=[result["algorithm"]["version"]]),
        )

    def test_an_election_attested_to_another_algorithm_version_is_not_tallied(self) -> None:
        self._vote()
        close_election(election=self.election)

        with patch("core.elections_services.close_tally.ELECTION_TALLY_ALGORITHM_VERSION", "3.0"):
            with self.assertRaisesMessage(ElectionError, "algorithm"):
                tally_election(election=Election.objects.get(pk=self.election.pk))

        self.assertEqual(Election.objects.get(pk=self.election.pk).status, Election.Status.closed)

    def test_names_in_results_come_from_the_manifest_not_the_live_candidate_rows(self) -> None:
        self._vote()
        close_election(election=self.election)
        tally_election(election=Election.objects.get(pk=self.election.pk))
        # A database writer renames the candidate; the attested manifest still says alice.
        Candidate.objects.filter(pk=self.alice.pk).update(freeipa_username="mallory")

        with patch_freeipa_users(*self.users):
            response = self.client.get(reverse("api-election-audit-summary", args=[self.election.id]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual([user["username"] for user in response.json()["summary"]["tally_elected_users"]], ["alice"])
        row = build_public_ballots_export(election=Election.objects.get(pk=self.election.pk))["ballots"][0]
        self.assertEqual(row["ranking"], ["alice"])

    def test_the_audit_export_summary_matches_the_manifest(self) -> None:
        with election_freeze_trigger_disabled():
            Election.objects.filter(pk=self.election.pk).update(number_of_seats=3)
        export = build_public_audit_export(election=Election.objects.get(pk=self.election.pk))["election"]

        self.assertEqual(export["number_of_seats"], export["config_manifest"]["number_of_seats"])


class OtherAlgorithmNameTests(_StartedElectionCase):
    """An election a release with other rules started: its manifest attests this version under another name."""

    ATTESTED_NAME = "Meek STV (High-Precision Variant)"

    @override
    def _start(self, *, deliver: bool = True) -> dict[str, object]:
        with patch("core.elections_services.manifest.ELECTION_TALLY_ALGORITHM_NAME", self.ATTESTED_NAME):
            return super()._start(deliver=deliver)

    def test_an_election_attested_to_another_algorithm_name_is_not_tallied(self) -> None:
        self.assertEqual(self.election.config_manifest["tally_rule"]["algorithm"], self.ATTESTED_NAME)
        self._vote()
        close_election(election=self.election)

        # The rules it attested are not the ones this release counts with.
        with self.assertRaisesMessage(ElectionError, f"{self.ATTESTED_NAME} algorithm version 2.0"):
            tally_election(election=Election.objects.get(pk=self.election.pk))

        self.assertEqual(Election.objects.get(pk=self.election.pk).status, Election.Status.closed)


class BallotInsertTriggerTests(_StartedElectionCase):
    @contextmanager
    def _rejected(self) -> Iterator[None]:
        with self.assertRaises(DatabaseError):
            yield

    def test_a_ballot_cannot_be_inserted_into_a_closed_election(self) -> None:
        self._vote()
        close_election(election=self.election)

        with self._rejected():
            self._insert(credential_public_id=self.credentials[1].public_id, previous_chain_hash=self._head())

    def test_a_ballot_must_extend_the_current_chain_head(self) -> None:
        self._vote()

        with self._rejected():
            self._insert(credential_public_id=self.credentials[1].public_id, previous_chain_hash="a" * 64)

    def test_the_first_ballot_must_extend_the_attested_genesis(self) -> None:
        with self._rejected():
            self._insert(previous_chain_hash="a" * 64)

    def test_a_ballot_needs_a_credential_of_the_election(self) -> None:
        with self._rejected():
            self._insert(credential_public_id="not-a-credential")

    def test_a_ballot_must_carry_its_credentials_weight(self) -> None:
        with self._rejected():
            self._insert(weight=self.credentials[0].weight + 49)

    def test_a_valid_row_is_accepted(self) -> None:
        self.assertEqual(self._insert().election_id, self.election.id)

    def test_a_voter_can_still_re_vote_and_supersede_the_earlier_ballot(self) -> None:
        first = self._vote()
        second = self._vote()

        first.refresh_from_db()
        self.assertEqual(first.superseded_by_id, second.id)
        self.assertIsNone(second.superseded_by_id)

    def test_a_ballot_hash_cannot_appear_twice_in_an_election(self) -> None:
        first = self._vote()

        with self.assertRaises(IntegrityError):
            self._insert(
                credential_public_id=self.credentials[1].public_id,
                previous_chain_hash=first.chain_hash,
                ballot_hash=first.ballot_hash,
            )


class StatusOnlyMovesForwardTests(_StartedElectionCase):
    def test_a_closed_or_tallied_election_cannot_be_reopened_or_moved_back(self) -> None:
        self._vote()
        close_election(election=self.election)
        election = Election.objects.get(pk=self.election.pk)

        for backwards in (Election.Status.open, Election.Status.draft):
            election.status = backwards
            with self.assertRaises(ValidationError):
                election.save()

        tally_election(election=Election.objects.get(pk=self.election.pk))
        election = Election.objects.get(pk=self.election.pk)
        election.status = Election.Status.closed
        with self.assertRaises(ValidationError):
            election.save(update_fields=["status"])

    def test_status_still_moves_forward(self) -> None:
        self._vote()
        close_election(election=self.election)

        tally_election(election=Election.objects.get(pk=self.election.pk))

        self.assertEqual(Election.objects.get(pk=self.election.pk).status, Election.Status.tallied)
        self.assertTrue(AuditLogEntry.objects.filter(election=self.election, event_type="tally_completed").exists())

    def test_close_and_tally_record_when_they_happened_for_the_verifier_to_compare_with_the_signing_time(self) -> None:
        self._vote()
        close_election(election=self.election)
        tally_election(election=Election.objects.get(pk=self.election.pk))

        for event_type in ("election_closed", "tally_completed"):
            entry = AuditLogEntry.objects.get(election=self.election, event_type=event_type)
            recorded = datetime.datetime.fromisoformat(entry.payload["transitioned_at"])
            self.assertLess(abs(entry.timestamp - recorded), datetime.timedelta(minutes=1), event_type)
            self.assertIn("transitioned_at", get_public_payload(entry), event_type)
