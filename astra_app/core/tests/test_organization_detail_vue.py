import datetime
import json
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.membership import MembershipPanel, MembershipPanelEntry
from core.models import (
    Membership,
    MembershipRequest,
    MembershipType,
    MembershipTypeCategory,
    Organization,
)
from core.permissions import (
    ASTRA_ADD_SEND_MAIL,
    ASTRA_CHANGE_MEMBERSHIP,
    ASTRA_DELETE_MEMBERSHIP,
    ASTRA_VIEW_MEMBERSHIP,
)
from core.tests.utils_test_data import grant_permission, login_as_freeipa, patch_freeipa_users


class OrganizationDetailVueTests(TestCase):
    def _ensure_sponsor_type(self) -> MembershipType:
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship",
            defaults={
                "is_individual": False,
                "is_organization": True,
                "sort_order": 1,
            },
        )
        sponsor_type, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )
        return sponsor_type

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
    def test_organization_detail_page_renders_vue_shell_contract(self) -> None:
        organization = Organization.objects.create(name="Acme Org", representative="alice")
        for permission in (ASTRA_VIEW_MEMBERSHIP, ASTRA_CHANGE_MEMBERSHIP, ASTRA_DELETE_MEMBERSHIP, ASTRA_ADD_SEND_MAIL):
            grant_permission("alice", permission)
        login_as_freeipa(self.client, "alice")
        user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        with (
            patch_freeipa_users(user),
            patch("core.views_organizations.membership_panel") as build_panel,
        ):
            response = self.client.get(reverse("organization-detail", args=[organization.pk]))

        self.assertEqual(response.status_code, 200)
        build_panel.assert_not_called()
        self.assertContains(response, "data-organization-detail-root")
        self.assertContains(
            response,
            f'data-organization-detail-api-url="{reverse("api-organization-detail-page", args=[organization.pk])}"',
        )
        self.assertContains(response, 'data-organization-detail-send-mail-url-template="/email-tools/send-mail/?type=manual&amp;to=__email__"')
        self.assertContains(
            response,
            f'data-organization-detail-membership-committee-email="{settings.MEMBERSHIP_COMMITTEE_EMAIL}"',
        )
        self.assertContains(
            response,
            f'data-organization-detail-membership-notes-summary-url="{reverse("api-membership-notes-aggregate-summary")}?target_type=org&amp;target={organization.pk}"',
        )
        self.assertContains(
            response,
            f'data-organization-detail-membership-notes-detail-url="{reverse("api-membership-notes-aggregate")}?target_type=org&amp;target={organization.pk}"',
        )
        self.assertContains(
            response,
            f'data-organization-detail-membership-notes-add-url="{reverse("api-membership-notes-aggregate-add")}"',
        )
        self.assertContains(
            response,
            f'data-organization-detail-membership-request-url="{reverse("organization-membership-request", args=[organization.pk])}"',
        )
        self.assertContains(
            response,
            'data-organization-detail-membership-update-url-template="/api/v1/membership/__membership_id__/update"',
        )
        self.assertContains(
            response,
            'data-organization-detail-membership-terminate-url-template="/api/v1/membership/__membership_id__/terminate"',
        )
        self.assertContains(response, 'src="http://localhost:5173/src/entrypoints/organizationDetail.ts"')

    def test_the_delete_dialog_is_told_whether_a_membership_ends_with_the_organization(self) -> None:
        sponsor_type = self._ensure_sponsor_type()
        organization = Organization.objects.create(name="Acme Org", representative="alice")
        login_as_freeipa(self.client, "alice")
        user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        def told() -> str:
            with patch_freeipa_users(user):
                response = self.client.get(reverse("organization-detail", args=[organization.pk]))
            return response.content.decode().split('data-organization-delete-has-membership="')[1].split('"')[0]

        self.assertEqual(told(), "false")
        Membership.objects.create(
            target_organization=organization,
            membership_type=sponsor_type,
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        self.assertEqual(told(), "true")

    def test_representative_without_send_mail_permission_gets_no_send_mail_link(self) -> None:
        # Send Mail is permission-gated, so linking the contact emails to it would send this viewer to a 404.
        organization = Organization.objects.create(name="Acme Org", representative="alice")
        login_as_freeipa(self.client, "alice")
        user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        with patch_freeipa_users(user):
            response = self.client.get(reverse("organization-detail", args=[organization.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-organization-detail-send-mail-url-template=""')

    def test_organization_detail_page_api_returns_data_only_payload(self) -> None:
        sponsor_type = self._ensure_sponsor_type()
        organization = Organization.objects.create(name="Acme Org", representative="alice")
        login_as_freeipa(self.client, "alice")

        panel = MembershipPanel(
            entries=[
                MembershipPanelEntry(
                    membership=Membership(
                        pk=42,
                        target_organization=organization,
                        membership_type=sponsor_type,
                        created_at=datetime.datetime(2024, 1, 15, 12, tzinfo=datetime.UTC),
                        expires_at=datetime.datetime(2026, 4, 30, tzinfo=datetime.UTC),
                    ),
                    request_id=None,
                    is_expiring_soon=True,
                    has_pending_request_in_category=False,
                    can_request_tier_change=True,
                    tier_change_membership_type_code="ruby",
                )
            ],
            pending_requests=[
                MembershipRequest(
                    pk=17,
                    requested_organization=organization,
                    membership_type=sponsor_type,
                    status="on_hold",
                )
            ],
            can_request_any=True,
        )
        alice = FreeIPAUser("alice", {"uid": ["alice"], "givenname": ["Alice"], "sn": ["Example"]})

        with (
            patch("core.views_organizations.membership_panel", return_value=panel),
            patch("core.views_organizations.FreeIPAUser.get", return_value=alice),
            patch(
                "core.views_organizations.membership_review_permissions",
                return_value={
                    "membership_can_view": True,
                    "membership_can_change": True,
                    "membership_can_delete": True,
                    "membership_can_manage": True,
                },
            ),
        ):
            response = self.client.get(reverse("api-organization-detail-page", args=[organization.pk]), HTTP_ACCEPT="application/json")

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertTrue(payload["organization"]["is_representative"])
        membership = payload["organization"]["memberships"][0]
        pending_membership = payload["organization"]["pending_memberships"][0]
        self.assertEqual(membership["id"], 42)
        self.assertEqual(membership["membership_type"]["code"], sponsor_type.code)
        self.assertEqual(membership["created_at"], "2024-01-15T12:00:00+00:00")
        self.assertEqual(membership["expires_at"], "2026-04-30T00:00:00+00:00")
        self.assertTrue(membership["is_expiring_soon"])
        self.assertTrue(membership["can_renew"])
        self.assertNotIn("label", membership)
        self.assertNotIn("class_name", membership)
        self.assertNotIn("member_since_label", membership)
        self.assertNotIn("expires_label", membership)
        self.assertNotIn("expires_tone", membership)
        self.assertEqual(pending_membership["status"], "on_hold")
        self.assertNotIn("badge_label", pending_membership)
        self.assertNotIn("badge_class_name", pending_membership)
        self.assertNotIn("label", payload["organization"]["contact_groups"][0])

    def test_organization_detail_page_api_preserves_non_representative_on_hold_payload(self) -> None:
        sponsor_type = self._ensure_sponsor_type()
        organization = Organization.objects.create(name="Acme Org", representative="alice")
        MembershipRequest.objects.create(
            requested_username="",
            requested_organization=organization,
            membership_type=sponsor_type,
            status=MembershipRequest.Status.on_hold,
        )
        grant_permission("bob", ASTRA_VIEW_MEMBERSHIP)

        login_as_freeipa(self.client, "bob")

        with patch(
            "core.freeipa.user.FreeIPAUser.get",
            side_effect=lambda username: FreeIPAUser(
                username,
                {
                    "uid": [username],
                    "cn": ["Alice Example"] if username == "alice" else ["Bob Reviewer"],
                    "memberof_group": [],
                    "c": ["US"],
                },
            ),
        ):
            response = self.client.get(reverse("api-organization-detail-page", args=[organization.pk]), HTTP_ACCEPT="application/json")

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertFalse(payload["organization"]["is_representative"])
        request_id = payload["organization"]["pending_memberships"][0]["request_id"]
        self.assertEqual(payload["organization"]["pending_memberships"], [
            {
                "kind": "pending",
                "key": f"pending-{request_id}",
                "request_id": request_id,
                "status": "on_hold",
                "membership_type": {
                    "name": sponsor_type.name,
                    "code": sponsor_type.code,
                    "description": sponsor_type.description,
                    "annual_dues_usd": sponsor_type.annual_dues_usd,
                },
                "organization_name": "",
                "replaces_membership_type_code": None,
                "dues": (
                    {"default_usd": sponsor_type.annual_dues_usd, "current_usd": None}
                    if sponsor_type.annual_dues_usd > 0
                    else None
                ),
            }
        ])

