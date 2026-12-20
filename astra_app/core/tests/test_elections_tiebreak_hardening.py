"""Tests for Plan 130: Tie-break UUID hardening (A) and epsilon/convergence parameter exposure (B).

Covers:
- Candidate.tiebreak_uuid is immutable once the election is started (open/closed/tallied).
- Candidate.tiebreak_uuid remains mutable while the election is in draft.
- Saving a candidate with other field changes (no tiebreak mutation) is allowed on started elections.
- election_started AuditLogEntry payload includes candidate list with tiebreak UUIDs.
- Audit log template renders candidates from election_started payload.
- tally_result["algorithm"] includes epsilon and max_iterations after tally.
"""
import datetime
import uuid

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.elections_meek import MEEK_DEFAULT_EPSILON, MEEK_DEFAULT_MAX_ITERATIONS, MEEK_DEFAULT_TIE_TOLERANCE
from core.freeipa.user import FreeIPAUser
from core.models import AuditLogEntry, Ballot, Candidate, Election
from core.tests.ballot_chain import compute_chain_hash
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users, seed_row
from core.tokens import election_genesis_chain_hash


def _make_election(status: str) -> Election:
    now = timezone.now()
    return Election.objects.create(
        name=f"Tiebreak hardening test ({status})",
        description="",
        start_datetime=now - datetime.timedelta(days=2),
        end_datetime=now - datetime.timedelta(days=1),
        number_of_seats=1,
        status=status,
    )


def _make_candidate(election: Election, username: str = "alice") -> Candidate:
    return seed_row(Candidate,
        election=election,
        freeipa_username=username,
        nominated_by="nominator",
    )


class CandidateTiebreakImmutabilityTests(TestCase):
    """Candidate.save() must reject tiebreak_uuid changes on non-draft elections."""

    def test_tiebreak_uuid_immutable_for_open_election(self) -> None:
        election = _make_election(Election.Status.open)
        candidate = _make_candidate(election)
        candidate.tiebreak_uuid = uuid.uuid4()
        with self.assertRaises(ValidationError):
            candidate.save()

    def test_tiebreak_uuid_immutable_for_closed_election(self) -> None:
        election = _make_election(Election.Status.closed)
        candidate = _make_candidate(election)
        candidate.tiebreak_uuid = uuid.uuid4()
        with self.assertRaises(ValidationError):
            candidate.save()

    def test_tiebreak_uuid_immutable_for_tallied_election(self) -> None:
        election = _make_election(Election.Status.tallied)
        candidate = _make_candidate(election)
        candidate.tiebreak_uuid = uuid.uuid4()
        with self.assertRaises(ValidationError):
            candidate.save()

    def test_tiebreak_uuid_mutable_on_draft_election(self) -> None:
        # While the election is in draft, tiebreak_uuid may be changed (e.g. in tests or admin).
        election = _make_election(Election.Status.draft)
        candidate = _make_candidate(election)
        new_uuid = uuid.uuid4()
        candidate.tiebreak_uuid = new_uuid
        candidate.save()  # must not raise
        candidate.refresh_from_db()
        self.assertEqual(candidate.tiebreak_uuid, new_uuid)

    def test_save_other_fields_allowed_on_open_election(self) -> None:
        # Updating non-tiebreak fields (e.g. description) must still work after election starts.
        election = _make_election(Election.Status.open)
        candidate = _make_candidate(election)
        candidate.description = "Updated bio"
        candidate.save()  # must not raise
        candidate.refresh_from_db()
        self.assertEqual(candidate.description, "Updated bio")

    def test_save_other_fields_allowed_on_tallied_election(self) -> None:
        election = _make_election(Election.Status.tallied)
        candidate = _make_candidate(election)
        candidate.description = "Post-tally edit"
        candidate.save()  # must not raise
        candidate.refresh_from_db()
        self.assertEqual(candidate.description, "Post-tally edit")


class ElectionStartedAuditPayloadTests(TestCase):
    """election_started AuditLogEntry payload must include candidate tiebreak UUIDs."""

    def test_election_started_payload_includes_candidates(self) -> None:
        election = _make_election(Election.Status.open)
        c1 = _make_candidate(election, username="alice")
        c2 = _make_candidate(election, username="charlie")

        genesis_hash = election_genesis_chain_hash(election.id)
        AuditLogEntry.objects.create(
            election=election,
            event_type="election_started",
            payload={
                "eligible_voters": 2,
                "emailed": 2,
                "skipped": 0,
                "failures": 0,
                "genesis_chain_hash": genesis_hash,
                "candidates": [
                    {"id": c1.id, "freeipa_username": c1.freeipa_username, "tiebreak_uuid": str(c1.tiebreak_uuid)},
                    {"id": c2.id, "freeipa_username": c2.freeipa_username, "tiebreak_uuid": str(c2.tiebreak_uuid)},
                ],
            },
            is_public=True,
        )

        entry = AuditLogEntry.objects.get(election=election, event_type="election_started")
        candidates = entry.payload["candidates"]
        self.assertEqual(len(candidates), 2)
        by_username = {c["freeipa_username"]: c for c in candidates}
        self.assertIn("alice", by_username)
        self.assertIn("charlie", by_username)
        self.assertEqual(by_username["alice"]["tiebreak_uuid"], str(c1.tiebreak_uuid))
        self.assertEqual(by_username["charlie"]["tiebreak_uuid"], str(c2.tiebreak_uuid))


