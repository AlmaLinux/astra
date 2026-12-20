
import datetime
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.models import Membership, MembershipType
from core.permissions import ASTRA_ADD_ELECTION
from core.tests.utils_test_data import (
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    patch_election_groups,
)


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=90)
class ElectionEditEligibleUsersSearchTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        self.enterContext(
            patch_election_groups(FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []}))
        )

    def test_create_mode_search_returns_usernames_even_if_freeipa_lookup_fails(self) -> None:
        now = timezone.now()

        mt = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        Membership.objects.create(
            target_username="alice",
            membership_type=mt,
            created_at=now - datetime.timedelta(days=200),
            expires_at=now + datetime.timedelta(days=365),
        )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        admin_user = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        def get_user(username: str):
            if username == "admin":
                return admin_user
            raise RuntimeError("FreeIPA is down")

        start_dt = (now + datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=get_user),
            patch("core.freeipa.user.FreeIPAUser.get_client", side_effect=RuntimeError("FreeIPA is down")),
        ):
            resp = self.client.get(
                reverse("api-election-eligible-users-search", args=[0]),
                data={"q": "ali", "start_datetime": start_dt},
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload, {"users": [{"username": "alice", "full_name": ""}]})

    def test_create_mode_search_defaults_start_datetime_to_now(self) -> None:
        now = timezone.now()

        mt = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        Membership.objects.create(
            target_username="alice",
            membership_type=mt,
            created_at=now - datetime.timedelta(days=200),
            expires_at=now + datetime.timedelta(days=365),
        )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        admin_user = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        def get_user(username: str):
            if username == "admin":
                return admin_user
            raise RuntimeError("FreeIPA is down")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=get_user),
            patch("core.freeipa.user.FreeIPAUser.get_client", side_effect=RuntimeError("FreeIPA is down")),
        ):
            resp = self.client.get(
                reverse("api-election-eligible-users-search", args=[0]),
                data={"q": "ali"},
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload, {"users": [{"username": "alice", "full_name": ""}]})

    def test_create_mode_search_with_blank_query_returns_first_results(self) -> None:
        now = timezone.now()

        mt = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        Membership.objects.create(
            target_username="alice",
            membership_type=mt,
            created_at=now - datetime.timedelta(days=200),
            expires_at=now + datetime.timedelta(days=365),
        )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        admin_user = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        def get_user(username: str):
            if username == "admin":
                return admin_user
            raise RuntimeError("FreeIPA is down")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=get_user),
            patch("core.freeipa.user.FreeIPAUser.get_client", side_effect=RuntimeError("FreeIPA is down")),
        ):
            resp = self.client.get(
                reverse("api-election-eligible-users-search", args=[0]),
                data={"q": ""},
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload, {"users": [{"username": "alice", "full_name": ""}]})
