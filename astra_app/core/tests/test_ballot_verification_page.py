
import datetime
import re
from unittest.mock import patch

from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.models import Ballot, Candidate, Election
from core.tests.ballot_chain import compute_chain_hash
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users, seed_row
from core.tokens import election_genesis_chain_hash


class BallotVerificationPageTests(TestCase):
    def _verify(self, receipt: str, *, client: Client | None = None, **extra: str):
        # The receipt travels in the JSON body: URLs end up in access logs and error reports.
        return (client or self.client).post(
            reverse("api-ballot-verify"),
            data={"receipt": receipt},
            content_type="application/json",
            HTTP_ACCEPT="application/json",
            **extra,
        )

    def test_verify_api_refuses_get_so_the_receipt_cannot_be_put_in_a_url(self) -> None:
        resp = self.client.get(reverse("api-ballot-verify"), data={"receipt": "a" * 64}, HTTP_ACCEPT="application/json")

        self.assertEqual(resp.status_code, 405)

    def test_anonymous_visitor_can_post_with_the_csrf_token_from_the_page(self) -> None:
        client = Client(enforce_csrf_checks=True)
        page = client.get(reverse("ballot-verify"))
        match = re.search(r'data-ballot-verify-csrf-token="([^"]+)"', page.content.decode())
        self.assertIsNotNone(match)

        self.assertEqual(self._verify("a" * 64, client=client).status_code, 403)
        self.assertEqual(
            self._verify("a" * 64, client=client, HTTP_X_CSRFTOKEN=match.group(1)).status_code,
            200,
        )

    def _create_ballot(
        self,
        *,
        election: Election,
        credential_public_id: str,
        ranking: list[int],
        weight: int,
        previous_chain_hash: str,
        created_at: datetime.datetime,
        nonce: str = "0" * 32,
        superseded_by: Ballot | None = None,
    ) -> Ballot:
        ballot_hash = Ballot.compute_hash(
            election_id=election.id,
            credential_public_id=credential_public_id,
            ranking=ranking,
            weight=weight,
            nonce=nonce,
        )
        chain_hash = compute_chain_hash(previous_chain_hash=previous_chain_hash, ballot_hash=ballot_hash)

        # Ballot rows are append-only (DB trigger). To make created_at deterministic,
        # freeze django.utils.timezone.now during insert (auto_now_add).
        with patch("django.utils.timezone.now", return_value=created_at):
            return Ballot.objects.create(
                election=election,
                credential_public_id=credential_public_id,
                ranking=ranking,
                weight=weight,
                ballot_hash=ballot_hash,
                previous_chain_hash=previous_chain_hash,
                chain_hash=chain_hash,
                superseded_by=superseded_by,
            )

    def test_verify_page_renders_and_rejects_invalid_receipt_format(self) -> None:
        url = reverse("ballot-verify")
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "data-ballot-verify-root")
        self.assertContains(resp, reverse("api-ballot-verify"))
        self.assertContains(resp, 'data-ballot-verify-audit-log-url-template="/elections/__election_id__/audit/"')

        resp2 = self._verify("not-a-hash")
        self.assertEqual(resp2.status_code, 200)
        payload = resp2.json()
        self.assertFalse(payload["is_valid_receipt"])

    def test_verify_page_not_found_does_not_leak_election_info(self) -> None:
        unknown = "a" * 64
        resp = self._verify(unknown)
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertFalse(payload["found"])
        self.assertIsNone(payload["election"])
        self.assertEqual(payload["election_status"], "")

    def test_verify_page_open_election_never_says_counted(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Open election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        c1 = seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="n")

        created_at = timezone.make_aware(datetime.datetime(2026, 1, 2, 12, 34, 56))
        ballot = self._create_ballot(
            election=election,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            previous_chain_hash=election_genesis_chain_hash(election.id),
            created_at=created_at,
        )

        resp = self._verify(ballot.ballot_hash)
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["found"])
        self.assertEqual(payload["election"]["name"], election.name)
        self.assertEqual(payload["election_status"], "open")
        self.assertEqual(payload["submitted_date"], "2026-01-02")
        self.assertNotIn("12:34", str(payload))
        self.assertNotIn("ranking", payload)

    def test_verify_page_closed_election_indicates_locked_and_upcoming_tally(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Closed election",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )
        c1 = seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="n")

        created_at = timezone.make_aware(datetime.datetime(2026, 1, 2, 12, 34, 56))
        ballot = self._create_ballot(
            election=election,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            previous_chain_hash=election_genesis_chain_hash(election.id),
            created_at=created_at,
        )

        resp = self._verify(ballot.ballot_hash)
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["election_status"], "closed")
        self.assertNotIn("public_ballots_url", payload)
        self.assertNotIn("detail_url", payload["election"])
        self.assertNotIn("audit_log_url", payload)
        self.assertFalse(payload["is_superseded"])

    def test_verify_page_tallied_election_links_to_public_exports(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Tallied election",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
            tally_result={"quota": "1", "elected": [], "eliminated": [], "forced_excluded": [], "rounds": []},
        )
        c1 = seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="n")

        created_at = timezone.make_aware(datetime.datetime(2026, 1, 2, 12, 34, 56))
        ballot = self._create_ballot(
            election=election,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            previous_chain_hash=election_genesis_chain_hash(election.id),
            created_at=created_at,
        )

        resp = self._verify(ballot.ballot_hash)
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["election_status"], "tallied")
        self.assertNotIn("detail_url", payload["election"])
        self.assertNotIn("audit_log_url", payload)
        self.assertFalse(payload["is_superseded"])

    def test_verify_page_superseded_ballot_does_not_reveal_replacement_receipt(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Superseded election",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
            tally_result={"quota": "1", "elected": [], "eliminated": [], "forced_excluded": [], "rounds": []},
        )
        c1 = seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="n")
        c2 = seed_row(Candidate,election=election, freeipa_username="bob", nominated_by="n")

        created_at1 = timezone.make_aware(datetime.datetime(2026, 1, 2, 12, 34, 56))
        created_at2 = timezone.make_aware(datetime.datetime(2026, 1, 2, 12, 40, 0))

        # Mirror the election submission logic:
        # - Only one ballot may be "final" (superseded_by IS NULL), and only that one counts
        # - superseded_by must point forward (higher ballot id)
        ballot1 = self._create_ballot(
            election=election,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            previous_chain_hash=election_genesis_chain_hash(election.id),
            created_at=created_at1,
        )

        ballot2 = self._create_ballot(
            election=election,
            credential_public_id="cred-1",
            ranking=[c2.id],
            weight=1,
            previous_chain_hash=ballot1.chain_hash,
            created_at=created_at2,
            superseded_by=ballot1,
        )
        ballot1.superseded_by = ballot2
        ballot1.save(update_fields=["superseded_by"])
        ballot2.superseded_by = None
        ballot2.save(update_fields=["superseded_by"])

        resp = self._verify(ballot1.ballot_hash)
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["is_superseded"])
        # Must not leak the replacement receipt.
        self.assertNotIn(ballot2.ballot_hash, str(payload))

    def test_open_election_does_not_reveal_that_a_ballot_was_replaced(self) -> None:
        """Whoever holds the first receipt must not learn during voting that the voter voted again."""
        now = timezone.now()
        election = Election.objects.create(
            name="Open election with a re-vote",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        candidate = seed_row(Candidate, election=election, freeipa_username="alice", nominated_by="n")
        created_at = timezone.make_aware(datetime.datetime(2026, 1, 2, 12, 34, 56))
        first = self._create_ballot(
            election=election,
            credential_public_id="cred-1",
            ranking=[candidate.id],
            weight=1,
            previous_chain_hash=election_genesis_chain_hash(election.id),
            created_at=created_at,
        )
        second = self._create_ballot(
            election=election,
            credential_public_id="cred-1",
            ranking=[candidate.id],
            weight=1,
            previous_chain_hash=first.chain_hash,
            created_at=created_at,
            nonce="1" * 32,
            superseded_by=first,
        )
        first.superseded_by = second
        first.save(update_fields=["superseded_by"])
        second.superseded_by = None
        second.save(update_fields=["superseded_by"])

        replaced_payload = self._verify(first.ballot_hash).json()
        final_payload = self._verify(second.ballot_hash).json()

        self.assertTrue(replaced_payload["found"])
        self.assertIsNone(replaced_payload["is_superseded"])
        self.assertEqual(replaced_payload["is_superseded"], final_payload["is_superseded"])

    def test_found_ballot_names_the_version_of_the_rules_that_count_its_election(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Counted with 1.0",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
            tally_result={"elected": [], "algorithm": {"name": "Meek STV", "version": "1.0"}},
        )
        candidate = seed_row(Candidate, election=election, freeipa_username="alice", nominated_by="n")
        ballot = self._create_ballot(
            election=election,
            credential_public_id="cred-1",
            ranking=[candidate.id],
            weight=1,
            previous_chain_hash=election_genesis_chain_hash(election.id),
            created_at=timezone.now(),
        )

        self.assertEqual(self._verify(ballot.ballot_hash).json()["election"]["algorithm_version"], "1.0")

    def test_ballot_verify_does_not_expose_credential_to_unauthenticated(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Open election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        c1 = seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="n")
        c2 = seed_row(Candidate,election=election, freeipa_username="bob", nominated_by="n")

        created_at = timezone.make_aware(datetime.datetime(2026, 1, 2, 12, 34, 56))
        ballot = self._create_ballot(
            election=election,
            credential_public_id="cred-1",
            ranking=[c1.id, c2.id],
            weight=1,
            previous_chain_hash=election_genesis_chain_hash(election.id),
            created_at=created_at,
        )

        resp = self._verify(ballot.ballot_hash)
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(
            payload["candidates"],
            [{"id": c1.id, "username": "alice"}, {"id": c2.id, "username": "bob"}],
        )
        self.assertNotIn("cred-1", str(payload))

    def test_ballot_verify_does_not_expose_credential_to_authenticated_non_owner(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Open election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        c1 = seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="n")
        seed_row(Candidate,election=election, freeipa_username="bob", nominated_by="n")

        created_at = timezone.make_aware(datetime.datetime(2026, 1, 2, 12, 34, 56))
        ballot = self._create_ballot(
            election=election,
            credential_public_id="cred-owner-1",
            ranking=[c1.id],
            weight=1,
            previous_chain_hash=election_genesis_chain_hash(election.id),
            created_at=created_at,
        )

        login_as_freeipa(self.client, "other-user")

        with patch_freeipa_users(FreeIPAUser("other-user", {"uid": ["other-user"]})):
            resp = self._verify(ballot.ballot_hash)
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("cred-owner-1", str(resp.json()))

    @override_settings(
        ELECTION_RATE_LIMIT_BALLOT_VERIFY_LIMIT=1,
        ELECTION_RATE_LIMIT_BALLOT_VERIFY_WINDOW_SECONDS=60,
    )
    def test_verify_page_rate_limits_repeated_queries(self) -> None:
        cache.clear()

        url = reverse("ballot-verify")
        unknown = "a" * 64

        resp1 = self._verify(unknown)
        self.assertEqual(resp1.status_code, 200)

        page_resp = self.client.get(url, data={"receipt": unknown})
        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(page_resp, "data-ballot-verify-root")

        resp2 = self._verify(unknown)
        self.assertEqual(resp2.status_code, 429)
        self.assertEqual(
            resp2.json(),
            {"ok": False, "error": "Too many verification requests. Please wait a moment and try again."},
        )

