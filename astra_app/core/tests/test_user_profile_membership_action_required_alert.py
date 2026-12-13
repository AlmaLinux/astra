
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import MembershipRequest, MembershipType, Organization
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class UserProfileMembershipActionRequiredAlertTests(TestCase):
    def test_user_profile_detail_self_profile_shows_action_required_alert_for_on_hold_request(self) -> None:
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

        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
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

        login_as_freeipa(self.client, "alice")
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            resp = self.client.get(reverse("api-user-profile-detail", kwargs={"username": "alice"}))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["account_setup"]["required_is_rfi"])
        required_actions = {action["id"]: action for action in payload["account_setup"]["required_actions"]}
        action = required_actions["membership-action-required-alert"]
        self.assertEqual(action["request_id"], payload["membership"]["pending_entries"][0]["request_id"])
        self.assertEqual(payload["membership"]["pending_entries"][0]["status"], MembershipRequest.Status.on_hold)

    def test_user_profile_detail_self_profile_shows_action_required_alert_for_on_hold_org_request(self) -> None:
        MembershipType.objects.update_or_create(
            code="org",
            defaults={
                "name": "Organization",
                "group_cn": "almalinux-org",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Example Org", representative="alice")
        MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="org",
            status=MembershipRequest.Status.on_hold,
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

        login_as_freeipa(self.client, "alice")
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            resp = self.client.get(reverse("api-user-profile-detail", kwargs={"username": "alice"}))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["account_setup"]["required_is_rfi"])
        required_actions = {action["id"]: action for action in payload["account_setup"]["required_actions"]}
        action = required_actions["sponsorship-action-required-alert"]
        self.assertEqual(action["request_id"], payload["membership"]["pending_entries"][0]["request_id"])
        self.assertEqual(payload["membership"]["pending_entries"][0]["organization_name"], "Example Org")
        self.assertEqual(payload["membership"]["pending_entries"][0]["status"], MembershipRequest.Status.on_hold)

    def test_user_profile_detail_other_profile_hides_on_hold_pending_entries(self) -> None:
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

        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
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
                "sn": ["Viewer"],
            },
        )

        login_as_freeipa(self.client, "bob")
        with (
            patch_freeipa_users(alice, bob),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            resp = self.client.get(reverse("api-user-profile-detail", kwargs={"username": "alice"}))

        self.assertEqual(resp.status_code, 200)
        # Pending membership requests are only visible to the user themself or
        # membership reviewers.
        payload = resp.json()
        self.assertEqual(payload["account_setup"]["required_actions"], [])
        self.assertEqual(payload["membership"]["pending_entries"], [])
