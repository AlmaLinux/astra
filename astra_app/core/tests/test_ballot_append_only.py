
import datetime
from unittest.mock import patch

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TestCase
from django.utils import timezone

from core.elections_services.ballots import submit_ballot
from core.elections_services.close_tally import close_election
from core.elections_services.exports import build_public_ballots_export
from core.models import AuditLogEntry, Ballot, Candidate, Election, VotingCredential
from core.tests.utils_test_data import seed_row


class BallotAppendOnlyTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        now = timezone.now()
        self.election = Election.objects.create(
            name="Append-only ballot election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        self.c1 = seed_row(Candidate,
            election=self.election,
            freeipa_username="alice",
            nominated_by="nominator",
        )
        self.c2 = seed_row(Candidate,
            election=self.election,
            freeipa_username="bob",
            nominated_by="nominator",
        )
        self.cred = VotingCredential.objects.create(
            election=self.election,
            public_id="cred-append-only",
            freeipa_username="voter1",
            weight=1,
        )

    def test_ballot_rows_cannot_be_deleted(self) -> None:
        receipt = submit_ballot(
            election=self.election,
            credential_public_id=self.cred.public_id,
            ranking=[self.c1.id, self.c2.id],
        )
        ballot = receipt.ballot

        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                ballot.delete()

    def test_ballot_rows_cannot_be_updated_except_superseded_by(self) -> None:
        receipt = submit_ballot(
            election=self.election,
            credential_public_id=self.cred.public_id,
            ranking=[self.c1.id, self.c2.id],
        )
        ballot = receipt.ballot

        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                Ballot.objects.filter(pk=ballot.pk).update(ranking=[self.c2.id, self.c1.id])

        Ballot.objects.filter(pk=ballot.pk).update(superseded_by=None)

    def test_superseded_by_must_point_forward(self) -> None:
        receipt1 = submit_ballot(
            election=self.election,
            credential_public_id=self.cred.public_id,
            ranking=[self.c1.id],
        )
        ballot1 = receipt1.ballot

        receipt2 = submit_ballot(
            election=self.election,
            credential_public_id=self.cred.public_id,
            ranking=[self.c2.id],
        )
        ballot2 = receipt2.ballot

        # The normal direction (ballot1 -> ballot2) is created by submit_ballot.
        ballot1.refresh_from_db(fields=["superseded_by_id"])
        self.assertEqual(ballot1.superseded_by_id, ballot2.id)

        # Backdating / cycling should be rejected.
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                Ballot.objects.filter(pk=ballot2.pk).update(superseded_by=ballot1)
                # `core_ballot_validate_supersession_trg` is DEFERRABLE INITIALLY DEFERRED.
                # In Django TestCase, the outer transaction doesn't commit, so force evaluation here.
                connection.check_constraints()


class BallotChainOrderTests(TestCase):
    """Chain order follows insertion order, not the application clock."""

    def setUp(self) -> None:
        super().setUp()
        now = timezone.now()
        self.election = Election.objects.create(
            name="Chain order election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        self.candidate = seed_row(Candidate,
            election=self.election,
            freeipa_username="alice",
            nominated_by="nominator",
        )
        self.credentials = [
            VotingCredential.objects.create(
                election=self.election,
                public_id=f"cred-chain-order-{i}",
                freeipa_username=f"voter{i}",
                weight=1,
            )
            for i in range(3)
        ]

    def _submit_with_clock_step_back(self, *, stepped_back_index: int = 1) -> list[Ballot]:
        """Submit three ballots; the one at `stepped_back_index` sees the clock one hour earlier."""
        ballots: list[Ballot] = []
        for index, credential in enumerate(self.credentials):
            if index == stepped_back_index:
                with patch("django.utils.timezone.now", return_value=timezone.now() - datetime.timedelta(hours=1)):
                    receipt = submit_ballot(
                        election=self.election,
                        credential_public_id=credential.public_id,
                        ranking=[self.candidate.id],
                    )
            else:
                receipt = submit_ballot(
                    election=self.election,
                    credential_public_id=credential.public_id,
                    ranking=[self.candidate.id],
                )
            ballots.append(receipt.ballot)
        return ballots

    def test_clock_step_back_does_not_fork_chain(self) -> None:
        a, b, c = self._submit_with_clock_step_back()

        self.assertEqual(b.previous_chain_hash, a.chain_hash)
        self.assertEqual(c.previous_chain_hash, b.chain_hash)
        export = build_public_ballots_export(election=self.election)
        self.assertEqual(export["chain_head"], c.chain_hash)
        self.assertEqual(
            [row["chain_hash"] for row in export["ballots"]],
            [a.chain_hash, b.chain_hash, c.chain_hash],
        )

    def test_close_records_last_inserted_ballot_as_chain_head(self) -> None:
        *_, c = self._submit_with_clock_step_back(stepped_back_index=2)

        close_election(election=self.election)

        closed = AuditLogEntry.objects.get(election=self.election, event_type="election_closed")
        self.assertEqual(closed.payload["chain_head"], c.chain_hash)

    def test_database_rejects_forked_chain(self) -> None:
        a, *_ = self._submit_with_clock_step_back()

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Ballot.objects.create(
                    election=self.election,
                    credential_public_id="cred-fork",
                    ranking=[self.candidate.id],
                    weight=1,
                    ballot_hash="f" * 64,
                    previous_chain_hash=a.previous_chain_hash,
                    chain_hash="e" * 64,
                )


class BallotCoarsenAtCloseTests(TestCase):
    """Closing coarsens Ballot.created_at to the UTC date; nothing else may rewrite it."""

    def setUp(self) -> None:
        super().setUp()
        now = timezone.now()
        self.election = Election.objects.create(
            name="Coarsen election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        self.candidate = seed_row(Candidate,
            election=self.election,
            freeipa_username="alice",
            nominated_by="nominator",
        )
        self.credentials = [
            VotingCredential.objects.create(
                election=self.election,
                public_id=f"cred-coarsen-{i}",
                freeipa_username=f"voter{i}",
                weight=1,
            )
            for i in range(2)
        ]

    def _submit_all(self) -> list[Ballot]:
        return [
            submit_ballot(
                election=self.election,
                credential_public_id=credential.public_id,
                ranking=[self.candidate.id],
            ).ballot
            for credential in self.credentials
        ]

    def test_close_truncates_created_at_to_utc_midnight(self) -> None:
        ballots = self._submit_all()
        expected = [
            b.created_at.astimezone(datetime.UTC).replace(hour=0, minute=0, second=0, microsecond=0) for b in ballots
        ]

        close_election(election=self.election)

        actual = list(Ballot.objects.filter(election=self.election).order_by("id").values_list("created_at", flat=True))
        self.assertEqual(actual, expected)

    def test_close_keeps_chain_and_public_export_intact(self) -> None:
        ballots = self._submit_all()
        before = build_public_ballots_export(election=self.election)

        close_election(election=self.election)

        after = build_public_ballots_export(election=self.election)
        self.assertEqual(after["ballots"], before["ballots"])
        self.assertEqual(after["chain_head"], ballots[-1].chain_hash)

    def test_created_at_cannot_be_rewritten_while_open(self) -> None:
        (ballot, *_) = self._submit_all()

        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                Ballot.objects.filter(pk=ballot.pk).update(created_at=ballot.created_at.replace(hour=0, minute=0))

    def test_closed_election_only_allows_truncation_of_created_at(self) -> None:
        (ballot, *_) = self._submit_all()
        close_election(election=self.election)

        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                Ballot.objects.filter(pk=ballot.pk).update(created_at=timezone.now())
