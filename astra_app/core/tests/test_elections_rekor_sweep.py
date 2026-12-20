import datetime
import hashlib
import json
from io import StringIO
from unittest.mock import Mock, patch

import requests
from django.conf import settings
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from core.elections_services.chain import record_chain_head_checkpoints
from core.elections_timestamping import (
    _attest_entry,
    attest_pending_entries,
    get_canonical_bytes,
    schedule_attestation,
)
from core.models import AuditLogEntry, Ballot, Election
from core.tests.test_elections_timestamping import _FakePrivateKey

_REKOR_ON = {
    "ELECTION_REKOR_ENDPOINT": "https://rekor.example",
    "ELECTION_REKOR_SIGNING_KEY": "-----BEGIN PRIVATE KEY-----fake",
    "ELECTION_REKOR_RETRY_COUNT": 0,
    "ELECTION_REKOR_TIMEOUT_SECONDS": 5,
}


def _rekor_created_response(uuid: str = "uuid-sweep") -> Mock:
    response = Mock()
    response.status_code = 201
    response.json.return_value = {uuid: {"logIndex": 3, "integratedTime": 1_730_000_000}}
    return response


@override_settings(**_REKOR_ON)
class RekorSweepTests(TestCase):
    def _entry(self, *, event_type: str = "election_closed", election: Election | None = None) -> AuditLogEntry:
        if election is None:
            now = timezone.now()
            election = Election.objects.create(
                name="Sweep election",
                description="",
                start_datetime=now - datetime.timedelta(days=2),
                end_datetime=now - datetime.timedelta(days=1),
                number_of_seats=1,
                status=Election.Status.closed,
            )
        return AuditLogEntry.objects.create(
            election=election, event_type=event_type, payload={"chain_head": "abc"}, is_public=True
        )

    def _failed_rows(self) -> int:
        return AuditLogEntry.objects.filter(event_type="rekor_attestation_failed").count()

    def test_sweep_attests_an_entry_left_unattested_by_an_outage(self) -> None:
        entry = self._entry()
        with patch("core.elections_timestamping.requests.post", side_effect=requests.Timeout("down")):
            with self.captureOnCommitCallbacks(execute=True):
                schedule_attestation(entry)
        entry.refresh_from_db()
        self.assertIsNone(entry.rekor_log_id)

        with (
            patch("core.elections_timestamping._load_private_key", return_value=_FakePrivateKey()),
            patch("core.elections_timestamping.requests.post", return_value=_rekor_created_response()),
        ):
            attested = attest_pending_entries()

        entry.refresh_from_db()
        self.assertEqual(attested, 1)
        self.assertEqual(entry.rekor_log_id, "uuid-sweep")
        self.assertEqual(self._failed_rows(), 1)

    def test_a_later_entry_is_left_to_the_sweep_while_an_earlier_one_of_its_election_waits(self) -> None:
        # Rekor integration times must follow the order of the events, and the sweep goes in id order.
        earlier = self._entry(event_type="election_end_extended")
        with patch("core.elections_timestamping.requests.post", side_effect=requests.Timeout("down")):
            with self.captureOnCommitCallbacks(execute=True):
                schedule_attestation(earlier)
        later = self._entry(election=earlier.election)

        with (
            patch("core.elections_timestamping._load_private_key", return_value=_FakePrivateKey()),
            patch(
                "core.elections_timestamping.requests.post",
                side_effect=[_rekor_created_response("uuid-first"), _rekor_created_response("uuid-second")],
            ) as post_mock,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                schedule_attestation(later)
            post_mock.assert_not_called()
            attest_pending_entries()

        earlier.refresh_from_db()
        later.refresh_from_db()
        self.assertEqual((earlier.rekor_log_id, later.rekor_log_id), ("uuid-first", "uuid-second"))

    def test_an_entry_does_not_wait_for_another_election(self) -> None:
        waiting = self._entry(event_type="election_end_extended")
        elsewhere = self._entry()

        with (
            patch("core.elections_timestamping._load_private_key", return_value=_FakePrivateKey()),
            patch("core.elections_timestamping.requests.post", return_value=_rekor_created_response()),
            self.captureOnCommitCallbacks(execute=True),
        ):
            schedule_attestation(elsewhere)

        elsewhere.refresh_from_db()
        self.assertIsNotNone(elsewhere.rekor_log_id)
        waiting.refresh_from_db()
        self.assertIsNone(waiting.rekor_log_id)

    def test_an_abandoned_entry_keeps_later_ones_of_its_election_unsigned_until_it_is_reset(self) -> None:
        # Signing the later entries would give the abandoned one a Rekor time after them once it is reset,
        # which the audit verifier reports as out of order for good.
        abandoned = self._entry(event_type="election_end_extended")
        AuditLogEntry.objects.filter(pk=abandoned.pk).update(rekor_failure_count=settings.ELECTION_REKOR_SWEEP_MAX_FAILURES)
        later = self._entry(election=abandoned.election)

        with (
            patch("core.elections_timestamping._load_private_key", return_value=_FakePrivateKey()),
            patch("core.elections_timestamping.requests.post", return_value=_rekor_created_response("uuid-x")) as post_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            schedule_attestation(later)
            self.assertEqual(attest_pending_entries(), 0)
        post_mock.assert_not_called()

        AuditLogEntry.objects.filter(pk=abandoned.pk).update(rekor_failure_count=0)
        with (
            patch("core.elections_timestamping._load_private_key", return_value=_FakePrivateKey()),
            patch(
                "core.elections_timestamping.requests.post",
                side_effect=[_rekor_created_response("uuid-first"), _rekor_created_response("uuid-second")],
            ),
        ):
            attest_pending_entries()

        abandoned.refresh_from_db()
        later.refresh_from_db()
        self.assertEqual((abandoned.rekor_log_id, later.rekor_log_id), ("uuid-first", "uuid-second"))

    def test_sweep_skips_attested_entries_and_unattested_event_types(self) -> None:
        attested = self._entry()
        attested.rekor_log_id = "already"
        attested.save(update_fields=["rekor_log_id"])
        self._entry(event_type="ballot_submitted")
        # quorum_reached is never attested while voting is open.
        self._entry(event_type="quorum_reached")

        with patch("core.elections_timestamping.requests.post") as post_mock:
            self.assertEqual(attest_pending_entries(), 0)

        post_mock.assert_not_called()

    def _half_recorded(self, **kwargs: object) -> AuditLogEntry:
        """An entry stored by the old 409 path: it has its Rekor id but neither index nor time."""
        entry = self._entry(**kwargs)
        AuditLogEntry.objects.filter(pk=entry.pk).update(
            rekor_log_id="uuid-409", rekor_endpoint="https://rekor.example"
        )
        entry.refresh_from_db()
        return entry

    def test_sweep_completes_an_entry_recorded_without_index_and_time(self) -> None:
        entry = self._half_recorded()

        with (
            patch("core.elections_timestamping.requests.post") as post_mock,
            patch("core.elections_timestamping.requests.get", return_value=_rekor_created_response("uuid-409")) as get,
        ):
            attest_pending_entries()

        post_mock.assert_not_called()
        get.assert_called_once()
        self.assertEqual(get.call_args.args[0], "https://rekor.example/api/v1/log/entries/uuid-409")
        entry.refresh_from_db()
        self.assertEqual(entry.rekor_log_index, 3)
        self.assertEqual(entry.rekor_integrated_time, datetime.datetime.fromtimestamp(1_730_000_000, tz=datetime.UTC))
        # Nothing that the attestation covers changes.
        self.assertEqual(entry.rekor_log_id, "uuid-409")

    def test_sweep_does_not_fetch_an_entry_that_already_has_its_index(self) -> None:
        complete = self._half_recorded()
        AuditLogEntry.objects.filter(pk=complete.pk).update(
            rekor_log_index=5, rekor_integrated_time=timezone.now()
        )

        with patch("core.elections_timestamping.requests.get") as get:
            attest_pending_entries()

        get.assert_not_called()

    def test_a_failed_backfill_fetch_leaves_the_entry_for_the_next_run(self) -> None:
        entry = self._half_recorded()

        with patch("core.elections_timestamping.requests.get", side_effect=requests.Timeout("down")):
            attest_pending_entries()

        entry.refresh_from_db()
        self.assertIsNone(entry.rekor_log_index)
        self.assertEqual(self._failed_rows(), 0)

    def test_failures_publish_one_row_per_entry_however_many_attempts_fail(self) -> None:
        entry = self._entry()

        with patch("core.elections_timestamping.requests.post", side_effect=requests.Timeout("down")):
            for _ in range(4):
                attest_pending_entries()

        entry.refresh_from_db()
        self.assertEqual(entry.rekor_failure_count, 4)
        self.assertEqual(self._failed_rows(), 1)

    @override_settings(ELECTION_REKOR_SWEEP_MAX_FAILURES=3)
    def test_sweep_gives_up_on_an_entry_after_the_maximum_failures(self) -> None:
        entry = self._entry()

        with (
            patch("core.elections_timestamping._load_private_key", return_value=_FakePrivateKey()),
            patch("core.elections_timestamping.requests.post", side_effect=requests.Timeout("down")) as post_mock,
        ):
            for _ in range(5):
                attest_pending_entries()

        entry.refresh_from_db()
        self.assertEqual(entry.rekor_failure_count, 3)
        self.assertEqual(post_mock.call_count, 3)

    @override_settings(ELECTION_REKOR_ENDPOINT="")
    def test_sweep_does_nothing_when_attestation_is_not_configured(self) -> None:
        entry = self._entry()

        with patch("core.elections_timestamping.requests.post") as post_mock:
            self.assertEqual(attest_pending_entries(), 0)

        post_mock.assert_not_called()
        entry.refresh_from_db()
        self.assertEqual(entry.rekor_failure_count, 0)

    def test_unconfigured_attestation_logs_a_warning(self) -> None:
        entry = self._entry()

        with (
            override_settings(ELECTION_REKOR_ENDPOINT=""),
            self.assertLogs("core.elections_timestamping", level="WARNING"),
        ):
            schedule_attestation(entry)

    def test_a_second_quorum_reached_row_for_one_election_is_rejected(self) -> None:
        entry = self._entry(event_type="quorum_reached")

        with self.assertRaises(IntegrityError), transaction.atomic():
            self._entry(event_type="quorum_reached", election=entry.election)

    def test_canonical_bytes_bind_the_message_to_its_election(self) -> None:
        first = self._entry(event_type="election_end_extended")
        second = self._entry(event_type="election_end_extended")

        self.assertNotEqual(get_canonical_bytes(first), get_canonical_bytes(second))
        self.assertIn(f'"election_id":{first.election_id}'.encode(), get_canonical_bytes(first))

    def test_lifecycle_command_runs_the_sweep_and_the_daily_checkpoint(self) -> None:
        # Not a time-bound type: the clock is moved a day on, which would make a close stale.
        entry = self._entry(event_type="election_end_extended")
        election = self._open_election_with_ballot(chain_hash="a" * 64)

        with (
            patch("core.elections_timestamping._load_private_key", return_value=_FakePrivateKey()),
            patch("core.elections_timestamping.requests.post", return_value=_rekor_created_response()),
            patch("core.elections_services.chain.timezone.now", return_value=self._days_later(1)),
        ):
            call_command("election_lifecycle_automation", stdout=StringIO())

        entry.refresh_from_db()
        self.assertEqual(entry.rekor_log_id, "uuid-sweep")
        checkpoint = AuditLogEntry.objects.get(election=election, event_type="chain_head_checkpoint")
        self.assertEqual(checkpoint.rekor_log_id, "uuid-sweep")

    def _open_election_with_ballot(self, *, chain_hash: str) -> Election:
        now = timezone.now()
        election = Election.objects.create(
            name="Open election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            # Ends long after every checkpoint slot below: a slot near the end writes no checkpoint.
            end_datetime=now + datetime.timedelta(days=10),
            number_of_seats=1,
            status=Election.Status.open,
        )
        self._add_ballot(election=election, chain_hash=chain_hash)
        return election

    def _add_ballot(self, *, election: Election, chain_hash: str) -> None:
        Ballot.objects.create(
            election=election,
            credential_public_id=f"cred-{chain_hash[:4]}",
            ranking=[],
            weight=1,
            ballot_hash=chain_hash,
            previous_chain_hash=f"{chain_hash[:-1]}0",
            chain_hash=chain_hash,
        )

    def _checkpoints(self, election: Election) -> list[AuditLogEntry]:
        return list(AuditLogEntry.objects.filter(election=election, event_type="chain_head_checkpoint"))

    def _days_later(self, days: int) -> datetime.datetime:
        """Mid-afternoon UTC, after the checkpoint hour, some days on."""
        later = timezone.now() + datetime.timedelta(days=days)
        return later.astimezone(datetime.UTC).replace(hour=15, minute=0, second=0, microsecond=0)

    def test_checkpoint_commits_to_the_chain_head_at_the_daily_hour(self) -> None:
        election = self._open_election_with_ballot(chain_hash="a" * 64)

        with patch("core.elections_services.chain.timezone.now", return_value=self._days_later(1)):
            self.assertEqual(record_chain_head_checkpoints(), 1)

        (checkpoint,) = self._checkpoints(election)
        self.assertTrue(checkpoint.is_public)
        self.assertEqual(checkpoint.payload, {"chain_head": "a" * 64})

    def test_checkpoint_waits_for_the_next_day_and_for_new_ballots(self) -> None:
        election = self._open_election_with_ballot(chain_hash="a" * 64)
        with patch("core.elections_services.chain.timezone.now", return_value=self._days_later(1)):
            record_chain_head_checkpoints()

        # No new ballot: nothing to commit to, however much time passes.
        with patch("core.elections_services.chain.timezone.now", return_value=self._days_later(3)):
            self.assertEqual(record_chain_head_checkpoints(), 0)

        # A new ballot waits for the next daily hour.
        with patch("django.utils.timezone.now", return_value=self._days_later(3)):
            # Cast at the patched time too, so it is after that day's checkpoint hour.
            self._add_ballot(election=election, chain_hash="b" * 64)
            self.assertEqual(record_chain_head_checkpoints(), 0)

        with patch("core.elections_services.chain.timezone.now", return_value=self._days_later(4)):
            self.assertEqual(record_chain_head_checkpoints(), 1)
        self.assertEqual([c.payload["chain_head"] for c in self._checkpoints(election)], ["a" * 64, "b" * 64])

    def test_checkpoint_skips_elections_that_are_not_open_or_have_no_ballots(self) -> None:
        now = timezone.now()
        Election.objects.create(
            name="Empty open",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        closed = self._open_election_with_ballot(chain_hash="c" * 64)
        closed.status = Election.Status.closed
        closed.save(update_fields=["status"])

        self.assertEqual(record_chain_head_checkpoints(), 0)

    def test_attestation_records_canonical_message_version_2(self) -> None:
        entry = self._entry()
        with (
            patch("core.elections_timestamping._load_private_key", return_value=_FakePrivateKey()),
            patch("core.elections_timestamping.requests.post", return_value=_rekor_created_response()),
        ):
            _attest_entry(entry)

        entry.refresh_from_db()
        self.assertEqual(entry.rekor_canonical_message_version, 2)


@override_settings(**_REKOR_ON, ELECTION_REKOR_MAX_ENTRY_AGE_SECONDS=6 * 3600)
class RekorAttestationChainTests(TestCase):
    """Each attested message commits to the previous attested entry; the sweep refuses stale time-bound ones."""

    def setUp(self) -> None:
        now = timezone.now()
        self.election = Election.objects.create(
            name="Chain election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )

    def _entry(self, event_type: str, *, age: datetime.timedelta = datetime.timedelta(0)) -> AuditLogEntry:
        entry = AuditLogEntry.objects.create(
            election=self.election, event_type=event_type, payload={"chain_head": event_type}, is_public=True
        )
        AuditLogEntry.objects.filter(pk=entry.pk).update(timestamp=timezone.now() - age)
        entry.refresh_from_db()
        return entry

    def _previous(self, entry: AuditLogEntry) -> str | None:
        return json.loads(get_canonical_bytes(entry))["previous_digest"]

    def _sweep(self) -> int:
        with (
            patch("core.elections_timestamping._load_private_key", return_value=_FakePrivateKey()),
            patch("core.elections_timestamping.requests.post", return_value=_rekor_created_response()) as post_mock,
        ):
            attested = attest_pending_entries()
        self.post_calls = post_mock.call_count
        return attested

    def test_the_first_entry_has_no_previous_and_each_later_one_commits_to_the_one_before(self) -> None:
        start, checkpoint, close = (
            self._entry("election_started"),
            self._entry("chain_head_checkpoint"),
            self._entry("election_closed"),
        )
        self.assertIsNone(self._previous(start))

        self.assertEqual(self._sweep(), 3)

        for entry in (start, checkpoint, close):
            entry.refresh_from_db()
        self.assertEqual(self._previous(checkpoint), start.rekor_message_digest_hex)
        self.assertEqual(self._previous(close), checkpoint.rekor_message_digest_hex)
        self.assertEqual(close.rekor_message_digest_hex, hashlib.sha256(get_canonical_bytes(close)).hexdigest())

    def test_the_chain_ignores_other_elections_and_rows_that_are_not_attested_events(self) -> None:
        start = self._entry("election_started")
        for event_type in ("rekor_attestation_failed", "rekor_attestation_disabled", "quorum_reached"):
            AuditLogEntry.objects.create(election=self.election, event_type=event_type, payload={}, is_public=True)
        other = Election.objects.create(
            name="Other", description="", start_datetime=timezone.now(), end_datetime=timezone.now(), number_of_seats=1
        )
        AuditLogEntry.objects.create(election=other, event_type="election_started", payload={}, is_public=True)
        close = self._entry("election_closed")
        self._sweep()

        start.refresh_from_db()
        self.assertEqual(self._previous(close), start.rekor_message_digest_hex)

    def test_an_abandoned_entry_stays_in_the_chain_with_the_digest_it_would_get(self) -> None:
        self._entry("election_started")
        checkpoint = self._entry("chain_head_checkpoint")
        AuditLogEntry.objects.filter(pk=checkpoint.pk).update(
            rekor_failure_count=settings.ELECTION_REKOR_SWEEP_MAX_FAILURES
        )
        close = self._entry("election_closed")
        self._sweep()
        checkpoint.refresh_from_db()
        self.assertIsNone(checkpoint.rekor_log_id)
        self.assertEqual(self._previous(close), hashlib.sha256(get_canonical_bytes(checkpoint)).hexdigest())

        # Healed later (the operator reset the counter): it gets exactly the digest the close committed to.
        AuditLogEntry.objects.filter(pk=checkpoint.pk).update(rekor_failure_count=0)
        self._sweep()
        checkpoint.refresh_from_db()
        self.assertEqual(self._previous(close), checkpoint.rekor_message_digest_hex)

    def test_a_forged_close_is_not_signed_by_the_sweep_once_it_is_stale(self) -> None:
        self._entry("election_started")
        close = self._entry("election_closed", age=datetime.timedelta(hours=2))
        self._sweep()
        close.refresh_from_db()
        original_digest = close.rekor_message_digest_hex

        # A database writer rewrites the signed close and clears its Rekor id, hoping the sweep signs it
        # later; the row still carries its real creation time.
        AuditLogEntry.objects.filter(pk=close.pk).update(
            payload={"chain_head": "f" * 64},
            rekor_log_id=None,
            rekor_failure_count=0,
            timestamp=timezone.now() - datetime.timedelta(days=2),
        )

        with self.assertLogs("core.elections_timestamping", level="ERROR") as logs:
            self.assertEqual(self._sweep(), 0)

        self.assertEqual(self.post_calls, 0)
        close.refresh_from_db()
        self.assertIsNone(close.rekor_log_id)
        self.assertEqual(close.rekor_message_digest_hex, original_digest)
        self.assertIn(f"audit_entry_id={close.id}", logs.output[0])

    def test_stale_start_close_and_tally_are_refused_but_fresh_ones_and_other_events_are_signed(self) -> None:
        stale_age = datetime.timedelta(hours=7)
        stale = [self._entry(event_type, age=stale_age) for event_type in ("election_started", "tally_completed")]
        stale_checkpoint = self._entry("chain_head_checkpoint", age=stale_age)
        fresh_close = self._entry("election_closed", age=datetime.timedelta(hours=5))

        with self.assertLogs("core.elections_timestamping", level="ERROR") as logs:
            attested = self._sweep()

        self.assertEqual(attested, 2)
        self.assertEqual(len(logs.output), 2)
        for entry in stale:
            entry.refresh_from_db()
            self.assertIsNone(entry.rekor_log_id, entry.event_type)
        for entry in (stale_checkpoint, fresh_close):
            entry.refresh_from_db()
            self.assertIsNotNone(entry.rekor_log_id, entry.event_type)
