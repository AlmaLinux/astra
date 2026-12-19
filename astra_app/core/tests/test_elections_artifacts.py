
import datetime
import json
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core import elections_services
from core.models import AuditLogEntry, Ballot, Candidate, Election, ExclusionGroup, ExclusionGroupCandidate
from core.tests.ballot_chain import compute_chain_hash
from core.tests.utils_test_data import seed_row
from core.tokens import election_genesis_chain_hash


class ElectionArtifactGenerationTests(TestCase):
    def test_build_public_ballots_export_uses_candidate_usernames_in_rankings(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Artifact election (ranking mapping)",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )
        c1 = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )

        genesis_hash = election_genesis_chain_hash(election.id)
        ballot_hash = Ballot.compute_hash(
            election_id=election.id,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            nonce="0" * 32,
        )
        chain_hash = compute_chain_hash(previous_chain_hash=genesis_hash, ballot_hash=ballot_hash)
        Ballot.objects.create(
            election=election,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            ballot_hash=ballot_hash,
            previous_chain_hash=genesis_hash,
            chain_hash=chain_hash,
        )

        payload = elections_services.build_public_ballots_export(election=election)
        self.assertEqual(payload["ballots"][0]["ranking"], ["alice"])

    def test_tally_stores_public_ballots_artifact(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Artifact election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.closed,
        )
        c1 = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )

        genesis_hash = election_genesis_chain_hash(election.id)
        ballot_hash = Ballot.compute_hash(
            election_id=election.id,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            nonce="0" * 32,
        )
        chain_hash = compute_chain_hash(previous_chain_hash=genesis_hash, ballot_hash=ballot_hash)
        Ballot.objects.create(
            election=election,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            ballot_hash=ballot_hash,
            previous_chain_hash=genesis_hash,
            chain_hash=chain_hash,
        )

        with self.captureOnCommitCallbacks(execute=True):
            elections_services.tally_election(election=election)
        election.refresh_from_db()

        self.assertEqual(election.status, Election.Status.tallied)
        self.assertTrue(str(election.public_ballots_file.name or "").strip())
        self.assertIn(f"elections/{election.id}/", election.public_ballots_file.name)

    def test_tallied_ballots_redirect_to_stored_file_and_audit_is_served_live(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Artifact endpoints election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.closed,
        )
        c1 = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )

        genesis_hash = election_genesis_chain_hash(election.id)
        ballot_hash = Ballot.compute_hash(
            election_id=election.id,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            nonce="0" * 32,
        )
        chain_hash = compute_chain_hash(previous_chain_hash=genesis_hash, ballot_hash=ballot_hash)
        Ballot.objects.create(
            election=election,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            ballot_hash=ballot_hash,
            previous_chain_hash=genesis_hash,
            chain_hash=chain_hash,
        )

        with self.captureOnCommitCallbacks(execute=True):
            elections_services.tally_election(election=election)
        election.refresh_from_db()

        ballots_resp = self.client.get(reverse("election-public-ballots", args=[election.id]))
        self.assertEqual(ballots_resp.status_code, 302)
        self.assertIn(f"/elections/{election.id}/", str(ballots_resp["Location"]))

        audit_resp = self.client.get(reverse("election-public-audit", args=[election.id]))
        self.assertEqual(audit_resp.status_code, 200)

    def test_public_audit_export_hides_sensitive_close_counts(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Artifact redaction election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
        )

        AuditLogEntry.objects.create(
            election=election,
            event_type="election_closed",
            payload={
                "chain_head": "d" * 64,
                "credentials_affected": 5,
                "emails_scrubbed": 4,
            },
            is_public=True,
        )

        payload = elections_services.build_public_audit_export(election=election)

        self.assertEqual(payload["audit_log"][0]["event_type"], "election_closed")
        self.assertEqual(payload["audit_log"][0]["payload"].get("chain_head"), "d" * 64)
        self.assertNotIn("credentials_affected", payload["audit_log"][0]["payload"])
        self.assertNotIn("emails_scrubbed", payload["audit_log"][0]["payload"])

    def test_public_audit_export_hides_start_operational_fields(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Artifact start redaction election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
        )

        AuditLogEntry.objects.create(
            election=election,
            event_type="election_started",
            payload={
                "actor": "admin",
                "eligible_voters": 12,
                "emailed": 10,
                "skipped": 1,
                "failures": 1,
                "genesis_chain_hash": "e" * 64,
                "candidates": [
                    {
                        "id": 1,
                        "freeipa_username": "alice",
                        "tiebreak_uuid": "00000000-0000-0000-0000-000000000001",
                    },
                ],
            },
            is_public=True,
        )

        payload = elections_services.build_public_audit_export(election=election)

        self.assertEqual(payload["audit_log"][0]["event_type"], "election_started")
        self.assertEqual(
            payload["audit_log"][0]["payload"],
            {
                "genesis_chain_hash": "e" * 64,
                "candidates": [
                    {
                        "id": 1,
                        "freeipa_username": "alice",
                        "tiebreak_uuid": "00000000-0000-0000-0000-000000000001",
                    },
                ],
            },
        )
        self.assertNotIn("actor", json.dumps(payload))
        self.assertNotIn("eligible_voters", json.dumps(payload))
        self.assertNotIn("failures", json.dumps(payload))

    def test_public_audit_export_hides_rekor_failure_error_type(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Artifact rekor redaction election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
        )

        AuditLogEntry.objects.create(
            election=election,
            event_type="rekor_attestation_failed",
            payload={"error_type": "ConnectionError"},
            is_public=True,
        )

        payload = elections_services.build_public_audit_export(election=election)

        self.assertEqual(payload["audit_log"][0]["event_type"], "rekor_attestation_failed")
        self.assertEqual(payload["audit_log"][0]["payload"], {})
        self.assertNotIn("ConnectionError", json.dumps(payload))


