"""What an election leaves behind once it has closed: nothing may re-link a voter to a ballot.

Each test covers one channel the security review found: mail run recipients, exact submit times
in the private audit rows, an in-flight mail batch racing the close, the public end-extension
payload and the checkpoint schedule.
"""

import datetime
import json
from unittest.mock import patch

from django.conf import settings
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from post_office.models import STATUS as POST_OFFICE_STATUS
from post_office.models import Email

from core.elections_services.ballots import count_unreached_voters, submit_ballot
from core.elections_services.chain import record_chain_head_checkpoints
from core.elections_services.close_tally import close_election, extend_election_end_datetime
from core.elections_services.emails import (
    resolve_election_email_recipients,
    send_vote_receipt_email,
    send_voting_credential_email,
)
from core.elections_timestamping import get_public_payload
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
from core.templated_email import queue_templated_email
from core.tests.test_election_mail_progress import VOTER_USERNAMES, ElectionStartProgressApiTests
from core.tests.utils_test_data import (
    deliver_mail_runs_inline,
    ensure_email_templates,
    login_as_freeipa,
    patch_freeipa_users,
)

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

    def test_closing_truncates_the_quorum_reached_timestamp_to_the_date(self) -> None:
        self._open_and_vote(voters=["voter1"])
        entry = AuditLogEntry.objects.create(
            election=self.election, event_type="quorum_reached", payload={}, is_public=True
        )
        self.assertNotEqual(entry.timestamp, entry.timestamp.replace(hour=0, minute=0, second=0, microsecond=0))

        close_election(election=self.election)

        entry.refresh_from_db()
        self.assertEqual(entry.timestamp, entry.timestamp.astimezone(datetime.UTC).replace(hour=0, minute=0, second=0, microsecond=0))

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

    def test_recipients_are_resolved_before_the_election_row_is_locked(self) -> None:
        # The lock stalls every ballot submission, so it must not be held across the FreeIPA lookups.
        self._start(deliver=False)
        real_resolve = resolve_election_email_recipients
        locked_when_resolving: list[bool] = []

        def spy(**kwargs: object):
            locked_when_resolving.append(
                any("FOR UPDATE" in q["sql"] and "core_election" in q["sql"] for q in queries.captured_queries)
            )
            return real_resolve(**kwargs)

        with (
            patch_freeipa_users(*self.users),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            patch("core.mail_runner.MAIL_BATCH_SIZE", 100),
            patch("core.mail_runner.resolve_election_email_recipients", side_effect=spy),
            CaptureQueriesContext(connection) as queries,
        ):
            process_mail_runs()

        self.assertEqual(locked_when_resolving, [False])
        self.assertEqual(self._credential_emails(), len(VOTER_USERNAMES))

    def test_emails_are_rendered_before_the_election_row_is_locked(self) -> None:
        # Rendering reads the layout's logo from storage; a slow read must not hold up every ballot submission.
        self._start(deliver=False)
        locked_when_rendering: list[bool] = []

        def spy(**kwargs: object):
            locked_when_rendering.append(
                any("FOR UPDATE" in q["sql"] and "core_election" in q["sql"] for q in queries.captured_queries)
            )
            return send_voting_credential_email(**kwargs)

        with (
            patch_freeipa_users(*self.users),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            patch("core.mail_runner.MAIL_BATCH_SIZE", 100),
            patch("core.mail_runner.send_voting_credential_email", side_effect=spy),
            CaptureQueriesContext(connection) as queries,
        ):
            process_mail_runs()

        self.assertEqual(locked_when_rendering, [False] * len(VOTER_USERNAMES))
        self.assertEqual(self._credential_emails(), len(VOTER_USERNAMES))

    def test_a_close_that_lands_during_rendering_leaves_no_credential_email_behind(self) -> None:
        self._start(deliver=False)
        closed: list[bool] = []

        def close_while_rendering(**kwargs: object):
            if not closed:
                closed.append(True)
                close_election(election=self.election)
            return send_voting_credential_email(**kwargs)

        with (
            patch_freeipa_users(*self.users),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            patch("core.mail_runner.send_voting_credential_email", side_effect=close_while_rendering),
        ):
            process_mail_runs()

        self.assertEqual(self._credential_emails(), 0)
        self.assertIsNotNone(MailRun.objects.get(kind=MailRunKind.election_start).finished_at)

    def test_a_close_that_lands_during_the_lookups_stops_the_batch_before_any_credential_is_rendered(self) -> None:
        self._start(deliver=False)
        real_resolve = resolve_election_email_recipients

        def close_while_resolving(**kwargs: object):
            close_election(election=self.election)
            return real_resolve(**kwargs)

        with (
            patch_freeipa_users(*self.users),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            patch("core.mail_runner.resolve_election_email_recipients", side_effect=close_while_resolving),
        ):
            process_mail_runs()

        self.assertEqual(self._credential_emails(), 0)
        self.assertIsNotNone(MailRun.objects.get(kind=MailRunKind.election_start).finished_at)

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


