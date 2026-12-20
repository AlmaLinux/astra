
import datetime
import json
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.elections_eligibility import (
    eligible_voters_from_memberships,
    vote_weight_breakdown_for_username,
)
from core.elections_services.ballots import issue_credentials_at_start_transition, submit_ballot
from core.elections_services.close_tally import close_election, tally_election
from core.freeipa.user import FreeIPAUser
from core.models import (
    Ballot,
    Candidate,
    Election,
    Membership,
    MembershipType,
    Organization,
    VotingCredential,
)
from core.tests.utils_test_data import (
    FAR_FUTURE,
    ensure_core_categories,
    login_as_freeipa,
    patch_freeipa_users,
    seed_row,
)


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
class ElectionVoteWeightsTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        self._coc_patcher = patch("core.views_utils.has_signed_coc", return_value=True)
        self._coc_patcher.start()
        self.addCleanup(self._coc_patcher.stop)
        self._coc_block_patcher = patch("core.views_elections.vote.block_action_without_coc", return_value=None)
        self._coc_block_patcher.start()
        self.addCleanup(self._coc_block_patcher.stop)

    def _make_weighted_voter(self, *, election: Election, username: str) -> int:
        now = timezone.now()

        mt_a = MembershipType.objects.create(
            code="voter_a",
            name="Voter A",
            votes=2,
            category_id="individual",
            enabled=True,
        )
        mt_b = MembershipType.objects.create(
            code="voter_b",
            name="Voter B",
            votes=3,
            # One membership per category: summing weights needs a second individual category.
            category_id="contributor",
            enabled=True,
        )
        mt_org = MembershipType.objects.create(
            code="org_sponsor",
            name="Org sponsor",
            votes=5,
            category_id="sponsorship",
            enabled=True,
        )

        created_at = election.start_datetime - datetime.timedelta(days=10)
        for membership_type in (mt_a, mt_b):
            Membership.objects.create(
                target_username=username,
                membership_type=membership_type,
                created_at=created_at,
                expires_at=now + datetime.timedelta(days=365),
            )

        org = Organization.objects.create(
            name="ACME",
            representative=username,
        )
        Membership.objects.create(
            target_organization=org,
            membership_type=mt_org,
            created_at=created_at,
            expires_at=now + datetime.timedelta(days=365),
        )

        return 2 + 3 + 5

    def test_eligible_voters_sum_multiple_memberships_and_org_sponsorship(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Weights election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        expected = self._make_weighted_voter(election=election, username="voter1")

        eligible = eligible_voters_from_memberships(election=election)
        eligible_by_username = {v.username: v.weight for v in eligible}
        self.assertEqual(eligible_by_username.get("voter1"), expected)

    def test_ballot_weight_and_meek_quota_use_combined_weight(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Tally weight election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        c1 = seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")
        c2 = seed_row(Candidate,election=election, freeipa_username="bob", nominated_by="nominator")

        expected = self._make_weighted_voter(election=election, username="voter1")

        issued = issue_credentials_at_start_transition(election=election)
        cred = next(c for c in issued if c.freeipa_username == "voter1")
        self.assertEqual(int(cred.weight), expected)

        receipt = submit_ballot(
            election=election,
            credential_public_id=str(cred.public_id),
            ranking=[c1.id, c2.id],
        )
        ballot = receipt.ballot
        self.assertEqual(int(ballot.weight), expected)

        election.status = Election.Status.closed
        election.save(update_fields=["status"])

        result = tally_election(election=election)
        # quota is a 9-decimal string: votes / (seats + 1) plus 10^-9, and the single ballot never exhausts.
        self.assertEqual(Decimal(result["quota"]), Decimal(expected) / 2 + Decimal("0.000000001"))

    def test_vote_submit_rejects_when_memberships_removed_after_issuance(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Credential snapshot election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        c1 = seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")
        c2 = seed_row(Candidate,election=election, freeipa_username="bob", nominated_by="nominator")

        expected = self._make_weighted_voter(election=election, username="voter1")

        issued = issue_credentials_at_start_transition(election=election)
        cred = next(c for c in issued if c.freeipa_username == "voter1")
        self.assertEqual(int(cred.weight), expected)

        # Vote submission must still verify that at least one voting membership
        # remains active at submission time.
        Membership.objects.filter(target_username="voter1").delete()
        Membership.objects.filter(target_organization__isnull=False).delete()
        Organization.objects.all().delete()

        login_as_freeipa(self.client, "voter1")
        voter1 = FreeIPAUser(
            "voter1",
            {
                "uid": ["voter1"],
                "givenname": ["Voter"],
                "sn": ["One"],
                "displayname": ["Voter One"],
                "memberof_group": [],
            },
        )
        with patch_freeipa_users(voter1):
            resp = self.client.post(
                reverse("api-election-vote-submit", args=[election.id]),
                data=json.dumps({"credential_public_id": str(cred.public_id), "ranking": [c1.id, c2.id]}),
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(
            resp.json().get("error"),
            "Your membership is no longer active. You are not eligible to vote.",
        )
        self.assertFalse(Ballot.objects.filter(election=election, credential_public_id=str(cred.public_id)).exists())

    def test_vote_submit_rejects_a_voter_whose_only_membership_is_in_the_wrong_category(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Wrong category election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        c1 = seed_row(Candidate, election=election, freeipa_username="alice", nominated_by="nominator")
        VotingCredential.objects.create(election=election, public_id="cred-v", freeipa_username="voter1", weight=1)
        # A sponsorship category is organization-only: it never votes through an individual's username.
        sponsorship = MembershipType.objects.create(
            code="sponsor_only", name="Sponsor", votes=1, category_id="sponsorship", enabled=True
        )
        Membership.objects.create(
            target_username="voter1",
            membership_type=sponsorship,
            created_at=election.start_datetime - datetime.timedelta(days=10),
            expires_at=now + datetime.timedelta(days=365),
        )

        login_as_freeipa(self.client, "voter1")
        voter1 = FreeIPAUser("voter1", {"uid": ["voter1"], "memberof_group": []})
        with patch_freeipa_users(voter1):
            resp = self.client.post(
                reverse("api-election-vote-submit", args=[election.id]),
                data=json.dumps({"credential_public_id": "cred-v", "ranking": [c1.id]}),
                content_type="application/json",
            )

        self.assertEqual(resp.status_code, 403)
        self.assertFalse(Ballot.objects.filter(election=election).exists())

    def test_vote_submit_returns_nonce_and_chain_hashes(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Vote receipt details election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        c1 = seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")
        c2 = seed_row(Candidate,election=election, freeipa_username="bob", nominated_by="nominator")

        self._make_weighted_voter(election=election, username="voter1")

        issued = issue_credentials_at_start_transition(election=election)
        cred = next(c for c in issued if c.freeipa_username == "voter1")

        login_as_freeipa(self.client, "voter1")
        voter1 = FreeIPAUser(
            "voter1",
            {
                "uid": ["voter1"],
                "givenname": ["Voter"],
                "sn": ["One"],
                "displayname": ["Voter One"],
                "memberof_group": [],
            },
        )

        with patch_freeipa_users(voter1):
            resp = self.client.post(
                reverse("api-election-vote-submit", args=[election.id]),
                data=json.dumps({"credential_public_id": str(cred.public_id), "ranking": [c1.id, c2.id]}),
                content_type="application/json",
            )

        self.assertEqual(resp.status_code, 200, resp.content.decode("utf-8"))
        payload = resp.json()
        self.assertTrue(payload.get("ok"))

        ballot_hash = str(payload.get("ballot_hash") or "")
        nonce = str(payload.get("nonce") or "")
        previous_chain_hash = str(payload.get("previous_chain_hash") or "")
        chain_hash = str(payload.get("chain_hash") or "")

        self.assertEqual(len(ballot_hash), 64)
        self.assertEqual(len(nonce), 32)
        self.assertEqual(len(previous_chain_hash), 64)
        self.assertEqual(len(chain_hash), 64)

    def test_tally_uses_ballot_weight_after_election_anonymized(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Anonymized credential election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        c1 = seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")
        c2 = seed_row(Candidate,election=election, freeipa_username="bob", nominated_by="nominator")

        expected = self._make_weighted_voter(election=election, username="voter1")
        issued = issue_credentials_at_start_transition(election=election)
        cred = next(c for c in issued if c.freeipa_username == "voter1")

        receipt = submit_ballot(
            election=election,
            credential_public_id=str(cred.public_id),
            ranking=[c1.id, c2.id],
        )
        ballot = receipt.ballot
        self.assertEqual(int(ballot.weight), expected)

        # Closing anonymizes credentials. Tally must not rely on username linkage.
        close_election(election=election)
        persisted_credential = VotingCredential.objects.get(
            election=election,
            public_id=str(cred.public_id),
        )
        self.assertIsNone(persisted_credential.freeipa_username)

        # Even if membership data is later removed, the tally should still use the
        # stored ballot weights.
        Membership.objects.all().delete()
        Organization.objects.all().delete()

        result = tally_election(election=election)
        self.assertEqual(Decimal(result["quota"]), Decimal(expected) / 2 + Decimal("0.000000001"))

    def test_vote_page_shows_user_vote_count_under_credential_field(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Vote page weights election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")

        expected = self._make_weighted_voter(election=election, username="voter1")

        issued = issue_credentials_at_start_transition(election=election)
        cred = next(c for c in issued if c.freeipa_username == "voter1")
        self.assertEqual(int(cred.weight), expected)

        login_as_freeipa(self.client, "voter1")

        voter1 = FreeIPAUser(
            "voter1",
            {
                "uid": ["voter1"],
                "givenname": ["Voter"],
                "sn": ["One"],
                "displayname": ["Voter One"],
                "memberof_group": [],
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "displayname": ["Alice User"],
                "memberof_group": [],
            },
        )

        with patch_freeipa_users(voter1, alice):
            resp = self.client.get(reverse("election-vote", args=[election.id]))
            api_resp = self.client.get(
                reverse("api-election-vote", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "data-election-vote-root")
        self.assertContains(resp, reverse("api-election-vote", args=[election.id]))
        self.assertEqual(api_resp.status_code, 200)
        self.assertEqual(api_resp.json()["election"]["voter_votes"], expected)

    def test_vote_weight_breakdown_returns_per_membership_lines(self) -> None:
        """vote_weight_breakdown_for_username returns one line per contributing membership."""
        now = timezone.now()
        election = Election.objects.create(
            name="Breakdown test",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        self._make_weighted_voter(election=election, username="voter1")

        breakdown = vote_weight_breakdown_for_username(election=election, username="voter1")

        # Should have 3 lines: two individual + one org
        self.assertEqual(len(breakdown), 3)
        total = sum(line.votes for line in breakdown)
        # total should match the weight from _make_weighted_voter (2 + 3 + 5 = 10)
        self.assertEqual(total, 10)

        # Individual lines should have no org_name
        individual_lines = [line for line in breakdown if not line.org_name]
        self.assertEqual(len(individual_lines), 2)

        # Org line should have an org_name
        org_lines = [line for line in breakdown if line.org_name]
        self.assertEqual(len(org_lines), 1)
        self.assertEqual(org_lines[0].votes, 5)
        self.assertEqual(org_lines[0].org_name, "ACME")

    def test_vote_weight_breakdown_ignores_org_memberships_without_org_category(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Breakdown org category test",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        misclassified_type = MembershipType.objects.create(
            code="individual-misclassified-org",
            name="Individual Misclassified",
            votes=5,
            category_id="individual",
            enabled=True,
        )

        org = Organization.objects.create(
            name="Acme",
            representative="alice",
        )
        membership = Membership.objects.create(
            target_organization=org,
            membership_type=misclassified_type,
            expires_at=FAR_FUTURE,
        )
        Membership.objects.filter(pk=membership.pk).update(
            created_at=election.start_datetime - datetime.timedelta(days=10)
        )

        breakdown = vote_weight_breakdown_for_username(election=election, username="alice")
        self.assertEqual(breakdown, [])

    @override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=14)
    def test_breakdown_uses_election_start_reference_for_membership_age(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Breakdown reference datetime election",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        too_new_type = MembershipType.objects.create(
            code="recent_weight",
            name="Recent weight",
            votes=2,
            category_id="individual",
            enabled=True,
        )
        old_enough_type = MembershipType.objects.create(
            code="old_weight",
            name="Old weight",
            votes=3,
            category_id="contributor",
            enabled=True,
        )

        # Age at vote time is not authoritative; age at election start is.
        for membership_type, created_days_ago in ((too_new_type, 20), (old_enough_type, 30)):
            Membership.objects.create(
                target_username="alice",
                membership_type=membership_type,
                created_at=now - datetime.timedelta(days=created_days_ago),
                expires_at=now + datetime.timedelta(days=365),
            )

        breakdown = vote_weight_breakdown_for_username(election=election, username="alice")

        self.assertEqual([line.membership_type_name for line in breakdown], ["Old weight"])
        self.assertEqual(sum(line.votes for line in breakdown), 3)

    def test_eligible_voter_weight_matches_breakdown_sum_for_real_memberships(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Real membership sum election",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        membership_type = MembershipType.objects.create(
            code="real_sum_weight",
            name="Real sum weight",
            votes=4,
            category_id="individual",
            enabled=True,
        )
        Membership.objects.create(
            target_username="alice",
            membership_type=membership_type,
            created_at=now - datetime.timedelta(days=30),
            expires_at=now + datetime.timedelta(days=365),
        )

        breakdown = vote_weight_breakdown_for_username(election=election, username="alice")
        eligible = eligible_voters_from_memberships(election=election)

        self.assertEqual([(v.username, v.weight) for v in eligible], [("alice", sum(line.votes for line in breakdown))])
        self.assertEqual(sum(line.votes for line in breakdown), 4)

    def test_vote_page_shows_breakdown_tooltip_icon(self) -> None:
        """Vote page renders the info icon with breakdown tooltip when voter has memberships."""
        now = timezone.now()
        election = Election.objects.create(
            name="Tooltip test election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        self._make_weighted_voter(election=election, username="voter1")
        issue_credentials_at_start_transition(election=election)

        login_as_freeipa(self.client, "voter1")
        voter1_ipa = FreeIPAUser("voter1", {"uid": ["voter1"], "memberof_group": []})
        with patch_freeipa_users(voter1_ipa):
            resp = self.client.get(reverse("election-vote", args=[election.id]))
            api_resp = self.client.get(
                reverse("api-election-vote", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "data-election-vote-root")
        self.assertContains(resp, reverse("api-election-vote", args=[election.id]))
        self.assertEqual(api_resp.status_code, 200)
        breakdown = api_resp.json()["vote_weight_breakdown"]
        self.assertTrue(any(line["org_name"] == "ACME" for line in breakdown))
