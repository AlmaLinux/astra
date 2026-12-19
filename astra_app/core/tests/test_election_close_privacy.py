"""What an election leaves behind once it has closed: nothing may re-link a voter to a ballot.

Each test covers one channel the security review found: mail run recipients, exact submit times
in the private audit rows, an in-flight mail batch racing the close, the public end-extension
payload and the checkpoint schedule.
"""

import datetime
import json
from unittest.mock import patch

from django.db import connection
from django.test import override_settings
from django.urls import reverse
from post_office.models import Email

from core.elections_services import (
    close_election,
    extend_election_end_datetime,
    record_chain_head_checkpoints,
    submit_ballot,
)
from core.mail_runner import process_mail_runs
from core.models import (
    AuditLogEntry,
    Ballot,
    Candidate,
    Election,
    MailRun,
    MailRunKind,
    MailRunRecipient,
    VotingCredential,
)
from core.tests.test_election_mail_progress import VOTER_USERNAMES, ElectionStartProgressApiTests
from core.tests.utils_test_data import deliver_mail_runs_inline, patch_freeipa_users

_ELECTION_RUN_KINDS = [MailRunKind.election_start, MailRunKind.election_reminder]


class _DraftElectionCase(ElectionStartProgressApiTests):
    """The draft election, its voters and ``_start`` of the mail progress tests, without re-running them."""


# Shadowing the inherited tests with None keeps the loader from collecting them again here.
for _inherited in [name for name in dir(ElectionStartProgressApiTests) if name.startswith("test")]:
    setattr(_DraftElectionCase, _inherited, None)


