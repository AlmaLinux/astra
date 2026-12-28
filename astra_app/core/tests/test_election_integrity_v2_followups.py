"""What the second security review of chain version 2 found, each as a behaviour test.

Covers supersession in the chain, the freeze of an election's count columns, the tally's check of the
manifest against the attested start, the pages reading the manifest, and the one-way status.
"""

import contextlib
import hashlib
import io
import json
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import DatabaseError, transaction
from django.urls import reverse

from core.elections_services import ElectionError, InvalidBallotError
from core.elections_services.ballots import submit_ballot
from core.elections_services.close_tally import close_election, tally_election
from core.elections_services.exports import build_public_audit_export, build_public_ballots_export
from core.elections_timestamping import get_canonical_bytes
from core.models import (
    AuditLogEntry,
    Ballot,
    Candidate,
    Election,
    ExclusionGroup,
    ExclusionGroupCandidate,
    VotingCredential,
)
from core.tests.test_election_integrity_v2 import (
    _load_chain_verifier,
    _StartedElectionCase,
    election_freeze_trigger_disabled,
)
from core.tests.utils_test_data import patch_freeipa_users


class SupersessionIsChainedTests(_StartedElectionCase):
    def test_a_revote_chain_hash_commits_to_the_receipt_it_replaces(self) -> None:
        first = self._vote()
        second = self._vote()

        content = hashlib.sha256(
            json.dumps(
                {"ranking": [self.alice.id], "supersedes": first.ballot_hash, "weight": second.weight},
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        self.assertEqual(
            second.chain_hash,
            hashlib.sha256(f"{second.previous_chain_hash}:{second.ballot_hash}:{content}".encode()).hexdigest(),
        )

    def test_the_ballots_export_names_the_receipt_each_row_replaces(self) -> None:
        first = self._vote()
        second = self._vote()
        close_election(election=self.election)

        rows = build_public_ballots_export(election=Election.objects.get(pk=self.election.pk))["ballots"]

        self.assertEqual([row["supersedes"] for row in rows], ["", first.ballot_hash])
        self.assertEqual(rows[0]["superseded_by"], second.ballot_hash)

    def test_the_published_verifier_accepts_the_exports_of_an_election_with_a_revote(self) -> None:
        self._vote()
        self._vote()
        self._vote(self.credentials[1])
        close_election(election=self.election)
        election = Election.objects.get(pk=self.election.pk)

        def roundtrip(data: dict[str, object]) -> dict[str, object]:
            return json.loads(json.dumps(data, cls=DjangoJSONEncoder))

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = _load_chain_verifier().verify_chain(
                export=roundtrip(build_public_ballots_export(election=election)),
                audit_data=roundtrip(build_public_audit_export(election=election)),
                election_id=election.id,
                ballot_receipt_code="",
                previous_ledger_hash="",
                final_chain_head="",
                my_current_ledger_hash="",
                my_ranking="",
                my_weight=None,
            )

        self.assertEqual(code, 0, out.getvalue())

    def test_a_ballot_cannot_be_inserted_as_replacing_another_voters_ballot(self) -> None:
        first = self._vote()

        with self.assertRaises(DatabaseError):
            self._insert(
                credential_public_id=self.credentials[1].public_id,
                previous_chain_hash=first.chain_hash,
                superseded_by=first,
            )


class StartedElectionFreezeTests(_StartedElectionCase):
    def _assert_columns_are_frozen(self) -> None:
        status = Election.objects.get(pk=self.election.pk).status
        for column, value in (
            ("number_of_seats", 2),
            ("quorum", 99),
            ("chain_version", 1),
            ("config_manifest", {"number_of_seats": 2}),
        ):
            with self.subTest(column=column, status=status):
                with self.assertRaises(DatabaseError), transaction.atomic():
                    Election.objects.filter(pk=self.election.pk).update(**{column: value})

    def test_the_count_columns_cannot_be_rewritten_while_the_election_is_open(self) -> None:
        self._assert_columns_are_frozen()

    def test_the_freeze_does_not_depend_on_the_start_entry_still_existing(self) -> None:
        AuditLogEntry.objects.filter(election=self.election, event_type="election_started").delete()
        self._assert_columns_are_frozen()

    def test_the_count_columns_cannot_be_rewritten_once_the_election_is_closed_or_tallied(self) -> None:
        self._vote()
        close_election(election=self.election)
        self._assert_columns_are_frozen()
        tally_election(election=Election.objects.get(pk=self.election.pk))
        self._assert_columns_are_frozen()

    def test_the_lifecycle_still_writes_the_other_columns(self) -> None:
        self._vote()
        close_election(election=self.election)
        tally_election(election=Election.objects.get(pk=self.election.pk))

        election = Election.objects.get(pk=self.election.pk)
        self.assertEqual(election.status, Election.Status.tallied)
        self.assertTrue(election.tally_result)


class TallyChecksTheManifestAgainstTheAttestedStartTests(_StartedElectionCase):
    def _close(self) -> None:
        self._vote()
        close_election(election=self.election)

    def _started_entry(self) -> AuditLogEntry:
        return AuditLogEntry.objects.get(election=self.election, event_type="election_started")

    def _assert_tally_refused(self, reason: str = "is not the one its start committed to") -> None:
        with self.assertRaisesMessage(ElectionError, reason):
            tally_election(election=Election.objects.get(pk=self.election.pk))
        election = Election.objects.get(pk=self.election.pk)
        self.assertEqual(election.status, Election.Status.closed)
        self.assertFalse(AuditLogEntry.objects.filter(election=election, event_type="tally_completed").exists())

    def test_a_manifest_edited_after_the_start_is_not_tallied(self) -> None:
        self._close()
        with election_freeze_trigger_disabled():
            Election.objects.filter(pk=self.election.pk).update(
                config_manifest={**self.election.config_manifest, "number_of_seats": 2}
            )

        self._assert_tally_refused()

    def test_a_start_entry_that_commits_to_another_manifest_is_not_tallied(self) -> None:
        self._close()
        entry = self._started_entry()
        AuditLogEntry.objects.filter(pk=entry.pk).update(payload={**entry.payload, "config_manifest_sha256": "0" * 64})

        self._assert_tally_refused()

    def test_an_attested_start_entry_edited_afterwards_is_not_tallied(self) -> None:
        self._close()
        entry = self._started_entry()
        # What an attestation stores: the digest of the message as it was sent to Rekor.
        AuditLogEntry.objects.filter(pk=entry.pk).update(
            rekor_log_id="uuid", rekor_message_digest_hex=hashlib.sha256(get_canonical_bytes(entry)).hexdigest()
        )
        entry = self._started_entry()
        # A public field the manifest checks above do not read: only the attested digest can notice it.
        AuditLogEntry.objects.filter(pk=entry.pk).update(
            payload={**entry.payload, "transitioned_at": "2000-01-01T00:00:00+00:00"}
        )

        self._assert_tally_refused("differs from what was attested")

    def test_an_election_without_a_recorded_start_is_not_tallied(self) -> None:
        self._close()
        AuditLogEntry.objects.filter(pk=self._started_entry().pk).delete()

        self._assert_tally_refused("no recorded start")


class PagesReadTheManifestTests(_StartedElectionCase):
    """A database writer who changes the live rows after the start must not change what the pages show."""

    def setUp(self) -> None:
        super().setUp()
        with election_freeze_trigger_disabled():
            Election.objects.filter(pk=self.election.pk).update(number_of_seats=3, quorum=77)
        Candidate.objects.filter(pk=self.alice.pk).update(freeipa_username="mallory")
        # A group that only exists in the live rows.
        group = ExclusionGroup.objects.bulk_create(
            [ExclusionGroup(election=self.election, name="Rows only", max_elected=1)]
        )[0]
        ExclusionGroupCandidate.objects.bulk_create(
            [ExclusionGroupCandidate(exclusion_group=group, candidate=self.alice)]
        )

    def test_the_detail_page_shows_the_manifests_seats_quorum_and_groups(self) -> None:
        manifest = self.election.config_manifest

        with patch_freeipa_users(*self.users):
            election = self.client.get(reverse("api-election-detail-page", args=[self.election.id])).json()["election"]

        self.assertEqual(election["number_of_seats"], manifest["number_of_seats"])
        self.assertEqual(election["quorum"], manifest["quorum"])
        self.assertEqual(election["turnout_stats"]["quorum_percent"], manifest["quorum"])
        self.assertEqual(election["exclusion_groups"], [])

    def test_the_candidate_list_shows_manifest_names(self) -> None:
        with patch_freeipa_users(*self.users):
            response = self.client.get(reverse("api-election-detail-candidates", args=[self.election.id]))

        items = response.json()["candidates"]["items"]
        self.assertEqual(sorted(item["username"] for item in items), ["alice", "voter1"])

    def test_the_vote_page_offers_the_manifests_slate_under_its_names(self) -> None:
        with (
            patch_freeipa_users(*self.users),
            patch("core.views_elections.vote.block_action_without_coc", return_value=None),
        ):
            response = self.client.get(reverse("api-election-vote", args=[self.election.id]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {(item["id"], item["username"]) for item in response.json()["candidates"]},
            {(candidate["id"], candidate["freeipa_username"]) for candidate in self.election.config_manifest["candidates"]},
        )

    def test_a_candidate_row_added_after_the_start_cannot_be_ranked(self) -> None:
        extra = Candidate.objects.bulk_create([Candidate(election=self.election, freeipa_username="eve", nominated_by="x")])[0]

        with self.assertRaises(InvalidBallotError):
            submit_ballot(
                election=self.election, credential_public_id=self.credentials[0].public_id, ranking=[extra.id]
            )

    def test_the_turnout_report_counts_the_manifests_seats(self) -> None:
        with patch_freeipa_users(*self.users):
            response = self.client.get(reverse("api-elections-turnout-report-detail"))

        (row,) = [r for r in response.json()["rows"] if r["election"]["id"] == self.election.id]
        self.assertEqual(row["seats"], self.election.config_manifest["number_of_seats"])
        self.assertEqual(row["candidates_count"], len(self.election.config_manifest["candidates"]))


class DeletedIsTerminalTests(_StartedElectionCase):
    def test_no_status_can_follow_deleted(self) -> None:
        close_election(election=self.election)
        election = Election.objects.get(pk=self.election.pk)
        election.status = Election.Status.deleted
        election.save(update_fields=["status"])

        for target in (Election.Status.open, Election.Status.closed, Election.Status.tallied, Election.Status.draft):
            with self.subTest(target=target):
                election = Election.objects.get(pk=self.election.pk)
                election.status = target
                with self.assertRaises(ValidationError):
                    election.save()
                with self.assertRaises(ValidationError):
                    election.save(update_fields=["status"])
        self.assertEqual(Election.objects.get(pk=self.election.pk).status, Election.Status.deleted)

    def test_soft_deleting_a_started_election_keeps_its_credentials_and_ballots(self) -> None:
        self._vote()
        close_election(election=self.election)
        credentials, ballots = (
            VotingCredential.objects.filter(election=self.election).count(),
            Ballot.objects.filter(election=self.election).count(),
        )

        election = Election.objects.get(pk=self.election.pk)
        election.status = Election.Status.deleted
        election.save(update_fields=["status"])

        self.assertEqual(VotingCredential.objects.filter(election=self.election).count(), credentials)
        self.assertEqual(Ballot.objects.filter(election=self.election).count(), ballots)
