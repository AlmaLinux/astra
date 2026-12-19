
import datetime
import importlib
from pathlib import Path
from tempfile import mkdtemp
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, quote_plus, urlparse

from django.conf import settings
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import IntegrityError, transaction
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from post_office.models import EmailTemplate

from core import views_membership
from core.freeipa.user import FreeIPAUser
from core.models import Membership, MembershipTypeCategory
from core.organization_claim import make_organization_claim_token
from core.permissions import (
    ASTRA_ADD_MEMBERSHIP,
    ASTRA_ADD_SEND_MAIL,
    ASTRA_CHANGE_MEMBERSHIP,
    ASTRA_DELETE_MEMBERSHIP,
    ASTRA_VIEW_MEMBERSHIP,
)
from core.templated_email import configured_email_template_names
from core.tests.utils_test_data import (
    FAR_FUTURE,
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    patch_freeipa_users,
)


class OrganizationUserViewsTests(TestCase):
    _test_media_root = Path(mkdtemp(prefix="alx_test_media_"))

    def setUp(self) -> None:
        self._country_code_patcher = patch(
            "core.views_membership.user.block_action_without_country_code",
            return_value=None,
        )
        self._country_code_patcher.start()
        self.addCleanup(self._country_code_patcher.stop)

        ensure_core_categories()
        for name in sorted(configured_email_template_names()):
            EmailTemplate.objects.update_or_create(
                name=name,
                language="",
                default_template=None,
                defaults={
                    "subject": f"[{name}] Subject",
                    "content": f"[{name}] Body",
                    "html_content": f"<p>[{name}] Body</p>",
                },
            )

        MembershipTypeCategory.objects.update_or_create(
            pk="community",
            defaults={
                "is_organization": True,
                "sort_order": 3,
            },
        )

    def test_representatives_search_excludes_existing_reps_except_current_org(self) -> None:
        from core.models import Organization

        org = Organization.objects.create(
            name="Org",
            representative="bob",
        )

        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)

        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "reviewer")

        bob_user = FreeIPAUser("bob", {"uid": ["bob"], "displayname": ["Bob Example"], "memberof_group": [], "c": ["US"]})
        bobby_user = FreeIPAUser("bobby", {"uid": ["bobby"], "displayname": ["Bobby Example"], "memberof_group": [], "c": ["US"]})
        helper_calls: list[dict[str, object]] = []

        def fake_search_freeipa_users(
            *,
            query: str,
            limit: int,
            exclude_usernames=None,
        ) -> list[FreeIPAUser]:
            helper_calls.append(
                {
                    "query": query,
                    "limit": limit,
                    "exclude_usernames": set(exclude_usernames or set()),
                }
            )
            excluded = set(exclude_usernames or set())
            ordered = [bob_user, bobby_user]
            return [user for user in ordered if user.username not in excluded]

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer),
            patch("core.views_organizations.search_freeipa_users", side_effect=fake_search_freeipa_users),
        ):
            url = reverse("api-organization-representatives-search")
            resp = self.client.get(url, {"q": "bo"})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["users"], [{"username": "bobby", "full_name": "Bobby Example"}])

            resp = self.client.get(url, {"q": "bo", "organization_id": str(org.pk)})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(
                resp.json()["users"],
                [
                    {"username": "bob", "full_name": "Bob Example"},
                    {"username": "bobby", "full_name": "Bobby Example"},
                ],
            )

        self.assertEqual(
            helper_calls,
            [
                {
                    "query": "bo",
                    "limit": 20,
                    "exclude_usernames": {"bob"},
                },
                {
                    "query": "bo",
                    "limit": 20,
                    "exclude_usernames": set(),
                },
            ],
        )

    def test_db_unique_constraint_prevents_duplicate_representatives(self) -> None:
        from core.models import Organization

        Organization.objects.create(
            name="Org 1",
            representative="bob",
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Organization.objects.create(
                    name="Org 2",
                    representative="bob",
                )

    def test_representative_can_view_org_pages_notes_hidden(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "description": "Silver Sponsor Member (Annual dues: $2,500 USD)",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-silver",
            },
        )

        org = Organization.objects.create(
            name="AlmaLinux",
            business_contact_name="Business Person",
            business_contact_email="contact@almalinux.org",
            pr_marketing_contact_name="PR Person",
            pr_marketing_contact_email="pr@almalinux.org",
            technical_contact_name="Tech Person",
            technical_contact_email="tech@almalinux.org",
            website_logo="https://example.com/logo-options",
            website="https://almalinux.org/",
            representative="bob",
        )

        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type_id="silver")

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            organizations_resp = self.client.get(reverse("organizations"))
            organizations_api_resp = self.client.get(reverse("api-organizations"), HTTP_ACCEPT="application/json")
            detail_resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            detail_api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(organizations_resp.status_code, 200)
        self.assertContains(organizations_resp, "data-organizations-root")
        self.assertEqual(organizations_api_resp.status_code, 200)
        self.assertEqual(organizations_api_resp.json()["my_organization"]["id"], org.pk)

        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "AlmaLinux")
        self.assertContains(detail_resp, reverse("organizations"))
        self.assertEqual(detail_api_resp.status_code, 200)
        membership = detail_api_resp.json()["organization"]["memberships"][0]
        self.assertEqual(membership["membership_type"]["code"], "silver")
        self.assertEqual(
            membership["membership_type"]["description"],
            "Silver Sponsor Member (Annual dues: $2,500 USD)",
        )

    @override_settings(TIME_ZONE="Europe/Berlin")
    def test_org_detail_sponsorship_expiry_displays_utc_consistently(self) -> None:
        from core.models import Membership, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "description": "Silver Sponsor Member (Annual dues: $2,500 USD)",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )
        membership_type = MembershipType.objects.get(code="silver")

        org = Organization.objects.create(
            name="AlmaLinux",
            representative="bob",
        )

        frozen_now = datetime.datetime(2026, 1, 5, 12, 0, 0, tzinfo=datetime.UTC)
        expires_at = datetime.datetime(2027, 1, 21, 23, 59, 59, tzinfo=datetime.UTC)
        Membership.objects.create(
            target_organization=org,
            membership_type=membership_type,
            expires_at=expires_at,
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            with patch("django.utils.timezone.now", autospec=True, return_value=frozen_now):
                resp = self.client.get(reverse("organization-detail", args=[org.pk]))
                api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'data-organization-detail-api-url="{reverse("api-organization-detail-page", args=[org.pk])}"')
        membership = api_resp.json()["organization"]["memberships"][0]
        self.assertEqual(membership["expires_at"], "2027-01-21T23:59:59+00:00")
        self.assertNotIn("expires_label", membership)

    def test_org_detail_sponsorship_card_bootstraps_request_template_and_request_ids_for_representative_and_committee(self) -> None:
        from core.models import MembershipRequest, MembershipType, Organization
        from core.permissions import ASTRA_VIEW_MEMBERSHIP

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member (Annual dues: $20,000 USD)",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )
        membership_type = MembershipType.objects.get(code="gold")

        org = Organization.objects.create(name="Acme", representative="bob")
        Membership.objects.create(
            target_organization=org,
            membership_type=membership_type,
            expires_at=FAR_FUTURE,
        )
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type=membership_type,
            status=MembershipRequest.Status.approved,
            responses=[{"Additional Information": "Org answers"}],
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp_rep = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_rep = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))
        self.assertEqual(resp_rep.status_code, 200)
        self.assertEqual(api_rep.status_code, 200)
        self.assertEqual(api_rep.json()["organization"]["memberships"][0]["request_id"], req.pk)

        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [], "c": ["US"]},
        )

        login_as_freeipa(self.client, "reviewer")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp_committee = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_committee = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))
        self.assertEqual(resp_committee.status_code, 200)
        self.assertEqual(api_committee.status_code, 200)
        self.assertEqual(api_committee.json()["organization"]["memberships"][0]["request_id"], req.pk)

    def test_membership_viewer_can_view_org_but_cannot_see_edit_button(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="AlmaLinux",
            business_contact_name="Business Person",
            business_contact_email="contact@almalinux.org",
            pr_marketing_contact_name="PR Person",
            pr_marketing_contact_email="pr@almalinux.org",
            technical_contact_name="Tech Person",
            technical_contact_email="tech@almalinux.org",
            website_logo="https://example.com/logo-options",
            website="https://almalinux.org/",
            representative="bob",
        )

        # Viewer can see org pages but should not see the Edit button.
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)

        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            self.assertEqual(resp.status_code, 200)
            self.assertNotContains(resp, reverse("organization-edit", args=[org.pk]))

            resp = self.client.get(reverse("organization-edit", args=[org.pk]))
            self.assertEqual(resp.status_code, 404)

    def test_org_detail_shows_representative_card(self) -> None:
        from core.models import Organization

        org = Organization.objects.create(
            name="AlmaLinux",
            business_contact_name="Business Person",
            business_contact_email="contact@almalinux.org",
            representative="bob",
        )

        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)

        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]})
        bob = FreeIPAUser("bob", {"uid": ["bob"], "cn": ["Bob Example"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, bob):
            page_response = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_response = self.client.get(
                reverse("api-organization-detail-page", args=[org.pk]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(page_response.status_code, 200)
        self.assertContains(page_response, "data-organization-detail-root")
        self.assertContains(page_response, reverse("api-organization-detail-page", args=[org.pk]))
        self.assertNotContains(page_response, "Representative")

        self.assertEqual(api_response.status_code, 200)
        self.assertEqual(
            api_response.json()["organization"]["representative"],
            {
                "username": "bob",
                "full_name": "Bob Example",
            },
        )

    def test_unclaimed_organization_shows_ribbon_in_grid_and_detail(self) -> None:
        from core.models import Organization

        organization = Organization.objects.create(
            name="Unclaimed Org",
            business_contact_email="contact@example.com",
        )

        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)

        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            organizations_response = self.client.get(reverse("organizations"))
            organizations_api_response = self.client.get(reverse("api-organizations"), HTTP_ACCEPT="application/json")
            self.assertEqual(organizations_response.status_code, 200)
            self.assertContains(organizations_response, "data-organizations-root")
            self.assertContains(organizations_response, 'data-organizations-api-url="/api/v1/organizations"')
            self.assertNotContains(organizations_response, "Unclaimed Org")

            self.assertEqual(organizations_api_response.status_code, 200)
            self.assertIsNone(organizations_api_response.json()["my_organization"])

            detail_response = self.client.get(reverse("organization-detail", args=[organization.pk]))
            detail_api_response = self.client.get(reverse("api-organization-detail-page", args=[organization.pk]))
            self.assertEqual(detail_response.status_code, 200)
            self.assertContains(
                detail_response,
                f'data-organization-detail-api-url="{reverse("api-organization-detail-page", args=[organization.pk])}"',
            )
            self.assertEqual(detail_api_response.status_code, 200)
            self.assertEqual(detail_api_response.json()["organization"]["status"], Organization.Status.unclaimed)

    def test_unclaimed_org_detail_shows_send_claim_invitation_button_for_send_mail_permission(self) -> None:
        from core.models import Organization

        organization = Organization.objects.create(
            name="Unclaimed Org",
            business_contact_email="contact@example.com",
        )

        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_ADD_SEND_MAIL)

        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            response = self.client.get(reverse("organization-detail", args=[organization.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Compose claim invitation email")
        send_claim_invitation_url = response.context["send_claim_invitation_url"]
        parsed_url = urlparse(send_claim_invitation_url)
        self.assertEqual(parsed_url.path, reverse("send-mail"))

        query = parse_qs(parsed_url.query)
        self.assertEqual(query.get("type"), ["manual"])
        self.assertEqual(query.get("to"), ["contact@example.com"])
        self.assertEqual(
            query.get("template"),
            [settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME],
        )
        self.assertEqual(query.get("reply_to"), [settings.MEMBERSHIP_COMMITTEE_EMAIL])
        self.assertEqual(query.get("invitation_action"), ["org_claim"])
        self.assertEqual(query.get("invitation_org_id"), [str(organization.pk)])
        self.assertEqual(query.get("organization_name"), ["Unclaimed Org"])
        self.assertEqual(len(query.get("claim_url", [])), 1)
        self.assertIn("/organizations/claim/", query["claim_url"][0])

        self.assertContains(
            response,
            f'href="{reverse("send-mail")}?',
        )

    def test_organization_claim_marks_linked_invitation_accepted(self) -> None:
        from core.models import AccountInvitation, Organization

        organization = Organization.objects.create(
            name="Claim Accept Org",
            business_contact_email="contact@example.com",
        )
        invitation = AccountInvitation.objects.create(
            email="contact@example.com",
            invited_by_username="reviewer",
            organization=organization,
            email_template_name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
        )
        token = make_organization_claim_token(organization)

        claimant = FreeIPAUser("claimant", {"uid": ["claimant"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "ClaImAnt")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=claimant),
            patch("core.views_organizations.block_action_without_coc", return_value=None),
            patch("core.views_organizations.block_action_without_country_code", return_value=None),
        ):
            response = self.client.post(reverse("api-organization-claim", args=[token]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "organization_id": organization.pk})
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        self.assertEqual(invitation.accepted_username, "claimant")

    def test_organization_claim_emits_org_signal_and_invitation_signal_for_each_accepted_row(self) -> None:
        from core.models import AccountInvitation, Organization

        organization = Organization.objects.create(
            name="Claim Signal Org",
            business_contact_email="contact@example.com",
        )
        first_invitation = AccountInvitation.objects.create(
            email="contact@example.com",
            invited_by_username="reviewer",
            organization=organization,
            email_template_name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
        )
        second_invitation = AccountInvitation.objects.create(
            email="alt-contact@example.com",
            invited_by_username="reviewer",
            organization=organization,
            email_template_name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
        )
        token = make_organization_claim_token(organization)

        claimant = FreeIPAUser("claimant", {"uid": ["claimant"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "ClaImAnt")
        signal_module = importlib.import_module("core.signals")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=claimant),
            patch("core.views_organizations.block_action_without_coc", return_value=None),
            patch("core.views_organizations.block_action_without_country_code", return_value=None),
            patch.object(signal_module.organization_claimed, "send", autospec=True) as org_send_mock,
            patch.object(signal_module.account_invitation_accepted, "send", autospec=True) as invitation_send_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self.client.post(reverse("api-organization-claim", args=[token]))

        self.assertEqual(response.status_code, 200)
        org_send_mock.assert_called_once()
        invitation_send_mock.assert_called()
        self.assertEqual(invitation_send_mock.call_count, 2)
        accepted_ids = {call.kwargs["account_invitation"].pk for call in invitation_send_mock.call_args_list}
        self.assertEqual(accepted_ids, {first_invitation.pk, second_invitation.pk})
        for call in invitation_send_mock.call_args_list:
            self.assertEqual(call.kwargs.get("sender"), AccountInvitation)
            self.assertEqual(call.kwargs.get("actor"), "claimant")

    def test_active_org_detail_hides_send_claim_invitation_link(self) -> None:
        from core.models import Organization

        organization = Organization.objects.create(
            name="Active Org",
            representative="bob",
            business_contact_email="contact@example.com",
        )

        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_ADD_SEND_MAIL)

        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            response = self.client.get(reverse("organization-detail", args=[organization.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Compose claim invitation email")
        self.assertNotContains(response, f"template={settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME}")

    def test_org_detail_header_shows_separate_actions_and_level_badge(self) -> None:
        from core.models import MembershipType, Organization

        # Keep deterministic with --keepdb: only one requestable org type.
        MembershipType.objects.update(enabled=False)

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member (Annual dues: $20,000 USD)",
                "category_id": "sponsorship",
                "sort_order": 2,
                "group_cn": "almalinux-gold",
                "enabled": True,
            },
        )

        gold = MembershipType.objects.get(code="gold")

        org = Organization.objects.create(
            name="AlmaLinux",
            website="https://almalinux.org/",
            representative="bob",
        )

        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type=gold)

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Edit details")
        self.assertContains(resp, reverse("organization-edit", args=[org.pk]))
        self.assertNotContains(resp, "Request membership")
        self.assertContains(resp, f'data-organization-detail-api-url="{reverse("api-organization-detail-page", args=[org.pk])}"')
        self.assertContains(
            resp,
            f'data-organization-detail-membership-request-url="{reverse("organization-membership-request", args=[org.pk])}"',
        )

        self.assertEqual(api_resp.status_code, 200)
        membership = api_resp.json()["organization"]["memberships"][0]
        self.assertEqual(membership["membership_type"]["code"], "gold")
        self.assertFalse(membership["can_request_tier_change"])
        self.assertEqual(api_resp.json()["organization"]["pending_memberships"], [])

    def test_org_detail_shows_dual_category_memberships(self) -> None:
        """An org with both sponsorship-category and mirror-category memberships
        displays both badges and both sponsorship entries on the detail page."""
        from core.models import MembershipType, Organization

        gold = MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member (Annual dues: $20,000 USD)",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )[0]

        mirror = MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror Member",
                "description": "Mirror member",
                "category_id": "mirror",
                "sort_order": 10,
                "enabled": True,
            },
        )[0]

        org = Organization.objects.create(
            name="DualCatOrg",
            website="https://example.com/",
            representative="bob",
        )

        # Create two memberships in different categories
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type=gold)
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type=mirror)

        # Verify both rows exist simultaneously (DB-level enforcement)
        self.assertEqual(
            Membership.objects.filter(target_organization=org).count(),
            2,
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'data-organization-detail-api-url="{reverse("api-organization-detail-page", args=[org.pk])}"')

        self.assertEqual(api_resp.status_code, 200)
        memberships = api_resp.json()["organization"]["memberships"]
        self.assertEqual(
            [membership["membership_type"]["code"] for membership in memberships],
            ["gold", "mirror"],
        )

        # A same-category duplicate is rejected by membership invariant checks.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Membership.objects.create(
                    target_organization=org,
                    membership_type=MembershipType.objects.update_or_create(
                        code="platinum",
                        defaults={
                            "name": "Platinum Sponsor Member",
                            "category_id": "sponsorship",
                            "sort_order": 3,
                            "enabled": True,
                        },
                    )[0],
                    expires_at=FAR_FUTURE,
                )

    def test_org_detail_shows_change_tier_button_for_multi_type_category(self) -> None:
        from core.models import MembershipType, Organization

        # Keep deterministic with --keepdb: only same-category sponsorship tiers.
        MembershipType.objects.update(enabled=False)

        MembershipType.objects.update_or_create(
            code="platinum",
            defaults={
                "name": "Platinum Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 10,
                "enabled": True,
                "group_cn": "almalinux-platinum",
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 20,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 30,
                "enabled": True,
                "group_cn": "almalinux-silver",
            },
        )
        MembershipType.objects.update_or_create(
            code="ruby",
            defaults={
                "name": "Ruby Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 40,
                "enabled": True,
                "group_cn": "almalinux-ruby",
            },
        )

        org = Organization.objects.create(name="Tiered Org", representative="bob")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type_id="silver")

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        tier_change_url = reverse("organization-membership-request", args=[org.pk]) + "?membership_type=gold"
        self.assertContains(
            resp,
            f'data-organization-detail-membership-request-url="{reverse("organization-membership-request", args=[org.pk])}"',
        )
        membership = api_resp.json()["organization"]["memberships"][0]
        self.assertTrue(membership["can_request_tier_change"])
        self.assertEqual(membership["tier_change_membership_type_code"], "gold")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            tier_change_resp = self.client.get(tier_change_url)
            tier_change_api_resp = self.client.get(
                reverse("api-organization-membership-request-form-detail", args=[org.pk]) + "?membership_type=gold"
            )

        self.assertEqual(tier_change_resp.status_code, 200)
        self.assertEqual(tier_change_api_resp.json()["form"]["fields"][0]["value"], "gold")
        self.assertNotContains(resp, "Request membership")

    def test_org_detail_change_tier_uses_previous_tier_when_current_is_highest(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update(enabled=False)

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-silver",
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )

        org = Organization.objects.create(name="Top Tier Org", representative="bob")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type_id="gold")

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        membership = api_resp.json()["organization"]["memberships"][0]
        self.assertTrue(membership["can_request_tier_change"])
        self.assertEqual(membership["tier_change_membership_type_code"], "silver")

    def test_org_detail_change_tier_prefers_higher_ranked_tier_for_gold(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update(enabled=False)

        MembershipType.objects.update_or_create(
            code="platinum",
            defaults={
                "name": "Platinum Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 10,
                "enabled": True,
                "group_cn": "almalinux-platinum",
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 20,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 30,
                "enabled": True,
                "group_cn": "almalinux-silver",
            },
        )

        org = Organization.objects.create(name="Gold Tier Org", representative="bob")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type_id="gold")

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        membership = api_resp.json()["organization"]["memberships"][0]
        self.assertTrue(membership["can_request_tier_change"])
        self.assertEqual(membership["tier_change_membership_type_code"], "platinum")

    def test_org_detail_change_tier_for_ruby_suggests_silver(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update(enabled=False)

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 20,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 30,
                "enabled": True,
                "group_cn": "almalinux-silver",
            },
        )
        MembershipType.objects.update_or_create(
            code="ruby",
            defaults={
                "name": "Ruby Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 40,
                "enabled": True,
                "group_cn": "almalinux-ruby",
            },
        )

        org = Organization.objects.create(name="Ruby Tier Org", representative="bob")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type_id="ruby")

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        membership = api_resp.json()["organization"]["memberships"][0]
        self.assertTrue(membership["can_request_tier_change"])
        self.assertEqual(membership["tier_change_membership_type_code"], "silver")

    def test_org_detail_hides_request_membership_button_when_no_more_categories_available(self) -> None:
        from core.models import MembershipType, Organization

        # Keep deterministic with --keepdb: only these requestable org types.
        MembershipType.objects.update(enabled=False)

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "description": "Silver",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-silver",
            },
        )
        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror Member",
                "description": "Mirror",
                "category_id": "mirror",
                "sort_order": 2,
                "enabled": True,
                "group_cn": "almalinux-mirror",
            },
        )

        org = Organization.objects.create(name="Complete Org", representative="bob")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type_id="silver")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type_id="mirror")

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "Request membership")
        memberships = api_resp.json()["organization"]["memberships"]
        self.assertEqual({membership["membership_type"]["code"] for membership in memberships}, {"silver", "mirror"})
        self.assertTrue(all(not membership["can_request_tier_change"] for membership in memberships))

    def test_org_detail_shows_request_membership_button_for_committee_user(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update(enabled=False)
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )

        grant_permission("reviewer", ASTRA_ADD_MEMBERSHIP)

        org = Organization.objects.create(name="Committee Request Org", representative="bob")

        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            request_resp = self.client.get(reverse("organization-membership-request", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            f'data-organization-detail-membership-request-url="{reverse("organization-membership-request", args=[org.pk])}"',
        )
        self.assertEqual(request_resp.status_code, 200)
        self.assertContains(request_resp, 'data-membership-request-form-root=""')

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
        },
        MEDIA_ROOT=_test_media_root,
    )
    def test_membership_type_change_creates_request_until_approved(self) -> None:
        from core.models import MembershipLog, MembershipRequest, MembershipType, Note, Organization

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "description": "Silver Sponsor Member (Annual dues: $2,500 USD)",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member (Annual dues: $20,000 USD)",
                "category_id": "sponsorship",
                "sort_order": 2,
                "group_cn": "almalinux-gold",
                "enabled": True,
            },
        )
        gold = MembershipType.objects.get(code="gold")
        if gold.group_cn != "almalinux-gold":
            gold.group_cn = "almalinux-gold"
            gold.save(update_fields=["group_cn"])

        org = Organization.objects.create(
            name="AlmaLinux",
            business_contact_name="Business Person",
            business_contact_email="contact@almalinux.org",
            pr_marketing_contact_name="PR Person",
            pr_marketing_contact_email="pr@almalinux.org",
            technical_contact_name="Tech Person",
            technical_contact_email="tech@almalinux.org",
            website_logo="https://example.com/logo-options",
            website="https://almalinux.org/",
            representative="bob",
        )

        # Current sponsorship stored in Membership table
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type_id="silver")

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})

        factory = RequestFactory()
        request = factory.post(
            reverse("api-organization-membership-request-submit", args=[org.pk]),
            data={
                "membership_type": "gold",
                "q_sponsorship_details": "Please consider our updated membership level.",
            },
        )
        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()
        request.session["_freeipa_username"] = "bob"
        request.session.save()
        setattr(request, "_messages", FallbackStorage(request))
        request.user = SimpleNamespace(
            is_authenticated=True,
            get_username=lambda: "bob",
            has_perm=lambda _perm: False,
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            resp = views_membership.membership_request_submit_api(request, organization_id=org.pk)

        self.assertEqual(resp.status_code, 200)

        # The upgrade request is pending — the current-state Membership row is not changed yet
        self.assertEqual(
            Membership.objects.filter(target_organization=org).first().membership_type_id,
            "silver",
        )

        req = MembershipRequest.objects.get(status=MembershipRequest.Status.pending)
        self.assertEqual(req.membership_type_id, "gold")
        self.assertEqual(req.requested_organization_id, org.pk)
        self.assertEqual(
            req.responses,
            [{"Sponsorship details": "Please consider our updated membership level."}],
        )

        self.assertTrue(
            Note.objects.filter(
                membership_request=req,
                username="bob",
                action={"type": "request_created"},
            ).exists()
        )

        req_log = MembershipLog.objects.get(action=MembershipLog.Action.requested, target_organization=org)
        self.assertEqual(req_log.membership_type_id, "gold")
        self.assertEqual(req_log.membership_request_id, req.pk)

        login_as_freeipa(self.client, "bob")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))
        self.assertEqual(resp.status_code, 200)
        pending_membership = api_resp.json()["organization"]["pending_memberships"][0]
        self.assertEqual(pending_membership["request_id"], req.pk)
        self.assertEqual(pending_membership["status"], MembershipRequest.Status.pending)
        self.assertEqual(pending_membership["membership_type"]["code"], "gold")
        self.assertEqual(
            pending_membership["membership_type"]["description"],
            "Gold Sponsor Member (Annual dues: $20,000 USD)",
        )

    def test_org_membership_request_prefills_current_membership_type(self) -> None:
        """When a representative visits the org request page, the current type should be pre-selected."""
        from core.models import MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="Prefill Org",
            website_logo="https://example.com/logo",
            website="https://example.com/",
            representative="bob",
        )

        # Prefill is based on Membership row, not org field
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type_id="gold")

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            resp = self.client.get(reverse("organization-membership-request", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-membership-request-form-detail", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-membership-request-form-root=""')
        self.assertContains(
            resp,
            f'data-membership-request-form-api-url="{reverse("api-organization-membership-request-form-detail", args=[org.pk])}"',
        )
        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()
        self.assertEqual(payload["form"]["fields"][0]["value"], "gold")
        option_values = [
            option["value"]
            for group in payload["form"]["fields"][0]["option_groups"]
            for option in group["options"]
        ]
        self.assertNotIn("gold", option_values)
        self.assertIn("silver", option_values)

    def test_org_membership_request_requires_representative(self) -> None:
        from core.models import MembershipType, Organization
        from core.permissions import ASTRA_ADD_MEMBERSHIP

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Access Org", representative="bob")

        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "alice")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
            resp = self.client.get(reverse("organization-membership-request", args=[org.pk]))
        self.assertEqual(resp.status_code, 404)

        grant_permission("reviewer", ASTRA_ADD_MEMBERSHIP)
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "reviewer")
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            resp = self.client.get(reverse("organization-membership-request", args=[org.pk]))
        self.assertEqual(resp.status_code, 200)

    def test_org_membership_request_country_check_uses_committee_requester_profile(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Committee Country Check Org", representative="bob")

        grant_permission("reviewer", ASTRA_ADD_MEMBERSHIP)

        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]})
        representative = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["DE"]})

        login_as_freeipa(self.client, "reviewer")

        with (
            patch_freeipa_users(reviewer, representative),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None) as country_mock,
        ):
            resp = self.client.get(reverse("organization-membership-request", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(country_mock.call_count, 1)
        self.assertIs(country_mock.call_args.kwargs["user_data"], reviewer._user_data)

    def test_org_membership_request_country_check_uses_representative_profile(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Representative Country Check Org", representative="bob")

        representative = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["DE"]})
        login_as_freeipa(self.client, "bob")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=representative),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None) as country_mock,
        ):
            resp = self.client.get(reverse("organization-membership-request", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(country_mock.call_count, 1)
        self.assertIs(country_mock.call_args.kwargs["user_data"], representative._user_data)

    def test_user_membership_request_country_check_uses_requester_profile(self) -> None:
        from core.models import MembershipType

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

        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "alice")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None) as country_mock,
        ):
            resp = self.client.get(reverse("membership-request"))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(country_mock.call_count, 1)
        self.assertIs(country_mock.call_args.kwargs["user_data"], alice._user_data)

    def _ensure_sponsorship_tiers(self, *, include_platinum: bool = True) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )
        if include_platinum:
            MembershipType.objects.update_or_create(
                code="platinum",
                defaults={
                    "name": "Platinum Sponsor Member",
                    "description": "Platinum Sponsor Member",
                    "category_id": "sponsorship",
                    "sort_order": 1,
                    "enabled": True,
                    "group_cn": "almalinux-platinum",
                },
            )
        else:
            # Migrations seed further sponsorship tiers; disable them so gold is
            # genuinely the only requestable option in its category.
            MembershipType.objects.filter(category_id="sponsorship").exclude(code="gold").update(enabled=False)

    def _seed_expiring_gold_org(self, *, representative: str, expiring_soon: bool = True):
        from core.models import Membership, Organization

        org = Organization.objects.create(name="Acme", representative=representative)
        offset = (
            settings.MEMBERSHIP_EXPIRING_SOON_DAYS - 1
            if expiring_soon
            else settings.MEMBERSHIP_EXPIRING_SOON_DAYS + 30
        )
        Membership.objects.create(
            target_organization=org,
            membership_type_id="gold",
            expires_at=timezone.now() + datetime.timedelta(days=offset),
        )
        return org

    def _org_detail_membership_payload(self, *, org, username: str) -> dict:
        actor = FreeIPAUser(username, {"uid": [username], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, username)

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=actor):
            api_resp = self.client.get(
                reverse("api-organization-detail-page", args=[org.pk]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(api_resp.status_code, 200)
        return api_resp.json()["organization"]["memberships"][0]

    def test_org_detail_renewal_cta_uses_canonical_membership_request_link(self) -> None:
        self._ensure_sponsorship_tiers()
        org = self._seed_expiring_gold_org(representative="bob")

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]), HTTP_ACCEPT="application/json")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            f'data-organization-detail-membership-request-url="{reverse("organization-membership-request", args=[org.pk])}"',
        )
        payload = api_resp.json()
        membership = payload["organization"]["memberships"][0]
        self.assertEqual(membership["membership_type"]["code"], "gold")
        # The representative must be able to renew the tier they already hold...
        self.assertTrue(membership["can_renew"])
        # ...which is a distinct affordance from the tier-change CTA, whose
        # suggestion deliberately points at a *different* tier.
        self.assertTrue(membership["can_request_tier_change"])
        self.assertEqual(membership["tier_change_membership_type_code"], "platinum")

    def test_org_detail_renewal_offered_when_no_other_tier_is_requestable(self) -> None:
        """Regression: renewal must not piggyback on the tier-change CTA.

        With a single requestable tier there is no tier change to offer, so a
        missing `can_renew` leaves the representative with no action at all.
        """
        self._ensure_sponsorship_tiers(include_platinum=False)
        org = self._seed_expiring_gold_org(representative="bob")

        membership = self._org_detail_membership_payload(org=org, username="bob")

        self.assertTrue(membership["can_renew"])
        self.assertFalse(membership["can_request_tier_change"])

    def test_org_detail_renewal_absent_when_membership_not_expiring_soon(self) -> None:
        self._ensure_sponsorship_tiers()
        org = self._seed_expiring_gold_org(representative="bob", expiring_soon=False)

        membership = self._org_detail_membership_payload(org=org, username="bob")

        self.assertFalse(membership["is_expiring_soon"])
        self.assertFalse(membership["can_renew"])

    def test_org_detail_renewal_absent_when_request_pending_in_same_category(self) -> None:
        from core.models import MembershipRequest

        self._ensure_sponsorship_tiers()
        org = self._seed_expiring_gold_org(representative="bob")
        MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.pending,
        )

        membership = self._org_detail_membership_payload(org=org, username="bob")

        self.assertTrue(membership["is_expiring_soon"])
        self.assertFalse(membership["can_renew"])

    def test_org_detail_renewal_offered_to_committee_member_with_add_membership(self) -> None:
        self._ensure_sponsorship_tiers()
        org = self._seed_expiring_gold_org(representative="bob")
        grant_permission("carol", ASTRA_ADD_MEMBERSHIP)
        grant_permission("carol", ASTRA_VIEW_MEMBERSHIP)

        membership = self._org_detail_membership_payload(org=org, username="carol")

        self.assertTrue(membership["can_renew"])

    def test_org_detail_renewal_absent_for_read_only_viewer(self) -> None:
        self._ensure_sponsorship_tiers()
        org = self._seed_expiring_gold_org(representative="bob")
        grant_permission("dave", ASTRA_VIEW_MEMBERSHIP)

        membership = self._org_detail_membership_payload(org=org, username="dave")

        self.assertTrue(membership["is_expiring_soon"])
        self.assertFalse(membership["can_renew"])

    def test_org_membership_request_dropdown_labels_and_order(self) -> None:
        from core.models import MembershipType, MembershipTypeCategory, Organization

        MembershipTypeCategory.objects.filter(pk="sponsorship").update(is_organization=True, sort_order=2)
        MembershipTypeCategory.objects.filter(pk="mirror").update(is_organization=True, sort_order=1)

        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror Member",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Label Org", representative="bob")
        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            resp = self.client.get(reverse("organization-membership-request", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-membership-request-form-detail", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-membership-request-form-root=""')
        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()
        groups = payload["form"]["fields"][0]["option_groups"]
        self.assertEqual(groups[0]["label"], None)
        self.assertEqual([option["value"] for option in groups[0]["options"]], ["mirror"])
        self.assertEqual(groups[1]["label"], "Sponsorship")
        sponsorship_values = [option["value"] for option in groups[1]["options"]]
        self.assertEqual(sponsorship_values[:2], ["silver", "gold"])
        field_names = [field["name"] for field in payload["form"]["fields"]]
        self.assertIn("q_sponsorship_details", field_names)
        self.assertIn("q_domain", field_names)

    def test_org_membership_request_blocks_category_with_pending_request(self) -> None:
        from core.models import MembershipRequest, MembershipType, MembershipTypeCategory, Organization

        MembershipTypeCategory.objects.filter(pk="sponsorship").update(is_organization=True, sort_order=1)
        MembershipTypeCategory.objects.filter(pk="mirror").update(is_organization=True, sort_order=2)

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror Member",
                "category_id": "mirror",
                "sort_order": 3,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Pending Org", representative="bob")
        MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.pending,
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            resp = self.client.get(reverse("organization-membership-request", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-membership-request-form-detail", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        payload = api_resp.json()
        option_values = [
            option["value"]
            for group in payload["form"]["fields"][0]["option_groups"]
            for option in group["options"]
        ]
        self.assertNotIn("silver", option_values)
        self.assertNotIn("gold", option_values)
        self.assertIn("mirror", option_values)

    def test_org_membership_request_blocks_category_with_on_hold_request(self) -> None:
        from core.models import MembershipRequest, MembershipType, MembershipTypeCategory, Organization

        MembershipTypeCategory.objects.filter(pk="sponsorship").update(is_organization=True, sort_order=1)
        MembershipTypeCategory.objects.filter(pk="mirror").update(is_organization=True, sort_order=2)

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror Member",
                "category_id": "mirror",
                "sort_order": 3,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="OnHold Org", representative="bob")
        MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.on_hold,
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            resp = self.client.get(reverse("organization-membership-request", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-membership-request-form-detail", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        payload = api_resp.json()
        option_values = [
            option["value"]
            for group in payload["form"]["fields"][0]["option_groups"]
            for option in group["options"]
        ]
        self.assertNotIn("silver", option_values)
        self.assertNotIn("gold", option_values)
        self.assertIn("mirror", option_values)

    def test_org_membership_request_allows_other_type_in_category_when_active(self) -> None:
        from core.models import Membership, MembershipType, MembershipTypeCategory, Organization

        MembershipTypeCategory.objects.filter(pk="sponsorship").update(is_organization=True, sort_order=1)

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Active Org", representative="bob")
        Membership.objects.create(
            target_organization=org,
            membership_type_id="silver",
            expires_at=timezone.now() + datetime.timedelta(days=200),
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            resp = self.client.get(reverse("organization-membership-request", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-membership-request-form-detail", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        payload = api_resp.json()
        option_values = [
            option["value"]
            for group in payload["form"]["fields"][0]["option_groups"]
            for option in group["options"]
        ]
        self.assertNotIn("silver", option_values)
        self.assertIn("gold", option_values)

    def test_org_membership_request_allows_renewal_when_expiring_soon(self) -> None:
        from core.models import Membership, MembershipType, MembershipTypeCategory, Organization

        MembershipTypeCategory.objects.filter(pk="sponsorship").update(is_organization=True, sort_order=1)

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Expiring Org", representative="bob")
        Membership.objects.create(
            target_organization=org,
            membership_type_id="silver",
            expires_at=timezone.now() + datetime.timedelta(days=settings.MEMBERSHIP_EXPIRING_SOON_DAYS - 1),
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            resp = self.client.get(reverse("organization-membership-request", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-membership-request-form-detail", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        payload = api_resp.json()
        option_values = [
            option["value"]
            for group in payload["form"]["fields"][0]["option_groups"]
            for option in group["options"]
        ]
        self.assertIn("silver", option_values)

    def test_org_membership_request_renewal_prefills_last_request_answers(self) -> None:
        from core.models import Membership, MembershipRequest, MembershipType, MembershipTypeCategory, Organization

        MembershipTypeCategory.objects.filter(pk="sponsorship").update(is_organization=True, sort_order=1)

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Expiring Org", representative="bob")
        Membership.objects.create(
            target_organization=org,
            membership_type_id="silver",
            expires_at=timezone.now() + datetime.timedelta(days=settings.MEMBERSHIP_EXPIRING_SOON_DAYS - 1),
        )

        MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
            status=MembershipRequest.Status.approved,
            responses=[{"Sponsorship details": "Previously submitted sponsor details"}],
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            resp = self.client.get(reverse("api-organization-membership-request-form-detail", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        fields = {field["name"]: field for field in resp.json()["form"]["fields"]}
        self.assertEqual(fields["q_sponsorship_details"]["value"], "Previously submitted sponsor details")
        self.assertFalse(fields["q_sponsorship_details"]["disabled"])

    def test_org_membership_request_does_not_call_level_change_for_other_category(self) -> None:
        from core.models import MembershipRequest, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror Member",
                "description": "Mirror Member",
                "category_id": "mirror",
                "sort_order": 1,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "group_cn": "almalinux-gold",
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="Category Check",
            website_logo="https://example.com/logo",
            website="https://example.com/",
            representative="bob",
        )

        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type_id="mirror")

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            resp = self.client.post(
                reverse("api-organization-membership-request-submit", args=[org.pk]),
                data={
                    "membership_type": "gold",
                    "q_sponsorship_details": "Looking to sponsor.",
                },
            )

        self.assertEqual(resp.status_code, 200)
        created = MembershipRequest.objects.get(requested_organization=org)
        self.assertEqual(resp.json(), {"ok": True, "id": created.pk})

    def test_org_membership_request_requires_signed_coc(self) -> None:
        from core.models import MembershipRequest, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror Member",
                "description": "Mirror Member",
                "category_id": "mirror",
                "sort_order": 1,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="Blocked Sponsorship",
            business_contact_name="Business Person",
            business_contact_email="contact@example.org",
            pr_marketing_contact_name="PR Person",
            pr_marketing_contact_email="pr@example.org",
            technical_contact_name="Tech Person",
            technical_contact_email="tech@example.org",
            website_logo="https://example.com/logo-options",
            website="https://example.com/",
            representative="bob",
        )

        login_as_freeipa(self.client, "bob")

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        with (
            patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=bob),
            patch("core.views_utils.has_signed_coc", return_value=False),
        ):
            page_resp = self.client.get(reverse("organization-membership-request", args=[org.pk]))
            resp = self.client.post(
                reverse("api-organization-membership-request-submit", args=[org.pk]),
                data={
                    "membership_type": "silver",
                    "q_sponsorship_details": "Please renew.",
                },
            )

        self.assertEqual(page_resp.status_code, 302)
        expected = (
            f"{reverse('settings')}?tab=agreements&agreement={quote_plus(settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN)}"
        )
        location = str(page_resp["Location"])
        self.assertTrue(location.startswith(expected))
        self.assertIn("return=", location)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(MembershipRequest.objects.count(), 0)


    def test_membership_admin_can_set_org_sponsorship_expiry_when_missing(self) -> None:
        import datetime

        from core.models import Membership, MembershipType, Organization
        from core.permissions import ASTRA_CHANGE_MEMBERSHIP

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold",
                "description": "Gold",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="bob")
        sponsorship = Membership.objects.create(
            target_organization=org,
            membership_type_id="gold",
            expires_at=FAR_FUTURE,
        )

        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_DELETE_MEMBERSHIP)

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [], "c": ["US"]},
        )
        login_as_freeipa(self.client, "reviewer")

        # Within two terms of today, the latest the form accepts.
        new_expires_on = datetime.datetime.now(datetime.UTC).date() + datetime.timedelta(days=400)

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(
                reverse("api-membership-update", args=[sponsorship.pk]),
                data={"expires_on": new_expires_on.isoformat()},
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True, "changed": True})
        sponsorship.refresh_from_db()
        self.assertEqual(
            sponsorship.expires_at,
            datetime.datetime.combine(new_expires_on, datetime.time(23, 59, 59), tzinfo=datetime.UTC),
        )

    def test_membership_admin_setting_expiry_before_today_utc_is_rejected(self) -> None:
        import datetime

        from core.models import Membership, MembershipLog, MembershipType, Organization
        from core.permissions import ASTRA_CHANGE_MEMBERSHIP

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold",
                "description": "Gold",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
                "group_cn": "sponsor-group",
            },
        )

        org = Organization.objects.create(name="Acme", representative="bob")
        Membership.objects.create(
            target_organization=org,
            membership_type_id="gold",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )

        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_DELETE_MEMBERSHIP)

        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [], "c": ["US"]},
        )
        rep = FreeIPAUser(
            "bob",
            {"uid": ["bob"], "mail": ["bob@example.com"], "memberof_group": ["sponsor-group"], "c": ["US"]},
        )
        original_expiry = Membership.objects.get(
            target_organization=org,
            membership_type_id="gold",
        ).expires_at
        self.assertIsNotNone(original_expiry)

        past_date = timezone.now().astimezone(datetime.UTC).date() - datetime.timedelta(days=1)

        def fake_get(username: str, *, respect_privacy: bool = True) -> FreeIPAUser | None:
            if username == "bob":
                return rep
            return reviewer

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=fake_get),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_from_group,
        ):
            resp = self.client.post(
                reverse("api-membership-update", args=[Membership.objects.get(target_organization=org).pk]),
                data={"expires_on": past_date.isoformat()},
            )

        self.assertEqual(resp.status_code, 400)
        membership = Membership.objects.filter(target_organization=org, membership_type_id="gold").first()
        self.assertIsNotNone(membership)
        self.assertIsNotNone(membership.expires_at)
        self.assertEqual(membership.expires_at, original_expiry)
        self.assertTrue(
            Membership.objects.active().filter(target_organization=org, membership_type_id="gold").exists()
        )

        self.assertEqual(
            resp.json()["errors"],
            {
                "expires_on": [
                    "Expiration date cannot be earlier than today (UTC). To end the membership now, use Terminate membership."
                ]
            },
        )

        remove_from_group.assert_not_called()
        self.assertFalse(
            MembershipLog.objects.filter(
                action=MembershipLog.Action.expiry_changed,
                target_organization=org,
                membership_type_id="gold",
            ).exists()
        )
        self.assertFalse(
            MembershipLog.objects.filter(
                action=MembershipLog.Action.terminated,
                target_organization=org,
                membership_type_id="gold",
            ).exists()
        )

    def test_membership_admin_is_told_when_the_membership_changed_since_the_page_loaded(self) -> None:
        from core.permissions import ASTRA_CHANGE_MEMBERSHIP, ASTRA_DELETE_MEMBERSHIP

        for permission in (ASTRA_CHANGE_MEMBERSHIP, ASTRA_DELETE_MEMBERSHIP):
            grant_permission("reviewer", permission)

        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            for url_name, data in (("api-membership-update", {"expires_on": "2030-01-31"}), ("api-membership-terminate", {"confirm": "x"})):
                with self.subTest(url_name=url_name):
                    # A type change or termination removes the row, so a stale page can post an id that no longer exists.
                    resp = self.client.post(reverse(url_name, args=[999999]), data=data)
                    self.assertEqual(resp.status_code, 404)
                    self.assertEqual(
                        resp.json(),
                        {"ok": False, "error": "That membership has changed or expired since the page was loaded."},
                    )

    def test_membership_admin_cannot_set_expiry_on_expired_org_sponsorship(self) -> None:
        import datetime

        from core.models import Membership, MembershipType, Organization
        from core.permissions import ASTRA_CHANGE_MEMBERSHIP

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold",
                "description": "Gold",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="bob")
        expired_at = timezone.now() - datetime.timedelta(days=1)
        expired = Membership.objects.create(
            target_organization=org,
            membership_type_id="gold",
            expires_at=expired_at,
        )

        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_DELETE_MEMBERSHIP)

        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "reviewer")

        new_expires_on = datetime.date(2030, 1, 31)

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(
                reverse("api-membership-update", args=[expired.pk]),
                data={"expires_on": new_expires_on.isoformat()},
            )

        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.json()["error"], "That membership has changed or expired since the page was loaded.")
        sponsorship = Membership.objects.get(target_organization=org)
        self.assertEqual(sponsorship.expires_at, expired_at)

    def test_organization_detail_bootstraps_committee_notes_without_api_notes_payload(self) -> None:
        from core.models import MembershipRequest, MembershipType, Note, Organization
        from core.permissions import ASTRA_VIEW_MEMBERSHIP

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member (Annual dues: $20,000 USD)",
                "category_id": "sponsorship",
                "sort_order": 2,
                "group_cn": "sponsor-group",
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="bob")
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.pending,
        )
        Note.objects.create(membership_request=req, username="reviewer", content="Org note")

        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)

        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            page_resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            detail_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(
            page_resp,
            f'data-organization-detail-membership-notes-summary-url="{reverse("api-membership-notes-aggregate-summary")}?target_type=org&amp;target={org.pk}"',
        )
        self.assertContains(
            page_resp,
            f'data-organization-detail-membership-notes-detail-url="{reverse("api-membership-notes-aggregate")}?target_type=org&amp;target={org.pk}"',
        )
        self.assertContains(
            page_resp,
            f'data-organization-detail-membership-notes-add-url="{reverse("api-membership-notes-aggregate-add")}"',
        )
        self.assertContains(page_resp, 'data-organization-detail-membership-notes-can-write="false"')
        self.assertNotContains(page_resp, "Org note")
        self.assertNotContains(page_resp, f"(req. #{req.pk})")

        self.assertEqual(detail_resp.status_code, 200)
        self.assertNotIn("notes", detail_resp.json()["organization"])

    def test_organization_detail_page_api_scopes_request_ids_per_membership_type(self) -> None:
        from core.models import Membership, MembershipLog, MembershipRequest, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror Member",
                "description": "Mirror Member",
                "category_id": "mirror",
                "sort_order": 1,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="bob")

        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type_id="gold")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type_id="mirror")

        req_gold = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.approved,
            decided_at=timezone.now(),
        )
        req_mirror = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="mirror",
            status=MembershipRequest.Status.approved,
            decided_at=timezone.now(),
        )

        MembershipLog.objects.bulk_create(
            [
                MembershipLog(
                    actor_username="reviewer",
                    target_username="",
                    target_organization=org,
                    membership_type_id="gold",
                    membership_request=req_gold,
                    action=MembershipLog.Action.approved,
                    expires_at=FAR_FUTURE,
                ),
                MembershipLog(
                    actor_username="reviewer",
                    target_username="",
                    target_organization=org,
                    membership_type_id="mirror",
                    membership_request=req_mirror,
                    action=MembershipLog.Action.approved,
                    expires_at=FAR_FUTURE,
                ),
            ]
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(api_resp.status_code, 200)
        request_ids = {
            entry["membership_type"]["code"]: entry["request_id"]
            for entry in api_resp.json()["organization"]["memberships"]
        }
        self.assertEqual(request_ids, {"gold": req_gold.pk, "mirror": req_mirror.pk})

    def test_organization_detail_allows_renewal_when_other_type_pending(self) -> None:
        from core.models import Membership, MembershipRequest, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror Member",
                "description": "Mirror Member",
                "category_id": "mirror",
                "sort_order": 1,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="bob")

        expires_at = timezone.now() + datetime.timedelta(days=settings.MEMBERSHIP_EXPIRING_SOON_DAYS - 1)
        Membership.objects.create(
            target_organization=org,
            membership_type_id="gold",
            expires_at=expires_at,
        )
        Membership.objects.create(
            target_organization=org,
            membership_type_id="mirror",
            expires_at=expires_at,
        )

        MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="mirror",
            status=MembershipRequest.Status.pending,
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            f'data-organization-detail-membership-request-url="{reverse("organization-membership-request", args=[org.pk])}"',
        )
        self.assertEqual(api_resp.status_code, 200)
        memberships = {item["membership_type"]["code"]: item for item in api_resp.json()["organization"]["memberships"]}
        self.assertTrue(memberships["gold"]["can_renew"])

    def test_organization_detail_pending_request_context_uses_standardized_entry_shape(self) -> None:
        from core.models import Membership, MembershipRequest, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="bob")
        expires_at = timezone.now() + datetime.timedelta(days=settings.MEMBERSHIP_EXPIRING_SOON_DAYS - 1)
        Membership.objects.create(
            target_organization=org,
            membership_type_id="gold",
            expires_at=expires_at,
        )
        pending = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.pending,
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        pending_memberships = api_resp.json()["organization"]["pending_memberships"]
        self.assertEqual(len(pending_memberships), 1)
        pending_entry = pending_memberships[0]
        self.assertEqual(pending_entry["request_id"], pending.pk)
        self.assertEqual(pending_entry["status"], MembershipRequest.Status.pending)
        self.assertEqual(pending_entry["membership_type"]["code"], "gold")

    def test_organization_detail_hides_expired_memberships(self) -> None:
        from core.models import Membership, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "description": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror Member",
                "description": "Mirror Member",
                "category_id": "mirror",
                "sort_order": 3,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="bob")

        Membership.objects.create(
            target_organization=org,
            membership_type_id="gold",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        Membership.objects.create(
            target_organization=org,
            membership_type_id="mirror",
            expires_at=timezone.now() - datetime.timedelta(days=1),
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            api_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        memberships = api_resp.json()["organization"]["memberships"]
        self.assertEqual(len(memberships), 1)
        self.assertEqual(memberships[0]["membership_type"]["code"], "gold")

    def test_organization_detail_bootstraps_read_only_notes_and_aggregate_post_stays_forbidden(self) -> None:
        from core.models import MembershipRequest, MembershipType, Note, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member (Annual dues: $20,000 USD)",
                "category_id": "sponsorship",
                "sort_order": 2,
                "group_cn": "almalinux-gold",
                "enabled": True,
            },
        )

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "description": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 3,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="bob")
        req1 = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.approved,
            decided_at=timezone.now(),
        )
        req2 = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
            status=MembershipRequest.Status.pending,
        )
        Note.objects.create(membership_request=req1, username="reviewer", content="Older org note")

        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [], "c": ["US"]},
        )
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            page_resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            detail_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))

        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(
            page_resp,
            f'data-organization-detail-membership-notes-summary-url="{reverse("api-membership-notes-aggregate-summary")}?target_type=org&amp;target={org.pk}"',
        )
        self.assertContains(
            page_resp,
            f'data-organization-detail-membership-notes-detail-url="{reverse("api-membership-notes-aggregate")}?target_type=org&amp;target={org.pk}"',
        )
        self.assertContains(
            page_resp,
            f'data-organization-detail-membership-notes-add-url="{reverse("api-membership-notes-aggregate-add")}"',
        )
        self.assertContains(page_resp, 'data-organization-detail-membership-notes-can-write="false"')
        self.assertNotContains(page_resp, "Older org note")
        self.assertEqual(detail_resp.status_code, 200)
        self.assertNotIn("notes", detail_resp.json()["organization"])

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(
                reverse("api-membership-notes-aggregate-add"),
                data={
                    "target_type": "org",
                    "target": str(org.pk),
                    "note_action": "message",
                    "message": "Hello org aggregate",
                    "compact": "1",
                    "next": reverse("organization-detail", args=[org.pk]),
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        self.assertEqual(resp.status_code, 403)
        payload = resp.json()
        self.assertEqual(payload, {"ok": False, "error": "Permission denied."})

        self.assertFalse(
            Note.objects.filter(
                membership_request=req2,
                username="reviewer",
                content="Hello org aggregate",
            ).exists()
        )


    def test_sponsorship_expiration_display_and_renewal_request(self) -> None:
        from core.models import Membership, MembershipLog, MembershipRequest, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member (Annual dues: $20,000 USD)",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
                "group_cn": "sponsor-group",
            },
        )

        gold = MembershipType.objects.get(code="gold")

        org = Organization.objects.create(
            name="AlmaLinux",
            business_contact_name="Business Person",
            business_contact_email="contact@almalinux.org",
            pr_marketing_contact_name="PR Person",
            pr_marketing_contact_email="pr@almalinux.org",
            technical_contact_name="Tech Person",
            technical_contact_email="tech@almalinux.org",
            website_logo="https://example.com/logo-options",
            website="https://almalinux.org/",
            representative="bob",
        )

        expires_at = timezone.now() + datetime.timedelta(days=settings.MEMBERSHIP_EXPIRING_SOON_DAYS - 1)
        Membership.objects.create(
            target_organization=org,
            membership_type=gold,
            expires_at=expires_at,
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            detail_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))
        self.assertEqual(resp.status_code, 200)
        membership = detail_resp.json()["organization"]["memberships"][0]
        self.assertEqual(membership["membership_type"]["code"], "gold")
        self.assertEqual(membership["expires_at"], expires_at.isoformat())

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            resp = self.client.post(
                reverse("api-organization-membership-request-submit", args=[org.pk]),
                data={"membership_type": "gold", "q_sponsorship_details": "Please review our renewal."},
            )
        self.assertEqual(resp.status_code, 200)

        req = MembershipRequest.objects.get(status=MembershipRequest.Status.pending)
        self.assertEqual(resp.json(), {"ok": True, "id": req.pk})
        self.assertEqual(req.requested_organization_id, org.pk)
        self.assertEqual(req.membership_type_id, "gold")
        self.assertEqual(req.responses, [{"Sponsorship details": "Please review our renewal."}])

        self.assertTrue(
            MembershipLog.objects.filter(
                action=MembershipLog.Action.requested,
                target_organization=org,
                membership_request=req,
            ).exists()
        )

    @override_settings(MEMBERSHIP_EXPIRING_SOON_DAYS=90)
    def test_representative_can_submit_second_org_membership_request_for_other_type(self) -> None:
        from core.models import Membership, MembershipRequest, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member (Annual dues: $20,000 USD)",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "description": "Silver Sponsor Member (Annual dues: $2,500 USD)",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )

        gold = MembershipType.objects.get(code="gold")

        org = Organization.objects.create(
            name="AlmaLinux",
            business_contact_name="Business Person",
            business_contact_email="contact@almalinux.org",
            pr_marketing_contact_name="PR Person",
            pr_marketing_contact_email="pr@almalinux.org",
            technical_contact_name="Tech Person",
            technical_contact_email="tech@almalinux.org",
            website_logo="https://example.com/logo-options",
            website="https://almalinux.org/",
            representative="bob",
        )

        expires_at = timezone.now() + datetime.timedelta(days=settings.MEMBERSHIP_EXPIRING_SOON_DAYS - 1)
        Membership.objects.create(
            target_organization=org,
            membership_type=gold,
            expires_at=expires_at,
        )

        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")

        pending = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.pending,
        )

        self.assertEqual(
            MembershipRequest.objects.filter(
                requested_organization=org,
                status__in=[MembershipRequest.Status.pending, MembershipRequest.Status.on_hold],
            ).count(),
            1,
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            resp = self.client.post(
                reverse("api-organization-membership-request-submit", args=[org.pk]),
                data={
                    "membership_type": "silver",
                    "q_sponsorship_details": "Please review our sponsorship request.",
                },
            )

        # One open request per category: the pending gold renewal blocks a silver request.
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["existing_request_id"], pending.pk)
        self.assertEqual(
            MembershipRequest.objects.filter(
                requested_organization=org,
                status__in=[MembershipRequest.Status.pending, MembershipRequest.Status.on_hold],
            ).count(),
            1,
        )

    def test_committee_can_edit_org_sponsorship_expiry_and_terminate(self) -> None:
        from core.models import (
            Membership,
            MembershipLog,
            MembershipType,
            Organization,
        )
        from core.permissions import ASTRA_CHANGE_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )

        gold = MembershipType.objects.get(code="gold")

        org = Organization.objects.create(
            name="AlmaLinux",
            business_contact_name="Business Person",
            business_contact_email="contact@almalinux.org",
            pr_marketing_contact_name="PR Person",
            pr_marketing_contact_email="pr@almalinux.org",
            technical_contact_name="Tech Person",
            technical_contact_email="tech@almalinux.org",
            website="https://almalinux.org/",
            representative="bob",
        )

        expires_at = timezone.now() + datetime.timedelta(days=30)
        sponsorship = Membership.objects.create(
            target_organization=org,
            membership_type=gold,
            expires_at=expires_at,
        )

        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_DELETE_MEMBERSHIP)

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [], "c": ["US"]},
        )
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            detail_resp = self.client.get(reverse("api-organization-detail-page", args=[org.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            f'data-organization-detail-api-url="{reverse("api-organization-detail-page", args=[org.pk])}"',
        )
        self.assertContains(
            resp,
            'data-organization-detail-membership-update-url-template="/api/v1/membership/__membership_id__/update"',
        )
        self.assertContains(
            resp,
            'data-organization-detail-membership-terminate-url-template="/api/v1/membership/__membership_id__/terminate"',
        )
        self.assertNotContains(resp, "Edit membership")
        self.assertNotContains(resp, f"Manage membership: Gold Sponsor Member for {org.name}")
        self.assertNotContains(resp, "Danger zone")
        self.assertNotContains(resp, "Save changes")

        self.assertEqual(detail_resp.status_code, 200)
        membership = detail_resp.json()["organization"]["memberships"][0]
        self.assertEqual(membership["id"], sponsorship.pk)
        self.assertEqual(membership["membership_type"]["code"], "gold")
        self.assertTrue(membership["can_manage"])
        self.assertEqual(membership["expires_at"], expires_at.isoformat())

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.get(reverse("api-membership-update", args=[sponsorship.pk]))
        self.assertEqual(resp.status_code, 405)

        new_expires_on = (timezone.now() + datetime.timedelta(days=90)).date().isoformat()
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(
                reverse("api-membership-update", args=[sponsorship.pk]),
                data={"expires_on": new_expires_on},
            )
        self.assertEqual(resp.status_code, 200)

        org.refresh_from_db()
        sponsorship = Membership.objects.get(target_organization=org)
        self.assertEqual(sponsorship.membership_type_id, "gold")
        self.assertIsNotNone(sponsorship.expires_at)

        self.assertTrue(
            MembershipLog.objects.filter(
                action=MembershipLog.Action.expiry_changed,
                target_organization=org,
                membership_type_id="gold",
            ).exists()
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(
                reverse("api-membership-terminate", args=[sponsorship.pk]),
                data={"confirm": org.name},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})

        org.refresh_from_db()
        self.assertFalse(Membership.objects.filter(target_organization=org).exists())
        self.assertTrue(
            MembershipLog.objects.filter(
                action=MembershipLog.Action.terminated,
                target_organization=org,
                membership_type_id="gold",
            ).exists()
        )

    def test_representative_can_delete_org_and_terminates_sponsorship(self) -> None:
        from core.models import Membership, MembershipLog, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
                "group_cn": "sponsor-group",
            },
        )
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 3,
                "enabled": True,
                "group_cn": "sponsor-group-2",
            },
        )

        gold = MembershipType.objects.get(code="gold")

        org = Organization.objects.create(
            name="AlmaLinux",
            business_contact_name="Business Person",
            business_contact_email="contact@almalinux.org",
            pr_marketing_contact_name="PR Person",
            pr_marketing_contact_email="pr@almalinux.org",
            technical_contact_name="Tech Person",
            technical_contact_email="tech@almalinux.org",
            website="https://almalinux.org/",
            representative="bob",
        )

        Membership.objects.create(
            target_organization=org,
            membership_type=gold,
            expires_at=timezone.now() + datetime.timedelta(days=90),
        )

        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": ["sponsor-group"], "c": ["US"],
            },
        )
        login_as_freeipa(self.client, "bob")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_from_group,
        ):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))
            self.assertEqual(resp.status_code, 200)
            self.assertContains(
                resp,
                f'data-organization-delete-api-url="{reverse("api-organization-delete", args=[org.pk])}"',
            )
            self.assertContains(resp, f'data-organization-delete-done-url="{reverse("organizations")}"')

            resp = self.client.post(reverse("api-organization-delete", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})
        self.assertFalse(Organization.objects.filter(pk=org.pk).exists())
        self.assertTrue(
            MembershipLog.objects.filter(
                action=MembershipLog.Action.terminated,
                deleted_organization_id=org.pk,
                membership_type_id="gold",
            ).exists()
        )
        remove_from_group.assert_called_once_with(bob, group_name="sponsor-group")

    def test_delete_org_rolls_back_open_request_cleanup_when_delete_fails(self) -> None:
        from core.models import MembershipRequest, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
                "group_cn": "sponsor-group",
            },
        )
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 3,
                "enabled": True,
                "group_cn": "sponsor-group-silver",
            },
        )

        org = Organization.objects.create(
            name="Rollback Org",
            representative="bob",
        )
        pending_req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.pending,
        )
        on_hold_req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
            status=MembershipRequest.Status.on_hold,
        )

        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
                "c": ["US"],
            },
        )
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            with patch("core.views_organizations.Organization.delete", side_effect=RuntimeError("delete failed")):
                with self.assertRaises(RuntimeError):
                    self.client.post(reverse("api-organization-delete", args=[org.pk]))

        org.refresh_from_db()
        pending_req.refresh_from_db()
        on_hold_req.refresh_from_db()

        self.assertTrue(Organization.objects.filter(pk=org.pk).exists())
        self.assertEqual(pending_req.status, MembershipRequest.Status.pending)
        self.assertEqual(on_hold_req.status, MembershipRequest.Status.on_hold)

    def test_non_representative_cannot_delete_org(self) -> None:
        from core.models import Organization

        org = Organization.objects.create(
            name="AlmaLinux",
            representative="bob",
        )

        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "alice")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
            resp = self.client.post(reverse("api-organization-delete", args=[org.pk]))
            get_resp = self.client.get(reverse("api-organization-delete", args=[org.pk]))

        self.assertEqual(resp.status_code, 404)
        self.assertFalse(resp.json()["ok"])
        self.assertEqual(get_resp.status_code, 405)
        self.assertTrue(Organization.objects.filter(pk=org.pk).exists())

    def test_delete_org_keeps_it_when_freeipa_group_removal_fails(self) -> None:
        from core.models import MembershipType, Organization

        ensure_core_categories()
        org = Organization.objects.create(name="AlmaLinux", representative="bob")
        bob = FreeIPAUser("bob", {"uid": ["bob"], "mail": ["bob@example.com"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")
        membership_type, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "category_id": "sponsorship", "group_cn": "sponsor-group", "enabled": True},
        )
        Membership.objects.create(target_organization=org, membership_type=membership_type, expires_at=FAR_FUTURE)

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch("core.membership.revoke_membership_group_access", return_value=False),
        ):
            resp = self.client.post(reverse("api-organization-delete", args=[org.pk]))

        self.assertEqual(resp.status_code, 502)
        self.assertEqual(
            resp.json(), {"ok": False, "error": "Failed to remove the representative from the FreeIPA group."}
        )
        self.assertTrue(Organization.objects.filter(pk=org.pk).exists())

    def _org_with_sponsorship_and_mirror(self, *, mirror_expires_at: datetime.datetime) -> object:
        from core.models import MembershipType, Organization

        ensure_core_categories()
        org = Organization.objects.create(name="AlmaLinux", representative="bob")
        gold, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "category_id": "sponsorship", "group_cn": "sponsor-group", "enabled": True},
        )
        mirror, _ = MembershipType.objects.update_or_create(
            code="mirror",
            defaults={"name": "Mirror", "category_id": "mirror", "group_cn": "mirror-group", "enabled": True},
        )
        Membership.objects.create(target_organization=org, membership_type=gold, expires_at=FAR_FUTURE)
        Membership.objects.create(target_organization=org, membership_type=mirror, expires_at=mirror_expires_at)
        login_as_freeipa(self.client, "bob")
        return org

    def test_delete_org_logs_each_termination_whose_access_was_already_revoked(self) -> None:
        from core.models import MembershipLog, Organization

        org = self._org_with_sponsorship_and_mirror(mirror_expires_at=FAR_FUTURE)
        bob = FreeIPAUser(
            "bob",
            {"uid": ["bob"], "mail": ["bob@example.com"], "memberof_group": ["sponsor-group", "mirror-group"], "c": ["US"]},
        )

        def remove_from_group(user: FreeIPAUser, *, group_name: str) -> None:
            if group_name == "mirror-group":
                raise RuntimeError("FreeIPA unavailable")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True, side_effect=remove_from_group),
        ):
            resp = self.client.post(reverse("api-organization-delete", args=[org.pk]))

        self.assertEqual(resp.status_code, 502)
        self.assertTrue(Organization.objects.filter(pk=org.pk).exists())
        # The gold group was already removed in FreeIPA, so its termination must be on record.
        self.assertEqual(
            list(
                MembershipLog.objects.filter(target_organization=org, action=MembershipLog.Action.terminated)
                .values_list("membership_type_id", flat=True)
            ),
            ["gold"],
        )

    def test_delete_org_does_not_log_expired_memberships_as_terminated(self) -> None:
        from core.models import MembershipLog, Organization

        org = self._org_with_sponsorship_and_mirror(
            mirror_expires_at=timezone.now() - datetime.timedelta(days=1),
        )
        bob = FreeIPAUser(
            "bob",
            {"uid": ["bob"], "mail": ["bob@example.com"], "memberof_group": ["sponsor-group", "mirror-group"], "c": ["US"]},
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=bob),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_from_group,
        ):
            resp = self.client.post(reverse("api-organization-delete", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Organization.objects.filter(pk=org.pk).exists())
        self.assertEqual(
            list(
                MembershipLog.objects.filter(deleted_organization_id=org.pk, action=MembershipLog.Action.terminated)
                .values_list("membership_type_id", flat=True)
            ),
            ["gold"],
        )
        # The expired row still holds FreeIPA access until cleanup runs; deleting it must not orphan that.
        self.assertEqual(
            sorted(call.kwargs["group_name"] for call in remove_from_group.call_args_list),
            ["mirror-group", "sponsor-group"],
        )

    def test_sponsorship_uninterrupted_extension_preserves_created_at(self) -> None:
        import datetime

        from core.models import Membership, MembershipLog, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )
        membership_type = MembershipType.objects.get(code="gold")

        org = Organization.objects.create(
            name="AlmaLinux",
            representative="bob",
        )

        start_at = datetime.datetime(2025, 1, 1, 12, 0, 0, tzinfo=datetime.UTC)
        extend_at = datetime.datetime(2025, 2, 1, 12, 0, 0, tzinfo=datetime.UTC)

        with patch("django.utils.timezone.now", autospec=True, return_value=start_at):
            first_log = MembershipLog.create_for_approval(
                actor_username="reviewer",
                target_organization=org,
                membership_type=membership_type,
                previous_expires_at=None,
                membership_request=None,
            )

        sponsorship = Membership.objects.get(target_organization=org)
        self.assertEqual(sponsorship.created_at, start_at)

        previous_expires_at = first_log.expires_at
        assert previous_expires_at is not None

        # Simulate drift: current-state row missing, but the term is uninterrupted.
        Membership.objects.filter(target_organization=org).delete()

        with patch("django.utils.timezone.now", autospec=True, return_value=extend_at):
            MembershipLog.create_for_approval(
                actor_username="reviewer",
                target_organization=org,
                membership_type=membership_type,
                previous_expires_at=previous_expires_at,
                membership_request=None,
            )

        renewed = Membership.objects.get(target_organization=org)
        self.assertEqual(renewed.created_at, start_at)
        self.assertGreater(renewed.expires_at, previous_expires_at)

    def test_expired_sponsorship_starts_new_term_and_resets_created_at(self) -> None:
        import datetime

        from core.models import Membership, MembershipLog, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )
        membership_type = MembershipType.objects.get(code="gold")

        org = Organization.objects.create(
            name="AlmaLinux",
            representative="bob",
        )

        start_at = datetime.datetime(2024, 1, 1, 12, 0, 0, tzinfo=datetime.UTC)
        after_expiry_at = datetime.datetime(2025, 7, 1, 12, 0, 0, tzinfo=datetime.UTC)

        with patch("django.utils.timezone.now", autospec=True, return_value=start_at):
            MembershipLog.create_for_approval(
                actor_username="reviewer",
                target_organization=org,
                membership_type=membership_type,
                previous_expires_at=None,
                membership_request=None,
            )

        # Force an expired current-state row.
        Membership.objects.filter(target_organization=org).update(expires_at=start_at)

        with patch("django.utils.timezone.now", autospec=True, return_value=after_expiry_at):
            MembershipLog.create_for_approval(
                actor_username="reviewer",
                target_organization=org,
                membership_type=membership_type,
                previous_expires_at=start_at,
                membership_request=None,
            )

        current = Membership.objects.get(target_organization=org)
        self.assertEqual(current.created_at, after_expiry_at)

    def test_non_representative_cannot_view_org_detail(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="AlmaLinux",
            business_contact_name="Business Person",
            business_contact_email="contact@almalinux.org",
            pr_marketing_contact_name="PR Person",
            pr_marketing_contact_email="pr@almalinux.org",
            technical_contact_name="Tech Person",
            technical_contact_email="tech@almalinux.org",
            website_logo="https://example.com/logo-options",
            website="https://almalinux.org/",
            representative="bob",
        )

        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "alice")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
            resp = self.client.get(reverse("organization-detail", args=[org.pk]))

        self.assertEqual(resp.status_code, 404)

    def test_deleting_organization_ignores_open_membership_requests_and_keeps_audit_logs(self) -> None:
        from core.models import MembershipLog, MembershipRequest, MembershipType, Organization

        membership_type, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )
        on_hold_type, _ = MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 3,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="AlmaLinux",
            business_contact_name="Business Person",
            business_contact_email="contact@almalinux.org",
            pr_marketing_contact_name="PR Person",
            pr_marketing_contact_email="pr@almalinux.org",
            technical_contact_name="Tech Person",
            technical_contact_email="tech@almalinux.org",
            representative="bob",
        )

        pending_req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.pending,
            responses=[{"Additional Information": "Please consider our updated sponsorship level."}],
        )
        on_hold_req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id=on_hold_type.pk,
            status=MembershipRequest.Status.on_hold,
            responses=[{"Additional Information": "Please consider our updated sponsorship level."}],
        )
        MembershipLog.create_for_request(membership_request=pending_req, actor_username="bob")

        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
                "c": ["US"],
            },
        )
        login_as_freeipa(self.client, "bob")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            resp = self.client.post(reverse("api-organization-delete", args=[org.pk]))

        self.assertEqual(resp.status_code, 200)

        pending_req.refresh_from_db()
        on_hold_req.refresh_from_db()

        self.assertEqual(pending_req.status, MembershipRequest.Status.ignored)
        self.assertEqual(on_hold_req.status, MembershipRequest.Status.ignored)
        self.assertIsNone(pending_req.requested_organization_id)
        self.assertIsNone(on_hold_req.requested_organization_id)
        self.assertTrue(MembershipLog.objects.filter(membership_request_id=pending_req.pk).exists())
