
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipRequest, MembershipType, Organization
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_ADD_SEND_MAIL, ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import grant_permission, login_as_freeipa, patch_freeipa_users


class MembershipRequestRfiButtonTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        for perm in (ASTRA_ADD_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP, ASTRA_ADD_SEND_MAIL):
            grant_permission(committee_cn, perm, principal_type=FreeIPAPermissionGrant.PrincipalType.group)

    def _detail_payload(self, request_pk: int) -> dict[str, object]:
        response = self.client.get(reverse("api-membership-request-detail", args=[request_pk]))
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_rfi_button_opens_modal_for_user_request(self) -> None:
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

        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []})

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, alice):
            resp = self.client.get(reverse("membership-request-detail", args=[req.pk]))
            payload = self._detail_payload(req.pk)

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-membership-request-detail-root=""')
        rfi_url = reverse("api-membership-request-rfi", args=[req.pk])
        self.assertContains(resp, f'data-membership-request-detail-rfi-url="{rfi_url}"')
        self.assertTrue(payload["committee"]["actions"]["can_send_mail"])
        self.assertEqual(
            payload["committee"]["actions"],
            {
                "can_send_mail": True,
                "show_on_hold_approve": False,
                "can_set_dues": True,
            },
        )

    def test_rfi_action_bootstrap_contract_is_rendered(self) -> None:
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

        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []})

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, alice):
            page_response = self.client.get(reverse("membership-request-detail", args=[req.pk]))
            api_response = self.client.get(reverse("api-membership-request-detail", args=[req.pk]))

        self.assertEqual(page_response.status_code, 200)
        self.assertEqual(api_response.status_code, 200)
        payload = api_response.json()
        self.assertContains(
            page_response,
            f'data-membership-request-detail-rfi-url="{reverse("api-membership-request-rfi", args=[req.pk])}"',
        )
        self.assertEqual(payload["request"]["id"], req.pk)
        self.assertEqual(payload["request"]["status"], "pending")
        self.assertTrue(payload["committee"]["actions"]["can_send_mail"])

    def test_rfi_needs_only_add_membership_and_withholds_the_custom_email_handoff_without_send_mail(self) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={"name": "Individual", "group_cn": "almalinux-individual", "category_id": "individual", "enabled": True},
        )
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        for perm in (ASTRA_ADD_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP):
            grant_permission("plainreviewer", perm)
        plain = FreeIPAUser("plainreviewer", {"uid": ["plainreviewer"], "mail": ["p@example.com"], "memberof_group": []})
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []})

        login_as_freeipa(self.client, "plainreviewer")
        with patch_freeipa_users(plain, alice), patch("core.membership_request_workflow.queue_templated_email"):
            payload = self._detail_payload(req.pk)
            response = self.client.post(
                reverse("api-membership-request-rfi", args=[req.pk]), data={"rfi_message": "More details, please."}
            )

        self.assertFalse(payload["committee"]["actions"]["can_send_mail"])
        self.assertEqual(response.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)

    def test_contact_button_links_to_send_mail_for_user_request(self) -> None:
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

        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []})

        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(reviewer, alice):
            resp = self.client.get(reverse("api-membership-request-detail", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json()["committee"]["contact"],
            {
                "type": "users",
                "to": "alice",
                "template": "",
                "context": {"membership_request_id": str(req.pk)},
                "reply_to": settings.MEMBERSHIP_COMMITTEE_EMAIL,
                "cc": [],
                "action_status": "",
                "attachments": [],
            },
        )

    def test_rfi_button_opens_modal_for_org_representative(self) -> None:
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold",
                "group_cn": "almalinux-gold",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Example Org", representative="orgrep")
        req = MembershipRequest.objects.create(requested_username="", requested_organization=org, membership_type_id="gold")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )

        login_as_freeipa(self.client, "reviewer")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.get(reverse("api-membership-request-detail", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        rfi_url = reverse("api-membership-request-rfi", args=[req.pk])
        payload = resp.json()
        self.assertTrue(payload["committee"]["actions"]["can_send_mail"])
        self.assertEqual(
            payload["committee"]["actions"],
            {
                "can_send_mail": True,
                "show_on_hold_approve": False,
                "can_set_dues": True,
            },
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            page_response = self.client.get(reverse("membership-request-detail", args=[req.pk]))

        self.assertEqual(page_response.status_code, 200)
        self.assertContains(page_response, f'data-membership-request-detail-rfi-url="{rfi_url}"')

    def test_contact_button_links_to_send_mail_for_org_representative(self) -> None:
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold",
                "group_cn": "almalinux-gold",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Example Org", representative="orgrep")
        req = MembershipRequest.objects.create(requested_username="", requested_organization=org, membership_type_id="gold")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )
        orgrep = FreeIPAUser("orgrep", {"uid": ["orgrep"], "mail": ["orgrep@example.com"], "memberof_group": []})

        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(reviewer, orgrep):
            resp = self.client.get(reverse("api-membership-request-detail", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        contact = resp.json()["committee"]["contact"]
        self.assertEqual((contact["type"], contact["to"]), ("users", "orgrep"))
        self.assertEqual(contact["context"], {"membership_request_id": str(req.pk)})
