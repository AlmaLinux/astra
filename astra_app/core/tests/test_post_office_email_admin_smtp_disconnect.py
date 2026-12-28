
from email.message import EmailMessage
from smtplib import SMTPServerDisconnected
from types import SimpleNamespace
from typing import override
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from post_office.models import Email, EmailTemplate, RecipientDeliveryStatus

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, make_freeipa_user, patch_freeipa_users


class PostOfficeEmailAdminPreviewTests(TestCase):
    @override
    def setUp(self) -> None:
        login_as_freeipa(self.client, "admin")
        users = patch_freeipa_users(make_freeipa_user("admin", groups=[settings.FREEIPA_ADMIN_GROUP]))
        users.__enter__()
        self.addCleanup(users.__exit__, None, None, None)
        self.email = Email.objects.create(
            from_email=settings.DEFAULT_FROM_EMAIL,
            to="alice@example.com",
            subject="Stored subject",
            message="Hello",
            message_id="<stored@example.com>",
        )
        self.change_url = reverse("admin:post_office_email_change", args=[self.email.pk])

    def test_the_change_page_opens_with_a_warning_when_the_preview_cannot_be_built(self) -> None:
        with patch.object(Email, "email_message", side_effect=SMTPServerDisconnected("please run connect() first")):
            response = self.client.get(self.change_url)

        self.assertContains(response, "Unable to render email preview: please run connect() first")
        self.assertContains(response, "alice@example.com")
        self.assertContains(response, "stored@example.com")
        self.assertContains(response, "Recipient delivery summary")

    def test_the_changelist_renders_a_templated_subject(self) -> None:
        template = EmailTemplate.objects.create(name="hello", subject="Welcome {{ name }}", content="x")
        Email.objects.create(
            from_email=settings.DEFAULT_FROM_EMAIL,
            to="bob@example.com",
            template=template,
            context={"name": "Bob"},
        )

        response = self.client.get(reverse("admin:post_office_email_changelist"))

        self.assertContains(response, "Welcome Bob")

    def test_an_inline_image_of_an_ordinary_email_is_served(self) -> None:
        content_id = "0123456789abcdef" * 2
        message = EmailMessage()
        message.set_content("Hello")
        message.add_attachment(b"png bytes", maintype="image", subtype="png", cid=f"<{content_id}@example.com>")

        with patch.object(Email, "email_message", return_value=SimpleNamespace(message=lambda: message)):
            response = self.client.get(reverse("admin:post_office_email_image", args=[self.email.pk, content_id]))

        self.assertEqual((response.status_code, response.content), (200, b"png bytes"))
        self.assertEqual(response["Content-Type"], "image/png")


class PostOfficeEmailAdminSMTPDisconnectTests(TestCase):
    def test_admin_email_change_view_shows_aggregate_recipient_delivery_summary(self) -> None:
        from post_office.models import Email

        email = Email.objects.create(
            from_email=settings.DEFAULT_FROM_EMAIL,
            to="alice@example.com,bob@example.com",
            subject="Test",
            message="Hello",
            status=Email.STATUS_CHOICES[0][0],
            recipient_delivery_status=RecipientDeliveryStatus.DELIVERED,
            backend_alias="default",
        )

        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        login_as_freeipa(self.client, "admin")

        with patch_freeipa_users(admin_user):
            resp = self.client.get(f"/admin/post_office/email/{email.pk}/change/")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Recipient delivery summary")
        self.assertContains(resp, "Delivered")
        self.assertContains(resp, "Single rolled-up status across all recipients. Individual recipient outcomes may differ.")

    def test_admin_email_changelist_falls_back_to_stored_subject_without_template(self) -> None:
        from post_office.models import Email

        email = Email.objects.create(
            from_email=settings.DEFAULT_FROM_EMAIL,
            to="alice@example.com",
            subject="Stored subject fallback",
            message="Hello",
            context={"name": "Alice"},
            template=None,
            status=Email.STATUS_CHOICES[0][0],
            backend_alias="default",
        )

        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        login_as_freeipa(self.client, "admin")

        with patch_freeipa_users(admin_user):
            resp = self.client.get("/admin/post_office/email/")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, str(email.pk))
        self.assertContains(resp, "Stored subject fallback")
