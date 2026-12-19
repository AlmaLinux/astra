import datetime
from io import StringIO

from django.core.files.storage import default_storage
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone

from core.elections_services import persist_public_election_artifacts
from core.models import Election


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
        persist_public_election_artifacts(election=election)
        return election

    def _delete_artifacts(self, election: Election) -> None:
        default_storage.delete(election.public_ballots_file.name)
        default_storage.delete(election.public_audit_file.name)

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
        self.assertTrue(default_storage.exists(deleted.public_audit_file.name))
        self.assertEqual(intact.artifacts_generated_at, intact_generated_at)

    def test_named_election_is_rebuilt_even_when_its_files_exist(self) -> None:
        election = self._tallied_election("Named election")
        before = election.artifacts_generated_at

        self._run(str(election.pk))

        election.refresh_from_db()
        self.assertGreater(election.artifacts_generated_at, before)

    def test_refuses_elections_that_are_not_tallied(self) -> None:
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
