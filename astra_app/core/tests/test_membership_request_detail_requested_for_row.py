
from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipLog, MembershipRequest, MembershipType, MembershipTypeCategory
from core.permissions import ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import grant_permission, login_as_freeipa, patch_freeipa_users


class MembershipRequestDetailRequestedForRowTests(TestCase):
    def setUp(self) -> None:
        super().setUp()

        MembershipTypeCategory.objects.update_or_create(
            pk="individual",
            defaults={"is_individual": True, "is_organization": False, "sort_order": 0},
        )

        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_VIEW_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )

    def test_requested_for_row_hidden_when_same_as_requested_by(self) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        mt = MembershipType.objects.get(code="individual")

        req = MembershipRequest.objects.create(requested_username="alice", membership_type=mt)
        MembershipLog.objects.create(
            actor_username="alice",
            target_username="alice",
            target_organization=None,
            membership_type=mt,
            membership_request=req,
            action=MembershipLog.Action.requested,
        )

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
                "givenname": ["Alice"],
                "sn": ["User"],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(reviewer, alice):
            resp = self.client.get(reverse("api-membership-request-detail", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["request"]["requested_by"]["show"])
        self.assertEqual(payload["request"]["requested_by"]["full_name"], "Alice User")
        self.assertFalse(payload["request"]["requested_for"]["show"])

    def test_requested_for_row_shown_and_formatted_when_different(self) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        mt = MembershipType.objects.get(code="individual")

        req = MembershipRequest.objects.create(requested_username="bob", membership_type=mt)
        MembershipLog.objects.create(
            actor_username="alice",
            target_username="bob",
            target_organization=None,
            membership_type=mt,
            membership_request=req,
            action=MembershipLog.Action.requested,
        )

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
                "givenname": ["Alice"],
                "sn": ["User"],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
                "givenname": ["Bob"],
                "sn": ["User"],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(reviewer, alice, bob):
            resp = self.client.get(reverse("api-membership-request-detail", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["request"]["requested_by"]["show"])
        self.assertEqual(payload["request"]["requested_by"]["full_name"], "Alice User")
        self.assertTrue(payload["request"]["requested_for"]["show"])
        self.assertEqual(payload["request"]["requested_for"]["kind"], "user")
        self.assertEqual(payload["request"]["requested_for"]["full_name"], "Bob User")
        self.assertEqual(payload["request"]["requested_for"]["username"], "bob")
        self.assertNotIn("url", payload["request"]["requested_for"])
        self.assertNotIn("label", payload["request"]["requested_for"])
