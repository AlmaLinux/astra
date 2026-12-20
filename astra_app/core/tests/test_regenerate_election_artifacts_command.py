import datetime
import importlib.util
import io
import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone

from core.elections_services.exports import persist_public_ballots_file
from core.models import Ballot, Candidate, Election
from core.tests.ballot_chain import compute_chain_hash
from core.tests.utils_test_data import seed_row
from core.tokens import election_genesis_chain_hash


class RegenerateElectionArtifactsCommandTests(TestCase):
    def _tallied_election(self, name: str) -> Election:
        now = timezone.now()
        election = Election.objects.create(
            name=name,
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
        )
        persist_public_ballots_file(election=election)
        return election

    def _delete_artifacts(self, election: Election) -> None:
        default_storage.delete(election.public_ballots_file.name)

    def _run(self, *args: str) -> None:
        call_command("regenerate_election_artifacts", *args, stdout=StringIO())

    def test_rebuilds_deleted_artifacts_and_leaves_intact_ones_alone(self) -> None:
        deleted = self._tallied_election("Deleted artifacts")
        intact = self._tallied_election("Intact artifacts")
        intact_generated_at = intact.artifacts_generated_at
        self._delete_artifacts(deleted)

        self._run()

        deleted.refresh_from_db()
        intact.refresh_from_db()
        self.assertTrue(default_storage.exists(deleted.public_ballots_file.name))
        self.assertEqual(intact.artifacts_generated_at, intact_generated_at)

    def test_named_election_is_rebuilt_even_when_its_files_exist(self) -> None:
        election = self._tallied_election("Named election")
        before = election.artifacts_generated_at

        self._run(str(election.pk))

        election.refresh_from_db()
        self.assertGreater(election.artifacts_generated_at, before)

    def test_rebuilds_the_file_of_a_closed_election_whose_close_time_save_failed(self) -> None:
        election = self._tallied_election("Closed election")
        Election.objects.filter(pk=election.pk).update(status=Election.Status.closed, public_ballots_file="")

        self._run()

        election.refresh_from_db()
        self.assertTrue(default_storage.exists(election.public_ballots_file.name))

    def test_rebuilt_file_of_a_version_1_election_passes_the_chain_verifier(self) -> None:
        """The two 1.0 production elections: their stored files predate the root fields and are rebuilt once."""
        now = timezone.now()
        election = Election.objects.create(
            name="Version 1 election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )
        candidate = seed_row(Candidate, election=election, freeipa_username="alice", nominated_by="nominator")
        previous = election_genesis_chain_hash(election.id)
        for credential in ("cred-1", "cred-2"):
            ballot_hash = Ballot.compute_hash(
                election_id=election.id, credential_public_id=credential, ranking=[candidate.id], weight=1, nonce="1" * 32
            )
            ballot = Ballot.objects.create(
                election=election,
                credential_public_id=credential,
                ranking=[candidate.id],
                weight=1,
                ballot_hash=ballot_hash,
                previous_chain_hash=previous,
                chain_hash=compute_chain_hash(previous_chain_hash=previous, ballot_hash=ballot_hash),
            )
            previous = ballot.chain_hash
        election.public_ballots_file.save(
            "public-ballots.json",
            ContentFile(json.dumps({"ballots": [], "chain_head": previous}).encode()),
            save=True,
        )

        self._run(str(election.pk))

        election.refresh_from_db()
        with default_storage.open(election.public_ballots_file.name) as stored:
            export = json.load(stored)
        spec = importlib.util.spec_from_file_location(
            "verify_ballot_chain_script", Path(__file__).resolve().parents[1] / "static" / "verify-ballot-chain.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        output = io.StringIO()
        with redirect_stdout(output):
            code = module.verify_chain(
                export=export,
                audit_data=None,
                election_id=election.id,
                ballot_receipt_code="",
                previous_ledger_hash="",
                final_chain_head="",
                my_current_ledger_hash="",
                my_ranking="",
                my_weight=None,
            )

        # Exit 4 is "nothing failed, but not everything could be checked" (no audit file given).
        self.assertNotIn("✗", output.getvalue())
        self.assertEqual(code, module.EXIT_INCOMPLETE)

    def test_refuses_elections_that_are_not_closed_or_tallied(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Still open",
            description="",
            start_datetime=now,
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        with self.assertRaises(CommandError):
            self._run(str(election.pk))
        with self.assertRaises(CommandError):
            self._run("999999")
