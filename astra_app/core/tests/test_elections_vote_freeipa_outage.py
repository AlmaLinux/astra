import datetime
from unittest.mock import patch

import requests
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.freeipa.agreement import FreeIPAFASAgreement
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import _agreements_list_cache_key
from core.models import Election
from core.tests.utils_test_data import flood_default_cache_past_its_cap, login_as_freeipa
from core.views_elections._helpers import _load_candidate_users
from core.views_utils import has_signed_coc

_COC_CN = "Test Code of Conduct"
_AGREEMENT_ROW = {"cn": [_COC_CN], "ipaenabledflag": ["TRUE"], "memberuser_user": ["viewer"]}


def _freeipa_down() -> object:
    return patch(
        "core.freeipa.agreement.with_freeipa_service_client_retry",
        side_effect=requests.exceptions.Timeout("read timed out"),
    )


class AgreementListOutageTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.addCleanup(cache.clear)

    def test_all_raises_instead_of_pretending_there_are_no_agreements(self) -> None:
        with _freeipa_down(), self.assertRaises(requests.exceptions.Timeout):
            FreeIPAFASAgreement.all()

    def test_all_serves_the_last_known_list_when_the_cache_entry_is_gone_during_an_outage(self) -> None:
        with patch(
            "core.freeipa.agreement.with_freeipa_service_client_retry",
            return_value={"result": [_AGREEMENT_ROW]},
        ):
            self.assertEqual([a.cn for a in FreeIPAFASAgreement.all()], [_COC_CN])

        # Signing or editing an agreement deletes the list, and a busy cache culls it; the outage
        # then hits a cold cache.
        cache.delete(_agreements_list_cache_key())
        flood_default_cache_past_its_cap()
        with _freeipa_down():
            self.assertEqual([a.cn for a in FreeIPAFASAgreement.all()], [_COC_CN])

    def test_has_signed_coc_does_not_report_an_outage_as_unsigned(self) -> None:
        with (
            self.settings(COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN=_COC_CN),
            _freeipa_down(),
            self.assertRaises(requests.exceptions.Timeout),
        ):
            has_signed_coc("viewer")


class CandidateNamesOutageTests(TestCase):
    def test_candidates_fall_back_to_usernames_when_freeipa_is_down(self) -> None:
        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=requests.exceptions.Timeout("down")),
            patch("core.freeipa.user.FreeIPAUser.get_many", side_effect=requests.exceptions.Timeout("down")),
        ):
            users = _load_candidate_users({"alice"})

        self.assertEqual(users["alice"].username, "alice")


class VoteApiOutageTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.addCleanup(cache.clear)

    def test_vote_api_answers_503_not_must_sign_when_the_coc_cannot_be_checked(self) -> None:
        login_as_freeipa(self.client, "viewer")
        now = timezone.now()
        election = Election.objects.create(
            name="Outage election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})

        with (
            self.settings(COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN=_COC_CN),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            _freeipa_down(),
        ):
            response = self.client.get(
                reverse("api-election-vote", args=[election.id]),
                headers={"Accept": "application/json"},
            )

        self.assertEqual(response.status_code, 503)
        self.assertNotIn("must sign", response.json()["error"])
