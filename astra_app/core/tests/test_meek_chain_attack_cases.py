
import datetime

from django.test import TestCase
from django.utils import timezone

from core.elections_services.ballots import submit_ballot
from core.elections_services.close_tally import close_election
from core.models import AuditLogEntry, Ballot, Candidate, Election, VotingCredential
from core.tests.ballot_chain import compute_chain_hash
from core.tests.utils_test_data import seed_row
from core.tokens import election_genesis_chain_hash


def _export_ballots_for_audit(*, election: Election) -> list[dict[str, object]]:
    """Return ballot rows in the same order/shape as the public ballots export.

    We intentionally unit-test tamper evidence by operating on this export-like
    representation: it's what independent auditors can actually download.
    """

    rows = list(
        Ballot.objects.filter(election=election)
        .order_by("created_at", "id")
        .values(
            "ranking",
            "weight",
            "ballot_hash",
            "chain_hash",
            "previous_chain_hash",
            "superseded_by__ballot_hash",
        )
    )
    for row in rows:
        row["superseded_by"] = row.pop("superseded_by__ballot_hash")
        row["is_counted"] = row["superseded_by"] is None
    return rows


def _published_chain_head(*, election: Election) -> str:
    entry = AuditLogEntry.objects.filter(election=election, event_type="election_closed", is_public=True).first()
    assert entry is not None
    assert isinstance(entry.payload, dict)
    chain_head = str(entry.payload.get("chain_head") or "")
    assert len(chain_head) == 64
    return chain_head


def _verify_chain(
    *,
    ballots: list[dict[str, object]],
    published_chain_head: str | None,
    genesis_hash: str,
) -> tuple[int | None, str]:
    """Verify the per-election commitment chain.

    Returns a tuple: (mismatch_index_1_based | None, computed_chain_head).
    """

    prev = genesis_hash
    computed_chain_head = genesis_hash

    for idx, row in enumerate(ballots, start=1):
        ballot_hash = str(row.get("ballot_hash") or "")
        previous_chain_hash = str(row.get("previous_chain_hash") or "")
        chain_hash = str(row.get("chain_hash") or "")

        if previous_chain_hash != prev:
            return idx, computed_chain_head

        expected_chain_hash = compute_chain_hash(previous_chain_hash=prev, ballot_hash=ballot_hash)
        if chain_hash != expected_chain_hash:
            return idx, computed_chain_head

        prev = chain_hash
        computed_chain_head = chain_hash

    if published_chain_head is not None and computed_chain_head != published_chain_head:
        # Anchor mismatch: the chain is internally consistent, but it does not
        # match the published chain head.
        return len(ballots) or 1, computed_chain_head

    return None, computed_chain_head


class MeekVotingAttackTests(TestCase):
    def _create_open_election(self) -> Election:
        now = timezone.now()
        return Election.objects.create(
            name="Attack test election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=2,
            status=Election.Status.open,
        )

    def _create_candidates(self, *, election: Election) -> tuple[Candidate, Candidate, Candidate]:
        c1 = seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="n")
        c2 = seed_row(Candidate,election=election, freeipa_username="bob", nominated_by="n")
        c3 = seed_row(Candidate,election=election, freeipa_username="carol", nominated_by="n")
        return c1, c2, c3

    def _create_credential(self, *, election: Election, public_id: str, username: str) -> VotingCredential:
        return VotingCredential.objects.create(
            election=election,
            public_id=public_id,
            freeipa_username=username,
            weight=1,
        )

    def test_attack_4_superseded_ballot_removal_detected_and_receipt_missing(self) -> None:
        election = self._create_open_election()
        c1, c2, _c3 = self._create_candidates(election=election)

        cred = self._create_credential(election=election, public_id="cred-1", username="voter")
        cred_other = self._create_credential(election=election, public_id="cred-2", username="voter2")

        receipt1 = submit_ballot(election=election, credential_public_id=cred.public_id, ranking=[c1.id])
        receipt2 = submit_ballot(election=election, credential_public_id=cred.public_id, ranking=[c2.id])
        submit_ballot(election=election, credential_public_id=cred_other.public_id, ranking=[c1.id, c2.id])

        self.assertNotEqual(receipt1.ballot.ballot_hash, receipt2.ballot.ballot_hash)
        close_election(election=election)
        published_head = _published_chain_head(election=election)

        ballots = _export_ballots_for_audit(election=election)
        self.assertEqual(len(ballots), 3)

        superseded_hash = receipt1.ballot.ballot_hash
        tampered = [row for row in ballots if str(row.get("ballot_hash")) != superseded_hash]
        self.assertEqual(len(tampered), 2)

        mismatch_idx, _computed_head = _verify_chain(
            ballots=tampered,
            published_chain_head=published_head,
            genesis_hash=election_genesis_chain_hash(election.id),
        )
        self.assertIsNotNone(mismatch_idx)

        # Auditor detection: a ballot submission audit event exists for the receipt,
        # but the published ballot export is missing that receipt.
        audit_hashes = {
            str(payload.get("ballot_hash") or "")
            for payload in AuditLogEntry.objects.filter(election=election, event_type="ballot_submitted")
            .values_list("payload", flat=True)
            if isinstance(payload, dict)
        }
        export_hashes = {str(row.get("ballot_hash") or "") for row in ballots}
        tampered_hashes = {str(row.get("ballot_hash") or "") for row in tampered}
        self.assertIn(superseded_hash, audit_hashes)
        self.assertNotIn(superseded_hash, tampered_hashes)
        self.assertEqual(export_hashes - tampered_hashes, {superseded_hash})
