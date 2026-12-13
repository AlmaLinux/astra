from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipRequest, MembershipType, MembershipTypeCategory
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_ADD_SEND_MAIL, ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import grant_permission, login_as_freeipa, patch_freeipa_users


class MembershipRequestCanonicalDetailUrlTests(TestCase):
    def setUp(self) -> None:
        super().setUp()

        MembershipTypeCategory.objects.update_or_create(
            pk="individual",
            defaults={"is_individual": True, "is_organization": False, "sort_order": 0},
        )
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

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        for perm in (ASTRA_ADD_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP, ASTRA_ADD_SEND_MAIL):
            grant_permission(committee_cn, perm, principal_type=FreeIPAPermissionGrant.PrincipalType.group)

    def test_reverse_membership_request_detail_is_canonical_path(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        self.assertEqual(
            reverse("membership-request-detail", args=[req.pk]),
            f"/membership/request/{req.pk}/",
        )

    def test_committee_can_open_canonical_detail_page(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(reviewer, alice):
            resp = self.client.get(f"/membership/request/{req.pk}/")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-membership-request-detail-root=""')
        self.assertContains(resp, reverse("api-membership-request-detail", args=[req.pk]))

    def test_legacy_detail_redirects_to_canonical_for_committee(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(reviewer):
            resp = self.client.get(f"/membership/requests/{req.pk}/", follow=False)

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], f"/membership/request/{req.pk}/")

    def test_legacy_detail_returns_404_for_unauthorized_viewer(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "bob")
        with patch_freeipa_users(bob):
            resp = self.client.get(f"/membership/requests/{req.pk}/", follow=False)

        self.assertEqual(resp.status_code, 404)