class VoteRacingTheCloseTests(_DraftElectionCase):
    """A ballot submitted as the election closes must not leave a timed row behind the scrub."""

    def setUp(self) -> None:
        super().setUp()
        ensure_email_templates()
        # Fixed at the start: one ballot of five voters meets it.
        Election.objects.filter(pk=self.election.pk).update(quorum=1)
        self._start()
        self.credential = VotingCredential.objects.get(election=self.election, freeipa_username="voter1")
        login_as_freeipa(self.client, "voter1")

    def _vote(self) -> object:
        with (
            patch_freeipa_users(*self.users),
            patch("core.views_utils.has_signed_coc", return_value=True),
        ):
            return self.client.post(
                reverse("api-election-vote-submit", args=[self.election.id]),
                {"credential_public_id": self.credential.public_id, "ranking_usernames": "alice"},
            )

    def _receipts(self) -> int:
        return Email.objects.filter(
            context__template_name=settings.ELECTION_VOTE_RECEIPT_EMAIL_TEMPLATE_NAME,
            context__election_id=self.election.id,
        ).count()

    def test_a_vote_queues_exactly_one_receipt(self) -> None:
        response = self._vote()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["email_queued"])
        self.assertEqual(self._receipts(), 1)

    def test_the_receipt_is_rendered_with_no_election_lock_held_and_saved_under_it(self) -> None:
        # Rendering reads the layout's logo from storage; a slow read must not hold up every ballot submission.
        marks: list[int] = []
        locked_when_rendering: list[bool] = []
        real_submit = submit_ballot
        real_queue = queue_templated_email
        baseline = len(connection.savepoint_ids)

        def _lock_queries() -> list[str]:
            return [
                q["sql"]
                for q in queries.captured_queries[marks[0] :]
                if "FOR UPDATE" in q["sql"] and "core_election" in q["sql"]
            ]

        def submit_spy(**kwargs: object):
            receipt = real_submit(**kwargs)
            marks.append(len(queries.captured_queries))
            return receipt

        def queue_spy(**kwargs: object):
            # Neither a lock taken since the ballot committed nor a transaction around the render.
            locked_when_rendering.append(bool(_lock_queries()) or len(connection.savepoint_ids) != baseline)
            return real_queue(**kwargs)

        with (
            patch("core.views_elections.vote.submit_ballot", side_effect=submit_spy),
            patch("core.elections_services.emails.queue_templated_email", side_effect=queue_spy),
            CaptureQueriesContext(connection) as queries,
        ):
            response = self._vote()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(locked_when_rendering, [False])
        # The save re-checks the status under the lock.
        self.assertEqual(len(_lock_queries()), 1)
        self.assertEqual(self._receipts(), 1)

    def test_a_close_between_rendering_and_saving_leaves_no_receipt_behind(self) -> None:
        real_queue = queue_templated_email

        def queue_then_close(**kwargs: object):
            email = real_queue(**kwargs)
            close_election(election=self.election)
            return email

        with (
            patch("core.elections_services.emails.queue_templated_email", side_effect=queue_then_close),
            self.assertLogs("core.elections_services.emails", level="WARNING") as logs,
        ):
            response = self._vote()

        # The voter still has the receipt on screen.
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ballot_hash"])
        self.assertTrue(payload["nonce"])
        self.assertFalse(payload["email_queued"])
        self.assertEqual(self._receipts(), 0)
        self.assertIn(str(self.election.id), logs.output[0])
        self.assertNotIn("voter1", logs.output[0])

    def test_a_failing_receipt_does_not_lose_the_ballot(self) -> None:
        with patch("core.views_elections.vote.emails.send_vote_receipt_email", side_effect=RuntimeError("mail down")):
            response = self._vote()

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["email_queued"])
        self.assertEqual(Ballot.objects.filter(election=self.election).count(), 1)

    def test_a_quorum_entry_written_after_the_close_has_only_the_date(self) -> None:
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self.assertEqual(self._vote().status_code, 200)

        close_election(election=self.election)
        for callback in callbacks:
            callback()

        entry = AuditLogEntry.objects.get(election=self.election, event_type="quorum_reached")
        self.assertEqual(
            entry.timestamp, entry.timestamp.astimezone(datetime.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        )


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
        self.day = datetime.datetime(2026, 12, 1, tzinfo=datetime.UTC)
        # Far from every sweep below, so only the tests about the edges of the voting window meet them.
        Election.objects.filter(pk=self.election.pk).update(
            status=Election.Status.open,
            start_datetime=self.day - datetime.timedelta(days=3),
            end_datetime=self.day + datetime.timedelta(days=30),
        )
        self.election.refresh_from_db()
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
        early = self._ballot_at(self.day - datetime.timedelta(hours=15), public_id="v1")
        self._ballot_at(self.day.replace(hour=15, minute=55), public_id="v2")

        # The sweep ran late, after a second ballot: the checkpoint still pins the head of the fixed hour.
        self.assertEqual(self._sweep_at(self.day.replace(hour=16, minute=30)), 1)
        self.assertEqual(self._checkpoints(), [early.chain_hash])
        self.assertEqual(self._sweep_at(self.day.replace(hour=17, minute=30)), 0)

    def test_a_checkpoint_needs_the_head_to_have_moved_since_the_last_one(self) -> None:
        self._ballot_at(self.day - datetime.timedelta(hours=15), public_id="v1")
        self._sweep_at(self.day.replace(hour=13))

        self.assertEqual(self._sweep_at(self.day.replace(hour=13) + datetime.timedelta(days=1)), 0)

        second = self._ballot_at(self.day.replace(hour=14) + datetime.timedelta(days=1), public_id="v2")
        self.assertEqual(self._sweep_at(self.day.replace(hour=13) + datetime.timedelta(days=2)), 1)
        self.assertEqual(self._checkpoints()[-1], second.chain_hash)

    def test_ballots_of_the_same_utc_day_fall_on_the_same_side_of_every_checkpoint(self) -> None:
        # A checkpoint inside a day would split its ballots into two public halves.
        early = self._ballot_at(self.day.replace(hour=0, minute=30), public_id="v1")
        late = self._ballot_at(self.day.replace(hour=13), public_id="v2")

        self.assertEqual(self._sweep_at(self.day.replace(hour=14)), 0)
        self.assertEqual(self._sweep_at(self.day + datetime.timedelta(days=1, hours=14)), 1)
        self.assertEqual(self._checkpoints(), [late.chain_hash])
        self.assertNotEqual(early.chain_hash, late.chain_hash)


    def _set_window(self, *, start: datetime.datetime | None = None, end: datetime.datetime | None = None) -> None:
        window = {"start_datetime": start or self.election.start_datetime, "end_datetime": end or self.election.end_datetime}
        Election.objects.filter(pk=self.election.pk).update(**window)
        self.election.refresh_from_db()

    def test_a_slot_less_than_a_day_after_the_start_writes_no_checkpoint(self) -> None:
        # Ballot at 23:30, slot at 00:00: the checkpoint would pin the first ballot of the election.
        self._set_window(start=self.day - datetime.timedelta(hours=1))
        self._ballot_at(self.day - datetime.timedelta(minutes=30), public_id="v1")

        self.assertEqual(self._sweep_at(self.day.replace(hour=13)), 0)

        # The next day's slot is 25 hours after the start.
        self.assertEqual(self._sweep_at(self.day.replace(hour=13) + datetime.timedelta(days=1)), 1)

    def test_a_slot_less_than_a_day_before_the_end_writes_no_checkpoint(self) -> None:
        self._set_window(end=self.day + datetime.timedelta(hours=20))
        self._ballot_at(self.day - datetime.timedelta(hours=15), public_id="v1")

        self.assertEqual(self._sweep_at(self.day.replace(hour=13)), 0)

        self._set_window(end=self.day + datetime.timedelta(hours=30))
        self.assertEqual(self._sweep_at(self.day.replace(hour=14)), 1)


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

    def test_the_data_migration_truncates_quorum_reached_times_of_closed_elections_only(self) -> None:
        from importlib import import_module

        from django.apps import apps

        migration = import_module("core.migrations.0143_truncate_quorum_reached_timestamps")
        open_election = Election.objects.create(
            name="Still open",
            start_datetime=self.election.start_datetime,
            end_datetime=self.election.end_datetime,
            status=Election.Status.open,
        )
        Election.objects.filter(pk=self.election.pk).update(status=Election.Status.closed)
        closed_entry, open_entry = (
            AuditLogEntry.objects.create(election=election, event_type="quorum_reached", payload={}, is_public=True)
            for election in (self.election, open_election)
        )
        exact = open_entry.timestamp

        migration.truncate_closed_election_quorum_reached(apps, connection.schema_editor())

        closed_entry.refresh_from_db()
        open_entry.refresh_from_db()
        self.assertEqual(closed_entry.timestamp, exact.astimezone(datetime.UTC).replace(hour=0, minute=0, second=0, microsecond=0))
        self.assertEqual(open_entry.timestamp, exact)


class ElectionCloseUndeliveredCredentialsTests(_DraftElectionCase):
    """A close deletes credential emails that never went out; it must say how many voters that left unreached."""

    def _start_with_delivery(self, **statuses: int) -> None:
        """Start the election, deliver every credential email, then give the named voters' emails another status."""
        self._start()
        Email.objects.update(status=POST_OFFICE_STATUS.sent)
        for username, status in statuses.items():
            Email.objects.filter(context__username=username).update(status=status)

    def _extra_email(self, kind: str, username: str, status: int) -> None:
        """Send one more election email through the real send function, then set its post_office status.

        ``kind`` is a credential sent from the default template, a credential composed from the
        election's own subject/html/text (a reminder), or a vote receipt.
        """
        user = next(u for u in self.users if u.username == username)
        address = f"{username}@example.com"
        match kind:
            case "templated":
                send_voting_credential_email(
                    election=self.election, username=username, email=address, credential_public_id="x", user=user
                )
            case "composed":
                send_voting_credential_email(
                    election=self.election,
                    username=username,
                    email=address,
                    credential_public_id="x",
                    user=user,
                    subject_template="Reminder {{ username }}",
                    html_template="<p>Reminder</p>",
                    text_template="Reminder",
                )
            case "receipt":
                credential = VotingCredential.objects.get(election=self.election, freeipa_username=username)
                candidate = Candidate.objects.get(election=self.election, freeipa_username="alice")
                receipt = submit_ballot(
                    election=self.election, credential_public_id=credential.public_id, ranking=[candidate.id]
                )
                send_vote_receipt_email(
                    election=self.election, username=username, email=address, receipt=receipt, user=user
                )
        Email.objects.filter(pk=Email.objects.latest("pk").pk).update(status=status)

    def _unreached(self) -> int:
        return count_unreached_voters(election=self.election)

    def test_closing_records_logs_and_still_scrubs_for_voters_who_were_not_reached(self) -> None:
        self._start_with_delivery(voter1=POST_OFFICE_STATUS.failed, voter2=POST_OFFICE_STATUS.requeued)

        with self.assertLogs("core.elections_services.close_tally", level="ERROR") as logs:
            close_election(election=self.election)

        closed = AuditLogEntry.objects.get(election=self.election, event_type="election_closed")
        self.assertEqual(closed.payload["voters_unreached"], 2)
        record = next(r for r in logs.records if getattr(r, "event", "") == "astra.election.undelivered_credentials")
        self.assertEqual((record.election_id, record.unreached_voters), (self.election.id, 2))
        self.assertFalse(Email.objects.filter(context__election_id=self.election.id).exists())

    def test_closing_with_every_credential_delivered_records_zero_and_logs_nothing(self) -> None:
        self._start_with_delivery()

        with self.assertNoLogs("core.elections_services.close_tally", level="ERROR"):
            close_election(election=self.election)

        closed = AuditLogEntry.objects.get(election=self.election, event_type="election_closed")
        self.assertEqual(closed.payload["voters_unreached"], 0)

    def test_a_failed_start_email_followed_by_a_delivered_resend_leaves_nobody_unreached(self) -> None:
        self._start_with_delivery(voter1=POST_OFFICE_STATUS.failed, voter2=POST_OFFICE_STATUS.failed)
        self.assertEqual(self._unreached(), 2)

        self._extra_email("templated", "voter1", POST_OFFICE_STATUS.sent)
        self.assertEqual(self._unreached(), 1)

        self._extra_email("composed", "voter2", POST_OFFICE_STATUS.sent)
        self.assertEqual(self._unreached(), 0)

    def test_a_voter_with_a_failed_start_email_and_a_pending_reminder_counts_once(self) -> None:
        self._start_with_delivery(voter1=POST_OFFICE_STATUS.failed)
        for kind in ("templated", "composed"):
            with self.subTest(kind=kind):
                self._extra_email(kind, "voter1", POST_OFFICE_STATUS.requeued)

                self.assertEqual(self._unreached(), 1)

    def test_an_email_that_names_no_voter_is_not_a_phantom_voter(self) -> None:
        self._start_with_delivery()
        Email.objects.create(
            to=["x@example.com"],
            from_email="a@example.com",
            status=POST_OFFICE_STATUS.failed,
            context={"election_id": self.election.id},
        )

        self.assertEqual(self._unreached(), 0)

    def test_a_run_recipient_that_was_never_queued_is_unreached(self) -> None:
        self._start_with_delivery()
        run = MailRun.objects.get(kind=MailRunKind.election_start)
        MailRunRecipient.objects.create(run=run, recipient={"username": "ghost"}, state=MailRunRecipient.State.pending)
        MailRunRecipient.objects.create(run=run, recipient={"username": "ghost2"}, state=MailRunRecipient.State.failed)
        MailRunRecipient.objects.create(run=run, recipient={"username": "noaddress"}, state=MailRunRecipient.State.skipped)

        self.assertEqual(self._unreached(), 2)

    def test_a_delivered_email_reaches_a_voter_whose_run_row_never_queued(self) -> None:
        self._start_with_delivery()
        run = MailRun.objects.get(kind=MailRunKind.election_start)
        MailRunRecipient.objects.create(run=run, recipient={"username": "voter1"}, state=MailRunRecipient.State.failed)

        self.assertEqual(self._unreached(), 0)

    def test_an_undelivered_vote_receipt_is_not_a_missing_credential(self) -> None:
        self._start_with_delivery()
        self._extra_email("receipt", "voter1", POST_OFFICE_STATUS.failed)
        self._extra_email("receipt", "voter2", POST_OFFICE_STATUS.queued)

        self.assertEqual(self._unreached(), 0)

    def test_a_delivered_vote_receipt_does_not_reach_a_voter_whose_credential_failed(self) -> None:
        self._start_with_delivery(voter1=POST_OFFICE_STATUS.failed)
        self._extra_email("receipt", "voter1", POST_OFFICE_STATUS.sent)

        self.assertEqual(self._unreached(), 1)

    def test_the_unreached_count_stays_out_of_the_public_audit_export(self) -> None:
        self._start_with_delivery(voter1=POST_OFFICE_STATUS.failed)
        close_election(election=self.election)

        closed = AuditLogEntry.objects.get(election=self.election, event_type="election_closed")

        self.assertNotIn("voters_unreached", get_public_payload(closed))

    def test_managers_see_the_current_count_on_the_election_page_while_it_is_open(self) -> None:
        self._start_with_delivery(voter1=POST_OFFICE_STATUS.requeued, voter2=POST_OFFICE_STATUS.failed)

        with patch_freeipa_users(*self.users), patch("core.freeipa.user.FreeIPAUser.warm_user_cache"):
            election = self.client.get(reverse("api-election-detail-page", args=[self.election.id])).json()["election"]

        self.assertEqual(election["voters_unreached"], 2)