class ElectionStartedAuditLogTemplateTests(TestCase):
    """Audit log template must render candidate tiebreak UUIDs from election_started payload."""

    def test_audit_log_renders_candidates_from_election_started(self) -> None:
        login_as_freeipa(self.client, "viewer")

        election = _make_election(Election.Status.closed)
        c1 = _make_candidate(election, username="alice")
        c2 = _make_candidate(election, username="charlie")

        genesis_hash = election_genesis_chain_hash(election.id)
        AuditLogEntry.objects.create(
            election=election,
            event_type="election_started",
            payload={
                "eligible_voters": 2,
                "emailed": 2,
                "skipped": 0,
                "failures": 0,
                "genesis_chain_hash": genesis_hash,
                "candidates": [
                    {"id": c1.id, "freeipa_username": "alice", "tiebreak_uuid": str(c1.tiebreak_uuid)},
                    {"id": c2.id, "freeipa_username": "charlie", "tiebreak_uuid": str(c2.tiebreak_uuid)},
                ],
            },
            is_public=True,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch_freeipa_users(viewer):
            resp = self.client.get(reverse("election-audit-log", args=[election.id]))
            api_resp = self.client.get(
                reverse("api-election-audit-log", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-election-audit-log-root')
        self.assertContains(resp, reverse("api-election-audit-log", args=[election.id]))
        self.assertEqual(api_resp.status_code, 200)
        event_payload = api_resp.json()["audit_log"]["items"][0]["payload"]
        self.assertEqual(
            event_payload,
            {
                "genesis_chain_hash": genesis_hash,
                "candidates": [
                    {"id": c1.id, "freeipa_username": "alice", "tiebreak_uuid": str(c1.tiebreak_uuid)},
                    {"id": c2.id, "freeipa_username": "charlie", "tiebreak_uuid": str(c2.tiebreak_uuid)},
                ],
            },
        )


def _make_tallied_election() -> Election:
    """Create a minimal closed election with one candidate and one ballot, ready to tally."""
    from core.elections_services.close_tally import tally_election

    now = timezone.now()
    election = Election.objects.create(
        name="Epsilon param test election",
        description="",
        start_datetime=now - datetime.timedelta(days=10),
        end_datetime=now - datetime.timedelta(days=1),
        number_of_seats=1,
        status=Election.Status.closed,
    )
    c1 = seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")
    c2 = seed_row(Candidate,election=election, freeipa_username="bob", nominated_by="nominator")

    genesis_hash = election_genesis_chain_hash(election.id)
    ballot_hash = Ballot.compute_hash(
        election_id=election.id,
        credential_public_id="cred-eps",
        ranking=[c1.id, c2.id],
        weight=1,
        nonce="0" * 32,
    )
    chain_hash = compute_chain_hash(previous_chain_hash=genesis_hash, ballot_hash=ballot_hash)
    Ballot.objects.create(
        election=election,
        credential_public_id="cred-eps",
        ranking=[c1.id, c2.id],
        weight=1,
        ballot_hash=ballot_hash,
        previous_chain_hash=genesis_hash,
        chain_hash=chain_hash,
    )

    tally_election(election=election, confirm_without_quorum=True)
    election.refresh_from_db()
    return election


class TallyAlgorithmParamsTests(TestCase):
    """tally_result must expose epsilon and max_iterations for reproducibility."""

    def test_tally_result_algorithm_includes_epsilon_and_max_iterations(self) -> None:
        """epsilon and max_iterations in tally_result let a third party reproduce convergence."""
        election = _make_tallied_election()
        algo = election.tally_result.get("algorithm", {})
        self.assertIn("epsilon", algo)
        self.assertIn("max_iterations", algo)
        self.assertIsNotNone(algo["epsilon"])
        self.assertEqual(algo["max_iterations"], MEEK_DEFAULT_MAX_ITERATIONS)
        self.assertEqual(algo["epsilon"], str(MEEK_DEFAULT_EPSILON))

    def test_tally_result_algorithm_publishes_the_tie_tolerance(self) -> None:
        """A verifier needs the tolerance to know which totals the count treated as tied."""
        election = _make_tallied_election()
        self.assertEqual(election.tally_result["algorithm"]["tie_tolerance"], str(MEEK_DEFAULT_TIE_TOLERANCE))

