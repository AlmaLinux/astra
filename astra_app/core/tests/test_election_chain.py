import datetime
import importlib.util
import io
import json
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import mail_runs
from core.election_chain import config_manifest_sha256, election_genesis_hash
from core.elections_services import close_tally, exports
from core.elections_services.ballots import submit_ballot
from core.elections_services.start import ElectionStartOpenResult, election_start_preview, open_election_for_start
from core.elections_timestamping import get_public_payload
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.mail_runs import MailRunActive
from core.models import (
    AuditLogEntry,
    Ballot,
    Candidate,
    Election,
    ExclusionGroup,
    ExclusionGroupCandidate,
    Membership,
    MembershipType,
    VotingCredential,
)
from core.tests.ballot_chain import compute_chain_hash
from core.tests.utils_test_data import (
    FAR_FUTURE,
    deliver_mail_runs_inline,
    ensure_core_categories,
    patch_election_groups,
    patch_freeipa_users,
    seed_row,
)
from core.tokens import election_chain_anchor_hash, election_genesis_chain_hash


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
class ElectionChainStartTests(TestCase):
    """The start fixes the count configuration into a manifest and anchors the chain to it."""

    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        self.enterContext(
            patch_election_groups(FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []}))
        )
        self.now = timezone.now()
        voter_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            description="",
            category_id="individual",
            sort_order=1,
            enabled=True,
            votes=1,
        )
        for username in ("voter1", "alice", "bob", "nominator"):
            Membership.objects.create(
                target_username=username,
                membership_type=voter_type,
                created_at=self.now - datetime.timedelta(days=200),
                expires_at=FAR_FUTURE,
            )
        self.election = Election.objects.create(
            name="Chain election",
            description="",
            start_datetime=self.now + datetime.timedelta(days=1),
            end_datetime=self.now + datetime.timedelta(days=2),
            number_of_seats=1,
            quorum=10,
            status=Election.Status.draft,
            voting_email_subject="Hello",
            voting_email_html="<p>Hi</p>",
            voting_email_text="Hi",
        )
        self.alice = seed_row(Candidate, election=self.election, freeipa_username="alice", nominated_by="nominator")
        self.bob = seed_row(Candidate, election=self.election, freeipa_username="bob", nominated_by="nominator")
        group = seed_row(ExclusionGroup, election=self.election, name="Same employer", max_elected=1)
        seed_row(ExclusionGroupCandidate, exclusion_group=group, candidate=self.alice)
        seed_row(ExclusionGroupCandidate, exclusion_group=group, candidate=self.bob)

    def _open(self, **settings_overrides: Any) -> ElectionStartOpenResult:
        voter = FreeIPAUser("voter1", {"uid": ["voter1"], "memberof_group": [], "mail": ["voter1@example.com"]})
        with (
            override_settings(**settings_overrides),
            patch_freeipa_users(voter),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            deliver_mail_runs_inline(),
            patch("core.mail_runner.send_voting_credential_email", autospec=True, return_value=None),
        ):
            return open_election_for_start(election_id=self.election.id, scheduled=False)

    def _start(self, **settings_overrides: Any) -> Election:
        result = self._open(**settings_overrides)
        self.assertEqual(result.status, "opened", result.reasons)
        self.election.refresh_from_db()
        return self.election

    def _lot(self) -> dict[int, uuid.UUID]:
        return {c.id: c.tiebreak_uuid for c in Candidate.objects.filter(election=self.election)}

    def _vote_and_close(self, election: Election) -> None:
        credential = VotingCredential.objects.filter(election=election).first()
        submit_ballot(
            election=election, credential_public_id=credential.public_id, ranking=[self.bob.id, self.alice.id]
        )
        close_tally.close_election(election=election)
        election.refresh_from_db()

    def test_an_election_has_exactly_one_start_entry(self) -> None:
        election = self._start()

        # A second start (a retry, a concurrent request) is refused by the service...
        again = open_election_for_start(election_id=election.id, scheduled=False)
        self.assertEqual(again.status, "skipped")
        # ...and the database refuses a second public entry that would be attested and announced twice.
        with self.assertRaises(IntegrityError), transaction.atomic():
            AuditLogEntry.objects.create(election=election, event_type="election_started", payload={}, is_public=True)

        self.assertEqual(AuditLogEntry.objects.filter(election=election, event_type="election_started").count(), 1)

    def test_a_start_that_fails_after_the_mail_run_is_queued_signs_nothing_public(self) -> None:
        # A Rekor entry is permanent: a start rolled back after being signed would leave an entry for an
        # election, manifest and lot that never existed, which looks like a redrawn lot.
        attestation = {"ELECTION_REKOR_ENDPOINT": "https://rekor.example", "ELECTION_REKOR_SIGNING_KEY": "unused"}
        with (
            patch("core.elections_services.start.signer_public_key_pem", return_value="PEM"),
            patch("core.elections_services.start.attempt_attestation") as attest,
            patch("core.elections_services.start.mail_runs.start", side_effect=MailRunActive("running")),
            self.assertRaises(MailRunActive),
        ):
            self._open(**attestation)

        attest.assert_not_called()

    def test_a_successful_start_signs_the_start_once_after_the_mail_run_is_queued(self) -> None:
        attestation = {"ELECTION_REKOR_ENDPOINT": "https://rekor.example", "ELECTION_REKOR_SIGNING_KEY": "unused"}
        order: list[str] = []
        real_start = mail_runs.start

        def start_run(**kwargs: Any) -> Any:
            order.append("mail run")
            return real_start(**kwargs)

        with (
            patch("core.elections_services.start.signer_public_key_pem", return_value="PEM"),
            patch("core.elections_services.start.attempt_attestation", side_effect=lambda entry: order.append("sign")),
            patch("core.elections_services.start.mail_runs.start", side_effect=start_run),
        ):
            self._start(**attestation)

        self.assertEqual(order, ["mail run", "sign"])

    def test_start_draws_the_tie_break_lot_and_attests_it(self) -> None:
        before = self._lot()

        election = self._start()

        after = self._lot()
        self.assertTrue(all(after[cid] != before[cid] for cid in before))
        manifest_lot = {c["id"]: c["tiebreak_uuid"] for c in election.config_manifest["candidates"]}
        self.assertEqual(manifest_lot, {cid: str(u) for cid, u in after.items()})
        started = AuditLogEntry.objects.get(election=election, event_type="election_started")
        self.assertEqual({c["id"]: c["tiebreak_uuid"] for c in started.payload["config_manifest"]["candidates"]}, manifest_lot)

    def test_a_refused_start_leaves_the_lot_unchanged(self) -> None:
        before = self._lot()
        Election.objects.filter(pk=self.election.pk).update(end_datetime=self.now - datetime.timedelta(days=1))

        result = open_election_for_start(election_id=self.election.id, scheduled=False)

        self.assertEqual(result.status, "invalid")
        self.assertEqual(self._lot(), before)

    def test_a_start_refused_at_the_last_check_leaves_the_lot_unchanged(self) -> None:
        # Eligibility is the last check before credentials and the lot; a refusal there returns
        # without raising, so anything written before it would be committed.
        before = self._lot()
        Membership.objects.filter(target_username="alice").delete()

        result = self._open()

        self.assertEqual(result.status, "invalid")
        self.assertEqual(result.reasons, ("Candidate is not eligible: alice",))
        self.assertEqual(self._lot(), before)

    def test_a_start_that_fails_after_the_draw_rolls_the_lot_back(self) -> None:
        before = self._lot()
        drawn: list[dict[int, uuid.UUID]] = []

        def fail_after_the_draw(**_: object) -> dict[str, object]:
            drawn.append(self._lot())
            raise RuntimeError("manifest failed")

        with (
            patch("core.elections_services.start.build_config_manifest", side_effect=fail_after_the_draw),
            self.assertRaisesMessage(RuntimeError, "manifest failed"),
        ):
            self._open()

        # The lot had been drawn when the start failed, and the rollback undid it.
        self.assertTrue(all(drawn[0][cid] != before[cid] for cid in before))
        self.assertEqual(self._lot(), before)
        self.assertEqual(Election.objects.get(pk=self.election.pk).status, Election.Status.draft)

    def test_a_group_cap_below_one_refuses_the_start(self) -> None:
        # The form and the model validator refuse it, but the column allows 0, and the tally rejects it.
        ExclusionGroup.objects.filter(election=self.election).update(max_elected=0)

        result = self._open()

        self.assertEqual(result.status, "invalid")
        self.assertEqual(len(result.reasons), 1)
        self.assertIn("at least one winner", result.reasons[0])
        self.assertIn("Same employer", result.reasons[0])
        self.assertFalse(VotingCredential.objects.filter(election=self.election).exists())

    def test_a_candidate_in_two_exclusion_groups_refuses_the_start(self) -> None:
        other = seed_row(ExclusionGroup, election=self.election, name="Same region", max_elected=1)
        seed_row(ExclusionGroupCandidate, exclusion_group=other, candidate=self.alice)

        result = open_election_for_start(election_id=self.election.id, scheduled=False)

        self.assertEqual(result.status, "invalid")
        self.assertEqual(len(result.reasons), 1)
        self.assertIn("alice", result.reasons[0])
        self.assertIn("Same employer", result.reasons[0])
        self.assertIn("Same region", result.reasons[0])
        self.assertFalse(VotingCredential.objects.filter(election=self.election).exists())

    def test_the_start_preview_says_how_many_seats_the_caps_allow_filling(self) -> None:
        Election.objects.filter(pk=self.election.pk).update(number_of_seats=2)
        self.election.refresh_from_db()

        with patch("core.elections_services.start.eligible_voters_from_memberships", return_value=[]):
            capped = election_start_preview(election=self.election)
            ExclusionGroup.objects.filter(election=self.election).delete()
            uncapped = election_start_preview(election=self.election)

        self.assertEqual(capped.fillable_seat_count, 1)
        self.assertEqual(uncapped.fillable_seat_count, 2)

    def test_start_stores_a_manifest_of_the_count_configuration_and_anchors_the_chain_to_it(self) -> None:
        election = self._start()

        manifest = election.config_manifest
        self.assertEqual(election.chain_version, 2)
        self.assertEqual(manifest["election_id"], election.id)
        self.assertEqual(manifest["number_of_seats"], 1)
        self.assertEqual(manifest["quorum"], 10)
        self.assertEqual(
            [(c["id"], c["freeipa_username"], c["tiebreak_uuid"]) for c in manifest["candidates"]],
            # The lot is redrawn at start, so the rows are re-read.
            [(c.id, c.freeipa_username, str(c.tiebreak_uuid)) for c in Candidate.objects.order_by("id")],
        )
        self.assertEqual(manifest["exclusion_groups"][0]["candidate_ids"], [self.alice.id, self.bob.id])
        # Editable after the start, and not part of the count, so not committed.
        self.assertNotIn("name", manifest)
        self.assertNotIn("nominated_by", str(manifest))

        digest = config_manifest_sha256(manifest)
        genesis = election_chain_anchor_hash(election_id=election.id, config_manifest_sha256=digest)
        self.assertEqual(election_genesis_hash(election=election), genesis)
        self.assertNotEqual(genesis, election_genesis_chain_hash(election.id))

        started = AuditLogEntry.objects.get(election=election, event_type="election_started")
        self.assertEqual(started.payload["genesis_chain_hash"], genesis)
        self.assertEqual(started.payload["config_manifest"], manifest)
        self.assertEqual(started.payload["config_manifest_sha256"], digest)
        self.assertEqual(started.payload["chain_version"], 2)

    def test_first_ballot_chains_from_the_anchored_genesis(self) -> None:
        election = self._start()
        self._vote_and_close(election)

        ballot = Ballot.objects.get(election=election)
        self.assertEqual(ballot.previous_chain_hash, election_genesis_hash(election=election))
        closed = AuditLogEntry.objects.get(election=election, event_type="election_closed")
        self.assertEqual(closed.payload["chain_head"], ballot.chain_hash)

    def test_started_payload_commits_the_rekor_signer_key_and_survives_an_unreadable_key(self) -> None:
        attestation = {"ELECTION_REKOR_ENDPOINT": "https://rekor.example", "ELECTION_REKOR_SIGNING_KEY": "unused"}
        with (
            patch("core.elections_services.start.signer_public_key_pem", return_value="PEM"),
            patch("core.elections_services.start.attempt_attestation"),
        ):
            election = self._start(**attestation)
        started = AuditLogEntry.objects.get(election=election, event_type="election_started")
        self.assertEqual(started.payload["rekor_signer_public_key"], "PEM")
        self.assertEqual(get_public_payload(started)["rekor_signer_public_key"], "PEM")

    def test_unreadable_signer_key_does_not_block_the_start(self) -> None:
        attestation = {"ELECTION_REKOR_ENDPOINT": "https://rekor.example", "ELECTION_REKOR_SIGNING_KEY": "unused"}
        with (
            patch("core.elections_services.start.signer_public_key_pem", side_effect=ValueError("bad key")),
            patch("core.elections_services.start.attempt_attestation"),
        ):
            election = self._start(**attestation)
        self.assertEqual(election.status, Election.Status.open)
        started = AuditLogEntry.objects.get(election=election, event_type="election_started")
        self.assertNotIn("rekor_signer_public_key", started.payload)

    def test_chain_root_fields_are_frozen_once_started(self) -> None:
        election = self._start()
        election.config_manifest = {**election.config_manifest, "number_of_seats": 5}
        with self.assertRaises(ValidationError):
            election.save()
        election.refresh_from_db()
        election.chain_version = 1
        with self.assertRaises(ValidationError):
            election.save(update_fields=["chain_version"])

    def test_renaming_after_the_start_does_not_move_the_chain_root(self) -> None:
        election = self._start()
        genesis = election_genesis_hash(election=election)
        election.name = "Renamed after the start"
        election.save(update_fields=["name"])
        election.refresh_from_db()
        self.assertEqual(election_genesis_hash(election=election), genesis)

    def test_exports_carry_matching_root_metadata_and_map_ids_from_the_manifest(self) -> None:
        election = self._start()
        self._vote_and_close(election)
        # A write to the live row after the start must not change what the exports say.
        Candidate.objects.filter(pk=self.alice.pk).update(freeipa_username="mallory")

        ballots = exports.build_public_ballots_export(election=election)
        audit = exports.build_public_audit_export(election=election)

        expected_root = {
            "election_id": election.id,
            "chain_version": 2,
            "chain_root_kind": "config_anchor_v2",
            "genesis_hash": election_genesis_hash(election=election),
            "chain_head": Ballot.objects.get(election=election).chain_hash,
        }
        for export in (ballots, audit):
            self.assertEqual({key: export[key] for key in expected_root}, expected_root)
            self.assertTrue(export["published_at"].endswith("Z"))
        self.assertEqual(ballots["ballots"][0]["ranking"], ["bob", "alice"])
        self.assertEqual(audit["election"]["config_manifest"], election.config_manifest)
        self.assertEqual(audit["election"]["config_manifest_sha256"], config_manifest_sha256(election.config_manifest))
        self.assertEqual(audit["election"]["exclusion_groups"], election.config_manifest["exclusion_groups"])

    def test_the_chain_verifier_accepts_the_servers_own_exports(self) -> None:
        """Guards the manifest digest and anchor formulas against drifting between server and script."""
        election = self._start()
        self._vote_and_close(election)
        ballot = Ballot.objects.get(election=election)
        spec = importlib.util.spec_from_file_location(
            "verify_ballot_chain", Path(__file__).resolve().parents[1] / "static" / "verify-ballot-chain.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        def published(export: dict[str, object]) -> dict[str, object]:
            return json.loads(json.dumps(export, cls=DjangoJSONEncoder))

        with redirect_stdout(io.StringIO()):
            code = module.verify_chain(
                export=published(exports.build_public_ballots_export(election=election)),
                audit_data=published(exports.build_public_audit_export(election=election)),
                election_id=election.id,
                ballot_receipt_code=ballot.ballot_hash,
                previous_ledger_hash=ballot.previous_chain_hash,
                final_chain_head=ballot.chain_hash,
                my_current_ledger_hash=ballot.chain_hash,
                my_ranking="bob,alice",
                my_weight=1,
            )
        self.assertEqual(code, 0)

    def test_public_endpoints_serve_the_metadata(self) -> None:
        election = self._start()
        self._vote_and_close(election)
        for route in ("election-public-ballots", "election-public-audit"):
            body = self.client.get(reverse(route, args=[election.id])).json()
            self.assertEqual(body["election_id"], election.id)
            self.assertEqual(body["chain_version"], 2)


class LegacyChainTests(TestCase):
    """Elections started before the manifest keep the original genesis and verify as before."""

    def test_pre_manifest_election_keeps_the_legacy_genesis_and_exports_say_so(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Old election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )
        candidate = seed_row(Candidate, election=election, freeipa_username="alice", nominated_by="nominator")
        genesis = election_genesis_chain_hash(election.id)
        ballot_hash = Ballot.compute_hash(
            election_id=election.id, credential_public_id="cred-1", ranking=[candidate.id], weight=1, nonce="0" * 32
        )
        Ballot.objects.create(
            election=election,
            credential_public_id="cred-1",
            ranking=[candidate.id],
            weight=1,
            ballot_hash=ballot_hash,
            previous_chain_hash=genesis,
            chain_hash=compute_chain_hash(previous_chain_hash=genesis, ballot_hash=ballot_hash),
        )

        ballots = exports.build_public_ballots_export(election=election)
        audit = exports.build_public_audit_export(election=election)

        for export in (ballots, audit):
            self.assertEqual(export["chain_version"], 1)
            self.assertEqual(export["chain_root_kind"], "legacy_genesis")
            self.assertEqual(export["genesis_hash"], genesis)
        self.assertEqual(ballots["ballots"][0]["ranking"], ["alice"])
        self.assertNotIn("config_manifest", audit["election"])
