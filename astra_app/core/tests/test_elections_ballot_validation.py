
import datetime
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.models import (
    Ballot,
    Candidate,
    Election,
    Membership,
    MembershipType,
    MembershipTypeCategory,
    VotingCredential,
)
from core.tests.utils_test_data import FAR_FUTURE, login_as_freeipa


class ElectionBallotValidationTests(TestCase):
    def test_vote_submit_rejects_duplicate_candidates(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Dup test",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.open,
        )
        c1 = Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="nominator")

        VotingCredential.objects.create(
            election=election,
            public_id="cred-1",
            freeipa_username="voter1",
            weight=1,
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="individual",
            defaults={
                "is_individual": True,
                "is_organization": False,
                "sort_order": 0,
            },
        )
        voter_type, _created = MembershipType.objects.update_or_create(
            code="voter",
            defaults={
                "name": "Voter",
                "votes": 1,
                "category_id": "individual",
                "enabled": True,
            },
        )
        Membership.objects.create(target_username="voter1", membership_type=voter_type, expires_at=FAR_FUTURE)

        login_as_freeipa(self.client, "voter1")
        with (
            patch("core.freeipa.user.FreeIPAUser.get") as mocked_get,
            patch("core.views_utils.has_signed_coc", return_value=True),
        ):
            mocked_get.return_value = FreeIPAUser(
                "voter1",
                {
                    "uid": ["voter1"],
                    "mail": [],
                    "memberof_group": [],
                    "memberofindirect_group": [],
                },
            )
            resp = self.client.post(
                reverse("api-election-vote-submit", args=[election.id]),
                data=json.dumps({"credential_public_id": "cred-1", "ranking": [c1.id, c1.id]}),
                content_type="application/json",
            )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Ballot.objects.filter(election=election).count(), 0)

    def test_vote_submit_rejects_candidates_not_in_election(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Invalid candidate test",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.open,
        )
        c1 = Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="nominator")

        other = Election.objects.create(
            name="Other election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.open,
        )
        other_candidate = Candidate.objects.create(
            election=other,
            freeipa_username="mallory",
            nominated_by="nominator",
        )

        VotingCredential.objects.create(
            election=election,
            public_id="cred-1",
            freeipa_username="voter1",
            weight=1,
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="individual",
            defaults={
                "is_individual": True,
                "is_organization": False,
                "sort_order": 0,
            },
        )
        voter_type, _created = MembershipType.objects.update_or_create(
            code="voter",
            defaults={
                "name": "Voter",
                "votes": 1,
                "category_id": "individual",
                "enabled": True,
            },
        )
        Membership.objects.create(target_username="voter1", membership_type=voter_type, expires_at=FAR_FUTURE)

        login_as_freeipa(self.client, "voter1")
        with (
            patch("core.freeipa.user.FreeIPAUser.get") as mocked_get,
            patch("core.views_utils.has_signed_coc", return_value=True),
        ):
            mocked_get.return_value = FreeIPAUser(
                "voter1",
                {
                    "uid": ["voter1"],
                    "mail": [],
                    "memberof_group": [],
                    "memberofindirect_group": [],
                },
            )
            resp = self.client.post(
                reverse("api-election-vote-submit", args=[election.id]),
                data=json.dumps({"credential_public_id": "cred-1", "ranking": [c1.id, other_candidate.id]}),
                content_type="application/json",
            )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Ballot.objects.filter(election=election).count(), 0)

    def test_vote_submit_rejects_unknown_username_in_no_js_fallback(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Username fallback test",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.open,
        )
        Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="nominator")

        VotingCredential.objects.create(
            election=election,
            public_id="cred-1",
            freeipa_username="voter1",
            weight=1,
        )

        login_as_freeipa(self.client, "voter1")
        with (
            patch("core.freeipa.user.FreeIPAUser.get") as mocked_get,
            patch("core.views_utils.has_signed_coc", return_value=True),
        ):
            mocked_get.return_value = FreeIPAUser(
                "voter1",
                {
                    "uid": ["voter1"],
                    "mail": [],
                    "memberof_group": [],
                    "memberofindirect_group": [],
                },
            )
            resp = self.client.post(
                reverse("api-election-vote-submit", args=[election.id]),
                {"credential_public_id": "cred-1", "ranking_usernames": "alice,notacandidate"},
            )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Ballot.objects.filter(election=election).count(), 0)

    def test_vote_submit_rejects_malformed_json_bodies_with_400(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Malformed body test",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.open,
        )
        VotingCredential.objects.create(election=election, public_id="cred-1", freeipa_username="voter1", weight=1)

        login_as_freeipa(self.client, "voter1")
        voter = FreeIPAUser("voter1", {"uid": ["voter1"], "mail": [], "memberof_group": []})
        bodies = [
            "[1, 2]",
            '"cred-1"',
            "{not json",
            json.dumps({"credential_public_id": "cred-1", "ranking": [None]}),
            json.dumps({"credential_public_id": "cred-1", "ranking": [{"id": 1}]}),
        ]
        for body in bodies:
            with (
                self.subTest(body=body),
                patch("core.freeipa.user.FreeIPAUser.get", return_value=voter),
                patch("core.views_utils.has_signed_coc", return_value=True),
            ):
                resp = self.client.post(
                    reverse("api-election-vote-submit", args=[election.id]),
                    data=body,
                    content_type="application/json",
                )

                self.assertEqual(resp.status_code, 400)
                self.assertFalse(resp.json()["ok"])
                self.assertTrue(resp.json()["error"])
        self.assertEqual(Ballot.objects.filter(election=election).count(), 0)

    def test_vote_submit_requires_signed_coc(self) -> None:

        now = timezone.now()
        election = Election.objects.create(
            name="CoC vote",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.open,
        )
        c1 = Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="nominator")

        VotingCredential.objects.create(
            election=election,
            public_id="cred-1",
            freeipa_username="voter1",
            weight=1,
        )

        coc = SimpleNamespace(signed=False)

        login_as_freeipa(self.client, "voter1")
        voter = FreeIPAUser(
            "voter1",
            {
                "uid": ["voter1"],
                "mail": [],
                "memberof_group": [],
                "memberofindirect_group": [],
            },
        )
        with patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=voter):
            with patch("core.views_utils.get_agreement_for_user", autospec=True, return_value=coc):
                resp = self.client.post(
                    reverse("api-election-vote-submit", args=[election.id]),
                    data=json.dumps({"credential_public_id": "cred-1", "ranking": [c1.id]}),
                    content_type="application/json",
                )

        self.assertEqual(resp.status_code, 403)
        self.assertEqual(Ballot.objects.filter(election=election).count(), 0)