class PublishedAuditAndBallotsTests(TestCase):
    """The audit export is served live (cached); the ballots file is stored at close."""

    def _election_with_ballot(self, *, close: bool) -> Election:
        now = timezone.now()
        election = Election.objects.create(
            name="Published artifacts election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=30,
            status=Election.Status.open,
        )
        alice = seed_row(Candidate, election=election, freeipa_username="alice", nominated_by="n")
        seed_row(Candidate, election=election, freeipa_username="bob", nominated_by="n")
        group = seed_row(ExclusionGroup, election=election, name="Same employer", max_elected=1)
        seed_row(ExclusionGroupCandidate, exclusion_group=group, candidate=alice)

        genesis_hash = election_genesis_chain_hash(election.id)
        ballot_hash = Ballot.compute_hash(
            election_id=election.id,
            credential_public_id="cred-1",
            ranking=[alice.id],
            weight=1,
            nonce="0" * 32,
        )
        Ballot.objects.create(
            election=election,
            credential_public_id="cred-1",
            ranking=[alice.id],
            weight=1,
            ballot_hash=ballot_hash,
            previous_chain_hash=genesis_hash,
            chain_hash=compute_chain_hash(previous_chain_hash=genesis_hash, ballot_hash=ballot_hash),
        )
        if close:
            with self.captureOnCommitCallbacks(execute=True):
                elections_services.close_election(election=election, confirm_without_quorum=True)
            election.refresh_from_db()
        return election

    def _get_audit(self, election: Election):
        return self.client.get(reverse("election-public-audit", args=[election.id]))

    def _tally_completed(self, election: Election) -> dict[str, object]:
        return next(e for e in self._get_audit(election).json()["audit_log"] if e["event_type"] == "tally_completed")

    def test_close_stores_ballots_file_and_endpoint_redirects_while_closed(self) -> None:
        election = self._election_with_ballot(close=True)

        self.assertIn(f"elections/{election.id}/", election.public_ballots_file.name)
        resp = self.client.get(reverse("election-public-ballots", args=[election.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Cache-Control"], "public, max-age=60")

    def test_failed_ballots_persist_at_close_does_not_abort_close(self) -> None:
        with patch("core.elections_services.persist_public_ballots_file", side_effect=OSError("storage down")):
            election = self._election_with_ballot(close=True)

        self.assertEqual(election.status, Election.Status.closed)
        self.assertFalse(election.public_ballots_file)
        with patch(
            "core.elections_services.build_public_ballots_export",
            wraps=elections_services.build_public_ballots_export,
        ) as builder:
            first = self.client.get(reverse("election-public-ballots", args=[election.id]))
            self.client.get(reverse("election-public-ballots", args=[election.id]))
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first["Cache-Control"], "public, max-age=60")
        self.assertEqual(builder.call_count, 1)

    def test_tally_stores_ballots_file_when_close_did_not(self) -> None:
        election = self._election_with_ballot(close=True)
        Election.objects.filter(pk=election.pk).update(public_ballots_file="")
        election.refresh_from_db()

        with self.captureOnCommitCallbacks(execute=True):
            elections_services.tally_election(election=election, confirm_without_quorum=True)

        election.refresh_from_db()
        self.assertTrue(election.public_ballots_file)

    def test_closed_audit_is_built_once_and_has_cache_control(self) -> None:
        election = self._election_with_ballot(close=True)

        with patch(
            "core.elections_services.build_public_audit_export",
            wraps=elections_services.build_public_audit_export,
        ) as builder:
            first = self._get_audit(election)
            second = self._get_audit(election)

        self.assertEqual(builder.call_count, 1)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(first["Cache-Control"], "public, max-age=60")

    def test_tallied_audit_carries_tally_entries_and_count_configuration(self) -> None:
        election = self._election_with_ballot(close=True)
        before = [e["event_type"] for e in self._get_audit(election).json()["audit_log"]]
        self.assertNotIn("tally_completed", before)

        elections_services.tally_election(election=election, confirm_without_quorum=True)
        election.refresh_from_db()

        resp = self._get_audit(election)
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertIn("tally_round", [e["event_type"] for e in payload["audit_log"]])
        self.assertEqual(self._tally_completed(election)["payload"]["elected"], election.tally_result["elected"])

        alice = Candidate.objects.get(election=election, freeipa_username="alice")
        group = ExclusionGroup.objects.get(election=election)
        self.assertEqual(payload["election"]["number_of_seats"], 1)
        self.assertEqual(payload["election"]["quorum"], 30)
        self.assertEqual(
            payload["election"]["exclusion_groups"],
            [
                {
                    "public_id": str(group.public_id),
                    "name": "Same employer",
                    "max_elected": 1,
                    "candidate_ids": [alice.id],
                }
            ],
        )

    def test_late_attestation_shows_up_in_the_served_audit(self) -> None:
        election = self._election_with_ballot(close=True)
        elections_services.tally_election(election=election, confirm_without_quorum=True)
        completed = AuditLogEntry.objects.get(election=election, event_type="tally_completed")
        self.assertNotIn("timestamping", self._tally_completed(election))

        # Attestation updates the existing row, so no new row id appears.
        AuditLogEntry.objects.filter(pk=completed.pk).update(
            rekor_log_id="log-1",
            rekor_endpoint="https://rekor.example",
            rekor_log_index=7,
            rekor_integrated_time=timezone.now(),
            rekor_message_digest_hex="a" * 64,
        )

        self.assertEqual(self._tally_completed(election)["timestamping"]["rekor_log_index"], 7)

    def test_new_public_rows_show_up_in_the_served_audit(self) -> None:
        election = self._election_with_ballot(close=True)
        count = len(self._get_audit(election).json()["audit_log"])

        AuditLogEntry.objects.create(election=election, event_type="rekor_attestation_failed", is_public=True)

        self.assertEqual(len(self._get_audit(election).json()["audit_log"]), count + 1)