class ElectionClosePrivacyTests(_DraftElectionCase):

    def _open_and_vote(self, *, voters: list[str]) -> dict[str, str]:
        self._start()
        self.election.refresh_from_db()
        candidate = Candidate.objects.get(election=self.election, freeipa_username="alice")
        credentials = dict(
            VotingCredential.objects.filter(election=self.election).values_list("freeipa_username", "public_id")
        )
        for username in voters:
            submit_ballot(election=self.election, credential_public_id=credentials[username], ranking=[candidate.id])
        return credentials

    def _run_usernames(self, kind: MailRunKind) -> list[str]:
        return [
            row.recipient["username"]
            for row in MailRunRecipient.objects.filter(run__kind=kind, run__scope=str(self.election.id)).order_by("pk")
        ]

    def _remind(self, *, pending_voters_only: bool) -> None:
        with patch_freeipa_users(*self.users), patch("core.freeipa.user.FreeIPAUser.warm_user_cache"):
            with deliver_mail_runs_inline():
                response = self.client.post(
                    reverse("api-election-send-mail-credentials", args=[self.election.id]),
                    data=json.dumps({"pending_voters_only": pending_voters_only}),
                    content_type="application/json",
                )
        self.assertEqual(response.status_code, 200)

    # H1: mail runs re-link voters to ballots.

    def test_start_run_recipients_are_listed_by_username_not_in_credential_order(self) -> None:
        self._start(deliver=False)

        self.assertEqual(self._run_usernames(MailRunKind.election_start), sorted(VOTER_USERNAMES))

    def test_reminder_run_recipients_are_listed_by_username_not_in_credential_order(self) -> None:
        self._open_and_vote(voters=["voter1"])

        self._remind(pending_voters_only=False)

        self.assertEqual(self._run_usernames(MailRunKind.election_reminder), sorted(VOTER_USERNAMES))

    def test_closing_scrubs_the_usernames_of_start_and_reminder_runs(self) -> None:
        self._open_and_vote(voters=["voter1", "voter2"])
        self._remind(pending_voters_only=True)

        close_election(election=self.election)

        rows = MailRunRecipient.objects.filter(run__kind__in=_ELECTION_RUN_KINDS, run__scope=str(self.election.id))
        self.assertEqual(rows.count(), len(VOTER_USERNAMES) + (len(VOTER_USERNAMES) - 2))
        self.assertEqual(list(rows.values_list("recipient", flat=True).distinct()), [{}])
        entry = AuditLogEntry.objects.get(election=self.election, event_type="election_anonymized")
        self.assertIn("MailRunRecipient.recipient", entry.payload["scrubbed_fields"])

    def test_closing_keeps_other_scopes_run_recipients(self) -> None:
        self._open_and_vote(voters=["voter1"])
        other = MailRun.objects.create(kind=MailRunKind.election_start, scope="999999", actor="admin", spec={})
        MailRunRecipient.objects.create(run=other, recipient={"username": "keep"})

        close_election(election=self.election)

        self.assertEqual(MailRunRecipient.objects.get(run=other).recipient, {"username": "keep"})

    # M4: exact submit times in the private audit rows.

    def test_closing_truncates_ballot_submitted_timestamps_to_the_date(self) -> None:
        self._open_and_vote(voters=["voter1", "voter2", "voter3"])
        self.assertTrue(
            any(
                entry.timestamp != entry.timestamp.replace(hour=0, minute=0, second=0, microsecond=0)
                for entry in AuditLogEntry.objects.filter(election=self.election, event_type="ballot_submitted")
            )
        )

        close_election(election=self.election)

        timestamps = AuditLogEntry.objects.filter(
            election=self.election, event_type="ballot_submitted"
        ).values_list("timestamp", flat=True)
        self.assertEqual(len(timestamps), 3)
        for timestamp in timestamps:
            self.assertEqual(timestamp, timestamp.astimezone(datetime.UTC).replace(hour=0, minute=0, second=0, microsecond=0))

    def test_managers_see_ballot_counts_per_day_without_hashes_or_times(self) -> None:
        self._open_and_vote(voters=["voter1", "voter2"])
        close_election(election=self.election)

        with patch_freeipa_users(*self.users):
            response = self.client.get(reverse("api-election-audit-log", args=[self.election.id]))

        self.assertEqual(response.status_code, 200)
        (summary,) = [
            item for item in response.json()["audit_log"]["items"] if item["event_type"] == "ballots_submitted_summary"
        ]
        self.assertEqual(summary["ballots_count"], 2)
        self.assertEqual(set(summary), {"timestamp", "event_type", "payload", "ballot_date", "ballots_count"})
        self.assertEqual(summary["timestamp"][11:], "00:00:00+00:00")

    # L3: the close races an in-flight credential mail batch.

    def _credential_emails(self) -> int:
        return Email.objects.filter(context__contains={"election_id": self.election.id}).count()

    def test_closing_finishes_the_active_start_run_so_no_credential_email_follows_the_scrub(self) -> None:
        self._start(deliver=False)
        self.assertEqual(MailRun.objects.get(kind=MailRunKind.election_start).finished_at, None)

        close_election(election=self.election)
        with patch_freeipa_users(*self.users), patch("core.freeipa.user.FreeIPAUser.warm_user_cache"):
            process_mail_runs()

        run = MailRun.objects.get(kind=MailRunKind.election_start)
        self.assertIsNotNone(run.finished_at)
        self.assertEqual(self._credential_emails(), 0)
        self.assertFalse(
            AuditLogEntry.objects.filter(election=self.election, event_type="election_credentials_delivered").exists()
        )

    def test_runner_stops_a_credential_run_when_the_election_is_no_longer_open(self) -> None:
        self._start(deliver=False)
        # A close that committed between the runner's passes, however it got there.
        Election.objects.filter(pk=self.election.pk).update(status=Election.Status.closed)

        with patch_freeipa_users(*self.users), patch("core.freeipa.user.FreeIPAUser.warm_user_cache"):
            process_mail_runs()

        run = MailRun.objects.get(kind=MailRunKind.election_start)
        self.assertIsNotNone(run.finished_at)
        self.assertTrue(run.failure)
        self.assertEqual(self._credential_emails(), 0)
        self.assertFalse(
            AuditLogEntry.objects.filter(election=self.election, event_type="election_credentials_delivered").exists()
        )

    def test_a_closed_election_still_gets_its_credential_free_announcement(self) -> None:
        self._open_and_vote(voters=["voter1"])
        close_election(election=self.election)

        with patch_freeipa_users(*self.users), patch("core.freeipa.user.FreeIPAUser.warm_user_cache"):
            with deliver_mail_runs_inline():
                response = self.client.post(
                    reverse("api-election-send-mail-credentials", args=[self.election.id]),
                    data=json.dumps({"include_credentials": False}),
                    content_type="application/json",
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["mail_progress"]["emailed"], len(VOTER_USERNAMES))

    # M1: the attested end extension must not leak turnout.

    def test_end_extension_attests_only_the_datetimes(self) -> None:
        self._open_and_vote(voters=["voter1", "voter2"])
        self.election.refresh_from_db()

        extend_election_end_datetime(
            election=self.election, new_end_datetime=self.election.end_datetime + datetime.timedelta(days=1)
        )

        entry = AuditLogEntry.objects.get(election=self.election, event_type="election_end_extended")
        self.assertEqual(set(entry.payload) - {"actor"}, {"previous_end_datetime", "new_end_datetime"})


