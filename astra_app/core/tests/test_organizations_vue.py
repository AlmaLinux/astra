import json

from django.test import TestCase, override_settings
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import Membership, MembershipType, MembershipTypeCategory, Organization
from core.tests.utils_test_data import FAR_FUTURE, login_as_freeipa, patch_freeipa_users


class OrganizationsVueTests(TestCase):
    def _ensure_org_membership_types(self) -> tuple[MembershipType, MembershipType]:
        MembershipTypeCategory.objects.update_or_create(
            pk="mirror",
            defaults={
                "is_individual": False,
                "is_organization": True,
                "sort_order": 0,
            },
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship",
            defaults={
                "is_individual": False,
                "is_organization": True,
                "sort_order": 1,
            },
        )
        mirror_type, _ = MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )
        sponsor_type, _ = MembershipType.objects.update_or_create(
            code="sponsor",
            defaults={
                "name": "Sponsor",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )
        return mirror_type, sponsor_type

    @override_settings(
        DJANGO_VITE={
            "default": {
                "dev_mode": True,
                "dev_server_protocol": "http",
                "dev_server_host": "localhost",
                "dev_server_port": 5173,
                "static_url_prefix": "",
            }
        },
    )
    def test_organizations_page_renders_vue_shell_contract(self) -> None:
        login_as_freeipa(self.client, "alice")
        user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        with patch_freeipa_users(user):
            response = self.client.get(reverse("organizations"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-organizations-root")
        self.assertContains(response, 'data-organizations-api-url="/api/v1/organizations"')
        self.assertContains(response, 'data-organizations-create-url="/organizations/create/"')
        self.assertContains(response, 'src="http://localhost:5173/src/entrypoints/organizations.ts"')
        self.assertContains(response, "Loading organizations...")
        self.assertNotContains(response, "AlmaLinux Sponsor Members")
        self.assertNotContains(response, "Mirror Sponsor Members")
        self.assertNotContains(response, "Create organization")

    def test_organizations_api_returns_split_card_payload_for_regular_user(self) -> None:
        mirror_type, sponsor_type = self._ensure_org_membership_types()
        login_as_freeipa(self.client, "alice")

        sponsor_org = Organization.objects.create(name="Sponsor Org", representative="bob")
        mirror_org = Organization.objects.create(name="Mirror Org", representative="carol")
        Organization.objects.create(name="Alice Org", representative="alice")
        unclaimed_org = Organization.objects.create(name="Unclaimed Org", representative="")

        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=sponsor_org, membership_type=sponsor_type)
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=mirror_org, membership_type=mirror_type)
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=unclaimed_org, membership_type=mirror_type)

        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        with patch_freeipa_users(viewer):
            response = self.client.get(reverse("api-organizations"), HTTP_ACCEPT="application/json")

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["my_organization"]["name"], "Alice Org")
        self.assertNotIn("detail_url", payload["my_organization"])
        self.assertNotIn("my_organization_create_url", payload)
        self.assertEqual([item["name"] for item in payload["sponsor_card"]["items"]], ["Sponsor Org"])
        self.assertEqual([item["name"] for item in payload["mirror_card"]["items"]], ["Mirror Org"])
        self.assertNotIn("detail_url", payload["sponsor_card"]["items"][0])
        self.assertNotIn("detail_url", payload["mirror_card"]["items"][0])
        self.assertFalse(payload["sponsor_card"]["items"][0]["link_to_detail"])
        self.assertFalse(payload["mirror_card"]["items"][0]["link_to_detail"])
        self.assertFalse(payload["can_manage_memberships"])
        # Data only: the Vue picks titles, empty messages and badge classes.
        self.assertEqual(set(payload["sponsor_card"]), {"q", "items", "pagination"})
        self.assertEqual(payload["sponsor_card"]["items"][0]["memberships"], [{"code": "sponsor", "name": "Sponsor"}])
