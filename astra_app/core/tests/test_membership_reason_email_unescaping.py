
from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from post_office.models import EmailTemplate

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipRequest, MembershipType
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_ADD_SEND_MAIL
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_email_templates,
    grant_permission,
    login_as_freeipa,
    patch_freeipa_users,
)


class MembershipReasonEmailUnescapingTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_email_templates()
        EmailTemplate.objects.filter(name=settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME).update(
            content="{{ rfi_message_text }}",
            html_content="{{ rfi_message_html }}",
        )
        EmailTemplate.objects.filter(name=settings.MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME).update(
            content="{{ rejection_reason_text }}",
            html_content="{{ rejection_reason_html }}",
        )

        self.enterContext(
            patch_freeipa_users(
                FreeIPAUser(
                    "reviewer",
                    {
                        "uid": ["reviewer"],
                        "mail": ["reviewer@example.com"],
                        "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
                    },
                ),
                FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []}),
            )
        )

        for perm in (ASTRA_ADD_MEMBERSHIP, ASTRA_ADD_SEND_MAIL):
            grant_permission(
                settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
                perm,
                principal_type=FreeIPAPermissionGrant.PrincipalType.group,
            )

    def test_rfi_message_is_not_html_entity_escaped_in_email_bodies(self) -> None:
        from post_office.models import Email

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

        login_as_freeipa(self.client, "reviewer")

        before = Email.objects.count()
        message = "What's missing from your application?"
        resp = self.client.post(
            reverse("api-membership-request-rfi", args=[req.pk]),
            data={"rfi_message": message},
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Email.objects.count(), before + 1)

        email = Email.objects.latest("created")
        self.assertEqual(email.context["template_name"], settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME)
        self.assertIn(message, str(email.message or ""))
        self.assertIn(message, str(email.html_message or ""))
        self.assertNotIn("&#x27;", str(email.message or ""))
        self.assertNotIn("&#x27;", str(email.html_message or ""))

    def test_rejection_reason_is_not_html_entity_escaped_in_email_bodies(self) -> None:
        from post_office.models import Email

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

        login_as_freeipa(self.client, "reviewer")

        before = Email.objects.count()
        reason = "It's not enough to approve yet."
        resp = self.client.post(
            reverse("api-membership-request-reject", args=[req.pk]),
            data={"reason": reason},
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Email.objects.count(), before + 1)

        email = Email.objects.latest("created")
        self.assertEqual(email.context["template_name"], settings.MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME)
        self.assertIn(reason, str(email.message or ""))
        self.assertIn(reason, str(email.html_message or ""))
        self.assertNotIn("&#x27;", str(email.message or ""))
        self.assertNotIn("&#x27;", str(email.html_message or ""))