class ChainHeadCheckpointScheduleTests(_DraftElectionCase):
    """Checkpoints follow the clock, never the voting activity."""

    def _ballot_at(self, when: datetime.datetime, *, public_id: str) -> Ballot:
        with patch("django.utils.timezone.now", return_value=when):
            credential = VotingCredential.objects.create(
                election=self.election, public_id=public_id, freeipa_username=public_id, weight=1
            )
            candidate = Candidate.objects.get(election=self.election)
            return submit_ballot(
                election=self.election, credential_public_id=credential.public_id, ranking=[candidate.id]
            ).ballot

    def _sweep_at(self, when: datetime.datetime) -> int:
        with patch("django.utils.timezone.now", return_value=when):
            return record_chain_head_checkpoints()

    def _checkpoints(self) -> list[str]:
        return [
            entry.payload["chain_head"]
            for entry in AuditLogEntry.objects.filter(election=self.election, event_type="chain_head_checkpoint")
        ]

    def setUp(self) -> None:
        super().setUp()
        Election.objects.filter(pk=self.election.pk).update(status=Election.Status.open)
        self.election.refresh_from_db()
        self.day = datetime.datetime(2026, 12, 1, tzinfo=datetime.UTC)
        self.rekor = override_settings(
            ELECTION_REKOR_ENDPOINT="https://rekor.example", ELECTION_REKOR_SIGNING_KEY="-----BEGIN PRIVATE KEY-----x"
        )
        self.rekor.enable()
        self.addCleanup(self.rekor.disable)

    def test_the_first_sweep_after_the_first_ballot_writes_nothing(self) -> None:
        self._ballot_at(self.day.replace(hour=13, minute=10), public_id="v1")

        self.assertEqual(self._sweep_at(self.day.replace(hour=13, minute=40)), 0)
        self.assertEqual(self._checkpoints(), [])

    def test_the_daily_checkpoint_commits_to_the_head_at_the_fixed_hour_whatever_the_sweep_time(self) -> None:
        early = self._ballot_at(self.day.replace(hour=9, minute=5), public_id="v1")
        self._ballot_at(self.day.replace(hour=15, minute=55), public_id="v2")

        # The sweep ran late, after a second ballot: the checkpoint still pins the head of the fixed hour.
        self.assertEqual(self._sweep_at(self.day.replace(hour=16, minute=30)), 1)
        self.assertEqual(self._checkpoints(), [early.chain_hash])
        self.assertEqual(self._sweep_at(self.day.replace(hour=17, minute=30)), 0)

    def test_a_checkpoint_needs_the_head_to_have_moved_since_the_last_one(self) -> None:
        self._ballot_at(self.day.replace(hour=9), public_id="v1")
        self._sweep_at(self.day.replace(hour=13))

        self.assertEqual(self._sweep_at(self.day.replace(hour=13) + datetime.timedelta(days=1)), 0)

        second = self._ballot_at(self.day.replace(hour=14), public_id="v2")
        self.assertEqual(self._sweep_at(self.day.replace(hour=13) + datetime.timedelta(days=2)), 1)
        self.assertEqual(self._checkpoints()[-1], second.chain_hash)


class AnonymizedElectionsMigrationTests(_DraftElectionCase):
    def test_the_data_migration_scrubs_runs_of_elections_that_closed_before_it(self) -> None:
        from importlib import import_module

        migration = import_module("core.migrations.0140_scrub_election_mail_run_recipients")
        self._start()
        Election.objects.filter(pk=self.election.pk).update(status=Election.Status.closed)
        open_election = Election.objects.create(
            name="Still open",
            start_datetime=self.election.start_datetime,
            end_datetime=self.election.end_datetime,
            status=Election.Status.open,
        )
        kept_run = MailRun.objects.create(
            kind=MailRunKind.election_start, scope=str(open_election.id), actor="admin", spec={}
        )
        MailRunRecipient.objects.create(run=kept_run, recipient={"username": "voter1"})

        from django.apps import apps

        migration.scrub_closed_election_runs(apps, connection.schema_editor())

        closed_rows = MailRunRecipient.objects.filter(run__scope=str(self.election.id))
        self.assertTrue(closed_rows.exists())
        self.assertEqual(list(closed_rows.values_list("recipient", flat=True).distinct()), [{}])
        self.assertEqual(MailRunRecipient.objects.get(run=kept_run).recipient, {"username": "voter1"})

